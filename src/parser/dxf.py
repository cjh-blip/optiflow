"""DWG/DXF 解析器：抽取房间多边形与灯具块，输出 IR dict。

设计原则 (见 spec/ir-schema.md)：
- 不把整个 DXF 喂给模型，只抽结构化实体。
- 单位统一换算为米；坐标做仿射对齐 (由 caller 提供 transform)。
- 图层/实体类型过滤规则可配置。
"""
from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field, asdict, replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import ezdxf

logger = logging.getLogger(__name__)

Point = Tuple[float, ...]

# 闭合容差：米制（convert_to_meters 后），1mm
CLOSE_TOLERANCE_METERS = 1e-3

#: 退化噪声环阈值（m²）：小于此面积的环直接丢弃
MIN_AREA_M2 = 0.05
#: 房间/家具分界（m²）：面积 ≤ 此值 → 家具，> 此值 → 房间
FURNITURE_AREA_M2 = 20.0
#: 墙弧半径下限（米）：LINE+ARC 拼出的环上最大弧半径 ≥ 此值才按「墙弧」升格为房间。
#: 实测分离度很宽：半圆房 r=2.0 m、圆房 r=2.5 m，家具弧（圆桌）都在 1.5 m 以下。
WALL_ARC_RADIUS_M = 1.5
#: 升格通道的面积下限（m²）：只挡退化小环，不参与房间/家具分界
#: （分界仍由 FURNITURE_AREA_M2 负责）。
ARC_RING_MIN_AREA_M2 = 2.0
#: 「墙线环」（关掉 T 形分割拼出的房间轮廓）在 Room.layer 上的标记
WALL_RING_LAYER = "WALL-RING"
#: 「面环」（平面图面遍历得到的、被内部线分隔出来的最小区域）在 Room.layer 上的标记
FACE_RING_LAYER = "FACE-RING"

#: 量级兜底时，替换后的图纸整体跨度必须落在这个带内（米）。
#: 下限 2 m：再小就不是一间房的平面图了。上限 500 m：再大就不是室内图了。
PLAN_SPAN_M_RANGE = (2.0, 500.0)
#: 量级只往大一档试：真实故障形态是「header 报大了」（mm 实际按 cm 画），
#: 报小的情形环会大 100 倍、房间照样能读出，不会走到兜底。
_NEXT_SCALE = {"mm": "cm", "cm": "m"}

_UNIT_MAP = {"mm": 0.001, "cm": 0.01, "m": 1.0, "inch": 0.0254}


def _sample_arc_bulge(p1: Point, p2: Point, bulge: float,
                      chord_height_mm: float = 0.5) -> List[Point]:
    """把 LWPOLYLINE 一段 bulge 弧采样成折线点（不含两端点）。

    bulge b = tan(θ/4)，θ 为该段圆心角（正 = 逆时针）。已知弦长 c 与方向，圆心落在
    弦中垂线上、偏移 (c/2)/tan(θ/2)；采样密度按弦高误差控制，与 ARC 分支同一口径。
    """
    x1, y1 = float(p1[0]), float(p1[1])
    x2, y2 = float(p2[0]), float(p2[1])
    b = float(bulge)
    dx, dy = x2 - x1, y2 - y1
    c = math.hypot(dx, dy)
    if c <= 0.0 or abs(b) <= 1e-12:
        return []
    theta = 4.0 * math.atan(b)
    mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    nx, ny = -dy / c, dx / c
    d = (c / 2.0) / math.tan(theta / 2.0)
    cx, cy = mx + nx * d, my + ny * d
    r = math.hypot(x1 - cx, y1 - cy)
    if r <= 0.0:
        return []
    ch = max(float(chord_height_mm), 1e-6)
    alpha = 2.0 * math.acos(max(-1.0, min(1.0, 1.0 - ch / r)))
    steps = max(1, int(math.ceil(abs(theta) / alpha))) if alpha > 0 else 1
    start = math.atan2(y1 - cy, x1 - cx)
    step = theta / steps
    return [(cx + r * math.cos(start + i * step), cy + r * math.sin(start + i * step))
            for i in range(1, steps)]


def _polyline_points(entity, dxf_type: str) -> List[Point]:
    """取多段线顶点；LWPOLYLINE 的 bulge 弧段在这里展开成折线。

    无 bulge 时行为与 `get_points("xy")` 完全一致（逐点相同），所以既有图纸的结果不变。
    """
    if dxf_type != "LWPOLYLINE":
        return [tuple(p)[:2] for p in entity.get_points("xy")]
    raw = list(entity.get_points("xyseb"))
    if not any(len(seg) > 4 and abs(float(seg[4])) > 1e-12 for seg in raw):
        return [(float(seg[0]), float(seg[1])) for seg in raw]
    closed = bool(getattr(entity, "closed", False))
    n = len(raw)
    out: List[Point] = []
    for i, seg in enumerate(raw):
        x, y = float(seg[0]), float(seg[1])
        out.append((x, y))
        bulge = float(seg[4]) if len(seg) > 4 else 0.0
        if abs(bulge) <= 1e-12:
            continue
        if i + 1 >= n and not closed:
            continue
        nxt = raw[(i + 1) % n]
        out.extend(_sample_arc_bulge((x, y), (float(nxt[0]), float(nxt[1])), bulge))
    return out


def _sample_circle(cx: float, cy: float, r: float,
                   chord_height_mm: float = 0.5) -> List[Point]:
    """把 CIRCLE 实体采样成闭合折线（按弦高误差控制密度）。

    分支 A 原先只认 LWPOLYLINE/POLYLINE，CAD 里直接用 CIRCLE 画圆墙的图纸
    两个分支都不收，rooms 记 0——评委「圆形含家具图纸识别为零」的成因之一。
    """
    ch = max(float(chord_height_mm), 1e-6)
    ratio = 1.0 - ch / r
    alpha = 2.0 * math.acos(max(-1.0, min(1.0, ratio)))
    steps = max(4, int(math.ceil(2.0 * math.pi / alpha)))
    return [(cx + r * math.cos(2.0 * math.pi * i / steps),
             cy + r * math.sin(2.0 * math.pi * i / steps))
            for i in range(steps)]




def _entity_closed(entity) -> bool:
    """LWPOLYLINE.closed / POLYLINE.is_closed：实体自己是否声明了首尾相连。"""
    value = getattr(entity, "closed", None)
    if isinstance(value, bool):
        return value
    value = getattr(entity, "is_closed", None)
    return bool(value() if callable(value) else value)
def convert_to_meters(value: float, units: str) -> float:
    if units not in _UNIT_MAP:
        raise ValueError(f"未知单位: {units}")
    return value * _UNIT_MAP[units]


def _meters_to_units(value_m: float, units: str) -> float:
    if units not in _UNIT_MAP:
        raise ValueError(f"未知单位: {units}")
    return value_m / _UNIT_MAP[units]


def header_insunits_to_units(code: Optional[int]) -> Optional[str]:
    """1 → inch, 4 → mm, 5 → cm, 6 → m；其他 → None。"""
    if code is None:
        return None
    mapping = {1: "inch", 4: "mm", 5: "cm", 6: "m"}
    return mapping.get(int(code))


#: 缺省净高（米）。2026-12-08 用户定：缺层高按 **4 m** 假设——但必须显式写在产物里
#: （`_meta.ceil_h_source`），不许变成看不见的 2.8。与壳侧 `core.DEFAULT_CEIL_H = 4.0` 统一；
#: 此前这里是 2.8，与壳侧 4.0 不一致，是第二个「藏在默认值里的假设」。
DEFAULT_CEIL_H = 4.0


class _CeilDefault(float):
    """缺省净高的哨兵：值就是 4.0，但能区分「调用方显式给了 4.0」与「没给、吃了缺省」。

    为什么需要它：`_meta.ceil_h_source` 要如实交代来源，而 dataclass 构造完之后光看值分不出
    这两种情况。它只是个 float 子类——比较、`json.dumps`、`asdict` 全是 4.0 的语义。
    """


@dataclass
class ParseConfig:
    """解析规则。"""

    # 房间轮廓来源：这些图层上的 LWPOLYLINE/POLYLINE 视为房间（分支 A）
    room_layers: List[str] = field(default_factory=lambda: ["ROOM", "SPACE", "房间", "0"])
    # 房间分解轮廓（LINE/ARC）所在图层（分支 B）
    room_edge_layers: List[str] = field(default_factory=lambda: ["0"])
    # 灯具块名 (INSERT 的 block 名) 视为灯具
    luminaire_blocks: List[str] = field(default_factory=lambda: ["LED", "LAMP", "灯具"])
    # 若指定，则按 [r_min, r_max]（绘图单位）匹配 CIRCLE 为灯具
    luminaire_circle_radius_range: Optional[Tuple[float, float]] = None
    # 若指定，则按 ((w_min, h_min), (w_max, h_max)) 绘图单位 mm 匹配闭合矩形环为灯具
    # 典型 LED 面板灯：155×30 mm（绘图单位）→ 默认 ((120, 15), (200, 50))
    luminaire_rect_wh_range_mm: Optional[Tuple[Tuple[float, float], Tuple[float, float]]] = None
    # 单位：dxf 中的单位，"mm" / "cm" / "m" / "inch"
    units: str = "mm"
    # 若 DXF header $INSUNITS 存在，则优先使用
    units_from_header: bool = True
    # LINE+ARC 拼接的端点吸附容差（绘图单位，一般 0.5mm）
    join_tolerance_mm: float = 0.5
    # 环收尾自动闭合容差（绘图单位）；超 join_tolerance 但 < auto_close 则补首点并告警
    auto_close_tolerance_mm: float = 1.0
    # 额外跑一轮「墙线环」搜索（关掉 T 形分割）：贴墙家具的端点不再把墙线切断，
    # 于是环搜索拼出的是真实墙围轮廓，用来盖掉「柜子轮廓混进房间环」的锯齿
    # （见 extract_rooms 的墙线环 pass 与 spec 的 MVP2 遗留项）。
    wall_ring_pass: bool = True
    # 房间环后处理：剔除面积 < notch_max_area_m2 的凹槽/凸台 + 合并共线断点。
    # 兜底用（墙线环 pass 拼不出候选时仍能去锯齿）；家具环不做任何平滑。
    smooth_room_rings: bool = True
    # 凹槽/凸台面积上限（m²），与 validator 规则 2 的下限 0.5 m² 一致
    notch_max_area_m2: float = 0.5
    # 缺省净高（米）：没给层高时按 4 m 假设写进 IR，同时在 `_meta.ceil_h_source` 标
    # 「这是假设」还是「调用方给的」。2026-12-08 用户定：缺层高按 4 m——但**必须显式**。
    # 值是 `_CeilDefault` 哨兵，用来区分「显式传入 4.0」与「没传、吃了缺省」。
    default_ceil_h: Optional[float] = _CeilDefault(DEFAULT_CEIL_H)
    # 会议桌默认桌面高度（米）；逐件覆盖能力留给后续家具选型阶段
    furniture_height_m: float = 0.75
    # 坐标变换：先缩放(单位→米)再平移该偏移（米制 world 原点对齐）
    origin: Point = (0.0, 0.0)

    # ---------- 序列化 ----------
    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        # tuple → list（JSON 友好）
        if d.get("origin") is not None:
            d["origin"] = list(d["origin"])
        if d.get("luminaire_circle_radius_range") is not None:
            d["luminaire_circle_radius_range"] = list(d["luminaire_circle_radius_range"])
        if d.get("luminaire_rect_wh_range_mm") is not None:
            r = d["luminaire_rect_wh_range_mm"]
            d["luminaire_rect_wh_range_mm"] = [list(r[0]), list(r[1])]
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ParseConfig":
        d = dict(d)
        if "luminaire_circle_radius_range" in d and d["luminaire_circle_radius_range"] is not None:
            r = d["luminaire_circle_radius_range"]
            if isinstance(r, (list, tuple)) and len(r) == 2:
                d["luminaire_circle_radius_range"] = (float(r[0]), float(r[1]))
        if "luminaire_rect_wh_range_mm" in d and d["luminaire_rect_wh_range_mm"] is not None:
            r = d["luminaire_rect_wh_range_mm"]
            if (isinstance(r, (list, tuple)) and len(r) == 2
                    and isinstance(r[0], (list, tuple)) and len(r[0]) == 2
                    and isinstance(r[1], (list, tuple)) and len(r[1]) == 2):
                d["luminaire_rect_wh_range_mm"] = (
                    (float(r[0][0]), float(r[0][1])),
                    (float(r[1][0]), float(r[1][1])),
                )
        if "origin" in d and d["origin"] is not None:
            o = d["origin"]
            if isinstance(o, (list, tuple)) and len(o) >= 2:
                d["origin"] = (float(o[0]), float(o[1]))
        return cls(**d)

    def to_json(self, path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def from_json(cls, path) -> "ParseConfig":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


@dataclass
class Room:
    id: str
    name: str
    polygon: List[Point]
    layer: str
    # 源实体自己声明了闭合（LWPOLYLINE close=True / 环搜索结果），多边形不必重复首点
    closed: bool = False
    #: 该环来自「图纸自己画成闭合的 LWPOLYLINE/POLYLINE」（分支 A 的源实体闭合声明）。
    #: 闭合轮廓是图纸对「这一片是区域」的显式声明，面积不到 FURNITURE_AREA_M2 时
    #: 不该被面积阈值降级成家具（见 ARC_RING_MIN_AREA_M2 与 _is_room）。
    closed_outline: bool = False
    #: 环上最大圆弧半径（米；无弧 = 0.0）。LINE+ARC 分支与 CIRCLE 围墙会填，
    #: 房间/家具分界要用它（见 WALL_ARC_RADIUS_M）。
    max_arc_radius: float = 0.0

    def is_closed(self, tol: float = CLOSE_TOLERANCE_METERS) -> bool:
        if self.closed:
            return True
        if len(self.polygon) < 3:
            return False
        a = self.polygon[0][:2]
        b = self.polygon[-1][:2]
        return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5 < tol


@dataclass
class Luminaire:
    symbol: str
    x: float
    y: float
    z: float = 0.0
    kind: str = "unknown"
    attrs: dict = field(default_factory=dict)


# 长宽比阈值：>= 该值判为线性灯具（灯带/线槽灯），否则判为面板灯。
# 3.0 的依据：实测图纸的线性灯具是 1555×300 mm（5.18:1），常见面板灯 600×600（1:1）
# 与 1200×300（4:1）—— 4:1 的 1200×300 在 DIALux 目录里也算线性灯具，故阈值取 3。
LINEAR_ASPECT_MIN = 3.0


def classify_rect_luminaire(w_mm: float, h_mm: float) -> str:
    """按长宽比把矩形灯具分成 linear（线性灯具/灯带）或 area（面板灯）。

    单位无关，只看比值；任一边 <= 0 时返回 "unknown"。
    """
    if w_mm <= 0 or h_mm <= 0:
        return "unknown"
    long_side, short_side = max(w_mm, h_mm), min(w_mm, h_mm)
    return "linear" if long_side / short_side >= LINEAR_ASPECT_MIN else "area"


def _entity_layer(entity) -> str:
    return (entity.dxf.layer or "").upper()


def _header_unit(doc) -> Optional[str]:
    """header $INSUNITS 声明的单位；缺失或无法识别时返回 None。"""
    try:
        raw = doc.header.get("$INSUNITS")
    except Exception:  # noqa: BLE001 - 读 header 失败按「没声明」处理
        return None
    return header_insunits_to_units(raw)


def _units_provenance(doc, cfg: ParseConfig) -> Tuple[str, str]:
    """返回 (实际使用的绘图单位, 出处)。

    出处三值：
    - ``config``          —— 配置钉死（units_from_header=False）
    - ``header``          —— header 有声明，按声明
    - ``config_fallback`` —— header 没声明/不认识，退回 cfg.units（并告警）

    量纲兜底的第四值 ``geometry_fallback`` 由 parse_dxf 在主解析读出 0 房间后追加。
    """
    if cfg.units_from_header:
        mapped = _header_unit(doc)
        if mapped is not None:
            return mapped, "header"
        raw = None
        try:
            raw = doc.header.get("$INSUNITS")
        except Exception:  # noqa: BLE001
            raw = None
        logger.warning(
            "header $INSUNITS missing or unknown (%s); using cfg.units=%s (建议用 --config 指定)",
            raw, cfg.units,
        )
        return cfg.units, "config_fallback"
    return cfg.units, "config"


def _doc_units(doc, cfg: ParseConfig) -> str:
    """根据 header $INSUNITS 与 cfg.units 决定最终 DXF 绘图单位（"mm"/"cm"/"m"/"inch"）。

    注意：真实 DXF 的 $INSUNITS 不一定代表实际绘图单位。若用户通过 --config 指定 units，
    我们强制信任 cfg.units（cfg.units_from_header=False 即完全由 cfg 决定）。

    header 声明与几何量级矛盾的情形（header 说 mm、实际按 cm 画的图）不在这里纠正：
    本函数只定「按什么读」，读不出房间之后由 ``_fallback_units`` 换量级重试。
    """
    return _units_provenance(doc, cfg)[0]


def _model_span_units(doc) -> Optional[float]:
    """modelspace 几何的整体跨度（DXF 原始单位）。无几何时返回 None。"""
    try:
        from ezdxf import bbox as _ezbbox

        ext = _ezbbox.extents(doc.modelspace(), fast=True)
    except Exception:  # noqa: BLE001 - 量尺失败不许影响主链
        return None
    if not ext.has_data:
        return None
    span = max(abs(ext.size.x), abs(ext.size.y))
    return span if span > 0 else None


def _fallback_units(doc, header_unit: Optional[str],
                    stats: Optional[Dict[str, Any]] = None) -> Tuple[Optional[str], Dict[str, Any]]:
    """header 量级把图读小了的时候，给出大一档的量级。返回 (单位, 取证信息)，None = 不兜底。

    三道门都过才兜底，也是为了让只按 header 读也不会错的图不被碰到：
    1. 只往大一档试（mm→cm、cm→m）；
    2. 主解析必须是「大量环被当成退化噪声丢掉」或「最大环不到 1 m²」
       —— 一张真的用 mm 画的小图（卫生间 1.5×1.2 m）不会满足这条；
    3. 换上去以后整体跨度要落在 2~500 m。
    """
    info: Dict[str, Any] = {"header_unit": header_unit, "fallback_unit": None,
                            "span_units": None, "span_m": None, "reason": ""}
    up = _NEXT_SCALE.get(header_unit or "")
    if up is None:
        info["reason"] = f"header {header_unit} 没有更大一档可试"
        return None, info

    stats = stats or {}
    seen = int(stats.get("rings_seen") or 0)
    degen = int(stats.get("rings_degenerate") or 0)
    largest = float(stats.get("largest_ring_m2") or 0.0)
    degen_ratio = (degen / seen) if seen else 0.0
    info.update({"rings_seen": seen, "rings_degenerate": degen,
                 "largest_ring_m2": round(largest, 4)})
    if not seen or not (degen_ratio >= 0.5 or largest < 1.0):
        info["reason"] = (f"环尺度不像被读小了（候选 {seen} 个、退化丢弃 {degen} 个、"
                          f"最大环 {largest:.2f} m²），不试更大一档")
        return None, info

    span = _model_span_units(doc)
    if span is not None:
        span_m = span * _UNIT_MAP[up]
        info.update({"span_units": round(span, 3), "span_m": round(span_m, 3)})
        lo, hi = PLAN_SPAN_M_RANGE
        if not (lo <= span_m <= hi):
            info["reason"] = f"按 {up} 算整体跨度 {span_m:.2f} m，不在 {lo:g}~{hi:g} m 带内"
            return None, info

    info["fallback_unit"] = up
    info["reason"] = (f"header {header_unit}：{seen} 个环里 {degen} 个被当退化噪声丢掉、"
                      f"最大环 {largest:.2f} m²；按 {up} 算更符合平面图量级")
    return up, info


def extract_rooms(doc: ezdxf.document.Drawing, cfg: ParseConfig) -> List[Room]:
    """抽取房间多边形：分支 A（LWPOLYLINE/POLYLINE）+ 分支 B（LINE+ARC 首尾链拼接）
    + 分支 B2（墙线环 pass，仅当 cfg.wall_ring_pass），合并去重。"""
    # 懒加载：避免 import 副作用
    from ._chain import (  # type: ignore  # _chain 在 T2b 提供
        extract_rings_from_line_arc, dedup_rooms,
    )

    rooms: List[Room] = []
    room_layers = {layer.upper() for layer in cfg.room_layers}
    units = _doc_units(doc, cfg)
    def to_m(v):
        return convert_to_meters(v, units)

    # 分支 A：LWPOLYLINE / POLYLINE / CIRCLE（圆墙在 CAD 里常直接画成 CIRCLE 实体）
    for entity in doc.modelspace():
        dxf_type = entity.dxftype()
        if dxf_type not in ("LWPOLYLINE", "POLYLINE", "CIRCLE"):
            continue
        if _entity_layer(entity) not in room_layers:
            continue
        try:
            if dxf_type == "CIRCLE":
                center = entity.dxf.center
                radius = float(entity.dxf.radius)
                if radius <= 0:
                    continue
                points = _sample_circle(float(center[0]), float(center[1]), radius)
            else:
                points = _polyline_points(entity, dxf_type)
        except Exception as e:  # noqa
            logger.debug("取多段线顶点失败 layer=%s handle=%s: %s",
                         _entity_layer(entity), entity.dxf.handle, e)
            continue
        if len(points) < 3:
            continue
        polygon = [
            [float(to_m(x) - cfg.origin[0]), float(to_m(y) - cfg.origin[1])]
            for x, y in points
        ]
        rid = entity.dxf.handle or f"LW{id(entity):x}"
        # CIRCLE 围墙没有弧半径管道（几何本身就是圆）：直接把半径当作墙弧半径，
        # 让它能走「墙弧升格」通道；小圆（圆桌 r<1.5m）不会升格。
        circle_r = to_m(float(entity.dxf.radius)) if dxf_type == "CIRCLE" else 0.0
        rooms.append(Room(id=rid, name=rid, polygon=polygon, layer=_entity_layer(entity),
                          closed=_entity_closed(entity),
                          closed_outline=_entity_closed(entity),
                          max_arc_radius=circle_r))

    # 分支 B：LINE + ARC → 首尾链拼接环（提取后 convert_to_meters 同样处理）
    edge_layers = {layer.upper() for layer in cfg.room_edge_layers}

    def _to_m_poly(poly_units):
        return [
            [float(to_m(x) - cfg.origin[0]), float(to_m(y) - cfg.origin[1])]
            for (x, y) in poly_units
        ]

    polygons_b = extract_rings_from_line_arc(
        doc=doc,
        edge_layers=edge_layers,
        join_tolerance_mm=cfg.join_tolerance_mm,
        auto_close_tolerance_mm=cfg.auto_close_tolerance_mm,
    )
    for idx, (poly_mm, handles_note, max_arc_r) in enumerate(polygons_b):
        rid = f"LINEARC_{idx:03d}_{handles_note or ''}"
        rooms.append(Room(id=rid, name=rid, polygon=_to_m_poly(poly_mm),
                          layer="LINE+ARC", closed=True,
                          max_arc_radius=to_m(max_arc_r)))

    # 分支 B2（墙线环 pass）：关掉 T 形分割再拼一轮。
    # 贴墙家具的端点不再把墙线切断 → 环搜索无法在共享端点处拐进柜子轮廓，
    # 拼出的是真实墙围轮廓（房间候选）。
    # 只收「房间量级」的环（面积 > FURNITURE_AREA_M2）：家具环由分支 B 负责，
    # 这一轮的小环是家具的粗合并版本（相邻两个柜子会连成一个大框），收进来只会污染家具表。
    if cfg.wall_ring_pass:
        from ._chain import polygon_area as _poly_area  # 懒加载，与上面同一模块

        polygons_w = extract_rings_from_line_arc(
            doc=doc,
            edge_layers=edge_layers,
            join_tolerance_mm=cfg.join_tolerance_mm,
            auto_close_tolerance_mm=cfg.auto_close_tolerance_mm,
            split_at_t_junctions=False,
        )
        n_wall_kept = 0
        for idx, (poly_mm, handles_note, max_arc_r) in enumerate(polygons_w):
            poly_m = _to_m_poly(poly_mm)
            if _poly_area(poly_m) <= FURNITURE_AREA_M2:
                continue
            rid = f"WALLRING_{idx:03d}_{handles_note or ''}"
            rooms.append(Room(id=rid, name=rid, polygon=poly_m,
                              layer=WALL_RING_LAYER, closed=True,
                              max_arc_radius=to_m(max_arc_r)))
            n_wall_kept += 1
        logger.info("墙线环 pass：分支 B %d 环；分支 B2 %d 环 → 收房间候选 %d 个",
                    len(polygons_b), len(polygons_w), n_wall_kept)

    # 分支 B3（面 pass）：平面图的**面**——被内部线分隔出来的每个最小区域。
    #
    # 为什么加这一路：分支 B 的 DFS 只返回它第一次撞上的闭合路径。一块区域被内部线
    # 劈开时（208 那张 2.8×2.8 十字桌面被两条中线分成 4 块、相邻矩形桌被一条分隔线
    # 分成两半），DFS 会绕外圈走一整圈再沿内线走回来：面积正负抵消成 0，整块消失；
    # 或者面积等于两块之和，多出一块盖住空气的面（实测 2.79 m² 併合环、3.66 m² 跑到
    # 房间外的怪环）。面遍历按夹角顺序走，每个有界面只走一次，两个毛病都没有。
    #
    # 只收家具量级（≤ FURNITURE_AREA_M2）：房间量级的面会把一间房按内墙拆成好几块，
    # 那是房间该处理的事，不在这里掺和。
    from ._chain import extract_faces_from_line_arc, polygon_area as _face_area

    n_face_kept = 0
    for idx, (poly_mm, handles_note, max_arc_r) in enumerate(
            extract_faces_from_line_arc(doc=doc, edge_layers=edge_layers,
                                        join_tolerance_mm=cfg.join_tolerance_mm)):
        poly_m = _to_m_poly(poly_mm)
        fa = _face_area(poly_m)
        if not (MIN_AREA_M2 <= fa <= FURNITURE_AREA_M2):
            continue
        rid = f"FACERING_{idx:03d}_{handles_note or ''}"
        rooms.append(Room(id=rid, name=rid, polygon=poly_m, layer=FACE_RING_LAYER,
                          closed=True, max_arc_radius=to_m(max_arc_r)))
        n_face_kept += 1
    logger.info("面 pass：收面环候选 %d 个（家具量级 %.2f~%.2f m²）",
                n_face_kept, MIN_AREA_M2, FURNITURE_AREA_M2)

    # 去重 + 可选 auto_close
    rooms = dedup_rooms(rooms, rel_tol_centroid=1e-3, rel_tol_area=5e-2,
                        prefer_layers={WALL_RING_LAYER})
    auto_close_tol_m = (cfg.auto_close_tolerance_mm or 1.0) * 1e-3
    for r in rooms:
        if not r.is_closed() and len(r.polygon) >= 3:
            a = r.polygon[0][:2]
            b = r.polygon[-1][:2]
            gap = ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5
            if gap <= auto_close_tol_m:
                logger.warning("房间 %s 自动补闭合（gap=%.2f mm）", r.id, gap * 1000.0)
                r.polygon.append([r.polygon[0][0], r.polygon[0][1]])
    return rooms


def extract_luminaires(doc: ezdxf.document.Drawing, cfg: ParseConfig) -> List[Luminaire]:
    """从 INSERT + CIRCLE 抽取灯具（米制）。"""
    lumis: List[Luminaire] = []
    blocks = {b.upper() for b in cfg.luminaire_blocks}
    units = _doc_units(doc, cfg)
    def to_m(v):
        return convert_to_meters(v, units)

    for insert in doc.modelspace().query("INSERT"):
        block_name = (insert.dxf.name or "").upper()
        if not any(block_name.startswith(b) for b in blocks):
            continue
        try:
            x, y, z = insert.dxf.insert
        except Exception:
            p = insert.dxf.insert
            x, y, z = p[0], p[1], 0.0
        lumis.append(Luminaire(
            symbol=insert.dxf.name or block_name,
            x=to_m(x) - cfg.origin[0], y=to_m(y) - cfg.origin[1], z=to_m(z),
            # INSERT 是命名块引用，块名不携带几何 → 无法判定 point/linear/area。
            # 显式写 unknown 表示「解析器确实判不了」，不是漏填；按块名建映射表是 MVP3 选型的事。
            kind="unknown",
            attrs=dict(getattr(insert, "attribs", None) or {}),
        ))

    if cfg.luminaire_circle_radius_range is not None:
        r_min, r_max = cfg.luminaire_circle_radius_range
        seq = 0
        # 与 RECT 分支一致：过滤阈值按 DXF 原始单位比较（cfg 里配的就是原始单位），
        # 但对外暴露的尺寸必须换成真 mm，否则下游选型会拿到差 10 倍的直径。
        circle_doc_units = _doc_units(doc, cfg)
        for entity in doc.modelspace().query("CIRCLE"):
            try:
                r = float(entity.dxf.radius)
            except Exception:
                continue
            if not (r_min <= r <= r_max):
                continue
            center = entity.dxf.center
            symbol = f"CIRCLE-r{r:.1f}-{seq}"
            seq += 1
            R_mm = convert_to_meters(r, circle_doc_units) * 1000.0
            lumis.append(Luminaire(
                symbol=symbol,
                x=to_m(center.x) - cfg.origin[0], y=to_m(center.y) - cfg.origin[1],
                z=to_m(getattr(center, "z", 0.0) or 0.0),
                kind="point",
                attrs={
                    # radius_mm 是换算后的真毫米；radius_raw 保留 DXF 原始单位值，
                    # 供复核过滤阈值用（symbol 里的 r 数字也是原始单位，勿混用）。
                    "radius_mm": R_mm,
                    "radius_raw": r,
                    "raw_units": circle_doc_units,
                    "layer": entity.dxf.layer or "0",
                },
            ))

    # 分支 3：LINE 组成的闭合矩形环（尺寸 ∈ luminaire_rect_wh_range_mm）→ 灯具
    if cfg.luminaire_rect_wh_range_mm is not None:
        # 注意：与 luminaire_circle_radius_range 保持一致 —— 阈值按「DXF 原始绘图单位」比较。
        # 配置字段名带 _mm 只是语义暗示（真实图若以 cm 写进 $INSUNITS 或 units=cm，实际仍按原始数值比）。
        # 例如：灯具图 units=cm，RECT 环原始 W×H=155.5×30（绘图单位），配 [[120,15],[200,50]] 即命中。
        (w_min, h_min), (w_max, h_max) = cfg.luminaire_rect_wh_range_mm
        try:
            from ._chain import extract_rings_from_line_arc
            lum_layers = set(layer.upper() for layer in cfg.room_edge_layers)
            lum_layers |= {"0", "LAMP", "LIGHT", "灯具"}
            rings = extract_rings_from_line_arc(
                doc, edge_layers=lum_layers,
                join_tolerance_mm=cfg.join_tolerance_mm,
                auto_close_tolerance_mm=cfg.auto_close_tolerance_mm,
            )
        except Exception as exc:  # noqa
            logger.warning("矩形灯具环抽取失败，跳过：%s", exc)
            rings = []
        rect_seq = 0
        for poly, handles_note, _arc_r in rings:
            xs = [p[0] for p in poly]
            ys = [p[1] for p in poly]
            xmin, xmax = min(xs), max(xs)
            ymin, ymax = min(ys), max(ys)
            W = xmax - xmin
            H = ymax - ymin
            if W <= 0 or H <= 0:
                continue
            # 允许 (W,H) 或 (H,W) 命中
            ok = (w_min <= W <= w_max and h_min <= H <= h_max) \
                 or (w_min <= H <= w_max and h_min <= W <= h_max)
            if not ok:
                continue
            # 面积差判定：bbox vs 实际多边形（允许 10%）
            bbox_area = W * H
            from ._chain import polygon_area as _pa
            real_area = _pa([(p[0], p[1]) for p in poly])
            if bbox_area > 0 and abs(real_area - bbox_area) / bbox_area > 0.1:
                continue
            cx = (xmin + xmax) * 0.5
            cy = (ymin + ymax) * 0.5
            # symbol 展示用 mm：假定 W/H 是文档名义 mm（raw 值若为 cm，则此处会被转换展示为 mm）
            doc_units_for_display = _doc_units(doc, cfg)
            W_mm = convert_to_meters(W, doc_units_for_display) * 1000.0
            H_mm = convert_to_meters(H, doc_units_for_display) * 1000.0
            symbol = f"RECT-{W_mm:.1f}x{H_mm:.1f}-{rect_seq}"
            rect_seq += 1
            lumis.append(Luminaire(
                symbol=symbol,
                x=to_m(cx) - cfg.origin[0],
                y=to_m(cy) - cfg.origin[1],
                z=0.0,
                kind=classify_rect_luminaire(W_mm, H_mm),
                attrs={
                    "rect_w_mm": W_mm, "rect_h_mm": H_mm,
                    "ring_handles": handles_note,
                    "layer": "RECT-RING",
                },
            ))
        if rect_seq:
            logger.info(
                "LINE-矩形灯具环匹配：%d 个（DXF 原始单位：W∈[%.2f,%.2f] H∈[%.2f,%.2f]）",
                rect_seq, w_min, w_max, h_min, h_max,
            )

    # 按 (x, y) 1mm 精度去重（CAD 图层常重复绘制同位置灯具）
    DEDUP_TOL_MM = 1.0
    seen: Dict[Tuple[int, int], int] = {}
    dedup: List[Luminaire] = []
    dropped: List[str] = []
    tol = DEDUP_TOL_MM / 1000.0
    for lum in lumis:
        key = (round(lum.x / tol), round(lum.y / tol))
        if key in seen:
            # 逐个记 DEBUG，不记 WARNING。重合去重是这类图纸的常态（同一位置在不同
            # 图层被画了两遍），每个都刷一条 WARNING 会让正常的一次运行看起来像出了
            # 十几个错——2026-09-06 架构师就是被这堆 WARNING 误判成「28 个灯具错误」。
            logger.debug("灯具去重：跳过与 #%d 位置重合的 %s (Δ<%.0fmm)",
                         seen[key], lum.symbol, DEDUP_TOL_MM)
            dropped.append(lum.symbol)
            continue
        seen[key] = len(dedup)
        dedup.append(lum)
    if dropped:
        # 汇总成一条。这是正常清理，不是异常，所以是 INFO。
        head = "、".join(dropped[:5]) + ("…" if len(dropped) > 5 else "")
        logger.info("灯具去重：%d → %d，丢弃 %d 个坐标重合的重复图元（%s）",
                    len(lumis), len(dedup), len(dropped), head)
    return dedup


def parse_dxf(path: str, cfg: Optional[ParseConfig] = None) -> dict:
    """主入口：DXF → IR 字典（符合 ir-schema）。

    **量纲兜底**：DXF 的 header $INSUNITS 会撒谎（实测有图 header 写 mm、几何按 cm 画）。
    header 声明照读；但主解析一个房间都没读出来、而几何跨度又与 header 量级矛盾时，
    换一个量级重跑一次，能读出房间就采用，并在 ``_meta.units_source`` 标 ``geometry_fallback``。
    本来就能读出房间的图不会被这条启发式碰到（只在 rooms == 0 之后才看它）。
    """
    cfg = cfg or ParseConfig()
    doc = ezdxf.readfile(path)
    stats: Dict[str, Any] = {}
    ir = _parse_doc(doc, path, cfg, stats)

    if ir["_meta"]["rooms"] > 0 or not cfg.units_from_header:
        return ir
    header_unit = _header_unit(doc)
    alt, info = _fallback_units(doc, header_unit, stats)
    if alt is None or alt == ir["_meta"]["dxf_units"]:
        if info.get("reason"):
            logger.warning("房间数为 0；量纲兜底未启用：%s", info["reason"])
        return ir

    logger.warning("房间数为 0，试按 %s 重跑：%s", alt, info["reason"])
    ir_alt = _parse_doc(doc, path, replace(cfg, units=alt, units_from_header=False))
    if ir_alt["_meta"]["rooms"] <= 0:
        logger.warning("按 %s 重跑仍是 0 房间，回退 header 的结论（%s）", alt, header_unit)
        return ir

    meta = ir_alt["_meta"]
    meta["units_source"] = "geometry_fallback"
    meta["units_header"] = header_unit
    meta["units_fallback_span_m"] = info.get("span_m")
    meta["units_fallback_reason"] = info["reason"]
    logger.warning("量纲兜底生效：按 %s 读出 %d 个房间（header 的 %s 为 0）",
                   alt, meta["rooms"], header_unit)
    return ir_alt


def _point_in_polygon(point, polygon) -> bool:
    """射线法判断点是否在多边形内；边界点视为在内。"""
    px, py = point
    inside = False
    for idx, current in enumerate(polygon):
        previous = polygon[idx - 1]
        x1, y1 = float(previous[0]), float(previous[1])
        x2, y2 = float(current[0]), float(current[1])
        cross = (px - x1) * (y2 - y1) - (py - y1) * (x2 - x1)
        if (abs(cross) <= 1e-9
                and min(x1, x2) - 1e-9 <= px <= max(x1, x2) + 1e-9
                and min(y1, y2) - 1e-9 <= py <= max(y1, y2) + 1e-9):
            return True
        if (y1 > py) != (y2 > py):
            crossing_x = (x2 - x1) * (py - y1) / (y2 - y1) + x1
            if px < crossing_x:
                inside = not inside
    return inside


def _drop_composite_rings(items, tol: float = 0.15):
    """丢掉「面积 ≈ 所含若干小环之和」的併合环，留下真正的最小区域。

    为什么（2026-12-07，208 与 sample_room 都实测到）
    --------------------------------------------------
    拼环走的是 DFS，返回它第一次撞上的闭合路径。一块闭合区域被内部线分隔时，它会
    绕外圈走一整圈、再沿内线走回来 —— 面积正好等于它包住的若干块之和：208 上两块
    1.3945 m² 的桌面模块併出 2.7890 m² 的环（误差 1e-3 量级）。这种环不是一件家具，
    照它建计算面就会盖住空气：2.789 的环取 bbox 是 2.8×1.4 = 3.92 m²，多盖 1.13 m²。

    判据用「面积 ≈ 所含小环之和」而不是「面积差 > 50%」：后者在 2 倍时恰好等于 0.5
    判不成立，而且会把图纸上本来就一大一小的两件家具（桌 + 桌上小柜）当成併合环。
    「至少含 2 个小环」且「面积等于它们之和（15% 内）」两条同时成立才算併合环。

    产品口径（用户 2026-12-07 拍板）：图纸上 4 块一样的 L 形拼成一张十字桌时按
    「4 张桌」算 —— 一块一个面、各自判 U₀，所以这里留小环、丢併合环。
    """
    keep = [True] * len(items)
    for i, (ri, ai, _bi) in enumerate(items):
        inner = []
        for j, (rj, aj, _bj) in enumerate(items):
            if i == j or aj >= ai:
                continue
            n = len(rj.polygon)
            if n < 3:
                continue
            cx = sum(p[0] for p in rj.polygon) / n
            cy = sum(p[1] for p in rj.polygon) / n
            if _point_in_polygon((cx, cy), ri.polygon):
                inner.append(aj)
        if len(inner) < 2:
            continue
        total = sum(inner)
        if abs(total - ai) / max(ai, 1e-9) <= tol:
            logger.info(
                "环 %s 面积 %.3f m² ≈ 所含 %d 个小环之和 %.3f → 判为併合外轮廓，剔除",
                ri.id, ai, len(inner), total)
            keep[i] = False
    return [items[k] for k in range(len(items)) if keep[k]]


def _ceil_h_source(cfg: ParseConfig) -> str:
    """净高从哪来：``config``（调用方给了数）/ ``none``（显式关掉）/ ``default``（吃了缺省 4 m）。

    只标来源，不改行为：值仍由 `cfg.default_ceil_h` 决定，写不写进 IR 也照旧。存在的理由是
    「缺层高按 4 m 算」这个假设必须让下游看得见——看不见的假设会被当实测用。
    """
    if cfg.default_ceil_h is None:
        return "none"
    return "default" if isinstance(cfg.default_ceil_h, _CeilDefault) else "config"


def _parse_doc(doc, path: str, cfg: ParseConfig,
               stats: Optional[Dict[str, Any]] = None) -> dict:
    """按给定配置解析并组 IR（不含量纲兜底，兜底在 parse_dxf 里）。

    ``stats`` 是给兜底用的量尺（候选环数 / 退化丢弃数 / 最大环面积），不写进 IR。
    """
    units_used, units_source = _units_provenance(doc, cfg)
    raw_rooms = extract_rooms(doc, cfg)
    lumis = extract_luminaires(doc, cfg)

    # ---------- 面积计算 + 分类 ----------
    from ._chain import polygon_area, ring_preference_key

    def _bbox(poly):
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        return (min(xs), min(ys), max(xs), max(ys))

    def _bbox_overlap(ba, bb):
        """两 bbox 重叠面积（m²）。"""
        ix = max(0, min(ba[2], bb[2]) - max(ba[0], bb[0]))
        iy = max(0, min(ba[3], bb[3]) - max(ba[1], bb[1]))
        return ix * iy

    def _room_key(room):
        """房间候选择优键（越小越优先）：墙线环 → 锯齿边少 → 顶点多。

        与 _chain.dedup_rooms 的 prefer_layers 逻辑一致：同一片墙能拼出多个面积相近的环，
        沿墙直走的那个（锯齿少）才是真实房间轮廓，拐进柜子轮廓的是「柜子变墙」。
        """
        saw, neg_nv = ring_preference_key(room.polygon)
        return (0 if (room.layer or "").upper() == WALL_RING_LAYER else 1, saw, neg_nv)

    all_rings = []
    degenerate_rings = []          # 面积≈0 的环：不静默丢，记进 _meta 让人看见
    for r in raw_rooms:
        a = polygon_area(r.polygon)
        if a < MIN_AREA_M2:
            # 面积 0 几乎一定是**拼环走错路**（沿着内部拼缝绕一圈，自己穿过自己，
            # 正负面积抵消），不是「这里什么都没有」。2026-12-07 实测 208 布局图：
            # 左下角一张 2.8×2.8 的十字形桌面被拆成 4 块相同模块、绕中心 90° 阵列，
            # 两条拼缝是图里的中线；拼环沿中线走 → 面积算成 0 → 整张桌子消失。
            # 所以这里不能只打一行 warning：物件必须留下痕迹，否则「图纸上有就是」
            # 就成了空话，下游也永远不知道自己少算了东西。
            xs = [p[0] for p in r.polygon]
            ys = [p[1] for p in r.polygon]
            logger.warning(
                "环 %s 面积 %.3f m² < %.2f，暂按退化处理（多半是拼环沿内部拼缝自穿）；"
                "bbox=(%.2f,%.2f,%.2f,%.2f) 顶点 %d",
                r.id, a, MIN_AREA_M2, min(xs), min(ys), max(xs), max(ys),
                len(r.polygon))
            degenerate_rings.append({
                "id": r.id,
                "area_m2": round(a, 4),
                "bbox": [round(min(xs), 2), round(min(ys), 2),
                         round(max(xs), 2), round(max(ys), 2)],
                "vertices": len(r.polygon),
                "why": "面积≈0：拼环沿内部拼缝自穿，多为异形/分块拼合的家具",
            })
            continue
        all_rings.append((r, a, _bbox(r.polygon)))

    if stats is not None:  # 量尺：环太小是「单位被读小了 10 倍」的典型体征
        stats["rings_seen"] = len(raw_rooms)
        stats["rings_degenerate"] = len(raw_rooms) - len(all_rings)
        stats["largest_ring_m2"] = max((a for _, a, _ in all_rings), default=0.0)

    # ---------- 房间/家具分界（大面积 或 墙弧 或 闭合多段线）----------
    # 面积 > FURNITURE_AREA_M2 一律算房间（原行为）。面积不到这条线时，还有两条升格通道：
    # ① 墙弧：LINE+ARC 环面积只有十几平米（圆房 19.5、半圆房 6.24），最大弧半径
    #    ≥ WALL_ARC_RADIUS_M 且环上无锯齿短边；
    # ② 闭合多段线：图纸自己把 LWPOLYLINE 画闭合了（closed flag），是小房间的显式声明。
    # 两条都要求面积 > ARC_RING_MIN_AREA_M2（只挡退化小环）且无锯齿——
    # 贴墙家具的轮廓混进这两种环时照样会露馅。
    from ._chain import count_short_edges as _count_short_edges, SAWTOOTH_EDGE_M as _SAW

    def _is_room(room, area) -> bool:
        if area > FURNITURE_AREA_M2:
            return True
        if (area > ARC_RING_MIN_AREA_M2
                and room.closed_outline
                and _count_short_edges(room.polygon, _SAW) == 0):
            logger.info("环 %s 按闭合多段线判为房间：面积 %.2f m²（面积判据会把它当家具）",
                        room.id, area)
            return True
        # 注意：墙弧通道不检查锯齿短边。圆弧采样本身就会切出一串 < 0.2 m 的边
        # （半圆房实测 32 条、每段 0.196 m），那是采样精度而不是「贴墙家具留在环上的
        # 凹槽/凸台」。家具弧的半径都在 1.5 m 以下，由 WALL_ARC_RADIUS_M 这道门槛挡住。
        if (area > ARC_RING_MIN_AREA_M2
                and room.max_arc_radius >= WALL_ARC_RADIUS_M):
            logger.info("环 %s 按墙弧判为房间：面积 %.2f m²、最大弧半径 %.2f m（面积判据会把它当家具）",
                        room.id, area, room.max_arc_radius)
            return True
        return False

    # 一次过划分，别让判据被求值两遍（它带日志）
    room_rings = []
    furn_rings = []
    for _ring, _area, _bb in all_rings:
        (room_rings if _is_room(_ring, _area) else furn_rings).append((_ring, _area, _bb))

    # ---------- 非灯具 INSERT → 家具候选 ----------
    # 家具常以块引用出现（桌椅/柜子各是一个 block），块内几何不参与 LINE+ARC 拼环，
    # 按环分的家具表一件也收不到。块名不在 luminaire_blocks 里的 INSERT 即家具，
    # 轮廓取块几何的 bbox，面积落在 [MIN_AREA_M2, FURNITURE_AREA_M2] 才算。
    from ezdxf import bbox as _ezbbox

    lu_blocks = {b.upper() for b in cfg.luminaire_blocks}
    units_doc = _doc_units(doc, cfg)
    insert_seq = 0
    for insert in doc.modelspace().query("INSERT"):
        block_name = insert.dxf.name or ""
        # 灯具块判定与 extract_luminaires 一致（前缀匹配），其余块引用一律当家具
        if lu_blocks and block_name.upper().startswith(tuple(lu_blocks)):
            continue
        try:
            ext = _ezbbox.extents([insert], fast=True)
        except Exception as exc:  # noqa: BLE001 - 量尺失败不许影响主链
            logger.debug("INSERT %s 取块几何失败，跳过：%s", block_name, exc)
            continue
        if not ext.has_data:
            continue
        polygon = [
            [float(convert_to_meters(x, units_doc) - cfg.origin[0]),
             float(convert_to_meters(y, units_doc) - cfg.origin[1])]
            for (x, y) in ((ext.extmin.x, ext.extmin.y), (ext.extmax.x, ext.extmin.y),
                           (ext.extmax.x, ext.extmax.y), (ext.extmin.x, ext.extmax.y))
        ]
        ia = polygon_area(polygon)
        if not (MIN_AREA_M2 <= ia <= FURNITURE_AREA_M2):
            continue
        insert_seq += 1
        rid = f"INSERT_{insert_seq:03d}_{block_name or 'BLOCK'}"
        furn_rings.append((
            Room(id=rid, name=f"furniture_{block_name or 'BLOCK'}",
                 polygon=polygon, layer=_entity_layer(insert)),
            ia, _bbox(polygon),
        ))
    if insert_seq:
        logger.info("INSERT 家具候选：%d 个（块名不在 luminaire_blocks 里的块引用）", insert_seq)

    # ---------- 房间去重（大面积环：面积差<10% 且 bbox 重叠>80% → 保留 _room_key 最优）----------

    room_keep = [True] * len(room_rings)
    for i in range(len(room_rings)):
        if not room_keep[i]:
            continue
        ri, ai, bi = room_rings[i]
        for j in range(i + 1, len(room_rings)):
            if not room_keep[j]:
                continue
            rj, aj, bj = room_rings[j]
            overlap = _bbox_overlap(bi, bj)
            min_area = min(ai, aj)
            if min_area > 0 and overlap / min_area > 0.8 and abs(ai - aj) / max(ai, aj) < 0.10:
                # 保留 _room_key 最优者（墙线环 → 锯齿少 → 顶点多）
                if _room_key(ri) <= _room_key(rj):
                    room_keep[j] = False
                else:
                    room_keep[i] = False
                    break
    kept_rooms = [room_rings[i][0] for i, ok in enumerate(room_keep) if ok]

    # ---------- 家具去重（bbox 完全相同 → 保留1个；面积差>50% 且 bbox 重叠>70% → 保留小的）----------
    furn_keep = [True] * len(furn_rings)
    for i in range(len(furn_rings)):
        if not furn_keep[i]:
            continue
        ri, ai, bi = furn_rings[i]
        for j in range(i + 1, len(furn_rings)):
            if not furn_keep[j]:
                continue
            rj, aj, bj = furn_rings[j]
            overlap = _bbox_overlap(bi, bj)
            min_area = min(ai, aj)
            # 完全相同（bbox 一致 + 面积差<5%）
            if (abs(bi[0]-bj[0]) < 0.05 and abs(bi[1]-bj[1]) < 0.05
                    and abs(bi[2]-bj[2]) < 0.05 and abs(bi[3]-bj[3]) < 0.05
                    and abs(ai - aj) / max(ai, aj, 1e-9) < 0.05):
                furn_keep[j] = False  # 重复，丢弃
                continue
            # 大包含小且面积差>50% → 丢弃大的（保留更精确的小环）
            if (min_area > 0 and overlap / min_area > 0.7
                    and abs(ai - aj) / max(ai, aj) > 0.5):
                if ai < aj:
                    furn_keep[j] = False
                else:
                    furn_keep[i] = False
                    break
    kept_furn = [furn_rings[i] for i, ok in enumerate(furn_keep) if ok]
    # 併合环剔除：被内部线分隔的区域，DFS 会拼出「等于若干块之和」的外轮廓环。
    # 留着它会建出一块盖住空气的计算面（208 实测多盖 1.13 m²）。
    kept_furn = _drop_composite_rings(kept_furn)

    logger.info("房间过滤：%d → 房间%d + 家具%d（大面积去重%d，家具去重%d）",
                len(all_rings), len(kept_rooms), len(kept_furn),
                len(room_rings) - len(kept_rooms),
                len(furn_rings) - len(kept_furn))

    # ---------- 房间环平滑（只动房间，不动家具）----------
    # 墙线环 pass 已经能拼出无锯齿轮廓，但它依赖「墙被画成整条 LINE」；
    # 若图纸本身就把墙拆成多段（拼不出墙线环候选），这一步兜底把贴墙家具留下的
    # 小凹槽/凸台补平，并合并共线断点（DIALux 里的多余墙段）。
    notches_removed = 0
    if cfg.smooth_room_rings:
        from ._chain import smooth_room_ring

        for r in kept_rooms:
            before_nv = len(r.polygon)
            before_area = polygon_area(r.polygon)
            new_poly, removed = smooth_room_ring(
                r.polygon, max_notch_area_m2=cfg.notch_max_area_m2)
            if len(new_poly) < 3:
                logger.warning("房间 %s 平滑后顶点不足（%d），保留原环", r.id, len(new_poly))
                continue
            if removed or len(new_poly) != before_nv:
                logger.info(
                    "房间 %s 平滑：顶点 %d → %d，面积 %.2f → %.2f m²（剔除凹槽/凸台 %d 个，合计 %.2f m²）",
                    r.id, before_nv, len(new_poly), before_area, polygon_area(new_poly),
                    len(removed), sum(n["area"] for n in removed))
            notches_removed += len(removed)
            r.polygon = new_poly

    # 残留锯齿告警：贴墙家具轮廓混进房间环的特征就是一串 <0.2m 的短边。
    # 墙线环 pass + 平滑都没清掉 → 图纸画法超出当前启发式，需要人看一眼。
    from ._chain import count_short_edges, SAWTOOTH_EDGE_M

    rooms_with_saw = 0
    for r in kept_rooms:
        # 墙弧房的短边是圆弧采样精度（半圆房实测 32 条、每段 0.196m），不是锯齿，
        # 不计入警示——否则每个圆房都会报一条假警告。
        if r.max_arc_radius >= WALL_ARC_RADIUS_M:
            continue
        saw = count_short_edges(r.polygon, SAWTOOTH_EDGE_M)
        if saw:
            rooms_with_saw += 1
            logger.warning(
                "房间 %s 环上仍有 %d 条 <%.2fm 短边（面积 %.2f m²，%d 顶点）"
                "——可能仍混入家具轮廓，请核对 build/room_layout.svg",
                r.id, saw, SAWTOOTH_EDGE_M, polygon_area(r.polygon), len(r.polygon))

    # ---------- 组装 IR ----------
    spaces = []
    for r in kept_rooms:
        s = {
            "id": r.id,
            "name": r.name,
            "polygon": r.polygon,
            "luminaires": [],
            "furniture": [],
        }
        if cfg.default_ceil_h is not None:
            s["ceil_h"] = float(cfg.default_ceil_h)
        spaces.append(s)

    # 家具优先按几何中心归属房间；无法唯一归属时保留候选并降低置信度。
    room_by_id = {room.id: room for room in kept_rooms}
    for r, a, b in kept_furn:
        center = ((b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0)
        candidates = [
            room for room in kept_rooms
            if _point_in_polygon(center, room.polygon)
        ]
        if candidates:
            owner = min(candidates, key=lambda room: polygon_area(room.polygon))
            room_id = owner.id
            confidence = 1.0 if len(candidates) == 1 else 0.75
        else:
            room_id = None
            confidence = 0.25
        furn = {
            "id": r.id,
            "room_id": room_id,
            "polygon": r.polygon,
            "area_m2": round(a, 2),
            "bbox": [round(b[0], 2), round(b[1], 2), round(b[2], 2), round(b[3], 2)],
            "kind": "unknown",
            "height_m": float(cfg.furniture_height_m),
            "rotation": 0.0,
            "confidence": confidence,
            "source_layer": r.layer,
            "source_entity": r.id,
        }
        if room_id in room_by_id:
            next(space for space in spaces if space["id"] == room_id)["furniture"].append(furn)
        # 也加为独立 space（便于 SVG 逐个显示）
        s = {
            "id": r.id,
            "name": f"家具_{r.id}",
            "polygon": r.polygon,
            "luminaires": [],
        }
        spaces.append(s)

    return {
        "schema_version": "0.1",
        "project": {"name": "", "source": {"dwg": path}, "units": "m"},
        "storeys": [{"level": 1, "spaces": spaces}],
        "_meta": {
            "rooms": len(kept_rooms),
            "furniture": len(kept_furn),
            "luminaires": len(lumis),
            "rooms_closed": sum(1 for r in kept_rooms if r.is_closed()),
            "dxf_units": units_used,
            # 单位出处：config（配置钉死）/ header（按 $INSUNITS）/ config_fallback（header 未声明）
            # / geometry_fallback（header 与几何量级矛盾，按几何兜底）
            "units_source": units_source,
            # 净高出处：config（调用方给的数）/ none（显式关掉，IR 里没有 ceil_h）
            # / default（吃了缺省 DEFAULT_CEIL_H = 4.0 —— 这是**假设**，不是实测）
            "ceil_h_source": _ceil_h_source(cfg),
            # 房间环上被剔除的贴墙家具凹槽/凸台数（0 = 环本来就干净）
            "room_notches_removed": notches_removed,
            # 仍带 <0.2m 短边的房间数（>0 → 可能仍混入家具轮廓，见 WARNING 日志）
            "rooms_with_sawtooth": rooms_with_saw,
            # 面积≈0 被剔除的环：**图纸上有、但我们没建成**的东西。
            # 非空即表示本次解析少算了物件，下游不得声称「全算到了」。
            # 典型来源：异形桌面被画成 4 块相同模块绕中心阵列，内部拼缝被拼环当成边界。
            "degenerate_rings": degenerate_rings,
            "degenerate_ring_count": len(degenerate_rings),
        },
    }


if __name__ == "__main__":
    import sys

    target = sys.argv[1] if len(sys.argv) > 1 else "tests/fixtures/sample.dxf"
    ir = parse_dxf(target)
    print(json.dumps(ir, ensure_ascii=False, indent=2))
