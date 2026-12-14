# -*- coding: utf-8 -*-
"""M3a · 确定性物理归因诊断器（6 类故障码与量化物理证据）。

六类确定性故障码（spec §3 M3）：
1. ``under_illuminated_global``：全场欠照且满功率仍无法弥补光通缺口；
2. ``over_illuminated_lpd_fail``：显著过照且 LPD 超标（优先建议 DALI 调光）；
3. ``low_uniformity_sh_ratio``：S/Hm 距高比超配光允许上限导致暗带失衡；
4. ``low_uniformity_orientation``：非对称配光灯具 C0 朝向错向（旋转 90° 可显著提 U₀）；
5. ``ugr_risk_high_angle``：45°-85°（尤其 65°-85°）高仰角光强占比过高引发眩光风险；
6. ``sim_vs_predicted_drift``：DIALux 实测与 Tier 1 预测偏差超容忍带。
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .algo.photometry_eval import (
    CALIBRATION_STATUS,
    PREDICTED_DISCLAIMER,
    _fixture_power_w,
    _norm_ring,
    _stats_for_values,
    build_response_matrix,
    sample_polygon_grid,
)
from .algo.uniformity import IesDistribution, PhotoFixture
from .geometry import polygon_area

FAULT_UNDER_ILLUMINATED = "under_illuminated_global"
FAULT_OVER_ILLUMINATED_LPD = "over_illuminated_lpd_fail"
FAULT_LOW_UNIFORMITY_SH = "low_uniformity_sh_ratio"
FAULT_LOW_UNIFORMITY_ORIENTATION = "low_uniformity_orientation"
FAULT_UGR_HIGH_ANGLE = "ugr_risk_high_angle"
FAULT_SIM_DRIFT = "sim_vs_predicted_drift"

ALL_FAULT_CODES = (
    FAULT_UNDER_ILLUMINATED,
    FAULT_OVER_ILLUMINATED_LPD,
    FAULT_LOW_UNIFORMITY_SH,
    FAULT_LOW_UNIFORMITY_ORIENTATION,
    FAULT_UGR_HIGH_ANGLE,
    FAULT_SIM_DRIFT,
)


def _allowed_sh_and_asymmetry(dist: Any) -> Tuple[float, bool]:
    """估算配光允许距高比 S/Hm 与是否显著非对称配光。"""
    if not isinstance(dist, IesDistribution):
        return 1.35, False
    try:
        gammas = np.linspace(0.0, 85.0, 18)
        c0 = dist.intensity_vectorized(gammas, np.zeros_like(gammas))
        c90 = dist.intensity_vectorized(gammas, np.full_like(gammas, 90.0))
        i0 = max(float(c0[0]), float(c90[0]), 1e-6)
        avg_beam = 0.5 * (c0 + c90)
        half_idx = np.where(avg_beam >= 0.5 * i0)[0]
        half_deg = float(gammas[int(half_idx[-1])]) if half_idx.size else 45.0
        sh_allowed = round(min(1.80, max(0.85, 2.0 * math.tan(math.radians(min(70.0, half_deg))) * 0.72)), 2)

        band_mask = (gammas >= 25.0) & (gammas <= 65.0)
        diff_ratio = float(np.mean(np.abs(c0[band_mask] - c90[band_mask])) / max(float(np.mean(avg_beam[band_mask])), 1e-6))
        return sh_allowed, diff_ratio >= 0.15
    except Exception:  # noqa: BLE001
        return 1.35, False


def _high_angle_glare_stats(fixtures: Sequence[PhotoFixture]) -> Tuple[float, float, List[int]]:
    """分析 45°-85° 及 65°-85° 高仰角光强占比与受影响灯具索引。"""
    ratios: List[float] = []
    peaks_65_85: List[float] = []
    affected: List[int] = []
    thetas = np.linspace(0.0, 85.0, 35)
    phis = np.array([0.0, 45.0, 90.0, 135.0, 180.0, 270.0])
    tt, pp = np.meshgrid(thetas, phis, indexing="ij")

    for idx, f in enumerate(fixtures):
        dist = f.distribution
        if not isinstance(dist, IesDistribution):
            continue
        intens = dist.intensity_vectorized(tt.ravel(), pp.ravel()).reshape(tt.shape)
        mean_by_theta = np.mean(intens, axis=1)
        sin_w = np.sin(np.radians(thetas))
        zone_total = float(np.sum(mean_by_theta * sin_w))
        m45_85 = (thetas >= 45.0) & (thetas <= 85.0)
        m65_85 = (thetas >= 65.0) & (thetas <= 85.0)
        m0_30 = thetas <= 30.0
        ratio_45_85 = float(np.sum(mean_by_theta[m45_85] * sin_w[m45_85]) / max(zone_total, 1e-6))
        peak_65_85 = float(np.max(intens[m65_85, :])) if np.any(m65_85) else 0.0
        i0_30 = float(np.mean(mean_by_theta[m0_30])) if np.any(m0_30) else 1.0
        glare_ratio = float(np.mean(mean_by_theta[m65_85])) / max(i0_30, 1.0)
        ratios.append(ratio_45_85)
        peaks_65_85.append(peak_65_85)
        if ratio_45_85 >= 0.42 or glare_ratio >= 0.55:
            affected.append(idx)

    max_ratio = round(max(ratios), 3) if ratios else 0.0
    max_peak = round(max(peaks_65_85), 1) if peaks_65_85 else 0.0
    return max_ratio, max_peak, affected


def _spacing_height_evidence(
    fixtures: Sequence[PhotoFixture],
    room_pts: Sequence[Tuple[float, float]],
    E_room: np.ndarray,
) -> Tuple[float, float, List[Dict[str, float]]]:
    """估算实际灯距/边缘距与安装净高比 S/Hm，并抽取暗点坐标。"""
    if not fixtures:
        return 0.0, 0.0, []
    mean_hm = float(np.mean([max(0.2, float(f.height)) for f in fixtures]))
    f_xy = np.asarray([[float(f.x), float(f.y)] for f in fixtures], dtype=np.float64)

    nn_dists: List[float] = []
    if len(fixtures) >= 2:
        for i in range(len(fixtures)):
            d = np.hypot(f_xy[:, 0] - f_xy[i, 0], f_xy[:, 1] - f_xy[i, 1])
            d[i] = np.inf
            nn_dists.append(float(np.min(d)))
    max_nn = max(nn_dists) if nn_dists else 0.0

    max_pt_gap = 0.0
    dark_spots: List[Dict[str, float]] = []
    if room_pts and E_room.size == len(room_pts):
        p_xy = np.asarray(room_pts, dtype=np.float64)
        diff_x = p_xy[:, 0:1] - f_xy[:, 0][None, :]
        diff_y = p_xy[:, 1:2] - f_xy[:, 1][None, :]
        min_pt_d = np.min(np.hypot(diff_x, diff_y), axis=1)
        max_pt_gap = float(np.max(min_pt_d)) * 1.85
        worst_idx = np.argsort(E_room)[:3]
        for wi in worst_idx:
            px, py = room_pts[int(wi)]
            dark_spots.append({"x": round(px, 2), "y": round(py, 2), "predicted_lx": round(float(E_room[int(wi)]), 1)})

    eff_s = max(max_nn, max_pt_gap)
    sh_ratio = round(eff_s / max(mean_hm, 0.2), 2)
    return sh_ratio, round(eff_s, 2), dark_spots


def diagnose_lighting_physics(
    room_polygon: Sequence[Any],
    fixtures: Sequence[PhotoFixture],
    *,
    area_m2: Optional[float] = None,
    target_lx: float = 300.0,
    target_u0: float = 0.60,
    lpd_limit: float = 8.0,
    ugr_limit: float = 19.0,
    maintenance_factor: float = 0.80,
    spacing: float = 0.55,
    margin: float = 0.50,
    measured: Optional[Dict[str, Any]] = None,
    drift_tol_pct: float = 0.20,
    occlusion: bool = True,
) -> Dict[str, Any]:
    """执行确定性物理归因，输出结构化故障码与量化证据链。"""
    ring = _norm_ring(room_polygon)
    area = float(area_m2) if area_m2 and area_m2 > 0 else float(polygon_area(ring))
    _, _, _, room_pts = sample_polygon_grid(ring, spacing=spacing, margin=margin)

    weights = np.asarray([float(f.dimming) for f in fixtures], dtype=np.float64) if fixtures else np.zeros((0,), dtype=np.float64)
    powers = np.asarray([_fixture_power_w(f) for f in fixtures], dtype=np.float64) if fixtures else np.zeros((0,), dtype=np.float64)
    A_room = build_response_matrix(room_pts, fixtures, maintenance_factor=maintenance_factor, walls=ring, occlusion=occlusion)

    E_room = A_room @ weights if fixtures else np.zeros((len(room_pts),), dtype=np.float64)
    E_full = np.sum(A_room, axis=1) if fixtures else np.zeros((len(room_pts),), dtype=np.float64)
    stats = _stats_for_values(E_room)
    full_stats = _stats_for_values(E_full)
    pred_avg = float(stats["predicted_avg_lx"])
    pred_u0 = float(stats["predicted_u0"])
    max_avg = float(full_stats["predicted_avg_lx"])
    active_w = float(np.sum(powers * weights)) if fixtures else 0.0
    pred_lpd = round((active_w / area) if area > 0 else 0.0, 2)

    findings: List[Dict[str, Any]] = []
    fault_codes: List[str] = []

    def _add(code: str, severity: str, summary: str, evidence: Dict[str, Any], action_hint: str) -> None:
        fault_codes.append(code)
        findings.append({
            "fault_code": code,
            "severity": severity,
            "summary": summary,
            "evidence": evidence,
            "recommended_action": action_hint,
        })

    # 1. 全局欠照（满功率仍不够）
    if pred_avg < float(target_lx) * 0.99 and max_avg < float(target_lx) * 0.99:
        deficit_pct = round(((float(target_lx) - max_avg) / max(float(target_lx), 1.0)) * 100.0, 1)
        _add(
            FAULT_UNDER_ILLUMINATED,
            "high",
            f"全场欠照：满功率最大预估照度 {max_avg:.1f} lx 仍低于目标 {float(target_lx):.1f} lx（缺口 {deficit_pct}%）。",
            {
                "predicted_avg_lx": pred_avg,
                "max_achievable_avg_lx": max_avg,
                "target_lx": float(target_lx),
                "flux_deficit_pct": deficit_pct,
            },
            "escalate_l2_higher_flux_or_add_fixtures",
        )

    # 2. 过照且 LPD 超标（优先 DALI 调光）
    if pred_avg > float(target_lx) * 1.15 and pred_lpd > float(lpd_limit):
        _add(
            FAULT_OVER_ILLUMINATED_LPD,
            "high",
            f"过照能耗超标：预估 {pred_avg:.1f} lx 富余且 LPD={pred_lpd:.2f} > {float(lpd_limit):.2f} W/m²。",
            {
                "predicted_avg_lx": pred_avg,
                "target_lx": float(target_lx),
                "predicted_lpd_w_m2": pred_lpd,
                "lpd_limit": float(lpd_limit),
                "lpd_excess_w_m2": round(pred_lpd - float(lpd_limit), 2),
            },
            "dali_dimming_first",
        )

    # 3. C0 旋转错向检测（先试转 90°）
    has_asym = False
    allowed_sh_vals: List[float] = []
    for f in fixtures:
        sh_a, asym = _allowed_sh_and_asymmetry(f.distribution)
        allowed_sh_vals.append(sh_a)
        if asym:
            has_asym = True
    allowed_sh = round(float(np.mean(allowed_sh_vals)), 2) if allowed_sh_vals else 1.35

    rot90_u0 = pred_u0
    if fixtures and has_asym and pred_u0 < float(target_u0):
        rotated = [
            PhotoFixture(
                x=f.x,
                y=f.y,
                height=f.height,
                distribution=f.distribution,
                c0_deg=(float(f.c0_deg) + 90.0) % 360.0,
                dimming=f.dimming,
                power_w=f.power_w,
                group_id=f.group_id,
                label=f.label,
                tilt_deg=float(getattr(f, "tilt_deg", 0.0) or 0.0),
                role=str(getattr(f, "role", "general") or "general"),
            )
            for f in fixtures
        ]
        A_rot = build_response_matrix(room_pts, rotated, maintenance_factor=maintenance_factor, walls=ring, occlusion=occlusion)
        rot_stats = _stats_for_values(A_rot @ weights)
        rot90_u0 = float(rot_stats["predicted_u0"])
        if rot90_u0 - pred_u0 >= 0.03:
            _add(
                FAULT_LOW_UNIFORMITY_ORIENTATION,
                "medium",
                f"非对称配光 C0 朝向错向：旋转 90° 后预估 U₀ 可由 {pred_u0:.3f} 提升至 {rot90_u0:.3f}。",
                {
                    "predicted_u0_before": pred_u0,
                    "predicted_u0_after_rot90": rot90_u0,
                    "delta_u0": round(rot90_u0 - pred_u0, 3),
                    "recommended_c0_delta_deg": 90.0,
                },
                "rotate_c0_90_deg",
            )

    # 4. S/Hm 距高比过大
    actual_sh, eff_s_m, dark_spots = _spacing_height_evidence(fixtures, room_pts, E_room)
    if pred_u0 < float(target_u0) and actual_sh > allowed_sh:
        _add(
            FAULT_LOW_UNIFORMITY_SH,
            "high",
            f"灯间距/净高比过大：S/Hm={actual_sh} 超配光允许值 {allowed_sh}，工作面均匀度 U₀={pred_u0:.3f} < {float(target_u0):.2f}。",
            {
                "predicted_u0": pred_u0,
                "target_u0": float(target_u0),
                "actual_sh_ratio": actual_sh,
                "allowed_sh_ratio": allowed_sh,
                "effective_spacing_m": eff_s_m,
                "dark_spots": dark_spots,
            },
            "adjust_edge_dimming_or_wide_beam_l2",
        )

    # 5. 高仰角眩光风险
    ratio_45_85, peak_65_85, glare_indices = _high_angle_glare_stats(fixtures)
    meas_ugr = float((measured or {}).get("ugr") or (measured or {}).get("ugr_max") or 0.0) if isinstance(measured, dict) else 0.0
    if glare_indices or (meas_ugr > float(ugr_limit) > 0):
        _add(
            FAULT_UGR_HIGH_ANGLE,
            "medium",
            f"高仰角眩光风险：45°-85° 光通占比 {ratio_45_85:.1%}，65°-85° 峰值 {peak_65_85} cd。",
            {
                "high_angle_flux_ratio": ratio_45_85,
                "peak_intensity_65_85_cd": peak_65_85,
                "affected_fixture_indices": glare_indices,
                "measured_ugr": meas_ugr if meas_ugr > 0 else None,
                "ugr_limit": float(ugr_limit),
            },
            "switch_to_low_ugr_shielded_l2",
        )

    # 6. DIALux 实测与 Tier 1 预测漂移
    if isinstance(measured, dict) and (measured.get("avg_lx") is not None or measured.get("e_avg") is not None):
        meas_avg = float(measured.get("avg_lx") if measured.get("avg_lx") is not None else measured["e_avg"])
        meas_u0 = float(measured["u0"]) if measured.get("u0") is not None else None
        avg_drift_pct = abs(meas_avg - pred_avg) / max(meas_avg, 1.0)
        u0_drift = abs(meas_u0 - pred_u0) if meas_u0 is not None else None
        if avg_drift_pct > float(drift_tol_pct) or (u0_drift is not None and u0_drift > 0.12):
            _add(
                FAULT_SIM_DRIFT,
                "high",
                f"实测与预测漂移超容忍带：DIALux {meas_avg:.1f} lx vs 预估 {pred_avg:.1f} lx（偏差 {avg_drift_pct:.1%}）。",
                {
                    "measured_avg_lx": meas_avg,
                    "predicted_avg_lx": pred_avg,
                    "avg_drift_pct": round(avg_drift_pct * 100.0, 1),
                    "measured_u0": meas_u0,
                    "predicted_u0": pred_u0,
                    "u0_drift": round(u0_drift, 3) if u0_drift is not None else None,
                    "check_items": [
                        "核查未建模墙顶互反射或家具遮挡",
                        "核查 DIALux 灯具 Z 挂高与 C0 朝向是否与 lamp_plan 同步",
                        "核查维护系数 MF 与反射比设定是否一致",
                    ],
                },
                "audit_dialux_sync_and_interreflection",
            )

    compliant_pred = bool(
        pred_avg >= float(target_lx)
        and pred_u0 >= float(target_u0)
        and pred_lpd <= float(lpd_limit)
        and FAULT_UGR_HIGH_ANGLE not in fault_codes
    )
    return {
        "ok": True,
        "schema_version": "1.0",
        "compliant_predicted": compliant_pred,
        "fault_count": len(fault_codes),
        "fault_codes": fault_codes,
        "findings": findings,
        "metrics": {
            **stats,
            "predicted_installed_lpd_w_m2": pred_lpd,
            "predicted_active_power_w": round(active_w, 2),
            "area_m2": round(area, 2),
            "actual_sh_ratio": actual_sh,
            "allowed_sh_ratio": allowed_sh,
        },
        "calibration_status": CALIBRATION_STATUS,
        "disclaimer": PREDICTED_DISCLAIMER,
    }


__all__ = [
    "ALL_FAULT_CODES",
    "FAULT_LOW_UNIFORMITY_ORIENTATION",
    "FAULT_LOW_UNIFORMITY_SH",
    "FAULT_OVER_ILLUMINATED_LPD",
    "FAULT_SIM_DRIFT",
    "FAULT_UGR_HIGH_ANGLE",
    "FAULT_UNDER_ILLUMINATED",
    "diagnose_lighting_physics",
]
