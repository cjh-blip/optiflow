# -*- coding: utf-8 -*-
"""Regression tests for v1.15.1 AI integration fixes:
- P0-2: mcp._load_shell_actions honors GUANGSHU_SHELL_DIR and GUANGSHU_MCP_PLATFORM_ONLY
- P2-7: report_assembler falls back to PDF target_lx/target_u0 when external criteria is omitted
- P2-8: report_assembler warns on nominal CCT vs PDF CCT and Ra=100 metadata defaults
"""
from __future__ import annotations

from pathlib import Path

from optiflow import mcp, report_assembler


def test_mcp_load_shell_actions_respects_platform_only(monkeypatch) -> None:
    monkeypatch.setenv(mcp.PLATFORM_ONLY_ENV, "1")
    monkeypatch.setenv("GUANGSHU_SHELL_DIR", r"D:\homework\optiflow-app\standalone")
    added = mcp._load_shell_actions()
    assert added == []


def test_mcp_load_shell_actions_honors_shell_dir_env(monkeypatch, tmp_path: Path) -> None:
    import sys

    monkeypatch.delenv(mcp.PLATFORM_ONLY_ENV, raising=False)
    monkeypatch.setenv("GUANGSHU_SHELL_DIR", str(tmp_path))
    (tmp_path / "app_commands.py").write_text("# dummy\n", encoding="utf-8")
    monkeypatch.delitem(sys.modules, "app_commands", raising=False)
    monkeypatch.delitem(sys.modules, "app_real", raising=False)
    orig_path = list(sys.path)
    try:
        mcp._load_shell_actions()
        assert str(tmp_path.resolve()) in sys.path
    finally:
        sys.path[:] = orig_path
        sys.modules.pop("app_commands", None)
        sys.modules.pop("app_real", None)


def test_mcp_load_shell_actions_strict_missing_env_and_shallow_path(monkeypatch, tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist"
    monkeypatch.delenv(mcp.PLATFORM_ONLY_ENV, raising=False)
    monkeypatch.setenv("GUANGSHU_SHELL_DIR", str(missing))
    assert mcp._load_shell_actions() == []


def test_mcp_stdlib_stdio_loop_and_error_guards(monkeypatch) -> None:
    import io
    import json

    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "service.capabilities", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "service.capabilities", "arguments": []}},
        {"jsonrpc": "2.0", "id": 6, "method": "unknown.method"},
    ]
    in_buf = io.BytesIO(("\n".join(json.dumps(r) for r in reqs) + "\n").encode("utf-8"))
    out_buf = io.BytesIO()
    rc = mcp._run_stdio_stdlib(in_buf, out_buf)
    assert rc == 0
    lines = [json.loads(line) for line in out_buf.getvalue().decode("utf-8").splitlines() if line.strip()]
    by_id = {m["id"]: m for m in lines}
    assert by_id[1]["result"]["serverInfo"]["name"] == mcp.SERVER_NAME
    assert by_id[2]["result"] == {}
    assert len(by_id[3]["result"]["tools"]) >= 20
    assert by_id[4]["result"]["isError"] is False
    assert by_id[5]["result"]["isError"] is True
    assert by_id[6]["error"]["code"] == -32601

    # Falsy non-dict arguments must fail with INVALID_ARGUMENTS
    for bad in ([], "", 0, False):
        res = mcp.call_tool("service.capabilities", bad)  # type: ignore[arg-type]
        assert res.isError is True
        body = json.loads(res.content[0].text)
        assert body["code"] == "INVALID_ARGUMENTS"

    # extra cannot overwrite protected 'code'
    payload = mcp.build_tool_error_payload("boom", code="REAL", extra={"code": "FAKE", "ok": True, "error": "x"})
    assert payload["ok"] is False
    assert payload["error"] == "boom"
    assert payload["code"] == "REAL"

    # falsy numeric error=0 must not be replaced
    fmt = mcp.format_tool_result_dict({"ok": False, "error": 0})
    assert json.loads(fmt["content"][0]["text"])["error"] == 0


def test_ai_connect_frozen_uses_guangshu_cmd(tmp_path: Path) -> None:
    from optiflow import ai_connect

    fake_exe = tmp_path / "GuangshuBackend.exe"
    fake_exe.write_text("", encoding="utf-8")
    fake_cmd = tmp_path / "guangshu.cmd"
    fake_cmd.write_text("@echo off\n", encoding="utf-8")

    cfg = ai_connect.build_mcp_config(python_executable=str(fake_exe))
    srv = cfg["mcpServers"]["optiflow"]
    assert srv["command"] == str(fake_cmd.resolve())
    assert srv["args"] == ["mcp", "--transport", "stdio"]
    assert "-m" not in srv["args"]

    cli = ai_connect.build_cli_examples(python_executable=str(fake_exe))
    assert "guangshu.cmd" in cli["describe"]
    assert "-m optiflow" not in cli["describe"]


def test_report_assembler_pdf_target_fallback_and_absent_behavior() -> None:
    pkg_with_targets = {
        "workplane": {
            "illuminance": {
                "avg_lx": 434.0,
                "target_lx": 500.0,
                "uniformity_u0": 0.17,
                "target_u0": 0.6,
            }
        },
        "metrics_extra": {"lpd_w_m2": 5.03, "cct_k": 4000.0, "ra": 82.0},
        "luminaires": [{"count": 6, "model": "Panel-35W-4000K", "sku": "X", "flux_lm": 4000, "power_w": 35}],
    }
    rows = report_assembler.metrics_rows(pkg_with_targets, criteria=None)
    by_key = {r["key"]: r for r in rows}
    assert "500 lx" in by_key["illuminance_avg"]["threshold"]
    assert "DIALux 预设" in by_key["illuminance_avg"]["threshold"]
    assert by_key["illuminance_avg"]["verdict"] == "未达标"
    assert "0.6" in by_key["uniformity_u0"]["threshold"]
    assert by_key["uniformity_u0"]["verdict"] == "未达标"
    assert by_key["lpd_target"]["threshold"] == "—（标准未规定）"

    pkg_without_targets = {
        "workplane": {"illuminance": {"avg_lx": 434.0, "uniformity_u0": 0.17}},
        "metrics_extra": {"lpd_w_m2": 5.03},
        "luminaires": [],
    }
    rows2 = report_assembler.metrics_rows(pkg_without_targets, criteria=None)
    by_key2 = {r["key"]: r for r in rows2}
    assert by_key2["illuminance_avg"]["threshold"] == "—（标准未规定）"
    assert by_key2["uniformity_u0"]["threshold"] == "—（标准未规定）"


def test_report_assembler_ies_cct_and_ra_warning() -> None:
    pkg = {
        "workplane": {"illuminance": {"avg_lx": 434.0, "target_lx": 500.0, "uniformity_u0": 0.17, "target_u0": 0.6}},
        "metrics_extra": {"lpd_w_m2": 5.03, "cct_k": 3000.0, "ra": 100.0},
        "luminaires": [
            {
                "count": 6,
                "model": "LEDPanelRc-S4-Sq595-35W-4000-WH-U19",
                "sku": "542004044000",
                "flux_lm": 3999.0,
                "power_w": 35.0,
            }
        ],
    }
    md = report_assembler.assemble_report(pkg, project_name="研发室一")
    assert "元数据提示" in md
    assert "4000 K" in md
    assert "Ra=100" in md


def test_furniture_catalog_desk_height_and_axis_alignment() -> None:
    from optiflow.furniture_catalog import load_furniture_catalog, match_furniture_item

    cat = load_furniture_catalog()

    # 1. Office workstation desk must NOT match industrial Werkbaenke
    ws = {
        "id": "F01_ws",
        "room_id": "R1",
        "name": "8人双面对坐长工位桌",
        "kind": "table",
        "bbox": [0.1, 4.25, 4.7, 5.45],
        "dims_m": [4.6, 1.2, 0.75],
        "height_m": 0.75,
        "rotation_z_deg": 0.0,
    }
    rec_ws = match_furniture_item(ws, cat)
    assert rec_ws["subcategory"] != "Werkbaenke"
    assert rec_ws["height_m"] == 0.75

    # 2. Low return cabinet keeps 0.72m height & matches a low cabinet (not 2.0m wardrobe)
    cab_low = {
        "id": "F11_ret",
        "room_id": "R1",
        "name": "大班台东侧副柜",
        "kind": "cabinet",
        "bbox": [3.52, 0.85, 4.02, 2.05],
        "dims_m": [0.5, 1.2, 0.72],
        "height_m": 0.72,
        "rotation_z_deg": 0.0,
    }
    rec_low = match_furniture_item(cab_low, cat)
    assert rec_low["height_m"] == 0.72
    assert rec_low["catalog_dims_m"][2] <= 1.0

    # 3. Tall AC tower keeps 1.78m height
    ac = {
        "id": "F13_ac",
        "room_id": "R1",
        "name": "西南角立式空调",
        "kind": "cabinet",
        "bbox": [0.15, 0.1, 0.67, 0.52],
        "dims_m": [0.52, 0.42, 1.78],
        "height_m": 1.78,
        "rotation_z_deg": 0.0,
    }
    rec_ac = match_furniture_item(ac, cat)
    assert rec_ac["height_m"] == 1.78

    # 4. Coffee table (0.65x1.30x0.45) aligns long axis with 60x120_couch.m3d without 90° distortion
    tea = {
        "id": "F15_tea",
        "room_id": "R1",
        "name": "岩板茶几",
        "kind": "table",
        "bbox": [5.35, 2.75, 6.0, 4.05],
        "dims_m": [1.3, 0.65, 0.45],
        "height_m": 0.45,
        "rotation_z_deg": 270.0,
    }
    rec_tea = match_furniture_item(tea, cat)
    assert rec_tea["height_m"] == 0.45
    tx, ty, _tz = rec_tea["target_dims_m"]
    cx, cy, _cz = rec_tea["catalog_dims_m"]
    assert (tx > ty) == (cx > cy), f"Axis swap distortion: target={rec_tea['target_dims_m']} cat={rec_tea['catalog_dims_m']}"


def test_furniture_catalog_preserves_directional_rot_workbench_and_height_edge_cases() -> None:
    from optiflow.furniture_catalog import load_furniture_catalog, match_furniture_item

    cat = load_furniture_catalog()

    # Directional sofa keeps explicit 180° (never mutated to 270°)
    sofa = {
        "id": "S1", "room_id": "R1", "name": "2人沙发", "kind": "sofa",
        "bbox": [0.0, 0.0, 0.9, 1.8], "height_m": 0.85, "rotation_z_deg": 180.0,
    }
    rec_sofa = match_furniture_item(sofa, cat)
    assert rec_sofa["rotation_z_deg"] == 180.0

    # Non-orthogonal table angle (45°) kept untouched
    tbl45 = {
        "id": "T45", "room_id": "R1", "name": "斜放会议桌", "kind": "table",
        "bbox": [0.0, 0.0, 2.0, 1.0], "height_m": 0.75, "rotation_z_deg": 45.0,
    }
    assert match_furniture_item(tbl45, cat)["rotation_z_deg"] == 45.0

    # Explicit workbench name can still match Werkbaenke
    wb = {
        "id": "WB1", "room_id": "R1", "name": "Werkbank 工作台 200x75", "kind": "table",
        "bbox": [0.0, 0.0, 2.0, 0.75], "height_m": 0.85,
    }
    assert match_furniture_item(wb, cat)["subcategory"] == "Werkbaenke"

    # Invalid dims_m[2]=0.0 must not shadow valid height_m=1.78
    cab = {
        "id": "CAB_Z", "room_id": "R1", "name": "立柜", "kind": "cabinet",
        "bbox": [0.0, 0.0, 0.5, 0.5], "dims_m": [0.5, 0.5, 0.0], "height_m": 1.78,
    }
    assert match_furniture_item(cab, cat)["height_m"] == 1.78

    # Empty catalog + bad height string must not crash, and valid height must be preserved
    empty_cat = {"items": [], "catalog_source": "empty"}
    rec_tea = match_furniture_item(
        {"id": "TE", "room_id": "R1", "name": "茶几", "kind": "table", "bbox": [0, 0, 1.2, 0.6], "height_m": 0.45},
        empty_cat,
    )
    assert rec_tea["height_m"] == 0.45
    rec_bad = match_furniture_item(
        {"id": "TB", "room_id": "R1", "name": "桌", "kind": "table", "bbox": [0, 0, 1.2, 0.6], "height_m": "bad"},
        empty_cat,
    )
    assert rec_bad["height_m"] > 0


def test_report_assembler_cct_false_positives_and_multi_workplane() -> None:
    # No false-positive CCT warnings on lumens, lifespan, IP codes, or tunable-white ranges
    for model, pdf_cct in (
        ("Panel-3000lm-4000K", 4000.0),
        ("LED-35W-6000lm-4000K", 4000.0),
        ("Strip-5000-50000h-4000K", 4000.0),
        ("Fixture-3000-IP65", 4000.0),
        ("Panel-2700-6500K-TW", 4000.0),
    ):
        pkg = {
            "workplane": {"illuminance": {"avg_lx": 400.0, "uniformity_u0": 0.6}},
            "metrics_extra": {"cct_k": pdf_cct, "ra": 82.0},
            "luminaires": [{"model": model, "count": 1}],
        }
        assert report_assembler._ies_metadata_warnings(pkg) == [], f"False positive for {model}"

    # Bool / NaN targets ignored safely
    pkg_bad = {
        "workplane": {"illuminance": {"avg_lx": 400.0, "target_lx": True, "target_u0": float("nan")}},
        "metrics_extra": {"cct_k": True, "ra": 82.0},
        "luminaires": [{"model": "Panel-4000K", "count": 1}],
    }
    assert report_assembler._pdf_fallback_rule(pkg_bad, "illuminance_avg") == {}
    assert report_assembler._pdf_fallback_rule(pkg_bad, "uniformity_u0") == {}
    assert report_assembler._ies_metadata_warnings(pkg_bad) == []

    # Multi-workplane uses per-face preset targets instead of leaking face[0] room-wide
    pkg_multi = {
        "workplane": [
            {"name": "WP1", "illuminance": {"avg_lx": 450.0, "target_lx": 500.0, "uniformity_u0": 0.65, "target_u0": 0.6}},
            {"name": "WP2", "illuminance": {"avg_lx": 320.0, "target_lx": 300.0, "uniformity_u0": 0.50, "target_u0": 0.4}},
        ],
        "metrics_extra": {"lpd_w_m2": 5.0},
        "luminaires": [],
    }
    assert report_assembler._pdf_fallback_rule(pkg_multi, "illuminance_avg") == {}
    wp_rows = report_assembler._workplane_row_data(pkg_multi, {})
    assert "500 lx" in wp_rows[0]["avgThreshold"] and wp_rows[0]["avgVerdict"] == "未达标"
    assert "300 lx" in wp_rows[1]["avgThreshold"] and wp_rows[1]["avgVerdict"] == "达标"

    # Section 4 text matches Section 2 PDF preset note
    md = report_assembler.assemble_report(pkg_multi, project_name="多工作面")
    assert "已按 DIALux PDF 预设目标值标示参考判定" in md


def test_proposals_diff_and_llm_preset_key_guard(tmp_path: Path) -> None:
    from optiflow.llm_client import resolve_llm_config
    from optiflow.proposals import ProposalStore, StaleConflictError

    # Cloud preset with requires_api_key=True must stay configured=False without key
    cfg = resolve_llm_config({"preset": "deepseek", "enabled": True, "api_key": ""})
    assert cfg["configured"] is False

    # Scalar<->dict diff must surface original scalar value; empty dict skipped
    store = ProposalStore(tmp_path)
    p1 = store.create_proposal(slot_key="room:R1", patch={"x": {"a": 2}, "empty": {}}, summary="s")
    store.accept_proposal(
        store.create_proposal(slot_key="room:R1", patch={"x": 1}, summary="set scalar")["proposal_id"]
    )
    try:
        store.accept_proposal(p1["proposal_id"])
        raise AssertionError("expected StaleConflictError")
    except StaleConflictError as exc:
        fields = {r["field"]: r for r in exc.diff_rows}
        assert "empty" not in fields
        assert fields["x"]["current"] == 1
        assert fields["x"]["proposed"] == {"a": 2}
