"""给定灯位：SelectionSnapshot → TaskSpec.fixtures → STF，且评估可复现。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from optiflow.adapters.dialux.adapter import task_to_dialux_ir
from optiflow.adapters.dialux.stf import write_stf
from optiflow.algo.engine import plan_layout
from optiflow.given_layout import evaluate_given_layout, fixtures_from_selection
from optiflow.ir import Geometry, Metric, Point, Space, TaskSpec
from optiflow.run_manifest import SelectionItem, SelectionPlacement, SelectionSnapshot

ROOM = [(0.0, 0.0), (10.0, 0.0), (10.0, 8.0), (0.0, 8.0)]


def _task() -> TaskSpec:
    return TaskSpec(
        kind="layout",
        spaces=[Space(
            id="r1", name="给定灯位测试", room_type="meeting_room",
            geometry=Geometry(kind="room", height=3.0,
                              outline=[Point(x=x, y=y) for x, y in ROOM]),
            work_plane=0.75,
            reflectance={"ceiling": 0.7, "wall": 0.5, "floor": 0.2},
        )],
        constraints=[Metric(name="illuminance_avg", target=300.0, unit="lx")],
        extra={"flux": 3000.0, "maintenance_factor": 0.8},
    )


def _selection(count: int = 30) -> SelectionSnapshot:
    # 6×5 网格，坐标互不重复；rotation 用可辨识的 Z 角
    placements = []
    i = 0
    for row in range(5):
        for col in range(6):
            placements.append(SelectionPlacement(
                x=0.8 + col * 1.7, y=0.8 + row * 1.6, z=3.0,
                rotation=[0.0, 0.0, float((i % 4) * 90)],
                sku="TEST-LED", name=f"给定灯{i+1}",
            ))
            i += 1
    assert len(placements) == count
    return SelectionSnapshot(
        items=[SelectionItem(count=count, sku="TEST-LED", name="测试灯",
                             rated_power_w=30.0)],
        layout_source="external",
        placements=placements,
        basis="外部给定 30 个灯位",
    )


def test_external_placements_become_fixtures_and_stf_preserves_them(tmp_path: Path) -> None:
    selection = _selection()
    fixtures = fixtures_from_selection(selection, default_z=3.0)
    assert len(fixtures) == 30
    assert fixtures[0].position.x == pytest.approx(0.8)
    assert fixtures[0].position.y == pytest.approx(0.8)
    assert fixtures[0].properties["rot_z"] == 0.0
    assert fixtures[1].properties["rot_z"] == 90.0

    task = _task().model_copy(update={"fixtures": fixtures})
    dialux_ir = task_to_dialux_ir(task, project_name="given_test")
    luminaires = dialux_ir["storeys"][0]["spaces"][0]["luminaires"]
    assert len(luminaires) == 30

    stf = write_stf(dialux_ir, tmp_path / "given.stf")
    text = stf.read_text(encoding="gbk")
    pos_lines = [ln for ln in text.splitlines() if ".Pos=" in ln]
    rot_lines = [ln for ln in text.splitlines() if ".Rot=" in ln]
    assert len(pos_lines) == 30
    assert len(rot_lines) == 30

    got = [tuple(float(v) for v in ln.split("=", 1)[1].split()) for ln in pos_lines]
    want = [tuple(round(v, 6) for v in (f.position.x, f.position.y, f.position.z))
            for f in fixtures]
    assert got == want
    assert "Lum1.Rot=0 0 0" in text
    assert "Lum2.Rot=0 0 90" in text


def test_given_layout_evaluation_is_deterministic() -> None:
    selection = _selection()
    fixtures = fixtures_from_selection(selection, default_z=3.0)
    task = _task().model_copy(update={"fixtures": fixtures})

    first = evaluate_given_layout(task, fixtures)
    second = evaluate_given_layout(task, fixtures)
    assert first == second
    assert first["fixture_count"] == 30
    assert first["u0"] == pytest.approx(first["illuminance_min"] / first["illuminance_avg"])
    assert first["u0"] > 0
    assert first["power_density"] > 0
    assert len(first["positions"]) == 30


def test_external_placement_count_must_match_items() -> None:
    snap = SelectionSnapshot(
        items=[SelectionItem(count=30, sku="A")],
        layout_source="external",
        placements=[SelectionPlacement(x=1.0, y=1.0) for _ in range(29)],
    )
    with pytest.raises(ValueError, match="不一致"):
        snap.validate_layout()


def test_algorithm_selection_cannot_smuggle_placements() -> None:
    snap = SelectionSnapshot(
        items=[SelectionItem(count=1, sku="A")],
        layout_source="algorithm",
        placements=[SelectionPlacement(x=1.0, y=1.0)],
    )
    with pytest.raises(ValueError, match="algorithm"):
        snap.validate_layout()
    # 序列化不丢字段（下游能看见它，不会静默丢灯位）
    assert "placements" in json.loads(snap.model_dump_json())


def test_external_duplicate_placements_are_rejected_with_pairs() -> None:
    """30 个实体只有 16 个唯一圆心时，不许静默按 30 盏布灯。"""
    snap = SelectionSnapshot(
        items=[SelectionItem(count=2, sku="A")],
        layout_source="external",
        placements=[
            SelectionPlacement(x=1.0, y=2.0, z=3.0),
            SelectionPlacement(x=1.0, y=2.0, z=3.0),
        ],
    )
    with pytest.raises(ValueError) as exc:
        snap.validate_layout()
    msg = str(exc.value)
    assert "重复坐标" in msg
    assert "0.05 m" in msg
    assert "第 1 与第 2 个" in msg
    assert "(1.000,2.000,3.000)" in msg


def test_duplicate_tolerance_is_strict_at_005_m() -> None:
    near = SelectionSnapshot(
        items=[SelectionItem(count=2, sku="A")],
        layout_source="external",
        placements=[
            SelectionPlacement(x=1.0, y=1.0, z=3.0),
            SelectionPlacement(x=1.04, y=1.0, z=3.0),
        ],
    )
    with pytest.raises(ValueError, match="重复坐标"):
        near.validate_layout()

    just_outside = SelectionSnapshot(
        items=[SelectionItem(count=2, sku="A")],
        layout_source="external",
        placements=[
            SelectionPlacement(x=1.0, y=1.0, z=3.0),
            SelectionPlacement(x=1.05, y=1.0, z=3.0),
        ],
    )
    just_outside.validate_layout()  # 等于阈值不拦；小于才拦


def test_given_layout_evaluation_carries_u0_calibration() -> None:
    selection = _selection()
    fixtures = fixtures_from_selection(selection, default_z=3.0)
    task = _task().model_copy(update={"fixtures": fixtures})
    result = evaluate_given_layout(task, fixtures)
    calib = result["u0_calibration"]
    assert calib["algorithm_u0"] == pytest.approx(0.6836)
    assert calib["dialux_u0"] == pytest.approx(0.68)
    assert calib["algorithm_minus_dialux"] == pytest.approx(0.0036)
    assert calib["cross_check_208_28"]["status"] == "pending"
    assert calib["cross_check_208_28"]["algorithm_u0"] == pytest.approx(0.4631)
    illum = result["illuminance_calibration"]
    assert illum["algorithm"]["illuminance_lx"] == pytest.approx(603.9)
    assert illum["dialux"]["illuminance_lx"] == pytest.approx(714.0)
    assert illum["algorithm_minus_dialux_pct"] == pytest.approx(-15.42)
    assert illum["uf_gap"] == pytest.approx(0.1355)


def test_plan_records_u0_calibration_in_assumptions_and_metric_status() -> None:
    plan = plan_layout(_task())
    room = plan.rooms[0]
    assert any("0.6836" in a and "DIALux" in a for a in plan.assumptions)
    assert any("照度口径校准" in a and "603.9" in a for a in plan.assumptions)
    assert room.metric_status["uniformity_u0_calibration"] == "single_case:+0.0036"
    assert room.metric_status["illuminance_avg_calibration"] == "single_case:-15.4%"


def test_k_scaling_expectation_is_written_for_large_room() -> None:
    task = _task()
    task.spaces[0].geometry = Geometry(
        kind="room", height=3.0,
        outline=[Point(x=0.0, y=0.0), Point(x=20.0, y=0.0),
                 Point(x=20.0, y=15.0), Point(x=0.0, y=15.0)])
    plan = plan_layout(task)
    assert any("K=3~4" in a and "20%~25%" in a and "未验证" in a
               for a in plan.assumptions)
