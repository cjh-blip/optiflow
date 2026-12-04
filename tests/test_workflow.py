"""工作流第一段：解析 → 确认，取消在解析阶段也要生效。

钉住五件：
1. 解析真的产出 IR 产物，清单里有 bytes + sha256；
2. 确认是显式动作，改确认必须开新运行；
3. 解析中能取消，停在确认门也能取消；
4. 产物被换过就不发出去（哈希对不上宁可报错）；
5. 重启后上次在途运行变 interrupted，不装还能轮询。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from optiflow.run_manifest import (
    ManifestStore,
    QuantityMismatch,
    RunManifest,
    SelectionItem,
    SelectionPlacement,
    SelectionSnapshot,
    WorkflowStage,
)
from optiflow.service import PlatformService, build_default_registry
from optiflow.workflow import WorkflowService

FIXTURES = Path(__file__).resolve().parent / "fixtures"
TERMINAL = ("done", "failed", "cancelled", "interrupted")


def _service(tmp_path: Path) -> PlatformService:
    return PlatformService(build_default_registry(tmp_path), state_root=tmp_path)


def _wait(service: PlatformService, run_id: str, *,
          until, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict | None = None
    while time.monotonic() < deadline:
        last = service.workflow.status(run_id)
        if until(last):
            return last
        if last["status"] in TERMINAL:
            return last
        time.sleep(0.01)
    raise AssertionError(f"运行 {run_id} 在 {timeout}s 内没到预期状态，最后：{last}")


def _parse(service: PlatformService, project_id: str = "p1") -> str:
    cfg = json.loads((FIXTURES / "sample_parse_config.json").read_text(encoding="utf-8"))
    return service.workflow.start_parse(
        project_id, FIXTURES / "sample_room.dxf", config=cfg)


# ---------------------------------------------------------------- 解析

def test_parse_reaches_parsed_with_ir_artifact(tmp_path) -> None:
    service = _service(tmp_path)
    run_id = _parse(service)
    snap = _wait(service, run_id, until=lambda s: s["stage"] == "parsed")

    assert snap["status"] == "running", snap
    assert snap["stage"] == "parsed"
    assert snap["details"]["parse"]["summary"]["rooms"] == 1
    assert snap["artifacts"], "解析完没有登记 IR 产物"
    ref = snap["artifacts"][0]
    assert ref["key"] == "ir"
    assert ref["bytes"] > 0
    assert len(ref["sha256"]) == 64

    path = service.workflow.artifact_path(run_id, "ir")
    assert path.is_file()
    ir = json.loads(path.read_text(encoding="utf-8"))
    assert ir["storeys"][0]["spaces"]


def test_unknown_run_is_keyerror(tmp_path) -> None:
    service = _service(tmp_path)
    with pytest.raises(KeyError):
        service.workflow.status("run-nope")


def test_no_state_root_raises(tmp_path) -> None:
    service = PlatformService(build_default_registry(tmp_path))
    with pytest.raises(ValueError, match="业务根"):
        _ = service.workflow


# ---------------------------------------------------------------- 确认

def test_confirm_advances_and_rejects_changed_confirmation(tmp_path) -> None:
    service = _service(tmp_path)
    run_id = _parse(service)
    _wait(service, run_id, until=lambda s: s["stage"] == "parsed")

    snap = service.workflow.confirm(run_id, {"rooms": {"r1": True}, "units": "mm"})
    assert snap["stage"] == "confirmed"
    assert snap["confirmation_fingerprint"]

    # 同一份确认是幂等的
    again = service.workflow.confirm(run_id, {"rooms": {"r1": True}, "units": "mm"})
    assert again["stage"] == "confirmed"

    # 换确认内容必须开新运行，不能原地改
    with pytest.raises(ValueError, match="开新运行"):
        service.workflow.confirm(run_id, {"rooms": {"r1": False}})


def test_confirm_allow_existing_reuses_manual_confirmation(tmp_path) -> None:
    """自动流水线不能覆盖用户已落盘的手工确认，也不能因此 fail。"""
    service = _service(tmp_path)
    run_id = _parse(service)
    _wait(service, run_id, until=lambda s: s["stage"] == "parsed")
    manual = {"target_lux": 300.0, "confirmation_mode": "manual"}
    first = service.workflow.confirm(run_id, manual)
    fp = first["confirmation_fingerprint"]

    again = service.workflow.confirm(
        run_id,
        {"target_lux": 500.0, "confirmation_mode": "auto"},
        allow_existing=True)
    assert again["stage"] == "confirmed"
    assert again["confirmation_fingerprint"] == fp
    assert again["confirmations"] == manual


def test_select_after_confirm_records_snapshot(tmp_path) -> None:
    service = _service(tmp_path)
    run_id = _parse(service)
    _wait(service, run_id, until=lambda s: s["stage"] == "parsed")
    service.workflow.confirm(run_id, {"rooms": {"r1": True}})

    snap = service.workflow.select(run_id, {
        "items": [{"count": 4, "sku": "TEST-36W", "name": "测试面板灯",
                   "rated_power_w": 36, "cct_k": 4000, "ra": 80}],
    }, basis="测试选型")
    assert snap["stage"] == "selected"
    assert snap["selection"]["items"][0]["count"] == 4
    assert snap["selection_fingerprint"]

    stale = service.workflow.mark_stale(run_id, "confirmation_changed")
    assert stale["selection_stale"] is True
    assert "confirmation_changed" in stale["stale_reasons"]


def test_real_result_mismatch_persists_failed_without_report(tmp_path) -> None:
    service = _service(tmp_path)
    run_id = _parse(service)
    _wait(service, run_id, until=lambda s: s["stage"] == "parsed")
    service.workflow.confirm(run_id, {"rooms": {"r1": True}})
    service.workflow.select(run_id, {
        "items": [{"count": 4, "sku": "TEST-36W", "name": "测试面板灯"}],
    })

    with pytest.raises(QuantityMismatch, match="4 件.*12 件"):
        service.workflow.record_real_results(run_id, actual_count=12)

    snap = service.workflow.status(run_id)
    assert snap["status"] == "failed"
    assert not any(a["source"] in ("dialux_report", "report")
                   for a in snap["artifacts"])
    assert all(e["value"] != "delivered" for e in snap["events"])


def test_confirm_before_parse_is_refused(tmp_path) -> None:
    service = _service(tmp_path)
    # 直接建一个 queued 运行，不走解析
    manifest = service.workflow.create_run("p1", {"kind": "dxf", "path": "x"})
    with pytest.raises(ValueError, match="还没解析"):
        service.workflow.confirm(manifest.run_id, {"rooms": {}})


# ---------------------------------------------------------------- 取消

def test_cancel_while_parsing(tmp_path, monkeypatch) -> None:
    service = _service(tmp_path)
    original = service.import_dxf

    def slow_import(filename, content_base64, config=None):
        time.sleep(0.4)
        return original(filename, content_base64, config)

    monkeypatch.setattr(service, "import_dxf", slow_import)
    run_id = _parse(service)
    service.workflow.cancel(run_id)

    snap = _wait(service, run_id, until=lambda s: s["status"] in TERMINAL)
    assert snap["status"] == "cancelled"
    assert snap["cancel_requested"] is True


def test_cancel_at_confirmation_gate(tmp_path) -> None:
    service = _service(tmp_path)
    run_id = _parse(service)
    _wait(service, run_id, until=lambda s: s["stage"] == "parsed")

    snap = service.workflow.cancel(run_id)
    assert snap["status"] == "cancelled"
    # 停在确认门时取消是立即的，不需要等后台线程
    assert service.workflow.status(run_id)["status"] == "cancelled"


# ---------------------------------------------------------------- 产物完整性

def test_tampered_artifact_is_refused(tmp_path) -> None:
    service = _service(tmp_path)
    run_id = _parse(service)
    _wait(service, run_id, until=lambda s: s["stage"] == "parsed")

    path = service.workflow.artifact_path(run_id, "ir")
    path.write_text('{"tampered": true}', encoding="utf-8")
    with pytest.raises(ValueError, match="哈希"):
        service.workflow.artifact_path(run_id, "ir")


# ---------------------------------------------------------------- 重启认账

def test_restart_marks_in_flight_run_interrupted(tmp_path) -> None:
    store = ManifestStore(tmp_path)
    stale = RunManifest(
        run_id="run-stale", project_id="p1", pid=999_999,
        input={"kind": "dxf"}, input_fingerprint="x",
    )
    stale.mark_running()
    stale.advance(WorkflowStage.PARSED)
    store.save(stale)

    service = _service(tmp_path)
    wf = WorkflowService(service)
    assert "run-stale" in wf.interrupted_runs
    snap = wf.status("run-stale")
    assert snap["status"] == "interrupted"
    assert "中断" in (snap["error"] or "")

# ---------------------------------------------------------------- 流水线挂接

def test_attach_job_then_sync_done_advances_inputs_ready(tmp_path) -> None:
    service = _service(tmp_path)
    run_id = _parse(service)
    _wait(service, run_id, until=lambda s: s["stage"] == "parsed")
    service.workflow.confirm(run_id, {"target_lux": 300.0})

    snap = service.workflow.attach_job(run_id, "job-test")
    assert snap["details"]["job_id"] == "job-test"

    snap = service.workflow.sync_job(run_id, {
        "job_id": "job-test", "status": "done", "stage": "done",
        "percent": 100.0, "message": "流水线完成",
    })
    # 流水线跑完 = 本轮没活动任务了 → ready（2026-12-03 新增的静止态）。
    # 以前这里断言 running，界面因此一直显示「运行中 · 65%」。
    assert snap["status"] == "ready"
    assert snap["stage"] == "inputs_ready"
    assert any(r["action"] == "pipeline" and r["ok"] for r in snap["receipts"])


def test_sync_failed_marks_run_failed_with_reason(tmp_path) -> None:
    service = _service(tmp_path)
    run_id = _parse(service)
    _wait(service, run_id, until=lambda s: s["stage"] == "parsed")
    service.workflow.confirm(run_id, {})
    service.workflow.attach_job(run_id, "job-test")

    snap = service.workflow.sync_job(run_id, {
        "job_id": "job-test", "status": "failed", "stage": "plan",
        "percent": 40.0, "message": "布灯规划失败", "error": "QuantityMismatch: 4 != 12",
    })
    assert snap["status"] == "failed"
    assert "QuantityMismatch" in (snap["error"] or "")


def test_stale_selection_blocks_inputs_ready_and_real_results(tmp_path) -> None:
    """选灯过期后，不能配新实测，也不能生成实算输入。"""
    service = _service(tmp_path)
    run_id = _parse(service)
    _wait(service, run_id, until=lambda s: s["stage"] == "parsed")
    service.workflow.confirm(run_id, {"target_lux": 300.0})
    service.workflow.select(run_id, {
        "items": [{"count": 4, "sku": "TEST-36W", "name": "测试面板灯"}],
    })
    service.workflow.mark_stale(run_id, "input_changed")

    manifest = service.workflow.get(run_id)
    with pytest.raises(ValueError, match="stale"):
        manifest.advance(WorkflowStage.INPUTS_READY)
    with pytest.raises(ValueError, match="stale"):
        manifest.record_real_results(actual_count=4)


def test_select_external_placements_is_persisted(tmp_path) -> None:
    service = _service(tmp_path)
    run_id = _parse(service)
    _wait(service, run_id, until=lambda s: s["stage"] == "parsed")
    service.workflow.confirm(run_id, {"target_lux": 300.0})
    snap = SelectionSnapshot(
        items=[SelectionItem(count=2, sku="X", name="给定灯")],
        layout_source="external",
        placements=[
            SelectionPlacement(x=1.0, y=2.0, rotation=[0, 0, 0]),
            SelectionPlacement(x=3.0, y=4.0, rotation=[0, 0, 90]),
        ],
        basis="外部给定灯位",
    )
    out = service.workflow.select(run_id, snap)
    assert out["stage"] == "selected"
    assert out["selection"]["layout_source"] == "external"
    assert len(out["selection"]["placements"]) == 2
    assert out["selection"]["placements"][1]["rotation"] == [0.0, 0.0, 90.0]


# ---------------------------------------------------------------- 自动确认竞态

def test_auto_confirm_reuses_user_confirmation(tmp_path) -> None:
    """用户先手工确认，自动流水线后到：复用那份快照，不覆盖、不 fail。

    历史竞态：自动线程 confirm 抛「已确认过」→ 整个 run 被拉成 failed。
    这里用平台层确定性复现：先 manual 确认，再 auto 确认。
    """
    service = _service(tmp_path)
    run_id = _parse(service)
    _wait(service, run_id, until=lambda s: s["stage"] == "parsed")

    user = service.workflow.confirm(run_id, {
        "source": "user", "room_type": "会议室", "confirmation_mode": "manual"})
    assert user["stage"] == "confirmed"
    user_fp = user["confirmation_fingerprint"]

    # 自动线程追上：payload 不同，但 allow_existing 让它复用用户那份
    auto = service.workflow.confirm(run_id, {
        "source": "api/run", "room_type": "会议室", "confirmation_mode": "auto",
    }, allow_existing=True)

    assert auto["status"] != "failed", auto.get("error")
    assert auto["confirmation_fingerprint"] == user_fp, "自动确认覆盖了用户确认"
    assert auto["confirmations"]["source"] == "user"
    assert auto["confirmations"]["confirmation_mode"] == "manual"


def test_auto_confirm_without_user_marks_auto(tmp_path) -> None:
    """没人手工确认时，自动确认要如实标 manual→auto，并在快照里留痕。"""
    service = _service(tmp_path)
    run_id = _parse(service)
    _wait(service, run_id, until=lambda s: s["stage"] == "parsed")

    snap = service.workflow.confirm(run_id, {
        "source": "api/run", "confirmation_mode": "auto",
        "note": "自动确认，未经人工核对",
    }, allow_existing=True)
    assert snap["stage"] == "confirmed"
    assert snap["confirmations"]["confirmation_mode"] == "auto"


def test_strict_confirm_still_rejects_changed_payload(tmp_path) -> None:
    """不给 allow_existing 时，改确认内容仍必须拒绝（人工路径的严格语义）。"""
    service = _service(tmp_path)
    run_id = _parse(service)
    _wait(service, run_id, until=lambda s: s["stage"] == "parsed")

    service.workflow.confirm(run_id, {"source": "user", "confirmation_mode": "manual"})
    with pytest.raises(ValueError, match="开新运行"):
        service.workflow.confirm(run_id, {"source": "user", "rooms": {"r1": False}})
