# -*- coding: utf-8 -*-
"""v1.4.0 单元测试：M3b 有界自纠偏状态机（MAX_ROUNDS=3 + 不可收敛算例反向验证）。"""
from __future__ import annotations

from optiflow import self_correct
from optiflow.algo import IesDistribution, Lambertian, PhotoFixture
from optiflow.lamp_library import Photometry

_RECT_8X6 = [[0.0, 0.0], [8.0, 0.0], [8.0, 6.0], [0.0, 6.0]]


def test_l1_converges_over_illuminated_lpd_within_3_rounds() -> None:
    # 过照且 LPD 超标（12 盏 100W/10000lm -> LPD=25 W/m² > 8.0）：通过 DALI 降功率在 1-2 轮内 L1 收敛
    fixtures = [
        PhotoFixture(x=x, y=y, height=2.25, distribution=Lambertian(flux=10000.0), power_w=100.0)
        for x in (1.5, 4.0, 6.5)
        for y in (1.0, 2.3, 3.7, 5.0)
    ]
    res = self_correct.run_bounded_self_correction(
        _RECT_8X6,
        fixtures,
        target_lx=300.0,
        target_u0=0.60,
        lpd_limit=8.0,
    )
    assert res["ok"] is True
    assert res["status"] == "converged_l1"
    assert 1 <= res["rounds_executed"] <= self_correct.MAX_ROUNDS
    assert res["escalated_to_l2"] is False
    assert res["applied"] is False and res["requires_confirmation"] is True
    assert res["final_diagnosis"]["metrics"]["predicted_installed_lpd_w_m2"] <= 8.0


def test_l1_rotates_asymmetric_c0_90_deg() -> None:
    rect_12x4 = [[0.0, 0.0], [12.0, 0.0], [12.0, 4.0], [0.0, 4.0]]
    ph = Photometry(
        version="IESNA:LM-63-2002",
        manufacturer="Test",
        lum_cat="A-1",
        luminaire="Asym",
        photometric_type=1,
        units_type=2,
        width=0.3,
        length=1.2,
        height=0.05,
        input_watts=30.0,
        vertical_angles=(0.0, 15.0, 30.0, 45.0, 60.0, 75.0, 85.0, 90.0),
        horizontal_angles=(0.0, 90.0),
        candela=(
            (1200.0, 1100.0, 700.0, 200.0, 30.0, 5.0, 0.0, 0.0),
            (1200.0, 1400.0, 1800.0, 1900.0, 1400.0, 400.0, 20.0, 0.0),
        ),
        lumens=3200.0,
    )
    dist = IesDistribution(ph)
    fixtures = [
        PhotoFixture(x=3.0, y=2.0, height=2.2, distribution=dist, c0_deg=0.0, power_w=30.0),
        PhotoFixture(x=9.0, y=2.0, height=2.2, distribution=dist, c0_deg=0.0, power_w=30.0),
    ]
    res = self_correct.run_bounded_self_correction(rect_12x4, fixtures, target_lx=80.0, target_u0=0.65, lpd_limit=8.0)
    assert res["ok"] is True
    assert res["rounds_executed"] >= 1
    assert any(t["action_taken"] == "l1_rotate_c0_90_deg" for t in res["trace"])
    assert res["final_diagnosis"]["metrics"]["predicted_u0"] > res["initial_diagnosis"]["metrics"]["predicted_u0"]


def test_non_convergent_case_stops_within_3_rounds_and_escalates_l2_reverse_validation() -> None:
    """反向验证：构造物理不可收敛算例（2 盏 100 lm 对 100 m² / 500 lx），证实 <= 3 轮止停并出 L2 方案（零死循环）。"""
    rect_10x10 = [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]]
    impossible_fixtures = [
        PhotoFixture(x=3.0, y=5.0, height=2.5, distribution=Lambertian(flux=100.0), power_w=5.0),
        PhotoFixture(x=7.0, y=5.0, height=2.5, distribution=Lambertian(flux=100.0), power_w=5.0),
    ]
    res = self_correct.run_bounded_self_correction(
        rect_10x10,
        impossible_fixtures,
        target_lx=500.0,
        target_u0=0.60,
        lpd_limit=8.0,
    )
    assert res["ok"] is True
    assert res["rounds_executed"] <= 3
    assert res["rounds_executed"] == 2  # 连续 2 轮改善 < 2% 提前止停
    assert res["escalated_to_l2"] is True
    assert res["status"] in ("escalated_l2_stalled", "escalated_l2_max_rounds")
    assert len(res["l2_proposals"]) >= 2
    assert res["applied"] is False and res["requires_confirmation"] is True
