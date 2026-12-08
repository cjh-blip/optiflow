"""照明设计判据表（第一批五类）。

这个文件将来要长成「标准库」，所以两条纪律写死在这里：

1. **每格都带出处**（标准号 + 表号/条号）。给不出出处的格子留 None，不填空话。
2. **不许拿相邻类别顶替**。会议室就是会议室，走廊就是走廊；没收录的类别返回 None，
   由调用方标成「未指定/未收录」，而不是拿最像的那个凑一个结论。

数据来源（全部工作区内核对过）：
- 照度/UGR/U0/Ra：GB/T 50034-2024 表 5.3.2（办公建筑）、表 5.5.1（通用房间）。
  索引文件：02_礼堂推广/建筑照明设计标准_GBT50034-2024_知识库.md
  视频会议室（750 lx）2026-12-08 按原 PDF 逐字核对；页码只在 `_VIDEO_STD` 里写一次
  （第 37 页），别在这里复述，两处就是两处会写错。
- LPD 现行值：GB 55015-2021 表 3.3.7-3（办公）、表 3.3.7-12（通用房间）。
  核对记录：02_礼堂推广/_工作文件/礼堂方案修正记录_20260811.md
  （原表 3.3.7 系列逐表 OCR 复核）。
- LPD 目标值：GB/T 50034-2024 表 6.3.5（办公）、表 6.3.15（通用房间）。
- 照度分级：GB/T 50034-2024 第 4.1.1 条。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

# ---------------------------------------------------------------- 照度分级

#: GB/T 50034-2024 第 4.1.1 条：照度标准值应按这些档分级。
#: 用途：目标照度落在两档之间时，提示「这不是标准档」——400 lx 就不在这串里。
ILLUMINANCE_LEVELS: Tuple[float, ...] = (
    0.5, 1, 2, 3, 5, 10, 15, 20, 30, 50, 75, 100, 150, 200, 300, 500, 750,
    1000, 1500, 2000, 3000, 5000,
)
ILLUMINANCE_LEVELS_REF = "GB/T 50034-2024 第 4.1.1 条"


def is_standard_lux(value: float, tol: float = 1e-6) -> bool:
    return any(abs(value - lv) <= tol for lv in ILLUMINANCE_LEVELS)


def nearest_levels(value: float) -> Tuple[Optional[float], Optional[float]]:
    """比给定值小的最大档与大的最小档。超出范围的一侧返回 None。"""
    lower = [lv for lv in ILLUMINANCE_LEVELS if lv <= value + 1e-9]
    upper = [lv for lv in ILLUMINANCE_LEVELS if lv >= value - 1e-9]
    return (max(lower) if lower else None), (min(upper) if upper else None)


# ---------------------------------------------------------------- 判据表

@dataclass(frozen=True)
class RoomStandard:
    """一个房间类型的全部判据。None ＝ 本工作区未收录，不是 0。"""

    key: str
    label: str
    illuminance_lux: Optional[float] = None
    ugr_limit: Optional[float] = None
    u0_limit: Optional[float] = None
    ra_limit: Optional[float] = None
    lpd_current: Optional[float] = None
    lpd_target: Optional[float] = None
    #: 每格出处。键是字段名，值是「标准号 表号/条号」。
    sources: Dict[str, str] = field(default_factory=dict)


_OFFICE_STD = "GB/T 50034-2024 表 5.3.2"
#: 表 5.3.2 的原 PDF 页码写进出处：这一行（视频会议室 750 lx）是 2026-12-08 用户指路、逐字
#: 核对原 PDF 得来的，下一页的人要能按页码回查，而不是再信一次 OCR。
#: 页码是 **1-based 的第 37 页**（按 0-based 取 `doc[36]` 会把 36 写错一页，p36 其实是表 5.2.4）。
_VIDEO_STD = "GB/T 50034-2024 表 5.3.2（原 PDF 第 37 页；0-based 索引 36）"
_GENERIC_STD = "GB/T 50034-2024 表 5.5.1"
_LPD_CUR_OFFICE = "GB 55015-2021 表 3.3.7-3"
_LPD_CUR_GENERIC = "GB 55015-2021 表 3.3.7-12"
_LPD_TGT_OFFICE = "GB/T 50034-2024 表 6.3.5"
_LPD_TGT_GENERIC = "GB/T 50034-2024 表 6.3.15"
#: Ra 有双重身份：GB/T 50034 给推荐值，GB 55016《建筑环境通用规范》是**强制**要求。
#: 两本都写进去，报告里才知道这一格不是可选项。
_RA_OFFICE = "GB/T 50034-2024 表 5.3.2；GB 55016-2021（建筑环境通用规范，显色指数为强制要求）"
_RA_GENERIC = "GB/T 50034-2024 表 5.5.1；GB 55016-2021（建筑环境通用规范，显色指数为强制要求）"

ROOM_STANDARDS: Dict[str, RoomStandard] = {
    "office": RoomStandard(
        key="office", label="普通办公室",
        illuminance_lux=300, ugr_limit=19, u0_limit=0.60, ra_limit=80,
        lpd_current=8.0, lpd_target=6.5,
        sources={
            "illuminance": _OFFICE_STD, "ugr": _OFFICE_STD, "u0": _OFFICE_STD,
            "ra": _RA_OFFICE, "lpd_current": _LPD_CUR_OFFICE,
            "lpd_target": _LPD_TGT_OFFICE,
        },
    ),
    "office_high": RoomStandard(
        key="office_high", label="高档办公室/设计室",
        illuminance_lux=500, ugr_limit=19, u0_limit=0.60, ra_limit=80,
        lpd_current=13.5, lpd_target=9.5,
        sources={
            "illuminance": _OFFICE_STD, "ugr": _OFFICE_STD, "u0": _OFFICE_STD,
            "ra": _RA_OFFICE, "lpd_current": _LPD_CUR_OFFICE,
            "lpd_target": _LPD_TGT_OFFICE,
        },
    ),
    "meeting_room": RoomStandard(
        key="meeting_room", label="会议室",
        illuminance_lux=300, ugr_limit=19, u0_limit=0.60, ra_limit=80,
        lpd_current=8.0, lpd_target=6.5,
        sources={
            "illuminance": _OFFICE_STD, "ugr": _OFFICE_STD, "u0": _OFFICE_STD,
            "ra": _RA_OFFICE, "lpd_current": _LPD_CUR_OFFICE,
            "lpd_target": _LPD_TGT_OFFICE,
        },
    ),
    #: 视频会议室是**另一种房间**，不是会议室的别名：2026-12-08 用户指路、逐字核对原 PDF
    #: 第 37 页（表 5.3.2，全 155 页里唯一出现「视频会议」的那一页）——照度 750 lx，是会议室的
    #: 2.5 倍；UGR/U₀/Ra 与会议室相同。此前把它折进 meeting_room（300 lx）是错的，已拆开。
    #: 本类没有独立的垂直照度要求：该标准全篇无此条，别加。
    "video_conference": RoomStandard(
        key="video_conference", label="视频会议室",
        illuminance_lux=750, ugr_limit=19, u0_limit=0.60, ra_limit=80,
        # LPD 与办公室/会议室同一档：表 6.3.5（p64）把「普通办公室、会议室」并成一组，
        # **没有**单列视频会议室；GB 55015 现行值同理。所以不另造数，见 sources。
        lpd_current=8.0, lpd_target=6.5,
        sources={
            "illuminance": _VIDEO_STD, "ugr": _VIDEO_STD, "u0": _VIDEO_STD,
            "ra": _VIDEO_STD,
            "lpd_current": _LPD_CUR_OFFICE + "（表内无「视频会议室」单列，取「普通办公室、会议室」组值）",
            "lpd_target": _LPD_TGT_OFFICE + "（同上：表 6.3.5 未单列视频会议室）",
        },
    ),
    "corridor": RoomStandard(
        key="corridor", label="走廊（普通）",
        illuminance_lux=50, ugr_limit=25, u0_limit=0.40, ra_limit=60,
        lpd_current=2.0, lpd_target=1.5,
        sources={
            "illuminance": _GENERIC_STD, "ugr": _GENERIC_STD, "u0": _GENERIC_STD,
            "ra": _RA_GENERIC, "lpd_current": _LPD_CUR_GENERIC,
            "lpd_target": _LPD_TGT_GENERIC,
        },
    ),
    "service_hall": RoomStandard(
        key="service_hall", label="服务大厅",
        illuminance_lux=300, ugr_limit=22, u0_limit=0.40, ra_limit=80,
        lpd_current=10.0, lpd_target=8.0,
        sources={
            "illuminance": _OFFICE_STD, "ugr": _OFFICE_STD, "u0": _OFFICE_STD,
            "ra": _RA_OFFICE, "lpd_current": _LPD_CUR_OFFICE,
            "lpd_target": _LPD_TGT_OFFICE,
        },
    ),
}

#: 中文别名 → 判据键。IR 里写中文或写键都能查到，但不做模糊匹配。
ROOM_TYPE_ALIASES: Dict[str, str] = {
    "办公室": "office", "普通办公室": "office",
    "高档办公室": "office_high", "设计室": "office_high",
    "会议室": "meeting_room", "视频会议室": "video_conference",
    "走廊": "corridor", "走道": "corridor",
    "服务大厅": "service_hall", "营业厅": "service_hall",
}


#: 明确是**另一种房间**、却被折进同一判据键的别名——有损别名。
#:
#: 现在**是空的**，而且是好的那种空：原来 `视频会议室 → meeting_room` 那一条（用会议室的
#: 300 lx 顶替了视频会议室的 750 lx）已在 2026-12-08 拆开——按表 5.3.2 新增
#: `video_conference`（出处与页码见 `_VIDEO_STD`），别名改指它，两件事各用各的判据。
#:
#: 机制留着，因为「两个房间折成一个键」还会再发生（下一类没收录的房间，最先想干的就是挂到
#: 最像的那个键上）。判据：源标签得是**另一种房间**才算有损；拼写/近义变体（走道→走廊、
#: 营业厅→服务大厅、普通办公室→办公室、设计室→高档办公室）本来就是同一套判据，不算。
LOSSY_ALIASES: Dict[str, str] = {}


def lossy_aliases() -> Dict[str, Dict[str, str]]:
    """把所有**有损别名**连同它落到哪一类一起列出来，给调用方和 UI 自证用。

    ``{别名: {"key": 判据键, "label": 该类的中文名, "why": 为什么算有损}}``。

    存在的理由：这一层折叠会让报告「看起来合规」却用错一套判据，所以不许它静默——
    谁拿到一个按别名查出来的判据，谁就该能看见「视频会议室被当成会议室处理了」。
    """
    out: Dict[str, Dict[str, str]] = {}
    for alias, why in LOSSY_ALIASES.items():
        key = ROOM_TYPE_ALIASES.get(alias)
        if not key:
            continue
        std = ROOM_STANDARDS.get(key)
        out[alias] = {"key": key, "label": std.label if std is not None else key, "why": why}
    return out


def lookup_detail(room_type: Optional[str]) -> Dict[str, object]:
    """查判据，并把「怎么查到的」一并交代出来。

    ``{"input", "standard", "key", "via", "lossy", "note"}``：``via`` 是 ``"key"``（直接命中）
    或 ``"alias"``（经别名）；``lossy`` 为真表示这个别名是**另一种房间**被折进了同一类
    （见 `LOSSY_ALIASES`），``note`` 就是那句人话。查不到时 ``standard``/``key`` 都是 None，
    **不许拿相邻类别顶替**——调用方该标「未指定/未收录」。
    """
    detail: Dict[str, object] = {
        "input": None if room_type is None else str(room_type),
        "standard": None, "key": None, "via": None, "lossy": False, "note": None,
    }
    if not room_type:
        return detail
    key_text = str(room_type).strip()
    if key_text in ROOM_STANDARDS:
        detail.update(standard=ROOM_STANDARDS[key_text], key=key_text, via="key")
        return detail
    key = ROOM_TYPE_ALIASES.get(key_text)
    if not key or key not in ROOM_STANDARDS:
        return detail
    detail.update(standard=ROOM_STANDARDS[key], key=key, via="alias")
    if key_text in LOSSY_ALIASES:
        detail.update(lossy=True, note=LOSSY_ALIASES[key_text])
    return detail


def lookup(room_type: Optional[str]) -> Optional[RoomStandard]:
    """按房间类型查判据。查不到返回 None——**不许拿别的类别顶替**。

    经别名查到的也要能看出「是别名」，用 `lookup_detail`：本函数保持老签名不变，
    两个入口共用一条查表路径，不会各查各的。
    """
    std = lookup_detail(room_type).get("standard")
    return std if isinstance(std, RoomStandard) else None


__all__ = [
    "ILLUMINANCE_LEVELS",
    "ILLUMINANCE_LEVELS_REF",
    "LOSSY_ALIASES",
    "ROOM_STANDARDS",
    "ROOM_TYPE_ALIASES",
    "RoomStandard",
    "is_standard_lux",
    "lookup",
    "lookup_detail",
    "lossy_aliases",
    "nearest_levels",
]
