# -*- coding: utf-8 -*-
"""v1.8.0 单元测试：跨角色多品牌混配 + 竖直倾角 (Tilt) / DALI 联合优化与反向验证。"""
from __future__ import annotations

import numpy as np

from optiflow import meta_strategy, self_correct
from optiflow.algo import (
    IesDistribution,
    Lambertian,
    PhotoFixture,
    ROLE_MAIN,
    ROLE_TASK_FILL,
    ROLE_WALL_WASH,
    assign_roles_and_mix_brands,
    evaluate_ies_field,
    evaluate_vertical_wall_illuminance,
    optimize_tilt_and_dimming,
)
from optiflow.lamp_library import Photometry

_RECT_10X6 = [[0.0, 0.0], [10.0, 0.0], [10.0, 6.0], [0.0, 6.0]]


def _make_ies_photometry(
    brand: str,
    model: str,
    *,
    lumens: float,
    watts: float,
    candela_curve: tuple[float, ...],
) -> Photometry:
    return Photometry(
        version="IESNA:LM-63-2002",
        manufacturer=brand,
        lum_cat=model,
        luminaire=model,
        photometric_type=1,
        units_type=2,
        width=0.3,
        length=0.3,
        height=0.05,
        input_watts=watts,
        vertical_angles=(0.0, 15.0, 30.0, 45.0, 60.0, 75.0, 90.0),
        horizontal_angles=(0.0,),
        candela=(candela_curve,),
        lumens=lumens,
    )


def _brand_library() -> list[dict]:
    # 品牌 A (OPPLE): 宽配光高光效主照明面板
    ph_main = _make_ies_photometry(
        "OPPLE", "Panel-Wide-32W", lumens=4200.0, watts=32.0,
        candela_curve=(1350.0, 1300.0, 1180.0, 960.0, 620.0, 220.0, 0.0),
    )
    # 品牌 B (LEDVANCE): 中配光低眩光桌周补光筒灯
    ph_task = _make_ies_photometry(
        "LEDVANCE", "Downlight-Task-24W", lumens=3100.0, watts=24.0,
        candela_curve=(2100.0, 1850.0, 1250.0, 520.0, 120.0, 25.0, 0.0),
    )
    # 品牌 C (LTS): 窄配光高轴向光强洗墙射灯
    ph_wall = _make_ies_photometry(
        "LTS", "WallSpot-18W", lumens=2400.0, watts=18.0,
        candela_curve=(4200.0, 2800.0, 900.0, 220.0, 40.0, 5.0, 0.0),
    )
    return [
        {"sku": "OPPLE-MAIN-32W", "model": "Panel-Wide-32W", "manufacturer": "OPPLE", "kind": "panel", "power_w": 32.0, "role_tags": ["main"], "_photometry": ph_main},
        {"sku": "LEDVANCE-TASK-24W", "model": "Downlight-Task-24W", "manufacturer": "LEDVANCE", "kind": "downlight", "power_w": 24.0, "role_tags": ["task_fill"], "_photometry": ph_task},
        {"sku": "LTS-WALL-18W", "model": "WallSpot-18W", "manufacturer": "LTS", "kind": "point", "power_w": 18.0, "role_tags": ["wall_wash"], "_photometry": ph_wall},
    ]


def test_tilt_deg_zero_backward_compat_and_reverse_validation() -> None:
    """反向验证：tilt_deg=0 向后兼容；tilt_deg=25 显著改变照度网格并沿 +C0 偏移光斑重心。"""
    ph_spot = _make_ies_photometry(
        "LTS", "Spot-25", lumens=3000.0, watts=25.0,
        candela_curve=(4500.0, 3000.0, 900.0, 180.0, 30.0, 5.0, 0.0),
    )
    dist = IesDistribution(ph_spot)

    f0 = PhotoFixture(x=5.0, y=3.0, height=2.25, distribution=dist, c0_deg=0.0, power_w=25.0, tilt_deg=0.0)
    f0_default = PhotoFixture(x=5.0, y=3.0, height=2.25, distribution=dist, c0_deg=0.0, power_w=25.0)
    f25 = PhotoFixture(x=5.0, y=3.0, height=2.25, distribution=dist, c0_deg=0.0, power_w=25.0, tilt_deg=25.0)

    r0_def = evaluate_ies_field(_RECT_10X6, [f0_default], spacing=0.5, margin=0.2, return_grid=True)
    r0 = evaluate_ies_field(_RECT_10X6, [f0], spacing=0.5, margin=0.2, return_grid=True)
    r25 = evaluate_ies_field(_RECT_10X6, [f25], spacing=0.5, margin=0.2, return_grid=True)

    assert r0_def["predicted_avg_lx"] == r0["predicted_avg_lx"]
    assert r0_def["grid"]["values"] == r0["grid"]["values"]

    g0 = np.asarray([[0.0 if v is None else float(v) for v in row] for row in r0["grid"]["values"]])
    g25 = np.asarray([[0.0 if v is None else float(v) for v in row] for row in r25["grid"]["values"]])
    max_diff = float(np.max(np.abs(g25 - g0)))
    assert max_diff > 100.0, f"倾角变化应显著改变光斑分布，实测 max_diff={max_diff}"

    # 计算光斑 X 重心：tilt_deg=+25 朝向 C0=0 (+X) 时重心明显向 +X 偏移
    xs = np.asarray(r0["grid"]["xs"], dtype=np.float64)[None, :]
    cx0 = float(np.sum(g0 * xs) / np.sum(g0))
    cx25 = float(np.sum(g25 * xs) / np.sum(g25))
    assert cx25 - cx0 > 0.35, f"光斑重心未沿 +C0 偏移: cx0={cx0:.3f}, cx25={cx25:.3f}"

    # 朗伯配光也应受 tilt_deg 影响
    lam0 = evaluate_ies_field(_RECT_10X6, [PhotoFixture(x=5.0, y=3.0, height=2.25, distribution=Lambertian(3000.0), c0_deg=0.0, tilt_deg=0.0)], spacing=0.5, margin=0.2, return_grid=True)
    lam25 = evaluate_ies_field(_RECT_10X6, [PhotoFixture(x=5.0, y=3.0, height=2.25, distribution=Lambertian(3000.0), c0_deg=0.0, tilt_deg=25.0)], spacing=0.5, margin=0.2, return_grid=True)
    gl0 = np.asarray([[0.0 if v is None else float(v) for v in row] for row in lam0["grid"]["values"]])
    gl25 = np.asarray([[0.0 if v is None else float(v) for v in row] for row in lam25["grid"]["values"]])
    assert float(np.max(np.abs(gl25 - gl0))) > 20.0


def test_cross_role_multi_brand_mix_and_joint_tilt_dali_beats_single_model() -> None:
    """跨角色多品牌混配 + (tilt_deg, dimming) 联合优化在均匀度、LPD 与墙面垂直照度上全面优于单型号满功率。"""
    lib = _brand_library()
    desks = [{"id": "conf-table", "bbox": [3.0, 2.0, 7.0, 4.0], "height_m": 0.75}]
    positions = [
        # 主照明 (4 盏中心偏中区)
        {"x": 2.5, "y": 2.5, "z": 3.0, "role": ROLE_MAIN},
        {"x": 2.5, "y": 3.5, "z": 3.0, "role": ROLE_MAIN},
        {"x": 7.5, "y": 2.5, "z": 3.0, "role": ROLE_MAIN},
        {"x": 7.5, "y": 3.5, "z": 3.0, "role": ROLE_MAIN},
        # 桌周补光 (4 盏)
        {"x": 4.0, "y": 2.2, "z": 3.0, "role": ROLE_TASK_FILL},
        {"x": 6.0, "y": 2.2, "z": 3.0, "role": ROLE_TASK_FILL},
        {"x": 4.0, "y": 3.8, "z": 3.0, "role": ROLE_TASK_FILL},
        {"x": 6.0, "y": 3.8, "z": 3.0, "role": ROLE_TASK_FILL},
        # 洗墙灯 (4 盏对称贴墙)
        {"x": 2.5, "y": 0.7, "z": 3.0, "role": ROLE_WALL_WASH},
        {"x": 7.5, "y": 0.7, "z": 3.0, "role": ROLE_WALL_WASH},
        {"x": 2.5, "y": 5.3, "z": 3.0, "role": ROLE_WALL_WASH},
        {"x": 7.5, "y": 5.3, "z": 3.0, "role": ROLE_WALL_WASH},
    ]

    # 基线：单型号满功率 (全部用大功率宽配光主灯 60W 替代，tilt=0, dimming=1.0)
    ph_single = _make_ies_photometry(
        "Single", "Uniform-60W", lumens=5200.0, watts=60.0,
        candela_curve=(2000.0, 1800.0, 1300.0, 700.0, 260.0, 60.0, 0.0),
    )
    single_fix = [
        PhotoFixture(x=p["x"], y=p["y"], height=2.25, distribution=IesDistribution(ph_single), power_w=60.0, tilt_deg=0.0)
        for p in positions
    ]
    single_eval = evaluate_ies_field(_RECT_10X6, single_fix, target_lx=300.0, u0_min=0.60, spacing=0.6, margin=0.5)
    single_wall = evaluate_vertical_wall_illuminance(
        _RECT_10X6, single_fix, horizontal_avg_lx=single_eval["predicted_avg_lx"],
    )

    # 新方案：跨角色多品牌混配 + (tilt_deg, dimming) 联合优化
    mix = assign_roles_and_mix_brands(_RECT_10X6, positions, lib, ceiling_h_m=3.0, desks=desks)
    assert mix["ok"] is True
    assert mix["is_multi_brand_mix"] is True
    assert set(mix["brands_used"]) == {"LEDVANCE", "LTS", "OPPLE"}

    opt = optimize_tilt_and_dimming(
        _RECT_10X6,
        mix["fixtures"],
        desks=desks,
        target_lx=300.0,
        target_u0=0.60,
        lpd_limit=6.0,
        wall_target_ratio=0.35,
    )
    assert opt["ok"] is True
    assert opt["solve_ms"] < 300.0
    assert any(abs(t) > 0.5 for t in opt["tilt_degs"]), "应激活非零倾角"
    assert opt["after"]["predicted_avg_lx"] >= 300.0
    assert opt["after"]["dimmed_lpd_w_m2"] < single_eval["predicted_lpd_w_m2"]
    assert opt["delta"]["power_saving_pct"] > 10.0
    assert opt["after"]["predicted_u0"] > opt["before"]["predicted_u0"]
    assert opt["vertical_after"]["predicted_vertical_to_horizontal_ratio"] > opt["vertical_before"]["predicted_vertical_to_horizontal_ratio"]
    assert opt["vertical_after"]["predicted_vertical_to_horizontal_ratio"] > single_wall["predicted_vertical_to_horizontal_ratio"]

    # 反向/对照验证：洗墙灯开启 tilt=25° 朝墙时墙面垂直照度显著高于 tilt=0°
    ww_zero = [f for f in mix["fixtures"] if f.role == ROLE_WALL_WASH]
    ww_tilted = [
        PhotoFixture(
            x=f.x, y=f.y, height=f.height, distribution=f.distribution,
            c0_deg=f.c0_deg, dimming=f.dimming, power_w=f.power_w,
            group_id=f.group_id, label=f.label, tilt_deg=25.0, role=f.role,
        )
        for f in ww_zero
    ]
    w0 = evaluate_vertical_wall_illuminance(_RECT_10X6, ww_zero)
    w25 = evaluate_vertical_wall_illuminance(_RECT_10X6, ww_tilted)
    assert w25["predicted_wall_avg_lx"] > w0["predicted_wall_avg_lx"] * 1.3

    # 接入 meta_strategy 与 self_correct
    strat = meta_strategy.run_compute_tier_router(
        _RECT_10X6,
        mix["fixtures"],
        strategy_id="general_office",
        target_lx=300.0,
        target_u0=0.60,
        lpd_limit=6.0,
        enable_tilt_opt=True,
        desks=desks,
        library_entries=lib,
        lamp_positions=positions,
    )
    assert strat["ok"] is True
    assert strat["role_mix_summary"]["is_multi_brand_mix"] is True
    assert any(c["id"] == "joint_tilt_dali" for c in strat["tier1_pareto"])

    sc = self_correct.run_bounded_self_correction(
        _RECT_10X6,
        mix["fixtures"],
        target_lx=300.0,
        target_u0=0.60,
        lpd_limit=6.0,
    )
    assert sc["ok"] is True
    assert len(sc["candidate_tilt_degs"]) == len(positions)
    assert sc["applied"] is False and sc["requires_confirmation"] is True
