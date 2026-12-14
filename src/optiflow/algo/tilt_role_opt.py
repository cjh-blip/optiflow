# -*- coding: utf-8 -*-
"""v1.8.0 · 跨角色多品牌混配 + 竖直倾角 (Tilt) / DALI 联合优化 + 墙面垂直照度预估。

设计纪律：
- 仅 Python 标准库 + NumPy；100% 离线确定性可跑。
- 全量进程内计算字段强制带 ``predicted_`` 前缀，保持 ``uncalibrated_relative_ranking_only``。
"""
from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..geometry import polygon_area
from .dimming import optimize_dali_dimming
from .photometry_eval import (
    CALIBRATION_STATUS,
    PREDICTED_DISCLAIMER,
    _desk_polygon,
    _entry_distribution,
    _fixture_power_w,
    _KIND_COMPAT,
    _load_library_or_entries,
    _norm_ring,
    _segment_blocked_mask,
    _stats_for_values,
    build_response_matrix,
    sample_polygon_grid,
)
from .uniformity import (
    DEFAULT_MARGIN,
    DEFAULT_SPACING,
    IesDistribution,
    Lambertian,
    PhotoFixture,
    Point2,
    distance_to_boundary,
    is_convex,
    local_angles_with_tilt_vec,
)

ROLE_MAIN = "main"
ROLE_TASK_FILL = "task_fill"
ROLE_WALL_WASH = "wall_wash"
ROLE_GENERAL = "general"
VALID_ROLES = (ROLE_GENERAL, ROLE_MAIN, ROLE_TASK_FILL, ROLE_WALL_WASH)

_DEFAULT_TILT_GRID: Dict[str, Tuple[float, ...]] = {
    ROLE_MAIN: (0.0, 8.0, 15.0),
    ROLE_TASK_FILL: (0.0, 8.0, 15.0),
    ROLE_WALL_WASH: (0.0, 15.0, 25.0, 35.0),
    ROLE_GENERAL: (0.0, 10.0, 20.0),
}


def _signed_area(ring: Sequence[Point2]) -> float:
    n = len(ring)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return 0.5 * s


def _nearest_boundary_point(px: float, py: float, ring: Sequence[Point2]) -> Tuple[float, float]:
    best_d2 = float("inf")
    best_pt = (px, py)
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        seg2 = dx * dx + dy * dy
        t = 0.0 if seg2 <= 1e-12 else max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / seg2))
        cx, cy = x1 + t * dx, y1 + t * dy
        d2 = (px - cx) ** 2 + (py - cy) ** 2
        if d2 < best_d2:
            best_d2 = d2
            best_pt = (cx, cy)
    return best_pt


def _aim_deg(fx: float, fy: float, tx: float, ty: float, fallback: float = 0.0) -> float:
    dx, dy = tx - fx, ty - fy
    if math.hypot(dx, dy) < 1e-6:
        return float(fallback) % 360.0
    return round(math.degrees(math.atan2(dy, dx)) % 360.0, 2)


def _build_wall_sample_points(
    ring: Sequence[Point2],
    *,
    wall_spacing: float = 0.80,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, List[Dict[str, Any]]]:
    """生成墙面垂直测点坐标、内向法向与墙段切片。"""
    ccw = _signed_area(ring) >= 0.0
    inset_m = 0.05
    step = max(0.25, float(wall_spacing))
    wx_all: List[float] = []
    wy_all: List[float] = []
    nx_all: List[float] = []
    ny_all: List[float] = []
    wall_meta: List[Dict[str, Any]] = []
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        ex, ey = x2 - x1, y2 - y1
        seg_len = math.hypot(ex, ey)
        if seg_len < 0.2:
            continue
        nx, ny = (-ey / seg_len, ex / seg_len) if ccw else (ey / seg_len, -ex / seg_len)
        k_cnt = max(2, int(math.floor(seg_len / step)) + 1)
        ts = np.linspace(0.1, 0.9, k_cnt)
        start = len(wx_all)
        for t in ts:
            wx_all.append(float(x1 + ex * t + nx * inset_m))
            wy_all.append(float(y1 + ey * t + ny * inset_m))
            nx_all.append(nx)
            ny_all.append(ny)
        wall_meta.append({"wall_index": i + 1, "length_m": round(seg_len, 2), "slice": (start, len(wx_all))})
    return (
        np.asarray(wx_all, dtype=np.float64),
        np.asarray(wy_all, dtype=np.float64),
        np.asarray(nx_all, dtype=np.float64),
        np.asarray(ny_all, dtype=np.float64),
        wall_meta,
    )


def _wall_fixture_column(
    wx: np.ndarray,
    wy: np.ndarray,
    nx: np.ndarray,
    ny: np.ndarray,
    fix: PhotoFixture,
    *,
    wall_height_m: float,
    workplane_m: float,
    maintenance_factor: float,
) -> np.ndarray:
    k_cnt = wx.size
    if k_cnt == 0:
        return np.zeros((0,), dtype=np.float64)
    h_vert = (float(workplane_m) + float(fix.height)) - float(wall_height_m)
    dx = wx - float(fix.x)
    dy = wy - float(fix.y)
    theta, phi, d = local_angles_with_tilt_vec(
        dx, dy, h_vert, float(fix.c0_deg), float(getattr(fix, "tilt_deg", 0.0) or 0.0),
    )
    cos_inc = np.maximum(0.0, -(dx * nx + dy * ny) / np.maximum(d, 1e-6))
    dist = fix.distribution
    if isinstance(dist, IesDistribution):
        cand = dist.intensity_vectorized(theta, phi)
    elif isinstance(dist, Lambertian):
        cand = np.where(
            (theta >= 0.0) & (theta <= 90.0),
            (dist.flux / math.pi) * np.cos(np.radians(theta)),
            0.0,
        )
    else:
        cand = np.asarray(
            [dist.intensity(float(theta[m]), float(phi[m])) for m in range(k_cnt)],
            dtype=np.float64,
        )
    return float(maintenance_factor) * cand * cos_inc / np.maximum(d * d, 1e-6)


def evaluate_vertical_wall_illuminance(
    room_polygon: Sequence[Any],
    fixtures: Sequence[PhotoFixture],
    *,
    wall_height_m: float = 1.5,
    workplane_m: float = 0.75,
    wall_spacing: float = 0.80,
    maintenance_factor: float = 0.80,
    horizontal_avg_lx: Optional[float] = None,
) -> Dict[str, Any]:
    """计算房间四周墙体（给定标高）垂直面直接照度与墙面/水平照度比（均带 predicted_ 前缀）。"""
    ring = _norm_ring(room_polygon)
    if len(ring) < 3 or not fixtures:
        return {
            "predicted_wall_avg_lx": 0.0,
            "predicted_wall_min_lx": 0.0,
            "predicted_wall_max_lx": 0.0,
            "predicted_wall_u0": 0.0,
            "predicted_vertical_to_horizontal_ratio": 0.0,
            "wall_sample_count": 0,
            "per_wall": [],
            "calibration_status": CALIBRATION_STATUS,
            "disclaimer": PREDICTED_DISCLAIMER,
        }

    wx, wy, nx, ny, wall_meta = _build_wall_sample_points(ring, wall_spacing=wall_spacing)
    e_total = np.zeros((wx.size,), dtype=np.float64)
    for fix in fixtures:
        if float(fix.dimming) <= 0.0:
            continue
        col = _wall_fixture_column(
            wx, wy, nx, ny, fix,
            wall_height_m=wall_height_m, workplane_m=workplane_m, maintenance_factor=maintenance_factor,
        )
        e_total += float(fix.dimming) * col

    per_wall: List[Dict[str, Any]] = []
    for meta in wall_meta:
        s0, s1 = meta["slice"]
        seg_vals = e_total[s0:s1]
        w_avg = float(np.mean(seg_vals)) if seg_vals.size else 0.0
        w_min = float(np.min(seg_vals)) if seg_vals.size else 0.0
        per_wall.append({
            "wall_index": meta["wall_index"],
            "length_m": meta["length_m"],
            "predicted_avg_lx": round(w_avg, 1),
            "predicted_min_lx": round(w_min, 1),
            "predicted_u0": round(w_min / w_avg, 3) if w_avg > 0 else 0.0,
        })

    w_avg_all = float(np.mean(e_total)) if e_total.size else 0.0
    w_min_all = float(np.min(e_total)) if e_total.size else 0.0
    w_max_all = float(np.max(e_total)) if e_total.size else 0.0
    ratio = (w_avg_all / float(horizontal_avg_lx)) if (horizontal_avg_lx and horizontal_avg_lx > 0.0) else 0.0
    return {
        "predicted_wall_avg_lx": round(w_avg_all, 1),
        "predicted_wall_min_lx": round(w_min_all, 1),
        "predicted_wall_max_lx": round(w_max_all, 1),
        "predicted_wall_u0": round(w_min_all / w_avg_all, 3) if w_avg_all > 0 else 0.0,
        "predicted_vertical_to_horizontal_ratio": round(ratio, 3),
        "wall_sample_count": int(e_total.size),
        "per_wall": per_wall,
        "calibration_status": CALIBRATION_STATUS,
        "disclaimer": PREDICTED_DISCLAIMER,
    }


def _analyze_ies_beam(dist: IesDistribution) -> Dict[str, float]:
    gammas = np.linspace(0.0, 85.0, 18)
    c0 = dist.intensity_vectorized(gammas, np.zeros_like(gammas))
    c90 = dist.intensity_vectorized(gammas, np.full_like(gammas, 90.0))
    avg = 0.5 * (c0 + c90)
    i0 = max(float(avg[0]), float(np.max(avg)), 1e-6)
    half_idx = np.where(avg >= 0.5 * i0)[0]
    half_deg = float(gammas[int(half_idx[-1])]) if half_idx.size else 45.0
    sin_w = np.sin(np.radians(gammas))
    tot_w = float(np.sum(avg * sin_w))
    m_glare = (gammas >= 45.0) & (gammas <= 85.0)
    glare_ratio = float(np.sum(avg[m_glare] * sin_w[m_glare]) / max(tot_w, 1e-6))
    return {"half_beam_deg": half_deg, "glare_45_85": glare_ratio}


def _classify_position_role(
    lp: Dict[str, Any],
    ring: Sequence[Point2],
    desk_centers: Sequence[Tuple[float, float, float]],
    wall_wash_margin_m: float,
) -> str:
    explicit = str(lp.get("role") or "").strip().lower()
    if explicit in VALID_ROLES and explicit != ROLE_GENERAL:
        return explicit
    lx, ly = float(lp["x"]), float(lp["y"])
    d_wall = distance_to_boundary(lx, ly, ring)
    if d_wall <= float(wall_wash_margin_m):
        return ROLE_WALL_WASH
    for dx, dy, rad in desk_centers:
        if math.hypot(lx - dx, ly - dy) <= rad + 0.5:
            return ROLE_TASK_FILL
    return ROLE_MAIN


def _score_model_for_role(entry: Dict[str, Any], role: str) -> float:
    beam = entry["half_beam_deg"]
    eff = entry["efficacy"]
    glare = entry["glare_45_85"]
    tags = {str(t).lower() for t in (entry.get("role_tags") or [])}
    bonus = 40.0 if role in tags else 0.0
    if role == ROLE_WALL_WASH:
        beam_fit = max(0.0, 50.0 - abs(beam - 25.0))
        return bonus + beam_fit + 0.25 * eff - 15.0 * glare
    if role == ROLE_TASK_FILL:
        beam_fit = max(0.0, 45.0 - abs(beam - 32.0))
        return bonus + beam_fit + 0.30 * eff - 45.0 * glare
    beam_fit = max(0.0, 45.0 - abs(beam - 52.0))
    return bonus + beam_fit + 0.35 * eff - 40.0 * glare


def assign_roles_and_mix_brands(
    room_polygon: Sequence[Any],
    lamp_positions: Sequence[Dict[str, Any]],
    library_entries: Optional[Sequence[Dict[str, Any]]] = None,
    *,
    ceiling_h_m: float = 3.0,
    workplane_m: float = 0.75,
    desks: Optional[Sequence[Dict[str, Any]]] = None,
    wall_wash_margin_m: float = 1.15,
) -> Dict[str, Any]:
    """按「主照明 / 桌周补光 / 洗墙」角色混配多品牌原厂 IES 并初始化朝向与倾角。"""
    ring = _norm_ring(room_polygon)
    entries, err = _load_library_or_entries(library_entries)
    if not entries:
        return {"ok": False, "error": err or "灯库为空", "fixtures": []}

    dist_cache: Dict[str, Tuple[IesDistribution, Any]] = {}
    parsed: List[Dict[str, Any]] = []
    for entry in entries:
        resolved = _entry_distribution(entry, dist_cache)
        sku = str(entry.get("sku") or entry.get("model") or "")
        if resolved is None or not sku:
            continue
        dist, ph, watt_f, ies_path, sha = resolved
        beam = _analyze_ies_beam(dist)
        parsed.append({
            "sku": sku,
            "model": str(entry.get("model") or sku),
            "manufacturer": str(entry.get("manufacturer") or entry.get("ies_manufacturer") or ph.manufacturer or "Generic"),
            "kind": str(entry.get("kind") or "").lower(),
            "role_tags": entry.get("role_tags") or [],
            "power_w": watt_f,
            "lumens": float(ph.lumens),
            "efficacy": (float(ph.lumens) / watt_f) if watt_f > 0 else 0.0,
            "ies_path": ies_path,
            "ies_sha256": sha,
            "dist": dist,
            **beam,
        })

    if not parsed:
        return {"ok": False, "error": "灯库中无有效 IES 条目", "fixtures": []}

    desk_centers: List[Tuple[float, float, float]] = []
    for d in desks or ():
        poly = _desk_polygon(d)
        if not poly:
            continue
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        cx, cy = 0.5 * (min(xs) + max(xs)), 0.5 * (min(ys) + max(ys))
        rad = 0.5 * math.hypot(max(xs) - min(xs), max(ys) - min(ys))
        desk_centers.append((cx, cy, rad))

    fixtures: List[PhotoFixture] = []
    role_assignments: List[Dict[str, Any]] = []
    role_counts: Dict[str, int] = {}
    brands_used: set[str] = set()
    skus_used: List[str] = []

    for idx, lp in enumerate(lamp_positions):
        role = _classify_position_role(lp, ring, desk_centers, wall_wash_margin_m)
        l_kind = str(lp.get("kind") or "").lower()
        allowed = _KIND_COMPAT.get(l_kind)
        pool = [e for e in parsed if e["kind"] in allowed] if allowed else list(parsed)
        if not pool:
            pool = list(parsed)
        best = max(pool, key=lambda e: _score_model_for_role(e, role))

        lx, ly = float(lp["x"]), float(lp["y"])
        z_lum = float(lp.get("z_override") or lp.get("z") or ceiling_h_m)
        h_above = max(0.5, z_lum - float(workplane_m))
        rot = lp.get("rotation") or [0.0, 0.0, 0.0]
        c0 = float(rot[2]) if isinstance(rot, (list, tuple)) and len(rot) >= 3 else float(lp.get("c0_deg") or 0.0)
        if role == ROLE_WALL_WASH and lp.get("c0_deg") is None:
            wx, wy = _nearest_boundary_point(lx, ly, ring)
            c0 = _aim_deg(lx, ly, wx, wy, c0)
        elif role == ROLE_TASK_FILL and lp.get("c0_deg") is None and desk_centers:
            ncx, ncy, _ = min(desk_centers, key=lambda c: math.hypot(lx - c[0], ly - c[1]))
            c0 = _aim_deg(lx, ly, ncx, ncy, c0)
        tilt = float(lp.get("tilt_deg") or 0.0)

        fixtures.append(
            PhotoFixture(
                x=lx,
                y=ly,
                height=h_above,
                distribution=best["dist"],
                c0_deg=c0,
                dimming=1.0,
                power_w=best["power_w"],
                group_id=role,
                label=best["model"],
                tilt_deg=tilt,
                role=role,
            )
        )
        role_counts[role] = role_counts.get(role, 0) + 1
        brands_used.add(best["manufacturer"])
        if best["sku"] not in skus_used:
            skus_used.append(best["sku"])
        role_assignments.append({
            "index": idx,
            "role": role,
            "sku": best["sku"],
            "model": best["model"],
            "manufacturer": best["manufacturer"],
            "ies_sha256": best["ies_sha256"],
            "c0_deg": c0,
            "tilt_deg": tilt,
        })

    return {
        "ok": True,
        "fixtures": fixtures,
        "role_assignments": role_assignments,
        "role_counts": role_counts,
        "brands_used": sorted(brands_used),
        "skus_used": skus_used,
        "is_multi_brand_mix": len(brands_used) >= 2,
    }


def _fixture_column(
    sample_points: Sequence[Point2],
    fix: PhotoFixture,
    *,
    maintenance_factor: float,
    wall_ring: Sequence[Point2],
    check_occ: bool,
) -> np.ndarray:
    return build_response_matrix(
        sample_points,
        [fix],
        maintenance_factor=maintenance_factor,
        walls=wall_ring if check_occ else None,
        occlusion=check_occ,
    )[:, 0]


def optimize_tilt_and_dimming(
    room_polygon: Sequence[Any],
    fixtures: Sequence[PhotoFixture],
    *,
    area_m2: Optional[float] = None,
    workplane_m: float = 0.75,
    spacing: float = 0.60,
    margin: float = DEFAULT_MARGIN,
    maintenance_factor: float = 0.80,
    desks: Optional[Sequence[Dict[str, Any]]] = None,
    target_lx: float = 300.0,
    target_u0: float = 0.60,
    lpd_limit: float = 8.0,
    wall_target_ratio: float = 0.35,
    objective: str = "balanced",
    tilt_grid: Optional[Dict[str, Sequence[float]]] = None,
    occlusion: bool = True,
) -> Dict[str, Any]:
    """联合优化各角色灯具竖直倾角 tilt_deg 与逐灯 DALI 调光系数 w。"""
    t0 = time.perf_counter()
    ring = _norm_ring(room_polygon)
    area = float(area_m2) if area_m2 and area_m2 > 0 else float(polygon_area(ring))
    _, _, _, room_pts = sample_polygon_grid(ring, spacing=spacing, margin=margin)
    if not fixtures:
        return {"ok": False, "error": "灯具列表为空", "calibration_status": CALIBRATION_STATUS}

    n_fix = len(fixtures)
    powers = np.asarray([_fixture_power_w(f) for f in fixtures], dtype=np.float64)
    installed_w = float(np.sum(powers))
    wall_ring = ring
    check_occ = bool(occlusion and len(wall_ring) >= 3 and not is_convex(wall_ring))

    # 1) 基准（当前输入满功率）
    A_init = build_response_matrix(room_pts, fixtures, maintenance_factor=maintenance_factor, walls=ring, occlusion=occlusion)
    E_init = np.sum(A_init, axis=1)
    before_stats = _stats_for_values(E_init)
    before_lpd = round((installed_w / area) if area > 0 else 0.0, 2)
    before = {
        **before_stats,
        "installed_power_w": round(installed_w, 2),
        "installed_lpd_w_m2": before_lpd,
    }
    full_fixtures = [
        PhotoFixture(
            x=f.x, y=f.y, height=f.height, distribution=f.distribution,
            c0_deg=f.c0_deg, dimming=1.0, power_w=f.power_w, group_id=f.group_id,
            label=f.label, tilt_deg=float(getattr(f, "tilt_deg", 0.0) or 0.0),
            role=str(getattr(f, "role", ROLE_GENERAL) or ROLE_GENERAL),
        )
        for f in fixtures
    ]
    vert_before = evaluate_vertical_wall_illuminance(
        ring, full_fixtures, workplane_m=workplane_m, maintenance_factor=maintenance_factor,
        horizontal_avg_lx=before_stats["predicted_avg_lx"],
    )

    # 暗点与桌面/墙面目标点：用于确定每盏灯开启倾角时的指向 C0
    dark_pts = [room_pts[int(i)] for i in np.argsort(E_init)[: max(1, len(room_pts) // 8)]]
    desk_centers: List[Tuple[float, float]] = []
    for d in desks or ():
        poly = _desk_polygon(d)
        if poly:
            xs_d, ys_d = [p[0] for p in poly], [p[1] for p in poly]
            desk_centers.append((0.5 * (min(xs_d) + max(xs_d)), 0.5 * (min(ys_d) + max(ys_d))))

    aim_c0s: List[float] = []
    roles: List[str] = []
    for f in fixtures:
        role = str(getattr(f, "role", ROLE_GENERAL) or ROLE_GENERAL)
        roles.append(role)
        if role == ROLE_WALL_WASH:
            wx, wy = _nearest_boundary_point(f.x, f.y, ring)
            aim_c0s.append(_aim_deg(f.x, f.y, wx, wy, f.c0_deg))
        elif role == ROLE_TASK_FILL and desk_centers:
            tx, ty = min(desk_centers, key=lambda c: math.hypot(f.x - c[0], f.y - c[1]))
            aim_c0s.append(_aim_deg(f.x, f.y, tx, ty, f.c0_deg))
        else:
            tx, ty = min(dark_pts, key=lambda p: math.hypot(f.x - p[0], f.y - p[1]))
            aim_c0s.append(_aim_deg(f.x, f.y, tx, ty, f.c0_deg))

    wx_pts, wy_pts, w_nx, w_ny, _ = _build_wall_sample_points(ring, wall_spacing=1.2)
    A_wall_init = np.zeros((wx_pts.size, n_fix), dtype=np.float64)
    for j, fix in enumerate(fixtures):
        A_wall_init[:, j] = _wall_fixture_column(
            wx_pts, wy_pts, w_nx, w_ny, fix,
            wall_height_m=1.5, workplane_m=workplane_m, maintenance_factor=maintenance_factor,
        )

    has_wall_wash = ROLE_WALL_WASH in roles
    grid_map = {**_DEFAULT_TILT_GRID, **(tilt_grid or {})}

    def _evaluate_candidate(mat_A: np.ndarray, mat_W: np.ndarray, *, iters: int = 35) -> Tuple[float, Dict[str, Any], float, List[float]]:
        dim = optimize_dali_dimming(
            mat_A,
            powers,
            area_m2=area,
            target_lx=float(target_lx) * 1.01,
            target_u0=target_u0,
            objective=objective,
            max_iter=iters,
        )
        w_vec = np.asarray(dim["weights"], dtype=np.float64)
        E_vec = mat_A @ w_vec
        st = _stats_for_values(E_vec)
        ew_avg = float(np.mean(mat_W @ w_vec)) if mat_W.shape[0] > 0 else 0.0
        v_ratio = (ew_avg / max(st["predicted_avg_lx"], 1e-6)) if st["predicted_avg_lx"] > 0 else 0.0

        e_short = max(0.0, (float(target_lx) - st["predicted_avg_lx"]) / max(float(target_lx), 1.0))
        u0_short = max(0.0, (float(target_u0) - st["predicted_u0"]) / max(float(target_u0), 0.1))
        lpd_val = float(dim["after"]["dimmed_lpd_w_m2"])
        lpd_over = max(0.0, (lpd_val - float(lpd_limit)) / max(float(lpd_limit), 0.5))
        v_short = max(0.0, float(wall_target_ratio) - v_ratio) if (has_wall_wash and wall_target_ratio > 0) else 0.0
        score = (
            400.0 * (e_short ** 2)
            + 15.0 * e_short
            + 95.0 * (u0_short ** 2)
            + 80.0 * (lpd_over ** 2)
            + 1.5 * (lpd_val / max(float(lpd_limit), 1.0))
            + (35.0 * (v_short ** 2) - 2.0 * v_ratio if has_wall_wash else 0.0)
            - 3.0 * st["predicted_u0"]
        )
        return score, dim, v_ratio, list(dim["weights"])

    cur_tilts = [float(getattr(f, "tilt_deg", 0.0) or 0.0) for f in fixtures]
    cur_c0s = [float(f.c0_deg) for f in fixtures]
    cur_A = A_init.copy()
    cur_W = A_wall_init.copy()

    best_score, best_dim, _, best_weights = _evaluate_candidate(cur_A, cur_W, iters=45)
    best_tilts = list(cur_tilts)
    best_c0s = list(cur_c0s)

    active_roles: List[str] = []
    for r in roles:
        if r not in active_roles:
            active_roles.append(r)

    for _pass in range(2):
        improved = False
        for role in active_roles:
            idxs = [j for j, r in enumerate(roles) if r == role]
            if not idxs:
                continue
            for cand_tilt in grid_map.get(role, (0.0, 10.0, 20.0)):
                trial_tilts = list(best_tilts)
                trial_c0s = list(best_c0s)
                trial_A = cur_A.copy()
                trial_W = cur_W.copy()
                for j in idxs:
                    trial_tilts[j] = float(cand_tilt)
                    trial_c0s[j] = aim_c0s[j] if abs(cand_tilt) >= 1e-9 else float(fixtures[j].c0_deg)
                    tf = PhotoFixture(
                        x=fixtures[j].x, y=fixtures[j].y, height=fixtures[j].height,
                        distribution=fixtures[j].distribution, c0_deg=trial_c0s[j],
                        dimming=1.0, power_w=fixtures[j].power_w, group_id=fixtures[j].group_id,
                        label=fixtures[j].label, tilt_deg=trial_tilts[j], role=role,
                    )
                    trial_A[:, j] = _fixture_column(
                        room_pts, tf, maintenance_factor=maintenance_factor,
                        wall_ring=wall_ring, check_occ=check_occ,
                    )
                    trial_W[:, j] = _wall_fixture_column(
                        wx_pts, wy_pts, w_nx, w_ny, tf,
                        wall_height_m=1.5, workplane_m=workplane_m, maintenance_factor=maintenance_factor,
                    )
                sc, dm, _, wts = _evaluate_candidate(trial_A, trial_W, iters=35)
                if sc < best_score - 1e-4:
                    best_score = sc
                    best_dim = dm
                    best_weights = wts
                    best_tilts = trial_tilts
                    best_c0s = trial_c0s
                    cur_A = trial_A
                    cur_W = trial_W
                    improved = True
        if not improved:
            break

    _, best_dim, _, best_weights = _evaluate_candidate(cur_A, cur_W, iters=90)
    after_dim = best_dim["after"]
    final_fixtures = [
        PhotoFixture(
            x=fixtures[j].x, y=fixtures[j].y, height=fixtures[j].height,
            distribution=fixtures[j].distribution, c0_deg=round(best_c0s[j], 2),
            dimming=round(float(best_weights[j]), 3), power_w=fixtures[j].power_w,
            group_id=fixtures[j].group_id, label=fixtures[j].label,
            tilt_deg=round(float(best_tilts[j]), 2), role=roles[j],
        )
        for j in range(n_fix)
    ]
    best_vert = evaluate_vertical_wall_illuminance(
        ring, final_fixtures, workplane_m=workplane_m, maintenance_factor=maintenance_factor,
        horizontal_avg_lx=after_dim["predicted_avg_lx"],
    )

    solve_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "ok": True,
        "solve_ms": solve_ms,
        "before": before,
        "after": after_dim,
        "vertical_before": vert_before,
        "vertical_after": best_vert,
        "delta": {
            "delta_avg_lx": round(float(after_dim["predicted_avg_lx"]) - before["predicted_avg_lx"], 1),
            "delta_u0": round(float(after_dim["predicted_u0"]) - before["predicted_u0"], 3),
            "power_saving_w": best_dim["delta"]["power_saving_w"],
            "power_saving_pct": best_dim["delta"]["power_saving_pct"],
            "lpd_saving_w_m2": round(before["installed_lpd_w_m2"] - float(after_dim["dimmed_lpd_w_m2"]), 2),
            "delta_wall_avg_lx": round(
                float(best_vert["predicted_wall_avg_lx"]) - float(vert_before["predicted_wall_avg_lx"]), 1
            ),
            "delta_vertical_ratio": round(
                float(best_vert["predicted_vertical_to_horizontal_ratio"])
                - float(vert_before["predicted_vertical_to_horizontal_ratio"]),
                3,
            ),
        },
        "tilt_degs": [round(float(t), 2) for t in best_tilts],
        "c0_degs": [round(float(c), 2) for c in best_c0s],
        "weights": [round(float(w), 3) for w in best_weights],
        "roles": roles,
        "fixtures_optimized": final_fixtures,
        "calibration_status": CALIBRATION_STATUS,
        "disclaimer": PREDICTED_DISCLAIMER,
    }


__all__ = [
    "ROLE_GENERAL",
    "ROLE_MAIN",
    "ROLE_TASK_FILL",
    "ROLE_WALL_WASH",
    "VALID_ROLES",
    "assign_roles_and_mix_brands",
    "evaluate_vertical_wall_illuminance",
    "optimize_tilt_and_dimming",
]
