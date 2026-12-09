# -*- coding: utf-8 -*-
"""生成 README 首屏配图：光枢五段链。

跑：`python docs/make_diagrams.py`
依赖：matplotlib（中文用系统 Microsoft YaHei）

图里的数字来自 `示例_小会议室` 的真实运行（房间 5 点 / 48.0 m² / 12 灯位 / 7/7 检查），
不是示意值。改流程就改这里，重跑一遍，图和代码不会漂移。

配套的核对图 `docs/overlay.png` 不由本脚本生成——它由 optiflow-app 的
`standalone/tools/overlay_png.py` 从真实 IR 渲染（同一份几何，不是手画的）。
"""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

DOCS = Path(__file__).resolve().parent

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False

INK = "#0F172A"
SUB = "#475569"
ACCENT = "#C2410C"
ACCENT_BG = "#FFF7ED"
LINE = "#E2E8F0"
CARD = "#FFFFFF"


def canvas(w, h):
    fig = plt.figure(figsize=(w, h), dpi=200)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, w)
    ax.set_ylim(0, h)
    ax.axis("off")
    ax.add_patch(plt.Rectangle((0, 0), w, h, color="#FFFFFF", zorder=0))
    return fig, ax


def box(ax, x, y, w, h, fc=CARD, ec=LINE, lw=1.2, r=0.10, z=2):
    ax.add_patch(FancyBboxPatch((x, y), w, h,
                                boxstyle="round,pad=0,rounding_size=%s" % r,
                                facecolor=fc, edgecolor=ec, linewidth=lw, zorder=z))


def txt(ax, x, y, s, size=10, color=INK, weight="normal", ha="left", va="center"):
    ax.text(x, y, s, fontsize=size, color=color, fontweight=weight,
            ha=ha, va=va, zorder=5)


def arrow(ax, x1, y1, x2, y2, color="#94A3B8", lw=1.4):
    ax.add_patch(FancyArrowPatch((x1, y1), (x2, y2), arrowstyle="-|>",
                                 mutation_scale=13, color=color, linewidth=lw,
                                 shrinkA=0, shrinkB=0, zorder=3))


def pipeline():
    W, H = 11.6, 4.5
    fig, ax = canvas(W, H)
    txt(ax, 0.45, 4.05, "光枢 · 五段链", 17, INK, "bold")
    txt(ax, 0.45, 3.72, "一张 DXF 进去，一份带判定的照度报告出来", 10.5, SUB)

    stages = [
        ("①  识别", "布局图 .dxf → IR", ["房间 5 点 / 48.0 m²", "灯位 12 · 家具 9"]),
        ("②  校验", "六项完整性 + 核对图", ["7 / 7 通过", "轮廓压在图纸线条上"]),
        ("③  生成输入", "STF + 家具 .3ds", ["房间 + 灯位写进 STF", "落位计划按坐标"]),
        ("④  计算", "DIALux 真机跑", ["UIA 驱动六步", "单跑 16.5 秒"]),
        ("⑤  出报告", "报表 PDF → 结果包", ["七块 Markdown", "每项带标准号"]),
    ]
    n = len(stages)
    bw, gap = 1.95, 0.28
    total = n * bw + (n - 1) * gap
    x0 = (W - total) / 2
    y, bh = 1.28, 2.05

    for i, (name, sub, facts) in enumerate(stages):
        x = x0 + i * (bw + gap)
        box(ax, x, y, bw, bh)
        box(ax, x, y + bh - 0.34, bw, 0.34, fc=ACCENT_BG, ec=LINE, r=0.10, z=3)
        txt(ax, x + 0.14, y + bh - 0.17, name, 10.5, ACCENT, "bold")
        txt(ax, x + 0.14, y + bh - 0.60, sub, 9.2, INK, "bold")
        yy = y + bh - 0.92
        for f in facts:
            txt(ax, x + 0.14, yy, "· " + f, 8.4, SUB)
            yy -= 0.30
        if i < n - 1:
            arrow(ax, x + bw + 0.03, y + bh / 2, x + bw + gap - 0.03, y + bh / 2, ACCENT)

    box(ax, 0.45, 0.35, W - 0.9, 0.62, fc="#F8FAFC", ec=LINE, r=0.08)
    txt(ax, 0.68, 0.66, "实测（8×6 m · 12 盏 Opple 3500 lm / 30 W）", 9, SUB)
    txt(ax, 4.55, 0.66, "Ē = 516 lx", 13, INK, "bold")
    txt(ax, 6.35, 0.66, "$\\mathrm{U_0}$ = 0.52", 13, INK, "bold")
    txt(ax, 8.15, 0.66, "LPD = 7.5 W/m²", 13, INK, "bold")

    fig.savefig(DOCS / "pipeline.png", facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    pipeline()
    print("wrote docs/pipeline.png")
