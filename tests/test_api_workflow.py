"""工作流的传输层：HTTP 与动作注册表必须落到同一套语义。

钉住三件：
1. POST /workflows 立刻返回 run_id，GET 能看到 parsed 与产物；
2. 确认与取消走 HTTP 也是同一份 RunManifest；
3. 产物下载只认清单里的 key，不认任意路径。
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest

import optiflow.commands as commands
from optiflow.api import serve_in_thread
from optiflow.service import PlatformService, build_default_registry

FIXTURES = Path(__file__).resolve().parent / "fixtures"
TERMINAL = ("done", "failed", "cancelled", "interrupted")


def _service(tmp_path: Path) -> PlatformService:
    return PlatformService(build_default_registry(tmp_path), state_root=tmp_path)


def _post(url: str, payload: Dict[str, Any] | None = None) -> Tuple[int, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else b""
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _get(url: str) -> Tuple[int, Any]:
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            body = resp.read()
            try:
                return resp.status, json.loads(body.decode("utf-8"))
            except ValueError:
                return resp.status, body
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _wait(base: str, run_id: str, *, until, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict | None = None
    while time.monotonic() < deadline:
        status, snap = _get(f"{base}/workflows/{run_id}")
        assert status == 200, snap
        last = snap
        if until(snap) or snap["status"] in TERMINAL:
            return snap
        time.sleep(0.02)
    raise AssertionError(f"运行 {run_id} 没到预期状态，最后：{last}")


@pytest.fixture()
def live(tmp_path: Path):
    service = _service(tmp_path)
    server, _thread, base = serve_in_thread(service, port=0)
    try:
        yield service, base
    finally:
        server.shutdown()
        server.server_close()


def test_http_workflow_parse_confirm_and_artifact(live) -> None:
    service, base = live
    cfg = json.loads((FIXTURES / "sample_parse_config.json").read_text(encoding="utf-8"))

    status, payload = _post(f"{base}/workflows", {
        "project_id": "p1", "dxf": str(FIXTURES / "sample_room.dxf"), "config": cfg})
    assert status == 202, payload
    run_id = payload["run_id"]

    snap = _wait(base, run_id, until=lambda s: s["stage"] == "parsed")
    assert snap["status"] == "running"
    assert snap["artifacts"][0]["key"] == "ir"

    # 列表按项目过滤
    status, listing = _get(f"{base}/workflows?project_id=p1")
    assert status == 200
    assert [r["run_id"] for r in listing["runs"]] == [run_id]

    # 确认
    status, confirmed = _post(f"{base}/workflows/{run_id}/confirm",
                              {"confirmations": {"rooms": {"r1": True}}})
    assert status == 200, confirmed
    assert confirmed["stage"] == "confirmed"

    # 选灯快照
    status, selected = _post(f"{base}/workflows/{run_id}/select", {
        "selection": {"items": [{"count": 4, "sku": "TEST-36W",
                                   "name": "测试面板灯", "rated_power_w": 36,
                                   "cct_k": 4000, "ra": 80}]},
        "basis": "HTTP 测试"})
    assert status == 200, selected
    assert selected["stage"] == "selected"
    assert selected["selection_fingerprint"]

    status, stale = _post(f"{base}/workflows/{run_id}/mark-stale",
                          {"reason": "criteria_changed"})
    assert status == 200, stale
    assert stale["stale_reasons"] == ["criteria_changed"]

    # 产物下载：只认清单里的 key
    status, raw = _get(f"{base}/workflows/{run_id}/artifacts/ir")
    assert status == 200
    ir = raw if isinstance(raw, dict) else json.loads(raw.decode("utf-8"))
    assert ir["storeys"][0]["spaces"]

    status, payload = _get(f"{base}/workflows/{run_id}/artifacts/../evil")
    assert status == 404

    # 取消
    status, cancelled = _post(f"{base}/workflows/{run_id}/cancel")
    assert status == 200, cancelled
    assert cancelled["status"] == "cancelled"


def test_http_unknown_run_is_404(live) -> None:
    _service_, base = live
    status, payload = _get(f"{base}/workflows/run-nope")
    assert status == 404
    assert "未知运行" in payload["error"]


def test_commands_share_the_same_contract(live, monkeypatch) -> None:
    service, _base = live
    monkeypatch.setattr(commands, "_SERVICE", service)
    cfg = json.loads((FIXTURES / "sample_parse_config.json").read_text(encoding="utf-8"))

    started = commands.call("workflow.start_parse", {
        "project_id": "p1", "dxf": str(FIXTURES / "sample_room.dxf"), "config": cfg})
    assert started["run_id"]
    assert started["status"] == "queued"

    _wait_commands(service, started["run_id"])
    snap = commands.call("workflow.status", {"run_id": started["run_id"]})
    assert snap["stage"] == "parsed"

    confirmed = commands.call("workflow.confirm", {
        "run_id": started["run_id"], "confirmations": {"rooms": {"r1": True}}})
    assert confirmed["stage"] == "confirmed"

    art = commands.call("workflow.artifact", {
        "run_id": started["run_id"], "key": "ir"})
    assert Path(art["path"]).is_file()
    assert len(art["sha256"]) == 64


def _wait_commands(service: PlatformService, run_id: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict | None = None
    while time.monotonic() < deadline:
        last = service.workflow.status(run_id)
        if last["stage"] == "parsed" or last["status"] in TERMINAL:
            return last
        time.sleep(0.02)
    raise AssertionError(f"运行 {run_id} 没到 parsed，最后：{last}")
