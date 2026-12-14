# -*- coding: utf-8 -*-
"""A1 进程内 IES 真实光度评估器、线性响应矩阵与灯库快筛。

设计纪律：
- 仅使用 Python 标准库与 NumPy（保持 exe 零额外依赖、无 SciPy）。
- 全量输出字段强制带 ``predicted_`` 前缀，物理隔离 DIALux 实测口径。
- 未完成 ≥20 房（含 20% 盲测集）DIALux Oracle 校准前，固定输出
  ``calibration_status = "uncalibrated_relative_ranking_only"``，绝不冒充实测达标结论。
"""
from __future__ import annotations

import hashlib
import itertools
import math
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..geometry import point_in_polygon, polygon_area
from .uniformity import (
    DEFAULT_MARGIN,
    DEFAULT_SPACING,
    IesDistribution,
    Lambertian,
    PhotoFixture,
    Point2,
    is_convex,
    local_angles_with_tilt_vec,
)

CALIBRATION_STATUS = "uncalibrated_relative_ranking_only"
PREDICTED_DISCLAIMER = (
    "仅进程内水平直接照度预估（不含墙/顶互反射），"
    "仅用于方案相对排序与调光优化，达标判定须以 DIALux 复核为准"
)


def _norm_ring(polygon: Sequence[Any]) -> List[Point2]:
    pts: List[Point2] = []
    for p in polygon:
        if isinstance(p, dict):
            pts.append((float(p["x"]), float(p["y"])))
        else:
            pts.append((float(p[0]), float(p[1])))
    if len(pts) >= 2 and pts[0] == pts[-1]:
        pts = pts[:-1]
    return pts


def _in_polygon_mask(px: np.ndarray, py: np.ndarray, ring: Sequence[Point2]) -> np.ndarray:
    inside = np.zeros(px.shape, dtype=bool)
    n = len(ring)
    if n < 3:
        return inside
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        cond = (y1 > py) != (y2 > py)
        dy = y2 - y1
        if abs(dy) < 1e-18:
            continue
        xin = (x2 - x1) * (py - y1) / dy + x1
        inside ^= cond & (px < xin)
    return inside


def _boundary_distance_vec(px: np.ndarray, py: np.ndarray, ring: Sequence[Point2]) -> np.ndarray:
    n = len(ring)
    if n < 2:
        return np.full(px.shape, np.inf, dtype=np.float64)
    best2 = np.full(px.shape, np.inf, dtype=np.float64)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        dx = x2 - x1
        dy = y2 - y1
        seg2 = dx * dx + dy * dy
        if seg2 <= 0.0:
            d2 = (px - x1) ** 2 + (py - y1) ** 2
        else:
            t = np.clip(((px - x1) * dx + (py - y1) * dy) / seg2, 0.0, 1.0)
            cx = x1 + t * dx
            cy = y1 + t * dy
            d2 = (px - cx) ** 2 + (py - cy) ** 2
        best2 = np.minimum(best2, d2)
    return np.sqrt(best2)


def _segment_blocked_mask(
    fx: float,
    fy: float,
    px: np.ndarray,
    py: np.ndarray,
    ring: Sequence[Point2],
) -> np.ndarray:
    """向量化判断 (fx, fy) 到各个采样点 (px, py) 的连线是否穿出房间边界。"""
    n = len(ring)
    if n < 3:
        return np.zeros(px.shape, dtype=bool)
    x1 = np.array([ring[i][0] for i in range(n)], dtype=np.float64)
    y1 = np.array([ring[i][1] for i in range(n)], dtype=np.float64)
    x2 = np.array([ring[(i + 1) % n][0] for i in range(n)], dtype=np.float64)
    y2 = np.array([ring[(i + 1) % n][1] for i in range(n)], dtype=np.float64)

    cdx = (x2 - x1)[None, :]
    cdy = (y2 - y1)[None, :]
    abx = (px - fx)[:, None]
    aby = (py - fy)[:, None]

    denom = abx * cdy - aby * cdx
    parallel = np.abs(denom) < 1e-12
    safe_denom = np.where(parallel, 1.0, denom)

    acx = x1[None, :] - fx
    acy = y1[None, :] - fy
    t = (acx * cdy - acy * cdx) / safe_denom
    s = (acx * aby - acy * abx) / safe_denom

    eps = 1e-9
    hit = (~parallel) & (t > eps) & (t < 1.0 - eps) & (s >= -eps) & (s <= 1.0 + eps)
    return np.any(hit, axis=1)


def sample_polygon_grid(
    polygon: Sequence[Any],
    *,
    spacing: float = DEFAULT_SPACING,
    margin: float = DEFAULT_MARGIN,
) -> Tuple[List[float], List[float], np.ndarray, List[Point2]]:
    """生成规则 2D 网格（含全室坐标轴）与房内有效测点掩码。"""
    if spacing <= 0:
        raise ValueError(f"采样间距必须为正：{spacing}")
    if margin < 0:
        raise ValueError(f"边距不能为负：{margin}")
    ring = _norm_ring(polygon)
    if len(ring) < 3:
        raise ValueError(f"多边形至少需要 3 个顶点，实际 {len(ring)}")

    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)

    nx = max(1, int(math.floor((max_x - min_x) / spacing)) + 1)
    ny = max(1, int(math.floor((max_y - min_y) / spacing)) + 1)
    gx = [min_x + i * spacing for i in range(nx) if min_x + i * spacing <= max_x + 1e-9]
    gy = [min_y + j * spacing for j in range(ny) if min_y + j * spacing <= max_y + 1e-9]
    if not gx:
        gx = [(min_x + max_x) / 2.0]
    if not gy:
        gy = [(min_y + max_y) / 2.0]

    X, Y = np.meshgrid(np.asarray(gx, dtype=np.float64), np.asarray(gy, dtype=np.float64))
    flat_x = X.ravel()
    flat_y = Y.ravel()
    mask = _in_polygon_mask(flat_x, flat_y, ring)
    if margin > 0.0:
        mask &= _boundary_distance_vec(flat_x, flat_y, ring) >= (margin - 1e-9)

    mask_2d = mask.reshape(len(gy), len(gx))
    pts = [(float(x), float(y)) for x, y in zip(flat_x[mask], flat_y[mask])]
    if not pts:
        # 狭长/小区域被 margin 扣空时退回零边距中心采样，确保不崩溃且诚实算点
        mask0 = _in_polygon_mask(flat_x, flat_y, ring)
        mask_2d = mask0.reshape(len(gy), len(gx))
        pts = [(float(x), float(y)) for x, y in zip(flat_x[mask0], flat_y[mask0])]
        if not pts:
            cx = (min_x + max_x) / 2.0
            cy = (min_y + max_y) / 2.0
            if point_in_polygon(cx, cy, ring):
                pts = [(cx, cy)]
            else:
                pts = [ring[0]]
    return gx, gy, mask_2d, pts


def build_response_matrix(
    sample_points: Sequence[Point2],
    fixtures: Sequence[PhotoFixture],
    *,
    maintenance_factor: float = 0.80,
    walls: Optional[Sequence[Any]] = None,
    occlusion: bool = True,
) -> np.ndarray:
    """构建照度线性响应矩阵 A (M × N)：E = A @ w。"""
    if maintenance_factor <= 0.0:
        raise ValueError(f"维护系数必须为正：{maintenance_factor}")
    m_pts = len(sample_points)
    n_fix = len(fixtures)
    if m_pts == 0 or n_fix == 0:
        return np.zeros((m_pts, n_fix), dtype=np.float64)

    px = np.asarray([float(p[0]) for p in sample_points], dtype=np.float64)
    py = np.asarray([float(p[1]) for p in sample_points], dtype=np.float64)

    wall_ring = _norm_ring(walls) if walls is not None else []
    check_occ = bool(occlusion and len(wall_ring) >= 3 and not is_convex(wall_ring))

    mat = np.zeros((m_pts, n_fix), dtype=np.float64)
    mf = float(maintenance_factor)

    for j, fix in enumerate(fixtures):
        h = float(fix.height)
        dx = px - float(fix.x)
        dy = py - float(fix.y)
        r2 = dx * dx + dy * dy
        dist = fix.distribution
        tilt = float(getattr(fix, "tilt_deg", 0.0) or 0.0)
        if abs(tilt) >= 1e-9:
            theta, phi, d = local_angles_with_tilt_vec(dx, dy, h, fix.c0_deg, tilt)
            if isinstance(dist, IesDistribution):
                cand = dist.intensity_vectorized(theta, phi)
                col = cand * (h / d) / (d * d)
            elif isinstance(dist, Lambertian):
                cand = np.where((theta >= 0.0) & (theta <= 90.0), (dist.flux / math.pi) * np.cos(np.radians(theta)), 0.0)
                col = cand * (h / d) / (d * d)
            else:
                col = np.asarray(
                    [dist.direct_illuminance_at(float(dx[m]), float(dy[m]), h, fix.c0_deg, tilt) for m in range(m_pts)],
                    dtype=np.float64,
                )
        elif isinstance(dist, IesDistribution):
            dh = np.sqrt(r2)
            d = np.hypot(dh, h)
            theta = np.degrees(np.arctan2(dh, h))
            phi = np.mod(np.degrees(np.arctan2(dy, dx)) - float(fix.c0_deg), 360.0)
            cand = dist.intensity_vectorized(theta, phi)
            col = cand * (h / d) / (d * d)
        elif isinstance(dist, Lambertian):
            d2 = r2 + h * h
            col = (dist.flux / math.pi) * (h * h) / (d2 * d2)
        else:
            col = np.asarray(
                [dist.direct_illuminance_at(float(dx[m]), float(dy[m]), h, fix.c0_deg) for m in range(m_pts)],
                dtype=np.float64,
            )
        if check_occ:
            blocked = _segment_blocked_mask(float(fix.x), float(fix.y), px, py, wall_ring)
            col = np.where(blocked, 0.0, col)
        mat[:, j] = col * mf
    return mat


def _fixture_power_w(f: PhotoFixture) -> float:
    if f.power_w is not None:
        return float(f.power_w)
    if isinstance(f.distribution, IesDistribution) and f.distribution.input_watts is not None:
        return float(f.distribution.input_watts)
    return 0.0


def _desk_polygon(rec: Dict[str, Any]) -> List[Point2]:
    poly = rec.get("polygon")
    if isinstance(poly, (list, tuple)) and len(poly) >= 3:
        return _norm_ring(poly)
    bbox = rec.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        x0, y0, x1, y1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    return []


def _stats_for_values(values: np.ndarray) -> Dict[str, float]:
    e_avg = float(np.mean(values)) if values.size else 0.0
    e_min = float(np.min(values)) if values.size else 0.0
    e_max = float(np.max(values)) if values.size else 0.0
    u0 = (e_min / e_avg) if e_avg > 0.0 else 0.0
    u1 = (e_min / e_max) if e_max > 0.0 else 0.0
    return {
        "predicted_avg_lx": round(e_avg, 1),
        "predicted_min_lx": round(e_min, 1),
        "predicted_max_lx": round(e_max, 1),
        "predicted_u0": round(u0, 3),
        "predicted_u1": round(u1, 3),
    }


def evaluate_ies_field(
    room_polygon: Sequence[Any],
    fixtures: Sequence[PhotoFixture],
    *,
    area_m2: Optional[float] = None,
    workplane_m: float = 0.75,
    spacing: float = DEFAULT_SPACING,
    margin: float = DEFAULT_MARGIN,
    maintenance_factor: float = 0.80,
    desks: Optional[Sequence[Dict[str, Any]]] = None,
    target_lx: float = 300.0,
    u0_min: float = 0.60,
    occlusion: bool = True,
    return_grid: bool = False,
) -> Dict[str, Any]:
    """执行 A1 进程内 IES 水平直接照度快速评估（全输出带 ``predicted_`` 前缀）。"""
    t0 = time.perf_counter()
    ring = _norm_ring(room_polygon)
    area = float(area_m2) if area_m2 and area_m2 > 0 else float(polygon_area(ring))
    gx, gy, mask_2d, room_pts = sample_polygon_grid(ring, spacing=spacing, margin=margin)

    weights = np.asarray([float(f.dimming) for f in fixtures], dtype=np.float64)
    powers = np.asarray([_fixture_power_w(f) for f in fixtures], dtype=np.float64)
    installed_w = float(np.sum(powers))
    dimmed_w = float(np.sum(powers * weights))

    A_room = build_response_matrix(
        room_pts,
        fixtures,
        maintenance_factor=maintenance_factor,
        walls=ring,
        occlusion=occlusion,
    )
    E_room = A_room @ weights if fixtures else np.zeros((len(room_pts),), dtype=np.float64)
    room_stats = _stats_for_values(E_room)

    desk_results: List[Dict[str, Any]] = []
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
            d_height = float(d.get("height_m") or workplane_m)
            # 按桌面自身高度调整净高：保持原灯具安装 Z = workplane_m + f.height
            adj_fixtures = [
                PhotoFixture(
                    x=f.x,
                    y=f.y,
                    height=max(0.1, float(f.height) + (float(workplane_m) - d_height)),
                    distribution=f.distribution,
                    c0_deg=f.c0_deg,
                    dimming=f.dimming,
                    power_w=f.power_w,
                    group_id=f.group_id,
                    label=f.label,
                    tilt_deg=float(getattr(f, "tilt_deg", 0.0) or 0.0),
                    role=str(getattr(f, "role", "general") or "general"),
                )
                for f in fixtures
            ]
            A_desk = build_response_matrix(
                d_pts,
                adj_fixtures,
                maintenance_factor=maintenance_factor,
                walls=ring,
                occlusion=occlusion,
            )
            E_desk = A_desk @ weights if adj_fixtures else np.zeros((len(d_pts),), dtype=np.float64)
            st = _stats_for_values(E_desk)
            compliant_pred = bool(
                st["predicted_avg_lx"] >= float(target_lx) and st["predicted_u0"] >= float(u0_min)
            )
            desk_results.append(
                {
                    "id": str(d.get("id") or d.get("name") or f"desk-{len(desk_results) + 1}"),
                    "height_m": d_height,
                    "sample_count": len(d_pts),
                    **st,
                    "predicted_compliant": compliant_pred,
                }
            )

    desk_summary = None
    if desk_results:
        desk_summary = {
            "count": len(desk_results),
            "min_predicted_avg_lx": min(r["predicted_avg_lx"] for r in desk_results),
            "min_predicted_u0": min(r["predicted_u0"] for r in desk_results),
            "predicted_passed_count": sum(1 for r in desk_results if r["predicted_compliant"]),
            "all_predicted_compliant": all(r["predicted_compliant"] for r in desk_results),
        }

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    out: Dict[str, Any] = {
        **room_stats,
        "predicted_installed_power_w": round(installed_w, 2),
        "predicted_dimmed_power_w": round(dimmed_w, 2),
        "predicted_lpd_w_m2": round(installed_w / area, 2) if area > 0 else 0.0,
        "predicted_dimmed_lpd_w_m2": round(dimmed_w / area, 2) if area > 0 else 0.0,
        "area_m2": round(area, 2),
        "sample_count": len(room_pts),
        "luminaire_count": len(fixtures),
        "spacing_m": float(spacing),
        "margin_m": float(margin),
        "maintenance_factor": float(maintenance_factor),
        "desks": desk_results,
        "desk_summary": desk_summary,
        "elapsed_ms": elapsed_ms,
        "calibration_status": CALIBRATION_STATUS,
        "disclaimer": PREDICTED_DISCLAIMER,
    }

    if return_grid:
        ny, nx = mask_2d.shape
        val_2d: List[List[Optional[float]]] = [[None] * nx for _ in range(ny)]
        idx = 0
        for iy in range(ny):
            for ix in range(nx):
                if mask_2d[iy, ix] and idx < E_room.size:
                    val_2d[iy][ix] = round(float(E_room[idx]), 1)
                    idx += 1
        out["grid"] = {
            "xs": [round(float(x), 4) for x in gx],
            "ys": [round(float(y), 4) for y in gy],
            "values": val_2d,
        }
    return out


def _sha256_file(path: str | Path) -> Optional[str]:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


_KIND_COMPAT: Dict[str, frozenset[str]] = {
    "point": frozenset({"point", "downlight", "panel"}),
    "linear": frozenset({"linear"}),
}


def _load_library_or_entries(
    library_entries: Optional[Sequence[Dict[str, Any]]],
) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    if library_entries is not None:
        return list(library_entries), None
    from ..lamp_library import load_lamp_library

    lib, err = load_lamp_library()
    if not lib:
        return None, err
    return list(lib.get("items") or []), None


def _entry_distribution(
    entry: Dict[str, Any],
    dist_cache: Dict[str, Tuple[IesDistribution, Any]],
) -> Optional[Tuple[IesDistribution, Any, float, Optional[str], Optional[str]]]:
    ph = entry.get("_photometry")
    ies_path = entry.get("ies_path")
    if ph is None and ies_path:
        key = str(ies_path)
        cached = dist_cache.get(key)
        if cached is not None:
            dist, ph = cached
        else:
            try:
                dist = IesDistribution.from_ies_file(ies_path)
                ph = dist.photometry
                dist_cache[key] = (dist, ph)
            except Exception:
                return None
    elif ph is not None:
        dist = IesDistribution(ph)
    else:
        return None

    watt = entry.get("power_w")
    if watt is None:
        watt = ph.input_watts
    watt_f = float(watt) if watt is not None else 0.0
    sha = entry.get("ies_sha256") or (_sha256_file(ies_path) if ies_path else None)
    return dist, ph, watt_f, ies_path, sha


def _build_fixtures_for_positions(
    lamp_positions: Sequence[Dict[str, Any]],
    dist: IesDistribution,
    watt_f: float,
    label: str,
    *,
    ceiling_h_m: float,
    workplane_m: float,
) -> List[PhotoFixture]:
    fixtures: List[PhotoFixture] = []
    for lp in lamp_positions:
        z_lum = float(lp.get("z_override") or lp.get("z") or ceiling_h_m)
        h_above = z_lum - float(workplane_m)
        if h_above <= 0.05:
            h_above = max(0.5, float(ceiling_h_m) - float(workplane_m))
        rot = lp.get("rotation") or [0.0, 0.0, 0.0]
        c0 = float(rot[2]) if isinstance(rot, (list, tuple)) and len(rot) >= 3 else float(lp.get("c0_deg") or 0.0)
        fixtures.append(
            PhotoFixture(
                x=float(lp["x"]),
                y=float(lp["y"]),
                height=h_above,
                distribution=dist,
                c0_deg=c0,
                dimming=1.0,
                power_w=watt_f,
                label=label,
                tilt_deg=float(lp.get("tilt_deg") or 0.0),
                role=str(lp.get("role") or "general"),
            )
        )
    return fixtures


def screen_lamp_library(
    room_polygon: Sequence[Any],
    lamp_positions: Sequence[Dict[str, Any]],
    *,
    ceiling_h_m: float,
    library_entries: Optional[Sequence[Dict[str, Any]]] = None,
    target_lx: float = 300.0,
    u0_min: float = 0.60,
    workplane_m: float = 0.75,
    maintenance_factor: float = 0.80,
    spacing: float = 0.50,
    margin: float = DEFAULT_MARGIN,
    top_k: int = 5,
) -> Dict[str, Any]:
    """固定图纸灯位下毫秒级扫描内置灯库并按 predicted_lpd_w_m2 / 达标率排序推荐。"""
    t0 = time.perf_counter()
    entries, err = _load_library_or_entries(library_entries)
    if entries is None:
        return {
            "ok": False,
            "error": err,
            "candidates": [],
            "calibration_status": CALIBRATION_STATUS,
            "disclaimer": PREDICTED_DISCLAIMER,
        }

    ring = _norm_ring(room_polygon)
    area = float(polygon_area(ring))
    gx, gy, mask_2d, room_pts = sample_polygon_grid(ring, spacing=spacing, margin=margin)
    del gx, gy, mask_2d

    dist_cache: Dict[str, Tuple[IesDistribution, Any]] = {}
    ranked: List[Dict[str, Any]] = []
    for entry in entries:
        resolved = _entry_distribution(entry, dist_cache)
        if resolved is None:
            continue
        dist, ph, watt_f, ies_path, sha = resolved
        label = str(entry.get("model") or entry.get("sku") or "")
        fixtures = _build_fixtures_for_positions(
            lamp_positions, dist, watt_f, label,
            ceiling_h_m=ceiling_h_m, workplane_m=workplane_m,
        )
        if not fixtures:
            continue
        A = build_response_matrix(
            room_pts,
            fixtures,
            maintenance_factor=maintenance_factor,
            walls=ring,
            occlusion=True,
        )
        E = np.sum(A, axis=1)
        st = _stats_for_values(E)
        total_w = watt_f * len(fixtures)
        lpd = (total_w / area) if area > 0 else 0.0
        ok_pred = bool(st["predicted_avg_lx"] >= float(target_lx) and st["predicted_u0"] >= float(u0_min))
        ranked.append(
            {
                "sku": entry.get("sku") or entry.get("model"),
                "model": entry.get("model") or entry.get("sku"),
                "manufacturer": entry.get("manufacturer") or entry.get("ies_manufacturer") or "",
                "kind": entry.get("kind") or "",
                "power_w": watt_f,
                "lumens": float(ph.lumens),
                "ies_path": ies_path,
                "ies_sha256": sha,
                **st,
                "predicted_lpd_w_m2": round(lpd, 2),
                "predicted_installed_power_w": round(total_w, 2),
                "predicted_meets_target": ok_pred,
            }
        )

    ranked.sort(
        key=lambda r: (
            0 if r["predicted_meets_target"] else 1,
            0 if r["predicted_avg_lx"] >= float(target_lx) else 1,
            r["predicted_lpd_w_m2"] if r["predicted_lpd_w_m2"] > 0 else 9999.0,
            -r["predicted_u0"],
        )
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "ok": True,
        "evaluated_count": len(ranked),
        "candidates": ranked[: max(1, int(top_k))],
        "elapsed_ms": elapsed_ms,
        "calibration_status": CALIBRATION_STATUS,
        "disclaimer": PREDICTED_DISCLAIMER,
    }


def _select_group_pool(
    cands: List[Dict[str, Any]],
    *,
    share_lx: float,
    limit: int,
) -> List[Dict[str, Any]]:
    """每组挑出兼顾低功率、接近分摊照度与高均匀度的代表型号，避免组合爆炸。"""
    if len(cands) <= limit:
        return cands
    by_share = sorted(
        cands,
        key=lambda c: (
            0 if c["group_avg_lx"] >= share_lx * 0.85 else 1,
            c["group_power_w"] if c["group_power_w"] > 0 else 9999.0,
            abs(c["group_avg_lx"] - share_lx),
        ),
    )
    by_u0 = sorted(cands, key=lambda c: (-c["group_u0"], c["group_power_w"]))
    by_eff = sorted(cands, key=lambda c: (-c["efficacy"], -c["group_avg_lx"]))
    picked: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for bucket in (by_share, by_u0, by_eff):
        for item in bucket:
            sku = str(item["sku"])
            if sku not in seen:
                seen.add(sku)
                picked.append(item)
                if len(picked) >= limit:
                    return picked
    return picked


def _rec_fail(code: str, error: Optional[str]) -> Dict[str, Any]:
    return {
        "ok": False,
        "code": code,
        "error": error,
        "plans": [],
        "calibration_status": CALIBRATION_STATUS,
        "disclaimer": PREDICTED_DISCLAIMER,
    }


def recommend_lamp_plans(
    room_polygon: Sequence[Any],
    lamp_groups: Sequence[Dict[str, Any]],
    *,
    ceiling_h_m: float,
    library_entries: Optional[Sequence[Dict[str, Any]]] = None,
    target_lx: float = 300.0,
    u0_min: float = 0.60,
    workplane_m: float = 0.75,
    maintenance_factor: float = 0.80,
    spacing: float = 0.50,
    margin: float = DEFAULT_MARGIN,
    top_k: int = 3,
    max_per_group: int = 6,
) -> Dict[str, Any]:
    """针对单组或多组图纸灯位组合推荐 Top-K 原厂配光方案（纯线性响应叠加）。"""
    t0 = time.perf_counter()
    if not lamp_groups:
        return _rec_fail("no_drawing_luminaires", "图纸里没有可推荐的灯位分组")
    entries, err = _load_library_or_entries(library_entries)
    if not entries:
        return _rec_fail("lamp_lib_missing", err or "灯库为空，无法推荐方案")

    ring = _norm_ring(room_polygon)
    area = float(polygon_area(ring))
    _, _, _, room_pts = sample_polygon_grid(ring, spacing=spacing, margin=margin)

    dist_cache: Dict[str, Tuple[IesDistribution, Any]] = {}
    parsed_entries: List[Dict[str, Any]] = []
    for entry in entries:
        resolved = _entry_distribution(entry, dist_cache)
        sku = str(entry.get("sku") or entry.get("model") or "")
        if resolved is None or not sku:
            continue
        dist, ph, watt_f, ies_path, sha = resolved
        parsed_entries.append({
            "sku": sku,
            "model": str(entry.get("model") or sku),
            "manufacturer": str(entry.get("manufacturer") or entry.get("ies_manufacturer") or ""),
            "kind": str(entry.get("kind") or "").lower(),
            "power_w": watt_f,
            "lumens": float(ph.lumens),
            "efficacy": (float(ph.lumens) / watt_f) if watt_f > 0 else 0.0,
            "ies_path": ies_path,
            "ies_sha256": sha,
            "dist": dist,
        })

    total_lamps = sum(len(g.get("positions") or []) for g in lamp_groups)
    per_group_limit = (
        len(parsed_entries) if len(lamp_groups) == 1
        else min(int(max_per_group), 4 if len(lamp_groups) > 2 else int(max_per_group))
    )

    group_pools: List[Tuple[Dict[str, Any], List[Dict[str, Any]]]] = []
    for grp in lamp_groups:
        positions = list(grp.get("positions") or [])
        if not positions:
            continue
        g_kind = str(grp.get("kind") or "").lower()
        allowed = _KIND_COMPAT.get(g_kind)
        compat_entries = [e for e in parsed_entries if e["kind"] in allowed] if allowed is not None else list(parsed_entries)
        if not compat_entries:
            return _rec_fail(
                "no_compatible_model",
                f"灯库中没有适配 {grp.get('symbol') or grp.get('id')}（kind={g_kind or '空'}）的可用 IES 型号",
            )
        g_cands: List[Dict[str, Any]] = []
        for e in compat_entries:
            fixtures = _build_fixtures_for_positions(
                positions, e["dist"], e["power_w"], e["model"],
                ceiling_h_m=ceiling_h_m, workplane_m=workplane_m,
            )
            vec = np.sum(
                build_response_matrix(room_pts, fixtures, maintenance_factor=maintenance_factor, walls=ring, occlusion=True),
                axis=1,
            )
            st = _stats_for_values(vec)
            g_cands.append({
                **e, "count": len(positions), "group_power_w": e["power_w"] * len(positions),
                "group_avg_lx": st["predicted_avg_lx"], "group_u0": st["predicted_u0"], "vec": vec,
            })
        share_lx = float(target_lx) * (len(positions) / max(1, total_lamps))
        group_pools.append((grp, _select_group_pool(g_cands, share_lx=share_lx, limit=max(1, per_group_limit))))

    if not group_pools:
        return _rec_fail("no_drawing_luminaires", "图纸灯位数量为 0")

    combos: List[Dict[str, Any]] = []
    for choice in itertools.product(*(pool for _, pool in group_pools)):
        e_total = np.zeros((len(room_pts),), dtype=np.float64)
        total_w = 0.0
        skus: List[str] = []
        assignments: Dict[str, str] = {}
        grp_rows: List[Dict[str, Any]] = []
        for (grp, _), cand in zip(group_pools, choice):
            e_total += cand["vec"]
            total_w += cand["group_power_w"]
            gid, sku = str(grp.get("id") or ""), cand["sku"]
            if sku not in skus:
                skus.append(sku)
            if gid:
                assignments[gid] = sku
            grp_rows.append({
                "id": gid, "space": grp.get("space") or "", "symbol": grp.get("symbol") or "",
                "kind": grp.get("kind") or "", "dims": grp.get("dims") or {},
                "count": cand["count"], "sku": sku, "model": cand["model"],
                "manufacturer": cand["manufacturer"], "power_w": cand["power_w"],
                "lumens": cand["lumens"], "ies_path": cand["ies_path"], "ies_sha256": cand["ies_sha256"],
            })
        st = _stats_for_values(e_total)
        lpd = (total_w / area) if area > 0 else 0.0
        meets = bool(st["predicted_avg_lx"] >= float(target_lx) and st["predicted_u0"] >= float(u0_min))
        combos.append({
            "total_count": sum(r["count"] for r in grp_rows),
            "skus": skus, "assignments": assignments, "groups": grp_rows, **st,
            "predicted_installed_power_w": round(total_w, 2),
            "predicted_lpd_w_m2": round(lpd, 2),
            "predicted_meets_target": meets,
        })

    combos.sort(key=lambda r: (
        0 if r["predicted_meets_target"] else 1,
        0 if r["predicted_avg_lx"] >= float(target_lx) else 1,
        r["predicted_lpd_w_m2"] if r["predicted_lpd_w_m2"] > 0 else 9999.0,
        abs(r["predicted_avg_lx"] - float(target_lx)) / max(float(target_lx), 1.0),
        -r["predicted_u0"],
    ))
    top_plans = [
        {
            "rank": idx,
            "label": "节能优选" if idx == 1 and p["predicted_meets_target"] else ("接近目标优选" if idx == 1 else f"备选方案 {idx}"),
            **p,
        }
        for idx, p in enumerate(combos[: max(1, int(top_k))], start=1)
    ]
    return {
        "ok": True,
        "group_count": len(group_pools),
        "evaluated_combinations": len(combos),
        "target_lx": float(target_lx),
        "u0_min": float(u0_min),
        "plans": top_plans,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "calibration_status": CALIBRATION_STATUS,
        "disclaimer": PREDICTED_DISCLAIMER,
    }
