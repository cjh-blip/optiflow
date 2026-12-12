"""照明结果包抽取器：报表 PDF → schema v1（`adapters/dialux/report.py`）。

三层验证：

1. **坐标路**（纯函数）：span → 视觉行 → 列 → 单元格。钉住三件真机样本上的事实：
   折行的单元格按列拼回、上下标不拆行、表头多 span 列名合并（`R` + `UG`）。
2. **文本路**：`fixtures/dialux_report_sample_text.txt`（结构与真机报表同形、数值全部
   虚构）→ rooms / workplane / metrics_extra 字段级断言；29 页版新字段（计算元件 /
   产品数据表 / 灯具位置图）另用内联片段验证。
3. **端到端**：真机报表 PDF 不入库；设 `DIALUX_REPORT_PDF` 指向它才跑，缺席自动跳过。

红线：真机数据（面积、照度、灯具品牌型号、房名）不进本仓库，fixture 一律虚构。
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from optiflow.adapters.dialux.report import (
    _luminaires_from_panel,
    _panel_rows,
    _rows_from_spans,
    parse_report_text,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SAMPLE_TEXT = FIXTURES / "dialux_report_sample_text.txt"

# 真机样本的 DIALUX_REPORT_PDF 指向；不设则端到端用例跳过
REPORT_PDF = os.environ.get("DIALUX_REPORT_PDF")


def _sp(x: float, yc: float, text: str, w: float | None = None) -> dict:
    """造一个 span：x1 按字数粗估，只求列间间隙量级正确。"""
    return {"x": x, "x1": x + (w if w is not None else 4.2 * len(text)), "yc": yc, "text": text}


# ---------------------------------------------------------------- 坐标路

def test_rows_cluster_by_baseline_and_keep_subscripts_together() -> None:
    """同一视觉行的上下标（U 与 o）不拆成两行。"""
    spans = [
        _sp(174.5, 254.1, "U"),
        _sp(180.3, 256.5, "o", w=2.0),
        _sp(183.5, 254.1, " (g", w=8.0),
        _sp(192.3, 256.5, "1", w=2.0),
        _sp(195.2, 254.1, ")", w=2.0),
        _sp(276.4, 254.1, "0.68", w=16.0),
    ]
    rows = _rows_from_spans(spans)
    assert len(rows) == 1
    assert rows[0]["text"].replace(" ", "") == "Uo(g1)0.68"


def test_header_column_name_merges_adjacent_spans() -> None:
    """表头 `R` + `UG` 是一个列名（间隙 1.0pt），不能切成两列。"""
    spans = [
        _sp(61.0, 453.3, "件数"),
        _sp(409.8, 453.3, "R", w=4.2),
        _sp(415.0, 453.3, "UG", w=7.7),
        _sp(438.0, 453.3, "P"),
    ]
    rows = _rows_from_spans(spans)
    panel = _panel_rows(spans)
    assert panel == []  # 只有表头没有数据行
    assert "RUG" in rows[0]["text"]


def test_panel_rows_glue_wrapped_cells_back() -> None:
    """列宽折断的单元格按列拼回：制造商 / 产品编号 / 发光效率。"""
    header_y, data_y, cont_y = 453.3, 478.8, 490.9
    spans = [
        _sp(61.0, header_y, "件数"), _sp(94.0, header_y, "制造商"),
        _sp(150.7, header_y, "产品编号"), _sp(193.2, header_y, "品名"),
        _sp(409.8, header_y, "R", w=4.2), _sp(415.0, header_y, "UG", w=7.7),
        _sp(438.0, header_y, "P"), _sp(480.5, header_y, "Φ"),
        _sp(523.1, header_y, "发光效率"),
        # 数据行
        _sp(61.0, data_y, "48"), _sp(94.0, data_y, "Acme 艾克米照"),
        _sp(150.7, data_y, "20007891"), _sp(193.2, data_y, "LEDPanelXX-S-36W-5700-WH-U19"),
        _sp(409.7, data_y, "–"), _sp(438.0, data_y, "36.0 W"),
        _sp(480.5, data_y, "4200 lm"), _sp(523.1, data_y, "124.5 lm/"),
        # 折行续行：首列（件数）为空
        _sp(94.0, cont_y, "明"), _sp(150.7, cont_y, "2"), _sp(523.1, cont_y, "W"),
    ]
    panel = _panel_rows(spans)
    assert len(panel) == 1
    row = panel[0]
    assert row["制造商"] == "Acme 艾克米照明"
    assert row["产品编号"] == "200078912"
    assert row["发光效率"] == "124.5 lm/W"
    assert row["RUG"] == "–"

    lums = _luminaires_from_panel(panel)
    assert lums == [
        {
            "count": 48,
            "manufacturer": "Acme 艾克米照明",
            "sku": "200078912",
            "model": "LEDPanelXX-S-36W-5700-WH-U19",
            "flux_lm": 4200.0,
            "power_w": 36.0,
            "efficacy_lm_w": 124.5,
            "ugr": None,  # RUG 列为 `–`
            "pos": None,
            "rot": None,
            "positions": [],
        }
    ]


def test_panel_rows_without_header_returns_empty() -> None:
    assert _panel_rows([_sp(61.0, 100.0, "无关行")]) == []


# ---------------------------------------------------------------- 文本路

@pytest.fixture(scope="module")
def parsed() -> dict:
    return parse_report_text(SAMPLE_TEXT.read_text(encoding="utf-8"))


def test_rooms_and_workplane(parsed: dict) -> None:
    assert parsed["rooms"] == [{"id": "R1", "area_m2": 98.79, "height_m": 3.2}]
    wp = parsed["workplane"]
    assert wp["height_m"] == 0.75
    assert wp["edge_zone_m"] == 0.0
    assert wp["illuminance"] == {
        "avg_lx": 512.0,
        "target_lx": 300.0,
        "uniformity_u0": 0.72,
        "target_u0": 0.6,
        # 2 页版没有「计算元件」页，三项缺席
        "emin_lx": None,
        "emax_lx": None,
        "uniformity_g2": None,
    }
    # 无眩光计算页的报表：ugr 为 null（schema v1 §三允许）；逐点网格固定 None
    assert wp["ugr"] is None and wp["grid"] is None


def test_metrics_extra(parsed: dict) -> None:
    me = parsed["metrics_extra"]
    assert me["lpd_w_m2"] == 7.4
    assert me["energy_kwh_a"] == 2100.0
    assert me["energy_max_kwh_a"] == 3600.0
    assert me["maintenance_factor"] == 0.8
    assert me["reflectance"] == {"ceiling": 70.0, "wall": 50.0, "floor": 20.0}
    # Ra / CCT 只在报表勾了产品数据表页才有，本通道不保证
    assert me["ra"] is None and me["cct_k"] is None


def test_text_only_path_reports_luminaire_table_as_missing(parsed: dict) -> None:
    """纯文本没有坐标，灯具列序不可靠：记缺项而不是猜。"""
    assert "luminaires.table" in parsed["_missing"]
    assert parsed["luminaires"][0]["count"] is None
    assert parsed["integrity"]["luminaire_count"] is None


def test_mojibake_room_name_does_not_break_parsing(parsed: dict) -> None:
    """房名乱码（DIALux 按 CP936 读 UTF-8）不影响其他字段；rooms 不含 name。"""
    assert "浼氳" not in str(parsed["rooms"])
    assert parsed["meta"]["channel"] == "report_print_to_pdf + pymupdf_text"


# ---------------------------------------------------------------- 29 页版新字段

# 2 页版（摘要 + 结果）之外的页面：计算元件、产品数据表、灯具位置图。
# 下面各片段按真机文本层的实测形态构造，数值虚构。

_CALC_ROW = (
    "工作面\n直角照度 (自适应)\n高度: 0.750 m, 边缘区: 0.000 m\n"
    "512 lx\n(≥ 300 lx)\n344 lx\n615 lx\n0.72\n(≥ 0.60)\n0.61\nWP1\n"
)
_DATASHEET = (
    "产品数据表\n7\n"
    "Acme 艾克米照明 - LEDPanelXX-S-36W-5700-WH-U19\n"
    "产品编号\n200078912\nP\n36.0 W\nΦ光源\n4200 lm\nΦ灯具\n4200 lm\n"
    "η\n100.00 %\n发光效率\n124.5 lm/W\n色温\n4000 K\nCRI\n90\n"
)
_POS_TABLE = (
    "灯具位置图\n16\nX\nY\n安装高度\n灯具\n"
    "0.598 m\n12.565 m\n3.000 m\n1\n"
    "3.389 m\n12.565 m\n3.000 m\n2\n"
)


def test_calc_element_row_gives_emin_emax_and_g2() -> None:
    """计算元件页整行序列：Ē / (≥目标) / E最小 / E最大 / Uo / (≥目标) / g2。"""
    out = parse_report_text(_CALC_ROW)
    ill = out["workplane"]["illuminance"]
    assert ill["avg_lx"] == 512.0
    assert ill["target_lx"] == 300.0
    assert ill["emin_lx"] == 344.0
    assert ill["emax_lx"] == 615.0
    assert ill["uniformity_u0"] == 0.72
    assert ill["target_u0"] == 0.6
    assert ill["uniformity_g2"] == 0.61


def test_datasheet_supplies_luminaire_fields_without_coordinates() -> None:
    """无坐标时用产品数据表页补单型号字段与 Ra / CCT。"""
    out = parse_report_text(_DATASHEET)
    lum = out["luminaires"][0]
    assert lum["manufacturer"] == "Acme 艾克米照明"
    assert lum["model"] == "LEDPanelXX-S-36W-5700-WH-U19"
    assert lum["sku"] == "200078912"
    assert lum["power_w"] == 36.0
    assert lum["flux_lm"] == 4200.0
    assert lum["efficacy_lm_w"] == 124.5
    assert out["metrics_extra"]["ra"] == 90.0
    assert out["metrics_extra"]["cct_k"] == 4000.0


def test_fixture_positions_from_position_table() -> None:
    """灯具位置图页的四元组流（X, Y, 安装高度, 编号）。"""
    out = parse_report_text(_POS_TABLE + _DATASHEET)
    lum = out["luminaires"][0]
    assert lum["positions"] == [
        {"no": 1, "x_m": 0.598, "y_m": 12.565, "height_m": 3.0},
        {"no": 2, "x_m": 3.389, "y_m": 12.565, "height_m": 3.0},
    ]
    assert out["integrity"]["positions_count"] == 2


def test_total_rows_are_read_but_never_inferred_into_count() -> None:
    """Φ总数 / P总数可读；件数仍需表格列，位置表条数不作为件数的推定值。"""
    text = "灯具列表\nΦ总数\n480000 lm\nP总数\n3600.0 W\n" + _POS_TABLE
    out = parse_report_text(text)
    assert out["metrics_extra"]["flux_total_lm"] == 480000.0
    assert out["metrics_extra"]["power_total_w"] == 3600.0
    assert out["luminaires"][0]["count"] is None
    assert out["integrity"]["positions_count"] == 2


# ---------------------------------------------------------------- D5 房间级面积

# 形态照 2026-10-28 真机 29 页多工作面报表：摘要页只有工作面的地面面积，房高（安装高度）
# 整页缺席。数值虚构（红线：真机数据不入库）。
_WP_SUMMARY_PAGE = (
    "设计案\n建筑物 1 · 楼层 1 · 会议室X (灯光场景 1)\n摘要\n11\n"
    "维护系数\n0.80 (一般情况)\n反射系数\n天花板: 70.0 %,\n墙壁: 0.0 %,\n地板: 0.0 %\n"
    "地面\n12.34 m²\n边缘区 工作面\n0.200 m\n高度 工作面\n0.000 m\n"
)
_ROOM_SUMMARY_PAGE = (
    "设计案\n建筑物 1 · 楼层 1 · 会议室X (灯光场景 1)\n摘要\n21\n"
    "维护系数\n0.80 (一般情况)\n反射系数\n天花板: 70.0 %,\n墙壁: 50.0 %,\n地板: 20.0 %\n"
    "地面\n96.54 m²\n边缘区 工作面\n0.000 m\n高度 工作面\n0.750 m\n"
    "安装高度\n3.200 m\n与地面距离\n3.200 m\n"
)


def test_workplane_summary_area_is_never_used_as_room_area() -> None:
    """工作面摘要页的地面面积不是房间面积：宁缺（None + 缺项），不拿工作面顶上。"""
    out = parse_report_text(_WP_SUMMARY_PAGE)
    assert out["rooms"] == [{"id": "R1", "area_m2": None, "height_m": None}]
    assert "rooms.area_m2(仅工作面面积可得，非房间级)" in out["_missing"]
    assert "rooms.area_m2" not in out["_missing"]  # 旧标签不再出现（报告层按新标签说明）


def test_room_level_summary_page_still_gives_the_area() -> None:
    """房间级摘要页（带房高、不带工作面索引）照旧取面积；工作面的页在前也不抢先。"""
    out = parse_report_text(_WP_SUMMARY_PAGE + "\n" + _ROOM_SUMMARY_PAGE)
    assert out["rooms"] == [{"id": "R1", "area_m2": 96.54, "height_m": 3.2}]
    assert "rooms.area_m2(仅工作面面积可得，非房间级)" not in out["_missing"]


def test_summary_page_with_workplane_index_is_not_room_level() -> None:
    """摘要页挂着 `WPn` 索引 = 工作面块：即便有房高也不认这处面积。"""
    out = parse_report_text(_ROOM_SUMMARY_PAGE.replace("摘要", "摘要\nWP4"))
    assert out["rooms"][0]["area_m2"] is None


# ---------------------------------------------------------------- D6 LPD

_LPD_BLOCK = "照明功率密度\n0.00 W/m²\n–\n0.00 W/m²/100 lx\n–\n"
_POWER_ROW = "Φ总数\n89550 lm\nP总数\n1050.0 W\n"


def test_lpd_zero_with_nonzero_power_is_not_a_measured_zero() -> None:
    """LPD 0.00 而灯具功率非零 = DIALux 没算：置 None 并记缺项，不当实测 0 入包。"""
    out = parse_report_text(_LPD_BLOCK + _POWER_ROW)
    me = out["metrics_extra"]
    assert me["lpd_w_m2"] is None
    assert me["power_total_w"] == 1050.0 and me["flux_total_lm"] == 89550.0
    assert "metrics_extra.lpd_w_m2(报表为0.00，功率非零，疑DIALux未计算)" in out["_missing"]
    assert "metrics_extra.lpd_w_m2" not in out["_missing"]  # 旧标签不再出现


def test_lpd_genuine_values_are_left_untouched() -> None:
    """真非零值原样保留；功率也为 0 时的 0.00 不动（没有「功率非零」这条反证）。"""
    nonzero = parse_report_text("照明功率密度\n7.40 W/m²\n" + _POWER_ROW)
    assert nonzero["metrics_extra"]["lpd_w_m2"] == 7.4
    assert "metrics_extra.lpd_w_m2(报表为0.00，功率非零，疑DIALux未计算)" not in nonzero["_missing"]

    zero_power = parse_report_text(_LPD_BLOCK + "P总数\n0.0 W\n")
    assert zero_power["metrics_extra"]["lpd_w_m2"] == 0.0


# ---------------------------------------------------------------- UGR

# 形态照 10-08 UGR 样本（_ugr_probe 真机报表），数值虚构（红线：真机数据不入库）
_UGR_BLOCK = (
    "计算点 2 (RUG)\n最大眩光值在\n135°\n最大\n17.4\n目标\n≤ 19.0\n"
    "观察范围\n0° - 360°\n间距\n15°\n高度\n1.200 m\n索引\nCP2\n"
)


def test_ugr_block_gives_full_point_record() -> None:
    """眩光块 → 点记录：计算点标识与评估条件全保留（Windows 三条要求 1/2），ugr_max 必需（3）。"""
    out = parse_report_text(_UGR_BLOCK)
    assert out["workplane"]["ugr"] == [
        {
            "point": "计算点 2 (RUG)",
            "index": "CP2",
            "ugr_max": 17.4,
            "max_at_deg": 135.0,
            "target": 19.0,
            "range_from": 0.0,
            "range_to": 360.0,
            "step": 15.0,
            "height_m": 1.2,
        }
    ]


def test_ugr_multiple_points_stay_separate_records() -> None:
    """多观察点各成一条记录，不压成标量——多点是最近的下一站。"""
    block2 = (
        "计算点 3 (RUG)\n最大眩光值在\n240°\n最大\n12.1\n目标\n≤ 19.0\n"
        "观察范围\n0° - 360°\n间距\n15°\n高度\n1.200 m\n索引\nCP3\n"
    )
    out = parse_report_text(_UGR_BLOCK + "\n" + block2)
    pts = out["workplane"]["ugr"]
    assert [p["index"] for p in pts] == ["CP2", "CP3"]
    assert [p["ugr_max"] for p in pts] == [17.4, 12.1]


def test_ugr_panel_text_zh_and_en() -> None:
    """UIA 面板回传文本两形态（Windows 侧锚定）都能取，其余字段缺省 None。"""
    from optiflow.adapters.dialux.report import parse_ugr_panel

    zh = parse_ugr_panel("计算点 1 (RUG) 最大 17.4 目标 <= 19.0")
    assert zh["point"] == "计算点 1 (RUG)"
    assert zh["ugr_max"] == 17.4 and zh["target"] == 19.0
    assert zh["index"] is None and zh["step"] is None

    en = parse_ugr_panel("Calculation point Maximum 12.3 target 19")
    assert en["point"] == "Calculation point"
    assert en["ugr_max"] == 12.3 and en["target"] == 19.0

    assert parse_ugr_panel("这行没有眩光数据") is None


def test_ugr_block_keeps_max_when_other_fields_absent() -> None:
    """ugr_max 唯一必需（要求 3）：目标 / 观察范围 / 索引脉席只置 None，不整块连坐。"""
    out = parse_report_text("计算点 4 (RUG)\n最大\n9.9\n")
    assert out["workplane"]["ugr"] == [
        {
            "point": "计算点 4 (RUG)",
            "index": None,
            "ugr_max": 9.9,
            "max_at_deg": None,
            "target": None,
            "range_from": None,
            "range_to": None,
            "step": None,
            "height_m": None,
        }
    ]


def test_ugr_index_not_alpha_start_is_still_read() -> None:
    """索引不是字母开头（纯数字）不再导致整块丢掉。"""
    out = parse_report_text("计算点 5 (RUG)\n最大眩光值在\n0°\n最大\n13.2\n索引\n7\n")
    rec = out["workplane"]["ugr"][0]
    assert rec["index"] == "7" and rec["ugr_max"] == 13.2


def test_ugr_points_do_not_bleed_fields_across_blocks() -> None:
    """前一块缺目标时，不得借用后一块的目标值（多观察点各成一块）。"""
    a = "计算点 1 (RUG)\n最大眩光值在\n10°\n最大\n8.8\n"
    b = "计算点 2 (RUG)\n最大眩光值在\n20°\n最大\n15.5\n目标\n≤ 19.0\n"
    pts = parse_report_text(a + b)["workplane"]["ugr"]
    assert [p["ugr_max"] for p in pts] == [8.8, 15.5]
    assert pts[0]["target"] is None and pts[1]["target"] == 19.0


def test_ugr_panel_without_target_and_rejects_report_multiline() -> None:
    """面板只给最大值也照样取；报表式多行文本宁可不取，也不取错点名。"""
    from optiflow.adapters.dialux.report import parse_ugr_panel

    only_max = parse_ugr_panel("计算点 2 (RUG) 最大 9.9")
    assert only_max["ugr_max"] == 9.9 and only_max["target"] is None

    report_like = "计算点 1 (RUG)\n最大眩光值在\n240°\n最大\n16.2\n目标\n≤ 19.0"
    assert parse_ugr_panel(report_like) is None


def test_no_ugr_block_stays_null_and_not_missing_entry() -> None:
    """无眩光块的报表：ugr=None（schema 允许 null），抽取层不记 _missing。"""
    out = parse_report_text("无眩光数据的三行文本\n随便\n内容")
    assert out["workplane"]["ugr"] is None
    assert "workplane.ugr" not in out["_missing"]


# ---------------------------------------------------------------- 端到端（真机样本）

@pytest.mark.skipif(not REPORT_PDF, reason="需 DIALUX_REPORT_PDF 指向真机报表 PDF")
def test_extract_real_report_pdf() -> None:
    from optiflow.adapters.dialux.report import extract

    out = extract(REPORT_PDF, project="sample", dialux_version="evo 14")
    assert out["_missing"] == []
    assert out["rooms"][0]["area_m2"] > 0
    assert out["workplane"]["illuminance"]["avg_lx"] > 0
    assert out["workplane"]["illuminance"]["uniformity_u0"] is not None
    assert out["metrics_extra"]["lpd_w_m2"] is not None
    lum = out["luminaires"][0]
    assert lum["count"] == out["integrity"]["luminaire_count"]
    for key in ("manufacturer", "sku", "model", "flux_lm", "power_w", "efficacy_lm_w"):
        assert lum[key] is not None, f"真机样本应抽到 {key}"
    assert out["artifacts"]["report_pdf"] == str(REPORT_PDF)


# ---------------------------------------------------------------- 缺陷 3：摘要行兜底

def test_summary_glare_line_falls_back_to_point_record() -> None:
    """摘要表「眩光评估 12.1」兜底（缺陷 3）：未勾眩光计算页时也能取证，出处标 summary。"""
    out = parse_report_text("眩光评估\n12.1\n")
    assert out["workplane"]["ugr"] == [
        {
            "point": "摘要",
            "index": None,
            "ugr_max": 12.1,
            "max_at_deg": None,
            "target": None,
            "range_from": None,
            "range_to": None,
            "step": None,
            "height_m": None,
            "source": "summary",
        }
    ]


def test_glare_panel_wins_over_summary_line() -> None:
    """眩光块优先；摘要行只在无眩光块时兜底（同一报表不能两个 UGR 混出）。"""
    out = parse_report_text(_UGR_BLOCK + "\n眩光评估\n9.9\n")
    pts = out["workplane"]["ugr"]
    assert len(pts) == 1
    assert pts[0]["ugr_max"] == 17.4
    assert pts[0].get("source") is None


def test_summary_line_without_number_does_not_fabricate() -> None:
    """词汇表里解释性的「眩光评估」不带数值，不能造出假 UGR。"""
    out = parse_report_text("眩光评估：统一眩光评价值，越低越好。\n")
    assert out["workplane"]["ugr"] is None


def test_summary_line_real_layout_footnote_and_sub_label() -> None:
    """真机摘要表形态：标签带脚注标记、值前隔一行子标签（2026-10-30 真机 4 页报表）。

    原文：``眩光评估(1) / RUG, max / 11 / ≤ 19``。修复前要求「紧跟数值」，
    这条永远抽不到，真机样本 ugr 恒 null。
    """
    out = parse_report_text("眩光评估(1)\nRUG, max\n11\n≤ 19\n")
    pts = out["workplane"]["ugr"]
    assert len(pts) == 1
    assert pts[0]["ugr_max"] == 11.0
    assert pts[0]["source"] == "summary"


def test_summary_sub_label_must_contain_letters() -> None:
    """中间行没有 ASCII 字母时不兜底：纯数字行、纯中文说明行都不能被当成眩光值。"""
    assert parse_report_text("眩光评估\n说明文字\n500\n")["workplane"]["ugr"] is None
    assert parse_report_text("眩光评估\n11\n500\n")["workplane"]["ugr"][0]["ugr_max"] == 11.0


# ---------------------------------------------------------------- 缺陷 2：混色温

def test_mixed_cct_lists_all_and_keeps_first() -> None:
    """混装灯具（2700 + 4000）：cct_k 保持首值（判据可比），cct_mixed_k 列全值。"""
    out = parse_report_text("产品数据表\n色温\n2700 K\n色温\n4000 K\n")
    me = out["metrics_extra"]
    assert me["cct_k"] == 2700.0
    assert me["cct_mixed_k"] == [2700.0, 4000.0]


def test_single_cct_no_mixed_list() -> None:
    """单一色温不产生 mixed 列表。"""
    me = parse_report_text("产品数据表\n色温\n4000 K\n")["metrics_extra"]
    assert me["cct_k"] == 4000.0
    assert me["cct_mixed_k"] is None

# ---------------------------------------------------------------- 多工作面 + 计算点

# 形态：计算元件页给每个面一行参数表头（高度: … m, 边缘区: … m），其后是该面自己的读数。
# 数值虚构（红线：真机数据不入库）。
_WP_BLOCK_B = (
    "计算面 1\n直角照度 (自适应)\n高度: 0.750 m, 边缘区: 0.200 m\n"
    "990 lx\n(≥ 300 lx)\n812 lx\n1050 lx\n0.89\n(≥ 0.60)\n0.85\nWP2\n"
)


def test_single_workplane_is_still_a_dict_of_the_same_shape() -> None:
    """一个工作面时返回值仍是原来那个 dict——老调用方一个字都不用改。"""
    out = parse_report_text(_CALC_ROW)
    wp = out["workplane"]
    assert isinstance(wp, dict)
    assert set(wp) == {"height_m", "edge_zone_m", "illuminance", "ugr", "grid"}


def test_two_workplane_blocks_give_a_list_and_do_not_share_readings() -> None:
    """两个参数表头 = 两个工作面；每行只吃自己块里的 Ē / Uo / E最小 / 高度 / 边缘区。"""
    out = parse_report_text(_CALC_ROW + _WP_BLOCK_B)
    wps = out["workplane"]
    assert isinstance(wps, list) and len(wps) == 2
    assert [w["illuminance"]["avg_lx"] for w in wps] == [512.0, 990.0]
    assert [w["illuminance"]["uniformity_u0"] for w in wps] == [0.72, 0.89]
    assert [w["illuminance"]["emin_lx"] for w in wps] == [344.0, 812.0]
    assert [w["edge_zone_m"] for w in wps] == [0.0, 0.2]
    # 缺项按下标分得开，不混成一个 workplane.*
    assert "workplane[1].illuminance.avg_lx" not in out["_missing"]
    assert "workplane[2].illuminance.avg_lx" not in out["_missing"]


def test_repeated_parameter_line_for_one_face_is_not_two_faces() -> None:
    """同一个面把参数行印两遍（结果页 + 计算元件页，同索引 WP1）→ 仍是单个 dict。

    按表头数量硬切会把单面报表悄悄变成列表，单面形状的契约就破了；两条闸
    （每块自带读数 + 索引各不相同）挡的就是这种「不是另一个面」的重复。
    """
    same_face = (
        "工作面\n直角照度 (自适应)\n高度: 0.750 m, 边缘区: 0.000 m\n"
        "512 lx\n(≥ 300 lx)\nWP1\n"
        # 同一面的第二处参数行，索引仍是 WP1
        "高度: 0.750 m, 边缘区: 0.000 m\n"
        "512 lx\n(≥ 300 lx)\n344 lx\n615 lx\n0.72\n(≥ 0.60)\nWP1\n"
    )
    wp = parse_report_text(same_face)["workplane"]
    assert isinstance(wp, dict)
    assert set(wp) == {"height_m", "edge_zone_m", "illuminance", "ugr", "grid"}
    assert wp["illuminance"]["avg_lx"] == 512.0


def test_block_without_its_own_reading_does_not_split() -> None:
    """表头多于一个但其中一块没有自己的读数（值 + ≥目标）→ 不切，仍是单块。"""
    no_reading = (
        "工作面\n直角照度 (自适应)\n高度: 0.750 m, 边缘区: 0.000 m\n"
        "512 lx\n(≥ 300 lx)\nWP1\n"
        "高度: 0.750 m, 边缘区: 0.000 m\n"   # 第二块没有读数
        "WP2\n"
    )
    assert isinstance(parse_report_text(no_reading)["workplane"], dict)


def test_ugr_is_not_copied_into_every_workplane_row() -> None:
    """多面报表里 UGR 块按计算点给，位置不等于归属：不塞进任何一行，只记缺项。"""
    out = parse_report_text(_CALC_ROW + _WP_BLOCK_B + _UGR_BLOCK)
    assert all(w["ugr"] is None for w in out["workplane"])
    assert any(m.startswith("workplane.ugr(多工作面") for m in out["_missing"])


_POINT_BLOCK = "计算点 1\nE\n856 lx\n"


def test_point_row_has_judged_point_and_no_uniformity_at_all() -> None:
    """点行：E + judged="point"，且**整个** uniformity 键不存在（0 / "-" / "" 都不许）。"""
    out = parse_report_text(_POINT_BLOCK)
    assert out["points"] == [
        {"name": "计算点 1", "illuminance": {"avg_lx": 856.0}, "judged": "point"}
    ]
    row = out["points"][0]
    assert set(row) == {"name", "illuminance", "judged"}
    assert set(row["illuminance"]) == {"avg_lx"}


def test_point_with_dash_illuminance_is_not_a_zero_reading() -> None:
    """报表给 "-" 就是没读数：不出行，更不能落成 0.0。"""
    assert parse_report_text("计算点 1\nE\n-\n")["points"] == []
    assert parse_report_text("计算点 1\nE\n- \n")["points"] == []


def test_surface_block_is_never_read_as_a_point() -> None:
    """计算面块（Ē直角 + Uo）不是点：不能被当成 E 行。"""
    assert parse_report_text(_CALC_ROW)["points"] == []


def test_report_with_only_points_does_not_crash() -> None:
    """只有点的报表：不崩、不编造面；workplane 各项为 None 且如实记缺项。"""
    out = parse_report_text(_POINT_BLOCK + "计算点 2\nE\n382 lx\n")
    assert [p["name"] for p in out["points"]] == ["计算点 1", "计算点 2"]
    assert [p["illuminance"]["avg_lx"] for p in out["points"]] == [856.0, 382.0]
    assert out["workplane"]["illuminance"]["avg_lx"] is None
    assert "workplane.illuminance.avg_lx" in out["_missing"]


def test_workplane_and_point_rows_stay_distinguishable() -> None:
    """面一行、点一行同时出现时，两者在输出里分得开（面有 Uo，点只有 judged）。"""
    out = parse_report_text(_CALC_ROW + _POINT_BLOCK)
    assert isinstance(out["workplane"], dict)
    assert out["workplane"]["illuminance"]["uniformity_u0"] == 0.72
    point = out["points"][0]
    assert point["judged"] == "point"
    assert "uniformity_u0" not in point["illuminance"]

# ---------------------------------------------------------------- 层高来源 → 结果包

# IR 的 `_meta.ceil_h_source` 只有一枚键有资格进报告包的 meta：层高是调用方给的
# 还是吃了默认值的假设。没有旗标就不写键，报告层也就不印那句假设（#112/#113）。


def _extract_with(monkeypatch, **kwargs):
    import optiflow.adapters.dialux.report as report_mod

    text = SAMPLE_TEXT.read_text(encoding="utf-8")
    monkeypatch.setattr(report_mod, "pdf_text_by_page", lambda _p: [text])
    monkeypatch.setattr(report_mod, "pdf_spans", lambda _p: [[]])
    return report_mod.extract("sample.pdf", **kwargs)


def test_extract_copies_ceil_h_source_from_ir_meta(monkeypatch) -> None:
    """ir_meta 说 default → 包 meta 带旗标，报告因此印出层高假设句。"""
    from optiflow.report_assembler import assemble_report

    pkg = _extract_with(monkeypatch, ir_meta={"ceil_h_source": "default"})
    assert pkg["meta"]["ceil_h_source"] == "default"
    assert "层高未提供" in assemble_report(pkg)


def test_extract_without_ir_meta_leaves_the_key_out(monkeypatch) -> None:
    """没给 ir_meta → meta 里没有这枚键，报告也不凭空印假设句。"""
    from optiflow.report_assembler import assemble_report

    pkg = _extract_with(monkeypatch)
    assert "ceil_h_source" not in pkg["meta"]
    assert "层高未提供" not in assemble_report(pkg)


def test_extract_caller_or_config_flag_prints_no_assumption(monkeypatch) -> None:
    """caller / config = 有人给过这个数 → 旗标照搬，但不印「未提供」。"""
    from optiflow.report_assembler import assemble_report

    for flag in ("caller", "config"):
        pkg = _extract_with(monkeypatch, ir_meta={"ceil_h_source": flag})
        assert pkg["meta"]["ceil_h_source"] == flag
        assert "层高未提供" not in assemble_report(pkg)


def test_extract_ignores_other_ir_meta_keys(monkeypatch) -> None:
    """只搬这一枚键：IR 的其它 _meta（退化环计数等）不进结果包。"""
    pkg = _extract_with(monkeypatch, ir_meta={"degenerate_ring_count": 2})
    assert "ceil_h_source" not in pkg["meta"]
    assert "degenerate_ring_count" not in pkg["meta"]



def test_real_four_line_point_layout_with_height_and_no_uniformity() -> None:
    """真机 4 行计算点版式（含高度行与 CP 索引）可抽取，且无 uniformity 键。"""
    text = "计算点 1\n水平照度\n高度: 1.200 m\n843 lx\nCP1\n"
    out = parse_report_text(text)
    assert len(out["points"]) == 1
    pt = out["points"][0]
    assert pt["name"] == "计算点 1"
    assert pt["illuminance"] == {"avg_lx": 843.0}
    assert pt["height_m"] == 1.2
    assert pt["judged"] == "point"
    assert not any("uniform" in k for k in pt) and not any("uniform" in k for k in pt["illuminance"])


def test_multipage_duplicate_workplanes_dedupe_and_support_cs_without_edge() -> None:
    """多页报表重复印出多工作面（且自定义面省略边缘区、用 CS1 索引）时按索引去重并保留面名。"""
    cs_block = (
        "LINEARC_022\n直角照度 (自适应)\n高度: 0.750 m\n"
        "990 lx\n(≥ 300 lx)\n812 lx\n1050 lx\n0.89\n(≥ 0.60)\n0.85\nCS1\n"
    )
    out = parse_report_text(_CALC_ROW + cs_block + "\n" + _CALC_ROW + cs_block)
    wps = out["workplane"]
    assert isinstance(wps, list) and len(wps) == 2
    assert [w["name"] for w in wps] == ["工作面", "LINEARC_022"]
    assert [w["illuminance"]["avg_lx"] for w in wps] == [512.0, 990.0]
    assert wps[1]["edge_zone_m"] is None
