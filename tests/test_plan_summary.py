"""图纸摘要（`optiflow.plan_summary`）：四数不漂移、七项检查逐条给结论、坏图纸报错带上下文。

刀B（2026-10-19）后：`summarize_ir` 是 IR→摘要的唯一口径入口（壳侧 core.summarize 薄壳转调），
并集后检查项 = 平台六项 ＋ Windows 独有的「房间轮廓点 ≥ 3」（已拍板）；三块补进来的语义
（家具双口径 / bbox 与净高 / 单主房）各有一条断言。

口径三条（对齐壳侧的既有约定）：
- 灯位只报 `join_luminaires` **之后**的数；
- 家具伪房间（`家具_` 前缀）必须剔除，否则房间数/顶点/灯位全错；
- 挂高缺失是**设计态**（生成 DIALux 输入时以净高兜底），不进 HALT、不进真问题。
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

from optiflow.plan_summary import evaluation_mode, summarize_plan

FIX = Path(__file__).resolve().parent / "fixtures"
ROOM = FIX / "sample_room.dxf"
LUM = FIX / "sample_lighting.dxf"
CFG = FIX / "sample_parse_config.json"


def test_four_numbers_stable():
    r = summarize_plan(str(ROOM), str(LUM), str(CFG), 4.0)
    assert r["room_count"] == 1
    assert r["vertices_total"] == 17
    assert r["area_total_m2"] == 116.03
    assert r["luminaires_total"] == 28


def test_luminaires_split_by_kind_and_shape():
    r = summarize_plan(str(ROOM), str(LUM), str(CFG), 4.0)
    assert r["luminaires_by_kind"] == {"point": 16, "linear": 12}
    assert r["luminaires_by_shape"] == {"circle": 16, "rect": 12}


def test_union_seven_checks_each_gives_verdict():
    r = summarize_plan(str(ROOM), str(LUM), str(CFG), 4.0)
    assert len(r["checks"]) == 7                      # 并集：六项 ＋ 轮廓点≥3
    assert r["checks_passed"] == 7
    assert all(c["passed"] and c["detail"] for c in r["checks"])
    assert any(c["name"] == "房间轮廓点 ≥ 3" for c in r["checks"])


def test_without_luminaire_dxf_zero_and_lum_check_fails():
    r = summarize_plan(str(ROOM), None, str(CFG), 4.0)
    assert r["luminaires_total"] == 0
    assert r["checks_passed"] == 6
    lum = next(c for c in r["checks"] if c["name"] == "识别到灯位")
    assert lum["passed"] is False
    assert "未提供灯具图" in lum["detail"]


def test_mount_pending_counts_as_design_state_not_error():
    r = summarize_plan(str(ROOM), str(LUM), str(CFG), 4.0)
    assert r["validation"]["mount_pending_count"] > 0
    assert all(v.get("code") != "LUM_MOUNT_Z_UNSET" for v in r["validation"]["real"])
    assert r["validation"]["HALT"] == []
    assert any("待下游回填挂载高度" in n for n in r["notes"] if n)


def test_broken_dxf_raises_with_context():
    bad = FIX / "sample_parse_config.json"  # 拿 JSON 当 DXF 喂进去：格式必然不对
    with pytest.raises(Exception):
        summarize_plan(str(bad), None, str(CFG), 4.0)


def test_cli_prints_json_and_exits_zero():
    out = subprocess.run(
        [sys.executable, "-m", "optiflow.plan_summary", "--dxf", str(ROOM), "--config", str(CFG)],
        capture_output=True, text=True,
    )
    assert out.returncode == 0, out.stderr[-400:]
    data = json.loads(out.stdout.strip().splitlines()[-1])
    assert data["ok"] is True
    assert data["room_count"] == 1
    assert data["checks_passed"] == 6  # 没给灯具图 → 「识别到灯位」不通过（七项里挂 1 项）


def test_cli_reports_failure_with_nonzero_exit():
    out = subprocess.run(
        [sys.executable, "-m", "optiflow.plan_summary", "--dxf", str(CFG), "--config", str(CFG)],
        capture_output=True, text=True,
    )
    assert out.returncode != 0
    data = json.loads(out.stdout.strip().splitlines()[-1])
    assert data["ok"] is False
    assert "常见原因" in data["error"]


# ── 刀B 新增：三块语义 ＋ IR 纯入口（实测值 2026-10-19，fixture 实跑钉死）────────

def test_furniture_double_caliber_excluded_linearc():
    """① 家具双口径：候选 / 采用 / 排除，与家具候选数同源。

    2026-12-08 改口径：EXCLUDED_LINEARC 是按 208 手工标的名单，只对 208 生效
    （按主房间 bbox 限图，见 `_scoped_excludes`）。本 fixture 的房间是 9.57×12.971，
    不是 208——所以排除名单**不得**生效（旧行为错误地排了 7 件）。
    """
    r = summarize_plan(str(ROOM), str(LUM), str(CFG), 4.0)
    f = r["furniture"]
    # 2026-12-08 解析器同步（真相源 B3 面 pass + 退化环进 _meta.degenerate_rings）：
    # 0.00 m² 的 LINEARC_035_E8_4009 不再冒充家具 → 候选 26→25。
    assert f["count"] == r["furniture_candidates"] == 25
    assert f["excluded"] == 0           # 不是 208：名单不套
    assert f["adopted"] == 25
    assert f["excluded_ids"] == []
    assert len(f["names"]) == 25


def test_room_bbox_and_main_room_blocks():
    """② 每房 bbox/净高 ③ 单主房块（含主房口径的灯位三数）。"""
    r = summarize_plan(str(ROOM), str(LUM), str(CFG), 4.0)
    room = r["rooms"][0]
    assert room["bbox_m"] == [9.57, 12.971]
    assert "ceiling_h_m" in room
    m = r["main_room"]
    assert m["name"] == "WALLRING_000_E18_2D1F"
    assert m["points"] == 17 and m["area_m2"] == 116.035
    assert m["bbox_m"] == [9.57, 12.971]
    assert m["luminaires"] == {"total": 28, "linear": 12, "point": 16}
    # 净高口径：灯位 z=0 视为未赋值 → 回落 space.ceil_h（本组 fixture 配置 default_ceil_h=2.8）
    assert m["ceiling_h_m"] == 2.8
    assert room["ceiling_h_m"] == 2.8


def test_summarize_ir_is_pure_entry_and_agrees_with_plan():
    """IR 纯入口：不读文件、不跑校验（viols=[]）也能出摘要，关键块与计划入口逐字一致。"""
    from optiflow.adapters.dialux.dxf import ParseConfig, parse_dxf
    from optiflow.plan_summary import summarize_ir

    cfg = ParseConfig.from_json(str(CFG))
    ir = parse_dxf(str(ROOM), cfg)
    pure = summarize_ir(ir, viols=[])
    planned = summarize_plan(str(ROOM), str(LUM), str(CFG), 4.0)
    # 挂灯前后灯位数不同（纯入口没跑 join），房间/家具/主房口径必须同源
    assert pure["furniture"] == planned["furniture"]
    assert pure["rooms"] == planned["rooms"]
    # 主房选择：先排除家具伪空间（name 前缀「家具_」/ id 前缀 INSERT_、furniture_），
    # 再按面积最大挑。2026-10-28 变更（原口径为「全部 space 里顶点最多」，会把 22 点的
    # 家具伪空间 LINEARC_022 当主房；半圆两室一厅实测主房被选成 6.24 m² 的半圆房，
    # 界面看着像另一间房丢了）。挂灯前后现在同口径，都指向真房。
    assert pure["main_room"]["points"] == 17
    assert pure["main_room"]["name"] == "WALLRING_000_E18_2D1F"
    # 挂灯后的主房必须是真房间（与计划入口同口径）
    assert planned["main_room"]["name"] == "WALLRING_000_E18_2D1F"
    assert pure["validation"] == {"counts": {}, "HALT": [], "real": [],
                                  "mount_pending_count": 0, "furniture_noise_count": 0}
    assert {c["name"] for c in pure["checks"]} == {c["name"] for c in planned["checks"]}




# ── 走点还是走面：识别口径（2026-12-08 用户拍定；纯函数，**暂无人调用**）─────────
# 三种结论：surface / point / **ask**（判不了就问人，是用户要的容错，不是失败）。
# 判据三条：形状规整（面积/凸包 ≥ 0.95）**且** 可建面（面积/外框 ≥ 0.90，因为计算面只能按
# 外接矩形建）**且** 大（≥ 3.0 m²，两侧各 50% 是模糊带）；`purpose` 是给未来的模型 API 留的
# 缝，认得就压过几何，不认得就问、不落回几何。
# 2026-12-08 再拍：**用途识别与房间识别都是拓展**，缺省路径不许依赖它们；圆桌这类「规整但
# 建不成面」的一律**问人**（「圆桌如果是会议桌，问我」），既不许默默判点，也不许默默盖矩形。
# 全部按**行为**断言（哪一面、理由说不说形状/用途、问句带不带编号），不钉常量本身。

def _rect(w, h):
    return [(0.0, 0.0), (w, 0.0), (w, h), (0.0, h)]


def _l_shape(width, height, arm):
    """直角 L：外框 width×height，臂宽 arm（缺的那块＝(width-arm)×(height-arm)）。"""
    return [(0.0, 0.0), (width, 0.0), (width, arm),
            (arm, arm), (arm, height), (0.0, height)]


def _ngon_circle(area, n=16):
    """正 n 边「圆桌」：面积 ≈ area。凸包就是它自己（外框比却只有 π/4 上下）。"""
    r = math.sqrt(area / math.pi)
    return [(r * math.cos(2 * math.pi * i / n), r * math.sin(2 * math.pi * i / n))
            for i in range(n)]


def _rounded_rect(w, h, r=0.3, per_corner=6):
    """圆角矩形：四段弧各采 per_corner 个点（弧上的点都在凸包上）。"""
    pts = []
    for cx, cy, a0, a1 in ((w - r, r, -90, 0), (w - r, h - r, 0, 90),
                           (r, h - r, 90, 180), (r, r, 180, 270)):
        for i in range(per_corner + 1):
            a = math.radians(a0 + (a1 - a0) * i / per_corner)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def test_evaluation_mode_large_regular_blocks_are_surfaces():
    """12.19 与 5.32 m² 的矩形（208 上那两张大会桌）、圆角矩形 → 计算面。"""
    big = evaluation_mode({"polygon": _rect(3.7, 3.2946)})            # ≈12.19 m²
    mid = evaluation_mode({"polygon": _rect(2.66, 2.0)})              # =5.32 m²
    rounded = evaluation_mode({"polygon": _rounded_rect(3.7, 3.2946)})
    for got in (big, mid, rounded):
        assert got["mode"] == "surface"
        assert got["purpose_confirmed"] is False        # 几何判的，不是人/模型说的
        assert "Ē" in got["reason"] and "U₀" in got["reason"]
    assert "12.19" in big["reason"]
    assert "5.32" in mid["reason"]


def test_evaluation_mode_round_table_asks_because_a_face_must_be_a_rectangle():
    """16 边形圆桌 ≈7 m²：形状规整（凸包 100%），但**建不成面**——计算面只能按外接矩形建
    （多边形顶点只读，2026-12-07 实测），一个圆的外接矩形会多盖约 23% 的空气，算出来的 Ē/U₀
    不是这张桌的。

    2026-12-08 用户拍定：「圆桌如果是会议桌，问我」。所以这里**不再默默判点**——圆桌恰恰最
    可能是讨论桌，替它决定「不看均匀度」等于把用户最在意的那类桌子判掉；也不替它盖矩形。
    问句要说清多盖多少空气，两个选项要能直接选。
    """
    got = evaluation_mode({"name": "LINEARC_020", "polygon": _ngon_circle(7.0)})
    assert got["mode"] == "ask"
    assert got["purpose_confirmed"] is False             # 还没问，怎么知道用途
    assert "LINEARC_020" in got["question"] and "开会/讨论" in got["question"]
    assert "占外框 77%" in got["question"] and "多盖约 23%" in got["question"]
    assert len(got["options"]) == 2
    assert "外接矩形" in got["options"][0] and "U₀" in got["options"][0]
    assert "计算点" in got["options"][1]
    assert "外形不是矩形" in got["reason"]
    assert "不规整" not in got["reason"]           # 规整但不可建，两件事


def test_evaluation_mode_triangle_asks_by_buildability():
    """三角桌 5.2 m²：凸包就是它自己（100%），外框只有 50% → 建面会盖一半空气 → 问人。
    与圆桌同一条路：不默默判点、也不默默按矩形建。"""
    got = evaluation_mode({"polygon": [(0.0, 0.0), (4.0, 0.0), (0.0, 2.6)]})
    assert got["mode"] == "ask"
    assert "占外框 50%" in got["question"]
    assert "多盖约 50%" in got["question"]


def test_evaluation_mode_small_round_table_is_still_point():
    """只有 1.5 m² 的小圆几：建不成面是真，可它小到连大小那一关都过不去——问「是不是会议桌」
    只是噪音，直接判点。这是「问人」的边界，别让每个圆凳都弹一个对话框。"""
    got = evaluation_mode({"polygon": _ngon_circle(1.5)})
    assert got["mode"] == "point"
    assert "不到模糊带下沿" in got["reason"]


def test_evaluation_mode_small_regular_block_is_point():
    """规整但不够大（1.35 m²）→ 计算点，理由怪大小、不怪形状。"""
    got = evaluation_mode({"polygon": _rect(1.5, 0.9)})
    assert got["mode"] == "point"
    assert "形状规整" in got["reason"] and "1.35" in got["reason"]
    assert "Ē" not in got["reason"]


def test_evaluation_mode_l_module_is_point():
    """208 上那个 1.39 m² 的 L 形模块：占凸包 93%、面积只有 1.39 m² → 计算点。"""
    got = evaluation_mode({"polygon": _l_shape(1.6, 1.0, 0.7523)})
    assert got["mode"] == "point"
    assert "1.39" in got["reason"]
    assert "只报 E" in got["reason"]
    assert "模糊带下沿" in got["reason"]                  # 小到带外，大小自己就能定


def test_evaluation_mode_irregular_l_block_is_point_blaming_shape():
    """挖掉一半的 L（8.25 m²，占凸包 82%）够大也不给计算面：理由要怪形状，不怪大小。"""
    got = evaluation_mode({"polygon": _l_shape(4.0, 3.0, 1.5)})
    assert got["mode"] == "point"
    assert "够大" in got["reason"]
    assert "形状不规整" in got["reason"] and "凸包" in got["reason"]
    assert "小于" not in got["reason"]


def test_evaluation_mode_shallow_notch_is_still_a_surface():
    """大桌挖个 0.9×0.5 的走线口（6.40 → 5.95 m²，占凸包 96%）仍算整桌：凸包比只挡深缺口。"""
    got = evaluation_mode({"polygon": [(0.0, 0.0), (3.2, 0.0), (3.2, 1.5),
                                       (2.3, 1.5), (2.3, 2.0), (0.0, 2.0)]})
    assert got["mode"] == "surface"
    assert "占凸包 96%" in got["reason"]


def test_evaluation_mode_borderline_shape_asks():
    """凸包比卡在 0.90～0.95（10.56 m²，94%）：判不了，问人。"""
    got = evaluation_mode({"polygon": _l_shape(4.0, 3.0, 2.2)})
    assert got["mode"] == "ask"
    assert "凸包 94%" in got["reason"]
    assert "question" in got and "options" in got


def test_evaluation_mode_ambiguous_size_asks_with_item_name():
    """3.00 m² 的规整桌子落在模糊带里 → 问人，问句要点出是哪一件。"""
    got = evaluation_mode({"name": "LINEARC_007", "polygon": _rect(2.0, 1.5)})
    assert got["mode"] == "ask"
    assert "LINEARC_007" in got["question"]
    assert len(got["options"]) == 2
    assert "模糊带" in got["reason"]
    assert got["purpose_confirmed"] is False


def test_evaluation_mode_purpose_decides_uniformity_but_not_buildability():
    """用途能定「要不要均匀度」，定不了「能不能建面」：认得开会 ≠ 能盖一块矩形上去。"""
    meeting = evaluation_mode({"polygon": _rect(1.0, 0.8), "purpose": "meeting"})
    assert meeting["mode"] == "surface" and meeting["purpose_confirmed"] is True
    assert "用途" in meeting["reason"] and "不是从几何推的" in meeting["reason"]

    # 会议桌 + L 形（占外框 87%）：要均匀度是真的，建不出贴合的面也是真的 → 问人
    l_table = evaluation_mode({"name": "LINEARC_007",
                               "polygon": _l_shape(1.6, 1.0, 0.7523), "purpose": "会议桌"})
    assert l_table["mode"] == "ask" and l_table["purpose_confirmed"] is True
    assert "LINEARC_007" in l_table["question"]      # 问句要能对上图纸里的哪一件
    assert "外接矩形" in l_table["question"]
    assert "多盖约 13%" in l_table["question"]       # 1 − 0.87
    assert l_table["options"] == ["按计算点评估（只报该点照度）", "接受外接矩形建面"]

    ambiguous = evaluation_mode({"polygon": _rect(2.0, 1.5), "purpose": "讨论"})
    assert ambiguous["mode"] == "surface"

    desk = evaluation_mode({"polygon": _rect(3.7, 3.2946), "purpose": "desk"})
    assert desk["mode"] == "point" and desk["purpose_confirmed"] is True
    assert "用途" in desk["reason"]

    # 点不需要建面，可建性与它无关：圆桌认成工位就直接判点
    round_desk = evaluation_mode({"polygon": _ngon_circle(7.0), "purpose": "工位"})
    assert round_desk["mode"] == "point" and round_desk["purpose_confirmed"] is True


def test_evaluation_mode_round_meeting_table_asks_about_over_coverage():
    """圆会议桌：要均匀度是真的，建不成贴合的面也是真的 → 问人二选一，不替他盖矩形。"""
    got = evaluation_mode({"polygon": _ngon_circle(7.0), "purpose": "meeting"})
    assert got["mode"] == "ask"
    assert got["purpose_confirmed"] is True          # 用途确知，不确定的是能不能建面
    assert "多盖约 23%" in got["question"]
    assert "外接矩形" in got["question"]
    assert got["options"] == ["按计算点评估（只报该点照度）", "接受外接矩形建面"]


def test_evaluation_mode_unrecognised_purpose_asks_instead_of_geometry():
    """不认识的用途不许悄悄落回几何：即便几何本来会判面，也要问。"""
    got = evaluation_mode({"name": "LINEARC_012", "polygon": _rect(3.7, 3.2946),
                           "purpose": "水吧"})
    assert got["mode"] == "ask"
    assert "不认识" in got["reason"]
    assert "LINEARC_012" in got["question"]
    assert got["purpose_confirmed"] is False
    assert "options" in got


def test_evaluation_mode_video_conference_needs_no_lossy_warning():
    """视频会议室在判据表里已是独立一类（750 lx）：走面时不该再冒出「被当成会议室」。"""
    got = evaluation_mode({"polygon": _rect(3.7, 3.2946), "purpose": "视频会议室"})
    assert got["mode"] == "surface" and got["purpose_confirmed"] is True
    assert "视频会议室" in got["reason"]
    assert "当成" not in got["reason"]


def test_evaluation_mode_flags_a_lossy_standard_alias(monkeypatch):
    """判据表里若出现「两种房间折成一类」，走面的理由必须把这件事说出来。"""
    from optiflow.algo import standards

    monkeypatch.setitem(standards.LOSSY_ALIASES, "会议室", "测试用：假装它被折进了别的房间")
    got = evaluation_mode({"polygon": _rect(3.7, 3.2946), "purpose": "会议室"})
    assert got["mode"] == "surface"
    assert "当成" in got["reason"]
    assert "待权威来源" in got["reason"]


def test_evaluation_mode_bbox_only_asks_or_points_and_degenerate_raises():
    """只有外包尺寸时证明不了规整 → 大到该判的会问；小的照旧判点；两样都没有则报错。"""
    only_bbox = evaluation_mode({"bbox": [3.7, 3.3]})                 # 12.21 m²
    assert only_bbox["mode"] == "ask"
    assert "没有轮廓" in only_bbox["reason"]

    small_bbox = evaluation_mode({"bbox_m": [1.0, 0.9]})
    assert small_bbox["mode"] == "point"

    # IR 的 furniture.bbox 是 [x0, y0, x1, y1] 的四元组（208 上 LINEARC_001 实测）：
    # 0.45 × 1.00 = 0.45 m²，被当成「宽 11.45、高 4.28」就会变成 49 m² 的假大块
    ir_bbox = evaluation_mode({"bbox": [11.45, 4.28, 11.9, 5.28]})
    assert ir_bbox["mode"] == "point"
    assert "0.45" in ir_bbox["reason"]

    with pytest.raises(ValueError, match="polygon"):
        evaluation_mode({"name": "LINEARC_039"})


def test_summarize_plan_names_where_the_ceiling_height_came_from():
    """净高必须说得出出处：解析器缺省值与图纸实测在报告里长得一模一样，这是最该标的一处。

    背景：2026-12-08 解析器副本同步回真相源后，`ParseConfig.default_ceil_h` 不再由平台私改
    成 None，它会被解析器盖到每个 space 上——只写 `setdefault` 的话调用方给的 ceil_h 会
    **静默失效**，而净高差一点，房间指数、利用系数、挂高兜底全都跟着动。缺省值本身由用户
    2026-12-08 定为 4 m，所以这里不钉数字，只钉「说得出出处」。
    """
    from optiflow.adapters.dialux.dxf import ParseConfig

    default = ParseConfig().default_ceil_h
    assert default is not None, "解析器必须有缺省净高（用户 2026-12-08 定的 4 m）"

    nobody = summarize_plan(str(ROOM), None, None, None)          # 没配置、没 ceil_h
    assert nobody["ceil_h_source"] == "parser_default"
    assert nobody["meta"]["ceil_h_source"] == "default"           # 报告层读的是这个字段
    assert any("解析器缺省值" in n for n in nobody["notes"] if n)
    assert nobody["main_room"]["ceiling_h_m"] == pytest.approx(float(default))

    mine = float(default) + 1.2
    caller = summarize_plan(str(ROOM), None, None, mine)          # 只有 ceil_h：它要真的生效
    assert caller["ceil_h_source"] == "caller"
    assert caller["main_room"]["ceiling_h_m"] == pytest.approx(mine)
    # 两处不许对不上：IR 的 _meta 里若还写着 "default"，报告层（它优先读结果包的这个字段）
    # 会印出「层高未提供，按默认值假设」，而房间其实是按 caller 的值算的
    assert caller["meta"].get("ceil_h_source") == "caller"

    # 配置文件已显式给净高（本组 fixture = 2.8）时按「ceil_h 只做兜底」沿用配置，
    # 但要说明传进来的值没生效
    cfg_wins = summarize_plan(str(ROOM), None, str(CFG), mine)
    assert cfg_wins["ceil_h_source"] == "config"
    assert cfg_wins["meta"]["ceil_h_source"] == "config"
    assert cfg_wins["main_room"]["ceiling_h_m"] == pytest.approx(2.8)
    assert any("未生效" in n for n in cfg_wins["notes"] if n)


def test_summarize_plan_does_not_call_a_parser_default_a_config_value(tmp_path):
    """配置文件里**没写** default_ceil_h 时，不许把解析器缺省说成「配置指定」。

    用户把缺省定成 4 m 之后，显式写 4.0 与回落 4.0 的值一模一样：值本身没有信息，只能靠
    「原文有没有这个键」来分辨。按值推就会把「没写」说成「写了」，还会顺手把调用方的
    ceil_h 挡掉。
    """
    from optiflow.adapters.dialux.dxf import ParseConfig

    default = float(ParseConfig().default_ceil_h)
    raw = json.loads(CFG.read_text(encoding="utf-8"))
    raw.pop("default_ceil_h", None)
    bare = tmp_path / "parse_config_no_ceil.json"
    bare.write_text(json.dumps(raw), encoding="utf-8")

    r = summarize_plan(str(ROOM), None, str(bare), None)
    assert r["ceil_h_source"] == "parser_default"
    assert r["meta"]["ceil_h_source"] == "default"
    assert r["main_room"]["ceiling_h_m"] == pytest.approx(default)

    mine = default + 1.2
    r2 = summarize_plan(str(ROOM), None, str(bare), mine)
    assert r2["ceil_h_source"] == "caller"          # 配置没写，调用方的值就该生效
    assert r2["meta"]["ceil_h_source"] == "caller"
    assert r2["main_room"]["ceiling_h_m"] == pytest.approx(mine)


def test_summarize_plan_respects_an_explicit_dont_guess_ceiling(tmp_path):
    """配置里显式 `default_ceil_h: null` ＝ 别猜：IR 没有净高，摘要也不许编一个「缺省值」。

    解析器把这个状态记成 `_meta.ceil_h_source == "none"`。摘要若按 `cfg.default_ceil_h`
    非 None 去推就会把它说成「按缺省算」，而房间其实没有高度——把「没数」说成一个数。
    """
    raw = json.loads(CFG.read_text(encoding="utf-8"))
    raw["default_ceil_h"] = None
    p = tmp_path / "no_guess.json"
    p.write_text(json.dumps(raw), encoding="utf-8")

    r = summarize_plan(str(ROOM), None, str(p), None)
    assert r["ceil_h_source"] is None
    assert r["meta"].get("ceil_h_source") in (None, "none")
    assert r["main_room"]["ceiling_h_m"] is None
    assert not any("缺省值" in n for n in r["notes"] if n)

    # 但调用方明确给了高度时它要生效：null 是「配置不给」，不是「禁止调用方给」
    r2 = summarize_plan(str(ROOM), None, str(p), 3.98)
    assert r2["ceil_h_source"] == "caller"
    assert r2["meta"]["ceil_h_source"] == "caller"
    assert r2["main_room"]["ceiling_h_m"] == pytest.approx(3.98)


def test_furniture_exclusion_list_only_applies_to_208():
    """EXCLUDED_LINEARC 是 208 的人工核对名单，别的图纸不能套。

    2026-12-08 实测：新造的 8×6 示例家具编号撞进 208 名单（002/006/012），
    白板和两个柜被自动排除、另一个柜反被当桌子。名单必须按主房间 bbox 限图。
    """
    from optiflow.plan_summary import _furniture_block

    def mk(w, h, ids):
        room = {"name": "WALLRING_000", "id": "r",
                "polygon": [[0, 0], [w, 0], [w, h], [0, h], [0, 0]]}
        furns = [{"name": f"家具_LINEARC_{i}_X", "id": i, "polygon": [[0, 0]]}
                 for i in ids]
        return [room] + furns

    b208 = _furniture_block(mk(11.9, 8.78, ["001", "002", "010"]))
    assert b208["excluded"] == 2          # 001/002 在名单里
    assert b208["adopted"] == 1

    b_other = _furniture_block(mk(8.0, 6.0, ["001", "002", "010"]))
    assert b_other["excluded"] == 0       # 同编号，但不是 208：不许套名单
    assert b_other["adopted"] == 3
