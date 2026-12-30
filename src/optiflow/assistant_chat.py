# -*- coding: utf-8 -*-
"""极简统一对话助手（assistant_chat）：把改参、国标检索、视觉审图与新手引导合一。

设计纪律：
1. 用户无需预先选择「对话改参 / 用途识别 / 视觉审图 / 国标 RAG」标签——随便发一句话或一张图即可。
2. 在线模式走 ``chat_multimodal_json``（Gemini 默认 ``gemini-helium`` + ``thinking_level="low"``，
   支持 ``previous_interaction_id`` 多轮状态）。
3. 仅当确实有可执行参数改动时才返回 ``actions`` / ``diff``，且强制过
   ``intent_actions._sanitize_actions`` 白名单；恒返回 ``applied=False``、``requires_confirmation=True``。
4. 未配置大模型或远端失败时 100% 离线确定性兜底（融合意图解析 + GB/T 50034-2024 检索 + 运行上下文引导）。
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence

from .gb_rag import search_gb_clauses
from .intent_actions import _build_diff, _sanitize_actions, parse_controlled_intent
from .llm_client import (
    GEMINI_DEFAULT_MODEL,
    chat_multimodal_json,
    get_lighting_glossary_prompt,
    resolve_llm_config,
)

ASSISTANT_CHAT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "reply": {
            "type": "string",
            "description": "自然、简洁、有条理的简体中文回复（支持分段与 '- ' 列表；用户未明确需求时先给清晰方向或 1-2 个简短问题帮其理清思路）。",
        },
        "recommended_actions": {
            "type": "array",
            "description": "仅在用户明确要求调参/选灯/套标准或图中确实有明确建议修改项时才填写，其余情况留空数组。",
            "items": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "set_target_lux",
                            "set_ceil_h",
                            "set_flux",
                            "filter_lamps",
                            "apply_criteria",
                            "run_dimming",
                            "recommend_lamps",
                        ],
                    },
                    "params": {"type": "object"},
                    "reason": {"type": "string"},
                },
                "required": ["action", "params"],
            },
        },
        "gb_references": {
            "type": "array",
            "items": {"type": "string"},
            "description": "仅引用上下文提供的 GB/T 50034-2024 条文（无相关条文时留空数组）。",
        },
        "follow_ups": {
            "type": "array",
            "items": {"type": "string"},
            "description": "2-3 条简短自然的下一步追问建议（不超过 18 个字为佳）。",
        },
    },
    "required": ["reply", "follow_ups"],
}

_BASE_SYSTEM_PROMPT = (
    "你是光枢（Guangshu）的照明设计助手，擅长用简洁自然的简体中文帮设计师和新手解决照明问题。\n"
    "你可以同时处理：新手引导、房间用途判断、图纸/热力图/C0/UGR/照片/PDF 审图、GB/T 50034-2024 标准问答、"
    "以及受控参数建议。\n"
    "规则：\n"
    "1. 直接回应用户问题，言简意赅、重点先行；如果用户还不知道自己需要什么，先根据当前工程状态给 2-3 个清晰方向。\n"
    "2. 只能引用附件画面与 run_context / gb_hits 中真实存在的数值和条文，严禁臆造。\n"
    "3. 仅当用户想调整参数、筛选灯具、套用国标或画面存在明确可修问题时，才在 recommended_actions 输出白名单动作；"
    "绝不输出改写 IR/STF/文件的动作。\n"
    "4. follow_ups 给 2-3 条简短可点击的下一步建议。"
)
_SYSTEM_PROMPT = f"{_BASE_SYSTEM_PROMPT}\n\n{get_lighting_glossary_prompt()}"


def _build_offline_reply(
    *,
    message: str,
    attachments: Sequence[Dict[str, Any]],
    run_context: Dict[str, Any],
    cur_state: Dict[str, Any],
    gb_hits: Sequence[Dict[str, Any]],
    provider: str,
    model: str,
    llm_error: Optional[str] = None,
) -> Dict[str, Any]:
    text = (message or "").strip()
    lines: List[str] = []
    raw_actions: List[Dict[str, Any]] = []
    gb_refs: List[str] = []

    if llm_error:
        lines.append(f"当前无法连上远程模型（{llm_error}），已先用离线规则帮你处理：")

    # 1) 尝试受控意图解析
    if text:
        intent = parse_controlled_intent(text, current_state=cur_state, llm_config={"enabled": False})
        for a in intent.get("actions") or []:
            raw_actions.append(a)
        if raw_actions:
            lines.append("已识别到可执行的参数调整建议，核对下方变更卡后点「确认应用」才会生效。")

    # 2) 国标条文检索命中
    if gb_hits:
        lines.append("查到相关 GB/T 50034-2024 条文：")
        for h in list(gb_hits)[:2]:
            std = str(h.get("standard") or "GB/T 50034-2024")
            cl = str(h.get("clause_no") or "")
            place = str(h.get("place") or "")
            quote = str(h.get("quote") or "").strip()
            snippet = f"{std} {cl}（{place}）：{quote}" if place else f"{std} {cl}：{quote}"
            gb_refs.append(snippet)
            lines.append(f"- {snippet}")

    # 3) 图纸/上传提示与当前状态引导
    has_att = any(str(a.get("type") or "").lower() in ("image", "document") for a in attachments)
    room_name = str(run_context.get("room_name") or "").strip()
    lum_cnt = run_context.get("luminaire_count")
    avg_lx = run_context.get("predicted_avg_lx")
    target_lx = run_context.get("target_lux") or cur_state.get("target_lux")

    if has_att and not room_name:
        lines.append(
            f"当前为离线模式，无法直接识别上传的图片或 PDF。点右上角「设置」启用 Google Gemini（默认 {GEMINI_DEFAULT_MODEL}）后即可直接看图对话。"
        )
    elif not lines:
        if room_name:
            summary_bits = [f"当前已载入「{room_name}」"]
            if lum_cnt is not None:
                summary_bits.append(f"{lum_cnt} 盏灯位")
            if avg_lx is not None:
                summary_bits.append(f"预估 {avg_lx} lx")
            if target_lx is not None:
                summary_bits.append(f"目标 {target_lx} lx")
            lines.append("，".join(summary_bits) + "。")
            lines.append("你可以直接告诉我你想做什么，比如：")
            lines.append("- 检查当前图纸有没有暗区或均匀度问题")
            lines.append("- 帮我查这个场所的国标照度、UGR 和 LPD 限值")
            lines.append("- 直接说「把目标照度改成 500 lx」或「找 4000K 面板灯」")
        else:
            lines.append("还没选图纸也没关系，你可以直接跟我聊需求，比如：")
            lines.append("- 告诉我房间用途和面积，帮你确定目标照度和灯具方向")
            lines.append("- 问 GB/T 50034-2024 标准限值（会议室 / 办公 / 教室等）")
            lines.append("- 左侧先跑一个示例或上传你的 CAD/照片，我就能帮你看图分析")

    actions, rejected = _sanitize_actions(raw_actions)
    diff = _build_diff(actions, cur_state)
    follow_ups = (
        ["帮我看下当前图暗区在哪", "会议室国标照度是多少？", "目标照度改成 500 lx"]
        if room_name
        else ["普通办公室照度标准是多少？", "不知道从哪一步开始", "视频会议室怎么选灯？"]
    )
    return {
        "ok": True,
        "mode": "offline_deterministic",
        "provider": provider,
        "model": model,
        "interaction_id": None,
        "reply": "\n".join(lines),
        "actions": actions,
        "diff": diff,
        "rejected_actions": rejected,
        "gb_references": gb_refs,
        "follow_ups": follow_ups,
        "llm_error": llm_error,
        "applied": False,
        "requires_confirmation": True,
        "dry_run": True,
    }


def run_assistant_chat(
    message: str,
    *,
    attachments: Sequence[Dict[str, Any]] = (),
    run_context: Optional[Dict[str, Any]] = None,
    current_state: Optional[Dict[str, Any]] = None,
    gb_hits: Optional[Sequence[Dict[str, Any]]] = None,
    previous_interaction_id: Optional[str] = None,
    llm_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """统一 AI 对话入口：自动融合国标检索、运行上下文、多模态图片/PDF 与受控参数建议。"""
    msg = (message or "").strip()
    ctx = dict(run_context or {})
    cur = dict(current_state or {})
    cfg = resolve_llm_config(llm_config)

    hits: List[Dict[str, Any]]
    if gb_hits is not None:
        hits = list(gb_hits)
    elif msg:
        try:
            hits = list(search_gb_clauses(msg, top_k=3).get("hits") or [])
        except Exception:  # noqa: BLE001
            hits = []
    else:
        hits = []

    if not cfg["configured"]:
        return _build_offline_reply(
            message=msg,
            attachments=attachments,
            run_context=ctx,
            cur_state=cur,
            gb_hits=hits,
            provider=cfg["provider"],
            model=cfg["model"],
        )

    compact_gb = [
        {
            "standard": h.get("standard"),
            "clause_no": h.get("clause_no"),
            "place": h.get("place"),
            "quote": h.get("quote"),
            "pdf_page": h.get("pdf_page"),
            "criteria_values": h.get("criteria_values"),
        }
        for h in hits[:3]
    ]
    user_payload = json.dumps(
        {
            "message": msg or "请结合当前图纸或附件，直接给我最关键的判断和下一步建议。",
            "run_context": ctx,
            "current_state": cur,
            "gb_hits": compact_gb,
        },
        ensure_ascii=False,
    )

    res = chat_multimodal_json(
        _SYSTEM_PROMPT,
        user_payload,
        attachments,
        config=cfg,
        timeout=60.0,
        thinking_level="low" if cfg["provider"] == "gemini" else None,
        response_schema=ASSISTANT_CHAT_SCHEMA if cfg["provider"] == "gemini" else None,
        previous_interaction_id=previous_interaction_id,
    )
    if not res.get("ok"):
        return _build_offline_reply(
            message=msg,
            attachments=attachments,
            run_context=ctx,
            cur_state=cur,
            gb_hits=hits,
            provider=cfg["provider"],
            model=cfg["model"],
            llm_error=str(res.get("error") or "模型调用失败"),
        )

    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    raw_actions = data.get("recommended_actions") or data.get("actions") or []
    actions, rejected = _sanitize_actions(raw_actions)
    diff = _build_diff(actions, cur)
    gb_refs = [str(g).strip() for g in (data.get("gb_references") or []) if str(g).strip()][:4]
    follow_ups = [str(q).strip() for q in (data.get("follow_ups") or []) if str(q).strip()][:3]

    return {
        "ok": True,
        "mode": "gemini_multimodal" if cfg["provider"] == "gemini" else "llm_multimodal",
        "provider": cfg["provider"],
        "model": cfg["model"],
        "transport": res.get("transport"),
        "interaction_id": res.get("interaction_id"),
        "reply": str(data.get("reply") or "已收到你的问题。"),
        "actions": actions,
        "diff": diff,
        "rejected_actions": rejected,
        "gb_references": gb_refs,
        "follow_ups": follow_ups,
        "applied": False,
        "requires_confirmation": True,
        "dry_run": True,
    }
