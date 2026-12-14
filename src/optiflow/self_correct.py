# -*- coding: utf-8 -*-
"""M3b · 有界自纠偏状态机（MAX_ROUNDS=3、连续 2 轮改善 < 2% 触发 L2 跃迁交人审）。

设计纪律：
- 仅 Python 标准库 + NumPy；100% 离线确定性可跑。
- 硬边界：``MAX_ROUNDS = 3``，连续 2 轮综合代价改善 ``< 2.0%`` 或满 3 轮未达标
  强制终止 L1 微调并触发 L2 跃迁方案对比（交由 Gate 2 人类拍板）。
- 仅在内存候选中迭代，恒返回 ``applied=False, requires_confirmation=True``，
  绝不覆写已确认的 ``ir.json`` / ``lamp_plan.json`` / ``criteria``。
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

from .algo.dimming import optimize_dali_dimming
from .algo.photometry_eval import (
    CALIBRATION_STATUS,
    PREDICTED_DISCLAIMER,
    _fixture_power_w,
    _norm_ring,
    build_response_matrix,
    sample_polygon_grid,
)
from .algo.tilt_role_opt import optimize_tilt_and_dimming
from .algo.uniformity import PhotoFixture
from .geometry import polygon_area
from .meta_strategy import STRATEGY_PROFILES
from .physics_diagnoser import (
    FAULT_LOW_UNIFORMITY_ORIENTATION,
    FAULT_LOW_UNIFORMITY_SH,
    FAULT_OVER_ILLUMINATED_LPD,
    FAULT_UGR_HIGH_ANGLE,
    FAULT_UNDER_ILLUMINATED,
    diagnose_lighting_physics,
)

MAX_ROUNDS = 3
STALL_IMPROVEMENT_PCT = 2.0
STALL_CONSECUTIVE_ROUNDS = 2


def composite_cost(
    metrics: Dict[str, Any],
    *,
    target_lx: float = 300.0,
    target_u0: float = 0.60,
    lpd_limit: float = 8.0,
    strategy_id: str = "general_office",
) -> float:
    """计算归一化多目标综合代价（越低越好；完全达标时接近 0）。"""
    prof = STRATEGY_PROFILES.get(strategy_id) or STRATEGY_PROFILES["general_office"]
    w = prof["weights"]

    avg_lx = float(metrics.get("predicted_avg_lx") or 0.0)
    u0 = float(metrics.get("predicted_u0") or 0.0)
    lpd = float(metrics.get("predicted_installed_lpd_w_m2") or 0.0)

    e_short = max(0.0, (float(target_lx) - avg_lx) / max(float(target_lx), 1.0))
    u0_short = max(0.0, (float(target_u0) - u0) / max(float(target_u0), 0.1))
    lpd_over = max(0.0, (lpd - float(lpd_limit)) / max(float(lpd_limit), 0.5))
    lpd_base = max(0.0, lpd / max(float(lpd_limit), 0.5)) * 0.05

    cost = (
        (1.0 + 2.0 * w["illuminance_shortfall"]) * (e_short ** 2) * 100.0
        + (1.0 + 2.0 * w["uniformity_u0"]) * (u0_short ** 2) * 80.0
        + (1.0 + 2.0 * w["lpd_energy"]) * (lpd_over ** 2) * 90.0
        + w["lpd_energy"] * lpd_base * 10.0
    )
    return round(float(cost), 4)


def _clone_fixtures(
    fixtures: Sequence[PhotoFixture],
    *,
    dimming_weights: Optional[Sequence[float]] = None,
    c0_degs: Optional[Sequence[float]] = None,
    tilt_degs: Optional[Sequence[float]] = None,
) -> List[PhotoFixture]:
    out: List[PhotoFixture] = []
    for i, f in enumerate(fixtures):
        dim = float(dimming_weights[i]) if dimming_weights is not None else float(f.dimming)
        c0 = float(c0_degs[i]) if c0_degs is not None else float(f.c0_deg)
        tilt = float(tilt_degs[i]) if tilt_degs is not None else float(getattr(f, "tilt_deg", 0.0) or 0.0)
        out.append(
            PhotoFixture(
                x=f.x,
                y=f.y,
                height=f.height,
                distribution=f.distribution,
                c0_deg=c0 % 360.0,
                dimming=max(0.0, min(1.0, dim)),
                power_w=f.power_w,
                group_id=f.group_id,
                label=f.label,
                tilt_deg=max(-90.0, min(90.0, tilt)),
                role=str(getattr(f, "role", "general") or "general"),
            )
        )
    return out


def _build_l2_proposals(
    fault_codes: Sequence[str],
    metrics: Dict[str, Any],
    *,
    target_lx: float,
    target_u0: float,
    lpd_limit: float,
    lamp_catalog: Optional[Sequence[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """当 L1 局部调参遇瓶颈或满 3 轮时，生成结构化 L2 策略跃迁方案对比（交 Gate 2 人审）。"""
    proposals: List[Dict[str, Any]] = []
    pred_avg = float(metrics.get("predicted_avg_lx") or 0.0)
    pred_u0 = float(metrics.get("predicted_u0") or 0.0)

    if FAULT_UNDER_ILLUMINATED in fault_codes:
        scale_needed = round(float(target_lx) / max(pred_avg, 1.0), 2)
        cat_models = [str(c.get("model") or c.get("sku") or "") for c in (lamp_catalog or [])[:2] if isinstance(c, dict)]
        proposals.append({
            "option_id": "L2_A_REPLACE_HIGH_FLUX",
            "title": "L2 方案 A：原位换装更高光效/高光通量灯型",
            "action_type": "replace_lamp_model",
            "rationale": f"当前满功率仅 {pred_avg:.1f} lx，单灯需提升约 {scale_needed}x 光通量或选更高光效配光。",
            "suggested_models": cat_models,
            "pros": "不改动建筑吊顶开孔与布灯拓扑，仅更新 lamp_plan 换型。",
            "cons": "若现有开孔功率上限受限，单灯增亮可能推高眩光与 LPD。",
        })
        proposals.append({
            "option_id": "L2_B_ADD_TASK_LAYER",
            "title": "L2 方案 B：维持常规主灯 + 增补局部重点照明/加密布点",
            "action_type": "adjust_layout_topology",
            "rationale": "在主工作面或暗区增补吊线/射灯层，兼顾照度达标与功率密度控制。",
            "pros": "满足高照度局部区域需求同时降低整房无效过照功耗。",
            "cons": "需人类设计师确认补光灯位或修改 DXF/STF 布灯。",
        })
    elif FAULT_UGR_HIGH_ANGLE in fault_codes:
        proposals.append({
            "option_id": "L2_A_LOW_UGR_OPTIC",
            "title": "L2 方案 A：切换深防眩格栅/低高仰角配光型号",
            "action_type": "replace_lamp_model",
            "rationale": "65°-85° 高仰角光强超限，调光无法改变灯具配光切角。",
            "pros": "从光学根源压低 UGR 至 ≤ 19。",
            "cons": "需确认备选低眩光型号光通量与开孔尺寸。",
        })
        proposals.append({
            "option_id": "L2_B_ACCEPT_OR_REORIENT",
            "title": "L2 方案 B：调整坐席朝向 / Gate 2 边缘权衡",
            "action_type": "gate2_human_tradeoff",
            "rationale": "在 Gate 2 对比核对坐席视向与实际吊顶格栅遮挡。",
            "pros": "无需立即更换已采购灯具型号。",
            "cons": "需由 DIALux 放坐席观察点终审确认。",
        })
    else:
        proposals.append({
            "option_id": "L2_A_OPTIC_SWAP",
            "title": "L2 方案 A：替换配光角（宽配光改善 S/Hm 均匀度）",
            "action_type": "replace_lamp_model",
            "rationale": f"当前预估 U₀={pred_u0:.3f}（目标 {float(target_u0):.2f}），L1 调光已达改善瓶颈。",
            "pros": "不增减灯位数量即可提升边缘及灯间均匀度。",
            "cons": "需重新绑定原厂 IES 并重走 DIALux 复核。",
        })
        proposals.append({
            "option_id": "L2_B_GATE2_MARGIN",
            "title": "L2 方案 B：进入 Gate 2 规范边缘权衡（调整布点或微松弛评估面）",
            "action_type": "gate2_human_tradeoff",
            "rationale": f"L1 连续微调改善不足 {STALL_IMPROVEMENT_PCT}%（LPD 限值 {lpd_limit} W/m²）。",
            "pros": "显式透明呈现代价与短板，由人类设计师最终拍板。",
            "cons": "若维持当前硬件，边缘区域可能需要补充局部灯具。",
        })
    return proposals


def run_bounded_self_correction(
    room_polygon: Sequence[Any],
    fixtures: Sequence[PhotoFixture],
    *,
    area_m2: Optional[float] = None,
    strategy_id: str = "general_office",
    target_lx: float = 300.0,
    target_u0: float = 0.60,
    lpd_limit: float = 8.0,
    maintenance_factor: float = 0.80,
    spacing: float = 0.60,
    margin: float = 0.50,
    lamp_catalog: Optional[Sequence[Dict[str, Any]]] = None,
    measured: Optional[Dict[str, Any]] = None,
    occlusion: bool = True,
) -> Dict[str, Any]:
    """执行有界（MAX_ROUNDS=3）自纠偏闭环，不可收敛或瓶颈时跃迁 L2 交 Gate 2。"""
    t0 = time.perf_counter()
    ring = _norm_ring(room_polygon)
    area = float(area_m2) if area_m2 and area_m2 > 0 else float(polygon_area(ring))
    prof = STRATEGY_PROFILES.get(strategy_id) or STRATEGY_PROFILES["general_office"]

    current = _clone_fixtures(fixtures)
    initial_diag = diagnose_lighting_physics(
        ring,
        current,
        area_m2=area,
        target_lx=target_lx,
        target_u0=target_u0,
        lpd_limit=lpd_limit,
        maintenance_factor=maintenance_factor,
        spacing=spacing,
        margin=margin,
        measured=measured,
        occlusion=occlusion,
    )

    if initial_diag["compliant_predicted"] and not initial_diag["fault_codes"]:
        return {
            "ok": True,
            "schema_version": "1.0",
            "status": "already_compliant",
            "rounds_executed": 0,
            "max_rounds": MAX_ROUNDS,
            "escalated_to_l2": False,
            "stall_reason": None,
            "applied": False,
            "requires_confirmation": True,
            "initial_diagnosis": initial_diag,
            "final_diagnosis": initial_diag,
            "candidate_dimming_weights": [round(float(f.dimming), 3) for f in current],
            "candidate_c0_degs": [round(float(f.c0_deg), 1) for f in current],
            "candidate_tilt_degs": [round(float(f.tilt_deg), 2) for f in current],
            "l2_proposals": [],
            "trace": [],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "calibration_status": CALIBRATION_STATUS,
            "disclaimer": PREDICTED_DISCLAIMER,
        }

    _, _, _, room_pts = sample_polygon_grid(ring, spacing=spacing, margin=margin)
    powers = np.asarray([_fixture_power_w(f) for f in current], dtype=np.float64) if current else np.zeros((0,), dtype=np.float64)

    diag = initial_diag
    cost_cur = composite_cost(diag["metrics"], target_lx=target_lx, target_u0=target_u0, lpd_limit=lpd_limit, strategy_id=strategy_id)
    trace: List[Dict[str, Any]] = []
    stall_streak = 0
    rotated_once = False
    dimmed_once = False
    tilted_once = False
    status = "running"
    stall_reason: Optional[str] = None

    for round_idx in range(1, MAX_ROUNDS + 1):
        faults = list(diag["fault_codes"])
        action_taken = "noop_no_l1_lever"
        cand = _clone_fixtures(current)

        if FAULT_LOW_UNIFORMITY_ORIENTATION in faults and not rotated_once:
            rotated_once = True
            action_taken = "l1_rotate_c0_90_deg"
            cand = _clone_fixtures(current, c0_degs=[float(f.c0_deg) + 90.0 for f in current])
        elif current and (FAULT_OVER_ILLUMINATED_LPD in faults or (FAULT_LOW_UNIFORMITY_SH in faults and not dimmed_once)):
            dimmed_once = True
            if FAULT_OVER_ILLUMINATED_LPD in faults and FAULT_LOW_UNIFORMITY_SH in faults:
                obj = "balanced"
            elif FAULT_LOW_UNIFORMITY_SH in faults:
                obj = "uniformity"
            else:
                obj = str(prof.get("dimming_objective") or "balanced")
            action_taken = f"l1_dali_dimming_{obj}"
            A_cur = build_response_matrix(room_pts, current, maintenance_factor=maintenance_factor, walls=ring, occlusion=occlusion)
            if float(np.sum(A_cur)) > 0:
                dim_res = optimize_dali_dimming(
                    A_cur,
                    powers,
                    area_m2=area,
                    target_lx=float(target_lx) * 1.02,
                    target_u0=target_u0,
                    objective=obj,
                    max_iter=120,
                )
                cand = _clone_fixtures(current, dimming_weights=dim_res["weights"])
        elif (
            current
            and FAULT_UNDER_ILLUMINATED not in faults
            and not tilted_once
            and (
                FAULT_LOW_UNIFORMITY_SH in faults
                or any(getattr(f, "role", "general") in ("task_fill", "wall_wash") for f in current)
            )
        ):
            tilted_once = True
            action_taken = "l1_joint_tilt_dali"
            jt = optimize_tilt_and_dimming(
                ring,
                current,
                area_m2=area,
                spacing=spacing,
                margin=margin,
                maintenance_factor=maintenance_factor,
                target_lx=target_lx,
                target_u0=target_u0,
                lpd_limit=lpd_limit,
                objective=str(prof.get("dimming_objective") or "balanced"),
                occlusion=occlusion,
            )
            if jt.get("ok") and jt.get("fixtures_optimized"):
                cand = list(jt["fixtures_optimized"])
        elif FAULT_UNDER_ILLUMINATED in faults and any(float(f.dimming) < 0.999 for f in current):
            action_taken = "l1_restore_full_dimming"
            cand = _clone_fixtures(current, dimming_weights=[1.0 for _ in current])

        cand_diag = diagnose_lighting_physics(
            ring,
            cand,
            area_m2=area,
            target_lx=target_lx,
            target_u0=target_u0,
            lpd_limit=lpd_limit,
            maintenance_factor=maintenance_factor,
            spacing=spacing,
            margin=margin,
            measured=measured,
            occlusion=occlusion,
        )
        cost_after = composite_cost(
            cand_diag["metrics"],
            target_lx=target_lx,
            target_u0=target_u0,
            lpd_limit=lpd_limit,
            strategy_id=strategy_id,
        )
        improvement_pct = round(((cost_cur - cost_after) / max(cost_cur, 1e-6)) * 100.0, 2) if cost_cur > 0 else 0.0

        prev_cost = cost_cur
        accepted = cost_after < cost_cur
        if accepted:
            current = cand
            diag = cand_diag
            cost_cur = cost_after

        trace.append({
            "round": round_idx,
            "fault_codes_before": faults,
            "action_taken": action_taken,
            "accepted": accepted,
            "cost_before": prev_cost,
            "cost_after": cost_after,
            "improvement_pct": improvement_pct,
            "metrics_after": cand_diag["metrics"],
            "fault_codes_after": cand_diag["fault_codes"],
        })

        if diag["compliant_predicted"]:
            status = "converged_l1"
            break

        if improvement_pct < STALL_IMPROVEMENT_PCT:
            stall_streak += 1
        else:
            stall_streak = 0

        if stall_streak >= STALL_CONSECUTIVE_ROUNDS:
            status = "escalated_l2_stalled"
            stall_reason = f"连续 {stall_streak} 轮综合代价改善 < {STALL_IMPROVEMENT_PCT}%，触发 L2 策略跃迁。"
            break

    if status == "running":
        status = "escalated_l2_max_rounds"
        stall_reason = f"已达最大自纠偏轮次上限 MAX_ROUNDS={MAX_ROUNDS} 仍未完全达标，触发 L2 跃迁交人类决策。"

    escalated = status != "converged_l1"
    l2_proposals = (
        _build_l2_proposals(
            diag["fault_codes"],
            diag["metrics"],
            target_lx=target_lx,
            target_u0=target_u0,
            lpd_limit=lpd_limit,
            lamp_catalog=lamp_catalog,
        )
        if escalated
        else []
    )

    return {
        "ok": True,
        "schema_version": "1.0",
        "status": status,
        "rounds_executed": len(trace),
        "max_rounds": MAX_ROUNDS,
        "escalated_to_l2": escalated,
        "stall_reason": stall_reason,
        "applied": False,
        "requires_confirmation": True,
        "initial_diagnosis": initial_diag,
        "final_diagnosis": diag,
        "candidate_dimming_weights": [round(float(f.dimming), 3) for f in current],
        "candidate_c0_degs": [round(float(f.c0_deg), 1) for f in current],
        "candidate_tilt_degs": [round(float(f.tilt_deg), 2) for f in current],
        "l2_proposals": l2_proposals,
        "trace": trace,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "calibration_status": CALIBRATION_STATUS,
        "disclaimer": PREDICTED_DISCLAIMER,
    }


__all__ = [
    "MAX_ROUNDS",
    "STALL_CONSECUTIVE_ROUNDS",
    "STALL_IMPROVEMENT_PCT",
    "composite_cost",
    "run_bounded_self_correction",
]
