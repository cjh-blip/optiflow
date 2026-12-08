# -*- coding: utf-8 -*-
"""灯库：读档、IES 配光解析、按 sku 查表（光枢灯库 v1）。

和 v0 的区别只有一条，但很关键：**灯库内置在仓库里**，不再依赖环境变量才「接入」。

路径解析链（三种情况，语义互不重叠）：

- ``GUANGSHU_LAMP_LIB`` **未设 / 空串** → 仓库内置 ``<repo>/assets/ies/lamp_library.json``
  （取址见 ``candidate_library_paths()``：源码仓里包目录是 ``<repo>/src/optiflow``，
  所以「内置」＝包目录往上**两级**；打包/扁平布局另有两级候选）；
- ``GUANGSHU_LAMP_LIB=off``（不分大小写） → **明确关闭**，返回命名的「已关闭」原因
  （报告里如实写「未接入（已用 GUANGSHU_LAMP_LIB=off 明确关闭）」），不是空列表；
- 其它任何值 → **当作路径**。路径不存在或读不动，只报命名的原因、**一份灯都不加载**，
  **绝不静默回落到内置库**——用户的错路径必须看得见，静默兜底就是把错误藏起来。

调用参数 ``explicit`` 优先级最高，同样按上面第三条当路径处理。

为什么带 IES 解析器：v0 的灯库只是一张带 flux 的清单，选灯只能按流明排序，
挡不住「把 3000K 面板当 4000K 用」这类错。IES 里存的是**实测配光**
（candela 随垂直/水平角的表），本模块把它读成可用于计算的对象：

- ``Photometry.lumens``：由 candela 分布积分得到的**光通量**（不是抄来的额定值）；
- ``Photometry.intensity(theta, phi)``：任意方向的发光强度；
- ``Photometry.beam_angle_deg``：半峰全宽角（在最强子午面上量）。

纪律（沿用组装器铁律）：
- 拿不到的就标未取证，绝不编数。索引里 ``flux_lm`` 只在厂商资料有额定值时填，
  否则为 null，另给 ``flux_lm_photometric``（配光积分，来源自证）。
- 读档任何失败都不抛进报告：返回 ``(None, 人话原因)``；但**单条** IES 坏了
  不连坐整库，而是把该条标 ``ies_status`` 原因、整库记进 ``problems``——
  「有坏的」必须看得见，不能让 0.0 冒充。
"""
from __future__ import annotations

import bisect
import json
import math
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ENV_KEY = "GUANGSHU_LAMP_LIB"

#: 环境变量取这个值（不分大小写）表示「明确关闭灯库」，不是路径。
#: 只认这一个词：其它任何非空值都当路径——把 0/none/false 也算关闭，
#: 会让「用户写了错值」和「用户故意关闭」看起来一样，那正是要避免的静默。
DISABLED_VALUE = "off"

#: 索引文件名（放在 assets/ies/ 里，与 .ies 同目录）
INDEX_NAME = "lamp_library.json"

_PKG_DIR = Path(__file__).resolve().parent


def candidate_library_paths() -> List[Path]:
    """内置灯库的**候选取址**，按优先级排列，第一个存在的胜出。

    三级是三种布局，不是猜：

    1. ``<repo>/assets/ies/``——源码仓（`src/` 布局）：包目录是
       ``<repo>/src/optiflow``，所以从包目录往上**两级**才到 ``<repo>``。
       注意不是「从 ``__file__`` 往上两级」，那样会得到 ``<repo>/src``（不存在）。
    2. ``<root>/assets/ies/``——包直接躺在根下（``<root>/optiflow``），
       例如把 `optiflow` 拷进一个扁平目录。
    3. ``<_MEIPASS>/assets/ies/``——PyInstaller 冻结后 ``__file__`` 落在
       ``_MEIPASS/optiflow/``，此时「上一级」是 ``_MEIPASS``；用第 1 条会算到
       ``_MEIPASS`` 的父目录（系统临时目录）去，正是「exe 起得来、灯库却找不到」
       那个静默形状。
    """
    out: List[Path] = []
    parents = _PKG_DIR.parents
    if len(parents) > 1:
        out.append(parents[1] / "assets" / "ies" / INDEX_NAME)
    out.append(_PKG_DIR.parent / "assets" / "ies" / INDEX_NAME)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        out.append(Path(meipass) / "assets" / "ies" / INDEX_NAME)
    return out


def default_library_path() -> Path:
    """内置灯库索引：取 ``candidate_library_paths()`` 里第一个存在的；都不在时给第一条。"""
    cands = candidate_library_paths()
    for path in cands:
        if path.is_file():
            return path
    return cands[0]


# ---------------------------------------------------------------- IES 解析

class IesParseError(ValueError):
    """IES 文件读不了。消息本身就是给人看的原因（带文件名与位置）。"""


@dataclass(frozen=True)
class Photometry:
    """一份 IES 实测配光（LM-63）。

    ``candela[h][v]``：第 h 个水平角、第 v 个垂直角上的发光强度（cd），
    已乘过 ``candela_multiplier``。
    """

    version: str
    manufacturer: str
    lum_cat: str
    luminaire: str
    photometric_type: int
    units_type: int
    width: float
    length: float
    height: float
    input_watts: Optional[float]
    vertical_angles: Tuple[float, ...]
    horizontal_angles: Tuple[float, ...]
    candela: Tuple[Tuple[float, ...], ...]
    lumens: float

    def _meridian(self, phi: float) -> Tuple[float, ...]:
        hs = self.horizontal_angles
        if len(hs) == 1:
            return self.candela[0]
        p = phi % 360.0
        hi = 0
        for i, a in enumerate(hs):
            if (a % 360.0) <= p:
                hi = i
        lo = hs[hi] % 360.0
        nxt = hs[(hi + 1) % len(hs)] % 360.0
        span = (nxt - lo) % 360.0 or 360.0
        frac = ((p - lo) % 360.0) / span
        a, b = self.candela[hi], self.candela[(hi + 1) % len(self.candela)]
        return tuple(x + (y - x) * frac for x, y in zip(a, b))

    def intensity(self, theta_deg: float, phi_deg: float = 0.0) -> float:
        """``theta`` 自下垂直方向（nadir）量起，``phi`` 为水平方位角。"""
        verts = self.vertical_angles
        if not verts:
            return 0.0
        t = float(theta_deg)
        if t > 180.0:
            return 0.0
        return self._interp(self._meridian(phi_deg), verts, t)

    @staticmethod
    def _interp(values: Sequence[float], verts: Sequence[float], t: float) -> float:
        # IES 要求垂直角升序；用二分定位区间，逐点求照度时才不会退化成线性扫 181 个角
        i = bisect.bisect_right(verts, t) - 1
        if i < 0:
            return float(values[0])
        if i >= len(verts) - 1:
            return float(values[-1])
        a, b = verts[i], verts[i + 1]
        if b == a:
            return float(values[i])
        f = (t - a) / (b - a)
        return float(values[i]) + (float(values[i + 1]) - float(values[i])) * f

    @property
    def peak_candela(self) -> float:
        return max((max(r) for r in self.candela), default=0.0)

    @property
    def beam_angle_deg(self) -> Optional[float]:
        """**半峰全宽（FWHM）＝ 2 × 半峰角**，在最强子午面上量。

        定义写死在这里，避免和行业里几种叫法混淆：

        1. 取峰值最强的那个水平面（``best_h``），峰值 ``Ipk`` 只在该面内取；
        2. 从**光轴 θ=0 起**往上找第一个使 ``I(θ) < Ipk/2`` 的采样，相邻两点线性插值
           得到半峰角 ``θc``；
        3. 光束角 ``= 2·θc``——因为 C 平面内 ±θc 两个方向对称，夹角就是 2θc。

        注意**不是**「峰值角到半峰角的距离再乘 2」：本库这几款面板/线槽灯的峰值
        在 θ=11°~26°（配光略呈蝶形），若以峰值角为起点会把光束角算小一半（旧版
        就是这样错的，35.7° vs 真实 78°）。
        强度在 0~180° 内始终不落到半峰以下（真·漫射/全向）时返回 ``None``，不硬凑。
        """
        peak = self.peak_candela
        if peak <= 0:
            return None
        best_h = max(range(len(self.candela)), key=lambda i: max(self.candela[i]))
        verts, vals = self.vertical_angles, list(self.candela[best_h])
        half = peak / 2.0
        for i in range(len(vals) - 1):
            a, b = vals[i], vals[i + 1]
            if a == 0.0 and a < half:      # 光轴上就已经在半峰以下：不是「光束」
                return None
            if b < half:
                f = (a - half) / (a - b) if a != b else 0.0
                theta_c = verts[i] + (verts[i + 1] - verts[i]) * f
                return round(2.0 * theta_c, 1)
        return None

    @property
    def downward_ratio(self) -> Optional[float]:
        """向下半球（θ≤90°）通量占全通量的比例。"""
        part = _integrate(self.vertical_angles, self.horizontal_angles, self.candela,
                          upper=90.0)
        if self.lumens <= 0:
            return None
        return round(part / self.lumens, 3)


def _integrate(verts: Sequence[float], horiz: Sequence[float],
               cand: Sequence[Sequence[float]], upper: float = 180.0) -> float:
    """Φ = ∫ I(θ,φ) sinθ dθ dφ（垂直向梯形积分，水平向取均值 × 2π）。"""
    if not verts or not cand:
        return 0.0
    per_h: List[float] = []
    for row in cand:
        acc = 0.0
        for i in range(len(verts) - 1):
            a, b = float(verts[i]), float(verts[i + 1])
            if a >= upper:
                break
            b = min(b, upper)
            ta, tb = math.radians(a), math.radians(b)
            fa = float(row[i]) * math.sin(ta)
            fb = float(row[i + 1]) * math.sin(tb)
            acc += (fa + fb) / 2.0 * (tb - ta)
        per_h.append(acc)
    return 2.0 * math.pi * (sum(per_h) / len(per_h))


def _read_text(path: Path) -> str:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise IesParseError(f"读不了文件（{exc.strerror or exc}）：{path.name}") from None
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise IesParseError(f"编码无法识别（试过 utf-8/cp1252/latin-1）：{path.name}")


def parse_ies(path: str | Path) -> Photometry:
    """解析一份 IES（LM-63 1986/1991/1995/2002），失败一律 ``IesParseError``。"""
    p = Path(path)
    if not p.is_file():
        raise IesParseError(f"文件不存在：{p}")
    text = _read_text(p)
    lines = [ln.strip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    first = next((ln for ln in lines if ln), "")
    head = first.upper()
    if "IESNA" not in head and "LM-63" not in head and not head.startswith("IES"):
        raise IesParseError(f"不是 IES 文件（首行是 {first[:40]!r}）：{p.name}")

    keywords: Dict[str, str] = {}
    tilt_at = next((i for i, ln in enumerate(lines) if ln.upper().startswith("TILT=")), None)
    if tilt_at is None:
        raise IesParseError(f"缺 TILT= 行，无法定位光度数据：{p.name}")
    for ln in lines[:tilt_at]:
        if ln.startswith("[") and "]" in ln:
            key, _, val = ln[1:].partition("]")
            keywords[key.strip().upper()] = val.strip()
    tilt = lines[tilt_at].split("=", 1)[1].strip().upper()
    if tilt.startswith("INCLUDE"):
        raise IesParseError(f"TILT=INCLUDE（倾角表）暂不支持，拒绝猜读：{p.name}")

    tokens: List[str] = []
    for ln in lines[tilt_at + 1:]:
        tokens.extend(ln.split())
    if len(tokens) < 13:
        raise IesParseError(f"光度数据头太短（{len(tokens)} 个数字，至少 13）：{p.name}")

    def num(i: int) -> float:
        try:
            return float(tokens[i])
        except (TypeError, ValueError):
            raise IesParseError(f"第 {i + 1} 个数字读不出（{tokens[i]!r}）：{p.name}") from None

    n_vert, n_horiz = int(num(3)), int(num(4))
    if n_vert < 2 or n_horiz < 1:
        raise IesParseError(f"角度数量异常（垂直 {n_vert}、水平 {n_horiz}）：{p.name}")
    mult = num(2)
    ptype, units = int(num(5)), int(num(6))
    width, length, height = num(7), num(8), num(9)
    input_watts = num(12) if len(tokens) > 12 else None

    pos = 13
    need = n_vert + n_horiz + n_vert * n_horiz
    if len(tokens) < pos + need:
        raise IesParseError(
            f"数据不足：需要 {need} 个角度/强度值，实得 {max(0, len(tokens) - pos)}：{p.name}")
    verts = tuple(float(tokens[pos + i]) for i in range(n_vert))
    pos += n_vert
    horiz = tuple(float(tokens[pos + i]) for i in range(n_horiz))
    pos += n_horiz
    cand: List[Tuple[float, ...]] = []
    for _h in range(n_horiz):
        cand.append(tuple(float(tokens[pos + i]) * mult for i in range(n_vert)))
        pos += n_vert
    if any(v < -1e-9 for row in cand for v in row):
        raise IesParseError(f"存在负发光强度（配光表损坏）：{p.name}")

    return Photometry(
        version=first, manufacturer=keywords.get("MANUFAC", ""),
        lum_cat=keywords.get("LUMCAT", ""), luminaire=keywords.get("LUMINAIRE", ""),
        photometric_type=ptype, units_type=units,
        width=width, length=length, height=height, input_watts=input_watts,
        vertical_angles=verts, horizontal_angles=horiz, candela=tuple(cand),
        lumens=round(_integrate(verts, horiz, cand), 1),
    )


#: 解析缓存：同一文件同一版本只解一次（27 份 IES 每次重解没必要）
_CACHE: Dict[Tuple[str, int, int], Photometry] = {}


def parse_ies_cached(path: str | Path) -> Photometry:
    p = Path(path).resolve()
    try:
        st = p.stat()
    except OSError as exc:
        raise IesParseError(f"读不了文件（{exc.strerror or exc}）：{p}") from None
    key = (str(p), st.st_mtime_ns, st.st_size)
    hit = _CACHE.get(key)
    if hit is None:
        hit = parse_ies(p)
        _CACHE[key] = hit
    return hit


# ---------------------------------------------------------------- 读档

def _resolve_path(raw: str) -> Path:
    p = Path(raw).expanduser()
    return p / INDEX_NAME if p.is_dir() else p


def _hydrate(entry: Dict[str, Any], base: Path) -> Dict[str, Any]:
    """把一条索引条目接上真实 IES：成功挂 ``_photometry``，失败写 ``ies_status`` 原因。"""
    row = dict(entry)
    name = str(row.get("ies_file") or "").strip()
    if not name:
        # 老式清单（只有 flux/功率）没有配光：可用于数值校验，但算不了逐点照度。
        row["ies_status"] = "未接入配光（索引未给 ies_file）"
        return row
    path = Path(name) if Path(name).is_absolute() else (base / name)
    row["ies_path"] = str(path)
    try:
        ph = parse_ies_cached(path)
    except IesParseError as exc:
        row["ies_status"] = f"不可用（{exc}）"
        return row
    row["_photometry"] = ph
    row["ies_status"] = "ok"
    row.setdefault("flux_lm_photometric", ph.lumens)
    row.setdefault("beam_angle_deg", ph.beam_angle_deg)
    if ph.manufacturer:
        row.setdefault("ies_manufacturer", ph.manufacturer)
    return row


def load_lamp_library(explicit: Optional[Any] = None) -> Tuple[Optional[Dict[str, Any]], str]:
    """解析灯库路径并读档。

    返回 ``(库, 状态)``：成功时库为
    ``{"items": [...], "index": {sku: 行}, "version": …, "origin": 路径,
       "problems": [...], "photometry_ready": n, "total": m}``，状态恒为 ``"ok"``；
    失败时库为 ``None``，状态是给人看的原因（含修复提示）。
    """
    # 允许传 Path：调用方给路径对象是很自然的事，不该在这里崩
    raw = str(explicit or os.environ.get(ENV_KEY) or "").strip()
    if not explicit and raw.lower() == DISABLED_VALUE:
        return None, f"未接入（已用 {ENV_KEY}={raw} 明确关闭）"
    if raw:
        path = _resolve_path(raw)
        if not path.is_file():
            return None, f"未接入（路径不存在：{path}）"
    else:
        path = default_library_path()
        if not path.is_file():
            searched = "、".join(str(p) for p in candidate_library_paths())
            return None, (f"未接入（内置灯库缺失，找过：{searched}；"
                          f"可设 {ENV_KEY}=<灯库 JSON 路径> 指定别的库）")

    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return None, f"不可读（{type(exc).__name__}：{exc}）"
    if not isinstance(doc, dict):
        return None, "不可用（顶层不是对象）"
    items = doc.get("items")
    if not isinstance(items, list) or not items:
        return None, "不可用（items 缺失或为空）"

    base = path.parent
    hydrated: List[Dict[str, Any]] = []
    index: Dict[str, Dict[str, Any]] = {}
    problems: List[str] = []
    declared = 0
    for entry in items:
        if not isinstance(entry, dict):
            continue
        sku = entry.get("sku")
        if not (isinstance(sku, str) and sku):
            continue
        row = _hydrate(entry, base)
        if str(entry.get("ies_file") or "").strip():
            declared += 1
            if row["ies_status"] != "ok":
                problems.append(f"{sku}：{row['ies_status']}")
        hydrated.append(row)
        index.setdefault(sku, row)          # sku 唯一键：重了取首条，不抛错
    if not index:
        return None, "不可用（没有带 sku 的条目）"
    ready = sum(1 for r in hydrated if r.get("ies_status") == "ok")
    if declared and ready == 0:
        # 索引声明了配光，却一份都读不出来：这必须整库失败，不能降级成「有条目但没数」
        first = problems[0] if problems else "无"
        return None, f"不可用（{declared} 条声明了 IES 但一份都读不了：{first}）"

    return {"items": hydrated, "index": index,
            "version": doc.get("version"), "origin": str(path),
            "problems": problems, "total": len(hydrated),
            "photometry_ready": ready}, "ok"


def lookup(lib: Optional[Dict[str, Any]], sku: Any) -> Optional[Dict[str, Any]]:
    """按 sku 查库行；未接入/未命中返回 None。"""
    if not lib or not isinstance(sku, str) or not sku:
        return None
    return lib["index"].get(sku)


def library_stats(lib: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """库的体检数字：条目数、配光可用数、类别与色温分布。不排序、不推荐。"""
    if not lib:
        return {"total": 0, "photometry_ready": 0, "by_kind": {}, "by_cct": {}, "problems": []}
    by_kind: Dict[str, int] = {}
    by_cct: Dict[str, int] = {}
    for row in lib["items"]:
        kind = str(row.get("kind") or "未标")
        by_kind[kind] = by_kind.get(kind, 0) + 1
        cct = row.get("cct_k")
        key = str(cct) if cct is not None else "未标"
        by_cct[key] = by_cct.get(key, 0) + 1
    return {"total": lib.get("total", len(lib["items"])),
            "photometry_ready": lib.get("photometry_ready", 0),
            "by_kind": by_kind, "by_cct": by_cct,
            "problems": list(lib.get("problems") or [])}
