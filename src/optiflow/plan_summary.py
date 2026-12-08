# -*- coding: utf-8 -*-
"""图纸 → 可核对摘要。

吃「房间 DXF（＋可选灯具 DXF ＋ ParseConfig ＋净高）」出结构化 dict：房间/顶点/面积/
家具候选/灯位（按 kind 与 shape 双维度）/校验分桶/七项完整性检查（六项并集＋轮廓点≥3，刀B 拍定）。

刀B（2026-10-19）起本模块两个入口：
- `summarize_plan(...)`：解析步（DXF → IR）＋ 摘要；
- `summarize_ir(ir, ...)`：**IR → 摘要纯函数**，摘要与检查项的唯一口径（壳侧 `core.summarize`
  薄壳转调它，exe 里 vendor 本模块即可、不必引整个平台）。

为什么在库里而不是在某个壳里：两个宿主（Hana App 走子进程、独立桌面版走进程内）都要它，
一份实现一份口径。库函数只管算，失败直接抛；CLI 负责把失败收成 `{ok:false,error}`。

堵住的七处坑（2026-10-12 侦察 + 实跑确认）：
  1. 仓库根与 `src` 都必须在 sys.path 上（`planner/core.py` 模块级 `from src.validator import`）
     —— 现在由 `_ensure_importable()` 自己办，调用方不必再设 PYTHONPATH；
  2. fixture/配置路径相对 **cwd**（`ParseConfig.from_json` 是裸 read_text），调用方给绝对路径最稳；
  3. 解析错误不包装 → CLI 统一收口，带上下文；
  4. `_meta.luminaires` 语义在 join 前后不同 → 只报 join 之后的数；
  5. 家具伪房间（`家具_` 前缀）必须剔除，否则房间数/顶点/灯位全错；
  6. `join_luminaires` 先清后挂（幂等），别手工塞灯位；
  7. 单位：配置里 `*_mm` 字段按 DXF 原始单位比较，不做换算（照原样，不猜）。
  8. 净高：`ParseConfig.default_ceil_h` 会被解析器直接盖到每个 space 上（真相源缺省 2.8 m），
     所以 `summarize_plan` 按「配置 > ceil_h > 解析器缺省」定序，并把它写进 `ceil_h_source`；
     落在缺省值上时额外给一条 note——2.8 与 4.0 差的是房间指数/利用系数/挂高兜底。
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional


def _ensure_importable() -> None:
    """让 `planner.*` 与 `src.*` 都能被 import：仓库根与 `src` 都在 sys.path 上。

    冻结包（PyInstaller 等）里这两个目录可能不存在，那就不用加 —— 此时模块应当
    已经被打包进同一个包路径。
    """
    here = Path(__file__).resolve()
    for candidate in (here.parents[2] if len(here.parents) > 2 else None,
                      here.parents[1] / "src" if len(here.parents) > 1 else None):
        if candidate and candidate.is_dir() and str(candidate) not in sys.path:
            sys.path.insert(0, str(candidate))


def shape_of(symbol: str) -> str:
    if symbol.startswith("CIRCLE-"):
        return "circle"
    if symbol.startswith("RECT-"):
        return "rect"
    if symbol.startswith("LINEARC-"):
        return "linearc"
    return "block"


# ── 刀B 补进来的三块语义（原口径在壳侧 core.summarize，依据见其注释与 App 侧 plan.mjs）──
#: 家具范围裁剪：本链只做桌子＋白板，排除 9 件柜/架（候选 22 / 采用 13 / 排除 9 的双口径）
EXCLUDED_LINEARC = {"001", "002", "003", "006", "012", "014", "016", "018", "021"}

#: 「家具采用 13」里有一件不是桌面：LINEARC_039 是 7 cm × 188 cm、离右墙 33 cm 的
#: 薄板，2026-12-07 人工确认是**白板**。白板不测照度（要测也该是板面垂直照度，
#: 不是 0.75 m 水平工作面），所以它留在「家具采用」里，但不进「桌面计算面」。
#: 两个数因此不矛盾：采用 13 = 12 张桌 + 1 块白板；桌面计算面 = 12。
NON_DESK_LINEARC = {"039": "白板（无需测照度）"}


def calc_surface_excludes() -> dict:
    """建桌面计算面时要排除的 {LINEARC 短号: 理由}。

    一把口径出口：柜/架（桌面照度不适用）＋ 非桌面构件（白板）。
    这是**产品判断**，不该散落在调用方各写一遍，也不该让解析器按「窄」替人决定。

    注意：只对 208 那张图成立（名单是按 208 的人工核对手工标的）。
    别的图纸不能套这份名单——见 ``_scoped_excludes``。
    """
    out = {k: "柜/架（非桌面）" for k in EXCLUDED_LINEARC}
    out.update(NON_DESK_LINEARC)
    return out


#: 208 图纸的指纹（主房间 bbox，米）：EXCLUDED_LINEARC / NON_DESK_LINEARC 是**按 208
#: 人工核对手工标的名单**，只允许在 208 上生效。2026-12-08 实测：新造的默认示例
#: （8×6 小会议室）家具编号恰好撞进 208 名单（002/006/012），白板和两个柜被"自动排除"、
#: 另一个柜反被当桌子——同一套编号在另一张图上是不同家具。名单必须按图纸限定，
#: 最终的正解是让用户在界面上勾"哪些不是桌子"（尚待做），限图是当前的止损。
_208_BBOX = (11.9, 8.78)   # 长 11.9 m × 宽 8.78 m（数据分析摘要_20260630 同源记录值）
_208_TOL = 0.1


def _scoped_excludes(spaces: list) -> tuple:
    """返回本图适用的 (排除集, 非桌面集)；不是 208 就两套都不套。"""
    main = max(
        (s for s in spaces if not str(s.get("name", "")).startswith("家具_")),
        key=lambda s: len(s.get("polygon") or []), default=None)
    poly = (main or {}).get("polygon") or []
    if not poly:
        return set(), {}
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    if abs(w - _208_BBOX[0]) < _208_TOL and abs(h - _208_BBOX[1]) < _208_TOL:
        return set(EXCLUDED_LINEARC), dict(NON_DESK_LINEARC)
    return set(), {}


def linearc_short(name: Any) -> str:
    """从家具伪空间名里取 LINEARC 数字 id（`LINEARC_001` → `001`；不是则空串）。"""
    import re

    m = re.search(r"LINEARC_(\d+)", str(name or ""))
    return m.group(1) if m else ""


def _bbox(polygon: Any) -> list:
    """外包尺寸 [宽, 高]（米，三位小数）；空多边形回 [0.0, 0.0]（与壳侧原口径一致）。"""
    if not polygon:
        return [0.0, 0.0]
    xs = [float(p[0] or 0) for p in polygon]
    ys = [float(p[1] or 0) for p in polygon]
    return [round(max(xs) - min(xs), 3), round(max(ys) - min(ys), 3)]


# ── 走点还是走面：识别口径（2026-12-08 用户拍定；纯函数，**暂无人调用**）────────
# 用户原话：「走点还是走面在于识别——规整的大块是开会或讨论桌子，明显需要均匀度，其他则
# 不重要，不用死板。具体每张桌子什么用途可以交给后期，软件里接一个大模型 API 来识别用户
# 需求。」补一句：「如果不能明确判断，那就问用户，提供这一个容错的空间。国标中也有不同的
# 标准，比如说视频会议室，然后会议室这些标准都不同。」
# 2026-12-08 再拍一次边界：**模型识别用途、甚至识别房间都是拓展功能，不是核心**——用户会
# 直接把建好的房间、摆好的家具和大致定下的灯位给进来，本工具只负责布灯与合规核算。所以
# `purpose` 只能是**可选**输入，缺省路径（没有它）必须自己走完整：问人，或者按几何判。
#
# 所以本函数给**三种**结论：计算面 / 计算点 / **问用户**。第三种是用户要的容错，不是失败：
# 用途选错就等于套错一套国标，报告却照样「看起来合规」，这种错没人会发现。

#: 「大块」阈值（m²）。注意它只是两个条件之一：L 形的 5 m² 不该因为够大就白拿一个计算面
#: （形状那一半见 `_shape_verdict`）。
#:
#: 3.0 的出处：208 图纸 25 件家具里，1.39 m² 与 5.32 m² 之间一件都没有——落在空档里的任何
#: 数今天分出来的结果都一样；取 3.0 还压在一盏灯的覆盖之下（97.665 m² / 28 盏 = 3.488 m²/盏），
#: 也就是说「比一个灯管得住的范围还小」的块不会自动升成计算面。
#: 留成命名常量而不是散落的字面量，正因为用户说了「不用死板」：要改口径只改这一处，并在这里
#: 写下改的理由。
AREA_MIN_M2 = 3.0

#: 面积模糊带（m²）：阈值两侧各 50%（3.0 × 2/3 ～ 3.0 × 1.5 ＝ 2.0 ～ 4.5）。
#: 为什么「这一段」模糊：3.0 是从空档里取的，空档里没有数据能证明「多大才算大」，所以带内
#: 的判法纯靠这个阈值撑着，不如问人。下沿 2.0 高过 208 上最小的那张桌（1.39，且它形状就不
#: 规整）；带里还压着一盏灯的覆盖面积 3.488 m²——「一个灯刚好管得住」的块，问一句均匀度有
#: 没有意义，本来就该问。带外：< 2.0 判点，≥ 4.5 判面。
AMBIGUOUS_AREA_BAND_M2 = (AREA_MIN_M2 * 2 / 3, AREA_MIN_M2 * 1.5)

#: 「规整」的判据：多边形面积 / **凸包**面积 ≥ 0.95（2026-12-08 拍定）。
#: 为什么是凸包而不是外包矩形：真圆的外框比只有 π/4 ≈ 0.785（16 边形圆桌实测 0.765）——圆桌
#: 恰恰是最典型的讨论桌，按外框判会系统性地把用户最在意的那类桌子判成「不规整」；凸包比
#: 1.000，正好放行。凸包比只吃凹口：L 形挖掉一半 → 0.83～0.87（不过），圆角矩形 → 1.000（过），
#: 208 上两种判据挑出的都是同样那 4 块 L 形件。
#: 注意：外框比不是**规整性**的门槛（那样会误杀圆桌），但它是下面那道**可建性**门槛的判据。
REGULAR_HULL_MIN = 0.95

#: 凸包比的模糊带：≥ 0.95 规整，0.90～0.95 说不准（问人），< 0.90 明确不规整。
REGULAR_HULL_BAND = 0.05

#: **可建性**下限：多边形面积 / 外框矩形面积 ≥ 0.90，是计算面这条通道的物理条件，不是形状
#: 好坏的评价。理由：建面只能按**外接矩形**来（多边形顶点只读，2026-12-07 实测，改不了轮廓），
#: 所以「规整」还不够——外形得接近矩形，否则那块面里会盖进桌子之外的空气。圆桌 0.785、
#: 三角桌 ~0.5 都会被这道门挡住，判计算点并在理由里说清「多盖了多少空气」；圆角矩形 0.99、
#: 挖个小走线口的大桌 0.93 照常建面。
#: 与凸包比是两条不同的判据，别合并：凸包比问「是不是一整块」，外框比问「能不能建成一块面」。
REGULAR_BBOX_MIN = 0.90

#: `purpose` → 口径。这是给「接一个大模型 API 识别用户需求」留的缝：模型认出是开会/讨论，
#: 就按计算面走（要均匀度），**压过几何**；认出是办公/工位，就按计算点走，也不再翻几何。
#: 表里没有的词一律 ask（见 `evaluation_mode`），不许悄悄掉进几何分支。
PURPOSE_MODES = {
    # 开会 / 讨论 → 计算面（要均匀度）。视频会议室也算：它在判据表里是另一类（750 lx，
    # 见 `algo.standards`），但「这张桌子要不要看均匀度」的答案是同一个。
    "meeting": "surface", "conference": "surface", "discussion": "surface",
    "videoconference": "surface", "视频会议": "surface",
    "会议": "surface", "讨论": "surface", "洽谈": "surface", "开会": "surface",
    # 明确「不是要均匀度」的桌子 → 计算点
    "desk": "point", "workstation": "point", "office": "point",
    "办公": "point", "工位": "point", "单人": "point",
}

#: 用途词后面常跟的量词／位置后缀：`会议桌`、`discussion table` 都该认成表里的那个词。
_PURPOSE_SUFFIXES = ("桌面", "桌子", "桌", "台面", "区", "室", "table", "room", "area")

#: ask 的两个可选答案：一句人话，能直接给非工程人员看。
ASK_OPTIONS = (
    "开会/讨论桌：按计算面算，报平均照度 Ē 与均匀度 U₀",
    "普通办公/储物桌面：按计算点算，只报照度 E",
)

#: 「用途要均匀度、但外形建不出贴合的面」那一路的两个可选答案。
BUILD_ASK_OPTIONS = (
    "按计算点评估（只报该点照度）",
    "接受外接矩形建面",
)


def _build_options(bbox_fill: float) -> list:
    """「用途不知道 ＋ 外形建不出面」那一路的两个答案（圆桌、三角桌）。

    与 `BUILD_ASK_OPTIONS` 不是一个场景，所以不是同一句话：那边用途已经确知（调用方说这是
    会议桌），只剩「建面还是判点」一个决定；这边用户要**同时**决定两件事，所以把「多盖多少
    空气」写进选项本身——只说「接受外接矩形」等于让他闭着眼签字。
    """
    cover = f"{1 - bbox_fill:.0%}" if bbox_fill > 0 else "相当大一部分"
    return [
        f"开会/讨论用：接受外接矩形建面，报 Ē 与 U₀（会多盖约 {cover} 桌外区域，数偏保守）",
        "不是（或不接受矩形面）：按计算点评估，只报该点照度，不报均匀度",
    ]


def _purpose_mode(purpose: Any) -> Optional[str]:
    """把 `purpose` 归一后查 `PURPOSE_MODES`；不认识回 None（由调用方决定怎么问）。"""
    text = str(purpose).strip().lower()
    text = text.replace(" ", "").replace("_", "").replace("-", "")
    if not text:
        return None
    for _ in range(2):  # 允许「会议桌区」这类叠后缀
        for suffix in _PURPOSE_SUFFIXES:
            if text.endswith(suffix) and len(text) > len(suffix):
                text = text[: -len(suffix)]
                break
        else:
            break
    return PURPOSE_MODES.get(text)


def _item_label(record: Dict[str, Any]) -> str:
    """问句里怎么称呼这件东西：优先用图纸里的人能对上号的 LINEARC 编号。"""
    name = record.get("name") or record.get("id") or record.get("label") or ""
    short = linearc_short(name)
    if short:
        return f"LINEARC_{short}"
    return str(name) or "这件家具"


def _standard_note(purpose: Any) -> str:
    """用途命中判据表、但走的是**有损别名**时，补一句「被折进另一类了」。"""
    from optiflow.algo.standards import lookup_detail

    detail = lookup_detail(str(purpose))
    if not detail.get("lossy"):
        return ""
    std = detail.get("standard")
    label = std.label if std is not None else str(detail.get("key"))
    return (f"；另注：「{purpose}」在判据表里被当成「{label}」，两者国标要求不同，"
            "照度/均匀度数值待权威来源补齐（走面走点这半边不受影响）")


def _convex_hull_area(polygon: list) -> float:
    """凸包面积（Andrew monotone chain，米制）。

    自己写十几行而不是引第三方：本模块要能被 vendor 进 exe（见模块头），几何库不是依赖。
    """
    pts = sorted({(float(p[0] or 0.0), float(p[1] or 0.0)) for p in polygon})
    if len(pts) < 3:
        return 0.0

    def half(seq):
        out = []
        for p in seq:
            while len(out) >= 2:
                ax, ay = out[-2]
                bx, by = out[-1]
                if (bx - ax) * (p[1] - ay) - (by - ay) * (p[0] - ax) <= 0:
                    out.pop()
                else:
                    break
            out.append(p)
        return out

    hull = half(pts)[:-1] + half(pts[::-1])[:-1]
    if len(hull) < 3:
        return 0.0
    s = 0.0
    for i, (x1, y1) in enumerate(hull):
        x2, y2 = hull[(i + 1) % len(hull)]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def _shape_verdict(area: float, polygon: list) -> tuple:
    """形状判据：(verdict, 人话说明, 外框比)，verdict ∈ regular / borderline / irregular。

    **规整性**只看面积 / 凸包面积（`REGULAR_HULL_MIN` 与 `REGULAR_HULL_BAND`）：它量的是
    「这块轮廓比它能撑满的凸形少了多少」——凹口越大掉得越多，圆桌、圆角矩形、多边形桌的凸包
    就是自己，比值 1.000。外框比一并返回，但**不参与规整性判定**，而是给下一步的**可建性**
    门槛用（建面只能按外接矩形，见 `REGULAR_BBOX_MIN`）。

    它挡的是**深**缺口，不挡浅口：3.2 × 2.0 的大桌挖掉 0.9 × 0.5 一个角（6.40 → 5.95 m²）
    仍有 96%，照样走面——大桌带个走线口还是大桌，这是有意的。208 上那个 0.872 说的是**那张
    图上 L 形模块**的缺口深度，不是「L 形一律不过」的定律；换一张图要重新看它自己的数。
    """
    pts = [(float(p[0] or 0.0), float(p[1] or 0.0)) for p in polygon]
    hull = _convex_hull_area(pts)
    if area <= 0 or hull <= 1e-9:
        return "irregular", "轮廓退化（面积 0）", 0.0
    # 两个比值都夹到 [0, 1]：IR 的 `area_m2` 圆到 2 位，调用方把圆过的面积递进来时，矩形会
    # 算出 100.4%（LINEARC_016 实测），理由里冒出「占凸包 101%」只会让人停下来怀疑这个数。
    hull_fill = min(1.0, area / hull)

    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    bbox_area = (max(xs) - min(xs)) * (max(ys) - min(ys))
    bbox_fill = min(1.0, area / bbox_area) if bbox_area > 0 else 0.0
    detail = f"占凸包 {hull_fill:.0%}，占外框 {bbox_fill:.0%}"

    if hull_fill >= REGULAR_HULL_MIN:
        return "regular", detail, bbox_fill
    if hull_fill >= REGULAR_HULL_MIN - REGULAR_HULL_BAND:
        return "borderline", detail, bbox_fill
    return "irregular", detail, bbox_fill


def _geometry_verdict(area: float, shape: str, shape_why: str,
                      bbox_fill: float) -> tuple:
    """几何能定的部分：(mode, 人话, ask_kind)。mode 只可能是 surface / point / ask。

    三条判据按顺序：**规整**（凸包比，见 `REGULAR_HULL_MIN`）→ **可建**（外框比，见
    `REGULAR_BBOX_MIN`）→ **够大**（`AREA_MIN_M2` 与它两侧的模糊带）。

    `ask_kind` 只在 mode == "ask" 时有值，告诉调用方该问哪一句：`"build"` 问「是不是会议桌
    ＋要不要接受矩形建面」、`"size"` 问大小、`"shape"` 问是不是一整块、`"unknown"` 是没有
    轮廓。三种 ask 混成一句话是不行的：圆桌不是「说不准算不算大」，它很确定就是一张圆桌。
    """
    lo, hi = AMBIGUOUS_AREA_BAND_M2
    area_txt = f"{area:.2f}"

    if shape == "irregular":
        # 形状不规整是**硬结论**：不论多大，都不是一块整桌。理由只怪形状，不怪大小。
        if area < lo:
            return "point", (f"形状不规整（{shape_why}），面积 {area_txt} m² 也小："
                             "只报 E，不报均匀度"), None
        return "point", (f"面积 {area_txt} m² 够大，但形状不规整（{shape_why}）："
                         "不是一块整桌，只报 E，不报均匀度"), None

    if area < lo:
        head = (f"形状规整（{shape_why}）" if shape == "regular"
                else f"形状说不太准（{shape_why}）")
        return "point", (f"{head}，但面积只有 {area_txt} m²，不到模糊带下沿 {lo:.1f} m²："
                         "只报 E，不报均匀度"), None

    # 可建性：与大小无关，所以面积落在模糊带里也照样能定——**建不出面就问人**。
    # 2026-12-08 用户拍定：「圆桌如果是会议桌，问我」。一张圆桌恰恰最可能是讨论桌，
    # 替它决定「不看均匀度」＝把用户最在意的那类桌子默默判掉；替它盖一块矩形又＝
    # 把 21%～23% 的桌外空气算进 Ē/U₀。两条都不能替他选，所以问。
    if shape == "regular" and bbox_fill < REGULAR_BBOX_MIN:
        return "ask", (f"形状规整（{shape_why}），但外形不是矩形：建面只能按外接矩形，"
                       f"会把桌子之外的空气一并盖进计算面（多盖约 {1 - bbox_fill:.0%}），"
                       "算出来的 Ē/U₀ 不是这张桌的"), "build"

    if shape == "regular" and area >= hi:
        return "surface", (f"{shape_why}、面积 {area_txt} m² ≥ {hi:.1f} m²："
                           "像是开会/讨论用的大块，按计算面报 Ē 与 U₀"), None

    if shape == "regular":
        return "ask", (f"形状规整（{shape_why}），但面积 {area_txt} m² 落在 "
                       f"{lo:.1f}～{hi:.1f} m² 的模糊带里，光看几何说不准这块算不算「大」"), "size"
    if shape == "borderline":
        return "ask", (f"形状卡在模糊带（{shape_why}），面积 {area_txt} m²："
                       "判不了它是不是一块整桌"), "shape"
    return "ask", f"没有轮廓、只有外包尺寸（{area_txt} m²）：证明不了形状规整", "unknown"


def _geometry_inputs(record: Dict[str, Any]) -> tuple:
    """从记录里取 (面积, 形状判定, 说明, 外框比)；两样几何都没有则抛 ValueError——不猜。

    认 ``polygon``（≥3 点）或 ``bbox``／``bbox_m``：2 元组按 ``[宽, 高]``，4 元组按 IR 的
    ``furniture.bbox``（``[x0, y0, x1, y1]``）。只有外包尺寸时形状判定记 ``unknown``、
    外框比给 0（证明不了能建面），由调用方当「不知道」处理，不是当「规整」。
    """
    polygon = record.get("polygon") or []
    bbox = record.get("bbox") or record.get("bbox_m") or []
    if isinstance(bbox, dict):
        bbox = [bbox.get("w") or bbox.get("width"), bbox.get("h") or bbox.get("height")]
    if len(bbox) >= 4:
        # IR 的 `furniture.bbox` 是 [x0, y0, x1, y1] 的外包框，不是 [宽, 高]：两种都认，
        # 免得调用方把 IR 记录原样递进来、被当成「宽 0.3、高 0.4」算出 0.12 m²。
        bbox = [abs(float(bbox[2] or 0) - float(bbox[0] or 0)),
                abs(float(bbox[3] or 0) - float(bbox[1] or 0))]

    from optiflow.adapters.dialux._chain import polygon_area

    if len(polygon) >= 3:
        area = polygon_area(polygon)
        shape, shape_why, bbox_fill = _shape_verdict(area, polygon)
        return area, shape, shape_why, bbox_fill
    if len(bbox) >= 2 and float(bbox[0] or 0) > 0 and float(bbox[1] or 0) > 0:
        area = float(bbox[0]) * float(bbox[1])
        return area, "unknown", f"只有外包尺寸 {area:.2f} m²，没有轮廓", 0.0
    raise ValueError(
        "evaluation_mode：记录里既没有 ≥3 点的 polygon，也没有正的 bbox（[宽, 高]，米），"
        f"没法判走点还是走面。收到的是 {sorted(record)}"
    )


def evaluation_mode(record: Dict[str, Any]) -> Dict[str, Any]:
    """一件家具该按**计算面**、**计算点**算，还是**先问人**。

    返回 ``{"mode", "reason", "purpose_confirmed"}``；``mode == "ask"`` 时多两个键
    ``question``（一句中文问句）与 ``options``（两个可选答案）。``mode``：
    ``"surface"`` 报 Ē 与 U₀；``"point"`` 只报 E，不报均匀度；``"ask"`` 是**一等结论**，
    不是异常——用户原话「如果不能明确判断，那就问用户，提供这一个容错的空间」。

    判据按顺序：

    1. `record["purpose"]`（给未来大模型 API 留的缝，认得见 `PURPOSE_MODES`）：
       - 认出「只报 E」的用途（办公/工位…）→ **point**，`purpose_confirmed=True`；
       - 认出「要均匀度」的用途（开会/讨论…）**且外形可建面**（面积/外框 ≥
         `REGULAR_BBOX_MIN`）→ **surface**，理由写明「来自调用方给的用途」；
       - 认出要均匀度但**外形建不出贴合的面**（圆桌、斜放的块）→ **ask**：用途解决
         「要不要均匀度」，可建性解决「能不能建成一块面」，两件事不能互相顶替，
         不替用户把一块盖着空气的矩形盖上去。这一路 `purpose_confirmed` 仍为 True
         （用途是确知的，不确定的是几何）。
       若这个用途在判据表里查到的是一条**有损别名**（两种房间被折成一类，见
       `algo.standards.lossy_aliases`），理由里补一句——那条折叠会把错误藏进一份看起来合规的
       报告里，不许静默。
    2. `purpose` 有值但**不认识** → ``ask``：不落回几何。用途决定用哪套国标判据，猜错会悄悄
       套错一套数值，报告却照样「看起来合规」。
    3. 没有 `purpose`：几何能定就定——**三条判据按顺序**：形状规整（面积/凸包 ≥
       `REGULAR_HULL_MIN`）→ **可建**（面积/外框 ≥ `REGULAR_BBOX_MIN`）→ 够大（`AREA_MIN_M2`）。
       形状不规整 → point（理由只怪形状）；**规整但外形不是矩形**（圆桌 0.785、三角桌
       ~0.5）→ **ask**（2026-12-08 用户原话「圆桌如果是会议桌，问我」）：问句说清「建面
       只能按外接矩形、会多盖多少空气」，两个选项是「开会/讨论用→接受矩形建面，报 Ē 与
       U₀」与「不是→只报该点照度」。这不叫「不规整」，叫「规整但建不成一块面」（多边形
       顶点只读，2026-12-07 实测）——既不默默按矩形建面，也不默默判点把讨论桌判掉；
       面积 < 模糊带下沿 → point（小到连大小这关都过不去，问只是噪音）；三条都过 → surface。
    4. 几何**不决定性**（面积落在 `AMBIGUOUS_AREA_BAND_M2` 里，或凸包比卡在
       `REGULAR_HULL_BAND` 里，或只有 bbox 没有轮廓）→ ``ask``，问句带上编号、面积、两个可能
       的读法，以及为什么问。

    `record` 至少要有一样几何：``polygon``（≥3 点，米）或 ``bbox`` / ``bbox_m``
    （``[宽, 高]`` 米，或 ``{"w","h"}``）；两样都没有则抛 `ValueError`——不猜。

    没人回答怎么办：`ask` 不替调用方作答。等不到答案的那一件，调用方应按**计算点**处理并带上
    「用途未确认」标记——少一项均匀度是看得见的损失，冒充成一个合规的计算面是看不见的。

    柜/架、白板是另一件事（`EXCLUDED_LINEARC` / `NON_DESK_LINEARC` 与 `calc_surface_excludes`），
    不在本函数里；本函数只回答「没被排除掉的那件，按点、按面，还是得问」。
    """
    item = _item_label(record)
    purpose = record.get("purpose")

    if purpose is not None and str(purpose).strip():
        decided = _purpose_mode(purpose)
        if decided == "point":
            # 计算点不需要建面，可建性无从谈起：认得是办公/工位就直接判点
            return {"mode": "point",
                    "reason": (f"用途是「{purpose}」：不是开会/讨论桌，只报 E，不报均匀度"
                               "（这条来自调用方给的用途，不是从几何推的）"),
                    "purpose_confirmed": True}
        if decided == "surface":
            area, shape, shape_why, bbox_fill = _geometry_inputs(record)
            tail = _standard_note(purpose)
            if bbox_fill >= REGULAR_BBOX_MIN:
                return {"mode": "surface",
                        "reason": (f"用途是「{purpose}」：开会/讨论桌要的是均匀度，"
                                   "按计算面报 Ē 与 U₀（这条来自调用方给的用途，不是从几何推的）"
                                   + tail),
                        "purpose_confirmed": True}
            # 用途解决「要不要均匀度」，可建性解决「能不能建成一块面」：两件事不能互相顶替，
            # 一张圆会议桌照样建不出一块贴合的面——问人，不替他把矩形盖上去。
            if bbox_fill > 0:
                shape_txt = f"外形不是矩形（占外框 {bbox_fill:.0%}）"
                cover = f"多盖约 {1 - bbox_fill:.0%}"
            else:
                shape_txt = "只有外包尺寸、没有轮廓"
                cover = "盖上相当大一部分"
            return {"mode": "ask",
                    "question": (f"「{item}」被判为「{purpose}」（需要均匀度），但{shape_txt}："
                                 f"计算面只能按外接矩形建，会{cover} 不是桌面的区域。"
                                 "按计算点评估（只报该点照度），还是接受外接矩形？"),
                    "options": list(BUILD_ASK_OPTIONS),
                    "reason": ("用途与可建性是两个问题，一个不能替另一个回答：按外接矩形建面，"
                               "Ē 与 U₀ 里会混进不是桌面的空气。"),
                    "purpose_confirmed": True}
        return {"mode": "ask",
                "question": (f"「{item}」的用途写的是「{purpose}」，我不认识这个词："
                             "这张桌子是开会/讨论用的（需要看均匀度），还是普通桌面（只报 E）？"),
                "options": list(ASK_OPTIONS),
                "reason": (f"用途「{purpose}」我不认识（不在已知词表里），判不了。"
                           "用途决定套哪一套国标（会议室与视频会议室的要求都不同），"
                           "猜错会悄悄用错标准，报告却照样看起来合规。"),
                "purpose_confirmed": False}

    area, shape, shape_why, bbox_fill = _geometry_inputs(record)
    mode, why, ask_kind = _geometry_verdict(area, shape, shape_why, bbox_fill)
    if mode != "ask":
        return {"mode": mode, "reason": why, "purpose_confirmed": False}

    if ask_kind == "build":
        # 形状没问题、大小也够，卡的是「建不成一块贴合的面」：问的是用途 ＋ 肯不肯接受矩形。
        question = (f"「{item}」这块 {area:.2f} m²、形状规整，但外形不是矩形"
                    f"（占外框 {bbox_fill:.0%}）：计算面只能按外接矩形建，"
                    f"会多盖约 {1 - bbox_fill:.0%} 不是桌面的区域。"
                    "这张桌子是开会/讨论用的吗？")
        options = _build_options(bbox_fill)
    else:
        shape_word = {"regular": "形状规整", "borderline": "形状卡在模糊带",
                      "unknown": "没有轮廓只有外包尺寸"}[shape]
        question = (f"「{item}」这块 {area:.2f} m²、{shape_word}——"
                    "这张桌子是开会/讨论用的吗？")
        options = list(ASK_OPTIONS)
    return {"mode": "ask",
            "question": question,
            "options": options,
            "reason": (f"{why}。用途不明时不能猜：会议室桌子要看均匀度，普通办公/储物桌面不用，"
                       "两者套的不是同一套判据。"),
            "purpose_confirmed": False}


def _ceiling_h(space: Dict[str, Any]) -> Optional[float]:
    """净高：灯位 z 优先，但 **z=0 视为未赋值**（解析器在平图上就写 0；平台 `planner.mount`
    的 UNSET_Z、校验器的 LUM_MOUNT_Z_UNSET、壳侧 JS 的 `z || null` 同此口径），
    再回落 space.ceil_h（解析配置默认净高），都没有则 null。
    与壳侧原式 `lamps[0].z if lamps else None` 的唯一差异：z 未赋值时我们给配置净高、
    它给 0.0（壳侧 summary_line 把 0 当 falsy 渲染成 `?`，所以两边都显示不出错误高度）。"""
    lamps = space.get("luminaires") or []
    z = lamps[0].get("z") if lamps else None
    if z:
        return z
    return space.get("ceil_h") or None


def _furniture_block(spaces: list) -> Dict[str, Any]:
    """家具双口径：候选 / 采用 / 排除（EXCLUDED_LINEARC 柜、架）＋ id 与名字清单。

    排除名单只对 208 生效（`_scoped_excludes` 按主房间 bbox 限图）——
    别的图纸不套 208 那份手工名单，家具一律算候选，由下游（问用户/几何判）再分。
    """
    furn = [s for s in spaces if str(s.get("name", "")).startswith("家具_")]
    excl_set, _ = _scoped_excludes(spaces)
    excluded = [s for s in furn if linearc_short(s.get("name")) in excl_set]
    return {
        "count": len(furn),
        "adopted": len(furn) - len(excluded),
        "excluded": len(excluded),
        "excluded_ids": sorted(linearc_short(s.get("name")) for s in excluded),
        "names": [str(s.get("name")) for s in furn],
    }


def _is_furniture_space(s: Dict[str, Any]) -> bool:
    """家具伪空间：parser 把小面积环也写成 space，环来的家具 name 前缀「家具_」，
    块引用来的家具 id 前缀 INSERT_/furniture_。主房不能选它们。
    与壳侧 `core._is_furniture_space` 一字不改地一致。"""
    name = str(s.get("name") or "")
    sid = str(s.get("id") or "")
    return name.startswith("家具_") or sid.startswith(("INSERT_", "furniture_"))


def _main_room(ir: Dict[str, Any]) -> Dict[str, Any]:
    """单主房选择（口径＝壳侧 `room_of`，一字不改）：**只看第一层**，先挑有灯位的 space，
    没有则**先排除家具伪空间、再按面积最大**选（面积同则比顶点数）；空 IR 回 0 值 dict，
    保证壳侧 `room` 字段形状不变。另附它自己的灯位三数（壳侧 `luminaires` 块原本就是主房口径）。

    2026-10-28 变更（原口径「全部 space 里顶点最多」）：产品级实测「半圆两室一厅」的主房
    被选成 6.24 m² 的半圆房（18 个采样点压过 16.00 m² 的矩形房），界面看着像另一间房丢了；
    无灯位时还会挑中 22 点的家具伪空间 LINEARC_022。挂灯前后现在同口径，都指向真房
    （WALLRING_000_E18_2D1F）。"""
    from optiflow.adapters.dialux._chain import polygon_area

    spaces0 = (ir.get("storeys") or [{}])[0].get("spaces") or []
    main = None
    for s in spaces0:
        if s.get("luminaires"):
            main = s
            break
    if main is None and spaces0:
        # 没有灯位时：先排除家具伪空间，再按面积最大选主房（与壳侧 `room_of` 同口径）。
        # 旧口径「顶点最多」会让弧形房（一圈采样点）压过面积更大的矩形房。
        real = [s for s in spaces0 if not _is_furniture_space(s)]
        pool = real or spaces0
        main = max(pool, key=lambda s: (polygon_area(s.get("polygon") or []),
                                        len(s.get("polygon") or [])))
    main = main or {}
    poly = main.get("polygon") or []
    lamps = main.get("luminaires") or []
    area = round(polygon_area(poly), 3) if len(poly) >= 3 else 0.0
    return {
        "id": main.get("id"),
        "name": main.get("name"),
        "points": len(poly),
        "area_m2": area,
        "bbox_m": _bbox(poly),
        "ceiling_h_m": _ceiling_h(main),
        "luminaires": {
            "total": len(lamps),
            "linear": sum(1 for x in lamps if x.get("kind") == "linear"),
            "point": sum(1 for x in lamps if x.get("kind") == "point"),
        },
    }


def summarize_plan(dxf: str, dxf_lum: Optional[str] = None,
                   config: Optional[str] = None,
                   ceil_h: Optional[float] = None) -> Dict[str, Any]:
    """解析图纸并给出摘要。解析失败直接抛异常，由调用方决定怎么呈现。"""
    _ensure_importable()

    from optiflow.adapters.dialux.dxf import ParseConfig, parse_dxf, extract_luminaires
    from planner.join import join_luminaires
    from optiflow.validator import validate_ir

    cfg = ParseConfig.from_json(config) if config else ParseConfig()
    ir = parse_dxf(dxf, cfg)

    join_warnings: list = []
    lum_note = None
    if dxf_lum:
        import ezdxf

        lumis = extract_luminaires(ezdxf.readfile(dxf_lum), cfg)
        join_warnings = join_luminaires(ir, lumis)
    else:
        lum_note = "未提供灯具图（dxf_lum），灯位为 0"

    # 净高优先级：配置文件显式给的值 > 调用方的 ceil_h > **解析器缺省值**。
    # 为什么要有这一段：2026-12-08 解析器副本同步回真相源后，`ParseConfig.default_ceil_h`
    # 不再由平台私改成 None（dxf.py:1037 会把它盖到每个 space 上）。于是只写 `setdefault`
    # 的话调用方给的 ceil_h **再也落不进去**（space 已有缺省值），而缺省值与真实净高差的
    # 是房间指数、利用系数与挂高兜底——一个看着合理的错数。
    # 所以：显式给的覆盖解析器缺省；配置文件里显式写的仍按「兜底」口径优先。
    # 注意「配置文件里显式写的」只能靠**读原文有没有这个键**来判断，不能看
    # `cfg.default_ceil_h` 是不是非 None——解析器永远有缺省值，按值推就会把「没写、走缺省」
    # 说成「配置指定」，而这恰恰是这里要消掉的那种假确凿（用户定 4.0 之后尤其如此：
    # 显式写 4.0 和回落 4.0 值一模一样）。
    explicit_cfg_ceil = bool(config) and _config_declares_ceil(config) is True
    forced_caller = ceil_h is not None and not explicit_cfg_ceil
    if forced_caller:
        for st in ir.get("storeys", []):
            for sp in st.get("spaces", []):
                sp["ceil_h"] = float(ceil_h)

    out = summarize_ir(ir, join_warnings=join_warnings, lum_note=lum_note,
                       viols=validate_ir(ir))
    out["ceil_h_source"] = _ceil_h_source(
        forced_caller=forced_caller, config=config, ceil_h=ceil_h, cfg=cfg,
        meta=out.get("meta") or {})
    # 顶层与 `_meta` 必须描述同一件事：报告层被要求优先读结果包里的那个字段，而解析时写下的
    # "default" 会在调用方覆盖净高后仍留在那里——那会印出一句「层高未提供，按默认 m 假设」，
    # 紧挨着按调用方给的数算出来的房间。假的可核对比沉默更糟，所以这里统一改写成实际口径。
    if out["ceil_h_source"] and isinstance(out.get("meta"), dict):
        out["meta"]["ceil_h_source"] = {
            "caller": "caller", "config": "config", "parser_default": "default",
        }[out["ceil_h_source"]]
    note = _ceil_h_note(out["ceil_h_source"], config, ceil_h, cfg)
    if note:
        out["notes"].append(note)
    return out


def _config_declares_ceil(config: Optional[str]) -> Optional[bool]:
    """配置文件里到底写没写 ``default_ceil_h``：写了 True、没写 False、读不出来 None。

    为什么不看 ``cfg.default_ceil_h``：解析器永远有一个缺省值，这个字段非 None **不代表**
    是配置给的。按值推会把「配置没写、走缺省」说成「配置指定」——正是本函数要消掉的
    假确凿（用户把缺省定成 4 m 之后，显式写 4.0 与回落 4.0 的值一模一样，值本身没有信息）。
    写 `null` 算「没写」：那是「别猜」的写法（解析器会把 `_meta.ceil_h_source` 记成
    ``"none"``），调用方随后明确给的高度仍可生效。
    """
    try:
        data = json.loads(Path(config).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    stack = [data]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            if "default_ceil_h" in cur:
                return cur["default_ceil_h"] is not None
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return False


def _ceil_h_source(*, forced_caller: bool, config: Optional[str],
                   ceil_h: Optional[float], cfg: Any,
                   meta: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """净高是从哪来的：``"config"`` / ``"caller"`` / ``"parser_default"`` / ``None``。

    一个数字进了房间指数、利用系数和挂高兜底，就得说得出它的出处——「解析器缺省 m」
    和「图纸上量到 m」在报告里长得一模一样，这正是最该被标出来的那种相同。

    优先信解析器自己记在 ``_meta["ceil_h_source"]`` 里的账（``"config"`` / ``"default"``，
    2026-12-08 起由 `parse_dxf` 写入），没有这个键时（老副本）才按手上信息推，免得两处各记
    一份、早晚对不上。**任何分支都不比较数值**：显式 4.0 与回落 4.0 只能靠出处区分。
    """
    if forced_caller:
        return "caller"
    said = (meta or {}).get("ceil_h_source")
    if said == "config":
        return "config"
    if said == "default":
        return "parser_default"
    if said == "none":
        # 解析器明确「不猜」（IR 里没有 ceil_h），而且调用方也没给——那就真是没有，
        # 不能反过来说「按解析器缺省算」，那会把「没数」说成一个数。
        return None if ceil_h is None else "caller"
    if config and _config_declares_ceil(config) is True:
        return "config"
    if ceil_h is not None:
        return "caller"
    if getattr(cfg, "default_ceil_h", None) is not None:
        return "parser_default"
    return None



def _ceil_h_note(source: Optional[str], config: Optional[str],
                 ceil_h: Optional[float], cfg: Any) -> Optional[str]:
    """净高出处的提示：缺省值要标出来，被配置盖掉的 ceil_h 也要说一声。"""
    default = getattr(cfg, "default_ceil_h", None)
    if source == "parser_default":
        return (f"净高未指定：IR 里的 {float(default):g} m 是**解析器缺省值**，不是图纸实测；"
                "它进房间指数/利用系数/挂高兜底，核数前请给 ceil_h 或配置")
    if source == "config" and ceil_h is not None:
        return (f"传入的 ceil_h={float(ceil_h):g} m 未生效：配置文件已给净高 {float(default):g} m，"
                "按「ceil_h 只做兜底」的口径沿用配置")
    return None


def units_check(meta: Dict[str, Any], note: str = "") -> Dict[str, Any]:
    """「单位识别」判据的**唯一口径**（两个宿主都调它，不各自写一份）。

    旧口径是 ``bool(meta["dxf_units"])``：只要有单位就算过。于是「header 写 mm、
    几何按 cm 画」的图被按 mm 读、读到 0 个房间，这一项照样打勾（实测 2026-10-28）。
    现在的口径看**单位与几何对不对得上**，判据取解析器给的 ``_meta.units_source``：

    - ``config`` / ``header``：单位有明确出处，过；
    - ``geometry_fallback``：header 撒谎、已按几何兜底，兜底后读出房间才算过；
    - ``config_fallback``：header 没声明、退回配置默认值，读出房间才算过；
    - 其他 / 缺失：不过。

    ``note`` 是调用方补的上下文（比如平台侧要标「用的是默认配置」）。
    """
    units = meta.get("dxf_units")
    source = meta.get("units_source") or "unknown"
    rooms = int(meta.get("rooms", 0) or 0)

    if source == "geometry_fallback":
        passed = rooms > 0
        detail = (f"header 声明 {meta.get('units_header')} 与几何量级不符，"
                  f"已按 {units} 兜底解析（已折算为米）{note}")
    elif source == "config_fallback":
        passed = rooms > 0
        detail = (f"DXF 没声明单位，按配置 {units} 解析（已折算为米）；"
                  f"读不出房间时请显式给 units{note}")
    elif source in ("config", "header"):
        where = "配置指定" if source == "config" else "header $INSUNITS 声明"
        passed = bool(units)
        detail = f"按 {units} 解析（{where}，已折算为米）{note}"
    else:
        passed = False
        detail = f"单位未知（{units!r}）{note}"
    return {"name": "单位识别", "passed": passed, "detail": detail}


def summarize_ir(ir: Dict[str, Any], *,
                 join_warnings: Optional[list] = None,
                 lum_note: Optional[str] = None,
                 viols: Optional[list] = None) -> Dict[str, Any]:
    """IR → 摘要（纯函数：不读文件、不解析——解析步在 `summarize_plan` 或壳侧）。

    刀B（2026-10-19）收编后的**唯一摘要口径**：壳侧 `core.summarize` 薄壳转调本入口。
    三块从壳侧补进来的语义（一次带测试，不偷换）：
    ① 家具排除双口径 `furniture`（`EXCLUDED_LINEARC` 排柜/架：候选/采用/排除）；
    ② 每房 `bbox_m` 与 `ceiling_h_m`（灯位 z → space.ceil_h → null）；
    ③ 单主房 `main_room`（口径＝那边 `room_of`，含它自己的灯位三数）。
    `viols=None` → 自己调 `optiflow.validator.validate_ir`；vendor 方不想带校验就传 `[]`。
    """
    _ensure_importable()
    from optiflow.adapters.dialux._chain import polygon_area

    join_warnings = list(join_warnings or [])
    if viols is None:
        from optiflow.validator import validate_ir
        viols = validate_ir(ir)

    spaces = [s for st in ir.get("storeys", []) for s in st.get("spaces", [])]
    rooms = [s for s in spaces if not str(s.get("name", "")).startswith("家具_")]
    lums = [lm for s in spaces for lm in s.get("luminaires", [])]

    def count_by(sev: str) -> list:
        return [v for v in viols if v.get("severity") == sev]

    # 分桶（按事实，不把设计态当错误）：
    # - mount_pending：LUM_MOUNT_Z_UNSET 属设计态 —— 挂高在生成 DIALux 输入时以 ceil_h
    #   兜底（adapters/dialux/adapter.py），校验器那句提示指向了一个本仓不存在的模块；
    # - furniture_noise：命中的是家具伪 space（名以 家具_ 开头），不是真房间的问题。
    def is_furniture(v: Dict[str, Any]) -> bool:
        sid = v.get("space_id") or ""
        return any(str(s.get("id")) == sid and str(s.get("name", "")).startswith("家具_")
                   for s in spaces)

    mount_pending = [v for v in viols if v.get("code") == "LUM_MOUNT_Z_UNSET"]
    others = [v for v in viols if v.get("code") != "LUM_MOUNT_Z_UNSET"]
    furniture_noise = [v for v in others if is_furniture(v)]
    real = [v for v in others if not is_furniture(v)]

    meta = ir.get("_meta") or {}
    area_total = round(sum(polygon_area(r["polygon"]) for r in rooms if r.get("polygon")), 2)
    area_ok = 0 < area_total < 10000

    # 七项完整性检查（逐条给结论，不打包成一个布尔）：平台原六项 ＋ 并集进来的「房间轮廓点 ≥ 3」（已拍板）
    checks = [
        {"name": "读到房间", "passed": len(rooms) >= 1, "detail": f"{len(rooms)} 个房间"},
        {"name": "房间环闭合",
         "passed": bool(meta.get("rooms_closed", 0)) and meta.get("rooms_closed") == len(rooms),
         "detail": f"闭合 {meta.get('rooms_closed')} / 房间 {len(rooms)}"},
        {"name": "面积为正且在合理区间", "passed": area_ok,
         "detail": f"合计 {area_total} m²（阈值 0~10000）"},
        {"name": "识别到家具", "passed": (meta.get("furniture") or 0) > 0,
         "detail": f"候选 {meta.get('furniture')} 件"},
        {"name": "识别到灯位", "passed": len(lums) > 0,
         "detail": f"{len(lums)} 盏" + ("" if lum_note is None else "（未提供灯具图）")},
        {"name": "单位识别", **units_check(meta)},
        # 第七项＝并集进来的（Windows 独有、平台原缺）：退化多边形守卫，扩到全体真房间
        {"name": "房间轮廓点 ≥ 3",
         "passed": bool(rooms) and min(len(r.get("polygon") or []) for r in rooms) >= 3,
         "detail": (f"最少 {min(len(r.get('polygon') or []) for r in rooms)} 点"
                    if rooms else "无房间")},
    ]

    return {
        "room_count": len(rooms),
        "rooms": [
            {
                "id": r.get("id"),
                "name": r.get("name"),
                "vertices": len(r.get("polygon") or []),
                "area_m2": round(polygon_area(r["polygon"]), 2) if r.get("polygon") else None,
                "bbox_m": _bbox(r.get("polygon") or []),
                "ceiling_h_m": _ceiling_h(r),
            }
            for r in rooms
        ],
        "vertices_total": sum(len(r.get("polygon") or []) for r in rooms),
        "area_total_m2": area_total,
        "furniture_candidates": meta.get("furniture"),
        "furniture": _furniture_block(spaces),
        "main_room": _main_room(ir),
        "luminaires_total": len(lums),
        "luminaires_by_kind": dict(collections.Counter(lm.get("kind", "unknown") for lm in lums)),
        "luminaires_by_shape": dict(collections.Counter(shape_of(lm.get("symbol", "")) for lm in lums)),
        "join_warnings": join_warnings,
        "lum_note": lum_note,
        "meta": meta,
        "checks": checks,
        "checks_passed": sum(1 for ck in checks if ck["passed"]),
        "validation": {
            "counts": dict(collections.Counter(v.get("severity") for v in viols)),
            "HALT": count_by("HALT"),
            "real": real,
            "mount_pending_count": len(mount_pending),
            "furniture_noise_count": len(furniture_noise),
        },
        "notes": [
            f"待下游回填挂载高度：{len(mount_pending)} 处（本仓无挂高步骤；生成 DIALux 输入时以净高兜底）"
            if mount_pending else None,
            f"家具伪空间上的告警：{len(furniture_noise)} 处（不计入房间问题）"
            if furniture_noise else None,
        ],
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m optiflow.plan_summary",
                                 description="图纸 → 可核对摘要（JSON 到 stdout）")
    ap.add_argument("--dxf", required=True, help="房间图 DXF")
    ap.add_argument("--dxf-lum", default=None, help="灯具图 DXF（缺省则灯位为 0 并标注）")
    ap.add_argument("--config", default=None, help="ParseConfig JSON")
    ap.add_argument("--ceil-h", type=float, default=None, help="净高兜底（米）")
    args = ap.parse_args(argv)

    try:
        out = summarize_plan(args.dxf, args.dxf_lum, args.config, args.ceil_h)
    except Exception as exc:
        raw = str(exc).strip()
        msg = f"{type(exc).__name__}：{raw}" if raw else f"{type(exc).__name__}（无错误详情）"
        where = f"房间图 {args.dxf}" + (f"、灯具图 {args.dxf_lum}" if args.dxf_lum else "")
        print(json.dumps(
            {"ok": False,
             "error": f"{msg}；输入：{where}。常见原因：DXF 被截断或损坏、图层名与解析配置不匹配、或单位设置不对"},
            ensure_ascii=False,
        ))
        return 2  # 非 0：shell 层用 $? 也能判出失败（JSON 仍在 stdout，调用方择优）

    print(json.dumps({"ok": True, **out}, ensure_ascii=False))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
