# -*- coding: utf-8 -*-
"""End-to-end HTTP collaboration tests covering Phases 1-3 over real sockets.

Always bypasses system proxy (127.0.0.1:7890 on Windows) via ProxyHandler({}).
"""
from __future__ import annotations

import http.cookiejar
import json
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

import optiflow.commands as commands
from optiflow.api import serve_in_thread
from optiflow.service import PlatformService, build_default_registry

FIXTURES = Path(__file__).resolve().parent / "fixtures"
TERMINAL = ("done", "failed", "cancelled", "interrupted")

TASK = {
    "kind": "layout",
    "spaces": [{
        "id": "room-1",
        "name": "会议室",
        "geometry": {
            "kind": "room",
            "height": 3.0,
            "outline": [
                {"x": 0, "y": 0},
                {"x": 9.57, "y": 0},
                {"x": 9.57, "y": 12.97},
                {"x": 0, "y": 12.97},
            ],
        },
        "work_plane": 0.75,
        "reflectance": {"ceiling": 0.7, "wall": 0.5, "floor": 0.2},
    }],
    "constraints": [{"name": "illuminance_avg", "target": 500.0, "unit": "lx"}],
    "extra": {"flux": 3000.0},
}

_CSRF_RE = re.compile(r"window\.__OPTIFLOW_HUMAN_TOKEN__\s*=\s*(\"[^\"]+\")")


class _HttpClient:
    """Thin urllib client that always bypasses HTTP/HTTPS system proxies."""

    def __init__(self, *, with_cookies: bool = False) -> None:
        handlers: List[Any] = [urllib.request.ProxyHandler({})]
        self.jar: Optional[http.cookiejar.CookieJar] = None
        if with_cookies:
            self.jar = http.cookiejar.CookieJar()
            handlers.append(urllib.request.HTTPCookieProcessor(self.jar))
        self.opener = urllib.request.build_opener(*handlers)
        self.csrf_token: Optional[str] = None

    def open_raw(
        self,
        url: str,
        *,
        method: str = "GET",
        data: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 30.0,
    ) -> Tuple[int, bytes, Any]:
        req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), exc.headers

    def request_json(
        self,
        url: str,
        *,
        method: str = "GET",
        body: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        include_csrf: bool = True,
        timeout: float = 30.0,
    ) -> Tuple[int, Dict[str, Any]]:
        hdrs = dict(headers or {})
        data: Optional[bytes] = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        if include_csrf and self.csrf_token:
            hdrs.setdefault("X-OptiFlow-Human-Token", self.csrf_token)
        status, raw, _ = self.open_raw(
            url, method=method, data=data, headers=hdrs, timeout=timeout
        )
        return status, json.loads(raw.decode("utf-8")) if raw else {}

    def bootstrap_human_session(self, base: str) -> Tuple[str, str]:
        status, raw, headers = self.open_raw(f"{base}/", method="GET")
        assert status == 200
        set_cookie = headers.get("Set-Cookie") or ""
        assert "HttpOnly" in set_cookie
        assert "SameSite=Strict" in set_cookie
        html = raw.decode("utf-8")
        match = _CSRF_RE.search(html)
        assert match, "window.__OPTIFLOW_HUMAN_TOKEN__ not injected into GET /"
        self.csrf_token = json.loads(match.group(1))
        return set_cookie, self.csrf_token


def _parse_sse_events(raw_text: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for block in raw_text.replace("\r\n", "\n").split("\n\n"):
        lines = [ln for ln in block.split("\n") if ln and not ln.startswith(":")]
        if not lines:
            continue
        ev_type = "message"
        data_lines: List[str] = []
        for ln in lines:
            if ln.startswith("event:"):
                ev_type = ln.split(":", 1)[1].strip()
            elif ln.startswith("data:"):
                data_lines.append(ln.split(":", 1)[1].strip())
        if data_lines:
            parsed = json.loads("\n".join(data_lines))
            parsed.setdefault("_sse_event", ev_type)
            events.append(parsed)
    return events


@pytest.fixture()
def live_env(tmp_path: Path):
    service = PlatformService(build_default_registry(tmp_path), state_root=tmp_path)
    server, thread, base = serve_in_thread(service, port=0)
    try:
        yield server, service, base
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_endpoints_lists_collab_routes(live_env) -> None:
    _server, _service, base = live_env
    anon = _HttpClient()
    status, payload = anon.request_json(f"{base}/endpoints")
    assert status == 200
    routes = payload["endpoints"]
    for expected in (
        "/api/events",
        "/api/runs/{run_id}/assets",
        "/api/runs/{run_id}/assets/{key}",
        "/api/proposals",
        "/api/proposals/{id}/accept",
        "/api/proposals/{id}/reject",
        "/api/proposals/undo",
        "/api/settings",
        "/api/ai-connect",
        "/api/commands/call",
    ):
        assert any(expected in r for r in routes), f"missing {expected} in {routes}"


def test_phase1_assets_isolation_and_traversal(live_env) -> None:
    server, _service, base = live_env
    store = server.asset_store
    svg_a_iso = b"<svg xmlns='urn:test'><text>run-a isolux</text></svg>"
    svg_a_ov = b"<svg xmlns='urn:test'><text>run-a overlay</text></svg>"
    svg_b_iso = b"<svg xmlns='urn:test'><text>run-b isolux</text></svg>"
    svg_b_ov = b"<svg xmlns='urn:test'><text>run-b overlay</text></svg>"

    store.write_asset("run-a", "isolux", svg_a_iso, suffix=".svg", kind="isolux")
    store.write_asset("run-a", "overlay", svg_a_ov, suffix=".svg", kind="overlay")
    store.write_asset("run-b", "isolux", svg_b_iso, suffix=".svg", kind="isolux")
    store.write_asset("run-b", "overlay", svg_b_ov, suffix=".svg", kind="overlay")

    assert (
        store.resolve_asset_path("run-a", "isolux").resolve()
        != store.resolve_asset_path("run-b", "isolux").resolve()
    )

    anon = _HttpClient()
    st_list_a, list_a = anon.request_json(f"{base}/api/runs/run-a/assets")
    assert st_list_a == 200
    assert {a["key"] for a in list_a["assets"]} == {"isolux", "overlay"}

    for rid, key, expected in (
        ("run-a", "isolux", svg_a_iso),
        ("run-a", "overlay", svg_a_ov),
        ("run-b", "isolux", svg_b_iso),
        ("run-b", "overlay", svg_b_ov),
    ):
        st, body, hdrs = anon.open_raw(f"{base}/api/runs/{rid}/assets/{key}")
        assert st == 200
        assert hdrs.get("Content-Type", "").startswith("image/svg+xml")
        assert hdrs.get("X-Content-Type-Options") == "nosniff"
        assert hdrs.get("Content-Security-Policy") == "sandbox"
        assert body == expected

    # Unknown key, unknown run, and traversal attempts -> 404
    for bad_path in (
        "/api/runs/run-a/assets/missing",
        "/api/runs/nope/assets/isolux",
        "/api/runs/run-a/assets/..%2f..%2fevil",
        "/api/runs/..%2fevil/assets/isolux",
        "/api/runs/run-a/assets/..",
    ):
        st, _body, _hdrs = anon.open_raw(f"{base}{bad_path}")
        assert st == 404, f"expected 404 for {bad_path}, got {st}"


def test_phase1_sse_once_delivers_collab_job_and_workflow_events(live_env) -> None:
    _server, _service, base = live_env
    anon = _HttpClient()

    # Proposal creation event
    st, prop = anon.request_json(
        f"{base}/api/proposals",
        method="POST",
        body={"room_id": "R1", "title": "提亮", "patch": {"target_lux": 500}},
    )
    assert st == 201, prop

    # Sync run -> job.completed
    st, run_res = anon.request_json(
        f"{base}/run",
        method="POST",
        body={"pipeline": "lighting_plan", "task": TASK},
    )
    assert st == 200 and run_res["ok"] is True

    # Workflow start -> workflow.created / workflow.stage / workflow.status
    cfg = json.loads((FIXTURES / "sample_parse_config.json").read_text(encoding="utf-8"))
    st, wf = anon.request_json(
        f"{base}/workflows",
        method="POST",
        body={"project_id": "p1", "dxf": str(FIXTURES / "sample_room.dxf"), "config": cfg},
    )
    assert st == 202, wf
    run_id = wf["run_id"]
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        st, snap = anon.request_json(f"{base}/workflows/{run_id}")
        assert st == 200
        if snap["stage"] == "parsed" or snap["status"] in TERMINAL:
            break
        time.sleep(0.03)
    assert snap["stage"] == "parsed"

    # Fetch SSE stream once
    st, raw, hdrs = anon.open_raw(f"{base}/api/events?once=1&since=0")
    assert st == 200
    assert hdrs.get("Content-Type", "").startswith("text/event-stream")
    events = _parse_sse_events(raw.decode("utf-8"))
    types = {e["type"] for e in events}
    assert "proposal.created" in types
    assert "job.completed" in types
    assert "workflow.created" in types
    assert "workflow.stage" in types


def test_phase1_sse_background_stream_and_clean_shutdown(tmp_path: Path) -> None:
    service = PlatformService(build_default_registry(tmp_path), state_root=tmp_path)
    server, server_thread, base = serve_in_thread(service, port=0)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    connected = threading.Event()
    received: List[str] = []
    errors: List[BaseException] = []

    def reader() -> None:
        try:
            with opener.open(f"{base}/api/events?since=0", timeout=15) as resp:
                assert resp.status == 200
                connected.set()
                while True:
                    line = resp.readline()
                    if not line:
                        break
                    text = line.decode("utf-8", errors="replace")
                    received.append(text)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    assert connected.wait(timeout=5.0), "SSE client did not connect in time"

    # Emit after client connected
    server.event_bus.emit("live.ping", {"msg": "after-connect"})
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if any("after-connect" in s for s in received):
            break
        time.sleep(0.05)
    assert any("after-connect" in s for s in received), f"received={received}"

    # Shutdown MUST wake and terminate the live SSE handler cleanly without hanging
    t0 = time.monotonic()
    server.shutdown()
    server.server_close()
    server_thread.join(timeout=5.0)
    t.join(timeout=5.0)
    elapsed = time.monotonic() - t0
    assert not t.is_alive(), "SSE reader thread hung after server.shutdown()"
    assert elapsed < 4.0, f"server shutdown took too long: {elapsed:.2f}s"
    assert not errors, f"unexpected SSE reader errors: {errors}"


def test_phase2_auth_settings_optimistic_lock_multiroom_and_undo(live_env) -> None:
    _server, _service, base = live_env
    ai = _HttpClient(with_cookies=False)
    human = _HttpClient(with_cookies=True)

    # Create proposals for room:A (two competing at r0) and room:B (one at r0)
    st, prop_a1 = ai.request_json(
        f"{base}/api/proposals",
        method="POST",
        body={
            "room_id": "A",
            "title": "A 方案1",
            "patch": {"target_lux": 500},
            "source": "ai",
        },
    )
    assert st == 201 and prop_a1["slot_key"] == "room:A" and prop_a1["base_rev"] == 0

    st, prop_a2 = ai.request_json(
        f"{base}/api/proposals",
        method="POST",
        body={
            "room_id": "A",
            "title": "A 方案2 (竞争)",
            "patch": {"target_lux": 600},
            "source": "ai",
        },
    )
    assert st == 201 and prop_a2["slot_key"] == "room:A" and prop_a2["base_rev"] == 0

    st, prop_b1 = ai.request_json(
        f"{base}/api/proposals",
        method="POST",
        body={
            "room_id": "B",
            "title": "B 方案1",
            "patch": {"target_lux": 300},
            "source": "ai",
        },
    )
    assert st == 201 and prop_b1["slot_key"] == "room:B" and prop_b1["base_rev"] == 0

    st, prop_rej = ai.request_json(
        f"{base}/api/proposals",
        method="POST",
        body={"room_id": "C", "title": "C 待拒", "patch": {"target_lux": 400}},
    )
    assert st == 201

    # Forged caller="web_ui" WITHOUT Cookie+CSRF -> 401 on all protected routes
    for method, path, body in (
        ("POST", f"/api/proposals/{prop_a1['proposal_id']}/accept", {"caller": "web_ui"}),
        ("POST", f"/api/proposals/{prop_rej['proposal_id']}/reject", {"caller": "web_ui"}),
        ("POST", "/api/proposals/undo", {"slot_key": "room:A", "caller": "web_ui"}),
        ("GET", "/api/settings", None),
        ("POST", "/api/settings", {"api_key": "sk-evil", "caller": "web_ui", "pad": "x" * 2048}),
    ):
        st, err = ai.request_json(f"{base}{path}", method=method, body=body)
        assert st == 401, f"expected 401 for forged {method} {path}, got {st}: {err}"
        assert err.get("code") == "HUMAN_AUTH_REQUIRED"

    # Bootstrap human session via GET /
    human.bootstrap_human_session(base)

    # Authenticated settings: store secret, never leak plaintext, keep secret when omitted
    secret = "sk-super-secret-value-123456"
    st, saved = human.request_json(
        f"{base}/api/settings",
        method="POST",
        body={
            "provider": "openai_compat",
            "model": "gpt-4o-mini",
            "base_url": "http://127.0.0.1:9999/v1",
            "api_key": secret,
        },
    )
    assert st == 200
    assert saved["has_api_key"] is True
    assert secret not in json.dumps(saved)

    st, fetched = human.request_json(f"{base}/api/settings")
    assert st == 200
    assert fetched["has_api_key"] is True
    assert secret not in json.dumps(fetched)

    # Updating other fields without api_key keeps stored secret intact
    st, updated = human.request_json(
        f"{base}/api/settings",
        method="POST",
        body={"model": "gpt-4.1", "api_key": fetched["api_key"]},
    )
    assert st == 200
    assert updated["model"] == "gpt-4.1"
    assert updated["has_api_key"] is True
    assert secret not in json.dumps(updated)

    # Accept A1 -> r0 -> r1
    st, acc_a1 = human.request_json(
        f"{base}/api/proposals/{prop_a1['proposal_id']}/accept",
        method="POST",
        body={"expected_base_rev": 0, "note": "ok"},
    )
    assert st == 200
    assert acc_a1["prev_rev"] == 0 and acc_a1["new_rev"] == 1
    assert acc_a1["new_rev_label"] == "r1"

    # Stale accept on A2 -> 409 STALE_CONFLICT
    st, conflict = human.request_json(
        f"{base}/api/proposals/{prop_a2['proposal_id']}/accept",
        method="POST",
        body={"expected_base_rev": 0},
    )
    assert st == 409
    assert conflict["code"] == "STALE_CONFLICT"
    assert conflict["slot_key"] == "room:A"
    assert conflict["expected_rev"] == 0
    assert conflict["actual_rev"] == 1

    # Multi-room isolation: B1 still accepts cleanly at r0 -> r1
    st, acc_b1 = human.request_json(
        f"{base}/api/proposals/{prop_b1['proposal_id']}/accept",
        method="POST",
        body={"expected_base_rev": 0},
    )
    assert st == 200
    assert acc_b1["slot"]["slot_key"] == "room:B"
    assert acc_b1["new_rev"] == 1

    # Reject C
    st, rej_c = human.request_json(
        f"{base}/api/proposals/{prop_rej['proposal_id']}/reject",
        method="POST",
        body={"note": "不要"},
    )
    assert st == 200 and rej_c["status"] == "rejected"

    # Undo room:A -> rolls back to r0 without affecting room:B
    st, undone = human.request_json(
        f"{base}/api/proposals/undo",
        method="POST",
        body={"slot_key": "room:A", "note": "rollback"},
    )
    assert st == 200
    assert undone["rev"] == 0 and undone["rev_label"] == "r0"
    assert undone["slot"]["official_state"] == {}

    st, listing = ai.request_json(f"{base}/api/proposals")
    assert st == 200
    slots = {s["slot_key"]: s for s in listing["slots"]}
    assert slots["room:A"]["rev"] == 0
    assert slots["room:B"]["rev"] == 1
    assert slots["room:B"]["official_state"] == {"target_lux": 300}


def test_phase3_ai_connect_dynamic_and_commands_call_gating(live_env) -> None:
    _server, _service, base = live_env
    ai = _HttpClient(with_cookies=False)
    human = _HttpClient(with_cookies=True)
    human.bootstrap_human_session(base)

    temp_cmd_id = "test_temp.dynamic_mutator"
    assert temp_cmd_id not in commands.COMMANDS
    commands.COMMANDS[temp_cmd_id] = commands.Command(
        id=temp_cmd_id,
        handler=lambda echo="ok": {"echo": echo},
        params=(commands.Param("echo", "str", required=False, default="ok", help="echo"),),
        returns="dict",
        description="temporary command for dynamic ai-connect test",
        group="test",
    )
    try:
        st, payload = ai.request_json(f"{base}/api/ai-connect")
        assert st == 200
        tools = payload["catalog"]["tools"]
        names = {t["name"] for t in tools}
        assert temp_cmd_id in names
        assert payload["catalog"]["count"] == len(tools)
        assert "mcpServers" in payload["mcp_config"]
        assert "skill_md" in payload and len(payload["skill_md"]) > 0

        # Read-only command works WITHOUT human auth
        st, ro_res = ai.request_json(
            f"{base}/api/commands/call",
            method="POST",
            body={"command": "service.capabilities", "params": {}},
        )
        assert st == 200 and ro_res["ok"] is True
        assert ro_res["command"] == "service.capabilities"

        # Mutating command BLOCKED without human auth (even with forged caller)
        st, deny = ai.request_json(
            f"{base}/api/commands/call",
            method="POST",
            body={
                "command": temp_cmd_id,
                "params": {"echo": "blocked"},
                "caller": "web_ui",
            },
        )
        assert st == 401 and deny["code"] == "HUMAN_AUTH_REQUIRED"

        # Mutating command SUCCEEDS with valid human session Cookie+CSRF
        st, ok_res = human.request_json(
            f"{base}/api/commands/call",
            method="POST",
            body={"command": temp_cmd_id, "params": {"echo": "allowed"}},
        )
        assert st == 200 and ok_res["ok"] is True
        assert ok_res["result"] == {"echo": "allowed"}
    finally:
        commands.COMMANDS.pop(temp_cmd_id, None)
