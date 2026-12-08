# -*- coding: utf-8 -*-
"""灯具库：统一记录与候选筛选（Task 1）。

两条数据源都能变成同一份 ``LuminaireRecord``：

1. **旧索引**（``luminaire_index.json``，list 格式，38 条 ieslibrary 清单生成物）——
   字段契约见 `lighting_design/灯具库索引_OPPLE_NVC_20261028.md`。它本身**不含**
   光通量（只有 file/luminaire/lamp/lumcat/manufacturer/hash/download_url/source），
   所以 ``flux_lm`` 允许为 None：拿不到就不编。
2. **内置灯库**（``assets/ies/lamp_library.json``，dict 格式，见 ``lamp_library``）——
   带真实 IES 与由配光积分得到的 ``flux_lm_photometric``。

光通量的取用顺序是显式的 ``flux_used()``：

    flux_lm（厂商额定） > flux_lm_photometric（IES 配光积分） > None

并在每条候选里用 ``flux_source`` 说明本次用的是哪一个 —— 额定值和积分值是两件事，
报告里不能混为一谈。

筛选口径：色温、功率上限是**硬筛**（给了就只留满足的）；光通量差距只做排序，不做门槛。
硬筛后为空时回退到全库按最接近给候选，并给每项标 ``gap`` 与 ``note``——用户看得到
「差在哪」，而不是一个空白列表。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: 型号名里的功率：必须带 W 单位且后面不接字母数字。"L1563" 这类编号没有 W，不会被当成功率。
_POWER_RE = re.compile(r"(\d+(?:\.\d+)?)\s*W(?![A-Za-z0-9])", re.IGNORECASE)
#: 型号码里的色温：只认工程上真实存在的几档，避免把 NPN4502 读成 4502K。
_KNOWN_CCT = (2700, 3000, 3500, 4000, 4500, 5000, 5700, 6500)
_CCT_RE = re.compile(r"(?<!\d)(" + "|".join(str(c) for c in _KNOWN_CCT) + r")(?!\d)")


@dataclass(frozen=True)
class LuminaireRecord:
    """一款灯具的库内记录。

    ``flux_lm`` 是厂商额定光通量，允许缺；``flux_lm_photometric`` 是由 IES
    配光积分得到的光通量（不是额定值）。两者都缺时才真的是没有光通量。
    """

    id: str
    file: str
    manufacturer: str
    lumcat: str
    power_w: Optional[float]
    cct_k: Optional[int]
    flux_lm: Optional[float]
    download_url: str
    source: str
    name: str = ""
    kind: str = ""
    cri: Optional[float] = None
    beam_angle_deg: Optional[float] = None
    flux_lm_photometric: Optional[float] = None
    ies_path: str = ""
    ies_status: str = ""
    source_url: str = ""
    photometry: Any = field(default=None, repr=False, compare=False)

    def flux_used(self) -> Optional[float]:
        """排序用的光通量：额定优先，其次配光积分；都没有就是 None（不拿 0 顶替）。"""
        if self.flux_lm is not None:
            return float(self.flux_lm)
        if self.flux_lm_photometric is not None:
            return float(self.flux_lm_photometric)
        return None

    def flux_source(self) -> str:
        if self.flux_lm is not None:
            return "datasheet"
        if self.flux_lm_photometric is not None:
            return "ies_integrated"
        return "missing"


def parse_attributes(luminaire: str) -> Tuple[Optional[float], Optional[int]]:
    """从型号名解析 (单灯功率 W, 色温 K)；解析不出给 None。

    功率取**最后一个**带 W 的数（型号前缀里的 L1563、L1222 是编号不是功率）；
    色温只在真实档位（2700/3000/3500/4000/4500/5000/5700/6500）里取**最后一个**，
    型号 `NPN4502` 里的 4502 不是色温，不会被误读。
    """
    text = str(luminaire or "")
    powers = _POWER_RE.findall(text)
    power: Optional[float] = float(powers[-1]) if powers else None
    ccts = _CCT_RE.findall(text)
    cct: Optional[int] = int(ccts[-1]) if ccts else None
    return power, cct


def load_index(path: str | Path) -> List[LuminaireRecord]:
    """读旧式灯具库索引 JSON（list）。缺字段按缺省处理，不臆造数值。"""
    p = Path(path)
    raw = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"灯具库索引应为列表，实际是 {type(raw).__name__}：{p}")
    out: List[LuminaireRecord] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("luminaire") or "")
        power, cct = parse_attributes(name)
        flux = item.get("flux_lm")
        out.append(
            LuminaireRecord(
                id=str(item.get("hash") or item.get("file") or name),
                file=str(item.get("file") or ""),
                manufacturer=str(item.get("manufacturer") or ""),
                lumcat=str(item.get("lumcat") or ""),
                power_w=float(power) if power is not None else None,
                cct_k=cct,
                flux_lm=float(flux) if flux is not None else None,
                download_url=str(item.get("download_url") or ""),
                source=str(item.get("source") or ""),
                name=name,
            )
        )
    return out


def from_lamp_library(lib: Optional[Dict[str, Any]]) -> List[LuminaireRecord]:
    """把内置灯库（``lamp_library.load_lamp_library`` 的产物）转成统一记录。"""
    if not lib:
        return []
    out: List[LuminaireRecord] = []
    for row in lib.get("items") or []:
        if not isinstance(row, dict):
            continue
        flux = row.get("flux_lm")
        photo = row.get("flux_lm_photometric")
        out.append(
            LuminaireRecord(
                id=str(row.get("sku") or ""),
                file=str(row.get("ies_file") or ""),
                manufacturer=str(row.get("manufacturer") or ""),
                lumcat=str(row.get("kind") or ""),
                power_w=float(row["power_w"]) if row.get("power_w") is not None else None,
                cct_k=int(row["cct_k"]) if row.get("cct_k") is not None else None,
                flux_lm=float(flux) if flux is not None else None,
                download_url=str(row.get("source_url") or ""),
                source=str(row.get("source_note") or row.get("source_url") or ""),
                name=str(row.get("name") or row.get("model") or ""),
                kind=str(row.get("kind") or ""),
                cri=float(row["cri"]) if row.get("cri") is not None else None,
                beam_angle_deg=(float(row["beam_angle_deg"])
                                if row.get("beam_angle_deg") is not None else None),
                flux_lm_photometric=float(photo) if photo is not None else None,
                ies_path=str(row.get("ies_path") or ""),
                ies_status=str(row.get("ies_status") or ""),
                source_url=str(row.get("source_url") or ""),
                photometry=row.get("_photometry"),
            )
        )
    return out


def _row(rec: LuminaireRecord, gap: Optional[float],
         note: Optional[str] = None) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "id": rec.id,
        "file": rec.file,
        "name": rec.name or rec.file,
        "manufacturer": rec.manufacturer,
        "lumcat": rec.lumcat,
        "kind": rec.kind or rec.lumcat,
        "power_w": rec.power_w,
        "cct_k": rec.cct_k,
        "cri": rec.cri,
        "flux_lm": rec.flux_lm,
        "flux_lm_photometric": rec.flux_lm_photometric,
        "flux_used_lm": rec.flux_used(),
        "flux_source": rec.flux_source(),
        "beam_angle_deg": rec.beam_angle_deg,
        "ies_status": rec.ies_status or None,
        "download_url": rec.download_url,
        "source": rec.source,
        "source_url": rec.source_url,
        "gap": gap,
    }
    if note:
        row["note"] = note
    return row


def _rank(records: Sequence[LuminaireRecord],
          target_flux: float) -> List[Tuple[LuminaireRecord, Optional[float]]]:
    """按与目标流明的距离升序；没有流明值的排最后（按功率升序，功率也缺则更后）。"""
    have = [r for r in records if r.flux_used() is not None]
    miss = [r for r in records if r.flux_used() is None]
    have.sort(key=lambda r: abs(float(r.flux_used()) - target_flux))
    miss.sort(key=lambda r: (r.power_w is None, r.power_w or 0.0))
    ranked: List[Tuple[LuminaireRecord, Optional[float]]] = [
        (r, round(abs(float(r.flux_used()) - target_flux), 1)) for r in have
    ]
    ranked.extend((r, None) for r in miss)
    return ranked


def select_candidates(
    records: Sequence[LuminaireRecord],
    *,
    per_lamp_flux_lm: float,
    cct_k: Optional[int] = None,
    max_power_w: Optional[float] = None,
    limit: int = 5,
) -> List[Dict[str, Any]]:
    """按「单灯目标光通量」挑候选。

    色温与功率上限是硬筛；光通量只排序不设门槛。硬筛后为空 → 回退全库最接近，
    并给每项标 `note` 说明「为什么这些是勉强凑上来的」（Review Focus ①）。
    """
    target = float(per_lamp_flux_lm)
    if target <= 0:
        raise ValueError(f"单灯目标光通量必须为正（收到 {per_lamp_flux_lm!r}）")
    if limit <= 0:
        raise ValueError(f"候选数量上限必须为正（收到 {limit!r}）")
    if not records:
        raise ValueError("灯具库为空：灯库里一条记录都没有，请检查 assets/ies/lamp_library.json")

    pool = list(records)
    if cct_k is not None:
        pool = [r for r in pool if r.cct_k == cct_k]
    if max_power_w is not None:
        cap = float(max_power_w)
        pool = [r for r in pool if r.power_w is None or r.power_w <= cap]

    if pool:
        return [_row(r, gap) for r, gap in _rank(pool, target)[:limit]]

    # 硬筛后一个不剩：给出全库最接近的，并说明筛选条件把候选筛空了
    why = []
    if cct_k is not None:
        why.append(f"色温 {cct_k}K")
    if max_power_w is not None:
        why.append(f"功率≤{max_power_w}W")
    note = ("满足" + "、".join(why) + " 的灯具一款都没有；以下是全库最接近的候选")
    return [_row(r, gap, note) for r, gap in _rank(list(records), target)[:limit]]
