"""报告组装器：7 块齐全、数值不漂移、缺项显式标注。

铁律：数值只从结果包取，缺的写「未取证」（对齐功能规格 ④.5 的 A4-01/02/04/05/08）。
"""
from __future__ import annotations

import copy
import json

from optiflow.report_assembler import assemble_report, point_rows, workplane_rows

PACKAGE = {
    "meta": {"channel": "report_print_to_pdf + pymupdf_text", "dialux_version": "evo 14"},
    "rooms": [{"id": "R1", "area_m2": 116.03, "height_m": 3.0}],
    "workplane": {
        "height_m": 0.75,
        "edge_zone_m": 0.0,
        "illuminance": {
            "avg_lx": 512.0, "target_lx": 300.0, "uniformity_u0": 0.72, "target_u0": 0.6,
            "emin_lx": 344.0, "emax_lx": 615.0, "uniformity_g2": 0.61,
        },
        "ugr": 16.2,
        "grid": None,
    },
    "metrics_extra": {
        "lpd_w_m2": 6.1, "ra": 90.0, "cct_k": 4000.0,
        "energy_kwh_a": 2100.0, "energy_max_kwh_a": 3600.0, "maintenance_factor": 0.8,
        "flux_total_lm": 480000.0, "power_total_w": 3600.0,
    },
    "luminaires": [{
        "count": 48, "manufacturer": "Acme 艾克米照明", "sku": "200078912",
        "model": "LEDPanelXX-S-36W-5700-WH-U19", "flux_lm": 4200.0, "power_w": 36.0,
        "efficacy_lm_w": 124.5, "ugr": None, "pos": None, "rot": None,
        "positions": [{"no": i, "x_m": 1.0, "y_m": 1.0, "height_m": 3.0} for i in range(1, 49)],
    }],
    "artifacts": {"report_pdf": "build/report.pdf"},
    "integrity": {"luminaire_count": 48, "positions_count": 48, "checks": {}},
    "_missing": [],
}

CRITERIA = {
    "version": "v1",
    "scenes": {"meeting_room": {"label": "会议室", "criteria": [
        {"metric": "illuminance_avg", "op": ">=", "value": 300, "unit": "lx",
         "standard": "GB/T 50034-2024", "table": "表 5.3.2", "page_pdf": 37, "page_print": 28},
        {"metric": "ugr", "op": "<=", "value": 19, "unit": "-",
         "standard": "GB/T 50034-2024", "table": "表 5.3.2", "page_pdf": 37, "page_print": 28},
        {"metric": "uniformity_u0", "op": ">=", "value": 0.6, "unit": "-",
         "standard": "GB/T 50034-2024", "table": "表 5.3.2", "page_pdf": 37, "page_print": 28},
        {"metric": "ra", "op": ">=", "value": 80, "unit": "-",
         "standard": "GB/T 50034-2024", "table": "表 5.3.2", "page_pdf": 37, "page_print": 28},
        {"metric": "lpd_target", "op": "<=", "value": 6.5, "unit": "W/m²",
         "standard": "GB/T 50034-2024", "table": "表 6.3.5", "page_pdf": 65, "page_print": 56},
    ]}},
    "unevidenced": [{"item": "LPD 现行值（GB 55015 口径）", "reason": "本库未收录全文"}],
}


def test_seven_blocks_present() -> None:
    text = assemble_report(PACKAGE, criteria=CRITERIA)
    for title in ("1. 灯具选型列表", "2. 照明效果", "3. 渲染效果", "4. 对标国标",
                  "5. 价格", "6. 节能", "7. 结论与未取证项"):
        assert title in text, title


def test_metric_values_come_from_package_verbatim() -> None:
    text = assemble_report(PACKAGE, criteria=CRITERIA)
    assert "512 lx" in text
    assert "16.2" in text
    assert "0.72" in text
    assert "90" in text
    assert "4000 K" in text
    assert "6.1 W/m²" in text


def test_judgement_and_missing_marked() -> None:
    text = assemble_report(PACKAGE, criteria=CRITERIA)
    assert "达标" in text
    assert "未取证" in text
    assert "渲染图" in text


def test_criteria_page_anchors_present() -> None:
    text = assemble_report(PACKAGE, criteria=CRITERIA)
    assert "表 5.3.2" in text and "印刷 28" in text
    assert "表 6.3.5" in text and "印刷 56" in text


def test_rerun_is_stable() -> None:
    a = assemble_report(PACKAGE, criteria=CRITERIA, generated_on="2026-10-09")
    b = assemble_report(copy.deepcopy(PACKAGE), criteria=copy.deepcopy(CRITERIA), generated_on="2026-10-09")
    assert a == b


def test_luminaire_basis_column_from_backcalc() -> None:
    """选型表「依据」列走 plan.light_backcalc 同一口径（2026-10-16 选灯入口②）。

    期望值手算后与 light_selection.backcalc 核对：
      Φ = 300 lx × 116.03 ㎡ ÷ (0.6 × 0.8) = 72,519 lm；配 48×4200 = 201,600 lm ≥ 需 → ✓
      功率天花板 = 6.5 W/㎡ × 116.03 ㎡ = 754.2 W；配 48×36 = 1728 W > 上限 → ✗（如实标）
    """
    text = assemble_report(PACKAGE, criteria=CRITERIA)
    assert "依据（选灯反推）" in text
    assert "需 Φ 72519 lm；配 48×4200＝201600 lm ✓" in text
    assert "P 1728 W > 上限 754.2 W ✗" in text
    assert ("选灯反推：面积 116.03 ㎡ × 目标 300 lx，CU 0.6 × MF 0.8"
            " → 需总光通量 72519 lm；LPD 上限 6.5 W/㎡ → 功率天花板 754.2 W"
            "（口径＝plan.light_backcalc：不排灯位、不推荐型号）" in text)


def test_basis_unevidenced_without_criteria() -> None:
    """不给判据表就没有目标照度：依据列如实写未取证，不编数。"""
    text = assemble_report(PACKAGE)
    assert "未取证（缺判据表照度目标）" in text
    assert "选灯反推：面积" not in text  # 没依据就不写依据行


def test_basis_unevidenced_without_rooms() -> None:
    """结果包没房间面积同理（抽取器换 schema 时的防线）。"""
    pkg = copy.deepcopy(PACKAGE)
    pkg["rooms"] = []
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "未取证（缺结果包房间面积）" in text


def test_missing_ugr_marks_unevidenced() -> None:
    pkg = copy.deepcopy(PACKAGE)
    pkg["workplane"]["ugr"] = None
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "无实测值" in text or "未取证" in text


def test_ugr_point_list_worst_case_and_point_detail() -> None:
    """指标表取最不利值判定；逐点标识与评估条件落到报告里（需求 1 的报告层落点）。"""
    pkg = copy.deepcopy(PACKAGE)
    pkg["workplane"]["ugr"] = [
        {"point": "计算点 1 (RUG)", "index": "CP1", "ugr_max": 17.4, "target": 19.0,
         "max_at_deg": 135.0, "range_from": 0.0, "range_to": 360.0, "step": 15.0,
         "height_m": 1.2},
        {"point": "计算点 2 (RUG)", "index": "CP2", "ugr_max": 12.1, "target": 19.0},
    ]
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "| 统一眩光值 UGR | 17.4 | ≤ 19 | 达标 |" in text  # 最不利值参与判定
    assert "UGR 观察点：" in text
    assert "CP1 计算点 1 (RUG) 17.4" in text
    assert "CP2 计算点 2 (RUG) 12.1" in text
    assert "未取证" in text  # 渲染图/价格等其他缺项仍正常标注


def test_render_block_accepts_captions(tmp_path) -> None:
    """图件可带图注（dict 形式），字符串形式仍兼容（交付件要能说清图是什么）。"""
    text = assemble_report(PACKAGE, criteria=CRITERIA, render_images=[
        {"path": "a.png", "caption": "工作面照度网格（同源报表页）"},
        "b.png",
    ])
    assert "![工作面照度网格（同源报表页）](a.png)" in text
    assert "*图：工作面照度网格（同源报表页）*" in text
    assert "![渲染效果](b.png)" in text


def test_ugr_absent_marks_unevidenced_without_point_line() -> None:
    pkg = copy.deepcopy(PACKAGE)
    pkg["workplane"]["ugr"] = None
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "UGR 观察点：" not in text
    assert "UGR 实测值（报表未含眩光计算页）" in text


def test_markdown_to_docx_with_borders(tmp_path) -> None:
    """Markdown → DOCX（pandoc）：产出文件，且每个表格都补上了边框。"""
    import pytest

    pytest.importorskip("pypandoc")
    from optiflow.report_assembler import markdown_to_docx

    md = assemble_report(PACKAGE, criteria=CRITERIA, generated_on="2026-10-09")
    out = markdown_to_docx(md, tmp_path / "report.docx")
    assert out.exists() and out.stat().st_size > 0

    import docx
    from docx.oxml.ns import qn

    d = docx.Document(str(out))
    assert d.tables, "报告应至少有一个表"
    for table in d.tables:
        assert table._tbl.tblPr.find(qn("w:tblBorders")) is not None, "每个表都应有边框"


# ============================================================ 图件透传（服务层）


def _stub_service(tmp_path, monkeypatch):
    """服务实例 ＋ 被测的 extract 桩（只验透传，不重测抽取）。"""
    from optiflow import service as service_mod
    from optiflow.adapters.dialux import report as report_mod

    monkeypatch.setattr(
        report_mod, "extract",
        lambda path, **kw: {"meta": {}, "workplane": {}, "artifacts": {}, "_missing": []},
    )
    svc = service_mod.PlatformService(service_mod.build_default_registry(tmp_path), project=None)
    return svc


def test_service_passes_render_images_into_report(tmp_path, monkeypatch) -> None:
    """图件要能透到报告里（HTTP 接口原先没这个参数，壳第 4 块演示会缺图）。"""
    svc = _stub_service(tmp_path, monkeypatch)
    img = tmp_path / "render.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4")

    out = svc.assemble_report_pdf(str(pdf), render_images=[str(img)])
    assert out["render_images"] == [str(img)]
    assert str(img) in out["markdown"]
    assert "未取证：渲染图" not in out["markdown"]


def test_service_missing_render_image_fails_with_the_path(tmp_path, monkeypatch) -> None:
    """图件缺失要当场报出是哪一张（对齐 A5-05 的失败诊断口径）。"""
    import pytest

    svc = _stub_service(tmp_path, monkeypatch)
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    missing = tmp_path / "没有这张图.png"

    with pytest.raises(ValueError, match="渲染图不存在"):
        svc.assemble_report_pdf(str(pdf), render_images=[str(missing)])


# ============================================================ HTTP 层


def test_http_assemble_report_reports_missing_file(tmp_path) -> None:
    """报表路径不存在 → 400 与明确错误，不静默。"""
    import json
    import urllib.error
    import urllib.request

    from optiflow.api import serve_in_thread
    from optiflow.service import PlatformService, build_default_registry

    service = PlatformService(build_default_registry(tmp_path), project=None)
    server, _thread, base = serve_in_thread(service, port=0)
    try:
        req = urllib.request.Request(
            f"{base}/assemble-report",
            data=json.dumps({"report_pdf": "/nonexistent/report.pdf"}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                status, payload = resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            status, payload = exc.code, json.loads(exc.read().decode("utf-8"))
        assert status == 400
        assert "不存在" in payload["error"]
    finally:
        server.shutdown()
        server.server_close()


# ============================================================ 灯库接入（队列 D，2026-10-18）
#
# 护栏：只校验、不推荐、不排灯位；未接入/坏档如实标未取证，不编数。

def _write_lamp_lib(tmp_path, items, version="lamp-library-v0"):
    path = tmp_path / "灯库_v0.json"
    path.write_text(json.dumps({"version": version, "items": items}, ensure_ascii=False),
                    encoding="utf-8")
    return str(path)


def test_lamp_check_column_and_status(tmp_path, monkeypatch) -> None:
    """接入点 A·有结果包：sku 命中 → 新增「灯库校验」列逐行标 ✓，状态行给计数。"""
    lib = _write_lamp_lib(tmp_path, [{
        "sku": "200078912", "manufacturer": "Acme", "model": "X", "kind": "point",
        "flux_lm": 4200.0, "power_w": 36.0, "efficacy_lm_w": 124.5,
        "source": "目录册 P12", "notes": ""}])
    monkeypatch.setenv("GUANGSHU_LAMP_LIB", lib)
    text = assemble_report(copy.deepcopy(PACKAGE), criteria=CRITERIA)
    assert "| 依据（选灯反推） | 灯库校验 |" in text
    assert "✓ 库内（Φ 4200 lm／P 36 W）" in text
    assert "灯库校验：✓ 库内 1 行 ／ 库外 0 行" in text
    assert "只校验不推荐、不排灯位" in text
    # 重跑逐字稳定（灯库接入不引入随机性）
    assert text == assemble_report(copy.deepcopy(PACKAGE), criteria=CRITERIA)


def test_lamp_mismatch_and_outside_flagged(tmp_path, monkeypatch) -> None:
    """数值差 >1% 标⚠带两边数；sku 不在库 → 库外（如实，不判错）。"""
    mismatch = _write_lamp_lib(tmp_path, [{
        "sku": "200078912", "flux_lm": 4000.0, "power_w": 36.0,
        "source": "目录册 P12"}])
    monkeypatch.setenv("GUANGSHU_LAMP_LIB", mismatch)
    text = assemble_report(copy.deepcopy(PACKAGE), criteria=CRITERIA)
    assert "⚠ 库内值不符：Φ 库 4000 lm vs 包 4200 lm" in text

    outside = _write_lamp_lib(tmp_path, [{"sku": "别的货号", "flux_lm": 100.0,
                                           "power_w": 10.0, "source": "目录册 P1"}])
    monkeypatch.setenv("GUANGSHU_LAMP_LIB", outside)
    text = assemble_report(copy.deepcopy(PACKAGE), criteria=CRITERIA)
    assert "库外（无据可校）" in text
    assert "灯库校验：✓ 库内 0 行 ／ 库外 1 行" in text


def test_lamp_absent_keeps_old_table_and_marks(tmp_path, monkeypatch) -> None:
    """未接入：表头不加列、内容与旧版同构，只多一行未接入状态（可发现、不打扰）。"""
    # v1 起灯库默认内置，要测「未接入」必须显式关掉（GUANGSHU_LAMP_LIB=off）
    monkeypatch.setenv("GUANGSHU_LAMP_LIB", "off")
    text = assemble_report(copy.deepcopy(PACKAGE), criteria=CRITERIA)
    assert "| 依据（选灯反推） | 灯库校验 |" not in text
    assert "灯库校验：未接入" in text
    assert "需 Φ 72519 lm；配 48×4200＝201600 lm ✓" in text   # 旧依据列逐字不动


def test_lamp_basis_fallback_uses_library_values(tmp_path, monkeypatch) -> None:
    """接入点 B：结果包缺 Φ/P 而库有据 → 依据列改用灯库额定值并标来源。"""
    lib = _write_lamp_lib(tmp_path, [{
        "sku": "200078912", "flux_lm": 4200.0, "power_w": 36.0, "source": "目录册 P12"}])
    monkeypatch.setenv("GUANGSHU_LAMP_LIB", lib)
    pkg = copy.deepcopy(PACKAGE)
    pkg["luminaires"][0].pop("flux_lm")
    pkg["luminaires"][0].pop("power_w")
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "配 48×4200＝201600 lm ✓〔灯库额定Φ＋灯库额定P〕" in text
    assert "P 1728 W > 上限 754.2 W ✗" in text                # 库值参与功率对照
    # 库也补不上 → 仍写未取证（不编数）
    assert "灯库校验：✓ 库内 1 行" in text


def test_lamp_preselect_with_library(tmp_path, monkeypatch) -> None:
    """接入点 A·无灯具列表：灯库预选型＝候选×反推需求，行序不排序、盏数=⌈需Φ÷Φ⌉。"""
    lib = _write_lamp_lib(tmp_path, [
        {"sku": "LMP-A", "manufacturer": "Acme", "model": "Panel-36", "kind": "point",
         "flux_lm": 4200.0, "power_w": 36.0, "efficacy_lm_w": 116.7, "source": "目录册 P12"},
        {"sku": "LMP-B", "manufacturer": "Bee", "model": "Tube-18", "kind": "linear",
         "flux_lm": 1800.0, "power_w": 18.0, "efficacy_lm_w": 100.0, "source": "实测链"},
    ])
    monkeypatch.setenv("GUANGSHU_LAMP_LIB", lib)
    pkg = copy.deepcopy(PACKAGE)
    pkg["luminaires"] = []
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "灯库预选型" in text and "按需最少盏数" in text
    assert "不排序、不推荐、不排灯位" in text
    assert "| 18 盏 |" in text                                # ⌈72519÷4200⌉ = 18
    assert "648 W ≤ 天花板 754.2 W ✓" in text                 # 18×36 ≤ 6.5×116.03
    assert "| 41 盏 |" in text                                # ⌈72519÷1800⌉ = 41
    assert "738 W ≤ 天花板 754.2 W ✓" in text                 # 41×18
    assert "出处：" in text and "目录册 P12" in text           # 证据链进报告


def test_lamp_preselect_without_library_keeps_original(tmp_path, monkeypatch) -> None:
    """无库：保留原未取证行，另标未接入（预选型不硬撑）。"""
    # 同上：显式关闭灯库才等于「无库」
    monkeypatch.setenv("GUANGSHU_LAMP_LIB", "off")
    pkg = copy.deepcopy(PACKAGE)
    pkg["luminaires"] = []
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "> 未取证：结果包中没有可用的灯具列表。" in text
    assert "灯库校验：未接入" in text
    assert "灯库预选型" not in text


def test_lamp_preselect_basis_missing_is_unevidenced(tmp_path, monkeypatch) -> None:
    """缺面积 → 无法比需求：预选型标未取证并说清原因（库在也不编数）。"""
    lib = _write_lamp_lib(tmp_path, [{"sku": "LMP-A", "flux_lm": 4200.0,
                                       "power_w": 36.0, "source": "目录册 P12"}])
    monkeypatch.setenv("GUANGSHU_LAMP_LIB", lib)
    pkg = copy.deepcopy(PACKAGE)
    pkg["luminaires"] = []
    pkg["rooms"] = []
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "灯库预选型：未取证（缺结果包房间面积" in text


def test_lamp_preselect_boundaries(tmp_path, monkeypatch) -> None:
    """边界：单灯通量非正 → 盏数未取证；没给 LPD → 功率对照给占位不给数。"""
    lib = _write_lamp_lib(tmp_path, [{"sku": "LMP-0", "flux_lm": 0, "power_w": 5.0,
                                       "source": "目录册"}])
    monkeypatch.setenv("GUANGSHU_LAMP_LIB", lib)
    crit_no_lpd = copy.deepcopy(CRITERIA)
    scene = crit_no_lpd["scenes"]["meeting_room"]
    scene["criteria"] = [c for c in scene["criteria"] if c["metric"] != "lpd_target"]
    pkg = copy.deepcopy(PACKAGE)
    pkg["luminaires"] = []
    text = assemble_report(pkg, criteria=crit_no_lpd)
    assert "未取证（缺单灯通量）" in text
    assert "—（未给 LPD 上限）" in text


def test_ugr_summary_record_annotated_in_line() -> None:
    """摘要行兜底的 UGR 在报告里标出处，不与眩光块记录混同。"""
    from optiflow.report_assembler import _ugr_point_line

    pkg = {"workplane": {"ugr": [{"point": "摘要", "ugr_max": 12.1, "source": "summary"}]}}
    line = _ugr_point_line(pkg)
    assert line is not None
    assert "摘要 12.1" in line and "摘要行" in line


def test_mixed_cct_displays_range_with_note() -> None:
    """缺陷 2：混色温显示范围＋注记，判定仍按首值。"""
    from optiflow.report_assembler import metrics_rows

    pkg = {"metrics_extra": {"cct_k": 2700.0, "cct_mixed_k": [2700.0, 4000.0]}}
    row = next(r for r in metrics_rows(pkg) if r["key"] == "cct_k")
    assert row["valueText"] == "2700–4000 K（混色温）"
    assert row["value"] == 2700.0


def _rule(metric: str, clause: str, table: str, page_pdf: int, page_print: int, quote: str) -> dict:
    return {"metric": metric, "label": metric, "op": ">=", "value": 1, "unit": "-",
            "standard": "GB/T 50034-2024", "table": table, "clause": clause,
            "page_pdf": page_pdf, "page_print": page_print, "quote": quote,
            "status": "verified"}


def test_standard_block_lists_clause_sources_deduped() -> None:
    """「依据原文」小节：同一条款被多条判据引用只列一次，带页码与条文正文。"""
    from optiflow.report_assembler import _criteria_index, _standard_block

    q532 = "办公建筑照明标准值应符合表 5.3.2 的规定。"
    rules = [
        _rule("illuminance_avg", "5.3.2", "表 5.3.2", 37, 28, q532),
        _rule("ugr", "5.3.2", "表 5.3.2", 37, 28, q532),
        _rule("uniformity_u0", "5.3.2", "表 5.3.2", 37, 28, q532),
        _rule("lpd_target", "6.3.5", "表 6.3.5", 65, 56, "目标值应符合表 6.3.5 的规定。"),
    ]
    text = _standard_block(_criteria_index({"scenes": {"m": {"criteria": rules}}}), None)
    assert "### 依据原文" in text
    assert text.count("**5.3.2 条**") == 1
    assert "**6.3.5 条**" in text
    assert "印刷 28 / PDF 37" in text
    assert q532 in text


def test_standard_block_omits_section_without_clause() -> None:
    """全无条款号时不输出空标题（旧判据表也能跑，不出空小节）。"""
    from optiflow.report_assembler import _criteria_index, _standard_block

    rules = [{"metric": "illuminance_avg", "label": "Ē", "op": ">=", "value": 300,
              "unit": "lx", "standard": "GB/T 50034-2024", "table": "表 5.3.2"}]
    text = _standard_block(_criteria_index({"scenes": {"m": {"criteria": rules}}}), None)
    assert "### 依据原文" not in text


# ---------------------------------------------------------------- 预测 vs 实测

def test_prediction_package_is_labelled_not_measured() -> None:
    """预测包必须写成「预估值」，不能挂在「实测值」表头下。

    这是 2026-11 评审最致命的一类错：report_package v2 的 estimated_lux
    形状与实算包像，不设闸就会被当成 DIALux 实测值读出去。
    """
    pkg = copy.deepcopy(PACKAGE)
    pkg["value_source"] = "estimated"
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "预估值" in text
    assert "| 指标 | 实测值 |" not in text
    assert "算法预估" in text
    assert "不能作为验收或合规依据" in text


def test_real_package_keeps_measured_header() -> None:
    """实算包不能被这道闸误伤：表头仍是「实测值」。"""
    text = assemble_report(copy.deepcopy(PACKAGE), criteria=CRITERIA)
    assert "| 指标 | 实测值 |" in text
    assert "预估值" not in text


def test_room_level_value_source_also_triggers_prediction() -> None:
    """标记落在房间级时同样要拦住（两种包形状都得认）。"""
    pkg = copy.deepcopy(PACKAGE)
    pkg["rooms"][0]["value_source"] = "estimated"
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "预估值" in text

# ---------------------------------------------------------------- 多工作面 / 计算点

# 2026-12-08 用户定的报告口径：「多工作面就是每工作面一个」。数值虚构（红线同前）。
def _multi_package() -> dict:
    pkg = copy.deepcopy(PACKAGE)
    pkg["workplane"] = [
        {"name": "LINEARC_022", "height_m": 0.75, "edge_zone_m": 0.0,
         "illuminance": {"avg_lx": 990.0, "target_lx": 300.0, "uniformity_u0": 0.89,
                          "target_u0": 0.6, "emin_lx": 812.0, "emax_lx": 1050.0,
                          "uniformity_g2": 0.85},
         "ugr": None, "grid": None},
        {"name": "LINEARC_035", "height_m": 0.75, "edge_zone_m": 0.2,
         "illuminance": {"avg_lx": 512.0, "target_lx": 300.0, "uniformity_u0": 0.71,
                          "target_u0": 0.6},
         "ugr": None, "grid": None},
    ]
    return pkg


def test_multi_workplane_emits_one_row_per_workplane() -> None:
    """一格一面：两行、各自的名字 / Ē / U₀；没有合并值。"""
    text = assemble_report(_multi_package(), criteria=CRITERIA)
    rows = [ln for ln in text.splitlines() if ln.startswith("| LINEARC_")]
    assert len(rows) == 2
    assert "LINEARC_022" in rows[0] and "990 lx" in rows[0] and "0.89" in rows[0]
    assert "LINEARC_035" in rows[1] and "512 lx" in rows[1] and "0.71" in rows[1]
    assert "751 lx" not in text          # 990/512 的平均值不该凭空出现
    assert "一格一面" in text
    # 其余四项指标仍在（UGR / Ra / CCT / LPD），且 Ē/U₀ 不在那张表里重复
    lines = text.splitlines()
    head = lines.index("| 指标 | 实测值 | 判据阈值 | 判定 |")
    assert lines[head + 2].startswith("| 统一眩光值 UGR |")
    assert "| 维持平均照度 Ē | 990 lx |" not in text


def test_workplane_rows_data_layer_carries_name_and_own_values() -> None:
    rows = workplane_rows(_multi_package(), CRITERIA)
    assert [r["name"] for r in rows] == ["LINEARC_022", "LINEARC_035"]
    assert [r["avg_lx"] for r in rows] == [990.0, 512.0]
    assert [r["uniformity_u0"] for r in rows] == [0.89, 0.71]
    assert all(r["judged"] == "surface" for r in rows)
    assert rows[0]["avgVerdict"] == "达标" and rows[0]["u0Threshold"] == "≥ 0.6"


def test_single_workplane_table_is_unchanged() -> None:
    """单工作面仍走原来的六项指标表，不出现逐面表头。"""
    text = assemble_report(PACKAGE, criteria=CRITERIA)
    assert "| 指标 | 实测值 | 判据阈值 | 判定 |" in text
    assert "| 工作面 |" not in text
    assert "一格一面" not in text


_POINTS = [
    {"name": "点 A", "illuminance": {"avg_lx": 856.0}, "judged": "point"},
    {"name": "点 B", "illuminance": {"avg_lx": 382.0}, "judged": "point"},
]


def test_point_rows_are_reported_and_carry_no_uniformity() -> None:
    """计算点进报告：只有 E 的一行，行里没有 uniformity 字段。"""
    pkg = copy.deepcopy(PACKAGE)
    pkg["points"] = copy.deepcopy(_POINTS)
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "| 计算点 | E | 判据阈值 | 判定 |" in text
    assert "| 点 A | 856 lx | ≥ 300 lx | 达标 |" in text
    assert "| 点 B | 382 lx | ≥ 300 lx | 达标 |" in text
    assert "不报均匀度" in text
    rows = point_rows(pkg, CRITERIA)
    assert [r["judged"] for r in rows] == ["point", "point"]
    for row in rows:
        assert not any("uniform" in key for key in row), row


def test_report_with_only_points_does_not_fake_a_workplane() -> None:
    """只有点的报表：不崩，Ē / U₀ 如实写未取证，不写成 0。"""
    pkg = copy.deepcopy(PACKAGE)
    pkg.pop("workplane")
    pkg["points"] = [{"name": "点 A", "illuminance": {"avg_lx": 856.0}, "judged": "point"}]
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "| 点 A | 856 lx | ≥ 300 lx | 达标 |" in text
    assert "| 维持平均照度 Ē | 未取证 | ≥ 300 lx | —（无实测值） |" in text
    assert "| 照度均匀度 U₀ | 未取证 | ≥ 0.6 | —（无实测值） |" in text


def test_multi_workplane_does_not_lose_ugr() -> None:
    """UGR 不按面归属：跨面收集后仍取最不利值，逐点标识仍在。"""
    pkg = _multi_package()
    pkg["workplane"][0]["ugr"] = [
        {"point": "计算点 1 (RUG)", "index": "CP1", "ugr_max": 17.4, "target": 19.0},
        {"point": "计算点 2 (RUG)", "index": "CP2", "ugr_max": 12.1},
    ]
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "| 统一眩光值 UGR | 17.4 | ≤ 19 | 达标 |" in text
    assert "CP1 计算点 1 (RUG) 17.4" in text
    assert "UGR 实测值（报表未含眩光计算页）" not in text

# ---------------------------------------------------------------- 假设要印在报告上

def test_package_assumptions_reach_the_report() -> None:
    """结果包带着人话假设（壳侧假设串/算法侧 LayoutPlan.assumptions）→ 报告里有一节。"""
    pkg = copy.deepcopy(PACKAGE)
    pkg["assumptions"] = [
        "空间 R1 未指定层高，按 4.0 m 计算；层高影响房间指数与利用系数，属于可核对的假设",
        "配光按半球朗伯近似",
    ]
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "### 假设（可核对）" in text
    assert "空间 R1 未指定层高，按 4.0 m 计算" in text
    assert "配光按半球朗伯近似" in text


def test_ceil_h_source_default_is_said_out_loud() -> None:
    """解析器标了 ceil_h_source=default → 报告明写层高是假设，用的是哪个值。"""
    pkg = copy.deepcopy(PACKAGE)
    pkg["_meta"] = dict(pkg["meta"], ceil_h_source="default")
    pkg["rooms"] = [{"id": "R1", "area_m2": 116.03, "height_m": 4.0}]
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "层高未提供，按 4 m 假设" in text
    assert "有实测值请重填" in text


def test_disagreeing_ceil_h_sources_say_nothing_rather_than_something_false() -> None:
    """顶层说 caller、_meta 说 default（解析器留下的旧标注）→ 不印假设句。

    2026-12-08 实测出过这种组合：房间按调用方 5.0 m 算，`_meta` 仍写 default。
    照 meta 印「层高未提供」就是一句看起来可核对的假话，比沉默更糟。
    """
    pkg = copy.deepcopy(PACKAGE)
    pkg["ceil_h_source"] = "caller"
    pkg["_meta"] = dict(pkg["meta"], ceil_h_source="default")
    pkg["rooms"] = [{"id": "R1", "area_m2": 116.03, "height_m": 5.0}]
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "假设（可核对）" not in text
    assert "层高未提供" not in text


def test_both_sources_saying_default_is_enough_to_say_it() -> None:
    """顶层与 _meta 都写 default → 照印，高度取房间里的值。"""
    pkg = copy.deepcopy(PACKAGE)
    pkg["ceil_h_source"] = "default"
    pkg["_meta"] = dict(pkg["meta"], ceil_h_source="default")
    pkg["rooms"] = [{"id": "R1", "area_m2": 116.03, "height_m": 4.0}]
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "层高未提供，按 4 m 假设" in text


def test_ceil_h_source_config_does_not_invent_an_assumption() -> None:
    """层高是调用方给的 → 不编一句「按默认值假设」。没有其它假设就整节不出现。"""
    pkg = copy.deepcopy(PACKAGE)
    pkg["_meta"] = dict(pkg["meta"], ceil_h_source="config")
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "假设（可核对）" not in text
    assert "层高未提供" not in text


def test_meta_carried_flag_is_honoured() -> None:
    """结果包的 ``meta.ceil_h_source == "default"`` 也算显式旗标（#113 的口径）。"""
    pkg = copy.deepcopy(PACKAGE)
    pkg["meta"] = dict(pkg["meta"], ceil_h_source="default")
    pkg["rooms"] = [{"id": "R1", "area_m2": 116.03, "height_m": 4.0}]
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "层高未提供，按 4 m 假设" in text


def test_assumptions_alone_do_not_manufacture_a_ceiling_claim() -> None:
    """有假设文本但没有旗标 → 原文照印，但不凭空造一句层高假设。"""
    pkg = copy.deepcopy(PACKAGE)
    pkg["assumptions"] = ["配光按半球朗伯近似"]
    text = assemble_report(pkg, criteria=CRITERIA)
    assert "配光按半球朗伯近似" in text
    assert "层高未提供" not in text


def test_no_assumption_source_means_no_section() -> None:
    """两个来源都没有 → 不加一节空的「假设」（单工作面的输出因此不变）。"""
    text = assemble_report(copy.deepcopy(PACKAGE), criteria=CRITERIA)
    assert "假设（可核对）" not in text
