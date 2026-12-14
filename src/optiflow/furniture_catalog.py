"""DIALux 家具目录元数据匹配与高度推算（纯标准库，零模型文件依赖）。

数据源：`D:\\dev\\dialux-furniture-catalog\\DIALux家具库清单_20261007.csv`（494 条实测包围盒），
通过环境变量 ``GUANGSHU_FURNITURE_CATALOG`` 或显式路径外置接入，并记录 SHA-256 指纹。
找不到 CSV 时诚实回落到纯几何启发式（``catalog_source="geometry_heuristic"``），绝不伪造目录命中。
"""
from __future__ import annotations

import csv
import hashlib
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

__all__ = [
    "CATALOG_FILENAME",
    "resolve_catalog_path",
    "load_furniture_catalog",
    "match_furniture_item",
    "plan_furniture_from_ir",
]

CATALOG_FILENAME = "DIALux家具库清单_20261007.csv"
_INDOOR_CATEGORIES = frozenset({"Moebel", "Buerozubehoer"})

# 类别 → 优先匹配的 DIALux 子目录 + 无 CSV 时的几何兜底高度（米）
_CATEGORY_SPECS: Dict[str, Dict[str, Any]] = {
    "table": {
        "subcategories": (
            "Tische",
            "Tische\\Graphis",
            "Tische\\Nomos_detailliert",
            "Tische\\Eckschreibtische",
            "Werkbaenke",
        ),
        "default_h": 0.75,
        "clamp": (0.68, 0.82),
    },
    "cabinet": {
        "subcategories": ("Schraenke", "Regale"),
        "default_h": 1.30,
        "clamp": (0.50, 2.30),
    },
    "chair": {
        "subcategories": ("Stuehle",),
        "default_h": 0.85,
        "clamp": (0.45, 1.15),
    },
    "sofa": {
        "subcategories": ("Polstermoebel",),
        "default_h": 0.73,
        "clamp": (0.55, 0.95),
    },
    "bed": {
        "subcategories": ("Betten",),
        "default_h": 0.68,
        "clamp": (0.50, 0.90),
    },
    "whiteboard": {
        "subcategories": (),
        "default_h": 1.20,
        "clamp": (0.90, 1.50),
    },
}

_CATALOG_CACHE: Dict[str, Tuple[Tuple[float, int], Dict[str, Any]]] = {}


def resolve_catalog_path(explicit: Optional[str | Path] = None) -> Optional[Path]:
    """按显式路径 → 环境变量 → 外置目录仓定位 494 条家具清单 CSV；找不到返回 None。"""
    candidates: List[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env_p = os.environ.get("GUANGSHU_FURNITURE_CATALOG", "").strip()
    if env_p:
        candidates.append(Path(env_p).expanduser())
    candidates.append(Path(r"D:\dev\dialux-furniture-catalog") / CATALOG_FILENAME)
    here = Path(__file__).resolve()
    for parent in here.parents:
        cand = parent / "dialux-furniture-catalog" / CATALOG_FILENAME
        if cand not in candidates:
            candidates.append(cand)
        if parent.name.lower() == "dev":
            break
    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def _parse_float(raw: Any) -> Optional[float]:
    try:
        val = float(raw)
        return val if val > 0 else None
    except (TypeError, ValueError):
        return None


def load_furniture_catalog(explicit: Optional[str | Path] = None) -> Dict[str, Any]:
    """加载外置家具目录 CSV（只读），缺失时不兜底假成功。"""
    if explicit is not None and str(explicit).strip():
        p = Path(explicit).expanduser()
        path = p if p.is_file() else None
    else:
        path = resolve_catalog_path()

    if path is None:
        return {
            "catalog_found": False,
            "catalog_source": "geometry_heuristic",
            "catalog_path": None,
            "catalog_sha256": None,
            "total_rows": 0,
            "indoor_parsed_rows": 0,
            "items": [],
        }

    st = path.stat()
    sig = (st.st_mtime, st.st_size)
    key = str(path.resolve())
    cached = _CATALOG_CACHE.get(key)
    if cached is not None and cached[0] == sig:
        return cached[1]

    raw_bytes = path.read_bytes()
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    lines = raw_bytes.decode("utf-8-sig", errors="replace").splitlines()
    reader = csv.DictReader(lines)
    total_rows = 0
    items: List[Dict[str, Any]] = []
    for row in reader:
        total_rows += 1
        cat = str(row.get("category") or "").strip()
        dim_src = str(row.get("dim_source") or "").strip()
        if cat not in _INDOOR_CATEGORIES or dim_src != "parsed":
            continue
        dx = _parse_float(row.get("dim_x_m"))
        dy = _parse_float(row.get("dim_y_m"))
        dz = _parse_float(row.get("dim_z_m"))
        if dx is None or dy is None or dz is None:
            continue
        items.append({
            "category": cat,
            "subcategory": str(row.get("subcategory") or "").strip(),
            "file": str(row.get("file") or "").strip(),
            "name_main": str(row.get("name_main") or "").strip(),
            "dim_x_m": dx,
            "dim_y_m": dy,
            "dim_z_m": dz,
            "long_m": max(dx, dy),
            "short_m": min(dx, dy),
        })

    payload = {
        "catalog_found": True,
        "catalog_source": "csv",
        "catalog_path": str(path),
        "catalog_sha256": sha256,
        "total_rows": total_rows,
        "indoor_parsed_rows": len(items),
        "items": items,
    }
    _CATALOG_CACHE[key] = (sig, payload)
    return payload


def _bbox_from_item(item: Dict[str, Any]) -> Tuple[float, float, float, float]:
    bbox = item.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        x0, y0, x1, y1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
    poly = item.get("polygon") or []
    if len(poly) >= 3:
        xs = [float(p[0]) for p in poly]
        ys = [float(p[1]) for p in poly]
        return (min(xs), min(ys), max(xs), max(ys))
    raise ValueError(f"家具记录缺少有效 bbox/polygon：{item.get('id')!r}")


def _infer_category(
    item: Dict[str, Any],
    long_side: float,
    short_side: float,
    exclude_reason: Optional[str] = None,
) -> str:
    hint = " ".join(
        str(item.get(k) or "")
        for k in ("kind", "name", "id", "source_layer", "source_entity")
    ).lower()
    reason = str(exclude_reason or "").lower()

    if any(w in hint for w in ("whiteboard", "白板", "board")) or "白板" in reason:
        return "whiteboard"
    if short_side <= 0.15 and long_side >= 0.80:
        return "whiteboard"
    if any(w in hint for w in ("cabinet", "shelf", "rack", "柜", "架", "schrank", "regal")) or "柜/架" in reason:
        return "cabinet"
    if any(w in hint for w in ("chair", "stool", "椅", "凳", "stuhl")):
        return "chair"
    if any(w in hint for w in ("sofa", "couch", "沙发")):
        return "sofa"
    if any(w in hint for w in ("bed", "床", "bett")):
        return "bed"

    aspect = long_side / max(short_side, 1e-3)
    area = long_side * short_side
    # 沿墙窄长储物柜/书架（常见进深 0.25~0.65m 且长宽比 >= 1.8，排除标准 1.2x0.6 等小书桌）
    if 0.22 <= short_side <= 0.56 and aspect >= 2.2:
        return "cabinet"
    if long_side <= 0.72 and short_side <= 0.72 and area <= 0.50:
        return "chair"
    return "table"


def _clamp(val: float, bounds: Tuple[float, float]) -> float:
    return max(bounds[0], min(bounds[1], val))


def match_furniture_item(
    item: Dict[str, Any],
    catalog: Dict[str, Any],
    *,
    exclude_reason: Optional[str] = None,
) -> Dict[str, Any]:
    """按类别先验 + 旋转无关包围盒最近邻，匹配家具库条目并给出合理高度。"""
    x0, y0, x1, y1 = _bbox_from_item(item)
    w = max(0.05, round(x1 - x0, 4))
    l = max(0.05, round(y1 - y0, 4))
    long_side = max(w, l)
    short_side = min(w, l)

    category = _infer_category(item, long_side, short_side, exclude_reason=exclude_reason)
    spec = _CATEGORY_SPECS.get(category, _CATEGORY_SPECS["table"])
    preferred_subs = set(spec["subcategories"])
    pool = list(catalog.get("items") or []) if category != "whiteboard" else []

    best: Optional[Dict[str, Any]] = None
    best_score = float("inf")
    if pool:
        # 若优先子类有条目，先在其内部比较，避免跨类误匹配
        sub_pool = [c for c in pool if c.get("subcategory") in preferred_subs] if preferred_subs else []
        search_pool = sub_pool or pool
        for cand in search_pool:
            d_long = abs(cand["long_m"] - long_side) / max(long_side, 0.30)
            d_short = abs(cand["short_m"] - short_side) / max(short_side, 0.30)
            penalty = 0.0 if cand.get("subcategory") in preferred_subs else 0.40
            score = d_long + d_short + penalty
            if score < best_score:
                best_score = score
                best = cand

    if best is not None:
        height_m = round(_clamp(float(best["dim_z_m"]), spec["clamp"]), 3)
        matched_file = best["file"]
        matched_name = best["name_main"]
        subcategory = best["subcategory"]
        catalog_dims = [best["dim_x_m"], best["dim_y_m"], best["dim_z_m"]]
        match_source = "csv"
        score_out: Optional[float] = round(best_score, 4)
    else:
        explicit_h = item.get("height_m")
        if category == "table" and explicit_h is not None and 0.65 <= float(explicit_h) <= 0.85:
            height_m = round(float(explicit_h), 3)
        else:
            height_m = float(spec["default_h"])
        matched_file = None
        matched_name = None
        subcategory = None
        catalog_dims = None
        match_source = "heuristic"
        score_out = None

    return {
        "id": str(item.get("id") or item.get("source_entity") or "FURN"),
        "room_id": str(item.get("room_id") or ""),
        "bbox": [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)],
        "width_m": round(w, 3),
        "length_m": round(l, 3),
        "height_m": height_m,
        "category": category,
        "subcategory": subcategory,
        "matched_file": matched_file,
        "matched_name": matched_name,
        "catalog_dims_m": catalog_dims,
        "match_score": score_out,
        "match_source": match_source,
        "skip_calc_surface": category in ("cabinet", "whiteboard"),
    }


def _collect_ir_furniture(ir: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]]]:
    from .plan_summary import _is_furniture_space, _main_room

    spaces: List[Dict[str, Any]] = [
        sp
        for st in (ir.get("storeys") or [])
        for sp in (st.get("spaces") or [])
        if isinstance(sp, dict)
    ]
    main = _main_room(ir)
    main_id = str(main.get("id") or "")
    if not main_id:
        real_rooms = [sp for sp in spaces if not _is_furniture_space(sp)]
        if real_rooms:
            main_id = str(real_rooms[0].get("id") or "")

    seen: set[str] = set()
    raw_items: List[Dict[str, Any]] = []
    for sp in spaces:
        if _is_furniture_space(sp):
            continue
        for furn in sp.get("furniture") or []:
            if not isinstance(furn, dict):
                continue
            fid = str(furn.get("id") or furn.get("source_entity") or "")
            if not fid or fid in seen:
                continue
            seen.add(fid)
            rec = dict(furn)
            if not rec.get("room_id"):
                rec["room_id"] = str(sp.get("id") or main_id)
            raw_items.append(rec)

    # 兼容仅存了 `家具_*` 伪空间的旧 IR
    for sp in spaces:
        name = str(sp.get("name") or "")
        if not name.startswith("家具_"):
            continue
        fid = str(sp.get("id") or name.removeprefix("家具_"))
        if not fid or fid in seen:
            continue
        poly = sp.get("polygon") or []
        if len(poly) < 3:
            continue
        seen.add(fid)
        raw_items.append({
            "id": fid,
            "room_id": main_id,
            "polygon": poly,
            "name": name,
        })

    return main_id, spaces, raw_items


def plan_furniture_from_ir(
    ir: Dict[str, Any],
    *,
    catalog_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """根据 IR 家具几何与外置 DIALux 家具库清单生成类别/高度装填方案。"""
    from .plan_summary import _scoped_excludes, linearc_short

    catalog = load_furniture_catalog(catalog_path)
    main_id, spaces, raw_items = _collect_ir_furniture(ir)
    excl_set, non_desk = _scoped_excludes(spaces)

    matched: List[Dict[str, Any]] = []
    by_cat: Dict[str, int] = {}
    for raw in raw_items:
        short = linearc_short(raw.get("id") or raw.get("name"))
        reason: Optional[str] = None
        if short in non_desk:
            reason = non_desk[short]
        elif short in excl_set:
            reason = "柜/架（非桌面）"
        rec = match_furniture_item(raw, catalog, exclude_reason=reason)
        if not rec["room_id"]:
            rec["room_id"] = main_id
        matched.append(rec)
        cat = rec["category"]
        by_cat[cat] = by_cat.get(cat, 0) + 1

    return {
        "ok": True,
        "room_id": main_id,
        "count": len(matched),
        "by_category": by_cat,
        "catalog_found": catalog["catalog_found"],
        "catalog_source": catalog["catalog_source"],
        "catalog_path": catalog["catalog_path"],
        "catalog_sha256": catalog["catalog_sha256"],
        "catalog_total_rows": catalog["total_rows"],
        "catalog_parsed_rows": catalog["indoor_parsed_rows"],
        "items": matched,
    }
