# -*- coding: utf-8 -*-
"""Task 7.1：图纸空间与家具语义用途辅助识别（接通 plan_summary.evaluation_mode）。

安全契约：
1. 始终先运行确定性几何 + 关键词启发式；大模型仅作可选增强。
2. 所有结果强制标明 ``requires_confirmation=True``，只作界面确认建议，绝不静默覆盖国标与评估方式。
3. 置信度 ``confidence < 0.70`` 的家具建议强制保持 ``suggested_mode = "ask"``。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from .geometry import polygon_area
from .llm_client import chat_json, resolve_llm_config
from .plan_summary import _bbox, _is_furniture_space, evaluation_mode

_ROOM_PRESETS = (
    ("视频会议室", ("视频会议", "videoconference", "远程会议", "telepresence", "video meeting"), 750.0, 19, 0.60, "GB/T 50034-2024 表 5.3.2（PDF 第 34 页）"),
    ("高档办公室", ("高档办公", "executive", "董事长", "总经理", "vip"), 500.0, 19, 0.60, "GB/T 50034-2024 表 5.3.2（PDF 第 34 页）"),
    ("设计室", ("设计室", "绘图", "studio", "cad"), 500.0, 19, 0.60, "GB/T 50034-2024 表 5.3.2（PDF 第 34 页）"),
    ("会议室", ("会议", "洽谈", "讨论", "meeting", "conference", "208"), 300.0, 19, 0.60, "GB/T 50034-2024 表 5.3.2（PDF 第 34 页）"),
    ("多媒体教室", ("多媒体教室", "报告厅", "演讲"), 300.0, 19, 0.60, "GB/T 50034-2024 表 5.3.8（PDF 第 37 页）"),
    ("教室", ("教室", "classroom", "阅览室"), 300.0, 19, 0.60, "GB/T 50034-2024 表 5.3.8（PDF 第 37 页）"),
    ("普通办公室", ("办公", "office", "工位", "行政"), 300.0, 19, 0.60, "GB/T 50034-2024 表 5.3.2（PDF 第 34 页）"),
)

_CONFIDENCE_FLOOR = 0.70


def _collect_ir_summary(ir: Dict[str, Any]) -> Dict[str, Any]:
    spaces = [s for st in (ir.get("storeys") or []) for s in (st.get("spaces") or []) if isinstance(s, dict)]
    rooms = [s for s in spaces if not _is_furniture_space(s) and len(s.get("polygon") or []) >= 3]
    main = max(rooms, key=lambda s: polygon_area(s.get("polygon") or []), default=(spaces[0] if spaces else {}))
    main_poly = main.get("polygon") or []
    main_area = round(polygon_area(main_poly), 2) if len(main_poly) >= 3 else float(main.get("area_m2") or 0.0)
    furn_spaces = [s for s in spaces if _is_furniture_space(s)]
    return {
        "room_id": str(main.get("id") or main.get("name") or "room"),
        "room_name": str(main.get("name") or main.get("id") or ""),
        "area_m2": main_area,
        "bbox_m": _bbox(main_poly),
        "ceil_h": main.get("ceil_h") or main.get("ceiling_height_m"),
        "luminaire_count": len(main.get("luminaires") or []),
        "furniture": furn_spaces,
    }


def _heuristic_room(summary: Dict[str, Any], user_hint: str) -> Dict[str, Any]:
    blob = f"{summary['room_name']} {user_hint}".strip().lower()
    for rtype, kws, lux, ugr, u0, cite in _ROOM_PRESETS:
        if any(k.lower() in blob for k in kws):
            conf = 0.85 if any(k.lower() in user_hint.lower() for k in kws) else 0.76
            return {
                "room_type": rtype,
                "target_lux": lux,
                "ugr_max": ugr,
                "u0_min": u0,
                "confidence": conf,
                "basis": f"匹配房间命名/用户描述关键词（面积 {summary['area_m2']} m²，灯位 {summary['luminaire_count']} 盏）",
                "citation": cite,
                "requires_confirmation": True,
            }
    area = float(summary["area_m2"] or 0.0)
    if area >= 60.0 and len(summary["furniture"]) >= 4:
        return {
            "room_type": "会议室",
            "target_lux": 300.0,
            "ugr_max": 19,
            "u0_min": 0.60,
            "confidence": 0.62,
            "basis": f"大跨度房间（{area} m²）配多组家具，按普通会议室候选（若含视频会议请确认 750 lx）",
            "citation": "GB/T 50034-2024 表 5.3.2（PDF 第 34 页）",
            "requires_confirmation": True,
        }
    return {
        "room_type": "普通办公室",
        "target_lux": 300.0,
        "ugr_max": 19,
        "u0_min": 0.60,
        "confidence": 0.55,
        "basis": "未见明确房间用途说明，按 GB/T 50034-2024 通用办公 300 lx 给候选，待人审确认",
        "citation": "GB/T 50034-2024 表 5.3.2（PDF 第 34 页）",
        "requires_confirmation": True,
    }


def _heuristic_furniture(furn_spaces: List[Dict[str, Any]], room_type: str, user_hint: str) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    hint_low = (user_hint or "").lower()
    for idx, f in enumerate(furn_spaces):
        poly = f.get("polygon") or []
        area = round(polygon_area(poly), 2) if len(poly) >= 3 else float(f.get("area_m2") or 0.0)
        verdict = evaluation_mode(f)
        if verdict["mode"] != "ask":
            continue
        is_round_like = bool(verdict.get("metrics", {}).get("hull_ratio", 0.0) >= 0.90 and verdict.get("metrics", {}).get("bbox_fill", 1.0) < 0.90)
        if "圆桌" in hint_low or ("会议" in room_type and is_round_like and area >= 2.0):
            suggested_purpose = "会议讨论圆桌"
            suggested_mode = "surface" if ("开会" in hint_low or "讨论" in hint_low or "会议" in hint_low) else "ask"
            conf = 0.74 if suggested_mode == "surface" else 0.58
        else:
            suggested_purpose = "模糊尺度家具（待定：讨论桌或普通辅助台）"
            suggested_mode = "ask"
            conf = 0.52
        candidates.append(
            {
                "item_id": str(f.get("id") or f.get("name") or f"furn-{idx + 1}"),
                "name": str(f.get("name") or f.get("id") or f"家具-{idx + 1}"),
                "area_m2": area,
                "bbox_m": _bbox(poly),
                "current_mode": verdict["mode"],
                "suggested_purpose": suggested_purpose,
                "suggested_mode": suggested_mode,
                "confidence": round(conf, 2),
                "basis": str(verdict.get("reason") or ""),
                "requires_confirmation": True,
            }
        )
    return candidates


def infer_room_and_furniture_purpose(
    ir: Dict[str, Any],
    *,
    user_hint: str = "",
    llm_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """推断房间国标类别与 `evaluation_mode=ask` 家具语义用途（绝不自动落盘）。"""
    summary = _collect_ir_summary(ir)
    room_cand = _heuristic_room(summary, user_hint)
    furn_cands = _heuristic_furniture(summary["furniture"], room_cand["room_type"], user_hint)

    cfg = resolve_llm_config(llm_config)
    source = "heuristic"
    llm_used = False
    llm_error = None

    if cfg["configured"]:
        sys_p = (
            "你是建筑照明标准助手（依据 GB/T 50034-2024 表 5.3.2/5.3.8：视频会议室=750 lx，高档办公室/设计室=500 lx，会议室/普通办公室/教室=300 lx）。"
            "根据房间与待定家具摘要，输出严格 JSON 对象：\n"
            '{"room_type":"会议室|视频会议室|普通办公室|高档办公室|设计室|教室",'
            '"target_lux":300|500|750,"confidence":0.0~1.0,"basis":"简短理由",'
            '"furniture_suggestions":[{"item_id":"...","suggested_purpose":"...","suggested_mode":"surface|point|ask","confidence":0.0~1.0,"basis":"..."}]}\n'
            "不能把握时 confidence 给 <0.7 且 suggested_mode 给 ask。"
        )
        usr_p = json.dumps(
            {
                "room": {k: v for k, v in summary.items() if k != "furniture"},
                "user_hint": user_hint,
                "ambiguous_furniture": [
                    {"item_id": c["item_id"], "name": c["name"], "area_m2": c["area_m2"], "bbox_m": c["bbox_m"]}
                    for c in furn_cands[:12]
                ],
            },
            ensure_ascii=False,
        )
        resp = chat_json(sys_p, usr_p, config=cfg)
        if resp.get("ok"):
            data = resp["data"]
            llm_used = True
            source = "llm"
            conf = float(data.get("confidence") or room_cand["confidence"])
            rtype = str(data.get("room_type") or room_cand["room_type"])
            lux_val = float(data.get("target_lux") or room_cand["target_lux"])
            if not (100.0 <= lux_val <= 1500.0):
                lux_val = room_cand["target_lux"]
            room_cand = {
                **room_cand,
                "room_type": rtype,
                "target_lux": lux_val,
                "confidence": round(max(0.0, min(1.0, conf)), 2),
                "basis": str(data.get("basis") or room_cand["basis"]),
                "requires_confirmation": True,
            }
            by_id = {
                str(x.get("item_id")): x
                for x in (data.get("furniture_suggestions") or [])
                if isinstance(x, dict) and x.get("item_id")
            }
            for c in furn_cands:
                sug = by_id.get(c["item_id"])
                if not sug:
                    continue
                sconf = round(max(0.0, min(1.0, float(sug.get("confidence") or 0.5))), 2)
                smode = str(sug.get("suggested_mode") or "ask").lower()
                if smode not in ("surface", "point", "ask") or sconf < _CONFIDENCE_FLOOR:
                    smode = "ask"
                c["suggested_purpose"] = str(sug.get("suggested_purpose") or c["suggested_purpose"])
                c["suggested_mode"] = smode
                c["confidence"] = sconf
                c["basis"] = str(sug.get("basis") or c["basis"])
        else:
            llm_error = resp.get("error")

    return {
        "ok": True,
        "source": source,
        "llm_used": llm_used,
        "llm_error": llm_error,
        "applied": False,
        "requires_confirmation": True,
        "room_summary": {k: v for k, v in summary.items() if k != "furniture"},
        "room_candidate": room_cand,
        "furniture_candidates": furn_cands,
        "note": "仅返回带置信度的候选建议；须经人工确认才应用到目标照度与评估方式。",
    }
