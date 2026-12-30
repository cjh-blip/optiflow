"""工作流服务：把「一次运行」从提交到交付串起来。

为什么单独一层，不塞进 PlatformService：

- PlatformService 负责「纯计算 + 任务快照」：给一个 TaskSpec，跑一条流水线。
  它不应该知道人工确认、真机 executor、交付清单这些带副作用的阶段。
- WorkflowService 负责「业务阶段」：解析 → 确认 → 选灯 → 生成实算输入 →
  真机结果 → 交付。每个阶段都写进 RunManifest，失败、取消、中断都留下痕迹。

阶段 A 先落「解析 + 确认」这一段：解析在后台线程里跑，所以解析期间也能取消；
确认是显式动作，不允许把「没确认」当成「默认确认」。后面的阶段由 B/C/D 接上，
接口形状不变。

取消的诚实说明：解析阶段的取消发生在导入前后，停不下正在跑的那一次解析调用；
真机阶段的取消要 executor 自己实现。界面拿到的是「已请求取消」与最终
「已取消」两种状态，不假装瞬间中断。
"""
from __future__ import annotations

import base64
import json
import os
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, TYPE_CHECKING

from .event_bus import EventBus
from .run_assets import RunAssetStore
from .run_manifest import (
    ManifestError,
    ManifestStore,
    QuantityMismatch,
    RunManifest,
    STAGE_ORDER,
    SelectionSnapshot,
    WorkflowStage,
    fingerprint_of,
)

if TYPE_CHECKING:  # 只用于类型；运行时避免 service → workflow 的循环 import
    from .service import PlatformService


class WorkflowService:
    """一次运行一个清单；阶段推进与证据登记都走这里。"""

    def __init__(self, platform: "PlatformService", *,
                 state_root: Optional[Path | str] = None) -> None:
        self.platform = platform
        root = state_root if state_root is not None else platform.state_root
        if root is None:
            raise ValueError(
                "工作流需要业务根（state_root）：运行清单与产物必须有落点")
        self.state_root = Path(root)
        self.store = ManifestStore(self.state_root)
        self.events = EventBus(self.state_root)
        self.assets = RunAssetStore(self.state_root)
        self._lock = threading.RLock()
        self._cancel_events: Dict[str, threading.Event] = {}
        #: 启动时被认成中断的运行。不是清理，是认账。
        self.interrupted_runs: List[str] = self.store.reap_interrupted()

    # ------------------------------------------------------------ 查询
    def get(self, run_id: str) -> RunManifest:
        try:
            return self.store.load(run_id)
        except ManifestError as exc:
            if exc.code == "missing":
                raise KeyError(f"未知运行 {run_id}") from None
            raise ValueError(str(exc)) from None

    def status(self, run_id: str) -> Dict[str, Any]:
        return self.get(run_id).to_dict()

    def list_runs(self, project_id: Optional[str] = None) -> List[Dict[str, Any]]:
        return [m.to_dict() for m in self.store.list(project_id)]

    # ------------------------------------------------------------ 创建
    def create_run(self, project_id: str, input_payload: Dict[str, Any], *,
                   confirmations: Optional[Dict[str, Any]] = None) -> RunManifest:
        if not str(project_id or "").strip():
            raise ValueError("project_id 不能为空")
        manifest = RunManifest(
            run_id=f"run-{uuid.uuid4().hex[:10]}",
            project_id=str(project_id),
            pid=os.getpid(),
            input=dict(input_payload),
            input_fingerprint=fingerprint_of(input_payload),
            confirmations=dict(confirmations or {}),
            confirmation_fingerprint=(
                fingerprint_of(confirmations, namespace="confirmations")
                if confirmations is not None else None),
        )
        with self._lock:
            self.store.save(manifest)
        self.events.emit(
            "workflow.created",
            {
                "project_id": manifest.project_id,
                "stage": manifest.stage.value,
                "status": manifest.status.value,
                "input_fingerprint": manifest.input_fingerprint,
            },
            run_id=manifest.run_id,
        )
        return manifest

    def record_action(
        self,
        run_id: str,
        *,
        stage: str | WorkflowStage | None = None,
        note: str = "",
        artifacts: Optional[List[Dict[str, Any]]] = None,
        details: Optional[Dict[str, Any]] = None,
        receipt: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """同步动作落账：阶段只前进、产物同名不覆盖、回执照写。

        为什么需要它：``/api/parse`` 这类同步动作不经过 ``start_parse`` 的后台
        线程，但界面要拿同一个 run_id 与 manifest_stage。阶段推进和证据登记
        仍归清单，不能由 HTTP 层自己拼一个状态。

        - ``stage`` 只接受七阶段之一；同阶段或更早的阶段是幂等 no-op。
        - 同名产物已登记时跳过（重复点击不报错，也不换文件）。
        - 终态运行不再落任何新证据；调用方应先开新运行。
        """
        target = WorkflowStage(stage) if isinstance(stage, str) else stage

        def apply(manifest: RunManifest) -> None:
            if manifest.terminal:
                return
            if target is not None and \
                    STAGE_ORDER.index(target) > STAGE_ORDER.index(manifest.stage):
                manifest.advance(target, note or f"动作推进到 {target.value}")
            if details:
                manifest.details.update(details)
            for item in artifacts or []:
                key = str(item.get("key") or "").strip()
                path = item.get("path")
                if not key or not path:
                    continue
                if manifest.artifact(key) is not None:
                    continue
                manifest.add_artifact(
                    key, path,
                    source=item.get("source") or "other",
                    step=str(item.get("step") or ""),
                )
            if receipt:
                manifest.record_receipt(
                    str(receipt.get("action") or "action"),
                    bool(receipt.get("ok")),
                    str(receipt.get("detail") or ""),
                    raw=dict(receipt.get("raw") or {}),
                )

        return self._mutate(run_id, apply).to_dict()

    # ------------------------------------------------------------ 解析阶段
    def start_parse(self, project_id: str, dxf_path: str | Path, *,
                    config: Optional[Dict[str, Any]] = None) -> str:
        """提交一次 DXF 解析。立刻返回 run_id，解析在后台线程里跑。

        解析是工作流的第一段，不是「提交前的准备动作」：把它放进工作流，
        取消才能落到解析阶段，界面也能看到「正在解析」而不是「一直排队」。
        """
        path = Path(dxf_path).expanduser()
        if not path.is_file():
            raise ValueError(f"DXF 不存在或不是文件：{path}")
        path = path.resolve()
        manifest = self.create_run(project_id, {
            "kind": "dxf",
            "path": str(path),
            "filename": path.name,
            "config": dict(config or {}),
        })
        event = threading.Event()
        with self._lock:
            self._cancel_events[manifest.run_id] = event
        threading.Thread(
            target=self._parse_run,
            args=(manifest.run_id, path, dict(config or {}), event),
            daemon=True,
            name=f"optiflow-parse-{manifest.run_id}",
        ).start()
        return manifest.run_id

    def _parse_run(self, run_id: str, path: Path,
                   config: Dict[str, Any], event: threading.Event) -> None:
        try:
            self._mutate(run_id, lambda m: m.mark_running())
            if event.is_set():
                self._mutate(run_id, lambda m: m.cancel("解析开始前已请求取消"))
                return
            raw = path.read_bytes()
            content = base64.b64encode(raw).decode("ascii")
            result = self.platform.import_dxf(path.name, content, config or None)
            if event.is_set():
                self._mutate(run_id, lambda m: m.cancel("解析完成时收到取消"))
                return

            ir_path = self.store.write_artifact(
                run_id, "ir",
                json.dumps(result.get("ir") or {}, ensure_ascii=False,
                           indent=2).encode("utf-8"))
            details = {
                "summary": result.get("summary") or {},
                "checks": result.get("checks") or [],
                "rooms": result.get("rooms") or [],
                "config_source": result.get("config_source"),
            }

            def apply(manifest: RunManifest) -> None:
                manifest.add_artifact("ir", ir_path, source="input", step="parse")
                manifest.details["parse"] = details
                manifest.advance(WorkflowStage.PARSED, "DXF 解析完成")
                manifest.record_receipt(
                    "parse", bool(result.get("ok")),
                    detail=f"{details['summary'].get('rooms', 0)} 个房间",
                    raw={"checks": details["checks"]})

            self._mutate(run_id, apply)
        except Exception as exc:  # noqa: BLE001 - 后台线程不能把异常吞进黑洞
            message = f"{type(exc).__name__}: {exc}"
            self._mutate(run_id, lambda m: m.fail(message))
        finally:
            with self._lock:
                self._cancel_events.pop(run_id, None)

    # ------------------------------------------------------------ 确认阶段
    def confirm(self, run_id: str,
                confirmations: Optional[Dict[str, Any]] = None,
                *, allow_existing: bool = False) -> Dict[str, Any]:
        """保存用户确认快照，进入 confirmed。

        只允许在 parsed 或更早的 confirmed 上调用：已经选灯/进真机之后再改确认，
        下游产物就不再属于这次确认，必须开新运行，不能原地覆盖。

        allow_existing=True 只给自动流水线用：如果用户已经手工确认，复用那份
        确认，不覆盖、不抛错；否则自动线程会把整条运行打成 failed。
        """
        payload = dict(confirmations or {})

        def apply(manifest: RunManifest) -> None:
            if manifest.terminal:
                raise ValueError(
                    f"运行 {run_id} 已是终态 {manifest.status.value}，不能确认")
            if manifest.stage is WorkflowStage.QUEUED:
                raise ValueError(
                    f"运行 {run_id} 还没解析完，不能确认（当前 {manifest.stage.value}）")
            if manifest.stage is WorkflowStage.CONFIRMED:
                if manifest.confirmations == payload or allow_existing:
                    return
                raise ValueError(
                    f"运行 {run_id} 已确认过；要改确认请开新运行，"
                    f"否则下游产物会与确认快照对不上")
            if manifest.stage is not WorkflowStage.PARSED:
                raise ValueError(
                    f"运行 {run_id} 已进入 {manifest.stage.value}，"
                    f"不能再改确认；请开新运行")
            manifest.confirmations = payload
            manifest.confirmation_fingerprint = fingerprint_of(
                payload, namespace="confirmations")
            manifest.advance(WorkflowStage.CONFIRMED, "用户确认解析结果")
            manifest.record_receipt(
                "confirm", True,
                detail=f"确认了 {len(payload)} 项" if payload else "确认（无附加项）")

        return self._mutate(run_id, apply).to_dict()

    # ------------------------------------------------------------ 选灯
    def select(self, run_id: str, selection: SelectionSnapshot | Dict[str, Any],
               *, basis: str = "") -> Dict[str, Any]:
        """记录选灯快照。IES 路径必须存在，sha256 必须与文件一致。

        这一步之后，STF/落灯/报告都引这份快照，不再回灯库查。
        """
        snap = (selection if isinstance(selection, SelectionSnapshot)
                else SelectionSnapshot.model_validate(selection))
        if not snap.items:
            raise ValueError("选灯快照不能为空：至少一款灯")
        snap.validate_layout()
        if not basis and not snap.basis:
            basis = "外部给定灯位" if snap.layout_source == "external" else "算法建议灯位"
        for item in snap.items:
            if not item.ies_path:
                continue
            path = Path(item.ies_path)
            if not path.is_file():
                raise ValueError(f"IES 文件不存在：{path}")
            from .fsutil import sha256_file

            digest = sha256_file(path)
            if item.ies_sha256 and item.ies_sha256 != digest:
                raise ValueError(
                    f"IES 文件哈希与快照不一致：{path}；"
                    f"快照 {item.ies_sha256[:12]}… 实际 {digest[:12]}…")
            item.ies_sha256 = digest

        def apply(manifest: RunManifest) -> None:
            manifest.select(snap, basis=basis)

        return self._mutate(run_id, apply).to_dict()

    # ------------------------------------------------------------ 实算与 stale
    def record_real_results(self, run_id: str, *, actual_count: int,
                            metrics: Optional[Dict[str, Any]] = None,
                            report_path: Optional[str | Path] = None,
                            evo_path: Optional[str | Path] = None,
                            note: str = "") -> Dict[str, Any]:
        """记录 DIALux 实算结果。``evo_path`` 给最终工程，与 PDF 一起登记同源。"""
        pending: List[tuple[str, Dict[str, Any]]] = []
        caught_exc: Optional[QuantityMismatch] = None
        result: Optional[Dict[str, Any]] = None
        with self._lock:
            manifest = self.store.load(run_id)
            prev_stage = manifest.stage
            prev_status = manifest.status
            prev_receipt_count = len(manifest.receipts)
            try:
                manifest.record_real_results(
                    actual_count=actual_count, metrics=metrics,
                    report_path=report_path, evo_path=evo_path, note=note)
            except QuantityMismatch as exc:
                # 失败也是结果：先把 failed 状态落盘，再把异常交给调用方。
                self.store.save(manifest)
                pending = self._collect_mutation_events(
                    prev_stage, prev_status, prev_receipt_count, manifest)
                caught_exc = exc
            else:
                self.store.save(manifest)
                pending = self._collect_mutation_events(
                    prev_stage, prev_status, prev_receipt_count, manifest)
                result = manifest.to_dict()
        self._emit_events(run_id, pending)
        if caught_exc is not None:
            raise caught_exc
        assert result is not None
        return result

    def deliver(self, run_id: str, note: str = "") -> Dict[str, Any]:
        def apply(manifest: RunManifest) -> None:
            manifest.deliver(note)

        return self._mutate(run_id, apply).to_dict()

    def attach_job(self, run_id: str, job_id: str) -> Dict[str, Any]:
        """把壳侧流水线 job 挂到这次运行上。解析完成后才调用。"""
        def apply(manifest: RunManifest) -> None:
            if manifest.terminal:
                return
            manifest.details["job_id"] = str(job_id)
            manifest.record_receipt("submit", True, detail=str(job_id))

        return self._mutate(run_id, apply).to_dict()

    def sync_job(self, run_id: str, snapshot: Dict[str, Any]) -> Dict[str, Any]:
        """把 job 的进度/终态同步回清单。

        done 只推进到 inputs_ready：plan + STF 是「生成实算输入」，还没有 DIALux 实算，
        不能因此把 stage 推到 real_results 或 delivered。
        """
        status = str(snapshot.get("status") or "")
        brief = {k: snapshot.get(k) for k in
                 ("job_id", "status", "stage", "percent", "message", "error")}

        def apply(manifest: RunManifest) -> None:
            manifest.details["job"] = brief
            if manifest.terminal:
                return
            if status == "done":
                if manifest.stage in (WorkflowStage.CONFIRMED, WorkflowStage.SELECTED):
                    manifest.advance(WorkflowStage.INPUTS_READY, "流水线完成，实算输入已生成")
                manifest.record_receipt(
                    "pipeline", True,
                    detail=f"{snapshot.get('message') or '完成'}")
            elif status == "failed":
                manifest.fail(str(snapshot.get("error") or snapshot.get("message") or "流水线失败"))
            elif status == "cancelled":
                manifest.cancel(str(snapshot.get("message") or "流水线取消"))

        return self._mutate(run_id, apply).to_dict()

    def begin_activity(self, run_id: str, action: str = "",
                       job_id: str = "") -> Dict[str, Any]:
        """动作开始：标回 RUNNING + 留「在途」标记（死在中间时重启能认出来）。"""
        def apply(manifest: RunManifest) -> None:
            manifest.begin_activity(action, job_id)

        return self._mutate(run_id, apply).to_dict()

    def end_activity(self, run_id: str, note: str = "") -> Dict[str, Any]:
        """动作收尾：清标记，没在跑就回 READY。"""
        def apply(manifest: RunManifest) -> None:
            manifest.end_activity(note)

        return self._mutate(run_id, apply).to_dict()

    def mark_stale(self, run_id: str, reason: str) -> Dict[str, Any]:
        def apply(manifest: RunManifest) -> None:
            manifest.mark_stale(reason)

        return self._mutate(run_id, apply).to_dict()

    def fail(self, run_id: str, error: str) -> Dict[str, Any]:
        def apply(manifest: RunManifest) -> None:
            manifest.fail(error)

        return self._mutate(run_id, apply).to_dict()

    # ------------------------------------------------------------ A2 断点续跑
    def reopen_for_resume(
        self,
        run_id: str,
        *,
        reason: str = "",
        allow_failed: bool = False,
    ) -> Dict[str, Any]:
        """显式把 interrupted / ready（或显式允许的 failed）重开为 ready，记审计回执。"""
        def apply(manifest: RunManifest) -> None:
            manifest.reopen_for_resume(reason=reason, allow_failed=allow_failed)

        return self._mutate(run_id, apply).to_dict()

    def plan_resume(self, run_id: str, *, pdf_gate=None) -> Dict[str, Any]:
        """只读核查产物与 .evo 容器硬证据，返回五步续跑计划（不改 manifest）。"""
        from .resume import inspect_resume_state

        manifest = self.get(run_id)
        art_dir = self.store.artifact_dir(run_id)
        return inspect_resume_state(manifest, art_dir, pdf_gate=pdf_gate)

    def resume(
        self,
        run_id: str,
        executor: Callable[[str, Dict[str, Any]], Optional[Dict[str, Any]]],
        *,
        dry_run: bool = False,
        allow_failed: bool = False,
        pdf_gate=None,
    ) -> Dict[str, Any]:
        """执行 A2 五步产物级断点续跑（支持 dry_run 预览）。"""
        from .resume import execute_resume

        return execute_resume(
            self,
            run_id,
            executor,
            dry_run=dry_run,
            allow_failed=allow_failed,
            pdf_gate=pdf_gate,
        )

    # ------------------------------------------------------------ 取消
    def cancel(self, run_id: str, reason: str = "用户请求取消") -> Dict[str, Any]:
        """请求取消。解析中会在导入前后停下；停在确认门时立即取消。"""
        with self._lock:
            event = self._cancel_events.get(run_id)
            if event is not None:
                event.set()

        def apply(manifest: RunManifest) -> None:
            if manifest.terminal:
                return
            manifest.cancel(reason)

        return self._mutate(run_id, apply).to_dict()

    # ------------------------------------------------------------ 产物
    def artifact_path(self, run_id: str, key: str) -> Path:
        """只放行清单里登记过的产物；文件变了也不放行。

        路径穿越在结构上不可能：调用方给的是 key，不是路径。
        哈希不一致说明文件被换过或写坏了，宁可 409 也不把错的当对的发出去。
        """
        manifest = self.get(run_id)
        ref = manifest.artifact(key)
        if ref is None:
            raise KeyError(
                f"运行 {run_id} 没有名为 {key!r} 的产物；实际有：{manifest.artifact_keys}")
        path = Path(ref.path)
        if not path.is_file():
            raise KeyError(f"产物 {key!r} 已登记但文件不在：{path}")
        from .fsutil import sha256_file

        if sha256_file(path) != ref.sha256:
            raise ValueError(
                f"产物 {key!r} 的哈希与清单不一致：文件被改动或写坏了，"
                f"不能当作本次运行的结果发出去")
        return path

    # ------------------------------------------------------------ 内部
    @staticmethod
    def _collect_mutation_events(
        prev_stage: WorkflowStage,
        prev_status: Any,
        prev_receipt_count: int,
        manifest: RunManifest,
    ) -> List[tuple[str, Dict[str, Any]]]:
        pending: List[tuple[str, Dict[str, Any]]] = []
        if manifest.stage != prev_stage:
            pending.append((
                "workflow.stage",
                {
                    "from": prev_stage.value,
                    "to": manifest.stage.value,
                    "stage": manifest.stage.value,
                    "status": manifest.status.value,
                },
            ))
        if manifest.status != prev_status:
            pending.append((
                "workflow.status",
                {
                    "from": prev_status.value,
                    "to": manifest.status.value,
                    "stage": manifest.stage.value,
                    "status": manifest.status.value,
                    "error": manifest.error,
                },
            ))
        for receipt in manifest.receipts[prev_receipt_count:]:
            pending.append((
                "workflow.receipt",
                {
                    "action": receipt.action,
                    "ok": receipt.ok,
                    "detail": receipt.detail,
                    "raw": dict(receipt.raw),
                    "at": receipt.at.isoformat(),
                },
            ))
        return pending

    def _emit_events(self, run_id: str,
                     pending: List[tuple[str, Dict[str, Any]]]) -> None:
        for event_type, payload in pending:
            self.events.emit(event_type, payload, run_id=run_id)

    def _mutate(self, run_id: str,
                fn: Callable[[RunManifest], Any]) -> RunManifest:
        """读最新清单 → 改 → 原子写。所有状态变更都走这里，避免两处各写半份。"""
        with self._lock:
            manifest = self.store.load(run_id)
            prev_stage = manifest.stage
            prev_status = manifest.status
            prev_receipt_count = len(manifest.receipts)
            fn(manifest)
            self.store.save(manifest)
            pending = self._collect_mutation_events(
                prev_stage, prev_status, prev_receipt_count, manifest)
        self._emit_events(run_id, pending)
        return manifest


__all__ = ["WorkflowService"]
