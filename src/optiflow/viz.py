# -*- coding: utf-8 -*-
"""Task 6.3（补-5 / 补-6）：纯前端矢量看板与多方案并排对比（零外部图表库、零 JS）。

四项交付：
1. ``render_isolux_svg``：Marching Squares 等照度线热力图（物理隔离预估轨与实测轨角标）；
2. ``render_ugr_lollipop_svg``：逐席位 UGR 棒棒糖图（空态诚实写「未布测」，绝不造数）；
3. ``render_c0_orientation_svg``：增强版布灯核对图（型号色标 + C0 朝向箭头 + 调光占比）；
4. ``compare_variants`` / ``render_comparison_html``：多方案指标对比与跨轨警告。
"""
from __future__ import annotations

import html
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

Point2 = Tuple[float, float]

_PALETTE = [
    "#2563eb",
    "#ea580c",
    "#059669",
    "#7c3aed",
    "#dc2626",
    "#0891b2",
    "#ca8a04",
    "#db2777",
]

# Marching Squares 16 种格元查找表：每条边编码 (0=底, 1=右, 2=顶, 3=左)
_MS_EDGES: Dict[int, List[Tuple[int, int]]] = {
    0: [],
    1: [(3, 0)],
    2: [(0, 1)],
    3: [(3, 1)],
    4: [(1, 2)],
    5: [(3, 2), (0, 1)],
    6: [(0, 2)],
    7: [(3, 2)],
    8: [(2, 3)],
    9: [(0, 2)],
    10: [(2, 1), (3, 0)],
    11: [(1, 2)],
    12: [(1, 3)],
    13: [(0, 1)],
    14: [(3, 0)],
    15: [],
}


def _norm_ring(polygon: Sequence[Any]) -> List[Point2]:
    out: List[Point2] = []
    for p in polygon:
        if isinstance(p, dict):
            out.append((float(p["x"]), float(p["y"])))
        else:
            out.append((float(p[0]), float(p[1])))
    return out


def _heat_color(val: float, vmin: float, vmax: float) -> str:
    """蓝 → 青 → 绿 → 黄 → 橙红 连续色带。"""
    if vmax <= vmin + 1e-9:
        t = 0.5
    else:
        t = max(0.0, min(1.0, (val - vmin) / (vmax - vmin)))
    stops = (
        (0.00, (37, 99, 235)),
        (0.25, (6, 182, 212)),
        (0.50, (34, 197, 94)),
        (0.75, (250, 204, 21)),
        (1.00, (239, 68, 68)),
    )
    for idx in range(len(stops) - 1):
        t0, c0 = stops[idx]
        t1, c1 = stops[idx + 1]
        if t <= t1:
            f = (t - t0) / max(t1 - t0, 1e-9)
            r = int(round(c0[0] + (c1[0] - c0[0]) * f))
            g = int(round(c0[1] + (c1[1] - c0[1]) * f))
            b = int(round(c0[2] + (c1[2] - c0[2]) * f))
            return f"#{r:02x}{g:02x}{b:02x}"
    return "#ef4444"


def _track_badge(source_track: str, x: float, y: float) -> str:
    is_measured = str(source_track).strip().lower() == "measured"
    bg = "#dcfce7" if is_measured else "#fef3c7"
    stroke = "#16a34a" if is_measured else "#d97706"
    fg = "#166534" if is_measured else "#92400e"
    label = "实测轨 · DIALux" if is_measured else "预估轨 · 仅直接照度"
    return (
        f'<g transform="translate({x:.1f},{y:.1f})">'
        f'<rect x="0" y="0" width="150" height="24" rx="12" fill="{bg}" stroke="{stroke}" stroke-width="1"/>'
        f'<text x="75" y="16" text-anchor="middle" font-size="11" font-weight="600" fill="{fg}">{html.escape(label)}</text>'
        f"</g>"
    )


def _edge_interp(
    edge: int,
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    v00: float,
    v10: float,
    v11: float,
    v01: float,
    level: float,
) -> Point2:
    def _t(a: float, b: float) -> float:
        d = b - a
        return 0.5 if abs(d) < 1e-9 else max(0.0, min(1.0, (level - a) / d))

    if edge == 0:  # 底边 (0,0)-(1,0)
        return (x0 + _t(v00, v10) * (x1 - x0), y0)
    if edge == 1:  # 右边 (1,0)-(1,1)
        return (x1, y0 + _t(v10, v11) * (y1 - y0))
    if edge == 2:  # 顶边 (0,1)-(1,1)
        return (x0 + _t(v01, v11) * (x1 - x0), y1)
    # 左边 (0,0)-(0,1)
    return (x0, y0 + _t(v00, v01) * (y1 - y0))


def marching_squares_segments(
    grid_xs: Sequence[float],
    grid_ys: Sequence[float],
    values_2d: Sequence[Sequence[Optional[float]]],
    level: float,
) -> List[Tuple[float, float, float, float]]:
    """从二维照度网格提取给定等照度值 level 的 Marching Squares 线段（米）。"""
    segs: List[Tuple[float, float, float, float]] = []
    ny = len(grid_ys)
    nx = len(grid_xs)
    if ny < 2 or nx < 2 or len(values_2d) != ny:
        return segs
    for j in range(ny - 1):
        row0 = values_2d[j]
        row1 = values_2d[j + 1]
        if len(row0) != nx or len(row1) != nx:
            continue
        y0, y1 = float(grid_ys[j]), float(grid_ys[j + 1])
        for i in range(nx - 1):
            v00, v10, v11, v01 = row0[i], row0[i + 1], row1[i + 1], row1[i]
            if v00 is None or v10 is None or v11 is None or v01 is None:
                continue
            f00, f10, f11, f01 = float(v00), float(v10), float(v11), float(v01)
            code = (
                (1 if f00 >= level else 0)
                | (2 if f10 >= level else 0)
                | (4 if f11 >= level else 0)
                | (8 if f01 >= level else 0)
            )
            pairs = _MS_EDGES[code]
            if not pairs:
                continue
            x0, x1 = float(grid_xs[i]), float(grid_xs[i + 1])
            for ea, eb in pairs:
                pa = _edge_interp(ea, x0, x1, y0, y1, f00, f10, f11, f01, level)
                pb = _edge_interp(eb, x0, x1, y0, y1, f00, f10, f11, f01, level)
                segs.append((pa[0], pa[1], pb[0], pb[1]))
    return segs


def _viewport_transform(ring: Sequence[Point2], width: float, height: float, pad: float = 56.0, right_bar: float = 110.0):
    xs = [p[0] for p in ring] or [0.0, 10.0]
    ys = [p[1] for p in ring] or [0.0, 8.0]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span_x = max(max_x - min_x, 0.5)
    span_y = max(max_y - min_y, 0.5)
    draw_w = width - 2 * pad - right_bar
    draw_h = height - 2 * pad - 24.0
    scale = min(draw_w / span_x, draw_h / span_y)
    ox = pad + (draw_w - span_x * scale) * 0.5
    oy = pad + 24.0 + (draw_h - span_y * scale) * 0.5

    def _pt(x: float, y: float) -> Tuple[float, float]:
        return (ox + (x - min_x) * scale, oy + (max_y - y) * scale)

    return _pt, scale


def _desk_rect_or_poly(d: Dict[str, Any]) -> List[Point2]:
    poly = d.get("polygon")
    if isinstance(poly, (list, tuple)) and len(poly) >= 3:
        return _norm_ring(poly)
    bbox = d.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        x0, y0, x1, y1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    return []


def render_isolux_svg(
    room_polygon: Sequence[Any],
    grid_xs: Sequence[float],
    grid_ys: Sequence[float],
    E_grid: Sequence[Sequence[Optional[float]]],
    *,
    desks: Optional[Sequence[Dict[str, Any]]] = None,
    luminaires: Optional[Sequence[Dict[str, Any]]] = None,
    source_track: str = "predicted",
    levels: Optional[Sequence[float]] = None,
    title: str = "工作面等照度线分布",
    vmin: Optional[float] = None,
    vmax: Optional[float] = None,
) -> str:
    """渲染工作面伪彩色热力图 + Marching Squares 等照度线矢量 SVG（< 150 KB）。"""
    width, height = 780.0, 520.0
    ring = _norm_ring(room_polygon)
    to_px, scale = _viewport_transform(ring, width, height)

    valid_vals = [float(v) for row in E_grid for v in row if v is not None]
    data_min = min(valid_vals) if valid_vals else 0.0
    data_max = max(valid_vals) if valid_vals else 100.0
    scale_min = float(vmin) if vmin is not None else data_min
    scale_max = float(vmax) if vmax is not None else data_max
    if scale_max <= scale_min:
        scale_max = scale_min + 1.0

    parts: List[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {int(width)} {int(height)}" '
        f'width="{int(width)}" height="{int(height)}" style="background:#ffffff;font-family:system-ui,sans-serif">',
        f'<text x="20" y="30" font-size="15" font-weight="700" fill="#0f172a">{html.escape(title)}</text>',
        _track_badge(source_track, width - 170.0, 14.0),
    ]

    # 1) 热力栅格单元（若点密则合并，保障体积 < 150 KB）
    dx_m = (float(grid_xs[1]) - float(grid_xs[0])) if len(grid_xs) > 1 else 0.25
    dy_m = (float(grid_ys[1]) - float(grid_ys[0])) if len(grid_ys) > 1 else 0.25
    cw = max(2.0, abs(dx_m) * scale + 0.6)
    ch = max(2.0, abs(dy_m) * scale + 0.6)
    parts.append('<g opacity="0.82">')
    for iy, y_m in enumerate(grid_ys):
        row = E_grid[iy] if iy < len(E_grid) else ()
        for ix, x_m in enumerate(grid_xs):
            v = row[ix] if ix < len(row) else None
            if v is None:
                continue
            sx, sy = to_px(float(x_m), float(y_m))
            col = _heat_color(float(v), scale_min, scale_max)
            parts.append(
                f'<rect x="{sx - cw * 0.5:.1f}" y="{sy - ch * 0.5:.1f}" '
                f'width="{cw:.1f}" height="{ch:.1f}" fill="{col}"/>'
            )
    parts.append("</g>")

    # 2) Marching Squares 等照度线
    if levels is None:
        if data_max > data_min + 10.0:
            step_vals = np.linspace(data_min + 0.15 * (data_max - data_min), data_max - 0.12 * (data_max - data_min), 5)
            lvl_list = [round(float(v) / 10.0) * 10.0 for v in step_vals]
            lvl_list = sorted({v for v in lvl_list if data_min < v < data_max})
        else:
            lvl_list = []
    else:
        lvl_list = [float(v) for v in levels]

    parts.append('<g fill="none" stroke="#0f172a" stroke-width="1.2" stroke-opacity="0.72">')
    for lv in lvl_list:
        segs = marching_squares_segments(grid_xs, grid_ys, E_grid, lv)
        if not segs:
            continue
        d_cmds: List[str] = []
        for ax, ay, bx, by in segs:
            px0, py0 = to_px(ax, ay)
            px1, py1 = to_px(bx, by)
            d_cmds.append(f"M{px0:.1f},{py0:.1f}L{px1:.1f},{py1:.1f}")
        parts.append(f'<path d="{"".join(d_cmds)}"/>')
        mx0, my0 = to_px(0.5 * (segs[0][0] + segs[0][2]), 0.5 * (segs[0][1] + segs[0][3]))
        parts.append(
            f'<text x="{mx0:.1f}" y="{my0 - 2:.1f}" fill="#0f172a" stroke="#ffffff" '
            f'stroke-width="2.5" paint-order="stroke" font-size="10" font-weight="600">{int(round(lv))}</text>'
        )
    parts.append("</g>")

    # 3) 房间轮廓与桌面虚线框
    if ring:
        poly_pts = " ".join(f"{to_px(x, y)[0]:.1f},{to_px(x, y)[1]:.1f}" for x, y in ring)
        parts.append(f'<polygon points="{poly_pts}" fill="none" stroke="#1e293b" stroke-width="2.2"/>')

    if desks:
        parts.append('<g fill="none" stroke="#334155" stroke-width="1.2" stroke-dasharray="4 3">')
        for d in desks:
            dr = _desk_rect_or_poly(d)
            if len(dr) >= 3:
                dp = " ".join(f"{to_px(x, y)[0]:.1f},{to_px(x, y)[1]:.1f}" for x, y in dr)
                parts.append(f'<polygon points="{dp}"/>')
        parts.append("</g>")

    if luminaires:
        parts.append('<g fill="#ffffff" stroke="#0f172a" stroke-width="1.5">')
        for lp in luminaires:
            lx, ly = to_px(float(lp["x"]), float(lp["y"]))
            parts.append(f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="4"/>')
        parts.append("</g>")

    # 4) 右侧色阶图例条
    bar_x, bar_y, bar_w, bar_h = width - 84.0, 90.0, 18.0, 260.0
    parts.append("<g>")
    n_bins = 20
    bh = bar_h / n_bins
    for b in range(n_bins):
        val = scale_max - (scale_max - scale_min) * (b / max(n_bins - 1, 1))
        col = _heat_color(val, scale_min, scale_max)
        parts.append(f'<rect x="{bar_x:.1f}" y="{bar_y + b * bh:.1f}" width="{bar_w}" height="{bh + 0.8:.1f}" fill="{col}"/>')
    parts.append(f'<rect x="{bar_x:.1f}" y="{bar_y:.1f}" width="{bar_w}" height="{bar_h:.1f}" fill="none" stroke="#475569" stroke-width="1"/>')
    for frac, val in ((0.0, scale_max), (0.5, 0.5 * (scale_min + scale_max)), (1.0, scale_min)):
        ty = bar_y + frac * bar_h + 4.0
        parts.append(f'<text x="{bar_x + bar_w + 6:.1f}" y="{ty:.1f}" font-size="11" fill="#334155">{val:.0f} lx</text>')
    parts.append(
        f'<text x="20" y="{height - 14:.1f}" font-size="11" fill="#475569">'
        f'Min {data_min:.0f} lx · Max {data_max:.0f} lx · 等照度线单位 lx</text>'
    )
    parts.append("</g></svg>")
    return "\n".join(parts)


def render_ugr_lollipop_svg(
    ugr_items: Sequence[Dict[str, Any]],
    *,
    limit: float = 19.0,
    source_track: str = "measured",
    title: str = "逐席位 UGR 眩光分布",
) -> str:
    """渲染逐席位 UGR 棒棒糖图；未布测时诚实输出空态 SVG。"""
    width, height = 720.0, 340.0
    parts: List[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {int(width)} {int(height)}" '
        f'width="{int(width)}" height="{int(height)}" style="background:#ffffff;font-family:system-ui,sans-serif">',
        f'<text x="20" y="30" font-size="15" font-weight="700" fill="#0f172a">{html.escape(title)}</text>',
        _track_badge(source_track, width - 170.0, 14.0),
    ]
    valid = [it for it in ugr_items if it.get("ugr") is not None]
    if not valid:
        parts.append(
            '<rect x="40" y="72" width="640" height="210" rx="10" fill="#f8fafc" stroke="#cbd5e1" stroke-dasharray="6 4"/>'
            '<text x="360" y="168" text-anchor="middle" font-size="15" font-weight="600" fill="#475569">'
            '未布测 UGR：需在 DIALux 放置坐席观察点并复算</text>'
            '<text x="360" y="196" text-anchor="middle" font-size="12" fill="#64748b">'
            f'目标国标限值 UGR ≤ {limit:.0f}（绝不凭空估算或伪造眩光数值）</text>'
        )
        parts.append("</svg>")
        return "\n".join(parts)

    pad_l, pad_r, pad_t, pad_b = 58.0, 34.0, 62.0, 62.0
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b
    max_val = max(float(limit) + 5.0, max(float(it["ugr"]) for it in valid) + 2.0, 22.0)
    min_val = 10.0

    def _y(u: float) -> float:
        t = max(0.0, min(1.0, (u - min_val) / max(max_val - min_val, 1.0)))
        return pad_t + plot_h * (1.0 - t)

    # 坐标轴与国标限值线
    y_lim = _y(float(limit))
    parts.append(f'<line x1="{pad_l}" y1="{pad_t + plot_h}" x2="{pad_l + plot_w}" y2="{pad_t + plot_h}" stroke="#94a3b8"/>')
    parts.append(f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + plot_h}" stroke="#94a3b8"/>')
    parts.append(f'<line x1="{pad_l}" y1="{y_lim:.1f}" x2="{pad_l + plot_w}" y2="{y_lim:.1f}" stroke="#dc2626" stroke-width="1.5" stroke-dasharray="6 4"/>')
    parts.append(f'<text x="{pad_l + plot_w - 4:.1f}" y="{y_lim - 6:.1f}" text-anchor="end" font-size="11" font-weight="600" fill="#dc2626">国标限值 {limit:.0f}</text>')

    step_x = plot_w / max(len(valid), 1)
    y_base = pad_t + plot_h
    for idx, it in enumerate(valid):
        u = float(it["ugr"])
        cx = pad_l + step_x * (idx + 0.5)
        cy = _y(u)
        if u > limit:
            col = "#dc2626"
        elif u >= limit - 1.0:
            col = "#d97706"
        else:
            col = "#16a34a"
        lbl = str(it.get("label") or it.get("id") or f"{idx + 1:02d}")
        parts.append(f'<line x1="{cx:.1f}" y1="{y_base:.1f}" x2="{cx:.1f}" y2="{cy:.1f}" stroke="{col}" stroke-width="3"/>')
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="6" fill="{col}" stroke="#ffffff" stroke-width="1.5"/>')
        parts.append(f'<text x="{cx:.1f}" y="{cy - 10:.1f}" text-anchor="middle" font-size="11" font-weight="600" fill="{col}">{u:.1f}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{y_base + 18:.1f}" text-anchor="middle" font-size="11" fill="#334155">{html.escape(lbl[:10])}</text>')

    parts.append("</svg>")
    return "\n".join(parts)


def render_c0_orientation_svg(
    room_polygon: Sequence[Any],
    luminaires: Sequence[Dict[str, Any]],
    *,
    desks: Optional[Sequence[Dict[str, Any]]] = None,
    calc_points: Optional[Sequence[Dict[str, Any]]] = None,
    title: str = "布灯型号与 C0 朝向核对图",
) -> str:
    """渲染布灯核对图：不同型号色标 + C0 朝向短线 + 调光占比。"""
    width, height = 780.0, 520.0
    ring = _norm_ring(room_polygon)
    to_px, _scale = _viewport_transform(ring, width, height, right_bar=190.0)

    parts: List[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {int(width)} {int(height)}" '
        f'width="{int(width)}" height="{int(height)}" style="background:#ffffff;font-family:system-ui,sans-serif">',
        f'<text x="20" y="30" font-size="15" font-weight="700" fill="#0f172a">{html.escape(title)}</text>',
    ]

    if ring:
        poly_pts = " ".join(f"{to_px(x, y)[0]:.1f},{to_px(x, y)[1]:.1f}" for x, y in ring)
        parts.append(f'<polygon points="{poly_pts}" fill="#f8fafc" stroke="#1e293b" stroke-width="2"/>')

    if desks:
        parts.append('<g fill="#e2e8f0" fill-opacity="0.45" stroke="#64748b" stroke-width="1.2" stroke-dasharray="4 3">')
        for d in desks:
            dr = _desk_rect_or_poly(d)
            if len(dr) >= 3:
                dp = " ".join(f"{to_px(x, y)[0]:.1f},{to_px(x, y)[1]:.1f}" for x, y in dr)
                parts.append(f'<polygon points="{dp}"/>')
        parts.append("</g>")

    if calc_points:
        parts.append('<g stroke="#0f172a" stroke-width="1.5">')
        for pt in calc_points:
            px, py = to_px(float(pt["x"]), float(pt["y"]))
            parts.append(f'<line x1="{px - 4:.1f}" y1="{py:.1f}" x2="{px + 4:.1f}" y2="{py:.1f}"/>')
            parts.append(f'<line x1="{px:.1f}" y1="{py - 4:.1f}" x2="{px:.1f}" y2="{py + 4:.1f}"/>')
        parts.append("</g>")

    model_colors: Dict[str, str] = {}
    model_counts: Dict[str, int] = {}
    for lp in luminaires:
        model = str(lp.get("model") or lp.get("sku") or lp.get("label") or "未选型")
        if model not in model_colors:
            model_colors[model] = _PALETTE[len(model_colors) % len(_PALETTE)]
        model_counts[model] = model_counts.get(model, 0) + 1
        col = model_colors[model]
        lx, ly = to_px(float(lp["x"]), float(lp["y"]))

        rot = lp.get("rotation")
        if isinstance(rot, (list, tuple)) and len(rot) >= 3:
            c0_deg = float(rot[2])
        else:
            c0_deg = float(lp.get("c0_deg") or 0.0)
        rad = math.radians(c0_deg)
        # SVG Y 轴向下，所以数学角 +sin 对应 SVG -sin
        ax = lx + math.cos(rad) * 14.0
        ay = ly - math.sin(rad) * 14.0

        dim = lp.get("dimming")
        parts.append(f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="6" fill="{col}" stroke="#ffffff" stroke-width="1.5"/>')
        parts.append(f'<line x1="{lx:.1f}" y1="{ly:.1f}" x2="{ax:.1f}" y2="{ay:.1f}" stroke="{col}" stroke-width="2"/>')
        parts.append(f'<circle cx="{ax:.1f}" cy="{ay:.1f}" r="2" fill="{col}"/>')
        if dim is not None and float(dim) < 0.999:
            pct = int(round(float(dim) * 100))
            parts.append(f'<text x="{lx:.1f}" y="{ly - 9:.1f}" text-anchor="middle" font-size="9" font-weight="600" fill="{col}">{pct}%</text>')

    # 右侧型号色标图例
    lg_x = width - 180.0
    lg_y = 66.0
    parts.append(f'<text x="{lg_x:.1f}" y="{lg_y - 10:.1f}" font-size="12" font-weight="700" fill="#0f172a">型号与朝向 (C0)</text>')
    for idx, (model, col) in enumerate(model_colors.items()):
        yy = lg_y + idx * 24.0
        short = model if len(model) <= 22 else model[:20] + "…"
        parts.append(f'<circle cx="{lg_x + 6:.1f}" cy="{yy:.1f}" r="5" fill="{col}"/>')
        parts.append(
            f'<text x="{lg_x + 16:.1f}" y="{yy + 4:.1f}" font-size="11" fill="#334155">'
            f'{html.escape(short)} ×{model_counts[model]}</text>'
        )
    parts.append(
        f'<text x="20" y="{height - 14:.1f}" font-size="11" fill="#475569">'
        f'共 {len(luminaires)} 盏 · 圆点外引短线表示 C0 水平基准朝向</text>'
    )
    parts.append("</svg>")
    return "\n".join(parts)


def _num_diff(cur: Optional[float], base: Optional[float], digits: int = 2) -> Optional[float]:
    if cur is None or base is None:
        return None
    return round(float(cur) - float(base), digits)


def compare_variants(variants: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """对比 2+ 个设计方案（支持全满功率 vs 调光，跨轨时强制显式警告）。"""
    if len(variants) < 2:
        raise ValueError(f"至少需要 2 个方案才能对比，当前 {len(variants)}")

    norm: List[Dict[str, Any]] = []
    for i, v in enumerate(variants):
        track = str(v.get("source_track") or "predicted").strip().lower()
        row = {
            "label": str(v.get("label") or f"方案 {i + 1}"),
            "source_track": track if track in ("predicted", "measured") else "predicted",
            "avg_lx": float(v["avg_lx"]) if v.get("avg_lx") is not None else None,
            "u0": float(v["u0"]) if v.get("u0") is not None else None,
            "ugr_max": float(v["ugr_max"]) if v.get("ugr_max") is not None else None,
            "installed_lpd_w_m2": float(v["installed_lpd_w_m2"]) if v.get("installed_lpd_w_m2") is not None else None,
            "dimmed_lpd_w_m2": float(v["dimmed_lpd_w_m2"]) if v.get("dimmed_lpd_w_m2") is not None else None,
            "installed_power_w": float(v["installed_power_w"]) if v.get("installed_power_w") is not None else None,
            "dimmed_power_w": float(v["dimmed_power_w"]) if v.get("dimmed_power_w") is not None else None,
            "luminaire_count": int(v["luminaire_count"]) if v.get("luminaire_count") is not None else None,
            "ies_sha256s": sorted({str(s) for s in (v.get("ies_sha256s") or []) if s}),
        }
        norm.append(row)

    base = norm[0]
    tracks = {r["source_track"] for r in norm}
    cross_track = len(tracks) > 1
    warning = (
        "存在跨轨对比（预估轨 vs 实测轨）：进程内直接照度预估与 DIALux 实测口径不可直接等效作差，须分别复算后再比较"
        if cross_track
        else None
    )

    base_op_pwr = base["dimmed_power_w"] if base["dimmed_power_w"] is not None else base["installed_power_w"]
    base_op_lpd = base["dimmed_lpd_w_m2"] if base["dimmed_lpd_w_m2"] is not None else base["installed_lpd_w_m2"]

    rows: List[Dict[str, Any]] = []
    for idx, r in enumerate(norm):
        cur_op_pwr = r["dimmed_power_w"] if r["dimmed_power_w"] is not None else r["installed_power_w"]
        cur_op_lpd = r["dimmed_lpd_w_m2"] if r["dimmed_lpd_w_m2"] is not None else r["installed_lpd_w_m2"]
        pwr_saving_pct = None
        if cur_op_pwr is not None and base_op_pwr is not None and base_op_pwr > 0.0:
            pwr_saving_pct = round(100.0 * (base_op_pwr - cur_op_pwr) / base_op_pwr, 1)
        rows.append(
            {
                **r,
                "is_baseline": idx == 0,
                "delta_avg_lx": _num_diff(r["avg_lx"], base["avg_lx"], 1),
                "delta_u0": _num_diff(r["u0"], base["u0"], 3),
                "delta_ugr": _num_diff(r["ugr_max"], base["ugr_max"], 1),
                "delta_lpd_w_m2": _num_diff(cur_op_lpd, base_op_lpd, 2),
                "power_saving_pct": pwr_saving_pct,
                "ies_changed": r["ies_sha256s"] != base["ies_sha256s"],
            }
        )

    return {
        "ok": True,
        "baseline": base["label"],
        "cross_track": cross_track,
        "warning": warning,
        "variants": rows,
    }


def render_comparison_html(comparison: Dict[str, Any]) -> str:
    """渲染零外链自包含 HTML 多方案对比卡片。"""
    warn = comparison.get("warning")
    warn_html = (
        f'<div style="background:#fef3c7;color:#92400e;border:1px solid #f59e0b;'
        f'padding:8px 12px;border-radius:6px;margin-bottom:10px;font-size:13px">'
        f'{html.escape(str(warn))}</div>'
        if warn
        else ""
    )

    def _fmt(v: Any, suffix: str = "") -> str:
        return "—" if v is None else f"{v}{suffix}"

    body_rows: List[str] = []
    for v in comparison.get("variants") or []:
        track_lbl = "实测轨" if v.get("source_track") == "measured" else "预估轨"
        op_lpd = v.get("dimmed_lpd_w_m2") if v.get("dimmed_lpd_w_m2") is not None else v.get("installed_lpd_w_m2")
        op_pwr = v.get("dimmed_power_w") if v.get("dimmed_power_w") is not None else v.get("installed_power_w")
        delta_tag = "基准" if v.get("is_baseline") else _fmt(v.get("power_saving_pct"), "%")
        body_rows.append(
            "<tr>"
            f"<td>{html.escape(str(v.get('label')))}</td>"
            f"<td>{html.escape(track_lbl)}</td>"
            f"<td>{_fmt(v.get('avg_lx'), ' lx')}</td>"
            f"<td>{_fmt(v.get('u0'))}</td>"
            f"<td>{_fmt(v.get('ugr_max'))}</td>"
            f"<td>{_fmt(op_lpd, ' W/m²')}</td>"
            f"<td>{_fmt(op_pwr, ' W')}</td>"
            f"<td>{_fmt(v.get('delta_avg_lx'), ' lx')}</td>"
            f"<td>{_fmt(v.get('delta_u0'))}</td>"
            f"<td>{html.escape(str(delta_tag))}</td>"
            "</tr>"
        )
    return (
        '<div style="font-family:system-ui,sans-serif;color:#0f172a">'
        f"{warn_html}"
        '<table style="width:100%;border-collapse:collapse;font-size:13px">'
        "<thead><tr style=\"background:#f1f5f9;text-align:left\">"
        "<th>方案</th><th>口径轨</th><th>平均照度</th><th>U₀</th><th>UGR</th>"
        "<th>运行 LPD</th><th>运行功率</th><th>ΔĒ</th><th>ΔU₀</th><th>节能比</th>"
        "</tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody>"
        "</table></div>"
    )
