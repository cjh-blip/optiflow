"""Task 2.1：评估口径自动路由（`evaluation_mode` 接线 → `eval_plan.json`）。

把平台仓既有的 `plan_summary.evaluation_mode` 接成可直接供真机阶段消费的评估计划：
- `surfaces[]`：规整主桌面（计算面，高度取家具 `height_m` 缺省 `0.75 m`，`rx=0`）
- `points[]`：异形/小桌代表点（取多边形内离边界最远极点，只判 E、不判 `U₀`）
- `asks[]`：待确认项（圆桌/模糊带；无人回答强行跑批时只降级为 `point` 并标「用途未确认」）
- `excluded[]`：仅在命中图纸指纹（如 208）时排除非桌面件（柜/架/白板）
- `ugr_points[]`：【补-2】由主会议桌几何自动推算坐席 UGR 观察点（`z=1.2 m` 眼高，房内桌外）
- `room_grid`：【补-3】全室 0.75 m 固定标准测点网格（内缩 0.5 m 避开墙边畸变）
- `vertical_surfaces[]`：【补-3】视频会议室场景专属垂直/背景照度面声明
"""
from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from optiflow.geometry import point_in_polygon, polygon_area
from optiflow.plan_summary import (
    _is_furniture_space,
    _scoped_excludes,
    evaluation_mode,
    linearc_short,
)

__all__ = [
    "interior_point",
    "build_eval_plan",
]

DEFAULT_WORKPLANE_M = 0.75
UGR_EYE_HEIGHT_M = 1.2
_UGR_OFFSET_M = 0.55


def _open_ring(polygon: Sequence[Sequence[float]]) -> List[Tuple[float, float]]:
    pts = [(float(p[0]), float(p[1])) for p in polygon]
    if len(pts) > 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-9:
        pts.pop()
    return pts


def _bbox4_of(rec: Dict[str, Any]) -> List[float]:
    poly = rec.get("polygon") or []
    bbox = rec.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) >= 4:
        x0, y0, x1, y1 = float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])
        return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
    if len(poly) >= 3:
        xs = [float(p[0]) for p in poly]
        ys = [float(p[1]) for p in poly]
        return [min(xs), min(ys), max(xs), max(ys)]
    if isinstance(bbox, dict):
        w = float(bbox.get("w") or bbox.get("width") or 0.0)
        h = float(bbox.get("h") or bbox.get("height") or 0.0)
        return [0.0, 0.0, w, h]
    if isinstance(bbox, (list, tuple)) and len(bbox) == 2:
        return [0.0, 0.0, float(bbox[0]), float(bbox[1])]
    return [0.0, 0.0, 0.0, 0.0]


def _centroid(ring: Sequence[Tuple[float, float]]) -> Tuple[float, float]:
    n = len(ring)
    if n < 3:
        return (0.0, 0.0)
    twice_area = 0.0
    cx = 0.0
    cy = 0.0
    for i in range(n):
        x0, y0 = ring[i]
        x1, y1 = ring[(i + 1) % n]
        cross = x0 * y1 - x1 * y0
        twice_area += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    if abs(twice_area) < 1e-12:
        return (sum(p[0] for p in ring) / n, sum(p[1] for p in ring) / n)
    factor = 1.0 / (3.0 * twice_area)
    return (cx * factor, cy * factor)


def _point_seg_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    seg2 = dx * dx + dy * dy
    if seg2 <= 1e-18:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / seg2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _min_edge_dist(px: float, py: float, ring: Sequence[Tuple[float, float]]) -> float:
    return min(
        _point_seg_dist(px, py, ring[i][0], ring[i][1], ring[(i + 1) % len(ring)][0], ring[(i + 1) % len(ring)][1])
        for i in range(len(ring))
    )


def interior_point(
    polygon: Sequence[Sequence[float]],
    bbox4: Optional[Sequence[float]] = None,
) -> Tuple[float, float]:
    """返回严格位于多边形内部的代表点（防 L 形凹多边形 bbox 中心落桌外）。"""
    ring = _open_ring(polygon)
    if len(ring) >= 3:
        cx, cy = _centroid(ring)
        if point_in_polygon(cx, cy, ring):
            return (round(cx, 4), round(cy, 4))
        xs = [p[0] for p in ring]
        ys = [p[1] for p in ring]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        best_pt: Optional[Tuple[float, float]] = None
        best_d = -1.0
        steps = 24
        for ix in range(1, steps):
            px = x0 + (x1 - x0) * ix / steps
            for iy in range(1, steps):
                py = y0 + (y1 - y0) * iy / steps
                if point_in_polygon(px, py, ring):
                    d = _min_edge_dist(px, py, ring)
                    if d > best_d:
                        best_d = d
                        best_pt = (px, py)
        if best_pt is not None:
            return (round(best_pt[0], 4), round(best_pt[1], 4))

    if bbox4 and len(bbox4) >= 4:
        return (round((float(bbox4[0]) + float(bbox4[2])) / 2.0, 4),
                round((float(bbox4[1]) + float(bbox4[3])) / 2.0, 4))
    return (0.0, 0.0)


def _extract_spaces_and_main(ir: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    storeys = ir.get("storeys") or []
    spaces0: List[Dict[str, Any]] = (
        list(storeys[0].get("spaces") or []) if storeys else list(ir.get("spaces") or [])
    )
    main = next((s for s in spaces0 if s.get("luminaires")), None)
    if main is None and spaces0:
        real = [s for s in spaces0 if not _is_furniture_space(s)]
        pool = real or spaces0
        main = max(pool, key=lambda s: (polygon_area(s.get("polygon") or []), len(s.get("polygon") or [])))
    return spaces0, (main or {})


def _furniture_records(spaces: Sequence[Dict[str, Any]], main: Dict[str, Any]) -> List[Dict[str, Any]]:
    """去重读取家具清单：主房内嵌 furniture 优先，否则退回 `家具_*` 伪空间。"""
    embedded = main.get("furniture") or []
    if embedded:
        return [dict(item) for item in embedded if isinstance(item, dict)]

    out: List[Dict[str, Any]] = []
    for sp in spaces:
        if not _is_furniture_space(sp):
            continue
        poly = sp.get("polygon") or []
        raw_id = str(sp.get("id") or sp.get("name") or "")
        out.append({
            "id": raw_id,
            "name": sp.get("name") or raw_id,
            "polygon": poly,
            "bbox": _bbox4_of({"polygon": poly}),
            "area_m2": polygon_area(poly) if len(poly) >= 3 else 0.0,
            "height_m": sp.get("height_m"),
            "rotation": sp.get("rotation") or 0.0,
            "purpose": sp.get("purpose"),
        })
    return out


def _in_room(px: float, py: float, room_ring: Sequence[Tuple[float, float]]) -> bool:
    if len(room_ring) < 3:
        return True
    return point_in_polygon(px, py, room_ring)


def _auto_ugr_points(
    surfaces: Sequence[Dict[str, Any]],
    room_ring: Sequence[Tuple[float, float]],
) -> List[Dict[str, Any]]:
    """根据主会议桌外围自动生成坐席 UGR 观察点（`z=1.2 m` 眼高，房内桌外）。"""
    cands: List[Tuple[float, float, str, float, float]] = []
    if surfaces:
        tbl = max(surfaces, key=lambda s: float(s.get("area_m2") or 0.0))
        cx, cy = float(tbl["x"]), float(tbl["y"])
        sx, sy = float(tbl["sx"]), float(tbl["sy"])
        tname = str(tbl["name"])
        hx, hy = sx / 2.0, sy / 2.0
        tx0, tx1, ty0, ty1 = cx - hx, cx + hx, cy - hy, cy + hy

        if sx >= sy:
            xs = [cx - sx * 0.3, cx, cx + sx * 0.3] if sx >= 2.2 else [cx - sx * 0.25, cx + sx * 0.25]
            for px in xs:
                cands.append((px, ty0 - _UGR_OFFSET_M, tname, cx, cy))
                cands.append((px, ty1 + _UGR_OFFSET_M, tname, cx, cy))
            cands.append((tx0 - _UGR_OFFSET_M, cy, tname, cx, cy))
            cands.append((tx1 + _UGR_OFFSET_M, cy, tname, cx, cy))
        else:
            ys = [cy - sy * 0.3, cy, cy + sy * 0.3] if sy >= 2.2 else [cy - sy * 0.25, cy + sy * 0.25]
            for py in ys:
                cands.append((tx0 - _UGR_OFFSET_M, py, tname, cx, cy))
                cands.append((tx1 + _UGR_OFFSET_M, py, tname, cx, cy))
            cands.append((cx, ty0 - _UGR_OFFSET_M, tname, cx, cy))
            cands.append((cx, ty1 + _UGR_OFFSET_M, tname, cx, cy))

        valid = []
        for px, py, tn, tx, ty in cands:
            if (tx0 - 0.05 <= px <= tx1 + 0.05) and (ty0 - 0.05 <= py <= ty1 + 0.05):
                continue
            if not _in_room(px, py, room_ring):
                continue
            ang = math.degrees(math.atan2(ty - py, tx - px)) % 360.0
            valid.append({
                "id": f"UGR_{len(valid) + 1:02d}",
                "name": f"UGR观察点 {len(valid) + 1}",
                "x": round(px, 4),
                "y": round(py, 4),
                "z": UGR_EYE_HEIGHT_M,
                "view_angle_deg": round(ang, 1),
                "target_surface": tn,
                "source": "auto_from_table",
            })
        if valid:
            return valid

    if len(room_ring) >= 3:
        cx, cy = _centroid(room_ring)
        xs = [p[0] for p in room_ring]
        ys = [p[1] for p in room_ring]
        dx = max(0.5, (max(xs) - min(xs)) * 0.22)
        dy = max(0.5, (max(ys) - min(ys)) * 0.22)
        fallback_pts = [(cx - dx, cy), (cx + dx, cy), (cx, cy - dy), (cx, cy + dy)]
        out = []
        for px, py in fallback_pts:
            if not _in_room(px, py, room_ring):
                continue
            ang = math.degrees(math.atan2(cy - py, cx - px)) % 360.0
            out.append({
                "id": f"UGR_{len(out) + 1:02d}",
                "name": f"UGR观察点 {len(out) + 1}",
                "x": round(px, 4),
                "y": round(py, 4),
                "z": UGR_EYE_HEIGHT_M,
                "view_angle_deg": round(ang, 1),
                "target_surface": None,
                "source": "auto_room_fallback",
            })
        return out
    return []


def _build_room_grid(room_ring: Sequence[Tuple[float, float]]) -> Optional[Dict[str, Any]]:
    if len(room_ring) < 3:
        return None
    xs = [p[0] for p in room_ring]
    ys = [p[1] for p in room_ring]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    w, h = x1 - x0, y1 - y0
    if w <= 0.2 or h <= 0.2:
        return None
    inset = 0.5 if min(w, h) > 1.5 else min(w, h) * 0.15
    gx0, gx1 = x0 + inset, x1 - inset
    gy0, gy1 = y0 + inset, y1 - inset
    nx = max(3, min(9, int(round((gx1 - gx0) / 1.0)) + 1))
    ny = max(3, min(9, int(round((gy1 - gy0) / 1.0)) + 1))
    pts: List[List[float]] = []
    for ix in range(nx):
        px = gx0 + (gx1 - gx0) * ix / (nx - 1)
        for iy in range(ny):
            py = gy0 + (gy1 - gy0) * iy / (ny - 1)
            if point_in_polygon(px, py, room_ring):
                pts.append([round(px, 4), round(py, 4)])
    return {
        "height_m": DEFAULT_WORKPLANE_M,
        "inset_m": round(inset, 3),
        "grid_nx": nx,
        "grid_ny": ny,
        "point_count": len(pts),
        "points": pts,
    }


def _vertical_surfaces_for(
    room_type: Optional[str],
    surfaces: Sequence[Dict[str, Any]],
    room_ring: Sequence[Tuple[float, float]],
) -> List[Dict[str, Any]]:
    rt = (room_type or "").strip().lower()
    if rt not in {"video_conference", "视频会议室"}:
        return []
    if surfaces:
        tbl = max(surfaces, key=lambda s: float(s.get("area_m2") or 0.0))
        cx, cy = float(tbl["x"]), float(tbl["y"])
        sx = float(tbl["sx"])
    elif len(room_ring) >= 3:
        cx, cy = _centroid(room_ring)
        sx = 2.0
    else:
        return []
    return [
        {
            "id": "VERT_CHAIR",
            "name": "主席席垂直照度面",
            "x": round(cx, 4),
            "y": round(cy, 4),
            "z": UGR_EYE_HEIGHT_M,
            "sx": round(min(sx, 2.4), 3),
            "sy": 0.6,
            "rx": 90.0,
            "ry": 0.0,
            "rz": 0.0,
            "kind": "vertical",
        },
        {
            "id": "VERT_BG_WALL",
            "name": "主席背景墙面照度面",
            "x": round(cx, 4),
            "y": round(cy + 1.2, 4),
            "z": 1.5,
            "sx": round(min(sx, 3.0), 3),
            "sy": 1.2,
            "rx": 90.0,
            "ry": 0.0,
            "rz": 0.0,
            "kind": "background_wall",
        },
    ]


def build_eval_plan(
    ir: Dict[str, Any],
    *,
    answers: Optional[Dict[str, str]] = None,
    resolve_unanswered: Optional[str] = None,
    room_type: Optional[str] = None,
) -> Dict[str, Any]:
    """IR → `eval_plan`（surfaces / points / asks / excluded / ugr_points / room_grid）。"""
    spaces, main = _extract_spaces_and_main(ir)
    room_ring = _open_ring(main.get("polygon") or [])
    excl_set, non_desk_map = _scoped_excludes(spaces)
    all_excl = set(excl_set) | set(non_desk_map)
    records = _furniture_records(spaces, main)

    surfaces: List[Dict[str, Any]] = []
    points: List[Dict[str, Any]] = []
    asks: List[Dict[str, Any]] = []
    excluded: List[Dict[str, Any]] = []

    ans_map = answers or {}
    for rec in records:
        fid = str(rec.get("id") or rec.get("name") or "")
        short = linearc_short(fid)
        if short and short in all_excl:
            excluded.append({
                "id": fid,
                "short_id": short,
                "reason": non_desk_map.get(short) or "柜/架（非桌面）",
            })
            continue

        poly = rec.get("polygon") or []
        bbox4 = _bbox4_of(rec)
        z = float(rec.get("height_m") or DEFAULT_WORKPLANE_M)
        area_m2 = round(
            float(rec.get("area_m2") or (polygon_area(poly) if len(poly) >= 3 else 0.0)
                  or ((bbox4[2] - bbox4[0]) * (bbox4[3] - bbox4[1]))),
            3,
        )
        ev = evaluation_mode({
            "id": fid,
            "polygon": poly,
            "bbox": bbox4,
            "height_m": z,
            "purpose": rec.get("purpose"),
        })

        mode = ev["mode"]
        user_overridden = False
        purpose_unconfirmed = False
        note = None

        ans = ans_map.get(fid) or (ans_map.get(short) if short else None)
        if ans in ("surface", "point"):
            mode = ans
            user_overridden = True
        elif mode == "ask" and resolve_unanswered == "point":
            mode = "point"
            purpose_unconfirmed = True
            note = "用途未确认，按计算点评估"

        if mode == "surface":
            sx = round(abs(bbox4[2] - bbox4[0]), 4)
            sy = round(abs(bbox4[3] - bbox4[1]), 4)
            cx = round((bbox4[0] + bbox4[2]) / 2.0, 4)
            cy = round((bbox4[1] + bbox4[3]) / 2.0, 4)
            surfaces.append({
                "id": fid,
                "name": fid,
                "x": cx,
                "y": cy,
                "z": round(z, 4),
                "sx": sx,
                "sy": sy,
                "rx": 0.0,
                "ry": 0.0,
                "rz": 0.0,
                "area_m2": area_m2,
                "reason": ev["reason"],
                "purpose_confirmed": bool(ev.get("purpose_confirmed") or user_overridden),
            })
        elif mode == "point":
            px, py = interior_point(poly, bbox4)
            pt_item: Dict[str, Any] = {
                "id": fid,
                "name": fid,
                "x": px,
                "y": py,
                "z": round(z, 4),
                "area_m2": area_m2,
                "judged": "point",
                "reason": ev["reason"],
                "purpose_confirmed": bool(ev.get("purpose_confirmed") or user_overridden),
                "purpose_unconfirmed": purpose_unconfirmed,
            }
            if note:
                pt_item["note"] = note
                pt_item["question"] = ev.get("question")
            points.append(pt_item)
        else:
            asks.append({
                "id": fid,
                "name": fid,
                "area_m2": area_m2,
                "bbox": bbox4,
                "z": round(z, 4),
                "question": ev.get("question"),
                "options": ev.get("options") or [],
                "reason": ev.get("reason"),
                "default_fallback": "point",
            })

    ugr_points = _auto_ugr_points(surfaces, room_ring)
    room_grid = _build_room_grid(room_ring)
    vertical_surfaces = _vertical_surfaces_for(room_type, surfaces, room_ring)

    return {
        "schema_version": "1.0",
        "room_id": main.get("id"),
        "room_type": room_type,
        "surfaces": surfaces,
        "points": points,
        "asks": asks,
        "excluded": excluded,
        "ugr_points": ugr_points,
        "room_grid": room_grid,
        "vertical_surfaces": vertical_surfaces,
        "summary": {
            "surface_count": len(surfaces),
            "point_count": len(points),
            "ask_count": len(asks),
            "excluded_count": len(excluded),
            "ugr_point_count": len(ugr_points),
            "room_grid_points": (room_grid or {}).get("point_count", 0),
        },
    }
