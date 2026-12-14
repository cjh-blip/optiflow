# -*- coding: utf-8 -*-
"""M2 · 多目标冲突下的元策略调度器（4 套策略画像 + Tier 0/1/2 算力分层路由）。

设计纪律：
- 仅 Python 标准库 + NumPy；100% 离线确定性可跑。
- Tier 0 (< 2 ms) 调用 ``algo/lumen.py``；Tier 1 (15-50 ms 量级) 一次构建线性响应矩阵 ``A``
  并产出 Pareto 前沿非支配解；Tier 2 仅标定就绪，等待 Gate 1/2 人工确认后拉起 DIALux。
- 全量进程内计算字段带 ``predicted_`` 前缀。
"""
from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .algo.dimming import optimize_dali_dimming
from .algo.lumen import (
    DEFAULT_MAINTENANCE_FACTOR,
    DEFAULT_WORK_PLANE,
    average_illuminance,
    fixture_count,
    room_index,
    uf_lookup,
)
from .algo.photometry_eval import (
    CALIBRATION_STATUS,
    PREDICTED_DISCLAIMER,
    _fixture_power_w,
    _norm_ring,
    _stats_for_values,
    build_response_matrix,
    sample_polygon_grid,
)
from .algo.tilt_role_opt import (
    assign_roles_and_mix_brands,
    evaluate_vertical_wall_illuminance,
    optimize_tilt_and_dimming,
)
from .algo.uniformity import PhotoFixture
from .eval_plan import _extract_spaces_and_main
from .geometry import polygon_area
from .purpose_infer import infer_room_and_furniture_purpose

STRATEGY_PROFILES: Dict[str, Dict[str, Any]] = {
    "precision_functional": {
        "id": "precision_functional",
        "name": "精密功能型",
        "typical_scenes": ["教室", "多媒体教室", "实验室", "精密装配", "手术辅助", "设计室"],
        "weights": {
            "illuminance_shortfall": 0.30,
            "uniformity_u0": 0.42,
            "lpd_energy": 0.08,
            "contrast_mood": 0.02,
            "ugr_control": 0.18,
        },
        "relaxation_policy": "死守 U₀ 与 UGR 红线，禁止以局部暗区换取节能。",
        "dimming_objective": "uniformity",
        "target_u0_floor": 0.70,
        "margin_pct": 12.0,
    },
    "general_office": {
        "id": "general_office",
        "name": "常规办公均衡型",
        "typical_scenes": ["普通办公室", "会议室", "视频会议室", "高档办公室", "档案室"],
        "weights": {
            "illuminance_shortfall": 0.28,
            "uniformity_u0": 0.26,
            "lpd_energy": 0.26,
            "contrast_mood": 0.05,
            "ugr_control": 0.15,
        },
        "relaxation_policy": "均衡兼顾达标、均匀度与能耗，允许 DALI 15%-40% 分组降功率贴近国标目标。",
        "dimming_objective": "balanced",
        "target_u0_floor": 0.60,
        "margin_pct": 8.0,
    },
    "accent_commercial": {
        "id": "accent_commercial",
        "name": "商业重点氛围型",
        "typical_scenes": ["展厅", "餐饮", "零售", "大堂", "休息区"],
        "weights": {
            "illuminance_shortfall": 0.10,
            "uniformity_u0": 0.03,
            "lpd_energy": 0.15,
            "contrast_mood": 0.64,
            "ugr_control": 0.08,
        },
        "relaxation_policy": "优先区域照度对比度（Contrast Ratio）与视觉层次，允许非作业通道存在过渡暗区，放宽全局 U₀ 惩罚。",
        "dimming_objective": "balanced",
        "target_u0_floor": 0.35,
        "margin_pct": 10.0,
    },
    "energy_strict": {
        "id": "energy_strict",
        "name": "极限节能改造型",
        "typical_scenes": ["绿建改造", "LPD 严控", "走廊", "库房", "地下车库"],
        "weights": {
            "illuminance_shortfall": 0.22,
            "uniformity_u0": 0.04,
            "lpd_energy": 0.66,
            "contrast_mood": 0.00,
            "ugr_control": 0.08,
        },
        "relaxation_policy": "最高 LPD 节能权重，优先压降冗余照度，允许在达标下限 +5% 贴线运行。",
        "dimming_objective": "energy",
        "target_u0_floor": 0.55,
        "margin_pct": 5.0,
    },
}

_SCENE_KEYWORDS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("precision_functional", ("教室", "阅览", "实验室", "精密", "设计室", "手术", "classroom", "lab", "studio")),
    ("accent_commercial", ("展厅", "展览", "餐饮", "零售", "咖啡", "大堂", "陈列", "exhibition", "retail", "lobby")),
    ("energy_strict", ("节能", "绿建", "lpd", "车库", "走廊", "库房", "改造", "energy", "corridor")),
    ("general_office", ("办公", "会议", "视频会议", "档案", "office", "meeting", "conference")),
)


def select_strategy_profile(
    ir: Optional[Dict[str, Any]] = None,
    *,
    user_hint: str = "",
    override_strategy_id: Optional[str] = None,
) -> Dict[str, Any]:
    """根据空间语义与用户意图自动匹配策略画像，支持人工覆盖。"""
    if override_strategy_id:
        sid = str(override_strategy_id).strip()
        if sid not in STRATEGY_PROFILES:
            raise ValueError(f"未知策略画像 {sid!r}，可选：{tuple(STRATEGY_PROFILES)}")
        return {
            **STRATEGY_PROFILES[sid],
            "selection_source": "manual_override",
            "matched_room_type": None,
        }

    room_name = ""
    matched_room_type = None
    if isinstance(ir, dict):
        try:
            _, main = _extract_spaces_and_main(ir)
            room_name = str(main.get("name") or main.get("id") or "")
            purp = infer_room_and_furniture_purpose(ir, user_hint=user_hint, llm_config={"enabled": False})
            matched_room_type = (purp.get("room_candidate") or {}).get("room_type")
        except Exception:  # noqa: BLE001
            pass

    blob = f"{room_name} {matched_room_type or ''} {user_hint}".strip().lower()
    for sid, kws in _SCENE_KEYWORDS:
        if any(k.lower() in blob for k in kws):
            return {
                **STRATEGY_PROFILES[sid],
                "selection_source": "semantic_auto",
                "matched_room_type": matched_room_type,
            }

    return {
        **STRATEGY_PROFILES["general_office"],
        "selection_source": "default_fallback",
        "matched_room_type": matched_room_type,
    }


def run_tier0_lumen_screen(
    area_m2: float,
    bbox_wh_m: Tuple[float, float],
    mount_height_m: float,
    *,
    workplane_m: float = DEFAULT_WORK_PLANE,
    reflectance: Tuple[float, float] = (0.70, 0.50),
    mf: float = DEFAULT_MAINTENANCE_FACTOR,
    target_lx: float = 300.0,
    flux_lm: float = 3000.0,
    power_w: float = 30.0,
    lpd_limit: float = 8.0,
    existing_count: Optional[int] = None,
) -> Dict[str, Any]:
    """Tier 0 (< 2 ms) 流明法快速灯数区间与 LPD 超标预判。"""
    t0 = time.perf_counter()
    length = max(0.5, float(bbox_wh_m[0]))
    width = max(0.5, float(bbox_wh_m[1]))
    area = float(area_m2) if area_m2 > 0 else length * width
    eff_h = max(float(workplane_m) + 0.5, float(mount_height_m))

    k_val = room_index(length, width, eff_h, workplane_m)
    ceil_r = max(0.30, min(0.80, float(reflectance[0])))
    wall_r = max(0.10, min(0.70, float(reflectance[1])))
    uf = uf_lookup(k_val, ceil_r, wall_r)

    n_req = fixture_count(float(target_lx), area, float(flux_lm), uf, float(mf))
    n_min = max(1, int(math.floor(n_req * 0.90)))
    n_max = max(n_req, int(math.ceil(n_req * 1.25)))
    eval_n = int(existing_count) if (existing_count is not None and existing_count > 0) else n_req
    pred_lx = average_illuminance(eval_n, float(flux_lm), uf, area, float(mf))
    pred_lpd = (eval_n * float(power_w)) / area if area > 0 else 0.0

    tier0_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return {
        "ok": True,
        "tier": "tier0_lumen",
        "tier0_ms": tier0_ms,
        "room_index_k": round(k_val, 3),
        "uf": round(uf, 4),
        "recommended_count_range": [n_min, n_max],
        "recommended_count_exact": n_req,
        "evaluated_count": eval_n,
        "predicted_avg_lx": round(pred_lx, 1),
        "predicted_lpd_w_m2": round(pred_lpd, 2),
        "over_lpd_risk": pred_lpd > float(lpd_limit),
        "under_illuminated_risk": pred_lx < float(target_lx) * 0.92,
        "calibration_status": CALIBRATION_STATUS,
    }


def _score_candidate(
    cand: Dict[str, Any],
    profile: Dict[str, Any],
    *,
    target_lx: float,
    target_u0: float,
    lpd_limit: float,
) -> float:
    w = profile["weights"]
    avg_lx = float(cand["predicted_avg_lx"])
    u0 = float(cand["predicted_u0"])
    lpd = float(cand["predicted_lpd_w_m2"])
    contrast = float(cand.get("predicted_contrast_ratio") or 1.0)
    ugr_proxy = float(cand.get("predicted_ugr_proxy") or 18.0)

    # 越高越优的归一化效用分数 [0..100]
    eff_target_lx = float(target_lx) * (0.75 if profile.get("id") == "accent_commercial" else 1.0)
    shortfall = max(0.0, (eff_target_lx - avg_lx) / max(eff_target_lx, 1.0))
    overshoot = 0.0 if profile.get("id") == "accent_commercial" else max(0.0, (avg_lx - float(target_lx) * 1.35) / max(float(target_lx), 1.0))
    illum_score = max(0.0, 1.0 - shortfall * 2.2 - overshoot * 0.25)

    u0_floor = max(float(profile.get("target_u0_floor", target_u0)), 0.1)
    u0_score = min(1.15, u0 / u0_floor) - max(0.0, (u0_floor - u0) * 2.5)
    u0_score = max(0.0, min(1.0, u0_score))

    lpd_score = max(
        0.0,
        min(
            1.2,
            (1.0 - lpd / max(float(lpd_limit) * 1.3, 0.5)) * 0.65
            + (float(cand.get("predicted_power_saving_pct") or 0.0) / 100.0) * 0.55,
        ),
    )
    # 对比度分数：重点照明鼓励高区域峰值/均值与明暗对比，对数平滑避免过早饱和
    peak_to_avg = float(cand.get("predicted_max_lx") or 0.0) / max(avg_lx, 1.0)
    contrast_score = max(
        0.0,
        min(1.8, math.log1p(max(0.0, contrast - 1.0)) * 0.45 + max(0.0, peak_to_avg - 1.0) * 0.35),
    )
    ugr_score = max(0.0, min(1.0, 1.0 - max(0.0, ugr_proxy - 19.0) / 10.0))

    raw = (
        w["illuminance_shortfall"] * illum_score
        + w["uniformity_u0"] * u0_score
        + w["lpd_energy"] * lpd_score
        + w["contrast_mood"] * contrast_score
        + w["ugr_control"] * ugr_score
    )
    return round(raw * 100.0, 2)


def _is_pareto_non_dominated(cands: Sequence[Dict[str, Any]]) -> List[str]:
    """三目标非支配前沿：高 U0、低 LPD、接近目标且不欠照。"""
    front: List[str] = []
    for a in cands:
        dominated = False
        for b in cands:
            if a is b:
                continue
            b_better_or_eq = (
                b["predicted_u0"] >= a["predicted_u0"] - 1e-6
                and b["predicted_lpd_w_m2"] <= a["predicted_lpd_w_m2"] + 1e-6
                and b["predicted_avg_lx"] >= a["predicted_avg_lx"] - 1e-6
            )
            b_strict = (
                b["predicted_u0"] > a["predicted_u0"] + 1e-4
                or b["predicted_lpd_w_m2"] < a["predicted_lpd_w_m2"] - 1e-3
                or b["predicted_avg_lx"] > a["predicted_avg_lx"] + 0.5
            )
            if b_better_or_eq and b_strict:
                dominated = True
                break
        if not dominated:
            front.append(str(a["id"]))
    return front


def run_compute_tier_router(
    room_polygon: Sequence[Any],
    fixtures: Sequence[PhotoFixture],
    *,
    strategy_id: str = "general_office",
    ir: Optional[Dict[str, Any]] = None,
    user_hint: str = "",
    area_m2: Optional[float] = None,
    mount_height_m: float = 3.0,
    workplane_m: float = DEFAULT_WORK_PLANE,
    target_lx: float = 300.0,
    target_u0: float = 0.60,
    lpd_limit: float = 8.0,
    spacing: float = 0.65,
    margin: float = 0.50,
    occlusion: bool = True,
    enable_tilt_opt: bool = False,
    desks: Optional[Sequence[Dict[str, Any]]] = None,
    library_entries: Optional[Sequence[Dict[str, Any]]] = None,
    lamp_positions: Optional[Sequence[Dict[str, Any]]] = None,
    wall_target_ratio: float = 0.35,
) -> Dict[str, Any]:
    """执行 Tier 0 -> Tier 1 Pareto 路由与策略评分，产出 ``strategy_profile.json``。"""
    profile = select_strategy_profile(ir, user_hint=user_hint, override_strategy_id=strategy_id)
    ring = _norm_ring(room_polygon)
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    bbox_wh = (max(1.0, max(xs) - min(xs)), max(1.0, max(ys) - min(ys)))
    area = float(area_m2) if area_m2 and area_m2 > 0 else float(polygon_area(ring))

    role_mix_summary: Optional[Dict[str, Any]] = None
    active_fixtures: Sequence[PhotoFixture] = fixtures
    if library_entries and lamp_positions:
        mixed = assign_roles_and_mix_brands(
            ring,
            lamp_positions,
            library_entries,
            ceiling_h_m=mount_height_m,
            workplane_m=workplane_m,
            desks=desks,
        )
        if mixed.get("ok") and mixed.get("fixtures"):
            active_fixtures = mixed["fixtures"]
            role_mix_summary = {
                "role_counts": mixed["role_counts"],
                "brands_used": mixed["brands_used"],
                "skus_used": mixed["skus_used"],
                "is_multi_brand_mix": mixed["is_multi_brand_mix"],
                "role_assignments": mixed["role_assignments"],
            }

    powers = np.asarray([_fixture_power_w(f) for f in active_fixtures], dtype=np.float64) if active_fixtures else np.zeros((0,), dtype=np.float64)
    avg_power = float(np.mean(powers)) if powers.size else 30.0
    avg_flux = float(np.mean([getattr(f.distribution, "lumens", 3000.0) for f in active_fixtures])) if active_fixtures else 3000.0

    # Tier 0 (< 2 ms)
    tier0 = run_tier0_lumen_screen(
        area,
        bbox_wh,
        mount_height_m,
        workplane_m=workplane_m,
        target_lx=target_lx,
        flux_lm=avg_flux,
        power_w=avg_power,
        lpd_limit=lpd_limit,
        existing_count=len(active_fixtures) or None,
    )

    # Tier 1 (IES + DALI Pareto 前沿)
    t1 = time.perf_counter()
    _, _, _, room_pts = sample_polygon_grid(ring, spacing=spacing, margin=margin)
    A_base = build_response_matrix(room_pts, active_fixtures, maintenance_factor=0.80, walls=ring, occlusion=occlusion)
    n_fix = len(active_fixtures)
    candidates: List[Dict[str, Any]] = []

    if n_fix > 0 and float(np.sum(A_base)) > 0:
        installed_w = float(np.sum(powers))

        def _make_cand(cid: str, label: str, w_vec: np.ndarray, desc: str) -> Dict[str, Any]:
            E_vec = A_base @ w_vec
            st = _stats_for_values(E_vec)
            pwr = float(np.sum(powers * w_vec))
            lpd = (pwr / area) if area > 0 else 0.0
            contrast = (st["predicted_max_lx"] / max(st["predicted_min_lx"], 1.0)) if st["predicted_max_lx"] > 0 else 1.0
            # 简化高功率占比眩光代理值（仅相对排序）
            ugr_proxy = round(16.0 + 3.0 * float(np.mean(w_vec)) + max(0.0, contrast - 2.0) * 0.6, 1)
            rec = {
                "id": cid,
                "label": label,
                "description": desc,
                **st,
                "predicted_power_w": round(pwr, 2),
                "predicted_lpd_w_m2": round(lpd, 2),
                "predicted_power_saving_pct": round(((installed_w - pwr) / installed_w) * 100.0, 1) if installed_w > 0 else 0.0,
                "predicted_contrast_ratio": round(contrast, 2),
                "predicted_ugr_proxy": ugr_proxy,
                "weights": [round(float(x), 3) for x in w_vec],
            }
            rec["strategy_score"] = _score_candidate(rec, profile, target_lx=target_lx, target_u0=target_u0, lpd_limit=lpd_limit)
            return rec

        # 1) 满功率基准
        candidates.append(_make_cand("full_power", "满功率基准", np.ones((n_fix,), dtype=np.float64), "100% 额定功率运行，照度裕量最大。"))

        # 2) DALI 节能优先 (objective="energy")
        dim_e = optimize_dali_dimming(A_base, powers, area_m2=area, target_lx=float(target_lx) * 1.03, target_u0=target_u0, objective="energy", max_iter=90)
        candidates.append(_make_cand("dimmed_energy", "DALI 贴线节能", np.asarray(dim_e["weights"], dtype=np.float64), "压降冗余照度至国标下限附近，最大化降低 LPD。"))

        # 3) DALI 均匀优先 (objective="uniformity")
        dim_u = optimize_dali_dimming(A_base, powers, area_m2=area, target_lx=float(target_lx) * 1.10, target_u0=max(target_u0, 0.70), objective="uniformity", max_iter=90)
        candidates.append(_make_cand("dimmed_uniformity", "DALI 极致均匀", np.asarray(dim_u["weights"], dtype=np.float64), "拉平暗角与中心峰值差，优先守住高均匀度 U₀。"))

        # 4) DALI 均衡方案 (objective="balanced")
        dim_b = optimize_dali_dimming(A_base, powers, area_m2=area, target_lx=float(target_lx) * 1.08, target_u0=target_u0, objective="balanced", max_iter=90)
        candidates.append(_make_cand("dimmed_balanced", "DALI 办公均衡", np.asarray(dim_b["weights"], dtype=np.float64), "兼顾均匀度 U₀ 与 15%-40% 节能降耗。"))

        # 5) 重点对比氛围方案（中心重点灯 100% + 外围过渡灯 10%，凸显明暗层次）
        if n_fix >= 2:
            cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
            dists = [math.hypot(f.x - cx, f.y - cy) for f in active_fixtures]
            cutoff_d = sorted(dists)[max(0, int(len(dists) * 0.35) - 1)]
            w_acc = np.asarray([1.0 if d <= cutoff_d else 0.10 for d in dists], dtype=np.float64)
            candidates.append(_make_cand("accent_contrast", "重点对比氛围", w_acc, "中心作业/展陈区高亮、外围过渡区调暗，营造空间对比层次。"))

        # 6) v1.8.0 跨角色倾角 + DALI 联合优化方案
        has_special_role = any(
            getattr(f, "role", "general") in ("task_fill", "wall_wash") or abs(float(getattr(f, "tilt_deg", 0.0) or 0.0)) >= 1e-9
            for f in active_fixtures
        )
        if enable_tilt_opt or has_special_role:
            jt = optimize_tilt_and_dimming(
                ring,
                active_fixtures,
                area_m2=area,
                workplane_m=workplane_m,
                spacing=spacing,
                margin=margin,
                desks=desks,
                target_lx=target_lx,
                target_u0=target_u0,
                lpd_limit=lpd_limit,
                wall_target_ratio=wall_target_ratio,
                objective=str(profile.get("dimming_objective") or "balanced"),
                occlusion=occlusion,
            )
            if jt.get("ok"):
                aft = jt["after"]
                vaft = jt["vertical_after"]
                pwr = float(aft["dimmed_power_w"])
                contrast = (aft["predicted_max_lx"] / max(aft["predicted_min_lx"], 1.0)) if aft["predicted_max_lx"] > 0 else 1.0
                jt_rec = {
                    "id": "joint_tilt_dali",
                    "label": "跨角色倾角+DALI 联合",
                    "description": "按角色联合求解竖直倾角 tilt_deg、C0 指向与逐灯 DALI 调光，兼顾水平均匀度、节能与洗墙垂直照度。",
                    "predicted_avg_lx": aft["predicted_avg_lx"],
                    "predicted_min_lx": aft["predicted_min_lx"],
                    "predicted_max_lx": aft["predicted_max_lx"],
                    "predicted_u0": aft["predicted_u0"],
                    "predicted_u1": round(aft["predicted_min_lx"] / max(aft["predicted_max_lx"], 1e-6), 3) if aft["predicted_max_lx"] > 0 else 0.0,
                    "predicted_power_w": round(pwr, 2),
                    "predicted_lpd_w_m2": float(aft["dimmed_lpd_w_m2"]),
                    "predicted_power_saving_pct": float(jt["delta"]["power_saving_pct"]),
                    "predicted_contrast_ratio": round(contrast, 2),
                    "predicted_ugr_proxy": round(16.0 + 3.0 * float(np.mean(jt["weights"])) + max(0.0, contrast - 2.0) * 0.6, 1),
                    "predicted_wall_avg_lx": float(vaft["predicted_wall_avg_lx"]),
                    "predicted_vertical_ratio": float(vaft["predicted_vertical_to_horizontal_ratio"]),
                    "weights": jt["weights"],
                    "tilt_degs": jt["tilt_degs"],
                    "c0_degs": jt["c0_degs"],
                    "roles": jt["roles"],
                    **({"brands_used": role_mix_summary["brands_used"]} if role_mix_summary else {}),
                }
                jt_rec["strategy_score"] = _score_candidate(jt_rec, profile, target_lx=target_lx, target_u0=target_u0, lpd_limit=lpd_limit)
                candidates.append(jt_rec)

    pareto_ids = _is_pareto_non_dominated(candidates)
    for c in candidates:
        c["on_pareto_front"] = c["id"] in pareto_ids
    ranked = sorted(candidates, key=lambda c: (-float(c["strategy_score"]), float(c["predicted_lpd_w_m2"])))
    recommended = ranked[0] if ranked else None
    tier1_ms = round((time.perf_counter() - t1) * 1000.0, 2)

    return {
        "ok": True,
        "schema_version": "1.0",
        "profile": profile,
        "tier0": tier0,
        "tier1_pareto": ranked,
        "pareto_front_ids": pareto_ids,
        "recommended_candidate_id": recommended["id"] if recommended else None,
        "recommended_candidate": recommended,
        "role_mix_summary": role_mix_summary,
        "tier2_ready": bool(recommended is not None),
        "requires_confirmation": True,
        "applied": False,
        "timings_ms": {
            "tier0_ms": tier0["tier0_ms"],
            "tier1_ms": tier1_ms,
        },
        "calibration_status": CALIBRATION_STATUS,
        "disclaimer": PREDICTED_DISCLAIMER,
    }


__all__ = [
    "STRATEGY_PROFILES",
    "run_compute_tier_router",
    "run_tier0_lumen_screen",
    "select_strategy_profile",
]
