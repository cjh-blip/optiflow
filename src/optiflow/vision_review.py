# -*- coding: utf-8 -*-
"""多模态「视觉审图」：基于 Gemini Interactions API 分析图纸/热力图/C0/UGR/照片/PDF。

设计纪律：
1. 无大模型配置时 100% 离线确定性兜底：仅依据数值上下文诚实核查，绝不编造图像细节。
2. 所有模型建议动作强制经过 ``intent_actions._sanitize_actions`` 白名单过滤，越界动作丢弃记录。
3. 恒返回 ``dry_run=True``、``applied=False``、``requires_confirmation=True``，绝不静默改盘。
4. 支持 ``previous_interaction_id`` 多轮状态追问。
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence

from .intent_actions import _build_diff, _sanitize_actions
from .llm_client import GEMINI_DEFAULT_MODEL, chat_multimodal_json, resolve_llm_config

VISION_REVIEW_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "description": "中文总体审图结论（1-3 句）。"},
        "scene_assessment": {
            "type": "object",
            "properties": {
                "visual_type": {"type": "string", "description": "图像类型，如核对图/等照度热力图/C0朝向图/UGR眩光图/现场照片/报表PDF。"},
                "uniformity_impression": {"type": "string", "description": "均匀度或暗区/过曝区域的视觉印象。"},
                "glare_or_orientation_note": {"type": "string", "description": "眩光风险、C0 朝向或遮挡观察。"},
            },
        },
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "severity": {"type": "string", "enum": ["high", "medium", "low"]},
                    "category": {"type": "string", "description": "照度/均匀度/眩光/配光朝向/能效LPD/空间布局/图纸核对。"},
                    "title": {"type": "string"},
                    "detail": {"type": "string"},
                },
                "required": ["severity", "title", "detail"],
            },
        },
        "recommended_actions": {
            "type": "array",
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
            "description": "关联的 GB/T 50034-2024 条文提示。",
        },
        "follow_up_questions": {
            "type": "array",
            "items": {"type": "string"},
            "description": "建议用户继续追问的 2-3 个具体问题。",
        },
    },
    "required": ["summary", "findings", "recommended_actions", "follow_up_questions"],
}

_SYSTEM_PROMPT = (
    "你是光枢（Guangshu）的资深照明工程视觉审图顾问，熟悉 GB/T 50034-2024 与 DIALux 仿真校验。\n"
    "请结合附件图像/PDF 与提供的运行数值摘要，用简体中文输出严格符合 schema 的 JSON：\n"
    "1. 只陈述图面与上下文中确实可见或可推导的事实，未提供的值严禁臆造。\n"
    "2. 若给出 recommended_actions，只能使用白名单动作（set_target_lux / set_ceil_h / set_flux / "
    "filter_lamps / apply_criteria / run_dimming / recommend_lamps），严禁提出直接改写 IR/STF/磁盘文件的操作。\n"
    "3. 给出 2-3 条可点击的 follow_up_questions，帮助用户继续定位暗区、眩光或选灯调整方向。"
)


def _num(val: Any) -> Optional[float]:
    try:
        if val is None or val == "":
            return None
        return float(val)
    except (TypeError, ValueError):
        return None


def _build_offline_review(
    *,
    attachments: Sequence[Dict[str, Any]],
    source_label: str,
    run_context: Dict[str, Any],
    cur_state: Dict[str, Any],
    provider: str,
    model: str,
    llm_error: Optional[str] = None,
) -> Dict[str, Any]:
    findings: List[Dict[str, str]] = []
    raw_actions: List[Dict[str, Any]] = []
    gb_refs: List[str] = []

    avg_lx = _num(run_context.get("predicted_avg_lx"))
    target_lx = _num(run_context.get("target_lux") or cur_state.get("target_lux"))
    u0 = _num(run_context.get("predicted_u0"))
    lpd = _num(run_context.get("predicted_lpd_w_m2"))
    lum_cnt = run_context.get("luminaire_count")

    if avg_lx is not None and target_lx is not None and target_lx > 0:
        ratio = avg_lx / target_lx
        if ratio < 0.85:
            findings.append(
                {
                    "severity": "high",
                    "category": "照度",
                    "title": f"预估平均照度偏低（{avg_lx:.1f} lx < 目标 {target_lx:.0f} lx）",
                    "detail": "离线数值核查显示当前预估工作面平均照度低于目标值 15% 以上，建议重新选灯提高光通量。",
                }
            )
            raw_actions.append(
                {"action": "recommend_lamps", "params": {"target_lx": round(target_lx, 1)}, "reason": "按目标照度重新筛选高光效方案"}
            )
            gb_refs.append("GB/T 50034-2024：工作面维持平均照度应满足对应场所标准值（常见办公 300 lx / 高档办公 500 lx / 视频会议 750 lx）。")
        elif ratio > 1.35:
            findings.append(
                {
                    "severity": "medium",
                    "category": "能效LPD",
                    "title": f"预估平均照度偏高（{avg_lx:.1f} lx，目标 {target_lx:.0f} lx）",
                    "detail": "存在过照节能空间，建议试算 DALI 分组调光压低功率。",
                }
            )
            raw_actions.append(
                {"action": "run_dimming", "params": {"target_lx": round(target_lx, 1)}, "reason": "过照区间建议试算 DALI 调光节能"}
            )

    if u0 is not None and u0 < 0.60:
        findings.append(
            {
                "severity": "medium",
                "category": "均匀度",
                "title": f"预估均匀度 U₀ 偏低（{u0:.2f} < 0.60）",
                "detail": "建议核查灯具配光宽窄及 C0 朝向，或重新筛选宽配光灯具。",
            }
        )
        raw_actions.append(
            {"action": "recommend_lamps", "params": {"target_u0": 0.60}, "reason": "尝试改善工作面照度均匀度"}
        )
        gb_refs.append("GB/T 50034-2024：一般办公/会议场所参考平面照度均匀度 U₀ 宜 ≥ 0.60。")

    if lpd is not None and lpd > 8.0:
        findings.append(
            {
                "severity": "high",
                "category": "能效LPD",
                "title": f"预估功率密度 LPD 偏高（{lpd:.2f} W/m²）",
                "detail": "超出常见办公节能参考值 8.0 W/m²，建议优先筛选高光效灯具或启用 DALI 调光。",
            }
        )
        raw_actions.append(
            {"action": "run_dimming", "params": {"target_lx": round(target_lx or 300.0, 1)}, "reason": "通过调光降低运行 LPD"}
        )

    has_upload = any(str(a.get("type") or "").lower() in ("image", "document") for a in attachments)
    if llm_error:
        notice = f"远程模型调用失败，已回退至离线数值核查：{llm_error}"
    elif has_upload and not run_context:
        notice = f"当前为离线确定性模式，无法直接识别上传图像/PDF 内容；启用 Google Gemini（默认 {GEMINI_DEFAULT_MODEL}）后可进行多模态视觉审图。"
    else:
        notice = (
            f"当前为离线确定性模式（未启用外部模型），已基于数值上下文完成核查"
            f"（对象：{source_label or '当前运行'}）。配置 Google Gemini API Key（默认 {GEMINI_DEFAULT_MODEL}）后可叠加多模态视觉审图。"
        )

    if not findings:
        findings.append(
            {
                "severity": "low",
                "category": "图纸核对",
                "title": "离线模式未检出数值硬越界",
                "detail": (
                    f"已核查上下文（灯具数：{lum_cnt if lum_cnt is not None else '未知'}，"
                    f"目标照度：{target_lx:.0f} lx）"
                    if target_lx is not None
                    else "已进入离线安全兜底；未解析到可计算的数值超限项。"
                )
                + f"。启用 Google Gemini（{GEMINI_DEFAULT_MODEL}）可进行图面暗区、眩光与空间布置的多模态识别。",
            }
        )

    actions, rejected = _sanitize_actions(raw_actions)
    diff = _build_diff(actions, cur_state)
    return {
        "ok": True,
        "mode": "offline_deterministic",
        "provider": provider,
        "model": model,
        "interaction_id": None,
        "source_label": source_label,
        "summary": notice,
        "scene_assessment": {
            "visual_type": source_label or "离线数值核查",
            "uniformity_impression": "离线模式下未对像素图像执行视觉分析",
            "glare_or_orientation_note": "如需视觉辨识暗区、C0 朝向或现场照片，请在「模型设置」启用 Gemini",
        },
        "findings": findings,
        "actions": actions,
        "diff": diff,
        "rejected_actions": rejected,
        "gb_references": gb_refs,
        "follow_up_questions": [
            "当前暗区集中在哪些工位或角落？",
            "是否需要切换 4000K 高光效面板灯并重跑调光？",
            "这间房按 GB/T 50034-2024 应执行哪档照度与 UGR 限值？",
        ],
        "llm_error": llm_error,
        "applied": False,
        "requires_confirmation": True,
        "dry_run": True,
    }


def review_lighting_visual(
    attachments: Sequence[Dict[str, Any]],
    *,
    question: str = "",
    source_label: str = "",
    run_context: Optional[Dict[str, Any]] = None,
    current_state: Optional[Dict[str, Any]] = None,
    previous_interaction_id: Optional[str] = None,
    llm_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """执行多模态照明视觉审图；无模型或远端失败时自动回退至离线确定性核查。"""
    ctx = dict(run_context or {})
    cur = dict(current_state or {})
    cfg = resolve_llm_config(llm_config)

    if not cfg["configured"]:
        return _build_offline_review(
            attachments=attachments,
            source_label=source_label,
            run_context=ctx,
            cur_state=cur,
            provider=cfg["provider"],
            model=cfg["model"],
        )

    prompt_obj: Dict[str, Any] = {
        "source_label": source_label or "上传附件",
        "question": (question or "请对这张照明图/照片/报表进行专业视觉审图，指出最关键问题并给出受控调整建议。").strip(),
        "run_context": ctx,
        "current_state": cur,
    }
    user_prompt = json.dumps(prompt_obj, ensure_ascii=False)

    res = chat_multimodal_json(
        _SYSTEM_PROMPT,
        user_prompt,
        attachments,
        config=cfg,
        timeout=60.0,
        thinking_level="low" if cfg["provider"] == "gemini" else None,
        response_schema=VISION_REVIEW_SCHEMA if cfg["provider"] == "gemini" else None,
        previous_interaction_id=previous_interaction_id,
    )
    if not res.get("ok"):
        return _build_offline_review(
            attachments=attachments,
            source_label=source_label,
            run_context=ctx,
            cur_state=cur,
            provider=cfg["provider"],
            model=cfg["model"],
            llm_error=str(res.get("error") or "模型调用失败"),
        )

    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    raw_actions = data.get("recommended_actions") or data.get("actions") or []
    actions, rejected = _sanitize_actions(raw_actions)
    diff = _build_diff(actions, cur)

    findings_out: List[Dict[str, str]] = []
    for f in data.get("findings") or []:
        if not isinstance(f, dict):
            continue
        sev = str(f.get("severity") or "medium").strip().lower()
        if sev not in ("high", "medium", "low"):
            sev = "medium"
        findings_out.append(
            {
                "severity": sev,
                "category": str(f.get("category") or "综合"),
                "title": str(f.get("title") or "审图发现"),
                "detail": str(f.get("detail") or ""),
            }
        )

    follow_ups = [str(q).strip() for q in (data.get("follow_up_questions") or []) if str(q).strip()][:4]
    gb_refs = [str(g).strip() for g in (data.get("gb_references") or []) if str(g).strip()][:6]
    assessment = data.get("scene_assessment") if isinstance(data.get("scene_assessment"), dict) else {}

    return {
        "ok": True,
        "mode": "gemini_multimodal" if cfg["provider"] == "gemini" else "llm_multimodal",
        "provider": cfg["provider"],
        "model": cfg["model"],
        "transport": res.get("transport"),
        "interaction_id": res.get("interaction_id"),
        "source_label": source_label,
        "summary": str(data.get("summary") or "已完成多模态视觉审图。"),
        "scene_assessment": assessment,
        "findings": findings_out,
        "actions": actions,
        "diff": diff,
        "rejected_actions": rejected,
        "gb_references": gb_refs,
        "follow_up_questions": follow_ups,
        "applied": False,
        "requires_confirmation": True,
        "dry_run": True,
    }
