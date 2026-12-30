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
    monkeypatch.delenv(mcp.PLATFORM_ONLY_ENV, raising=False)
    monkeypatch.setenv("GUANGSHU_SHELL_DIR", str(tmp_path))
    (tmp_path / "app_commands.py").write_text("# dummy\n", encoding="utf-8")
    monkeypatch.setattr(mcp, "__import__", lambda name: None, raising=False)
    # Just assert path discovery inserts tmp_path at sys.path[0]
    import sys

    orig_path = list(sys.path)
    try:
        mcp._load_shell_actions()
        assert str(tmp_path) in sys.path
    finally:
        sys.path[:] = orig_path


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
