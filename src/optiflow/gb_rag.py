# -*- coding: utf-8 -*-
"""Task 7.3：GB/T 50034-2024 条文 RAG 精确检索与页码溯源。

来源纪律：
- 内置复核库每条记录均直接核对过官方扫描版 ``GB_T_50034-2024_建筑照明设计标准.pdf`` 与
  复核版指标表（含精确表号、条文号、PDF 页码及印刷页码）。
- 支持叠加合并用户通过 ``/api/criteria/ingest`` 导入的本地 ``clauses.json``。
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional

#: 核验过的 GB/T 50034-2024 核心条文索引（带 PDF 页码与印刷页码）
VERIFIED_GB_CLAUSES: tuple[dict[str, Any], ...] = (
    {
        "id": "gb-50034-4.1.4",
        "standard": "GB/T 50034-2024",
        "clause_no": "4.1.4 / 表 4.1.4",
        "place": "室内清洁/一般/污染场所维护系数 MF",
        "pdf_page": "24-25",
        "print_page": "18-19",
        "quote": "照明设计的维护系数应按表 4.1.4 选用：室内清洁场所（卧室、办公室、教室、阅览室、商店营业厅等，每年最少擦拭 2 次）维护系数值 0.80；一般 0.70；污染严重 0.60；室外 0.65。",
        "criteria_values": {},
    },
    {
        "id": "gb-50034-4.1.5",
        "standard": "GB/T 50034-2024",
        "clause_no": "4.1.5",
        "place": "照度计算值允许偏差",
        "pdf_page": "25",
        "print_page": "19",
        "quote": "设计照度计算值与照度标准值的允许偏差应为 +20%（条文与表 4.1.4 同页）。",
        "criteria_values": {},
    },
    {
        "id": "gb-50034-4.2.1",
        "standard": "GB/T 50034-2024",
        "clause_no": "4.2.1",
        "place": "工作场所一般照明照度均匀度 U0",
        "pdf_page": "25",
        "print_page": "19",
        "quote": "工作场所一般照明照度均匀度应符合下列规定：1 一般场所不应低于 0.4；2 长时间工作的场所不应低于 0.6；3 对视觉要求高的场所不应低于 0.7。",
        "criteria_values": {"uniformity_u0": 0.60},
    },
    {
        "id": "gb-50034-4.3.1",
        "standard": "GB/T 50034-2024",
        "clause_no": "4.3.1 / 5.1.2",
        "place": "眩光限制与统一眩光值 UGR",
        "pdf_page": "27, 31",
        "print_page": "21, 25",
        "quote": "5.1.2 公共建筑和工业建筑常用房间或场所的不舒适眩光应采用统一眩光值（UGR）评价，并应按附录 A 计算，最大允许值不宜超过第 5 章规定。",
        "criteria_values": {"ugr": 19.0},
    },
    {
        "id": "gb-50034-5.3.2-meeting",
        "standard": "GB/T 50034-2024",
        "clause_no": "5.3.2 / 表 5.3.2",
        "place": "会议室（办公建筑照明标准值）",
        "pdf_page": "34",
        "print_page": "28",
        "quote": "表 5.3.2 会议室：参考平面及其高度 0.75m 水平面，照度标准值 300 lx，UGR <= 19，U0 >= 0.60，Ra >= 80。",
        "criteria_values": {"illuminance_avg": 300.0, "ugr": 19.0, "uniformity_u0": 0.60, "ra": 80.0},
    },
    {
        "id": "gb-50034-5.3.2-video-meeting",
        "standard": "GB/T 50034-2024",
        "clause_no": "5.3.2 / 表 5.3.2",
        "place": "视频会议室（办公建筑照明标准值）",
        "pdf_page": "34",
        "print_page": "28",
        "quote": "表 5.3.2 视频会议室：参考平面及其高度 0.75m 水平面，照度标准值 750 lx，UGR <= 19，U0 >= 0.60，Ra >= 80。",
        "criteria_values": {"illuminance_avg": 750.0, "ugr": 19.0, "uniformity_u0": 0.60, "ra": 80.0},
    },
    {
        "id": "gb-50034-5.3.2-office",
        "standard": "GB/T 50034-2024",
        "clause_no": "5.3.2 / 表 5.3.2",
        "place": "普通办公室（办公建筑照明标准值）",
        "pdf_page": "34",
        "print_page": "28",
        "quote": "表 5.3.2 普通办公室：参考平面及其高度 0.75m 水平面，照度标准值 300 lx，UGR <= 19，U0 >= 0.60，Ra >= 80。",
        "criteria_values": {"illuminance_avg": 300.0, "ugr": 19.0, "uniformity_u0": 0.60, "ra": 80.0},
    },
    {
        "id": "gb-50034-5.3.2-exec-office",
        "standard": "GB/T 50034-2024",
        "clause_no": "5.3.2 / 表 5.3.2",
        "place": "高档办公室 / 设计室（办公建筑照明标准值）",
        "pdf_page": "34",
        "print_page": "28",
        "quote": "表 5.3.2 高档办公室（0.75m 水平面）/ 设计室（实际工作面）：照度标准值 500 lx，UGR <= 19，U0 >= 0.60，Ra >= 80。",
        "criteria_values": {"illuminance_avg": 500.0, "ugr": 19.0, "uniformity_u0": 0.60, "ra": 80.0},
    },
    {
        "id": "gb-50034-5.3.2-hall",
        "standard": "GB/T 50034-2024",
        "clause_no": "5.3.2 / 表 5.3.2",
        "place": "服务大厅、营业厅 / 接待室前台",
        "pdf_page": "34",
        "print_page": "28",
        "quote": "表 5.3.2 服务大厅、营业厅（0.75m 水平面）：300 lx，UGR <= 22，U0 >= 0.40，Ra >= 80；接待室、前台：200 lx，U0 >= 0.40，Ra >= 80。",
        "criteria_values": {"illuminance_avg": 300.0, "ugr": 22.0, "uniformity_u0": 0.40, "ra": 80.0},
    },
    {
        "id": "gb-50034-5.3.8-classroom",
        "standard": "GB/T 50034-2024",
        "clause_no": "5.3.8 / 表 5.3.8",
        "place": "教室、阅览室、多媒体教室（教育建筑）",
        "pdf_page": "37",
        "print_page": "31",
        "quote": "表 5.3.8 教室、阅览室（课桌面）及多媒体教室（0.75m 水平面）：300 lx，UGR <= 19，U0 >= 0.60，Ra >= 80；计算机教室 500 lx；教室黑板 500 lx。",
        "criteria_values": {"illuminance_avg": 300.0, "ugr": 19.0, "uniformity_u0": 0.60, "ra": 80.0},
    },
    {
        "id": "gb-50034-6.3.5-lpd",
        "standard": "GB/T 50034-2024",
        "clause_no": "6.3.5 / 表 6.3.5",
        "place": "办公用途场所 LPD 照明功率密度目标值",
        "pdf_page": "65",
        "print_page": "56",
        "quote": "表 6.3.5 办公场所照明功率密度目标值：普通办公室、会议室 <= 6.5 W/m²；高档办公室、设计室 <= 9.5 W/m²；服务大厅 <= 8.0 W/m²（现行值同须符合 GB 55015）。",
        "criteria_values": {"lpd_target": 6.5},
    },
    {
        "id": "gb-50034-6.3.15-lpd",
        "standard": "GB/T 50034-2024",
        "clause_no": "6.3.15 / 表 6.3.15",
        "place": "走廊、网络中心、机房通用房间 LPD 目标值",
        "pdf_page": "72-73",
        "print_page": "63-64",
        "quote": "表 6.3.15 通用房间 LPD 目标值：普通走廊 <= 1.5 W/m²；高档走廊 <= 2.5 W/m²；网络中心/计算机站 <= 9.5 W/m²；风机房 <= 2.5 W/m²。",
        "criteria_values": {},
    },
)


def _tokenize(text: str) -> List[str]:
    s = (text or "").strip().lower()
    chars = [c for c in s if c.isalnum() or "\u4e00" <= c <= "\u9fff"]
    bigrams = [chars[i] + chars[i + 1] for i in range(len(chars) - 1)]
    return chars + bigrams


def _bm25_score(query: str, doc_text: str) -> float:
    q_toks = _tokenize(query)
    d_toks = _tokenize(doc_text)
    if not q_toks or not d_toks:
        return 0.0
    d_set = set(d_toks)
    char_q = [t for t in q_toks if len(t) == 1]
    bi_q = [t for t in q_toks if len(t) == 2]
    char_hits = sum(1 for t in set(char_q) if t in d_set)
    bi_hits = sum(1 for t in set(bi_q) if t in d_set)
    score = char_hits * 1.0 + bi_hits * 2.5
    if (query or "").strip().lower() in doc_text.lower():
        score += 10.0
    return round(score / math.sqrt(len(d_set) + 4.0), 3)


def search_gb_clauses(
    query: str,
    *,
    lib_dir: Optional[str | Path] = None,
    top_k: int = 5,
) -> Dict[str, Any]:
    """检索 GB/T 50034-2024 核验条文及本地 PDF 入库条文，带页码与一键套用判据载荷。"""
    q = (query or "").strip()
    corpus: List[Dict[str, Any]] = [dict(row, source="verified_builtin") for row in VERIFIED_GB_CLAUSES]

    if lib_dir:
        extra_file = Path(lib_dir) / "clauses.json"
        if extra_file.is_file():
            try:
                loaded = json.loads(extra_file.read_text(encoding="utf-8"))
                for cl in loaded.get("clauses") or []:
                    if isinstance(cl, dict) and cl.get("quote"):
                        corpus.append(
                            {
                                "id": f"local-{cl.get('clause_no')}-{cl.get('page')}",
                                "standard": "本地导入 PDF",
                                "clause_no": str(cl.get("clause_no") or "—"),
                                "place": "上传 PDF 切片条文",
                                "pdf_page": str(cl.get("page") or "—"),
                                "print_page": "—",
                                "quote": str(cl.get("quote") or ""),
                                "criteria_values": {},
                                "source": "local_pdf",
                            }
                        )
            except Exception:  # noqa: BLE001
                pass

    scored: List[Dict[str, Any]] = []
    for item in corpus:
        blob = f"{item.get('place', '')} {item.get('clause_no', '')} {item.get('quote', '')}"
        sc = _bm25_score(q, blob) if q else 1.0
        if not q or sc > 0.4:
            scored.append({**item, "score": sc})

    scored.sort(key=lambda r: -r["score"])
    hits = scored[: max(1, int(top_k))]
    return {
        "ok": True,
        "query": q,
        "count": len(hits),
        "hits": hits,
    }
