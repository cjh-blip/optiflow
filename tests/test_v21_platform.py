# -*- coding: utf-8 -*-
"""Unit tests for OptiFlow v1.15.0 / 光枢 v2.1.0 platform upgrades.

Covers:
1. LLM_PRESETS (7 presets), offline-default invariant, loopback ProxyHandler({}),
   LIGHTING_GLOSSARY, get_lighting_glossary_prompt(), and assistant_chat prompt injection.
2. StaleConflictError side-by-side diff payload (current_state, proposal_patch, diff_rows,
   base_checksum, current_checksum), accept_proposal(..., force_override=True) + Undo.
3. MCP tool execution failure contract: both structured JSON {"ok": False, "error": ...}
   and MCP protocol isError=True (both SDK CallToolResult and zero-dep helper).
"""
from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Any, Dict

import pytest

from optiflow import assistant_chat, commands, llm_client, mcp
from optiflow.proposals import ProposalStore, StaleConflictError


# ---------------------------------------------------------------------------
# 1. LLM_PRESETS & LIGHTING_GLOSSARY & assistant_chat injection
# ---------------------------------------------------------------------------
class TestLlmPresetsAndGlossary:
    def test_seven_presets_exact_values(self) -> None:
        expected = {
            "magpie": ("http://127.0.0.1:3425/v1", "group/deepseek", "openai_compat"),
            "deepseek": ("https://api.deepseek.com/v1", "deepseek-chat", "openai_compat"),
            "qwen": (
                "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "qwen-plus",
                "openai_compat",
            ),
            "openai": ("https://api.openai.com/v1", "gpt-4o-mini", "openai_compat"),
            "gemini": (
                "https://generativelanguage.googleapis.com",
                "gemini-helium",
                "gemini",
            ),
            "ollama": ("http://127.0.0.1:11434/v1", "qwen2.5:14b", "openai_compat"),
            "custom": ("https://api.openai.com/v1", "gpt-4o-mini", "openai_compat"),
        }
        assert set(llm_client.LLM_PRESETS.keys()) == set(expected.keys())
        assert len(llm_client.LLM_PRESETS) == 7
        assert llm_client.LLM_PRESETS["magpie"]["label"] == "本地 Magpie 网关"

        for name, (base_url, model, provider) in expected.items():
            preset = llm_client.get_llm_preset(name)
            assert preset is not None
            assert preset["base_url"] == base_url
            assert preset["model"] == model
            assert preset["provider"] == provider
            # Mutating returned copy must not mutate LLM_PRESETS
            preset["model"] = "mutated"
            assert llm_client.LLM_PRESETS[name]["model"] == model

        assert llm_client.get_llm_preset("nonexistent") is None

    def test_offline_default_and_loopback_proxy_bypass(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GEMINI_API_KEY", "AIza-host-key")
        monkeypatch.delenv("GUANGSHU_LLM_PROVIDER", raising=False)
        monkeypatch.delenv("GUANGSHU_LLM_BASE_URL", raising=False)
        monkeypatch.delenv("GUANGSHU_LLM_MODEL", raising=False)
        monkeypatch.delenv("GUANGSHU_LLM_API_KEY", raising=False)
        monkeypatch.delenv("GUANGSHU_LLM_ENABLED", raising=False)

        # No explicit override -> offline unconfigured
        cfg_default = llm_client.resolve_llm_config()
        assert cfg_default["configured"] is False
        assert cfg_default["provider"] == "openai_compat"

        # Explicit preset with enabled=False stays unconfigured
        cfg_off = llm_client.resolve_llm_config({"preset": "magpie", "enabled": False})
        assert cfg_off["configured"] is False
        assert cfg_off["base_url"] == "http://127.0.0.1:3425/v1"
        assert cfg_off["model"] == "group/deepseek"

        # Explicit preset resolves cleanly and allows field override
        cfg_qwen = llm_client.resolve_llm_config(
            {"preset": "qwen", "api_key": "sk-test", "model": "qwen-max"}
        )
        assert cfg_qwen["configured"] is True
        assert cfg_qwen["base_url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1"
        assert cfg_qwen["model"] == "qwen-max"

        # Gemini preset selects native gemini provider
        cfg_gem = llm_client.resolve_llm_config({"preset": "gemini", "enabled": True})
        assert cfg_gem["provider"] == "gemini"
        assert cfg_gem["model"] == "gemini-helium"
        assert cfg_gem["configured"] is True

        # Loopback presets (magpie, ollama) strip env proxy via ProxyHandler({})
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:7890")
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
        for local_preset in ("magpie", "ollama"):
            url = llm_client.LLM_PRESETS[local_preset]["base_url"]
            assert llm_client._is_loopback_url(url) is True
            opener = llm_client._build_opener(url)
            proxy_handlers = [
                h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)
            ]
            # ProxyHandler({}) removes the default proxy handler from OpenerDirector
            assert all(h.proxies == {} for h in proxy_handlers)
            assert "http" not in opener.handle_open or not any(
                isinstance(h, urllib.request.ProxyHandler) for h in opener.handle_open["http"]
            )

    def test_lighting_glossary_and_assistant_chat_injection(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        required_terms = (
            "Eav",
            "U0",
            "LPD",
            "UGR",
            "C0",
            "DALI",
            "CRI/Ra",
            "CCT",
            "MF",
            "IES",
            "STF",
            "GB/T 50034-2024",
        )
        for term in required_terms:
            assert term in llm_client.LIGHTING_GLOSSARY
            assert llm_client.LIGHTING_GLOSSARY[term].strip()

        glossary_prompt = llm_client.get_lighting_glossary_prompt()
        assert isinstance(glossary_prompt, str) and glossary_prompt
        for term in required_terms:
            assert term in glossary_prompt

        # assistant_chat system prompt includes the glossary
        assert glossary_prompt in assistant_chat._SYSTEM_PROMPT

        # Verify actual prompt sent to chat_multimodal_json carries the glossary
        captured: Dict[str, Any] = {}

        def _fake_chat(system_prompt: str, user_prompt: str, attachments: Any, **kwargs: Any) -> Dict[str, Any]:
            captured["system_prompt"] = system_prompt
            return {
                "ok": True,
                "provider": "openai_compat",
                "model": "group/deepseek",
                "data": {
                    "reply": "已按 GB/T 50034-2024 检查 Eav 与 U0。",
                    "recommended_actions": [],
                    "gb_references": [],
                    "follow_ups": ["查看照度分布"],
                },
            }

        monkeypatch.setattr(assistant_chat, "chat_multimodal_json", _fake_chat)
        res = assistant_chat.run_assistant_chat(
            "帮我看下会议室 Eav 和 U0",
            llm_config={"preset": "magpie", "enabled": True},
        )
        assert res["ok"] is True
        assert glossary_prompt in captured["system_prompt"]


# ---------------------------------------------------------------------------
# 2. StaleConflictError side-by-side diff + force_override + Undo
# ---------------------------------------------------------------------------
class TestProposalStaleConflictAndForceOverride:
    def test_stale_conflict_carries_side_by_side_diff_and_checksums(
        self, tmp_path: Path
    ) -> None:
        store = ProposalStore(tmp_path)
        p1 = store.create_proposal(
            room_id="conf-208",
            title="方案 1",
            patch={"target_lux": 300, "criteria": {"u0": 0.55}},
        )
        p2 = store.create_proposal(
            room_id="conf-208",
            title="方案 2 (并发)",
            patch={"target_lux": 500, "criteria": {"u0": 0.65, "ugr": 19}},
        )

        store.accept_proposal(p1["proposal_id"])

        with pytest.raises(StaleConflictError) as exc_info:
            store.accept_proposal(p2["proposal_id"])

        err = exc_info.value
        assert err.code == "STALE_CONFLICT"
        assert err.slot_key == "room:conf-208"
        assert err.expected_rev == 0
        assert err.actual_rev == 1
        assert err.current_state == {"target_lux": 300, "criteria": {"u0": 0.55}}
        assert err.proposal_patch == {"target_lux": 500, "criteria": {"u0": 0.65, "ugr": 19}}
        assert len(err.base_checksum) == 64
        assert len(err.current_checksum) == 64
        assert err.base_checksum != err.current_checksum

        by_field = {row["field"]: row for row in err.diff_rows}
        assert by_field == {
            "criteria.u0": {"field": "criteria.u0", "current": 0.55, "proposed": 0.65},
            "criteria.ugr": {"field": "criteria.ugr", "current": None, "proposed": 19},
            "target_lux": {"field": "target_lux", "current": 300, "proposed": 500},
        }

        as_dict = err.to_dict()
        assert as_dict["code"] == "STALE_CONFLICT"
        assert as_dict["current_state"] == err.current_state
        assert as_dict["proposal_patch"] == err.proposal_patch
        assert as_dict["diff_rows"] == err.diff_rows
        assert as_dict["base_checksum"] == err.base_checksum
        assert as_dict["current_checksum"] == err.current_checksum

    def test_force_override_on_stale_proposal_and_undo(self, tmp_path: Path) -> None:
        store = ProposalStore(tmp_path)
        p1 = store.create_proposal(
            room_id="R-override",
            patch={"target_lux": 300, "ceil_h": 3.2},
        )
        p2 = store.create_proposal(
            room_id="R-override",
            patch={"target_lux": 500},
            intent_text="目标照度改成 500 lx",
        )

        # Accept p1 -> r1
        res1 = store.accept_proposal(p1["proposal_id"])
        assert res1["new_rev"] == 1
        assert res1["forced_override"] is False
        assert res1["overridden_from_rev"] is None

        # Default accept on p2 fails with StaleConflictError and marks p2 stale
        with pytest.raises(StaleConflictError):
            store.accept_proposal(p2["proposal_id"])
        assert store.get_proposal(p2["proposal_id"])["status"] == "stale"

        # Now force_override=True accepts the stale proposal cleanly onto r1 -> r2
        res2 = store.accept_proposal(
            p2["proposal_id"],
            note="审阅对比后强行覆盖",
            force_override=True,
        )
        assert res2["prev_rev"] == 1
        assert res2["new_rev"] == 2
        assert res2["new_rev_label"] == "r2"
        assert res2["forced_override"] is True
        assert res2["overridden_from_rev"] == 1
        assert res2["proposal"]["status"] == "accepted"
        assert res2["proposal"]["forced_override"] is True
        assert res2["proposal"]["overridden_from_rev"] == 1
        assert res2["proposal"]["accepted_rev"] == 2
        # Unmodified key from r1 (ceil_h) stays preserved; target_lux updated
        assert res2["slot"]["official_state"] == {"target_lux": 500.0, "ceil_h": 3.2}

        # Undo rolls r2 cleanly back to r1 (p1 state)
        undone = store.undo_slot("room:R-override", note="撤销强行覆盖")
        assert undone["undone_proposal_id"] == p2["proposal_id"]
        assert undone["restored_from_rev"] == 2
        assert undone["rev"] == 1
        assert undone["rev_label"] == "r1"
        assert undone["slot"]["official_state"] == {"target_lux": 300, "ceil_h": 3.2}
        assert store.get_proposal(p2["proposal_id"])["status"] == "undone"

    def test_force_override_direct_on_pending_stale_and_rejects_terminal(
        self, tmp_path: Path
    ) -> None:
        store = ProposalStore(tmp_path)
        p1 = store.create_proposal(room_id="R-direct", patch={"target_lux": 300})
        p2 = store.create_proposal(room_id="R-direct", patch={"target_lux": 450})
        p_rej = store.create_proposal(room_id="R-direct", patch={"target_lux": 800})

        store.accept_proposal(p1["proposal_id"])
        store.reject_proposal(p_rej["proposal_id"], note="nope")

        # Direct force_override=True while still pending (without prior 409)
        res = store.accept_proposal(p2["proposal_id"], force_override=True)
        assert res["new_rev"] == 2
        assert res["forced_override"] is True
        assert res["overridden_from_rev"] == 1
        assert res["slot"]["official_state"] == {"target_lux": 450}

        # Terminal states (rejected / accepted) must still fail even with force_override=True
        with pytest.raises(ValueError):
            store.accept_proposal(p_rej["proposal_id"], force_override=True)
        with pytest.raises(ValueError):
            store.accept_proposal(p2["proposal_id"], force_override=True)


# ---------------------------------------------------------------------------
# 3. MCP isError failure contract
# ---------------------------------------------------------------------------
class TestMcpErrorContract:
    def test_format_tool_result_dict_zero_dep_helper(self) -> None:
        # Explicit error dict -> ensures ok=False and isError=True
        err_dict = mcp.format_tool_result_dict({"error": "boom"}, is_error=True)
        assert err_dict["isError"] is True
        parsed = json.loads(err_dict["content"][0]["text"])
        assert parsed["ok"] is False
        assert parsed["error"] == "boom"

        # Soft failure payload (ok=False returned by handler) -> promoted to isError=True
        soft_dict = mcp.format_tool_result_dict({"ok": False, "error": "invalid lux"})
        assert soft_dict["isError"] is True
        parsed_soft = json.loads(soft_dict["content"][0]["text"])
        assert parsed_soft == {"ok": False, "error": "invalid lux"}

        # Soft failure without error key gets a fallback error string
        soft_no_msg = mcp.format_tool_result_dict({"ok": False})
        assert soft_no_msg["isError"] is True
        parsed_no_msg = json.loads(soft_no_msg["content"][0]["text"])
        assert parsed_no_msg["ok"] is False and parsed_no_msg["error"]

        # Normal success -> isError=False and payload untouched
        ok_dict = mcp.format_tool_result_dict({"ok": True, "value": 42})
        assert ok_dict["isError"] is False
        assert json.loads(ok_dict["content"][0]["text"]) == {"ok": True, "value": 42}

    def test_call_tool_failures_return_ok_false_and_is_error_true(self) -> None:
        # 1) Unknown tool
        r_unknown = mcp.call_tool("no.such.tool", {})
        assert r_unknown.isError is True
        p_unknown = json.loads(r_unknown.content[0].text)
        assert p_unknown["ok"] is False
        assert "no.such.tool" in p_unknown["error"]
        assert "available" in p_unknown

        # 2) Invalid arguments type
        r_bad_args = mcp.call_tool("service.capabilities", ["not-a-dict"])  # type: ignore[arg-type]
        assert r_bad_args.isError is True
        p_bad_args = json.loads(r_bad_args.content[0].text)
        assert p_bad_args["ok"] is False
        assert p_bad_args["error"]

        # 3) Missing required parameter (CommandError -> ValueError)
        r_missing = mcp.call_tool("plan.summary", {})
        assert r_missing.isError is True
        p_missing = json.loads(r_missing.content[0].text)
        assert p_missing["ok"] is False
        assert "plan.summary" in p_missing["error"]

        # 4) Handler returning soft failure {"ok": False, "error": ...}
        soft_id = "test_v21.soft_fail"
        boom_id = "test_v21.unexpected_exc"
        commands.COMMANDS[soft_id] = commands.Command(
            id=soft_id,
            handler=lambda **_: {"ok": False, "error": "downstream refused"},
            group="test",
            description="returns soft failure",
            returns="{ok, error}",
        )
        commands.COMMANDS[boom_id] = commands.Command(
            id=boom_id,
            handler=lambda **_: (_ for _ in ()).throw(ZeroDivisionError("div by zero")),
            group="test",
            description="raises unexpected exception",
            returns="never",
        )
        try:
            r_soft = mcp.call_tool(soft_id, {})
            assert r_soft.isError is True
            p_soft = json.loads(r_soft.content[0].text)
            assert p_soft["ok"] is False
            assert p_soft["error"] == "downstream refused"

            r_boom = mcp.call_tool(boom_id, {})
            assert r_boom.isError is True
            p_boom = json.loads(r_boom.content[0].text)
            assert p_boom["ok"] is False
            assert "ZeroDivisionError" in p_boom["error"]
        finally:
            commands.COMMANDS.pop(soft_id, None)
            commands.COMMANDS.pop(boom_id, None)

    def test_call_tool_fallback_without_mcp_sdk(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(mcp, "_HAS_MCP_SDK", False)
        res = mcp.call_tool("missing.tool", {})
        assert res.isError is True
        dumped = res.model_dump()
        assert dumped["isError"] is True
        payload = json.loads(dumped["content"][0]["text"])
        assert payload["ok"] is False
        assert "missing.tool" in payload["error"]
