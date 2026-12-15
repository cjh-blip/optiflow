# -*- coding: utf-8 -*-
"""Task 2 (OF)：494 条内置家具库 + 3tier-v1 三档落位规划（B → A → Cuboid）测试。"""
from __future__ import annotations

import hashlib
import math
from pathlib import Path

import pytest

import optiflow.furniture_catalog as fc
from optiflow.furniture_catalog import (
    BUILTIN_CATALOG_SHA256,
    CATALOG_FILENAME,
    SCHEMA_VERSION,
    TIER_A,
    TIER_B,
    TIER_CUBOID,
    load_all_catalog_entries,
    load_builtin_catalog,
    load_furniture_catalog,
    match_furniture_item,
    plan_furniture_from_ir,
)

VALID_UI_CATEGORIES = frozenset({"办公家具", "家居家具", "卫生间", "店面設計", "外部規劃", "道路規劃", "其他"})
REAL_CATALOG = Path(r"D:\dev\dialux-furniture-catalog") / CATALOG_FILENAME


def test_builtin_catalog_has_all_494_entries_and_exact_ui_names() -> None:
    all_entries = load_all_catalog_entries()
    assert len(all_entries) == 494
    for row in all_entries:
        assert row["category"]
        assert row["file"].endswith(".m3d")
        assert row["ui_category"] in VALID_UI_CATEGORIES
        assert row["ui_name"]

    cat = load_builtin_catalog()
    assert cat["catalog_found"] is True
    assert cat["catalog_source"] == "builtin"
    assert cat["catalog_path"] is None
    assert cat["catalog_sha256"] == BUILTIN_CATALOG_SHA256
    assert len(cat["catalog_sha256"]) == 64
    assert cat["total_rows"] == 494
    assert cat["indoor_parsed_rows"] == 171
    assert len(cat["items"]) == 171

    if REAL_CATALOG.is_file():
        disk_sha = hashlib.sha256(REAL_CATALOG.read_bytes()).hexdigest()
        assert disk_sha == BUILTIN_CATALOG_SHA256
        csv_cat = load_furniture_catalog(REAL_CATALOG)
        assert csv_cat["total_rows"] == 494
        assert csv_cat["indoor_parsed_rows"] == cat["indoor_parsed_rows"]
        csv_keys = {(i["category"], i["subcategory"], i["file"], i["ui_category"], i["ui_name"]) for i in csv_cat["items"]}
        builtin_keys = {(i["category"], i["subcategory"], i["file"], i["ui_category"], i["ui_name"]) for i in cat["items"]}
        assert csv_keys == builtin_keys


def test_packaged_mode_without_external_csv_uses_builtin_catalog(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """模拟打包版运行环境（无外置 CSV）：默认调用自动使用内置 494 条清单，不降级为全 Cuboid。"""
    monkeypatch.setattr(fc, "resolve_catalog_path", lambda explicit=None: None)

    cat = load_furniture_catalog()
    assert cat["catalog_found"] is True
    assert cat["catalog_source"] == "builtin"
    assert cat["total_rows"] == 494

    # allow_builtin=False 时诚实返回启发式
    disabled = load_furniture_catalog(allow_builtin=False)
    assert disabled["catalog_found"] is False
    assert disabled["catalog_source"] == "geometry_heuristic"

    # 显式传入不存在路径时绝不假冒命中内置库
    missing = load_furniture_catalog(tmp_path / "missing.csv")
    assert missing["catalog_found"] is False
    assert missing["catalog_source"] == "geometry_heuristic"


def test_tier_b_exact_ui_category_name_rotation_and_target_dims() -> None:
    cat = load_builtin_catalog()

    # 横放书桌 (1.40 X x 0.75 Y) 与竖放书桌 (0.75 X x 1.40 Y) 应命中同一模型且旋转相差 90°
    desk_h = match_furniture_item({"id": "D_H", "room_id": "R1", "bbox": [1.0, 2.0, 2.4, 2.75]}, cat)
    desk_v = match_furniture_item({"id": "D_V", "room_id": "R1", "bbox": [1.0, 2.0, 1.75, 3.4]}, cat)

    for rec in (desk_h, desk_v):
        assert rec["tier"] == TIER_B
        assert rec["placement_mode"] == "catalog"
        assert rec["fallback_chain"] == [TIER_B, TIER_CUBOID]
        assert rec["match_source"] == "builtin"
        ce = rec["catalog_entry"]
        assert ce is not None
        assert ce["ui_category"] in VALID_UI_CATEGORIES
        assert ce["ui_name"] and ce["search_query"] == ce["ui_name"]
        assert ce["file"] == rec["matched_file"]

    assert desk_h["matched_file"] == desk_v["matched_file"]
    assert {desk_h["rotation_z_deg"], desk_v["rotation_z_deg"]} == {0.0, 90.0}
    # 旋转 90° 时局部尺寸 X/Y 互换，确保旋转后世界包围盒仍等于 width_m x length_m
    for rec in (desk_h, desk_v):
        sx, sy, sz = rec["target_dims_m"]
        assert sz == rec["height_m"]
        if rec["rotation_z_deg"] == 90.0:
            assert (sx, sy) == (rec["length_m"], rec["width_m"])
        else:
            assert (sx, sy) == (rec["width_m"], rec["length_m"])
    assert desk_h["center_m"] == [1.7, 2.375, 0.0]

    # 显式角度规范化（-90 -> 270.0）与底标高 base_z_m 透传
    rotated = match_furniture_item(
        {"id": "D_ROT", "room_id": "R1", "bbox": [0.0, 0.0, 1.4, 0.8], "rotation_z_deg": -90, "base_z_m": 0.15},
        cat,
    )
    assert rotated["rotation_z_deg"] == 270.0
    assert rotated["center_m"] == [0.7, 0.4, 0.15]
    assert rotated["target_dims_m"] == [0.8, 1.4, rotated["height_m"]]

    # 覆盖多个室内品类：床 / 沙发 / 办公椅 / 柜
    bed = match_furniture_item({"id": "BED_1", "name": "主卧床", "bbox": [0.0, 0.0, 2.08, 2.08]}, cat)
    assert bed["tier"] == TIER_B
    assert bed["catalog_entry"]["ui_category"] == "家居家具"
    assert "床" in bed["catalog_entry"]["ui_name"]

    sofa = match_furniture_item({"id": "SOFA_1", "name": "沙发", "bbox": [0.0, 0.0, 0.91, 0.90]}, cat)
    assert sofa["tier"] == TIER_B
    assert sofa["catalog_entry"]["ui_category"] == "家居家具"
    assert "沙发" in sofa["catalog_entry"]["ui_name"]

    chair = match_furniture_item({"id": "CHAIR_1", "bbox": [0.0, 0.0, 0.57, 0.57]}, cat)
    assert chair["tier"] == TIER_B
    assert chair["catalog_entry"]["ui_category"] == "办公家具"
    assert chair["catalog_entry"]["ui_name"] == "办公椅 2"


def test_tier_b_priority_and_tier_a_3ds_fallback(tmp_path: Path) -> None:
    cat = load_builtin_catalog()
    desk_3ds = tmp_path / "DESK_1.3ds"
    desk_3ds.write_bytes(b"3ds-stub")
    wb_3ds = tmp_path / "T039.3ds"
    wb_3ds.write_bytes(b"3ds-stub")
    giant_3ds = tmp_path / "GIANT.3ds"
    giant_3ds.write_bytes(b"3ds-stub")
    not_3ds = tmp_path / "bad.txt"
    not_3ds.write_text("not a 3ds", encoding="utf-8")

    # 1) B 优先：同时命中内置库和 .3ds 时，主档为 B，fallback_chain 为 [B, A, Cuboid]
    desk = match_furniture_item(
        {"id": "DESK_1", "room_id": "R1", "bbox": [0.0, 0.0, 1.4, 0.8], "model_3ds_path": str(desk_3ds)},
        cat,
    )
    assert desk["tier"] == TIER_B
    assert desk["placement_mode"] == "catalog"
    assert desk["fallback_chain"] == [TIER_B, TIER_A, TIER_CUBOID]
    assert desk["catalog_entry"] is not None
    assert desk["model_3ds_path"] == str(desk_3ds.resolve())

    # 2) prefer_3ds=True 时允许 A 优先并保留 B/Cuboid 兜底链
    desk_pref = match_furniture_item(
        {"id": "DESK_1", "room_id": "R1", "bbox": [0.0, 0.0, 1.4, 0.8], "model_3ds_path": str(desk_3ds), "prefer_3ds": True},
        cat,
    )
    assert desk_pref["tier"] == TIER_A
    assert desk_pref["placement_mode"] == "import_3ds"
    assert desk_pref["fallback_chain"] == [TIER_A, TIER_B, TIER_CUBOID]

    # 3) 白板无 Tier B，命中 .3ds -> Tier A
    wb = match_furniture_item(
        {"id": "LINEARC_039", "room_id": "R1", "bbox": [0.0, 0.0, 0.07, 1.88], "model_3ds_path": str(wb_3ds)},
        cat,
    )
    assert wb["tier"] == TIER_A
    assert wb["placement_mode"] == "import_3ds"
    assert wb["fallback_chain"] == [TIER_A, TIER_CUBOID]
    assert wb["catalog_entry"] is None
    assert wb["model_3ds_path"] == str(wb_3ds.resolve())

    # 4) 超大异形桌（score > max_tier_b_score）+ 有效 .3ds -> 降级到 Tier A
    giant = match_furniture_item(
        {"id": "GIANT", "room_id": "R1", "bbox": [0.0, 0.0, 12.0, 5.0], "model_3ds_path": str(giant_3ds)},
        cat,
    )
    assert giant["tier"] == TIER_A
    assert giant["fallback_chain"] == [TIER_A, TIER_CUBOID]
    assert giant["catalog_entry"] is None

    # 5) 假路径或非 .3ds 扩展名绝不伪造 Tier A
    fake_wb = match_furniture_item(
        {"id": "WB_FAKE", "room_id": "R1", "bbox": [0.0, 0.0, 0.07, 1.88], "model_3ds_path": str(tmp_path / "missing.3ds")},
        cat,
    )
    assert fake_wb["tier"] == TIER_CUBOID
    assert fake_wb["model_3ds_path"] is None

    bad_ext = match_furniture_item(
        {"id": "WB_TXT", "room_id": "R1", "bbox": [0.0, 0.0, 0.07, 1.88], "model_3ds_path": str(not_3ds)},
        cat,
    )
    assert bad_ext["tier"] == TIER_CUBOID
    assert bad_ext["model_3ds_path"] is None


def test_cuboid_fallback_and_mixed_tier_plan_from_ir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(fc, "resolve_catalog_path", lambda explicit=None: None)
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    (model_dir / "T039.3ds").write_bytes(b"3ds-wb")

    ir = {
        "storeys": [
            {
                "level": 1,
                "spaces": [
                    {
                        "id": "R1",
                        "name": "会议室",
                        "polygon": [[0.0, 0.0], [10.0, 0.0], [10.0, 8.0], [0.0, 8.0]],
                        "furniture": [
                            {"id": "DESK_1", "room_id": "R1", "bbox": [1.0, 1.0, 2.4, 1.8]},
                            {"id": "LINEARC_039_E4", "room_id": "R1", "bbox": [9.5, 2.0, 9.57, 3.88]},
                            {"id": "WB_NO_3DS", "room_id": "R1", "bbox": [0.1, 2.0, 0.17, 3.88]},
                            {"id": "HUGE_STAGE", "room_id": "R1", "bbox": [0.0, 0.0, 12.0, 5.0]},
                        ],
                    }
                ],
            }
        ]
    }
    plan = plan_furniture_from_ir(ir, model_dir=model_dir)
    assert plan["ok"] is True
    assert plan["schema_version"] == SCHEMA_VERSION
    assert plan["catalog_source"] == "builtin"
    assert plan["catalog_total_rows"] == 494
    assert plan["count"] == 4
    assert plan["by_tier"] == {TIER_B: 1, TIER_A: 1, TIER_CUBOID: 2}
    assert sum(plan["by_tier"].values()) == plan["count"]

    by_id = {it["id"]: it for it in plan["items"]}
    assert by_id["DESK_1"]["tier"] == TIER_B
    assert by_id["LINEARC_039_E4"]["tier"] == TIER_A
    assert by_id["LINEARC_039_E4"]["model_3ds_path"].endswith("T039.3ds")
    assert by_id["WB_NO_3DS"]["tier"] == TIER_CUBOID
    assert by_id["HUGE_STAGE"]["tier"] == TIER_CUBOID
    assert "score=" in by_id["HUGE_STAGE"]["tier_reason"]

    # 显式缺失 CSV + model_map -> A 兜底与 Cuboid 兜底并存
    desk_3ds = tmp_path / "desk_override.3ds"
    desk_3ds.write_bytes(b"3ds-desk")
    plan_missing = plan_furniture_from_ir(
        ir,
        catalog_path=tmp_path / "absent.csv",
        model_map={"DESK_1": desk_3ds},
    )
    assert plan_missing["catalog_source"] == "geometry_heuristic"
    assert plan_missing["by_tier"] == {TIER_B: 0, TIER_A: 1, TIER_CUBOID: 3}
    by_id_m = {it["id"]: it for it in plan_missing["items"]}
    assert by_id_m["DESK_1"]["tier"] == TIER_A
    assert by_id_m["DESK_1"]["fallback_chain"] == [TIER_A, TIER_CUBOID]


def _reconstruct_world_bbox(rec: dict) -> list[float]:
    px, py, _ = rec["placement_pos_m"]
    sx, sy, _ = rec["target_dims_m"]
    fx, fy = rec["pivot_frac_xy"]
    rad = math.radians(rec["rotation_z_deg"])
    c, s = math.cos(rad), math.sin(rad)
    xs, ys = [], []
    for lx in ((fx - 0.5) * sx, (fx + 0.5) * sx):
        for ly in ((fy - 0.5) * sy, (fy + 0.5) * sy):
            xs.append(px + lx * c - ly * s)
            ys.append(py + lx * s + ly * c)
    return [min(xs), min(ys), max(xs), max(ys)]


def test_acis_transform_pivot_compensation_4way_cabinet_and_whiteboard_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 .m3d ACIS 变换尺寸、偏心模型 placement_pos_m 质心对齐、四向柜朝向及 039 桌子防误判。"""
    monkeypatch.setattr(fc, "resolve_catalog_path", lambda explicit=None: None)
    room_poly = [[0.0, 0.0], [12.0, 0.0], [12.0, 8.0], [0.0, 8.0]]
    ir = {
        "storeys": [
            {
                "level": 1,
                "spaces": [
                    {
                        "id": "R208",
                        "name": "主室",
                        "polygon": room_poly,
                        "furniture": [
                            {"id": "LINEARC_001_E4", "room_id": "R208", "bbox": [11.55, 4.0, 12.0, 5.0]},  # 东墙柜
                            {"id": "LINEARC_006_E6", "room_id": "R208", "bbox": [8.0, 7.55, 9.0, 8.0]},   # 北墙柜
                            {"id": "LINEARC_012_E5", "room_id": "R208", "bbox": [0.0, 4.0, 0.45, 5.0]},   # 西墙柜
                            {"id": "CAB_SOUTH", "room_id": "R208", "bbox": [4.0, 0.0, 5.0, 0.45]},        # 南墙柜
                            {"id": "LINEARC_022_E6", "room_id": "R208", "bbox": [3.9, 4.65, 9.2, 6.95]},  # 桌子P4+P1
                            {"id": "DESK_CENTERED", "room_id": "R208", "bbox": [3.44, 1.85, 4.84, 2.6]},
                            {"id": "LINEARC_039_E4_400A", "room_id": "R208", "bbox": [3.44, 1.85, 4.84, 2.6]},
                            {"id": "LINEARC_045_WB", "room_id": "R208", "bbox": [11.5, 0.91, 11.57, 2.79]},
                        ],
                    }
                ],
            }
        ]
    }
    plan = plan_furniture_from_ir(ir)
    by_id = {it["id"]: it for it in plan["items"]}

    # 1) Tisch_P4+P1 ACIS 变换后局部尺寸 (1.6, 3.6, 0.75) -> 横向会议桌需转 90° 且局部 X/Y 互换为 [2.3, 5.3, 0.75]
    big = by_id["LINEARC_022_E6"]
    assert big["catalog_entry"]["ui_name"] == "桌子P4+P1"
    assert big["catalog_dims_m"][:2] == [1.6, 3.6]
    assert big["rotation_z_deg"] == 90.0
    assert big["target_dims_m"] == [2.3, 5.3, 0.75]
    assert big["placement_pos_m"] == [9.2, 4.65, 0.0]

    # 2) 四向靠墙柜：北=0° / 西=90° / 南=180° / 东=270°，且 placement_pos_m 复原世界包围盒误差 < 1mm
    assert by_id["LINEARC_006_E6"]["rotation_z_deg"] == 0.0
    assert by_id["LINEARC_012_E5"]["rotation_z_deg"] == 90.0
    assert by_id["CAB_SOUTH"]["rotation_z_deg"] == 180.0
    assert by_id["LINEARC_001_E4"]["rotation_z_deg"] == 270.0
    for fid in ("LINEARC_001_E4", "LINEARC_006_E6", "LINEARC_012_E5", "CAB_SOUTH", "LINEARC_022_E6"):
        rec = by_id[fid]
        rb = _reconstruct_world_bbox(rec)
        assert max(abs(a - b) for a, b in zip(rb, rec["bbox"])) < 1e-3, fid

    # 3) 质心居中桌（140x80_delta）placement_pos_m == center_m
    desk = by_id["DESK_CENTERED"]
    assert desk["placement_pos_m"] == desk["center_m"]

    # 4) 短号 039 若是 1.4x0.75 书桌，不得被旧 NON_DESK_LINEARC 误判为白板
    desk039 = by_id["LINEARC_039_E4_400A"]
    assert desk039["category"] == "table"
    assert desk039["tier"] == TIER_B
    assert by_id["LINEARC_045_WB"]["category"] == "whiteboard"
