# -*- coding: utf-8 -*-
"""Tests for Gemini Interactions API provider and multimodal vision_review module."""
from __future__ import annotations

import json
import urllib.error
from typing import Any, Dict

from optiflow import llm_client, vision_review


class _FakeResp:
    def __init__(self, payload: Dict[str, Any]) -> None:
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeResp":
        return self

    def __exit__(self, *args: Any) -> None:
        return None


def test_resolve_llm_config_preserves_offline_default_even_with_gemini_env(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-fake-host-key")
    monkeypatch.delenv("GUANGSHU_LLM_PROVIDER", raising=False)
    monkeypatch.delenv("GUANGSHU_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("GUANGSHU_LLM_MODEL", raising=False)
    monkeypatch.delenv("GUANGSHU_LLM_API_KEY", raising=False)

    # Default with no override stays openai_compat & unconfigured so offline tests stay pure
    default_cfg = llm_client.resolve_llm_config()
    assert default_cfg["provider"] == "openai_compat"
    assert default_cfg["configured"] is False
    assert default_cfg["has_env_gemini_key"] is True

    # Explicit provider="gemini" picks gemini-helium and GEMINI_API_KEY
    gem_cfg = llm_client.resolve_llm_config({"provider": "gemini", "enabled": True})
    assert gem_cfg["provider"] == "gemini"
    assert gem_cfg["configured"] is True
    assert gem_cfg["model"] == "gemini-helium"
    assert gem_cfg["base_url"] == "https://generativelanguage.googleapis.com"
    assert gem_cfg["api_key"] == "AIza-fake-host-key"

    # Disabled stays unconfigured
    off_cfg = llm_client.resolve_llm_config({"provider": "gemini", "enabled": False})
    assert off_cfg["configured"] is False


def test_gemini_interactions_rest_headers_schema_multimodal_and_followup(monkeypatch) -> None:
    captured: Dict[str, Any] = {}

    class _FakeOpener:
        def open(self, req, timeout=30.0):  # noqa: ARG002
            captured["url"] = req.full_url
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeResp(
                {
                    "id": "inter-abc-123",
                    "status": "completed",
                    "steps": [
                        {"type": "thought", "signature": "sig-1"},
                        {
                            "type": "model_output",
                            "content": [
                                {
                                    "type": "text",
                                    "text": json.dumps(
                                        {
                                            "summary": "左侧工位照度偏低。",
                                            "findings": [
                                                {
                                                    "severity": "high",
                                                    "category": "照度",
                                                    "title": "暗区风险",
                                                    "detail": "靠窗反侧约有 15% 暗区。",
                                                }
                                            ],
                                            "recommended_actions": [
                                                {"action": "set_target_lux", "params": {"value": 500}, "reason": "提高目标照度"},
                                                {"action": "write_ir_directly", "params": {"x": 1}, "reason": "非法操作"},
                                            ],
                                            "gb_references": ["GB/T 50034-2024 高档办公 500 lx"],
                                            "follow_up_questions": ["是否改为宽配光面板灯？"],
                                        },
                                        ensure_ascii=False,
                                    ),
                                }
                            ],
                        },
                    ],
                }
            )

    monkeypatch.setattr(llm_client, "_build_opener", lambda url: _FakeOpener())

    # Force REST path even if google-genai is ever installed in the test env
    import builtins

    real_import = builtins.__import__

    def _no_genai(name, *args, **kwargs):
        if name == "google" or name.startswith("google."):
            raise ImportError("forced rest path")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_genai)

    res = vision_review.review_lighting_visual(
        [
            {"type": "image", "mime_type": "image/png", "data_b64": "iVBORw0KGgo="},
            {"type": "document", "mime_type": "application/pdf", "data_b64": "JVBERi0xLjQ="},
        ],
        question="帮我看暗区与眩光",
        source_label="等照度热力图",
        run_context={"predicted_avg_lx": 240.0, "target_lux": 300.0},
        current_state={"target_lux": 300.0},
        previous_interaction_id="inter-prev-001",
        llm_config={
            "provider": "gemini",
            "enabled": True,
            "api_key": "secret-gem-key",
            "model": "gemini-helium",
        },
    )

    assert captured["url"] == "https://generativelanguage.googleapis.com/v1/interactions"
    assert captured["headers"]["x-goog-api-key"] == "secret-gem-key"
    assert captured["headers"]["api-revision"] == "2026-05-20"
    body = captured["body"]
    assert body["model"] == "gemini-helium"
    assert body["generation_config"]["thinking_level"] == "low"
    assert body["previous_interaction_id"] == "inter-prev-001"
    assert body["response_format"]["type"] == "text"
    assert body["response_format"]["mime_type"] == "application/json"
    assert isinstance(body["response_format"]["schema"], dict)
    assert body["input"][0]["type"] == "text"
    assert body["input"][1] == {"type": "image", "data": "iVBORw0KGgo=", "mime_type": "image/png"}
    assert body["input"][2] == {"type": "document", "data": "JVBERi0xLjQ=", "mime_type": "application/pdf"}

    assert res["ok"] is True
    assert res["mode"] == "gemini_multimodal"
    assert res["provider"] == "gemini"
    assert res["interaction_id"] == "inter-abc-123"
    assert res["applied"] is False
    assert res["requires_confirmation"] is True
    assert res["dry_run"] is True
    assert len(res["actions"]) == 1 and res["actions"][0]["action"] == "set_target_lux"
    assert len(res["rejected_actions"]) == 1 and res["rejected_actions"][0]["action"] == "write_ir_directly"
    assert any(d["after"] == 500.0 for d in res["diff"])


def test_probe_llm_gemini_success_and_secret_redaction(monkeypatch) -> None:
    class _OkOpener:
        def open(self, req, timeout=5.0):  # noqa: ARG002
            assert req.full_url == "https://generativelanguage.googleapis.com/v1/models"
            assert {k.lower(): v for k, v in req.header_items()}["x-goog-api-key"] == "my-secret-123"
            return _FakeResp({"models": [{"name": "models/gemini-helium"}, {"name": "models/gemini-4-neon"}]})

    monkeypatch.setattr(llm_client, "_build_opener", lambda url: _OkOpener())
    ok = llm_client.probe_llm({"provider": "gemini", "enabled": True, "api_key": "my-secret-123"})
    assert ok["ok"] is True and ok["provider"] == "gemini" and ok["models_count"] == 2
    assert "gemini-helium" in ok["models"]

    class _FailOpener:
        def open(self, req, timeout=5.0):  # noqa: ARG002
            raise urllib.error.URLError("bad request for key my-secret-123")

    monkeypatch.setattr(llm_client, "_build_opener", lambda url: _FailOpener())
    fail = llm_client.probe_llm({"provider": "gemini", "enabled": True, "api_key": "my-secret-123"})
    assert fail["ok"] is False
    assert "my-secret-123" not in fail["error"]


def test_vision_review_offline_deterministic_fallback() -> None:
    res = vision_review.review_lighting_visual(
        [{"type": "image", "mime_type": "image/png", "data_b64": "iVBORw0KGgo="}],
        source_label="等照度热力图",
        run_context={
            "predicted_avg_lx": 210.0,
            "target_lux": 500.0,
            "predicted_u0": 0.45,
            "predicted_lpd_w_m2": 9.2,
            "luminaire_count": 12,
        },
        current_state={"target_lux": 500.0},
        llm_config={"enabled": False},
    )
    assert res["ok"] is True
    assert res["mode"] == "offline_deterministic"
    assert res["applied"] is False
    assert res["requires_confirmation"] is True
    assert len(res["findings"]) == 3
    assert len(res["actions"]) >= 2


def test_assistant_chat_offline_and_gemini_multiturn(monkeypatch) -> None:
    from optiflow import assistant_chat

    # 1) Offline reply blends onboarding + GB retrieval + controlled action diff
    off = assistant_chat.run_assistant_chat(
        "视频会议室标准多少照度？把目标照度改成 750 lx",
        run_context={"room_name": "208会议室", "luminaire_count": 28},
        current_state={"target_lux": 300.0},
        llm_config={"enabled": False},
    )
    assert off["ok"] is True and off["mode"] == "offline_deterministic"
    assert off["applied"] is False and off["requires_confirmation"] is True
    assert off["gb_references"] and "750" in off["reply"]
    assert any(d["after"] == 750.0 for d in off["diff"])

    # 2) Gemini multiturn chat with whitelist action sanitization
    seen: Dict[str, Any] = {}

    class _FakeOpener:
        def open(self, req, timeout=60.0):  # noqa: ARG002
            seen["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeResp(
                {
                    "id": "chat-turn-2",
                    "steps": [
                        {
                            "type": "model_output",
                            "content": [
                                {
                                    "type": "text",
                                    "text": json.dumps(
                                        {
                                            "reply": "先看你的房间用途，会议室通常建议 300–750 lx。",
                                            "recommended_actions": [
                                                {"action": "set_target_lux", "params": {"value": 500}, "reason": "折中"},
                                                {"action": "delete_all_files", "params": {}, "reason": "越界"},
                                            ],
                                            "gb_references": ["GB/T 50034-2024"],
                                            "follow_ups": ["看看暗区", "找 4000K 灯"],
                                        },
                                        ensure_ascii=False,
                                    ),
                                }
                            ],
                        }
                    ],
                }
            )

    monkeypatch.setattr(llm_client, "_build_opener", lambda url: _FakeOpener())
    import builtins

    real_import = builtins.__import__

    def _no_genai(name, *args, **kwargs):
        if name == "google" or name.startswith("google."):
            raise ImportError("force rest")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_genai)

    on = assistant_chat.run_assistant_chat(
        "我不太确定要什么亮度",
        previous_interaction_id="chat-turn-1",
        current_state={"target_lux": 300.0},
        llm_config={"provider": "gemini", "enabled": True, "api_key": "fake-k"},
    )
    assert on["ok"] is True and on["mode"] == "gemini_multimodal"
    assert on["interaction_id"] == "chat-turn-2"
    assert seen["body"]["previous_interaction_id"] == "chat-turn-1"
    assert seen["body"]["generation_config"]["thinking_level"] == "low"
    assert len(on["actions"]) == 1 and on["actions"][0]["action"] == "set_target_lux"
    assert len(on["rejected_actions"]) == 1
    assert on["follow_ups"] == ["看看暗区", "找 4000K 灯"]
