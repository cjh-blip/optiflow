# -*- coding: utf-8 -*-
"""Task 6.1B（补-1）：逐灯 / 分组 DALI 调光线性优化 E = A w 测试。"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from optiflow.algo import (
    CALIBRATION_STATUS,
    IesDistribution,
    Lambertian,
    PhotoFixture,
    optimize_dali_dimming,
    optimize_room_dimming,
)

IES_DIR = Path(__file__).resolve().parent.parent / "assets" / "ies"
PANEL_IES = IES_DIR / "opple_ledpanelrc-g-re298-33w-4000-wh-ct.ies"
LINEAR_IES = IES_DIR / "opple_ledtrunking-module-l15-35w-4000-120-dali.ies"

ROOM_RECT = [(0.0, 0.0), (11.9, 0.0), (11.9, 8.78), (0.0, 8.78)]
XS_POINT = [0.9455, 4.2815, 7.6175, 10.9535]
XS_LIN = [2.6135, 5.9495, 9.2855]
YS_4 = [0.959, 3.003, 5.047, 7.091]


def _make_208_fixtures() -> list[PhotoFixture]:
    p_dist = IesDistribution.from_ies_file(PANEL_IES)
    l_dist = IesDistribution.from_ies_file(LINEAR_IES)
    h_above = 3.98 - 0.75
    out: list[PhotoFixture] = []
    for y in YS_4:
        for x in XS_POINT:
            out.append(PhotoFixture(x=x, y=y, height=h_above, distribution=p_dist, power_w=33.0, label="panel"))
        for x in XS_LIN:
            out.append(PhotoFixture(x=x, y=y, height=h_above, distribution=l_dist, power_w=35.0, label="linear"))
    return out


def test_208_dali_dimming_saves_power_under_500ms() -> None:
    fixtures = _make_208_fixtures()
    desks = [
        {"id": "DESK_MAIN", "bbox": [3.9, 4.65, 9.2, 6.95], "height_m": 0.75},
        {"id": "DESK_SUB", "bbox": [4.84, 1.855, 6.24, 2.605], "height_m": 0.75},
    ]
    res = optimize_room_dimming(
        ROOM_RECT,
        fixtures,
        desks=desks,
        target_lx=500.0,
        target_u0=0.60,
        w_min=0.10,
        objective="balanced",
    )
    assert res["ok"] is True
    assert res["achievable"] is True
    assert res["calibration_status"] == CALIBRATION_STATUS
    # 验收判据：求解 < 500 ms
    assert res["solve_ms"] < 500.0
    assert len(res["weights"]) == 28
    assert all(0.10 <= w <= 1.00 for w in res["weights"])
    # 验收判据：保证桌面达标前提下，运行功耗下降 >= 10%
    assert all(d["predicted_avg_lx"] >= 500.0 for d in res["desks_after"])
    assert res["delta"]["power_saving_pct"] >= 10.0
    assert res["after"]["dimmed_lpd_w_m2"] < res["before"]["installed_lpd_w_m2"]

    # 无单独桌面时（全室工作面口径），after 全室平均照度也必须 >= target_lx
    res_room = optimize_room_dimming(
        ROOM_RECT,
        fixtures,
        target_lx=500.0,
        target_u0=0.60,
        w_min=0.10,
        objective="balanced",
    )
    assert res_room["after"]["predicted_avg_lx"] >= 500.0
    assert res_room["delta"]["power_saving_pct"] >= 10.0


def test_group_dimming_ties_same_group_weights_together() -> None:
    A = np.array([
        [400.0, 400.0, 200.0, 200.0],
        [350.0, 350.0, 250.0, 250.0],
        [300.0, 300.0, 300.0, 300.0],
    ])
    res = optimize_dali_dimming(
        A,
        [30.0, 30.0, 40.0, 40.0],
        area_m2=20.0,
        target_lx=500.0,
        group_ids=["G_WEST", "G_WEST", "G_EAST", "G_EAST"],
    )
    assert res["achievable"] is True
    assert res["weights"][0] == res["weights"][1]
    assert res["weights"][2] == res["weights"][3]
    assert set(res["group_weights"]) == {"G_WEST", "G_EAST"}


def test_uniformity_objective_improves_skewed_field() -> None:
    room = [(0.0, 0.0), (8.0, 0.0), (8.0, 6.0), (0.0, 6.0)]
    # 左右配光故意极不对称：左边大光通、右边小光通（目标 80 lx 物理可达，有调光优化空间）
    fixtures = [
        PhotoFixture(x=2.0, y=3.0, height=2.25, distribution=Lambertian(9000.0), power_w=60.0),
        PhotoFixture(x=6.0, y=3.0, height=2.25, distribution=Lambertian(3500.0), power_w=30.0),
    ]
    res = optimize_room_dimming(room, fixtures, target_lx=80.0, target_u0=0.60, objective="uniformity")
    assert res["achievable"] is True
    assert res["after"]["predicted_u0"] >= res["before"]["predicted_u0"]
    assert res["weights"][0] < res["weights"][1]


def test_unachievable_target_is_honestly_flagged() -> None:
    A = np.array([[100.0, 100.0], [100.0, 100.0]])
    res = optimize_dali_dimming(A, [20.0, 20.0], area_m2=10.0, target_lx=50000.0)
    assert res["achievable"] is False
    assert res["weights"] == [1.0, 1.0]
