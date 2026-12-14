# -*- coding: utf-8 -*-
"""Task 6.3（补-5）：纯矢量等照度线热力图 / UGR 棒棒糖图 / C0 朝向图 / 多方案对比测试。"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from optiflow.algo import IesDistribution, PhotoFixture, evaluate_ies_field
from optiflow.viz import (
    compare_variants,
    marching_squares_segments,
    render_c0_orientation_svg,
    render_comparison_html,
    render_isolux_svg,
    render_ugr_lollipop_svg,
)

IES_DIR = Path(__file__).resolve().parent.parent / "assets" / "ies"
PANEL_IES = IES_DIR / "opple_ledpanelrc-g-re298-33w-4000-wh-ct.ies"
ROOM_RECT = [(0.0, 0.0), (8.0, 0.0), (8.0, 6.0), (0.0, 6.0)]


def _parse_svg(svg: str) -> ET.Element:
    assert "<script" not in svg.lower()
    assert "http://www.w3.org/2000/svg" in svg
    assert len(svg.encode("utf-8")) < 150 * 1024
    return ET.fromstring(svg)


def test_marching_squares_and_isolux_svg() -> None:
    xs = [0.0, 1.0, 2.0]
    ys = [0.0, 1.0, 2.0]
    grid = [
        [200.0, 400.0, 200.0],
        [400.0, 800.0, 400.0],
        [200.0, 400.0, 200.0],
    ]
    segs = marching_squares_segments(xs, ys, grid, 500.0)
    assert len(segs) >= 4

    dist = IesDistribution.from_ies_file(PANEL_IES)
    fixtures = [
        PhotoFixture(x=2.0, y=3.0, height=2.25, distribution=dist, power_w=33.0),
        PhotoFixture(x=6.0, y=3.0, height=2.25, distribution=dist, power_w=33.0),
    ]
    ev = evaluate_ies_field(ROOM_RECT, fixtures, spacing=0.5, margin=0.5, return_grid=True)
    svg = render_isolux_svg(
        ROOM_RECT,
        ev["grid"]["xs"],
        ev["grid"]["ys"],
        ev["grid"]["values"],
        desks=[{"id": "D1", "bbox": [2.5, 2.0, 5.5, 4.0]}],
        luminaires=[{"x": 2.0, "y": 3.0}, {"x": 6.0, "y": 3.0}],
        source_track="predicted",
    )
    root = _parse_svg(svg)
    assert root.tag.endswith("svg")
    assert "预估轨" in svg
    assert "<path" in svg

    fixed_svg = render_isolux_svg(
        ROOM_RECT,
        ev["grid"]["xs"],
        ev["grid"]["ys"],
        ev["grid"]["values"],
        vmin=0.0,
        vmax=1000.0,
    )
    _parse_svg(fixed_svg)
    assert ">1000 lx<" in fixed_svg and ">0 lx<" in fixed_svg


def test_ugr_lollipop_empty_and_measured_states() -> None:
    empty_svg = render_ugr_lollipop_svg([])
    _parse_svg(empty_svg)
    assert "未布测 UGR" in empty_svg

    items = [
        {"label": "席01", "ugr": 16.4},
        {"label": "席02", "ugr": 18.5},
        {"label": "席03", "ugr": 21.2},
    ]
    svg = render_ugr_lollipop_svg(items, limit=19.0, source_track="measured")
    _parse_svg(svg)
    assert "实测轨" in svg
    assert "16.4" in svg and "21.2" in svg
    assert "#dc2626" in svg  # 超限红与国标限值虚线


def test_c0_orientation_svg_shows_models_arrows_and_dimming() -> None:
    lums = [
        {"x": 2.0, "y": 2.0, "model": "Panel-33W", "c0_deg": 0.0, "dimming": 0.72},
        {"x": 6.0, "y": 4.0, "model": "Linear-35W", "rotation": [0.0, 0.0, 90.0], "dimming": 1.0},
    ]
    svg = render_c0_orientation_svg(
        ROOM_RECT,
        lums,
        desks=[{"id": "D1", "bbox": [2.5, 2.0, 5.5, 4.0]}],
        calc_points=[{"x": 4.0, "y": 3.0}],
    )
    _parse_svg(svg)
    assert "Panel-33W" in svg
    assert "Linear-35W" in svg
    assert "72%" in svg


def test_compare_variants_computes_deltas_and_flags_cross_track() -> None:
    comp = compare_variants(
        [
            {
                "label": "满功率基线",
                "source_track": "predicted",
                "avg_lx": 820.0,
                "u0": 0.72,
                "installed_power_w": 948.0,
                "installed_lpd_w_m2": 9.71,
                "ies_sha256s": ["aaa"],
            },
            {
                "label": "DALI 调光方案",
                "source_track": "predicted",
                "avg_lx": 520.0,
                "u0": 0.76,
                "installed_power_w": 948.0,
                "dimmed_power_w": 601.0,
                "installed_lpd_w_m2": 9.71,
                "dimmed_lpd_w_m2": 6.16,
                "ies_sha256s": ["aaa"],
            },
        ]
    )
    assert comp["cross_track"] is False
    v2 = comp["variants"][1]
    assert v2["delta_avg_lx"] == -300.0
    assert v2["delta_u0"] == 0.04
    assert v2["power_saving_pct"] == pytest.approx(36.6)
    html_tbl = render_comparison_html(comp)
    assert "DALI 调光方案" in html_tbl
    assert "36.6%" in html_tbl

    cross = compare_variants(
        [
            {"label": "A", "source_track": "predicted", "avg_lx": 500.0},
            {"label": "B", "source_track": "measured", "avg_lx": 510.0},
        ]
    )
    assert cross["cross_track"] is True
    assert "跨轨" in (cross["warning"] or "")
    assert "跨轨" in render_comparison_html(cross)
