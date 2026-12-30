r"""HTTP 接口 —— 把平台暴露成 AI agent 能调的工具集。

用标准库 http.server，不引 FastAPI：

- 对外契约就是下面那几条路由，与传输实现无关；计划文档说「壳最后定，接口对了换壳不疼」，
  换 FastAPI 时改的只是本文件，service.py 一行不用动；
- 零新增依赖，干净 venv 里也能起，测试可以在进程内用真 socket 打真请求；
- 本项目现在只需要「提交/查询/取结果」这几个动作，用不上 FastAPI 的依赖注入与校验层。
  （如果将来要挂鉴权、限流、OpenAPI 文档，再换成 FastAPI 是划算的——那时说一声就换。）

安全边界（写在这儿也写进 README）：

- 默认只绑回环地址；host 不是回环时必须显式 allow_remote=True，否则直接报错。
- **没有鉴权**。它是给本机 AI agent 用的工具接口，不是公网服务。
  绑到 0.0.0.0 就等于把「能读写你本机文件路径」的能力开放出去。

运行：

    <python> -m optiflow.api --port 8765
"""
from __future__ import annotations

import argparse
import json
import re
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

from .ai_connect import build_ai_connect_payload, is_read_only_command
from .commands import call as call_command, list_commands
from .event_bus import EventBus
from .human_auth import HumanApprovalGuard, mask_secret, sanitize_settings
from .proposals import ProposalStore, StaleConflictError
from .run_assets import RunAssetStore
from .service import PlatformService, build_default_service
from .shell import content_type_for, page_html

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

MAX_BODY_BYTES = 4 * 1024 * 1024

#: 超限时最多再读掉这么多字节，好让客户端读到错误原因（见 _drain_body）
DRAIN_CAP = 1 * 1024 * 1024

_SIMPLE_HOST_RE = re.compile(r"^(?:\[[0-9a-fA-F:]+\]|[A-Za-z0-9._-]+)(?::[0-9]{1,5})?$")
_DEFAULT_SETTINGS = {
    "provider": "openai_compat",
    "model": "",
    "base_url": "",
    "api_key": "",
}
_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError)


def _json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _parse_bool_flag(raw: Optional[str]) -> bool:
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def _parse_optional_int(raw: Optional[str], name: str) -> Optional[int]:
    if raw is None or not str(raw).strip():
        return None
    try:
        return int(str(raw).strip())
    except ValueError as exc:
        raise ValueError(f"查询参数 {name} 必须是整数：{raw!r}") from exc


def _has_traversal_segment(raw_parts: list[str]) -> bool:
    for seg in raw_parts:
        decoded = unquote(seg)
        if not decoded or decoded in (".", "..") or any(tok in decoded for tok in ("/", "\\", "..", "\x00")):
            return True
    return False


class _Handler(BaseHTTPRequestHandler):
    server_version = "OptiFlow/0.0.1"

    # 由 create_server 注入
    service: PlatformService = None  # type: ignore[assignment]
    max_body_bytes: int = MAX_BODY_BYTES
    human_auth: HumanApprovalGuard = None  # type: ignore[assignment]
    event_bus: EventBus = None  # type: ignore[assignment]
    asset_store: RunAssetStore = None  # type: ignore[assignment]
    proposals: ProposalStore = None  # type: ignore[assignment]
    settings_state: Dict[str, Any] = {}
    settings_lock: threading.RLock = threading.RLock()
    shutdown_event: threading.Event = threading.Event()

    def log_message(self, fmt: str, *args: Any) -> None:  # pragma: no cover
        """默认实现往 stderr 打每一行请求；测试里刷屏，关掉。"""

    # -------------------------------------------------- 工具
    def _base_url(self) -> str:
        host_hdr = (self.headers.get("Host") or "").strip()
        if host_hdr and _SIMPLE_HOST_RE.match(host_hdr):
            return f"http://{host_hdr}"
        bound_host, bound_port = self.server.server_address[:2]
        host_str = str(bound_host)
        if ":" in host_str and not host_str.startswith("["):
            host_str = f"[{host_str}]"
        return f"http://{host_str}:{bound_port}"

    def _require_human_auth(self, *, drain: bool = False) -> bool:
        """Verify HttpOnly cookie + CSRF token + loopback origin.

        Never inspects or trusts any ``caller`` field in request body.
        When ``drain=True``, consumes up to ``DRAIN_CAP`` bytes *before*
        sending ``401`` so clients reliably read the JSON error response.
        """
        ok, reason = self.human_auth.verify_request(self.headers)
        if not ok:
            if drain:
                self._drain_body(int(self.headers.get("Content-Length") or 0))
            self._send(401, {
                "error": f"需要人类审批权限：{reason}",
                "code": "HUMAN_AUTH_REQUIRED",
            })
            return False
        return True

    def _send(self, status: int, payload: Any) -> None:
        body = _json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _drain_body(self, limit: int) -> None:
        """把客户端声明要发的这一段读掉（有上限）。

        为什么不是「发现超限就直接回 400」：那样客户端还在发就被掐断连接，
        它拿到的是 ConnectionAborted 而不是错误原因——护栏变成了「坏了没人知道」。
        读掉小超限的部分，客户端至少能读到为什么被拒；
        真正巨大的请求体只读 DRAIN_CAP 就不再读，直接断开。
        """
        remaining = min(max(0, limit), DRAIN_CAP)
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                return
            remaining -= len(chunk)

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            raise ValueError("请求体为空：需要 JSON 对象")
        if length > self.max_body_bytes:
            self._drain_body(length)
            raise ValueError(
                f"请求体过大（{length} 字节），上限 {self.max_body_bytes}")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"请求体不是合法 UTF-8 JSON：{exc}") from None
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    def _read_optional_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        return self._read_json()

    # -------------------------------------------------- 路由
    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定的名字
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        try:
            if path == "/":
                # 根路径给人看（单页壳），顺带下发人类审批 Cookie 并注入 CSRF token
                self._send_html(
                    self.human_auth.inject_into_html(page_html()),
                    set_cookie=self.human_auth.cookie_header_value(),
                )
            elif path == "/endpoints":
                self._send(200, {
                    "name": "光枢 / OptiFlow",
                    "endpoints": [
                        "GET /  (单页壳)",
                        "GET /health",
                        "GET /capabilities",
                        "GET /commands",
                        "GET /pipelines",
                        "POST /jobs",
                        "GET /jobs/{id}",
                        "GET /jobs/{id}/result",
                        "GET /jobs/{id}/artifacts/{key}",
                        "POST /jobs/{id}/cancel",
                        "POST /run",
                        "POST /workflows",
                        "GET /workflows",
                        "GET /workflows/{run_id}",
                        "POST /workflows/{run_id}/confirm",
                        "POST /workflows/{run_id}/select",
                        "POST /workflows/{run_id}/mark-stale",
                        "POST /workflows/{run_id}/cancel",
                        "GET /workflows/{run_id}/artifacts/{key}",
                        "POST /import-dxf",
                        "POST /assemble-report",
                        "GET /api/events",
                        "GET /api/runs/{run_id}/assets",
                        "GET /api/runs/{run_id}/assets/{key}",
                        "GET /api/proposals",
                        "POST /api/proposals",
                        "POST /api/proposals/{id}/accept",
                        "POST /api/proposals/{id}/reject",
                        "POST /api/proposals/undo",
                        "GET /api/settings",
                        "POST /api/settings",
                        "GET /api/ai-connect",
                        "POST /api/commands/call",
                    ],
                })
            elif path == "/health":
                self._send(200, {"status": "ok"})
            elif path == "/capabilities":
                # capabilities 里带上动作表：capabilities 声明从此由表生成，不再手写第二份
                self._send(200, {"capabilities": self.service.capabilities(),
                                 "commands": list_commands()})
            elif path == "/commands":
                self._send(200, {"commands": list_commands()})
            elif path == "/pipelines":
                self._send(200, {"pipelines": self.service.pipelines()})
            elif path == "/api/events":
                self._handle_sse(query)
            elif path.startswith("/api/runs/"):
                self._get_run_assets(path)
            elif path == "/api/proposals":
                status = (query.get("status") or [None])[0] or None
                slot_key = (query.get("slot_key") or [None])[0] or None
                room_id = (query.get("room_id") or [None])[0] or None
                self._send(200, {
                    "proposals": self.proposals.list_proposals(
                        status=status,
                        slot_key=slot_key,
                        room_id=room_id,
                    ),
                    "slots": self.proposals.list_slots(),
                })
            elif path == "/api/settings":
                if not self._require_human_auth():
                    return
                with self.settings_lock:
                    self._send(200, sanitize_settings(self.settings_state))
            elif path == "/api/ai-connect":
                self._send(200, build_ai_connect_payload(base_url=self._base_url()))
            elif path.startswith("/jobs/"):
                self._get_job(path)
            elif path == "/workflows":
                project_id = (query.get("project_id") or [None])[0]
                self._send(200, {"runs": self.service.workflow.list_runs(project_id)})
            elif path.startswith("/workflows/"):
                self._get_workflow(path)
            else:
                self._send(404, {"error": f"没有这个路径：{path}"})
        except KeyError as exc:
            self._send(404, {"error": str(exc)})
        except ValueError as exc:      # 含 CommandError（注册表参数错）→ 400
            self._send(400, {"error": str(exc)})
        except RuntimeError as exc:
            self._send(409, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - 任何异常都要变成响应，不能让连接挂住
            self._send(500, {"error": f"{type(exc).__name__}: {exc}"})

    def _handle_sse(self, query: Dict[str, list[str]]) -> None:
        raw_since = (query.get("since") or [None])[0]
        if raw_since is None or not str(raw_since).strip():
            raw_since = self.headers.get("Last-Event-ID")
        since = _parse_optional_int(raw_since, "since") or 0
        run_id = (query.get("run_id") or [None])[0] or None
        once = _parse_bool_flag((query.get("once") or [None])[0])
        max_events = _parse_optional_int((query.get("max_events") or [None])[0], "max_events")
        if max_events is not None and max_events < 0:
            raise ValueError("查询参数 max_events 不能为负数")
        # 提前校验 run_id，避免发送 200 SSE 头之后才抛异常
        if run_id is not None:
            self.event_bus.run_log_path(run_id)

        close_after = once or (max_events is not None)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close" if close_after else "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.flush()
            for chunk in self.event_bus.iter_sse(
                since,
                run_id=run_id,
                stop_event=self.shutdown_event,
                max_events=max_events,
                once=once,
            ):
                self.wfile.write(chunk)
                self.wfile.flush()
        except _DISCONNECT_ERRORS:
            return

    def _get_run_assets(self, path: str) -> None:
        raw_parts = [p for p in path.split("/") if p]
        if len(raw_parts) == 4 and raw_parts[3] == "assets":
            run_id = unquote(raw_parts[2])
            if _has_traversal_segment([raw_parts[2]]):
                self._send(404, {"error": f"没有这个运行资产：{path}"})
                return
            try:
                assets = self.asset_store.list_assets(run_id)
            except (KeyError, ValueError):
                self._send(404, {"error": f"没有这个运行资产：{path}"})
                return
            self._send(200, {"run_id": run_id, "assets": assets})
        elif len(raw_parts) == 5 and raw_parts[3] == "assets":
            if _has_traversal_segment([raw_parts[2], raw_parts[4]]):
                self._send(404, {"error": f"没有这个运行资产：{path}"})
                return
            run_id = unquote(raw_parts[2])
            key = unquote(raw_parts[4])
            try:
                asset_path = self.asset_store.resolve_asset_path(run_id, key)
            except (KeyError, ValueError):
                self._send(404, {"error": f"没有这个运行资产：{path}"})
                return
            self._send_file(asset_path, inline=True)
        else:
            self._send(404, {"error": f"没有这个路径：{path}"})

    def _send_html(self, html: str, *, set_cookie: Optional[str] = None) -> None:
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if set_cookie:
            self.send_header("Set-Cookie", set_cookie)
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, *, inline: bool = False) -> None:
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type_for(path))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if inline:
            self.send_header("Cache-Control", "no-store")
            if path.suffix.lower() == ".svg":
                self.send_header("Content-Security-Policy", "sandbox")
        else:
            self.send_header("Content-Disposition",
                             f'attachment; filename="{path.name}"')
        self.end_headers()
        self.wfile.write(data)

    def _get_job(self, path: str) -> None:
        parts = [p for p in path.split("/") if p]
        if len(parts) == 2:
            self._send(200, self.service.status(parts[1]))
        elif len(parts) == 3 and parts[2] == "result":
            self._send(200, self.service.result(parts[1]))
        elif len(parts) == 4 and parts[2] == "artifacts":
            # 只放行该任务自己登记的产物，调用方给不了任意路径
            self._send_file(self.service.artifact_path(parts[1], parts[3]))
        else:
            self._send(404, {"error": f"没有这个路径：{path}"})

    def _get_workflow(self, path: str) -> None:
        parts = [p for p in path.split("/") if p]
        if len(parts) == 2:
            self._send(200, self.service.workflow.status(parts[1]))
        elif len(parts) == 4 and parts[2] == "artifacts":
            # 只放行 RunManifest 里登记过的产物，调用方给不了任意路径
            self._send_file(self.service.workflow.artifact_path(parts[1], parts[3]))
        else:
            self._send(404, {"error": f"没有这个路径：{path}"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        try:
            # 只有需要请求体的路由才去读它：cancel 不带 body，
            # 硬读会把一个完全正常的请求判成「请求体为空」。
            if path == "/jobs":
                body = self._read_json()
                pipeline_name = str(body.get("pipeline", ""))
                job_id = self.service.submit(pipeline_name, body.get("task") or {})
                self.event_bus.emit(
                    "job.submitted",
                    {"job_id": job_id, "pipeline": pipeline_name},
                )
                self._send(202, {"job_id": job_id, "status": "queued"})
            elif path == "/workflows":
                body = self._read_json()
                run_id = self.service.workflow.start_parse(
                    str(body.get("project_id") or "default"),
                    str(body.get("dxf") or ""),
                    config=body.get("config") or None)
                self._send(202, {"run_id": run_id, "status": "queued"})
            elif path.startswith("/workflows/") and path.endswith("/confirm"):
                run_id = [p for p in path.split("/") if p][1]
                body = self._read_json()
                self._send(200, self.service.workflow.confirm(
                    run_id, body.get("confirmations") or {}))
            elif path.startswith("/workflows/") and path.endswith("/select"):
                run_id = [p for p in path.split("/") if p][1]
                body = self._read_json()
                self._send(200, self.service.workflow.select(
                    run_id, body.get("selection") or {},
                    basis=str(body.get("basis") or "")))
            elif path.startswith("/workflows/") and path.endswith("/mark-stale"):
                run_id = [p for p in path.split("/") if p][1]
                body = self._read_json()
                self._send(200, self.service.workflow.mark_stale(
                    run_id, str(body.get("reason") or "")))
            elif path.startswith("/workflows/") and path.endswith("/cancel"):
                run_id = [p for p in path.split("/") if p][1]
                body = self._read_optional_json()
                self._send(200, self.service.workflow.cancel(
                    run_id, str(body.get("reason") or "用户请求取消")))
            elif path == "/run":
                body = self._read_json()
                pipeline_name = str(body.get("pipeline", ""))
                result = self.service.run_sync(pipeline_name, body.get("task") or {})
                self.event_bus.emit(
                    "job.completed",
                    {
                        "job_id": result.get("job_id"),
                        "pipeline": pipeline_name,
                        "ok": result.get("ok"),
                        "completed": result.get("completed"),
                    },
                )
                self._send(200, result)
            elif path == "/import-dxf":
                body = self._read_json()
                # 走动作注册表（与 CLI / agent 同一条路）。HTTP 契约不变：入参出参形状照旧
                self._send(200, call_command("service.import_dxf_b64", {
                    "filename": str(body.get("filename") or "drawing.dxf"),
                    "content_base64": str(body.get("content_base64") or ""),
                    "config": body.get("config") or None}))
            elif path == "/assemble-report":
                body = self._read_json()
                self._send(200, call_command("report.assemble_from_pdf", {
                    "report_pdf": str(body.get("report_pdf") or ""),
                    "criteria": body.get("criteria") or None,
                    "criteria_path": str(body.get("criteria_path") or "") or None,
                    "price": body.get("price") or None,
                    "images": body.get("images") or None,
                    "project_name": str(body.get("project_name") or "会议室照明设计")}))
            elif path.startswith("/jobs/") and path.endswith("/cancel"):
                job_id = [p for p in path.split("/") if p][1]
                cancelled = self.service.cancel(job_id)
                self.event_bus.emit(
                    "job.cancelled",
                    {
                        "job_id": job_id,
                        "status": cancelled.get("status"),
                        "message": cancelled.get("message"),
                    },
                )
                self._send(200, cancelled)
            elif path == "/api/proposals":
                body = self._read_json()
                proposal = self.proposals.create_proposal(
                    slot_key=body.get("slot_key"),
                    room_id=body.get("room_id"),
                    run_id=body.get("run_id"),
                    title=str(body.get("title") or ""),
                    summary=str(body.get("summary") or ""),
                    source=str(body.get("source") or "ai"),
                    patch=body.get("patch"),
                    intent_text=body.get("intent_text"),
                    current_state=body.get("current_state"),
                    metrics_diff=body.get("metrics_diff"),
                    assets=body.get("assets"),
                    base_rev=body.get("base_rev"),
                )
                self.event_bus.emit(
                    "proposal.created",
                    {
                        "proposal_id": proposal["proposal_id"],
                        "slot_key": proposal["slot_key"],
                        "room_id": proposal.get("room_id"),
                        "title": proposal.get("title"),
                        "status": proposal.get("status"),
                        "base_rev": proposal.get("base_rev"),
                        "base_rev_label": proposal.get("base_rev_label"),
                    },
                    run_id=proposal.get("run_id"),
                )
                self._send(201, proposal)
            elif path == "/api/proposals/undo":
                if not self._require_human_auth(drain=True):
                    return
                body = self._read_json()
                slot_key = str(body.get("slot_key") or "").strip()
                if not slot_key:
                    raise ValueError("缺少必填字段 slot_key")
                res = self.proposals.undo_slot(slot_key, note=str(body.get("note") or ""))
                self.event_bus.emit(
                    "proposal.undone",
                    {
                        "slot_key": slot_key,
                        "undone_proposal_id": res.get("undone_proposal_id"),
                        "restored_from_rev": res.get("restored_from_rev"),
                        "rev": res.get("rev"),
                        "rev_label": res.get("rev_label"),
                    },
                )
                self._send(200, res)
            elif path.startswith("/api/proposals/") and path.endswith("/accept"):
                if not self._require_human_auth(drain=True):
                    return
                parts = [p for p in path.split("/") if p]
                if len(parts) != 4:
                    self._send(404, {"error": f"没有这个路径：{path}"})
                    return
                proposal_id = unquote(parts[2])
                body = self._read_optional_json()
                exp_raw = body.get("expected_base_rev")
                expected_base_rev = int(exp_raw) if exp_raw is not None else None
                force_override = bool(body.get("force_override", False))
                try:
                    res = self.proposals.accept_proposal(
                        proposal_id,
                        expected_base_rev=expected_base_rev,
                        note=str(body.get("note") or ""),
                        force_override=force_override,
                    )
                except StaleConflictError as exc:
                    self._send(409, exc.to_dict())
                    return
                self.event_bus.emit(
                    "proposal.accepted",
                    {
                        "proposal_id": proposal_id,
                        "slot_key": res["slot"]["slot_key"],
                        "prev_rev": res["prev_rev"],
                        "new_rev": res["new_rev"],
                        "new_rev_label": res["new_rev_label"],
                        "forced_override": res.get("forced_override", False),
                        "overridden_from_rev": res.get("overridden_from_rev"),
                    },
                    run_id=res["proposal"].get("run_id"),
                )
                self._send(200, res)
            elif path.startswith("/api/proposals/") and path.endswith("/reject"):
                if not self._require_human_auth(drain=True):
                    return
                parts = [p for p in path.split("/") if p]
                if len(parts) != 4:
                    self._send(404, {"error": f"没有这个路径：{path}"})
                    return
                proposal_id = unquote(parts[2])
                body = self._read_optional_json()
                proposal = self.proposals.reject_proposal(
                    proposal_id,
                    note=str(body.get("note") or ""),
                )
                self.event_bus.emit(
                    "proposal.rejected",
                    {
                        "proposal_id": proposal_id,
                        "slot_key": proposal["slot_key"],
                        "status": proposal["status"],
                    },
                    run_id=proposal.get("run_id"),
                )
                self._send(200, proposal)
            elif path == "/api/settings":
                if not self._require_human_auth(drain=True):
                    return
                body = self._read_json()
                with self.settings_lock:
                    for key in ("provider", "model", "base_url"):
                        if key in body and body[key] is not None:
                            self.settings_state[key] = str(body[key])
                    if "api_key" in body and body["api_key"] is not None:
                        incoming_key = str(body["api_key"])
                        current_masked = mask_secret(str(self.settings_state.get("api_key") or ""))
                        if incoming_key and incoming_key != current_masked:
                            self.settings_state["api_key"] = incoming_key
                    self._send(200, sanitize_settings(self.settings_state))
            elif path == "/api/commands/call":
                body = self._read_json()
                cmd_id = str(body.get("command") or "").strip()
                if not cmd_id:
                    raise ValueError("缺少必填字段 command")
                if not is_read_only_command(cmd_id) and not self._require_human_auth(drain=False):
                    return
                params = body.get("params") if body.get("params") is not None else {}
                if not isinstance(params, dict):
                    raise ValueError("字段 params 必须是 JSON 对象")
                res = call_command(cmd_id, params)
                self._send(200, {"ok": True, "command": cmd_id, "result": res})
            else:
                self._drain_body(int(self.headers.get("Content-Length") or 0))
                self._send(404, {"error": f"没有这个路径：{path}"})
        except ValueError as exc:      # 含 CommandError（注册表参数错）→ 400
            self._send(400, {"error": str(exc)})
        except KeyError as exc:
            self._send(404, {"error": str(exc)})
        except RuntimeError as exc:
            self._send(409, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            self._send(500, {"error": f"{type(exc).__name__}: {exc}"})

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Allow", "GET, POST, OPTIONS")
        self.end_headers()


def create_server(service: PlatformService, host: str = "127.0.0.1", port: int = 8765,
                  allow_remote: bool = False,
                  max_body_bytes: int = MAX_BODY_BYTES) -> ThreadingHTTPServer:
    """建一个服务实例。port=0 表示由系统分配（测试用）。

    host 不是回环地址时必须显式 allow_remote=True —— 这个接口没有鉴权，
    默认绑出去等于把「按路径读文件」的能力开放给整个网段。
    """
    if host not in LOOPBACK_HOSTS and not allow_remote:
        raise ValueError(
            f"拒绝绑定到非回环地址 {host!r}：本接口没有鉴权。"
            f"确实要对外暴露就显式传 allow_remote=True，并自行加反向代理与鉴权。"
        )

    if service.state_root is not None:
        state_root = Path(service.state_root)
        event_bus = service.workflow.events
        asset_store = service.workflow.assets
    else:
        state_root = Path(tempfile.mkdtemp(prefix="optiflow_api_"))
        event_bus = EventBus(state_root)
        asset_store = RunAssetStore(state_root)

    human_auth = HumanApprovalGuard()
    proposals = ProposalStore(state_root)
    settings_state = dict(_DEFAULT_SETTINGS)
    settings_lock = threading.RLock()
    shutdown_event = threading.Event()

    handler = type(
        "_BoundHandler",
        (_Handler,),
        {
            "service": service,
            "max_body_bytes": max_body_bytes,
            "human_auth": human_auth,
            "event_bus": event_bus,
            "asset_store": asset_store,
            "proposals": proposals,
            "settings_state": settings_state,
            "settings_lock": settings_lock,
            "shutdown_event": shutdown_event,
        },
    )
    server = ThreadingHTTPServer((host, port), handler)
    server.human_auth = human_auth  # type: ignore[attr-defined]
    server.event_bus = event_bus  # type: ignore[attr-defined]
    server.asset_store = asset_store  # type: ignore[attr-defined]
    server.proposals = proposals  # type: ignore[attr-defined]
    server.settings_state = settings_state  # type: ignore[attr-defined]
    server.settings_lock = settings_lock  # type: ignore[attr-defined]
    server.shutdown_event = shutdown_event  # type: ignore[attr-defined]

    orig_shutdown = server.shutdown

    def _shutdown_with_event() -> None:
        shutdown_event.set()
        orig_shutdown()

    server.shutdown = _shutdown_with_event  # type: ignore[method-assign]
    return server


def serve_in_thread(service: PlatformService, host: str = "127.0.0.1", port: int = 0,
                    ) -> Tuple[ThreadingHTTPServer, threading.Thread, str]:
    """后台起服务，返回 (server, thread, base_url)。测试与内嵌用。"""
    server = create_server(service, host=host, port=port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    bound_host, bound_port = server.server_address[:2]
    return server, thread, f"http://{bound_host}:{bound_port}"


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m optiflow.api",
                                     description="光枢/OptiFlow HTTP 接口（本机工具接口，无鉴权）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--allow-remote", action="store_true",
                        help="允许绑定非回环地址（危险：无鉴权）")
    args = parser.parse_args(argv)

    from optiflow.home import resolve as _resolve_home

    service = build_default_service(output_root=_resolve_home())
    server = create_server(service, host=args.host, port=args.port,
                           allow_remote=args.allow_remote)
    print(f"光枢 / OptiFlow 接口已启动：http://{args.host}:{args.port}")
    print("  可调：GET /capabilities  /pipelines  POST /run  /jobs  ...")
    print("  注意：本接口没有鉴权，仅供本机使用。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
