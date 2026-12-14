# -*- coding: utf-8 -*-
"""Tests for Phase 7 v1.0.0 modules: llm_client, purpose_infer, intent_actions, gb_rag."""
from __future__ import annotations

from optiflow import gb_rag, intent_actions, llm_client, purpose_infer


def _sample_ir_with_round_table() -> dict:
    return {
        "storeys": [
            {
                "name": "F1",
                "spaces": [
                    {
                        "id": "room-208",
                        "name": "208视频会议室",
                        "ceil_h": 3.98,
                        "polygon": [[0.0, 0.0], [11.9, 0.0], [11.9, 8.78], [0.0, 8.78]],
                        "area_m2": 104.48,
                        "luminaires": [{"x": 2.0, "y": 2.0}] * 28,
                    },
                    {
                        "id": "furn-round",
                        "name": "家具_ROUND_TABLE_01",
                        # 8-gon circle approximation (~2.8 m2): hull=1.0, bbox_fill~0.79 -> mode="ask"
                        "polygon": [
                            [5.0, 4.0],
                            [5.7, 4.3],
                            [6.0, 5.0],
                            [5.7, 5.7],
                            [5.0, 6.0],
                            [4.3, 5.7],
                            [4.0, 5.0],
                            [4.3, 4.3],
                        ],
                    },
                ],
            }
        ]
    }


def test_llm_client_unconfigured_fallback() -> None:
    cfg = llm_client.resolve_llm_config({"enabled": False, "base_url": ""})
    assert cfg["configured"] is False
    res = llm_client.chat_json("sys", "usr", config=cfg)
    assert res["ok"] is False and res["code"] == "llm_unconfigured"


def test_purpose_infer_offline_and_low_conf_ask(monkeypatch) -> None:
    ir = _sample_ir_with_round_table()
    # 1) 100% offline deterministic
    off = purpose_infer.infer_room_and_furniture_purpose(ir, llm_config={"enabled": False})
    assert off["ok"] is True
    assert off["applied"] is False
    assert off["requires_confirmation"] is True
    assert off["room_candidate"]["room_type"] == "视频会议室"
    assert off["room_candidate"]["target_lux"] == 750.0
    assert len(off["furniture_candidates"]) == 1

    # 2) Mock LLM returning low-confidence (< 0.70) suggestion -> must stay "ask"
    monkeypatch.setattr(
        purpose_infer,
        "chat_json",
        lambda *a, **kw: {
            "ok": True,
            "model": "mock",
            "data": {
                "room_type": "视频会议室",
                "target_lux": 750,
                "confidence": 0.9,
                "basis": "mock",
                "furniture_suggestions": [
                    {
                        "item_id": "furn-round",
                        "suggested_purpose": "不确定圆桌",
                        "suggested_mode": "surface",
                        "confidence": 0.55,
                        "basis": "低置信度测试",
                    }
                ],
            },
        },
    )
    on = purpose_infer.infer_room_and_furniture_purpose(
        ir,
        llm_config={"enabled": True, "base_url": "http://127.0.0.1:3425/v1", "model": "group/deepseek"},
    )
    assert on["llm_used"] is True
    assert on["furniture_candidates"][0]["suggested_mode"] == "ask"


def test_controlled_intent_actions_and_whitelist_guard() -> None:
    r1 = intent_actions.parse_controlled_intent(
        "把目标照度改成 750 lx，筛选 4000K、35W 以下面板灯",
        current_state={"target_lux": 300},
        llm_config={"enabled": False},
    )
    assert r1["ok"] is True and r1["dry_run"] is True and r1["applied"] is False
    names = [a["action"] for a in r1["actions"]]
    assert "set_target_lux" in names and "filter_lamps" in names
    assert any(d["before"] == 300 and d["after"] == 750.0 for d in r1["diff"])

    kept, rejected = intent_actions._sanitize_actions(
        [
            {"action": "write_ir_directly", "params": {"x": 1}},
            {"action": "set_ceil_h", "params": {"value": 3.8}},
        ]
    )
    assert len(kept) == 1 and kept[0]["action"] == "set_ceil_h"
    assert len(rejected) == 1 and rejected[0]["action"] == "write_ir_directly"


def test_gb_rag_returns_verified_pages_and_values() -> None:
    res = gb_rag.search_gb_clauses("视频会议室 照度 眩光")
    assert res["ok"] is True and res["count"] >= 1
    top = res["hits"][0]
    assert "视频会议室" in top["place"]
    assert top["criteria_values"]["illuminance_avg"] == 750.0
    assert top["pdf_page"] == "34"

    mf = gb_rag.search_gb_clauses("维护系数")
    assert any("4.1.4" in h["clause_no"] and "0.80" in h["quote"] for h in mf["hits"])
