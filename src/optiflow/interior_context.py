"""室内语境实体（门窗开口、局部吊顶/分区挂高 Z、表面反射比）与 interior.json 合并。"""
from __future__ import annotations

import copy
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from optiflow.geometry import polygon_area


def _pos_finite(val: Any) -> Optional[float]:
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num <= 0:
        return None
    return num


def _validate_unit_interval(val: Any, label: str) -> float:
    if isinstance(val, bool):
        raise ValueError(f"{label} 不能是布尔值：{val!r}")
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须是数字：{val!r}") from exc
    if not math.isfinite(num) or num < 0.0 or num > 1.0:
        raise ValueError(f"{label} 必须在 [0, 1] 区间内，实际为 {num!r}")
    return num


def point_in_polygon(
    x: float,
    y: float,
    polygon: Sequence[Sequence[float]],
    *,
    tol: float = 1e-6,
) -> bool:
    """射线法判断点是否在多边形内（含边界容差 tol）。"""
    n = len(polygon)
    if n < 3:
        return False
    pts = [(float(p[0]), float(p[1])) for p in polygon]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    if x < min(xs) - tol or x > max(xs) + tol or y < min(ys) - tol or y > max(ys) + tol:
        return False

    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        dx = x2 - x1
        dy = y2 - y1
        seg_len_sq = dx * dx + dy * dy
        if seg_len_sq <= tol * tol:
            if math.hypot(x - x1, y - y1) <= tol:
                return True
            continue
        t = ((x - x1) * dx + (y - y1) * dy) / seg_len_sq
        t = max(0.0, min(1.0, t))
        proj_x = x1 + t * dx
        proj_y = y1 + t * dy
        if math.hypot(x - proj_x, y - proj_y) <= tol:
            return True

    inside = False
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            crossing_x = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < crossing_x:
                inside = not inside
    return inside


def resolve_luminaire_z(
    lum: Dict[str, Any],
    space: Dict[str, Any],
    room_height: float,
) -> Tuple[float, Optional[str]]:
    """按优先级解析单灯挂高 Z（m）与命中的吊顶分区 ID。

    优先级：
    1. `lum["z_override"]` 为真且 `lum["z"]` > 0 → 保留灯位自带高度；
    2. `space["ceiling_zones"]` 多边形命中（多层嵌套取面积最小者）；
    3. `lum["z"]` > 0；
    4. `room_height`。
    """
    explicit_z = _pos_finite(lum.get("z"))
    if lum.get("z_override") and explicit_z is not None:
        raw_zid = lum.get("ceiling_zone_id")
        return explicit_z, (str(raw_zid) if raw_zid else None)

    zones = space.get("ceiling_zones") or []
    lx = lum.get("x")
    ly = lum.get("y")
    if zones and lx is not None and ly is not None:
        fx, fy = float(lx), float(ly)
        matches: List[Tuple[float, float, Optional[str]]] = []
        for idx, zone in enumerate(zones):
            if not isinstance(zone, dict):
                continue
            poly = zone.get("polygon") or []
            zh = _pos_finite(zone.get("height_m"))
            if len(poly) < 3 or zh is None:
                continue
            if point_in_polygon(fx, fy, poly):
                area = polygon_area([(float(p[0]), float(p[1])) for p in poly])
                zid = zone.get("id") or zone.get("name") or f"zone-{idx + 1}"
                matches.append((area, zh, str(zid)))
        if matches:
            matches.sort(key=lambda item: item[0])
            _, zh, zid = matches[0]
            return zh, zid

    if explicit_z is not None:
        return explicit_z, None
    return float(room_height), None


def extract_room_reflectances(space: Dict[str, Any]) -> Dict[str, float]:
    """抽取显式设置的房间表面反射比（未设置时不捏造默认值，返回空 dict）。"""
    out: Dict[str, float] = {}
    sr = space.get("surface_reflectances")
    if isinstance(sr, dict):
        for key in ("ceiling", "wall", "floor", "shading", "curtain", "window_no_daylight"):
            if key in sr and sr[key] is not None:
                out[key] = _validate_unit_interval(sr[key], f"surface_reflectances.{key}")

    for legacy_key, target_key in (
        ("ceil_reflect", "ceiling"),
        ("wall_reflect", "wall"),
        ("floor_reflect", "floor"),
    ):
        if target_key not in out and legacy_key in space and space[legacy_key] is not None:
            out[target_key] = _validate_unit_interval(space[legacy_key], legacy_key)
    return out


def _validate_interior_block(block: Dict[str, Any]) -> None:
    for idx, zone in enumerate(block.get("ceiling_zones") or []):
        if not isinstance(zone, dict):
            raise ValueError(f"ceiling_zones[{idx}] 必须是对象")
        if "height_m" in zone and zone["height_m"] is not None:
            if _pos_finite(zone["height_m"]) is None:
                raise ValueError(f"ceiling_zones[{idx}].height_m 必须 > 0：{zone['height_m']!r}")
        if "reflectance" in zone and zone["reflectance"] is not None:
            _validate_unit_interval(zone["reflectance"], f"ceiling_zones[{idx}].reflectance")

    sr = block.get("surface_reflectances")
    if isinstance(sr, dict):
        for key, val in sr.items():
            if val is not None:
                _validate_unit_interval(val, f"surface_reflectances.{key}")

    for legacy_key in ("ceil_reflect", "wall_reflect", "floor_reflect"):
        if legacy_key in block and block[legacy_key] is not None:
            _validate_unit_interval(block[legacy_key], legacy_key)

    for idx, op in enumerate(block.get("openings") or []):
        if not isinstance(op, dict):
            raise ValueError(f"openings[{idx}] 必须是对象")
        for k in ("transmittance", "reflectance"):
            if k in op and op[k] is not None:
                _validate_unit_interval(op[k], f"openings[{idx}].{k}")


def _apply_context_to_space(space: Dict[str, Any], ctx: Dict[str, Any]) -> None:
    _validate_interior_block(ctx)

    if ctx.get("ceil_h") is not None:
        ch = _pos_finite(ctx["ceil_h"])
        if ch is None:
            raise ValueError(f"ceil_h 必须 > 0：{ctx['ceil_h']!r}")
        space["ceil_h"] = ch

    if "openings" in ctx and ctx["openings"] is not None:
        space["openings"] = copy.deepcopy(list(ctx["openings"]))

    if "ceiling_zones" in ctx and ctx["ceiling_zones"] is not None:
        space["ceiling_zones"] = copy.deepcopy(list(ctx["ceiling_zones"]))

    sr_in = ctx.get("surface_reflectances")
    if isinstance(sr_in, dict):
        merged_sr = dict(space.get("surface_reflectances") or {})
        for k, v in sr_in.items():
            if v is not None:
                merged_sr[k] = _validate_unit_interval(v, f"surface_reflectances.{k}")
        space["surface_reflectances"] = merged_sr
        if "ceiling" in merged_sr:
            space["ceil_reflect"] = merged_sr["ceiling"]
        if "wall" in merged_sr:
            space["wall_reflect"] = merged_sr["wall"]
        if "floor" in merged_sr:
            space["floor_reflect"] = merged_sr["floor"]

    for legacy_key, target_key in (
        ("ceil_reflect", "ceiling"),
        ("wall_reflect", "wall"),
        ("floor_reflect", "floor"),
    ):
        if legacy_key in ctx and ctx[legacy_key] is not None:
            v = _validate_unit_interval(ctx[legacy_key], legacy_key)
            space[legacy_key] = v
            space.setdefault("surface_reflectances", {})[target_key] = v

    extra_furn = ctx.get("furniture")
    if isinstance(extra_furn, list) and extra_furn:
        existing = list(space.get("furniture") or [])
        seen_ids = {str(f.get("id")) for f in existing if isinstance(f, dict) and f.get("id") is not None}
        for item in extra_furn:
            if not isinstance(item, dict):
                continue
            fid = item.get("id")
            if fid is not None and str(fid) in seen_ids:
                continue
            existing.append(copy.deepcopy(item))
            if fid is not None:
                seen_ids.add(str(fid))
        space["furniture"] = existing

    room_h = _pos_finite(space.get("ceil_h")) or 2.8
    for lum in space.get("luminaires") or []:
        if not isinstance(lum, dict):
            continue
        z_val, zid = resolve_luminaire_z(lum, space, room_h)
        lum["z"] = z_val
        if zid is not None:
            lum["ceiling_zone_id"] = zid


def merge_interior_context(
    ir: Dict[str, Any],
    interior: Dict[str, Any],
    *,
    space_id: Optional[str] = None,
) -> Dict[str, Any]:
    """把 `interior.json`（门窗、分区吊顶挂高 Z、表面反射比、补充家具）安全合并进 IR 副本。"""
    if not isinstance(ir, dict):
        raise ValueError("ir 必须是 JSON 对象")
    if not isinstance(interior, dict):
        raise ValueError("interior 必须是 JSON 对象")

    out = copy.deepcopy(ir)
    spaces_map = interior.get("spaces")

    all_spaces: List[Dict[str, Any]] = []
    for storey in out.get("storeys") or []:
        for sp in storey.get("spaces") or []:
            if not str(sp.get("name") or "").startswith("家具_"):
                all_spaces.append(sp)

    if isinstance(spaces_map, dict):
        for sp in all_spaces:
            sid = str(sp.get("id") or "")
            sname = str(sp.get("name") or "")
            ctx = spaces_map.get(sid) or spaces_map.get(sname)
            if isinstance(ctx, dict):
                _apply_context_to_space(sp, ctx)
        return out

    targets = all_spaces
    if space_id is not None:
        targets = [sp for sp in all_spaces if str(sp.get("id") or "") == space_id or str(sp.get("name") or "") == space_id]
    elif all_spaces:
        targets = [all_spaces[0]]

    for sp in targets:
        _apply_context_to_space(sp, interior)
    return out


__all__ = [
    "extract_room_reflectances",
    "merge_interior_context",
    "point_in_polygon",
    "resolve_luminaire_z",
]
