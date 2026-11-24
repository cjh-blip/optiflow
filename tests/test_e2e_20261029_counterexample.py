"""2026-10-29 真机反例：选灯 4 件，DIALux 实际落 12 件。

这不是「历史故事」，是交付闸门的回归夹具：
- 数量不一致必须失败；
- 失败时不能出报告（没有 report / dialux_report 产物）；
- 报告与事件里不能出现 delivered。

素材来自 `D:\\tmp\\e2e_B\\lum_pick.json` 与 `room_12lamps_20261029.evo`
（同源副本 `D:\\光枢\\02_真机与DIALux\\真机产物_e2e_B`）。fixture 只保留
决策所需的数字与 IES 路径，`.evo` 本体不入库。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from optiflow.fsutil import sha256_file
from optiflow.run_manifest import (
    QuantityMismatch,
    RunManifest,
    RunStatus,
    SelectionItem,
    SelectionSnapshot,
    WorkflowStage,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "e2e_20261029"


def _selection() -> SelectionSnapshot:
    doc = json.loads((FIXTURES / "lum_pick.json").read_text(encoding="utf-8"))
    items = []
    for row in doc["luminaires"]:
        ies_path = row.get("ies_path")
        ies_sha = (sha256_file(ies_path)
                   if ies_path and Path(ies_path).is_file() else None)
        items.append(SelectionItem(
            count=int(row["count"]),
            sku=row.get("sku") or "",
            name=row.get("name") or "",
            rated_power_w=row.get("watt"),
            cct_k=None,
            ra=None,
            ies_path=ies_path,
            ies_sha256=ies_sha,
        ))
    return SelectionSnapshot(items=items, basis="2026-10-29 e2e_B 选灯")


def _run_at_selected() -> RunManifest:
    manifest = RunManifest(
        run_id="run-20261029", project_id="e2e_B",
        input={"kind": "stf", "source": "room_12lamps_20261029.evo"},
        input_fingerprint="fixture",
    )
    manifest.mark_running()
    manifest.advance(WorkflowStage.PARSED)
    manifest.advance(WorkflowStage.CONFIRMED)
    manifest.select(_selection())
    return manifest


def test_fixture_numbers_are_the_incident() -> None:
    doc = json.loads((FIXTURES / "dialux_result_20261029.json").read_text(encoding="utf-8"))
    assert doc["selected_count"] == 4
    assert doc["actual_count"] == 12
    assert doc["illuminance_avg"] == 1129.0
    assert doc["power_density"] == 22.5
    assert _selection().total_count == 4


def test_quantity_mismatch_fails_and_blocks_report_and_delivery() -> None:
    manifest = _run_at_selected()
    assert manifest.selection is not None
    assert manifest.selection.total_count == 4

    with pytest.raises(QuantityMismatch, match="4 件.*12 件"):
        manifest.record_real_results(
            actual_count=12,
            metrics={"illuminance_avg": 1129.0, "power_density": 22.5},
        )

    assert manifest.status is RunStatus.FAILED
    assert manifest.stage is WorkflowStage.SELECTED
    assert manifest.artifact("dialux_report") is None
    assert manifest.artifact("report") is None
    assert all(event.value != "delivered" for event in manifest.events)
    with pytest.raises(ValueError, match="dialux_report"):
        manifest.deliver()


def test_matching_count_can_still_deliver(tmp_path) -> None:
    """正控：数量对上并拿到 dialux_report 时，交付闸门不应误杀。"""
    manifest = _run_at_selected()
    report = tmp_path / "dialux_report.pdf"
    report.write_bytes(b"%PDF-1.4 fake report for fixture")
    manifest.record_real_results(
        actual_count=4,
        metrics={"illuminance_avg": 714.0, "power_density": 7.2},
        report_path=report,
    )
    manifest.deliver()
    assert manifest.stage is WorkflowStage.DELIVERED
    assert manifest.status is RunStatus.DONE
