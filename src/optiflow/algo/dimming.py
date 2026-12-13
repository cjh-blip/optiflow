# -*- coding: utf-8 -*-
"""Task 6.1B（补-1）：基于 A1 响应矩阵的逐灯 / 分组 DALI 调光线性优化（E = A w）。

数学模型（纯 NumPy Projected Gradient Descent，零 SciPy 依赖）：
    E(w) = A @ w,   w_i in [w_min, w_max] subset [0, 1]
同时优化：
1. 主房间与各桌面平均照度达到目标（target_lx）
2. 工作面/桌面照度均匀度 U0 提升（低照度惩罚 + 方差抑制）
3. 运行电功率 P^T w 与运行 LPD 最小化
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..geometry import polygon_area
from .photometry_eval import (
    CALIBRATION_STATUS,
    PREDICTED_DISCLAIMER,
    _desk_polygon,
    _fixture_power_w,
    _norm_ring,
    build_response_matrix,
    sample_polygon_grid,
)
from .uniformity import DEFAULT_MARGIN, DEFAULT_SPACING, PhotoFixture

_OBJECTIVE_WEIGHTS: Dict[str, Tuple[float, float, float, float]] = {
    # (w_mean_shortfall, w_unif_hinge, w_variance, w_power)
    "balanced": (20.0, 4.0, 0.8, 1.0),
    "energy": (24.0, 2.0, 0.3, 2.6),
    "uniformity": (18.0, 10.0, 2.5, 0.15),
}


def _aggregate_groups(
    A: np.ndarray,
    powers: np.ndarray,
    group_ids: Optional[Sequence[Optional[str]]],
) -> Tuple[np.ndarray, np.ndarray, List[str], np.ndarray]:
    m_pts, n_fix = A.shape
    if group_ids is None:
        names = [f"L{j + 1}" for j in range(n_fix)]
        return A, powers, names, np.arange(n_fix, dtype=np.intp)

    if len(group_ids) != n_fix:
        raise ValueError(f"group_ids 长度 {len(group_ids)} 与灯具数 {n_fix} 不一致")

    group_names: List[str] = []
    name_to_idx: Dict[str, int] = {}
    fix_to_grp = np.empty(n_fix, dtype=np.intp)
    for j, gid in enumerate(group_ids):
        key = str(gid).strip() if gid not in (None, "") else f"__solo_{j}"
        if key not in name_to_idx:
            name_to_idx[key] = len(group_names)
            group_names.append(key)
        fix_to_grp[j] = name_to_idx[key]

    g_cnt = len(group_names)
    A_grp = np.zeros((m_pts, g_cnt), dtype=np.float64)
    P_grp = np.zeros((g_cnt,), dtype=np.float64)
    for j in range(n_fix):
        gi = int(fix_to_grp[j])
        A_grp[:, gi] += A[:, j]
        P_grp[gi] += powers[j]
    return A_grp, P_grp, group_names, fix_to_grp


def _field_metrics(E: np.ndarray, power_w: float, area_m2: float, *, prefix_power: str) -> Dict[str, float]:
    e_avg = float(np.mean(E)) if E.size else 0.0
    e_min = float(np.min(E)) if E.size else 0.0
    e_max = float(np.max(E)) if E.size else 0.0
    u0 = (e_min / e_avg) if e_avg > 0.0 else 0.0
    lpd = (power_w / area_m2) if area_m2 > 0.0 else 0.0
    return {
        "predicted_avg_lx": round(e_avg, 1),
        "predicted_min_lx": round(e_min, 1),
        "predicted_max_lx": round(e_max, 1),
        "predicted_u0": round(u0, 3),
        f"{prefix_power}_power_w": round(power_w, 2),
        f"{prefix_power}_lpd_w_m2": round(lpd, 2),
    }


def optimize_dali_dimming(
    A: np.ndarray,
    powers_w: Sequence[float],
    *,
    area_m2: float,
    target_lx: float = 500.0,
    target_u0: float = 0.60,
    w_min: float = 0.10,
    w_max: float = 1.00,
    group_ids: Optional[Sequence[Optional[str]]] = None,
    objective: str = "balanced",
    room_rows: Optional[Sequence[int]] = None,
    desk_slices: Optional[Dict[str, Sequence[int]]] = None,
    max_iter: int = 250,
) -> Dict[str, Any]:
    """给定照度响应矩阵 A (M×N) 与单灯功率，求解最优化 DALI 调光系数 w ∈ [w_min, w_max]。"""
    t0 = time.perf_counter()
    A_arr = np.asarray(A, dtype=np.float64)
    if A_arr.ndim != 2 or A_arr.shape[0] == 0 or A_arr.shape[1] == 0:
        raise ValueError(f"响应矩阵 A 必须为非空二维矩阵，实际 shape={A_arr.shape}")
    m_pts, n_fix = A_arr.shape
    room_idx = np.asarray(list(room_rows), dtype=np.intp) if room_rows is not None else np.arange(m_pts, dtype=np.intp)
    m_room = int(room_idx.size)

    powers = np.asarray([float(p) for p in powers_w], dtype=np.float64)
    if powers.shape != (n_fix,):
        raise ValueError(f"powers_w 长度 {powers.shape} 与灯具数 {n_fix} 不一致")
    if area_m2 <= 0:
        raise ValueError(f"面积 area_m2 必须为正：{area_m2}")
    if not (0.0 <= w_min <= w_max <= 1.0):
        raise ValueError(f"调光边界无效：[{w_min}, {w_max}]")
    if objective not in _OBJECTIVE_WEIGHTS:
        raise ValueError(f"不支持的优化目标 {objective!r}（只认 {tuple(_OBJECTIVE_WEIGHTS)}）")

    w_mean_wt, w_unif_wt, w_var_wt, w_pwr_wt = _OBJECTIVE_WEIGHTS[objective]
    A_grp, P_grp, group_names, fix_to_grp = _aggregate_groups(A_arr, powers, group_ids)
    g_cnt = A_grp.shape[1]

    p_sum = float(np.sum(P_grp))
    p_grad = (P_grp / p_sum) if p_sum > 0.0 else np.full((g_cnt,), 1.0 / g_cnt, dtype=np.float64)

    E_full = np.sum(A_grp, axis=1)
    E_max_bound = A_grp @ np.full((g_cnt,), float(w_max), dtype=np.float64)
    installed_w = float(np.sum(powers))
    before = _field_metrics(E_full[room_idx], installed_w, float(area_m2), prefix_power="installed")

    desk_idx: List[Tuple[str, np.ndarray]] = []
    if desk_slices:
        for d_id, rows in desk_slices.items():
            idx = np.asarray(list(rows), dtype=np.intp)
            if idx.size > 0:
                desk_idx.append((str(d_id), idx))

    scale2 = float(max(target_lx, 50.0) ** 2)
    t_lx = float(target_lx)
    u0_tgt = float(target_u0)

    def _loss_and_grad(w: np.ndarray) -> Tuple[float, np.ndarray]:
        E = A_grp @ w
        grad_E = np.zeros_like(E)
        loss = 0.0

        # 1) 全室均值达标 + 均匀度（主房间若无独立桌面则权重 1.0；有桌面时作次级约束 0.35）
        room_w = 0.35 if desk_idx else 1.0
        E_r = E[room_idx]
        mean_E = float(np.mean(E_r))
        diff_mean = max(0.0, t_lx - mean_E)
        if diff_mean > 0.0:
            loss += room_w * w_mean_wt * (diff_mean * diff_mean) / scale2
            grad_E[room_idx] += -(2.0 * room_w * w_mean_wt * diff_mean) / (m_room * scale2)

        dev = E_r - mean_E
        loss += room_w * w_var_wt * float(np.mean(dev * dev)) / scale2
        grad_E[room_idx] += (2.0 * room_w * w_var_wt / (m_room * scale2)) * dev

        hinge = np.maximum(0.0, u0_tgt * mean_E - E_r)
        if np.any(hinge > 0.0):
            loss += room_w * w_unif_wt * float(np.mean(hinge * hinge)) / scale2
            coeff = (2.0 * room_w * w_unif_wt) / (m_room * scale2)
            grad_E[room_idx] += coeff * (-hinge + (u0_tgt / m_room) * float(np.sum(hinge)))

        # 2) 各独立桌面约束
        if desk_idx:
            per_desk_wt = 1.0 / len(desk_idx)
            for _did, idx in desk_idx:
                Ed = E[idx]
                md = float(Ed.size)
                mean_d = float(np.mean(Ed))
                short_d = max(0.0, t_lx - mean_d)
                if short_d > 0.0:
                    loss += per_desk_wt * w_mean_wt * (short_d * short_d) / scale2
                    grad_E[idx] += -(2.0 * per_desk_wt * w_mean_wt * short_d) / (md * scale2)
                dev_d = Ed - mean_d
                loss += per_desk_wt * w_var_wt * float(np.mean(dev_d * dev_d)) / scale2
                grad_E[idx] += (2.0 * per_desk_wt * w_var_wt / (md * scale2)) * dev_d
                hd = np.maximum(0.0, u0_tgt * mean_d - Ed)
                if np.any(hd > 0.0):
                    loss += per_desk_wt * w_unif_wt * float(np.mean(hd * hd)) / scale2
                    cd = (2.0 * per_desk_wt * w_unif_wt) / (md * scale2)
                    grad_E[idx] += cd * (-hd + (u0_tgt / md) * float(np.sum(hd)))

        # 3) 功耗最小化
        loss += w_pwr_wt * float(np.dot(p_grad, w))
        grad_w = A_grp.T @ grad_E + w_pwr_wt * p_grad
        return loss, grad_w

    # 从初始可行均调点起步
    init_base = float(np.mean(E_full[room_idx]))
    init_scale = float(np.clip((1.05 * t_lx / init_base) if init_base > 1e-6 else w_max, w_min, w_max))
    w = np.full((g_cnt,), init_scale, dtype=np.float64)

    loss, grad = _loss_and_grad(w)
    step = 0.25
    for _it in range(int(max_iter)):
        # Armijo 回溯线搜索 + PGD 投影
        cur_step = step
        accepted = False
        w_next = w
        loss_next = loss
        for _ls in range(18):
            cand = np.clip(w - cur_step * grad, w_min, w_max)
            dw = cand - w
            if float(np.max(np.abs(dw))) < 1e-9:
                break
            loss_cand, _ = _loss_and_grad(cand)
            if loss_cand <= loss + 1e-4 * float(np.dot(grad, dw)):
                w_next = cand
                loss_next = loss_cand
                accepted = True
                break
            cur_step *= 0.5
        if not accepted:
            break
        s = w_next - w
        if float(np.max(np.abs(s))) < 1e-5:
            w = w_next
            break
        loss, grad_next = _loss_and_grad(w_next)
        y = grad_next - grad
        sy = float(np.dot(s, y))
        if sy > 1e-12:
            step = float(np.clip(float(np.dot(s, s)) / sy, 1e-3, 10.0))
        else:
            step = min(cur_step * 1.5, 2.0)
        w = w_next
        grad = grad_next
        loss = loss_next

    # 可行性校准：若满额输出能达标但解出现轻微欠照，沿 (w -> w_max) 二分升功率保证不欠照
    def _all_targets_met(vec_E: np.ndarray) -> bool:
        if desk_idx:
            return all(float(np.mean(vec_E[idx])) >= t_lx - 1e-3 for _id, idx in desk_idx)
        return float(np.mean(vec_E[room_idx])) >= t_lx - 1e-3

    achievable = _all_targets_met(E_max_bound)
    E_cur = A_grp @ w
    if achievable and not _all_targets_met(E_cur):
        lo, hi = 0.0, 1.0
        w_hi = np.full((g_cnt,), float(w_max), dtype=np.float64)
        for _ in range(22):
            mid = 0.5 * (lo + hi)
            w_mid = np.clip((1.0 - mid) * w + mid * w_hi, w_min, w_max)
            if _all_targets_met(A_grp @ w_mid):
                hi = mid
            else:
                lo = mid
        w = np.clip((1.0 - hi) * w + hi * w_hi, w_min, w_max)
    elif not achievable and not _all_targets_met(E_cur):
        # 物理上不可达时顶到最大输出（若目标就是最大化照度）
        w = np.full((g_cnt,), float(w_max), dtype=np.float64)

    w_per_fixture = [round(float(w[fix_to_grp[j]]), 3) for j in range(n_fix)]
    w_exact = np.asarray(w_per_fixture, dtype=np.float64)
    E_after = A_arr @ w_exact
    dimmed_w = float(np.sum(powers * w_exact))
    after = _field_metrics(E_after[room_idx], dimmed_w, float(area_m2), prefix_power="dimmed")

    saving_w = installed_w - dimmed_w
    saving_pct = (100.0 * saving_w / installed_w) if installed_w > 0.0 else 0.0
    delta = {
        "delta_avg_lx": round(after["predicted_avg_lx"] - before["predicted_avg_lx"], 1),
        "delta_u0": round(after["predicted_u0"] - before["predicted_u0"], 3),
        "power_saving_w": round(saving_w, 2),
        "power_saving_pct": round(saving_pct, 1),
        "lpd_saving_w_m2": round(before["installed_lpd_w_m2"] - after["dimmed_lpd_w_m2"], 2),
    }

    desks_before: List[Dict[str, Any]] = []
    desks_after: List[Dict[str, Any]] = []
    for d_id, idx in desk_idx:
        desks_before.append({"id": d_id, **_field_metrics(E_full[idx], installed_w, float(area_m2), prefix_power="installed")})
        desks_after.append({"id": d_id, **_field_metrics(E_after[idx], dimmed_w, float(area_m2), prefix_power="dimmed")})

    group_weights = {group_names[g]: round(float(w[g]), 3) for g in range(g_cnt)} if group_ids is not None else None
    solve_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    return {
        "ok": True,
        "objective": objective,
        "achievable": bool(achievable),
        "solve_ms": solve_ms,
        "w_min": float(w_min),
        "w_max": float(w_max),
        "weights": w_per_fixture,
        "group_weights": group_weights,
        "before": before,
        "after": after,
        "delta": delta,
        "desks_before": desks_before,
        "desks_after": desks_after,
        "calibration_status": CALIBRATION_STATUS,
        "disclaimer": PREDICTED_DISCLAIMER,
    }


def optimize_room_dimming(
    room_polygon: Sequence[Any],
    fixtures: Sequence[PhotoFixture],
    *,
    area_m2: Optional[float] = None,
    workplane_m: float = 0.75,
    spacing: float = DEFAULT_SPACING,
    margin: float = DEFAULT_MARGIN,
    maintenance_factor: float = 0.80,
    desks: Optional[Sequence[Dict[str, Any]]] = None,
    target_lx: float = 500.0,
    target_u0: float = 0.60,
    w_min: float = 0.10,
    w_max: float = 1.00,
    group_by_model: bool = False,
    objective: str = "balanced",
    occlusion: bool = True,
) -> Dict[str, Any]:
    """一步从房间几何 + 灯具 + 可选桌面求解 DALI 调光方案（含调光前后矩阵）。"""
    del workplane_m
    ring = _norm_ring(room_polygon)
    area = float(area_m2) if area_m2 and area_m2 > 0 else float(polygon_area(ring))
    gx, gy, mask_2d, room_pts = sample_polygon_grid(ring, spacing=spacing, margin=margin)
    del gx, gy, mask_2d

    all_pts = list(room_pts)
    desk_slices: Dict[str, List[int]] = {}
    if desks:
        for d in desks:
            d_ring = _desk_polygon(d)
            if len(d_ring) < 3:
                continue
            xs_d = [p[0] for p in d_ring]
            ys_d = [p[1] for p in d_ring]
            span = min(max(xs_d) - min(xs_d), max(ys_d) - min(ys_d))
            d_margin = min(0.1, 0.1 * span)
            d_spacing = min(spacing, max(0.1, span / 4.0))
            _, _, _, d_pts = sample_polygon_grid(d_ring, spacing=d_spacing, margin=d_margin)
            start = len(all_pts)
            all_pts.extend(d_pts)
            d_id = str(d.get("id") or d.get("name") or f"desk-{len(desk_slices) + 1}")
            desk_slices[d_id] = list(range(start, len(all_pts)))

    A_all = build_response_matrix(
        all_pts,
        fixtures,
        maintenance_factor=maintenance_factor,
        walls=ring,
        occlusion=occlusion,
    )
    powers = [_fixture_power_w(f) for f in fixtures]
    if group_by_model:
        group_ids = [f.group_id or f.label or f"L{idx + 1}" for idx, f in enumerate(fixtures)]
    elif any(f.group_id for f in fixtures):
        group_ids = [f.group_id for f in fixtures]
    else:
        group_ids = None

    return optimize_dali_dimming(
        A_all,
        powers,
        area_m2=area,
        target_lx=target_lx,
        target_u0=target_u0,
        w_min=w_min,
        w_max=w_max,
        group_ids=group_ids,
        objective=objective,
        room_rows=list(range(len(room_pts))),
        desk_slices=desk_slices or None,
    )
