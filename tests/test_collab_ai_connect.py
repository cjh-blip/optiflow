# -*- coding: utf-8 -*-
"""Tests for optiflow.ai_connect and SKILL.md."""
from __future__ import annotations

import re
import sys
from pathlib import Path

from optiflow import ai_connect, commands

try:
    from optiflow import mcp as _mcp
except ImportError:  # pragma: no cover - minimal venv without mcp/anyio
    _mcp = None


def test_dynamic_registration_sync_in_catalog_and_mcp():
    ro_id = "readonly.ai_connect_probe"
    mut_id = "ai_connect_probe.mutate"
    ro_cmd = commands.Command(
        id=ro_id,
        handler=lambda **_: {"ok": True},
        group="probe",
        description="dummy read-only probe",
        returns="{ok}",
        params=(commands.Param("label", "str", required=False, default="x", help="tag"),),
    )
    mut_cmd = commands.Command(
        id=mut_id,
        handler=lambda **_: {"mutated": True},
        group="probe",
        description="dummy mutating probe",
        returns="{mutated}",
    )

    commands.register(ro_cmd)
    commands.register(mut_cmd)
    try:
        catalog = ai_connect.build_tools_catalog()
        by_name = {t["name"]: t for t in catalog["tools"]}

        assert ro_id in by_name and mut_id in by_name
        assert catalog["count"] == len(catalog["tools"]) == len(commands.COMMANDS)
        assert [t["name"] for t in catalog["tools"]] == sorted(by_name)
        if _mcp is not None:
            derived = _mcp._derived_tools()
            assert ro_id in derived and mut_id in derived
            assert catalog["count"] == len(derived)

        ro_entry = by_name[ro_id]
        assert ro_entry["group"] == "probe"
        assert ro_entry["returns"] == "{ok}"
        assert ro_entry["read_only"] is True
        assert ro_entry["params"] == ro_cmd.spec()["params"]

        mut_entry = by_name[mut_id]
        assert mut_entry["group"] == "probe"
        assert mut_entry["returns"] == "{mutated}"
        assert mut_entry["read_only"] is False
        assert mut_entry["params"] == []
    finally:
        commands.COMMANDS.pop(ro_id, None)
        commands.COMMANDS.pop(mut_id, None)

    after_catalog = ai_connect.build_tools_catalog()
    after_names = {t["name"] for t in after_catalog["tools"]}
    assert ro_id not in after_names and mut_id not in after_names
    if _mcp is not None:
        assert ro_id not in _mcp._derived_tools() and mut_id not in _mcp._derived_tools()


def test_catalog_stdlib_fallback_when_mcp_missing(monkeypatch):
    # Force ImportError on `from optiflow import mcp`
    monkeypatch.setitem(sys.modules, "optiflow.mcp", None)
    catalog = ai_connect.build_tools_catalog()
    assert catalog["count"] == len(catalog["tools"]) == len(commands.COMMANDS)
    by_name = {t["name"]: t for t in catalog["tools"]}
    assert "service.capabilities" in by_name
    assert by_name["service.capabilities"]["read_only"] is True
    assert by_name["service.capabilities"]["inputSchema"]["type"] == "object"
    assert by_name["workflow.start_parse"]["read_only"] is False
    if _mcp is not None:
        monkeypatch.undo()
        assert ai_connect.build_tools_catalog()["tools"] == catalog["tools"]


def test_is_read_only_command_classification():
    for cid in (
        "service.capabilities",
        "service.pipelines",
        "service.job_status",
        "service.job_result",
        "workflow.status",
        "workflow.list",
        "workflow.artifact",
        "workflow.plan_resume",
        "plan.summary",
        "plan.light_backcalc",
        "plan.route_intent",
        "plan.select_luminaire",
        "report.metrics",
        "ir.validate",
        "furniture.from_ir",
        "lampgate.search",
        "evo.inspect",
        "readonly.safe_probe",
    ):
        assert ai_connect.is_read_only_command(cid) is True, cid

    for cid in (
        "inspect.scene",
        "query.rooms",
        "workflow.start_parse",
        "workflow.confirm",
        "workflow.select",
        "workflow.cancel",
        "workflow.mark_stale",
        "workflow.resume",
        "workflow.record_real",
        "workflow.deliver",
        "service.submit",
        "service.run_sync",
        "service.import_dxf",
        "service.import_dxf_b64",
        "service.cancel",
        "report.assemble",
        "report.assemble_from_pdf",
        "report.render_docx",
        "dialux.real.open",
        "dialux.real.calculate",
        "unknown.command",
        "plan.unknown_future_mutation",
        "",
    ):
        assert ai_connect.is_read_only_command(cid) is False, cid


def test_build_mcp_config_default_and_platform_only(tmp_path: Path):
    fake_py = tmp_path / "python.exe"
    fake_py.write_text("", encoding="utf-8")

    cfg_default = ai_connect.build_mcp_config(python_executable=str(fake_py))
    assert cfg_default == {
        "mcpServers": {
            "optiflow": {
                "command": str(fake_py.resolve()),
                "args": ["-m", "optiflow.mcp"],
                "env": {},
            }
        }
    }

    cfg_plat = ai_connect.build_mcp_config(
        python_executable=str(fake_py),
        platform_only=True,
    )
    assert cfg_plat["mcpServers"]["optiflow"]["env"] == {
        "GUANGSHU_MCP_PLATFORM_ONLY": "1"
    }

    cfg_sys = ai_connect.build_mcp_config()
    assert cfg_sys["mcpServers"]["optiflow"]["command"] == str(Path(sys.executable).resolve())


def test_build_cli_examples(tmp_path: Path):
    fake_py = tmp_path / "my python" / "python.exe"
    fake_py.parent.mkdir(parents=True)
    fake_py.write_text("", encoding="utf-8")

    examples = ai_connect.build_cli_examples(python_executable=str(fake_py))
    assert set(examples) == {"describe", "overview", "call_readonly", "self_check"}
    resolved = str(fake_py.resolve())
    assert resolved in examples["describe"] and "-m optiflow.commands show" in examples["describe"]
    assert resolved in examples["overview"] and "-m optiflow.commands list" in examples["overview"]
    assert resolved in examples["call_readonly"] and "-m optiflow.commands call" in examples["call_readonly"]
    assert resolved in examples["self_check"] and "-m optiflow.mcp --self-check" in examples["self_check"]
    assert examples["describe"].startswith('"')


def test_load_skill_md_and_fallback(monkeypatch, tmp_path: Path):
    text = ai_connect.load_skill_md()
    assert "tools/list" in text
    assert "python -m optiflow.commands list" in text
    assert "/api/proposals" in text
    assert "/api/events" in text
    assert "PROPOSE_ONLY" in text
    assert "STALE_CONFLICT" in text
    assert "GUANGSHU_MCP_PLATFORM_ONLY=1" in text
    assert "Cookie+CSRF" in text
    # Must not hardcode numeric tool counts like "23 tools" or "23 个工具"
    assert re.search(r"\b\d+\s*(tools?|个工具|项工具|条工具)", text, re.IGNORECASE) is None

    # Fallback when SKILL.md is absent
    monkeypatch.setattr(ai_connect, "SKILL_MD_PATH", tmp_path / "missing_SKILL.md")
    fallback = ai_connect.load_skill_md()
    assert "tools/list" in fallback
    assert "python -m optiflow.commands list" in fallback
    assert "/api/proposals" in fallback
    assert "/api/events" in fallback
    assert re.search(r"\b\d+\s*(tools?|个工具|项工具|条工具)", fallback, re.IGNORECASE) is None


def test_build_ai_connect_payload():
    payload = ai_connect.build_ai_connect_payload(
        base_url="http://127.0.0.1:9999/",
        platform_only=True,
    )
    assert set(payload) == {
        "mcp_config",
        "cli_examples",
        "catalog",
        "skill_md",
        "endpoints_hint",
    }
    assert payload["mcp_config"]["mcpServers"]["optiflow"]["env"] == {
        "GUANGSHU_MCP_PLATFORM_ONLY": "1"
    }
    assert payload["catalog"]["count"] == len(commands.COMMANDS)
    if _mcp is not None:
        assert payload["catalog"]["count"] == len(_mcp._derived_tools())
    assert payload["endpoints_hint"] == {
        "events_sse": "http://127.0.0.1:9999/api/events",
        "proposals": "http://127.0.0.1:9999/api/proposals",
        "commands_call": "http://127.0.0.1:9999/api/commands/call",
        "ai_connect": "http://127.0.0.1:9999/api/ai-connect",
    }
