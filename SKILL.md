# OptiFlow Agent Integration Guide (`SKILL.md`)

Guide for AI agents connecting to **OptiFlow (光枢)** via MCP, thin CLI, or the local collaboration HTTP shell.

> **Dynamic discovery rule:** NEVER hardcode a static tool list or numeric tool count.
> Always discover the live action registry at runtime via MCP `tools/list` or
> `python -m optiflow.commands list`. Shell adapters may register additional actions
> dynamically depending on the host environment.

## 1. MCP Server Setup (stdio)

Start the official stdio MCP server with your project Python interpreter:

```bash
python -m optiflow.mcp
```

Client config snippet (or fetch the resolved path from `GET /api/ai-connect`):

```json
{
  "mcpServers": {
    "optiflow": {
      "command": "<resolved-python>",
      "args": ["-m", "optiflow.mcp"],
      "env": {}
    }
  }
}
```

- Set `GUANGSHU_MCP_PLATFORM_ONLY=1` in `env` to expose only platform actions (skip optional shell adapters such as `app_commands` / `app_real`).
- Self-check without attaching an MCP client:

```bash
python -m optiflow.mcp --self-check
```

- Always call `tools/list` before choosing tool names and inspect each tool's `inputSchema`.
- Check `read_only` metadata from `GET /api/ai-connect` (`catalog.tools[].read_only`) when deciding whether an action is safe to run automatically. Unknown or unlisted commands fail closed as non-read-only.

## 2. Thin CLI Usage

The registry CLI shares the exact same single source of truth as MCP:

```bash
# List all currently registered actions dynamically
python -m optiflow.commands list

# Inspect one action's schema, parameters, and return contract
python -m optiflow.commands show plan.summary

# Call a read-only action
python -m optiflow.commands call service.capabilities

# Call with key=value arguments or JSON --params
python -m optiflow.commands call plan.light_backcalc area_m2=100 target_lux=500 count=12
python -m optiflow.commands call report.metrics --params '{"package": "/abs/path/pkg.json"}'
```

- Pass absolute paths for `path` parameters.
- `json` parameters accept an inline object, array, or an absolute path to a JSON file.
- Non-zero exit codes return `{"ok": false, "error": "..."}` with actionable parameter guidance.

## 3. Real-Time SSE Monitoring

Subscribe to append-only workflow and state events via Server-Sent Events:

```bash
curl -N --noproxy '*' http://127.0.0.1:8765/api/events
```

- Stream entries include monotonic `id` (`seq`), `event` (`type`), and UTF-8 JSON `data`.
- Pass `Last-Event-ID` or query parameters supported by the server to resume without missing events.
- On Windows with a local HTTP proxy configured, always bypass the proxy for loopback requests (`--noproxy '*'` or `trust_env=False`).

## 4. Safe `PROPOSE_ONLY` Collaboration Workflow

AI agents operate in **`PROPOSE_ONLY`** mode against official project state:

1. Read state and run read-only analysis commands (`service.capabilities`, `workflow.status`, `plan.summary`, `plan.light_backcalc`, `plan.select_luminaire`, `report.metrics`, etc.).
2. Submit proposed changes as drafts via:

```http
POST /api/proposals
Content-Type: application/json
```

3. **Do NOT attempt to mutate official revisions directly.** Official revision state (`rN`, e.g., `r0 -> r1`) advances **only** after explicit human approval in the Web UI.
4. Concurrent or outdated approvals are protected by optimistic locking and return `409 STALE_CONFLICT`. Refresh state, inspect the latest `rev`, and submit a new proposal if needed.
5. Approved revisions support **Undo** in the Web UI to roll back to the previous snapshot.
6. **Never bypass human approval Cookie+CSRF guards** (`HttpOnly` session cookie + `X-OptiFlow-Human-Token` CSRF header + loopback Host/Origin checks). Do not spoof headers, steal browser tokens, or send forged caller identities.

## 5. Discovery Endpoints Summary

- `GET /api/ai-connect` — live `mcp_config`, `cli_examples`, `catalog` (derived from `mcp._derived_tools()`), `skill_md`, and `endpoints_hint`.
- `GET /api/events` — real-time SSE event stream.
- `POST /api/proposals` — create a `PROPOSE_ONLY` draft proposal for human review.
- `POST /api/commands/call` — invoke registered actions subject to server policy.
