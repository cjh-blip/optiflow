"""同步动作落账：/api/parse 这类动作也要有 run_id 与 manifest_stage。

钉住四件：
1. 阶段只前进，同阶段重复调用是幂等的；
2. 同名产物不覆盖，重复调用不报错；
3. 终态运行不再落新证据；
4. 未知阶段直接报错，不静默忽略。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from optiflow.service import PlatformService, build_default_registry
from optiflow.workflow import WorkflowService


def _workflow(tmp_path: Path) -> WorkflowService:
    service = PlatformService(build_default_registry(tmp_path), state_root=tmp_path)
    return service.workflow


def _run(workflow: WorkflowService, tmp_path: Path) -> str:
    manifest = workflow.create_run("p1", {"kind": "dxf", "path": "x.dxf"})
    return manifest.run_id


def test_record_action_advances_and_registers_artifact(tmp_path) -> None:
    wf = _workflow(tmp_path)
    run_id = _run(wf, tmp_path)
    ir = tmp_path / "ir.json"
    ir.write_text('{"spaces": []}', encoding="utf-8")

    snap = wf.record_action(
        run_id,
        stage="parsed",
        artifacts=[{"key": "ir", "path": str(ir), "source": "input", "step": "parse"}],
        details={"parse": {"summary": {"rooms": 1}}},
        receipt={"action": "parse", "ok": True, "detail": "1 个房间"},
    )

    assert snap["stage"] == "parsed"
    assert snap["status"] == "running"
    assert snap["details"]["parse"]["summary"]["rooms"] == 1
    assert [a["key"] for a in snap["artifacts"]] == ["ir"]
    assert snap["receipts"][-1]["action"] == "parse"


def test_record_action_same_stage_is_idempotent(tmp_path) -> None:
    wf = _workflow(tmp_path)
    run_id = _run(wf, tmp_path)
    ir = tmp_path / "ir.json"
    ir.write_text('{"spaces": []}', encoding="utf-8")

    first = wf.record_action(run_id, stage="parsed",
                             artifacts=[{"key": "ir", "path": str(ir)}])
    second = wf.record_action(run_id, stage="parsed",
                              artifacts=[{"key": "ir", "path": str(ir)}])

    assert first["stage"] == second["stage"] == "parsed"
    assert len(second["artifacts"]) == 1, "同名产物被重复登记"
    assert len(second["events"]) == len(first["events"]), "同阶段推进重复写了事件"


def test_record_action_can_skip_to_inputs_ready(tmp_path) -> None:
    wf = _workflow(tmp_path)
    run_id = _run(wf, tmp_path)
    snap = wf.record_action(run_id, stage="inputs_ready")
    assert snap["stage"] == "inputs_ready"


def test_terminal_run_ignores_new_evidence(tmp_path) -> None:
    wf = _workflow(tmp_path)
    run_id = _run(wf, tmp_path)
    wf.fail(run_id, "解析失败")
    extra = tmp_path / "late.json"
    extra.write_text("{}", encoding="utf-8")

    snap = wf.record_action(
        run_id, stage="delivered",
        artifacts=[{"key": "late", "path": str(extra)}],
        details={"late": True},
    )

    assert snap["status"] == "failed"
    assert snap["stage"] == "queued"
    assert snap["artifacts"] == []
    assert "late" not in snap["details"]


def test_unknown_stage_raises(tmp_path) -> None:
    wf = _workflow(tmp_path)
    run_id = _run(wf, tmp_path)
    with pytest.raises(ValueError):
        wf.record_action(run_id, stage="placing")
