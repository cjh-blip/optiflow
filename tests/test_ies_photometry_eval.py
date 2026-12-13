# -*- coding: utf-8 -*-
"""Task 6.1：A1 进程内 IES 真实光度评估器与灯库快筛测试（零 DIALux 依赖）。"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from optiflow.algo import (
    CALIBRATION_STATUS,
    IesDistribution,
    Lambertian,
    PhotoFixture,
    build_response_matrix,
    evaluate,
    evaluate_ies_field,
    point_illuminance,
    screen_lamp_library,
)
from optiflow.lamp_library import Photometry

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
            out.append(PhotoFixture(x=x, y=y, height=h_above, distribution=p_dist, power_w=33.0, label="panel-33w"))
        for x in XS_LIN:
            out.append(PhotoFixture(x=x, y=y, height=h_above, distribution=l_dist, power_w=35.0, label="linear-35w"))
    return out


def test_ies_distribution_symmetry_folding_and_scalar_match() -> None:
    ph_quad = Photometry(
        version="IESNA:LM-63-2002",
        manufacturer="TEST",
        lum_cat="Q",
        luminaire="Q",
        photometric_type=1,
        units_type=2,
        width=0.6,
        length=0.6,
        height=0.05,
        input_watts=30.0,
        vertical_angles=(0.0, 30.0, 60.0, 90.0),
        horizontal_angles=(0.0, 45.0, 90.0),
        candela=(
            (1000.0, 800.0, 400.0, 0.0),
            (1000.0, 700.0, 300.0, 0.0),
            (1000.0, 600.0, 200.0, 0.0),
        ),
        lumens=2500.0,
    )
    dist = IesDistribution(ph_quad)
    # C0-C90 四象限对称：30°、150°、210°、330° 应当完全相同
    vals = [dist.intensity(45.0, ang) for ang in (30.0, 150.0, 210.0, 330.0)]
    assert vals[0] == pytest.approx(vals[1], rel=1e-9)
    assert vals[0] == pytest.approx(vals[2], rel=1e-9)
    assert vals[0] == pytest.approx(vals[3], rel=1e-9)
    # 垂直角超出最大 90°（上半球）应返回 0
    assert dist.intensity(105.0, 0.0) == 0.0
    # 标量与向量化逐位一致
    vec = dist.intensity_vectorized(np.array([15.0, 45.0, 110.0]), np.array([22.5, 135.0, 0.0]))
    assert vec[0] == pytest.approx(dist.intensity(15.0, 22.5), rel=1e-9)
    assert vec[1] == pytest.approx(dist.intensity(45.0, 135.0), rel=1e-9)
    assert vec[2] == 0.0


def test_lambertian_and_dimming_linearity_backward_compatible() -> None:
    fixtures_full = [
        PhotoFixture(x=3.0, y=3.0, height=2.25, distribution=Lambertian(3000.0), dimming=1.0),
        PhotoFixture(x=7.0, y=3.0, height=2.25, distribution=Lambertian(3000.0), dimming=1.0),
    ]
    fixtures_half = [
        PhotoFixture(x=3.0, y=3.0, height=2.25, distribution=Lambertian(3000.0), dimming=0.5),
        PhotoFixture(x=7.0, y=3.0, height=2.25, distribution=Lambertian(3000.0), dimming=0.5),
    ]
    room = [(0.0, 0.0), (10.0, 0.0), (10.0, 6.0), (0.0, 6.0)]
    rep_full = evaluate(room, fixtures_full, spacing=0.5, margin=0.5)
    rep_half = evaluate(room, fixtures_half, spacing=0.5, margin=0.5)
    assert rep_half.e_avg == pytest.approx(rep_full.e_avg * 0.5, rel=1e-6)
    assert point_illuminance(5.0, 3.0, fixtures_half) == pytest.approx(
        0.5 * point_illuminance(5.0, 3.0, fixtures_full), rel=1e-9
    )

    pts = [(2.0, 2.0), (5.0, 3.0), (8.0, 4.0)]
    A = build_response_matrix(pts, fixtures_full, maintenance_factor=1.0, occlusion=False)
    assert A.shape == (3, 2)
    e_sum = A @ np.array([0.4, 0.7])
    e_split = A @ np.array([0.4, 0.0]) + A @ np.array([0.0, 0.7])
    assert np.allclose(e_sum, e_split)


def test_evaluate_208_ies_field_speed_predicted_prefix_and_grid() -> None:
    fixtures = _make_208_fixtures()
    desks = [
        {"id": "DESK_1", "bbox": [3.9, 4.65, 9.2, 6.95], "height_m": 0.75},
        {"id": "DESK_2", "bbox": [4.84, 1.855, 6.24, 2.605], "height_m": 0.75},
    ]
    res = evaluate_ies_field(
        ROOM_RECT,
        fixtures,
        spacing=0.25,
        margin=0.5,
        maintenance_factor=0.80,
        desks=desks,
        target_lx=500.0,
        u0_min=0.60,
        return_grid=True,
    )
    assert res["calibration_status"] == CALIBRATION_STATUS
    assert "DIALux" in res["disclaimer"]
    assert res["elapsed_ms"] < 400.0
    assert res["luminaire_count"] == 28
    # 真实 28 盏 33/35W Opple 在 3.98m 房间预估照度处于合理 500~1200 lx 量级
    assert 500.0 <= res["predicted_avg_lx"] <= 1200.0
    assert 0.3 <= res["predicted_u0"] <= 1.0
    assert res["predicted_installed_power_w"] == pytest.approx(16 * 33.0 + 12 * 35.0)
    assert res["desk_summary"] is not None and res["desk_summary"]["count"] == 2
    assert "grid" in res and len(res["grid"]["xs"]) > 5 and len(res["grid"]["ys"]) > 5


def test_screen_lamp_library_returns_ranked_candidates_with_sha256() -> None:
    positions = [{"x": x, "y": y, "z": 3.98} for y in YS_4 for x in XS_POINT]
    res = screen_lamp_library(
        ROOM_RECT,
        positions,
        ceiling_h_m=3.98,
        target_lx=300.0,
        u0_min=0.60,
        spacing=0.75,
        top_k=5,
    )
    assert res["ok"] is True
    assert res["evaluated_count"] >= 10
    assert len(res["candidates"]) == 5
    assert res["calibration_status"] == CALIBRATION_STATUS
    first = res["candidates"][0]
    assert first["ies_sha256"] and len(first["ies_sha256"]) == 64
    assert "predicted_avg_lx" in first and "predicted_u0" in first and "predicted_lpd_w_m2" in first
