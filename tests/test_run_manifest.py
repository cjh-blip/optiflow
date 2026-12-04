"""运行清单：一次运行的身份、阶段、产物证据。

钉住四件：
1. 清单能原子落盘、读回，版本不符要报错而不是猜；
2. 输入指纹稳定，换输入/换确认必须变；
3. 产物登记带 bytes + sha256，key 不能穿越，也不能悄悄换文件；
4. 阶段只能向前，终态不能复活；重启认账只认别人的 pid。
"""
from __future__ import annotations

import json
import os
import time

import pytest

from optiflow.run_manifest import (
    ManifestError,
    ManifestStore,
    QuantityMismatch,
    RunManifest,
    RunStatus,
    SelectionItem,
    SelectionSnapshot,
    WorkflowStage,
    fingerprint_of,
)


def _manifest(run_id: str = "run-x", *, pid: int | None = None) -> RunManifest:
    return RunManifest(
        run_id=run_id,
        project_id="p1",
        pid=pid,
        input={"kind": "dxf", "path": "C:/demo.dxf"},
        input_fingerprint=fingerprint_of({"kind": "dxf", "path": "C:/demo.dxf"}),
    )


# ---------------------------------------------------------------- 落盘与版本

def test_manifest_roundtrip(tmp_path) -> None:
    store = ManifestStore(tmp_path)
    original = _manifest(pid=os.getpid())
    store.save(original)

    loaded = store.load("run-x")
    assert loaded.run_id == "run-x"
    assert loaded.project_id == "p1"
    assert loaded.stage is WorkflowStage.QUEUED
    assert loaded.status is RunStatus.QUEUED
    assert loaded.input_fingerprint == original.input_fingerprint
    assert loaded.pid == os.getpid()


def test_schema_version_mismatch_is_refused(tmp_path) -> None:
    store = ManifestStore(tmp_path)
    path = store.path_of("run-old")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema_version": 0, "run_id": "run-old", "project_id": "p1",
        "input": {}, "input_fingerprint": "",
    }), encoding="utf-8")

    with pytest.raises(ManifestError) as err:
        store.load("run-old")
    assert err.value.code == "too_old"


def test_run_id_path_traversal_rejected(tmp_path) -> None:
    store = ManifestStore(tmp_path)
    for bad in ("../evil", "a/b", "a\\b", "c:", ""):
        with pytest.raises(ValueError):
            store.path_of(bad)


# ---------------------------------------------------------------- 指纹

def test_fingerprint_stable_and_order_insensitive() -> None:
    a = fingerprint_of({"b": 2, "a": 1})
    b = fingerprint_of({"a": 1, "b": 2})
    assert a == b
    assert a != fingerprint_of({"a": 1, "b": 3})


def test_confirmation_fingerprint_uses_its_own_namespace() -> None:
    value = {"rooms": {"r1": True}}
    assert fingerprint_of(value) != fingerprint_of(value, namespace="confirmations")


# ---------------------------------------------------------------- 阶段与产物

def test_stage_moves_forward_only_and_delivered_requires_real_report(tmp_path) -> None:
    manifest = _manifest()
    manifest.mark_running()
    manifest.advance(WorkflowStage.PARSED)
    manifest.advance(WorkflowStage.CONFIRMED)

    with pytest.raises(ValueError, match="只能向前"):
        manifest.advance(WorkflowStage.PARSED)

    # 没有 dialux_report 时 delivered 必须拒绝：预测/预估不能触发交付
    with pytest.raises(ValueError, match="dialux_report"):
        manifest.advance(WorkflowStage.DELIVERED)

    report = tmp_path / "dialux_report.json"
    report.write_text('{"source": "dialux"}', encoding="utf-8")
    manifest.add_artifact("dialux_report", report, source="dialux_report")
    manifest.advance(WorkflowStage.DELIVERED)
    assert manifest.stage is WorkflowStage.DELIVERED
    assert manifest.status is RunStatus.DONE
    # 终态不能复活
    with pytest.raises(ValueError, match="终态"):
        manifest.advance(WorkflowStage.REAL_RESULTS)


def test_artifact_registration_records_size_and_hash(tmp_path) -> None:
    store = ManifestStore(tmp_path)
    manifest = _manifest()
    store.save(manifest)

    data = b'{"rooms": 1}'
    path = store.write_artifact("run-x", "ir", data)
    ref = manifest.add_artifact("ir", path, source="input", step="parse")

    assert ref.bytes == len(data)
    assert ref.sha256
    assert ref.path == str(path.resolve())
    # 同 key 同内容重复登记是幂等的
    again = manifest.add_artifact("ir", path, source="input", step="parse")
    assert again.sha256 == ref.sha256
    # 同 key 换文件必须显式 replace
    other = store.write_artifact("run-x", "ir2", b"x")
    with pytest.raises(ValueError, match="已登记"):
        manifest.add_artifact("ir", other)


def test_artifact_key_rejects_extension_and_traversal(tmp_path) -> None:
    store = ManifestStore(tmp_path)
    with pytest.raises(ValueError, match="扩展名"):
        store.write_artifact("run-x", "ir.json", b"{}")
    with pytest.raises(ValueError):
        store.write_artifact("run-x", "../evil", b"{}")


# ---------------------------------------------------------------- 重启认账

def test_reap_marks_other_pid_interrupted(tmp_path) -> None:
    store = ManifestStore(tmp_path)
    running = _manifest("run-running", pid=999_999)
    running.mark_running()
    running.advance(WorkflowStage.PARSED)
    store.save(running)

    touched = store.reap_interrupted(pid=os.getpid())
    assert touched == ["run-running"]
    loaded = store.load("run-running")
    assert loaded.status is RunStatus.INTERRUPTED
    assert "中断" in (loaded.error or "")


def test_reap_skips_own_pid_and_terminal(tmp_path) -> None:
    store = ManifestStore(tmp_path)
    mine = _manifest("run-mine", pid=os.getpid())
    mine.mark_running()
    store.save(mine)

    done = _manifest("run-done", pid=999_999)
    done.mark_running()
    report = tmp_path / "dialux_report.json"
    report.write_text('{"source": "dialux"}', encoding="utf-8")
    done.add_artifact("dialux_report", report, source="dialux_report")
    done.advance(WorkflowStage.DELIVERED)
    store.save(done)

    assert store.reap_interrupted(pid=os.getpid()) == []
    assert store.load("run-mine").status is RunStatus.RUNNING
    assert store.load("run-done").status is RunStatus.DONE


def test_reap_uses_started_at_to_defeat_pid_reuse(tmp_path) -> None:
    """pid 相同但 started_at 早于本进程启动：按上一辈子处理。"""
    store = ManifestStore(tmp_path)
    old = _manifest("run-oldpid", pid=os.getpid())
    old.mark_running()
    old.started_at = time.time() - 3600
    store.save(old)

    current = _manifest("run-current", pid=os.getpid())
    current.mark_running()
    current.started_at = time.time()
    store.save(current)

    touched = store.reap_interrupted(
        pid=os.getpid(), process_started_at=time.time() - 60)
    assert touched == ["run-oldpid"]
    assert store.load("run-oldpid").status is RunStatus.INTERRUPTED
    assert store.load("run-current").status is RunStatus.RUNNING


# ---------------------------------------------------------------- 选灯 / stale / 实算

def _selection(count: int = 4) -> SelectionSnapshot:
    return SelectionSnapshot(items=[SelectionItem(
        count=count, sku="TEST-36W", name="测试面板灯 36W",
        rated_power_w=36.0, cct_k=4000, ra=80,
    )])


def _add_file(tmp_path, name: str, text: str = "x") -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_selection_requires_confirmation_and_is_idempotent() -> None:
    manifest = _manifest()
    manifest.mark_running()
    manifest.advance(WorkflowStage.PARSED)
    with pytest.raises(ValueError, match="先确认"):
        manifest.select(_selection())

    manifest.advance(WorkflowStage.CONFIRMED)
    selection = _selection()
    manifest.select(selection)
    assert manifest.stage is WorkflowStage.SELECTED
    assert manifest.selection is selection
    assert manifest.selection.total_count == 4
    assert manifest.selection_fingerprint

    # 同一份快照重放是幂等的
    manifest.select(selection)
    # 换数量必须开新运行
    with pytest.raises(ValueError, match="已选过灯"):
        manifest.select(_selection(5))


def test_record_real_results_mismatch_fails_without_report(tmp_path) -> None:
    manifest = _manifest()
    manifest.mark_running()
    manifest.advance(WorkflowStage.PARSED)
    manifest.advance(WorkflowStage.CONFIRMED)
    manifest.select(_selection(4))

    with pytest.raises(QuantityMismatch, match="4 件"):
        manifest.record_real_results(actual_count=12)

    assert manifest.status is RunStatus.FAILED
    assert manifest.stage is WorkflowStage.SELECTED
    assert manifest.artifact("dialux_report") is None
    assert manifest.artifact("report") is None
    with pytest.raises(ValueError):
        manifest.deliver()


def test_record_real_results_match_then_deliver(tmp_path) -> None:
    manifest = _manifest()
    manifest.mark_running()
    manifest.advance(WorkflowStage.PARSED)
    manifest.advance(WorkflowStage.CONFIRMED)
    manifest.select(_selection(4))
    report = _add_file(tmp_path, "dialux_report.pdf")
    manifest.record_real_results(
        actual_count=4, metrics={"illuminance_avg": 714.0},
        report_path=report)
    assert manifest.stage is WorkflowStage.REAL_RESULTS
    assert manifest.has_source("dialux_report")
    manifest.deliver()
    assert manifest.stage is WorkflowStage.DELIVERED
    assert manifest.status is RunStatus.DONE


def test_stale_input_marks_downstream_and_withdraws_delivery(tmp_path) -> None:
    manifest = _manifest()
    manifest.mark_running()
    manifest.advance(WorkflowStage.PARSED)
    manifest.advance(WorkflowStage.CONFIRMED)
    manifest.select(_selection(4))
    manifest.add_artifact("input", _add_file(tmp_path, "input.json"), source="input")
    manifest.add_artifact("estimated", _add_file(tmp_path, "estimated.json"), source="estimated")
    manifest.add_artifact("dialux_report", _add_file(tmp_path, "dialux.pdf"),
                          source="dialux_report")
    manifest.add_artifact("report", _add_file(tmp_path, "report.md"), source="report")
    manifest.add_artifact("delivery", _add_file(tmp_path, "pkg.zip"), source="delivery")
    manifest.advance(WorkflowStage.INPUTS_READY)
    manifest.advance(WorkflowStage.REAL_RESULTS)
    manifest.advance(WorkflowStage.DELIVERED)

    touched = manifest.mark_stale("input_changed")
    assert set(touched) == {"input", "estimated", "dialux_report", "report", "delivery"}
    assert all(ref.stale for ref in manifest.artifacts)
    assert manifest.stage is WorkflowStage.REAL_RESULTS
    assert manifest.status is RunStatus.RUNNING
    assert manifest.selection_stale is True
    assert "input_changed" in manifest.stale_reasons


def test_stale_criteria_does_not_invalidate_selection(tmp_path) -> None:
    manifest = _manifest()
    manifest.mark_running()
    manifest.advance(WorkflowStage.PARSED)
    manifest.advance(WorkflowStage.CONFIRMED)
    manifest.select(_selection(4))
    manifest.add_artifact("estimated", _add_file(tmp_path, "estimated.json"), source="estimated")
    manifest.add_artifact("dialux_report", _add_file(tmp_path, "dialux.pdf"),
                          source="dialux_report")
    manifest.add_artifact("report", _add_file(tmp_path, "report.md"), source="report")
    manifest.add_artifact("delivery", _add_file(tmp_path, "pkg.zip"), source="delivery")
    manifest.advance(WorkflowStage.INPUTS_READY)
    manifest.advance(WorkflowStage.REAL_RESULTS)
    manifest.advance(WorkflowStage.DELIVERED)

    manifest.mark_stale("criteria_changed")
    assert manifest.selection_stale is False
    assert manifest.artifact("estimated").stale is True
    assert manifest.artifact("report").stale is True
    assert manifest.artifact("delivery").stale is True
    # 判据变了不等于物理实测失效
    assert manifest.artifact("dialux_report").stale is False
    assert manifest.stage is WorkflowStage.REAL_RESULTS

def test_other_artifact_does_not_unlock_delivery(tmp_path) -> None:
    """other 是白名单外：它在场也不能让 delivered 通过。"""
    manifest = _manifest()
    manifest.mark_running()
    manifest.advance(WorkflowStage.PARSED)
    manifest.advance(WorkflowStage.CONFIRMED)
    other = tmp_path / "notes.txt"
    other.write_text("不是实算报表", encoding="utf-8")
    manifest.add_artifact("notes", other, source="other")

    with pytest.raises(ValueError, match="dialux_report"):
        manifest.advance(WorkflowStage.DELIVERED)
    assert not manifest.has_source("dialux_report")


# ---------------------------------------------------------------- 最终 .evo 同源

def _ready_with_selection(tmp_path):
    """跑到 selected，供实算/交付用例复用。"""
    manifest = _manifest()
    manifest.mark_running()
    manifest.advance(WorkflowStage.PARSED)
    manifest.advance(WorkflowStage.CONFIRMED)
    manifest.select(_selection(4))
    return manifest


def test_record_real_results_registers_evo_and_report(tmp_path) -> None:
    """最终 .evo 与实算 PDF 都要登记：证明报告里的数来自这张图。"""
    manifest = _ready_with_selection(tmp_path)
    report = _add_file(tmp_path, "dialux.pdf")
    evo = _add_file(tmp_path, "final.evo")

    manifest.record_real_results(
        actual_count=4, metrics={"illuminance_avg": 714.0},
        report_path=report, evo_path=evo)

    assert manifest.has_source("dialux_report")
    assert manifest.has_source("dialux_project")
    assert manifest.artifact("dialux_evo") is not None
    assert manifest.details["real_results"]["evo_recorded"] is True
    manifest.deliver()
    assert manifest.stage is WorkflowStage.DELIVERED


def test_deliver_refused_when_evo_is_stale(tmp_path) -> None:
    """旧工程 + 新报表不能一起交付：两者都非 stale 才允许。"""
    manifest = _ready_with_selection(tmp_path)
    manifest.record_real_results(
        actual_count=4,
        report_path=_add_file(tmp_path, "dialux.pdf"),
        evo_path=_add_file(tmp_path, "final.evo"))

    manifest.artifact("dialux_evo").stale = True
    with pytest.raises(ValueError, match="不同源"):
        manifest.deliver()


def test_evo_pairing_matches_by_source_not_key(tmp_path) -> None:
    """壳给产物起的 key 会漂（`dialux_report` vs `dialux_report_pdf`）。

    配对校验必须按 source 找，否则「旧工程配新报表」这道闸永远看不到工程，
    静默放过——2026-12-03 展示层核出来的原样。
    """
    manifest = _ready_with_selection(tmp_path)
    manifest.record_real_results(actual_count=4)          # 只走到实算，先不登记产物
    manifest.add_artifact("dialux_report_pdf", _add_file(tmp_path, "r.pdf"),
                          source="dialux_report", step="readout")
    manifest.add_artifact("208_final.evo", _add_file(tmp_path, "208.evo"),
                          source="dialux_project", step="deliver")
    manifest.artifact("208_final.evo").stale = True

    with pytest.raises(ValueError, match="不同源"):
        manifest.advance(WorkflowStage.DELIVERED)


def test_evo_pairing_passes_when_keys_differ_but_sources_fresh(tmp_path) -> None:
    """key 不同但两个来源都在、都不 stale —— 必须放行（不能因为名字不认识就拦）。"""
    manifest = _ready_with_selection(tmp_path)
    manifest.record_real_results(actual_count=4)
    manifest.add_artifact("dialux_report_pdf", _add_file(tmp_path, "r.pdf"),
                          source="dialux_report", step="readout")
    manifest.add_artifact("208_final.evo", _add_file(tmp_path, "208.evo"),
                          source="dialux_project", step="deliver")
    manifest.advance(WorkflowStage.DELIVERED)
    assert manifest.stage is WorkflowStage.DELIVERED


def test_stale_luminaire_marks_evo_stale_too(tmp_path) -> None:
    """换灯后最终工程也失效：它承载的是旧灯具。

    换灯同时让选灯快照 stale，deliver 会先被选灯那道闸拦住；
    这里断言两道闸都在——evo 被标 stale，且交付确实被拒。
    """
    manifest = _ready_with_selection(tmp_path)
    manifest.record_real_results(
        actual_count=4,
        report_path=_add_file(tmp_path, "dialux.pdf"),
        evo_path=_add_file(tmp_path, "final.evo"))

    touched = manifest.mark_stale("luminaire_changed")
    assert "dialux_evo" in touched
    assert manifest.artifact("dialux_evo").stale is True
    assert manifest.selection_stale is True
    with pytest.raises(ValueError):
        manifest.deliver()


def test_report_only_delivery_still_allowed(tmp_path) -> None:
    """只回读报表、没留工程时不该被这条新规卡死（如实降级而非硬拦）。"""
    manifest = _ready_with_selection(tmp_path)
    manifest.record_real_results(
        actual_count=4, report_path=_add_file(tmp_path, "dialux.pdf"))
    manifest.deliver()
    assert manifest.stage is WorkflowStage.DELIVERED
    assert manifest.artifact("dialux_evo") is None


# ---------------------------------------------------------------- 静止态 READY

def test_inputs_ready_settles_to_ready(tmp_path) -> None:
    """流水线这一段做完要有个「没在跑」的状态。

    界面 2026-12-03 走查：run 停在 inputs_ready，status 仍是 running，
    一直显示「运行中 · 65%」，5 分钟 10 分钟都不变。语义缺口在清单这边。
    """
    manifest = _ready_with_selection(tmp_path)      # 跑到 selected
    manifest.advance(WorkflowStage.INPUTS_READY)
    assert manifest.status is RunStatus.READY, manifest.status
    assert manifest.terminal is False, "READY 不是终态，后面还要进真机/交付"


def test_ready_run_can_continue(tmp_path) -> None:
    """从 READY 继续往前时，又变回 running（有活动任务）。"""
    manifest = _ready_with_selection(tmp_path)
    manifest.advance(WorkflowStage.INPUTS_READY)
    manifest.advance(WorkflowStage.REAL_RESULTS)
    assert manifest.status is RunStatus.RUNNING, manifest.status


def test_ready_is_not_reaped_as_interrupted() -> None:
    """READY 是「做完了、等你」，重启不该被认成中断。"""
    from optiflow.run_manifest import IN_FLIGHT_STATUSES

    assert RunStatus.READY not in IN_FLIGHT_STATUSES


# ---------------------------------------------------------------- 动作在途标记

def test_activity_marks_running_then_settles_ready(tmp_path) -> None:
    """动作开始标 RUNNING、收尾回 READY——中间留痕，死了能认出来。"""
    manifest = _ready_with_selection(tmp_path)
    manifest.advance(WorkflowStage.INPUTS_READY)
    assert manifest.status is RunStatus.READY

    manifest.begin_activity("place_luminaire_at", "run-x")
    assert manifest.status is RunStatus.RUNNING
    assert manifest.details["activity"]["action"] == "place_luminaire_at"

    manifest.end_activity("落灯收尾")
    assert manifest.status is RunStatus.READY
    assert "activity" not in manifest.details


def test_reap_marks_ready_with_leftover_activity_interrupted(tmp_path) -> None:
    """READY 却还留着在途标记 = 收尾只写了一半，重启要认成中断。

    正常路径不会到这儿（begin_activity 会把状态标成 RUNNING，死在动作中间
    走的是「在途」那条）；这里守的是半截写入与旧数据——别把它当「就绪」。
    """
    store = ManifestStore(tmp_path)
    stuck = _manifest("run-stuck", pid=999_999)
    stuck.mark_running()
    stuck.advance(WorkflowStage.PARSED)
    stuck.advance(WorkflowStage.CONFIRMED)
    stuck.advance(WorkflowStage.INPUTS_READY)
    stuck.begin_activity("place_luminaire_at", "run-stuck")
    stuck.details["activity"]["started_at"] = "2026-12-04T00:00:00+00:00"
    stuck.status = RunStatus.READY          # 模拟「状态写了、标记没清掉」的半截收尾
    store.save(stuck)

    touched = store.reap_interrupted(pid=os.getpid())
    assert touched == ["run-stuck"]
    loaded = store.load("run-stuck")
    assert loaded.status is RunStatus.INTERRUPTED
    assert "没有收尾" in (loaded.error or "")


def test_reap_leaves_clean_ready_alone(tmp_path) -> None:
    """干净的 READY（没有在途标记）不该被重启对账动。"""
    store = ManifestStore(tmp_path)
    idle = _manifest("run-idle", pid=999_999)
    idle.mark_running()
    idle.advance(WorkflowStage.PARSED)
    idle.advance(WorkflowStage.CONFIRMED)
    idle.advance(WorkflowStage.INPUTS_READY)
    store.save(idle)

    assert store.reap_interrupted(pid=os.getpid()) == []
    assert store.load("run-idle").status is RunStatus.READY
