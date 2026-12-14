# -*- coding: utf-8 -*-
"""v1.10.0 回归基准：多故障复合场景（过照超 LPD + C0 错向 + 暗区/倾角失调）<=3 轮、<500 ms 自动收敛验证。"""
from __future__ import annotations

import time

from optiflow import physics_diagnoser, self_correct
from optiflow.algo import IesDistribution, PhotoFixture, ROLE_MAIN, ROLE_TASK_FILL, ROLE_WALL_WASH
from optiflow.lamp_library import Photometry

_RECT_10X6 = [[0.0, 0.0], [10.0, 0.0], [10.0, 6.0], [0.0, 6.0]]


def _asym_ies(watts: float = 75.0, lumens: float = 8200.0) -> IesDistribution:
    """C0 宽配光、C90 窄配光的非对称线型灯配光（低高仰角眩光，免误触 UGR 故障）。"""
    ph = Photometry(
        version="IESNA:LM-63-2002",
        manufacturer="Bench",
        lum_cat="ASYM-BENCH",
        luminaire="Asym-75W",
        photometric_type=1,
        units_type=2,
        width=0.25,
        length=1.2,
        height=0.05,
        input_watts=watts,
        vertical_angles=(0.0, 15.0, 30.0, 45.0, 60.0, 75.0, 85.0, 90.0),
        horizontal_angles=(0.0, 90.0),
        candela=(
            # C0: 强横向展开
            (2200.0, 2600.0, 3200.0, 2500.0, 1050.0, 140.0, 10.0, 0.0),
            # C90: 较窄向下
            (2200.0, 1600.0, 750.0, 220.0, 30.0, 5.0, 0.0, 0.0),
        ),
        lumens=lumens,
    )
    return IesDistribution(ph)


def test_compound_triple_fault_converges_within_3_rounds_and_500ms() -> None:
    """复合故障基准 1：同时存在过照超 LPD + C0 错向 + 暗区 S/Hm 失衡，<= 3 轮、< 500 ms 收敛。"""
    dist = _asym_ies(watts=75.0, lumens=8200.0)
    # 9 盏 75W (675W -> LPD=11.25 > 8.0)，且 C0 错设成 90° 导致长轴暗区 U0=0.397 < 0.52 且 S/Hm=1.70 > 1.44
    fixtures = [
        PhotoFixture(x=x, y=y, height=1.9, distribution=dist, c0_deg=90.0, power_w=75.0)
        for x in (1.7, 5.0, 8.3)
        for y in (1.3, 3.0, 4.7)
    ]

    init_diag = physics_diagnoser.diagnose_lighting_physics(
        _RECT_10X6,
        fixtures,
        target_lx=300.0,
        target_u0=0.52,
        lpd_limit=8.0,
        spacing=0.60,
        margin=0.50,
    )
    assert physics_diagnoser.FAULT_OVER_ILLUMINATED_LPD in init_diag["fault_codes"]
    assert physics_diagnoser.FAULT_LOW_UNIFORMITY_ORIENTATION in init_diag["fault_codes"]
    assert physics_diagnoser.FAULT_LOW_UNIFORMITY_SH in init_diag["fault_codes"]

    t0 = time.perf_counter()
    res = self_correct.run_bounded_self_correction(
        _RECT_10X6,
        fixtures,
        strategy_id="general_office",
        target_lx=300.0,
        target_u0=0.52,
        lpd_limit=8.0,
        spacing=0.60,
        margin=0.50,
    )
    wall_ms = (time.perf_counter() - t0) * 1000.0

    assert res["ok"] is True
    assert res["status"] == "converged_l1", f"未自动收敛: {res['status']} trace={res['trace']}"
    assert res["rounds_executed"] <= 3
    assert res["elapsed_ms"] < 500.0 and wall_ms < 500.0
    assert res["escalated_to_l2"] is False
    assert res["applied"] is False and res["requires_confirmation"] is True
    assert res["final_diagnosis"]["compliant_predicted"] is True
    assert res["final_diagnosis"]["metrics"]["predicted_u0"] > init_diag["metrics"]["predicted_u0"]
    assert res["final_diagnosis"]["metrics"]["predicted_installed_lpd_w_m2"] <= 8.0


def test_compound_tilt_misaim_and_lpd_converges_within_3_rounds_and_500ms() -> None:
    """复合故障基准 2：倾角/指向失调 + 过照超 LPD 场景在 <= 3 轮、< 500 ms 内经联合优化收敛。"""
    ph = Photometry(
        version="IESNA:LM-63-2002",
        manufacturer="Bench",
        lum_cat="SPOT-75W",
        luminaire="Spot-75W",
        photometric_type=1,
        units_type=2,
        width=0.2,
        length=0.2,
        height=0.05,
        input_watts=75.0,
        vertical_angles=(0.0, 15.0, 30.0, 45.0, 60.0, 75.0, 90.0),
        horizontal_angles=(0.0,),
        candela=((3000.0, 2700.0, 2100.0, 1150.0, 400.0, 60.0, 0.0),),
        lumens=6000.0,
    )
    dist = IesDistribution(ph)
    # 错误初始倾角（外圈灯向内偏 25° 导致中心过曝 1167 lx、角落暗区 U0=0.09 且 LPD=10.0 > 8.0）
    fixtures = [
        PhotoFixture(x=2.2, y=1.8, height=2.25, distribution=dist, c0_deg=40.0, tilt_deg=25.0, power_w=75.0, role=ROLE_TASK_FILL),
        PhotoFixture(x=7.8, y=1.8, height=2.25, distribution=dist, c0_deg=140.0, tilt_deg=25.0, power_w=75.0, role=ROLE_TASK_FILL),
        PhotoFixture(x=2.2, y=4.2, height=2.25, distribution=dist, c0_deg=320.0, tilt_deg=25.0, power_w=75.0, role=ROLE_TASK_FILL),
        PhotoFixture(x=7.8, y=4.2, height=2.25, distribution=dist, c0_deg=220.0, tilt_deg=25.0, power_w=75.0, role=ROLE_TASK_FILL),
        PhotoFixture(x=3.5, y=3.0, height=2.25, distribution=dist, c0_deg=0.0, tilt_deg=0.0, power_w=75.0, role=ROLE_MAIN),
        PhotoFixture(x=6.5, y=3.0, height=2.25, distribution=dist, c0_deg=0.0, tilt_deg=0.0, power_w=75.0, role=ROLE_MAIN),
        PhotoFixture(x=5.0, y=1.2, height=2.25, distribution=dist, c0_deg=90.0, tilt_deg=25.0, power_w=75.0, role=ROLE_WALL_WASH),
        PhotoFixture(x=5.0, y=4.8, height=2.25, distribution=dist, c0_deg=270.0, tilt_deg=25.0, power_w=75.0, role=ROLE_WALL_WASH),
    ]

    init_diag = physics_diagnoser.diagnose_lighting_physics(
        _RECT_10X6, fixtures, target_lx=280.0, target_u0=0.42, lpd_limit=8.0, spacing=0.60, margin=0.50,
    )
    assert physics_diagnoser.FAULT_OVER_ILLUMINATED_LPD in init_diag["fault_codes"]
    assert physics_diagnoser.FAULT_LOW_UNIFORMITY_SH in init_diag["fault_codes"]

    t0 = time.perf_counter()
    res = self_correct.run_bounded_self_correction(
        _RECT_10X6, fixtures, target_lx=280.0, target_u0=0.42, lpd_limit=8.0, spacing=0.60, margin=0.50,
    )
    wall_ms = (time.perf_counter() - t0) * 1000.0

    assert res["ok"] is True
    assert res["status"] == "converged_l1", f"倾角+LPD复合未收敛: {res['status']} trace={res['trace']}"
    assert res["rounds_executed"] <= 3
    assert res["elapsed_ms"] < 500.0 and wall_ms < 500.0
    assert res["final_diagnosis"]["compliant_predicted"] is True
    assert res["final_diagnosis"]["metrics"]["predicted_installed_lpd_w_m2"] <= 8.0
    assert res["final_diagnosis"]["metrics"]["predicted_u0"] > init_diag["metrics"]["predicted_u0"] * 3.0


def test_impossible_under_illuminated_never_fakes_convergence() -> None:
    """对照反向验证：物理欠照不可达算例仍在 <= 3 轮强制止停并转 L2，绝不伪造达标。"""
    ph = Photometry(
        version="IESNA:LM-63-2002",
        manufacturer="Bench",
        lum_cat="TINY-5W",
        luminaire="Tiny-5W",
        photometric_type=1,
        units_type=2,
        width=0.1,
        length=0.1,
        height=0.05,
        input_watts=5.0,
        vertical_angles=(0.0, 30.0, 60.0, 90.0),
        horizontal_angles=(0.0,),
        candela=((60.0, 45.0, 15.0, 0.0),),
        lumens=120.0,
    )
    dist = IesDistribution(ph)
    fixtures = [
        PhotoFixture(x=3.0, y=3.0, height=2.25, distribution=dist, power_w=5.0),
        PhotoFixture(x=7.0, y=3.0, height=2.25, distribution=dist, power_w=5.0),
    ]
    res = self_correct.run_bounded_self_correction(
        _RECT_10X6, fixtures, target_lx=500.0, target_u0=0.60, lpd_limit=8.0,
    )
    assert res["ok"] is True
    assert res["rounds_executed"] <= 3
    assert res["escalated_to_l2"] is True
    assert res["final_diagnosis"]["compliant_predicted"] is False
