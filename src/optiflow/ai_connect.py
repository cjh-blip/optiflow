# -*- coding: utf-8 -*-
"""AI connect payload builder — single-source-of-truth discovery for MCP, CLI, and Web UI.

Everything exposed here is derived live from ``optiflow.commands.COMMANDS`` and
``optiflow.mcp._derived_tools()``. Do not hardcode tool lists or numeric tool counts.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from optiflow import commands

SKILL_MD_PATH = Path(__file__).resolve().parents[2] / "SKILL.md"

#: Explicitly classified read-only command IDs.
#: Anything not listed here (and not matching READ_ONLY_PREFIXES) defaults to False (fail-closed).
READ_ONLY_COMMANDS: frozenset[str] = frozenset(
    {
        # service (read-only / metadata / polling)
        "service.capabilities",
        "service.pipelines",
        "service.job_status",
        "service.job_result",
        # workflow (inspection only)
        "workflow.status",
        "workflow.list",
        "workflow.artifact",
        "workflow.plan_resume",
        # plan (pure computation / routing / selection)
        "plan.summary",
        "plan.light_backcalc",
        "plan.route_intent",
        "plan.select_luminaire",
        # report / validation / conversion (no side effects / no file write)
        "report.metrics",
        "ir.validate",
        "furniture.from_ir",
        # optional shell / external read-only inspectors
        "lampgate.search",
        "evo.inspect",
    }
)

#: Narrow prefixes guaranteed to be read-only inspection namespaces.
READ_ONLY_PREFIXES: tuple[str, ...] = (
    "readonly.",
    "inspect.",
    "query.",
)


def is_read_only_command(command_id: str) -> bool:
    """Return True only when ``command_id`` is explicitly classified as read-only.

    Mutating, high-cost, and unknown commands fail closed to ``False``.
    """
    if not isinstance(command_id, str):
        return False
    cid = command_id.strip()
    if not cid:
        return False
    if cid in READ_ONLY_COMMANDS:
        return True
    return any(cid.startswith(prefix) for prefix in READ_ONLY_PREFIXES)


def _resolved_python(python_executable: str | None = None) -> str:
    return str(Path(python_executable or sys.executable).resolve())


def _quote_arg(value: str) -> str:
    if any(ch.isspace() for ch in value):
        return f'"{value}"'
    return value


def build_mcp_config(
    *,
    python_executable: str | None = None,
    platform_only: bool = False,
) -> dict[str, Any]:
    """Build standard MCP stdio client configuration for OptiFlow."""
    env: dict[str, str] = {"GUANGSHU_MCP_PLATFORM_ONLY": "1"} if platform_only else {}
    return {
        "mcpServers": {
            "optiflow": {
                "command": _resolved_python(python_executable),
                "args": ["-m", "optiflow.mcp"],
                "env": env,
            }
        }
    }


def build_cli_examples(*, python_executable: str | None = None) -> dict[str, str]:
    """Return ready-to-run shell command strings for inspecting and calling OptiFlow."""
    py = _quote_arg(_resolved_python(python_executable))
    return {
        "describe": f"{py} -m optiflow.commands show plan.summary",
        "overview": f"{py} -m optiflow.commands list",
        "call_readonly": f"{py} -m optiflow.commands call service.capabilities",
        "self_check": f"{py} -m optiflow.mcp --self-check",
    }


def build_tools_catalog() -> dict[str, Any]:
    """Query ``mcp._derived_tools()`` live and enrich entries from ``commands.COMMANDS``."""
    from optiflow import mcp

    derived = mcp._derived_tools()
    tools: list[dict[str, Any]] = []
    for cid in sorted(derived):
        row = dict(derived[cid])
        cmd = commands.COMMANDS.get(cid)
        spec = cmd.spec() if cmd is not None else None
        row["group"] = spec["group"] if spec is not None else "unknown"
        row["returns"] = spec["returns"] if spec is not None else ""
        row["read_only"] = is_read_only_command(cid)
        row["params"] = spec["params"] if spec is not None else []
        tools.append(row)
    return {"count": len(tools), "tools": tools}


def _fallback_skill_md() -> str:
    return (
        "# OptiFlow Agent Guide\n\n"
        "- MCP stdio server: `python -m optiflow.mcp` "
        "(optional `GUANGSHU_MCP_PLATFORM_ONLY=1` for platform-only actions).\n"
        "- Always query available tools dynamically via MCP `tools/list` or "
        "`python -m optiflow.commands list` — never hardcode a tool count.\n"
        "- Thin CLI: `python -m optiflow.commands list`, "
        "`python -m optiflow.commands show <id>`, "
        "`python -m optiflow.commands call <id> key=value`.\n"
        "- Real-time events (SSE): `GET /api/events`.\n"
        "- Safe collaboration (PROPOSE_ONLY): submit drafts via `POST /api/proposals`. "
        "Official state revisions (`rN`) advance only after human approval in the Web UI "
        "(with `409 STALE_CONFLICT` optimistic-lock protection and Undo). "
        "Never bypass Cookie+CSRF human approval checks.\n"
    )


def load_skill_md() -> str:
    """Read repository ``SKILL.md`` as UTF-8, or return a dynamic fallback if absent."""
    if SKILL_MD_PATH.is_file():
        return SKILL_MD_PATH.read_text(encoding="utf-8")
    return _fallback_skill_md()


def build_ai_connect_payload(
    *,
    python_executable: str | None = None,
    base_url: str = "http://127.0.0.1:8765",
    platform_only: bool = False,
) -> dict[str, Any]:
    """Assemble the complete payload for the AI connect discovery endpoint."""
    base = base_url.rstrip("/")
    return {
        "mcp_config": build_mcp_config(
            python_executable=python_executable,
            platform_only=platform_only,
        ),
        "cli_examples": build_cli_examples(python_executable=python_executable),
        "catalog": build_tools_catalog(),
        "skill_md": load_skill_md(),
        "endpoints_hint": {
            "events_sse": f"{base}/api/events",
            "proposals": f"{base}/api/proposals",
            "commands_call": f"{base}/api/commands/call",
            "ai_connect": f"{base}/api/ai-connect",
        },
    }
