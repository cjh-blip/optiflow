# -*- coding: utf-8 -*-
"""v1.3.0 单元测试：M3a 物理归因诊断器 6 类不良布灯夹具 6/6 精准命中验证。"""
from __future__ import annotations

from optiflow import physics_diagnoser as pd
from optiflow.algo import IesDistribution, Lambertian, PhotoFixture
from optiflow.lamp_library import Photometry

_RECT_8X6 = [[0.0, 0.0], [8.0, 0.0], [8.0, 6.0], [0.0, 6.0]]


def _make_photometry(
    *,
    c0_curve: tuple[float, ...],
    c90_curve: tuple[float, ...] | None = None,
    lumens: float = 3500.0,
    watts: float = 35.0,
) -> IesDistribution:
    verts = (0.0, 15.0, 30.0, 45.0, 60.0, 75.0, 85.0, 90.0)
    if c90_curve is None:
        horiz = (0.0,)
        candela = (c0_curve,)
    else:
        horiz = (0.0, 90.0)
        candela = (c0_curve, c90_curve)
    ph = Photometry(
        version="IESNA:LM-63-2002",
        manufacturer="Test",
        lum_cat="T-1",
        luminaire="TestLum",
        photometric_type=1,
        units_type=2,
        width=0.6,
        length=0.6,
        height=0.05,
        input_watts=watts,
        vertical_angles=verts,
        horizontal_angles=horiz,
        candela=candela,
        lumens=lumens,
    )
    return IesDistribution(ph)


def test_six_fault_fixtures_hit_6_of_6() -> None:
    # 1. under_illuminated_global（1 盏 500 lm 低光通面对 48 m² / 300 lx）
    f_under = [PhotoFixture(x=4.0, y=3.0, height=2.25, distribution=Lambertian(flux=500.0), power_w=8.0)]
    r1 = pd.diagnose_lighting_physics(_RECT_8X6, f_under, target_lx=300.0, target_u0=0.60, lpd_limit=8.0)
    assert pd.FAULT_UNDER_ILLUMINATED in r1["fault_codes"]
    assert r1["compliant_predicted"] is False

    # 2. over_illuminated_lpd_fail（12 盏 100W / 12000lm，照度富余且 LPD=25 W/m² > 8.0）
    f_over = [
        PhotoFixture(x=x, y=y, height=2.25, distribution=Lambertian(flux=12000.0), power_w=100.0)
        for x in (1.5, 4.0, 6.5)
        for y in (1.0, 2.3, 3.7, 5.0)
    ]
    r2 = pd.diagnose_lighting_physics(_RECT_8X6, f_over, target_lx=300.0, target_u0=0.60, lpd_limit=8.0)
    assert pd.FAULT_OVER_ILLUMINATED_LPD in r2["fault_codes"]

    # 3. low_uniformity_sh_ratio（12x8 m 大房间仅中间放 2 盏低挂 2.0m 灯，S/Hm >> 允许值）
    rect_12x8 = [[0.0, 0.0], [12.0, 0.0], [12.0, 8.0], [0.0, 8.0]]
    narrow_dist = _make_photometry(c0_curve=(3500.0, 2400.0, 900.0, 200.0, 40.0, 5.0, 0.0, 0.0))
    f_sh = [
        PhotoFixture(x=5.0, y=4.0, height=2.0, distribution=narrow_dist, power_w=35.0),
        PhotoFixture(x=7.0, y=4.0, height=2.0, distribution=narrow_dist, power_w=35.0),
    ]
    r3 = pd.diagnose_lighting_physics(rect_12x8, f_sh, target_lx=100.0, target_u0=0.60, lpd_limit=8.0)
    assert pd.FAULT_LOW_UNIFORMITY_SH in r3["fault_codes"]
    ev3 = next(f["evidence"] for f in r3["findings"] if f["fault_code"] == pd.FAULT_LOW_UNIFORMITY_SH)
    assert ev3["actual_sh_ratio"] > ev3["allowed_sh_ratio"]
    assert len(ev3["dark_spots"]) >= 1

    # 4. low_uniformity_orientation（狭长房间 12x4 m，强非对称配光 C0 沿着窄向 Y 照，旋转 90° 沿着长向 X 显著提 U0）
    rect_12x4 = [[0.0, 0.0], [12.0, 0.0], [12.0, 4.0], [0.0, 4.0]]
    asym_dist = _make_photometry(
        c0_curve=(1200.0, 1100.0, 700.0, 200.0, 30.0, 5.0, 0.0, 0.0),   # C0（沿 X）窄配光
        c90_curve=(1200.0, 1400.0, 1800.0, 1900.0, 1400.0, 400.0, 20.0, 0.0),  # C90（沿 Y）宽配光
    )
    f_orient = [
        PhotoFixture(x=3.0, y=2.0, height=2.2, distribution=asym_dist, c0_deg=0.0, power_w=30.0),
        PhotoFixture(x=9.0, y=2.0, height=2.2, distribution=asym_dist, c0_deg=0.0, power_w=30.0),
    ]
    r4 = pd.diagnose_lighting_physics(rect_12x4, f_orient, target_lx=80.0, target_u0=0.70, lpd_limit=8.0)
    assert pd.FAULT_LOW_UNIFORMITY_ORIENTATION in r4["fault_codes"]

    # 5. ugr_risk_high_angle（65°-85° 极高仰角眩光光强分布）
    glare_dist = _make_photometry(c0_curve=(500.0, 600.0, 800.0, 1400.0, 2200.0, 2600.0, 1800.0, 200.0))
    f_glare = [
        PhotoFixture(x=x, y=y, height=2.25, distribution=glare_dist, power_w=40.0)
        for x in (2.0, 6.0)
        for y in (1.5, 4.5)
    ]
    r5 = pd.diagnose_lighting_physics(_RECT_8X6, f_glare, target_lx=200.0, target_u0=0.40, lpd_limit=10.0)
    assert pd.FAULT_UGR_HIGH_ANGLE in r5["fault_codes"]

    # 6. sim_vs_predicted_drift（DIALux 实测与 Tier 1 预估偏差 > 20%）
    f_ok = [
        PhotoFixture(x=x, y=y, height=2.25, distribution=Lambertian(flux=3500.0), power_w=30.0)
        for x in (2.0, 6.0)
        for y in (1.5, 4.5)
    ]
    r6 = pd.diagnose_lighting_physics(
        _RECT_8X6,
        f_ok,
        target_lx=150.0,
        target_u0=0.50,
        measured={"avg_lx": 600.0, "u0": 0.40},
    )
    assert pd.FAULT_SIM_DRIFT in r6["fault_codes"]
    ev6 = next(f["evidence"] for f in r6["findings"] if f["fault_code"] == pd.FAULT_SIM_DRIFT)
    assert ev6["avg_drift_pct"] > 20.0
