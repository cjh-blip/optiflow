# -*- coding: utf-8 -*-
"""Task 7.2：产品内受控对话式改参（只出白名单结构化动作 JSON + 参数 diff 预览）。

红线约束：
1. 模型或规则解析器**绝不直接写 IR / STF / criteria 文件**。
2. 仅允许白名单动作（``set_target_lux`` / ``set_ceil_h`` / ``set_flux`` /
   ``filter_lamps`` / ``apply_criteria`` / ``run_dimming`` / ``recommend_lamps``）。
3. 任意越界动作全部丢弃并记录到 ``rejected_actions``，结果强制标 ``dry_run=True``。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from .llm_client import chat_json, resolve_llm_config

ALLOWED_ACTIONS = frozenset(
    {
        "set_target_lux",
        "set_ceil_h",
        "set_flux",
        "filter_lamps",
        "apply_criteria",
        "run_dimming",
        "recommend_lamps",
    }
)

_KIND_ALIASES = (
    ("面板灯", "panel"),
    ("panel", "panel"),
    ("筒灯", "downlight"),
    ("downlight", "downlight"),
    ("线性", "linear"),
    ("条形", "linear"),
    ("linear", "linear"),
    ("点式", "point"),
)

_ROOM_CRITERIA_PRESETS: Tuple[Tuple[Tuple[str, ...], Dict[str, Any]], ...] = (
    (("视频会议",), {"illuminance_avg": 750.0, "uniformity_u0": 0.60, "ugr": 19.0, "ra": 80.0}),
    (("高档办公", "设计室"), {"illuminance_avg": 500.0, "uniformity_u0": 0.60, "ugr": 19.0, "ra": 80.0}),
    (("普通办公", "普通会议", "会议室"), {"illuminance_avg": 300.0, "uniformity_u0": 0.60, "ugr": 19.0, "ra": 80.0, "lpd_target": 6.5}),
)


def _deterministic_parse(text: str) -> List[Dict[str, Any]]:
    raw = (text or "").strip()
    if not raw:
        return []
    low = raw.lower()
    actions: List[Dict[str, Any]] = []

    # 1) 房间国标判据整体套用
    if any(k in raw for k in ("国标", "判据", "标准")) and any(
        any(kw in raw for kw in kws) for kws, _ in _ROOM_CRITERIA_PRESETS
    ):
        for kws, vals in _ROOM_CRITERIA_PRESETS:
            if any(kw in raw for kw in kws):
                actions.append({"action": "apply_criteria", "params": dict(vals), "reason": f"按 {'/'.join(kws)} GB/T 50034-2024 标准设判据"})
                break

    # 2) 目标照度修改
    m_lux = re.search(
        r"(?:目标照度|照度(?:标准)?|target_?lux|调光(?:目标)?)\s*(?:改成|改为|设为|调整到|调到|调至|是|=|:|：|为)?\s*(\d{2,4}(?:\.\d+)?)\s*(?:lx|勒克斯)?",
        raw,
        re.I,
    )
    if not m_lux:
        m_lux = re.search(r"(\d{2,4}(?:\.\d+)?)\s*(?:lx|勒克斯)", raw, re.I)
    if m_lux and ("照度" in raw or "lx" in low or "勒克斯" in raw):
        val = float(m_lux.group(1))
        if 50.0 <= val <= 2000.0:
            actions.append({"action": "set_target_lux", "params": {"value": val}, "reason": f"设置目标照度 {val:g} lx"})

    # 3) 净高修改
    m_h = re.search(r"(?:净高|层高|吊顶高度|ceil_?h)\s*(?:改成|改为|设为|调到|调至|是|=|:|：|为)?\s*(\d+(?:\.\d+)?)\s*(?:m|米)?", raw, re.I)
    if m_h:
        h = float(m_h.group(1))
        if 2.0 <= h <= 25.0:
            actions.append({"action": "set_ceil_h", "params": {"value": round(h, 2)}, "reason": f"设置净高 {h:g} m"})

    # 4) 光通量修改
    m_flx = re.search(r"(?:光通量|flux)\s*(?:改成|改为|设为|调到|调至|=|:|：|为)?\s*(\d{3,5}(?:\.\d+)?)\s*(?:lm|流明)?", raw, re.I)
    if m_flx:
        flx = float(m_flx.group(1))
        if 100.0 <= flx <= 50000.0:
            actions.append({"action": "set_flux", "params": {"value": flx}, "reason": f"设置单灯光通量 {flx:g} lm"})

    # 5) 筛选灯具（CCT / 功率上限 / 最小光通量 / 类型）
    if any(k in raw for k in ("筛选", "找", "选灯", "面板灯", "筒灯", "线性", "过滤")):
        filt: Dict[str, Any] = {}
        for kw, kind_val in _KIND_ALIASES:
            if kw in low:
                filt["kind"] = kind_val
                break
        if mc := re.search(r"(\d{4})\s*k\b", raw, re.I):
            filt["cct_k"] = int(mc.group(1))
        if mp := re.search(r"(\d+(?:\.\d+)?)\s*w\s*(?:以下|以内|上限)?", raw, re.I):
            filt["max_power"] = float(mp.group(1))
        if mf := re.search(r"(\d{3,5})\s*lm\s*(?:以上|起)?", raw, re.I):
            filt["min_flux"] = float(mf.group(1))
        if filt:
            actions.append({"action": "filter_lamps", "params": filt, "reason": "更新灯库筛选条件"})

    # 6) 调光优化触发
    if "调光" in raw and any(k in raw for k in ("跑", "运行", "优化", "执行", "试算")):
        dp: Dict[str, Any] = {}
        if m_lux:
            dp["target_lx"] = float(m_lux.group(1))
        if mu := re.search(r"(?:均匀度|u0)\s*(?:>=|≥|达到|设为|=)?\s*(0\.\d+)", raw, re.I):
            dp["target_u0"] = float(mu.group(1))
        actions.append({"action": "run_dimming", "params": dp, "reason": "建议触发 DALI 调光预估"})

    return actions


def _sanitize_actions(raw_actions: Any) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    kept: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    if not isinstance(raw_actions, list):
        return kept, rejected
    for item in raw_actions:
        if not isinstance(item, dict):
            continue
        act = str(item.get("action") or "").strip()
        params = item.get("params") if isinstance(item.get("params"), dict) else {}
        if act not in ALLOWED_ACTIONS:
            rejected.append({"action": act or "unknown", "reason": "不在受控白名单内，已拦截"})
            continue
        clean: Dict[str, Any] = {}
        try:
            if act == "set_target_lux":
                v = float(params["value"])
                if not (50.0 <= v <= 2000.0):
                    raise ValueError("target_lux 超出 [50, 2000] 范围")
                clean["value"] = round(v, 1)
            elif act == "set_ceil_h":
                v = float(params["value"])
                if not (2.0 <= v <= 25.0):
                    raise ValueError("ceil_h 超出 [2.0, 25.0] 范围")
                clean["value"] = round(v, 2)
            elif act == "set_flux":
                v = float(params["value"])
                if not (100.0 <= v <= 50000.0):
                    raise ValueError("flux 超出 [100, 50000] 范围")
                clean["value"] = round(v, 1)
            elif act == "filter_lamps":
                if params.get("kind") in ("point", "panel", "downlight", "linear", ""):
                    clean["kind"] = str(params["kind"])
                if params.get("cct_k") is not None:
                    clean["cct_k"] = int(params["cct_k"])
                if params.get("max_power") is not None:
                    clean["max_power"] = float(params["max_power"])
                if params.get("min_flux") is not None:
                    clean["min_flux"] = float(params["min_flux"])
                if params.get("q"):
                    clean["q"] = str(params["q"])[:60]
            elif act == "apply_criteria":
                for k in ("illuminance_avg", "uniformity_u0", "ugr", "ra", "lpd_target"):
                    if params.get(k) is not None:
                        clean[k] = float(params[k])
            elif act in ("run_dimming", "recommend_lamps"):
                for k in ("target_lx", "target_u0", "cct_k", "max_power"):
                    if params.get(k) is not None:
                        clean[k] = float(params[k])
                if "group_by_model" in params:
                    clean["group_by_model"] = bool(params["group_by_model"])
        except Exception as exc:  # noqa: BLE001
            rejected.append({"action": act, "reason": f"参数校验未过：{exc}"})
            continue
        kept.append({"action": act, "params": clean, "reason": str(item.get("reason") or act)})
    return kept, rejected


def _build_diff(actions: List[Dict[str, Any]], cur: Dict[str, Any]) -> List[Dict[str, Any]]:
    diff: List[Dict[str, Any]] = []
    for a in actions:
        act = a["action"]
        p = a["params"]
        if act == "set_target_lux":
            diff.append({"field": "target_lux", "label": "目标照度 (lx)", "before": cur.get("target_lux"), "after": p["value"], "target": "ui.target"})
        elif act == "set_ceil_h":
            diff.append({"field": "ceil_h", "label": "房间净高 (m)", "before": cur.get("ceil_h"), "after": p["value"], "target": "ui.ceil"})
        elif act == "set_flux":
            diff.append({"field": "flux", "label": "单灯光通量 (lm)", "before": cur.get("flux"), "after": p["value"], "target": "ui.flux"})
        elif act == "filter_lamps":
            for k, lbl in (("kind", "灯具类型"), ("cct_k", "色温 (K)"), ("max_power", "功率上限 (W)"), ("min_flux", "光通量下限 (lm)"), ("q", "关键词")):
                if k in p:
                    diff.append({"field": f"lamp.{k}", "label": f"选灯筛选·{lbl}", "before": cur.get(f"lamp_{k}"), "after": p[k], "target": "ui.lamp_filter"})
        elif act == "apply_criteria":
            for k, v in p.items():
                diff.append({"field": f"criteria.{k}", "label": f"国标判据·{k}", "before": (cur.get("criteria") or {}).get(k), "after": v, "target": "POST /api/criteria"})
        elif act == "run_dimming":
            diff.append({"field": "dimming", "label": "运行 DALI 调光", "before": "未运行", "after": json.dumps(p, ensure_ascii=False), "target": "POST /api/photometry/dimming"})
        elif act == "recommend_lamps":
            diff.append({"field": "recommend", "label": "运行快速选灯", "before": "—", "after": json.dumps(p, ensure_ascii=False), "target": "POST /api/lamps/recommend"})
    return diff


def parse_controlled_intent(
    text: str,
    *,
    current_state: Optional[Dict[str, Any]] = None,
    llm_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """解析受控自然语言参数修改请求，仅返回动作 JSON + diff 预览，绝不写磁盘。"""
    cur = dict(current_state or {})
    raw_actions = _deterministic_parse(text)
    source = "heuristic"
    llm_used = False
    llm_error = None
    rejected: List[Dict[str, Any]] = []

    cfg = resolve_llm_config(llm_config)
    if cfg["configured"] and not raw_actions and (text or "").strip():
        sys_p = (
            "你是受控参数解析器。只能从白名单动作中选择并输出 JSON："
            '{"actions":[{"action":"set_target_lux|set_ceil_h|set_flux|filter_lamps|apply_criteria|run_dimming|recommend_lamps","params":{...},"reason":"..."}]}。\n'
            "绝对禁止输出写文件、删文件或改 IR 的动作。"
        )
        usr_p = json.dumps({"text": text, "current_state": cur}, ensure_ascii=False)
        resp = chat_json(sys_p, usr_p, config=cfg)
        if resp.get("ok"):
            llm_used = True
            source = "llm"
            raw_actions = resp["data"].get("actions") or []
        else:
            llm_error = resp.get("error")

    actions, rej = _sanitize_actions(raw_actions)
    rejected.extend(rej)
    diff = _build_diff(actions, cur)
    return {
        "ok": True,
        "dry_run": True,
        "applied": False,
        "requires_confirmation": True,
        "source": source,
        "llm_used": llm_used,
        "llm_error": llm_error,
        "actions": actions,
        "rejected_actions": rejected,
        "diff": diff,
        "note": "仅生成受控 diff 预览；须人工点击「确认应用」才调用既有校验接口生效。",
    }
