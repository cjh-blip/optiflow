"""Task 3.1：A2 基于产物硬证据的五步断点续跑与幂等恢复状态机测试（fake DIALux adapter）。"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from optiflow.adapters.dialux.evo_container import inspect_evo_container
from optiflow.resume import LAMPS_READY_SNAPSHOT
from optiflow.run_manifest import RunStatus, WorkflowStage
from optiflow.service import build_default_service


def _write_step_evo(
    evo_path: Path,
    *,
    stf_bytes: bytes,
    elem_count: int = 28,
    proto_specs: Optional[List[tuple[str, bool]]] = None,
    calc_surfaces: Optional[List[str]] = None,
    calc_points: Optional[List[str]] = None,
    has_results: bool = False,
) -> None:
    """构造可通过 evo_container STEP 快检的最小真实结构 .evo 容器。"""
    if proto_specs is None:
        proto_specs = [("LEDPanelRc", False), ("LEDTrunking", False)]
    lines = [
        "ISO-10303-21;",
        "HEADER;",
        "ENDSEC;",
        "DATA;",
    ]
    next_id = 1
    proto_ids: List[int] = []
    for model, is_ph in proto_specs:
        pid = next_id
        aps_id = pid + 1
        adm_id = pid + 2
        pps_id = pid + 3
        prd_id = pid + 4
        txt_id = pid + 5
        next_id += 6
        kind_enum = "Placeholder" if is_ph else "RealProduct"
        lines.append(f"#{pid} = LuminairePrototype ({pid}, '{model}', (#{aps_id}, #{pps_id}), #990, #991);")
        lines.append(f"#{aps_id} = AdministrationDataPropertySet ({aps_id}, 'a-{pid}', #{pid}, #{adm_id});")
        lines.append(f"#{adm_id} = AdministrationData ('00-01', -1, .StandardFile., .{kind_enum}.);")
        lines.append(f"#{pps_id} = ProductDataPropertySet ({pps_id}, 'p-{pid}', #{pid}, #{prd_id});")
        lines.append(f"#{prd_id} = ProductData ('OPPLE', '', #{txt_id}, $);")
        lines.append(
            f"#{txt_id} = LanguageDependentTextContainer (((0, ((.ArticleNo., '{pid}'), "
            f"(.ArticleName., '{model}'), (.FileName., '{model}.ies')))));"
        )
        proto_ids.append(pid)

    base = 100
    for i in range(elem_count):
        eid = base + i
        p_ref = proto_ids[i % len(proto_ids)]
        lines.append(f"#{eid} = LuminaireElement ({i + 1}, 'e-{i + 1}', (0,0,0), #{p_ref}, #992, #993);")

    lines.append("#900 = Space (1, '208', ());")
    cid = 1000
    for idx, name in enumerate(calc_surfaces or [], start=1):
        lines.append(f"#{cid} = CalculationGridSurface ({idx}, '{name}', ());")
        cid += 1
    for idx, name in enumerate(calc_points or [], start=1):
        lines.append(f"#{cid} = CalculationPoint ({idx}, '{name}', ());")
        cid += 1

    lines.extend(["ENDSEC;", "END-ISO-10303-21;"])
    with zipfile.ZipFile(evo_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Project/ProjectData/ProjectData.dat", "\n".join(lines).encode("utf-8"))
        zf.writestr("Project/STF/room.tmp", stf_bytes)
        if has_results:
            zf.writestr("Project/Results/g0/Data.rsl", b"RSL-RESULT-OK")


def _seed_inputs_and_eval_plan(wf, art_dir: Path, run_id: str) -> bytes:
    art_dir.mkdir(parents=True, exist_ok=True)
    (art_dir / "ir.json").write_text('{"schema_version": "0.1"}', encoding="utf-8")
    stf_bytes = b"[VERSION]\nSTFF=1.0\n[ROOM.R1]\nNrLums=28\n"
    (art_dir / "room.stf").write_bytes(stf_bytes)
    (art_dir / "stf_luminaires.json").write_text('{"names": ["A", "B"]}', encoding="utf-8")
    (art_dir / "lamp_plan.json").write_text(
        json.dumps({
            "total_count": 28,
            "groups": [
                {"model": "LEDPanelRc", "count": 16},
                {"model": "LEDTrunking", "count": 12},
            ],
        }),
        encoding="utf-8",
    )
    (art_dir / "eval_plan.json").write_text(
        json.dumps({
            "surfaces": [{"id": "S1", "name": "桌面1"}, {"id": "S2", "name": "桌面2"}],
            "points": [{"id": "P1", "name": "十字桌点1"}],
        }),
        encoding="utf-8",
    )
    wf.record_action(
        run_id,
        stage=WorkflowStage.INPUTS_READY,
        artifacts=[
            {"key": "ir", "path": str(art_dir / "ir.json"), "source": "input", "step": "parse"},
            {"key": "stf", "path": str(art_dir / "room.stf"), "source": "input", "step": "inputs"},
        ],
    )
    return stf_bytes


def _pdf_pass(_p: Path) -> tuple[bool, str]:
    return (_p.is_file() and _p.stat().st_size > 10), "mock-pdf-ok"


def _make_fake_executor(calls: List[str], *, stf_bytes_ref: List[bytes]):
    def executor(step_id: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        calls.append(step_id)
        art_dir = Path(ctx["artifact_dir"])
        evo = art_dir / "room.evo"
        stf_bytes = (art_dir / "room.stf").read_bytes() if (art_dir / "room.stf").is_file() else stf_bytes_ref[0]
        if step_id == "parse_inputs":
            (art_dir / "ir.json").write_text('{"schema_version": "0.1"}', encoding="utf-8")
            (art_dir / "room.stf").write_bytes(stf_bytes)
            (art_dir / "stf_luminaires.json").write_text('{"names": ["A", "B"]}', encoding="utf-8")
        elif step_id == "import_stf":
            _write_step_evo(evo, stf_bytes=stf_bytes, elem_count=28, proto_specs=[("GS_SRC_A", True), ("GS_SRC_B", True)])
        elif step_id == "replace_from_plan":
            # 若先通过重导清零再换型，绝不叠成 56 盏
            _write_step_evo(evo, stf_bytes=stf_bytes, elem_count=28, proto_specs=[("LEDPanelRc", False), ("LEDTrunking", False)])
        elif step_id == "calc_objects":
            info = inspect_evo_container(evo)
            # 在已有 .evo 上放置计算面/点（不得把旧计算点叠成双倍）
            existing_s = list(info.get("calc_surfaces") or [])
            existing_p = list(info.get("calc_points") or [])
            _write_step_evo(
                evo,
                stf_bytes=stf_bytes,
                elem_count=info["luminaire_count"],
                calc_surfaces=existing_s + ["桌面1", "桌面2"],
                calc_points=existing_p + ["十字桌点1"],
            )
        elif step_id == "calculate_report":
            info = inspect_evo_container(evo)
            _write_step_evo(
                evo,
                stf_bytes=stf_bytes,
                elem_count=info["luminaire_count"],
                calc_surfaces=list(info.get("calc_surfaces") or []),
                calc_points=list(info.get("calc_points") or []),
                has_results=True,
            )
            (art_dir / "report.pdf").write_bytes(b"%PDF-1.4\nFAKE_REPORT_OK\n")
        return {"detail": f"{step_id} ok"}

    return executor


def test_resume_after_step3_kill_skips_1_to_3_and_finishes_28_lamps(tmp_path: Path) -> None:
    svc = build_default_service(output_root=tmp_path)
    wf = svc.workflow
    dxf = tmp_path / "demo.dxf"
    dxf.write_text("0\nEOF\n", encoding="utf-8")
    m = wf.create_run("p1", {"kind": "dxf", "path": str(dxf)})
    art_dir = wf.store.artifact_dir(m.run_id)
    stf_bytes = _seed_inputs_and_eval_plan(wf, art_dir, m.run_id)

    # 步骤 3 已完成（28 盏真灯 / 2 原型），此时模拟进程被 kill_tree 中断
    _write_step_evo(art_dir / "room.evo", stf_bytes=stf_bytes, elem_count=28)
    wf._mutate(m.run_id, lambda rm: rm.interrupt("模拟 kill_tree 中断"))
    assert wf.get(m.run_id).status is RunStatus.INTERRUPTED

    calls: List[str] = []
    dry = wf.resume(m.run_id, _make_fake_executor(calls, stf_bytes_ref=[stf_bytes]), dry_run=True, pdf_gate=_pdf_pass)
    assert dry["can_resume"] is True
    assert dry["skipped_steps"] == ["parse_inputs", "import_stf", "replace_from_plan"]
    assert dry["pending_steps"] == ["calc_objects", "calculate_report"]
    assert calls == []

    res = wf.resume(m.run_id, _make_fake_executor(calls, stf_bytes_ref=[stf_bytes]), pdf_gate=_pdf_pass)
    assert res["ok"] is True
    assert calls == ["calc_objects", "calculate_report"]
    assert res["skipped_steps"] == ["parse_inputs", "import_stf", "replace_from_plan"]
    assert res["post_check"]["pending_steps"] == []

    final_evo = inspect_evo_container(art_dir / "room.evo")
    assert final_evo["luminaire_count"] == 28
    assert final_evo["prototype_count"] == 2
    assert set(final_evo["calc_surfaces"]) == {"桌面1", "桌面2"}
    assert set(final_evo["calc_points"]) == {"十字桌点1"}

    receipt_actions = [r["action"] for r in res["manifest"]["receipts"]]
    assert "resume" in receipt_actions
    assert "resume.skip.replace_from_plan" in receipt_actions
    assert "resume.calc_objects" in receipt_actions
    assert "resume.calculate_report" in receipt_actions


def test_resume_fixes_half_baked_step3_and_cascades_downstream(tmp_path: Path) -> None:
    svc = build_default_service(output_root=tmp_path)
    wf = svc.workflow
    m = wf.create_run("p1", {"kind": "dxf", "path": "demo.dxf"})
    art_dir = wf.store.artifact_dir(m.run_id)
    stf_bytes = _seed_inputs_and_eval_plan(wf, art_dir, m.run_id)

    # 半成品：1 个真灯 + 1 个占位符，且已经存在 56 盏叠灯错误状态
    _write_step_evo(
        art_dir / "room.evo",
        stf_bytes=stf_bytes,
        elem_count=56,
        proto_specs=[("LEDPanelRc", False), ("GS_SRC_B", True)],
    )
    wf._mutate(m.run_id, lambda rm: rm.interrupt("换型到一半中断"))

    plan = wf.plan_resume(m.run_id, pdf_gate=_pdf_pass)
    step3 = next(s for s in plan["steps"] if s["id"] == "replace_from_plan")
    assert step3["status"] == "run"
    assert step3["recovery"] == "reimport_and_batch_replace"
    assert plan["skipped_steps"] == ["parse_inputs", "import_stf"]
    assert plan["pending_steps"] == ["replace_from_plan", "calc_objects", "calculate_report"]

    calls: List[str] = []
    res = wf.resume(m.run_id, _make_fake_executor(calls, stf_bytes_ref=[stf_bytes]), pdf_gate=_pdf_pass)
    assert calls == ["replace_from_plan", "calc_objects", "calculate_report"]
    assert (art_dir / LAMPS_READY_SNAPSHOT).is_file()
    final_evo = inspect_evo_container(art_dir / "room.evo")
    assert final_evo["luminaire_count"] == 28
    assert final_evo["placeholder_count"] == 0
    assert res["post_check"]["pending_steps"] == []


def test_resume_restores_lamps_ready_snapshot_on_dirty_calc_objects(tmp_path: Path) -> None:
    svc = build_default_service(output_root=tmp_path)
    wf = svc.workflow
    m = wf.create_run("p1", {"kind": "dxf", "path": "demo.dxf"})
    art_dir = wf.store.artifact_dir(m.run_id)
    stf_bytes = _seed_inputs_and_eval_plan(wf, art_dir, m.run_id)

    # 先备有干净的步骤 3 快照，但当前 room.evo 残留了一个半截计算点（防叠加！）
    _write_step_evo(art_dir / LAMPS_READY_SNAPSHOT, stf_bytes=stf_bytes, elem_count=28)
    _write_step_evo(
        art_dir / "room.evo",
        stf_bytes=stf_bytes,
        elem_count=28,
        calc_surfaces=["桌面1"],
        calc_points=["脏残留点"],
    )
    wf._mutate(m.run_id, lambda rm: rm.interrupt("步骤4放半截点中断"))

    calls: List[str] = []
    res = wf.resume(m.run_id, _make_fake_executor(calls, stf_bytes_ref=[stf_bytes]), pdf_gate=_pdf_pass)
    assert calls == ["calc_objects", "calculate_report"]
    final_evo = inspect_evo_container(art_dir / "room.evo")
    assert final_evo["calc_points"] == ["十字桌点1"]  # 脏残留点已被快照清零
    assert set(final_evo["calc_surfaces"]) == {"桌面1", "桌面2"}
    assert any(r["action"] == "resume.restore_snapshot" for r in res["manifest"]["receipts"])


def test_resume_rejects_done_and_cancelled_and_guards_failed(tmp_path: Path) -> None:
    svc = build_default_service(output_root=tmp_path)
    wf = svc.workflow
    def noop(s, c):
        return {}

    m_cancel = wf.create_run("p1", {"kind": "dxf", "path": "a.dxf"})
    wf.cancel(m_cancel.run_id, "主动取消")
    with pytest.raises(ValueError, match="不允许断点续跑"):
        wf.resume(m_cancel.run_id, noop)

    m_done = wf.create_run("p1", {"kind": "dxf", "path": "b.dxf"})
    wf._mutate(m_done.run_id, lambda rm: setattr(rm, "status", RunStatus.DONE))
    with pytest.raises(ValueError, match="不允许断点续跑"):
        wf.resume(m_done.run_id, noop)

    m_fail = wf.create_run("p1", {"kind": "dxf", "path": "c.dxf"})
    wf.fail(m_fail.run_id, "某步报错")
    with pytest.raises(ValueError, match="不允许断点续跑"):
        wf.resume(m_fail.run_id, noop)
    # 显式 allow_failed=True 时允许恢复
    art_fail = wf.store.artifact_dir(m_fail.run_id)
    stf_bytes = _seed_inputs_and_eval_plan(wf, art_fail, m_fail.run_id)
    calls: List[str] = []
    res = wf.resume(
        m_fail.run_id,
        _make_fake_executor(calls, stf_bytes_ref=[stf_bytes]),
        allow_failed=True,
        pdf_gate=_pdf_pass,
    )
    assert res["ok"] is True
    assert res["post_check"]["pending_steps"] == []
