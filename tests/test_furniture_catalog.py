# -*- coding: utf-8 -*-
"""DIALux 家具库元数据匹配与高度推算测试（494 条实测包围盒 + 无 CSV 兜底 + 208 限图门禁）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from optiflow.furniture_catalog import (
    CATALOG_FILENAME,
    load_furniture_catalog,
    match_furniture_item,
    plan_furniture_from_ir,
)

REAL_CATALOG = Path(r"D:\dev\dialux-furniture-catalog") / CATALOG_FILENAME


def test_real_catalog_load_and_bbox_matching() -> None:
    if not REAL_CATALOG.is_file():
        pytest.skip(f"缺少外置家具库清单：{REAL_CATALOG}")

    cat = load_furniture_catalog(REAL_CATALOG)
    assert cat["catalog_found"] is True
    assert cat["catalog_source"] == "csv"
    assert cat["total_rows"] == 494
    assert cat["indoor_parsed_rows"] >= 150
    assert cat["catalog_sha256"] and len(cat["catalog_sha256"]) == 64

    # 1.4m x 0.75m 会议桌 → 匹配 Tische 类，高度在桌面合理范围 0.68~0.82m
    desk = match_furniture_item(
        {"id": "DESK_1", "room_id": "R1", "bbox": [1.0, 1.0, 2.4, 1.75]},
        cat,
    )
    assert desk["category"] == "table"
    assert desk["match_source"] == "csv"
    assert 0.68 <= desk["height_m"] <= 0.82
    assert desk["skip_calc_surface"] is False

    # 1.2m x 0.45m 储物柜 → 匹配 Schraenke/Regale，高度在柜架范围 0.75~2.30m
    cab = match_furniture_item(
        {"id": "CAB_1", "room_id": "R1", "bbox": [0.0, 0.0, 1.2, 0.45]},
        cat,
        exclude_reason="柜/架（非桌面）",
    )
    assert cab["category"] == "cabinet"
    assert cab["match_source"] == "csv"
    assert 0.75 <= cab["height_m"] <= 2.30
    assert cab["skip_calc_surface"] is True

    # 0.55m x 0.55m 椅子 → 匹配 Stuehle 类
    chair = match_furniture_item(
        {"id": "CHAIR_1", "room_id": "R1", "bbox": [2.0, 2.0, 2.55, 2.55]},
        cat,
    )
    assert chair["category"] == "chair"
    assert chair["match_source"] == "csv"
    assert 0.75 <= chair["height_m"] <= 1.15

    # 0.07m x 1.88m 白板 → 不拿书桌高套白板
    wb = match_furniture_item(
        {"id": "LINEARC_039", "room_id": "R1", "bbox": [11.5, 2.0, 11.57, 3.88]},
        cat,
    )
    assert wb["category"] == "whiteboard"
    assert wb["height_m"] == 1.20
    assert wb["skip_calc_surface"] is True


def test_missing_catalog_falls_back_honestly_without_faking_csv(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.csv"
    cat = load_furniture_catalog(missing)
    assert cat["catalog_found"] is False
    assert cat["catalog_source"] == "geometry_heuristic"
    assert cat["catalog_sha256"] is None
    assert cat["items"] == []

    desk = match_furniture_item(
        {"id": "T1", "room_id": "R1", "bbox": [0.0, 0.0, 1.6, 0.8]},
        cat,
    )
    assert desk["match_source"] == "heuristic"
    assert desk["matched_file"] is None
    assert desk["height_m"] == 0.75


def test_plan_furniture_from_ir_respects_208_fingerprint_gate(tmp_path: Path) -> None:
    missing_csv = tmp_path / "none.csv"
    # 普通 8x6 会议室里的 LINEARC_002（恰好与 208 柜编号冲突）绝不能被误判成柜/架
    ir_8x6 = {
        "storeys": [
            {
                "level": 1,
                "spaces": [
                    {
                        "id": "R86",
                        "name": "小会议室",
                        "polygon": [[0.0, 0.0], [8.0, 0.0], [8.0, 6.0], [0.0, 6.0]],
                        "furniture": [
                            {"id": "LINEARC_002_AABB", "room_id": "R86", "bbox": [2.0, 2.0, 3.8, 2.9]},
                        ],
                    }
                ],
            }
        ]
    }
    plan_8x6 = plan_furniture_from_ir(ir_8x6, catalog_path=missing_csv)
    assert plan_8x6["count"] == 1
    assert plan_8x6["items"][0]["category"] == "table"
    assert plan_8x6["items"][0]["skip_calc_surface"] is False

    # 208 尺寸（11.9 x 8.78）里的 LINEARC_002 正常命中柜/架排除名单
    ir_208 = {
        "storeys": [
            {
                "level": 1,
                "spaces": [
                    {
                        "id": "R208",
                        "name": "208会议室",
                        "polygon": [[0.0, 0.0], [11.9, 0.0], [11.9, 8.78], [0.0, 8.78]],
                        "furniture": [
                            {"id": "LINEARC_002_E4", "room_id": "R208", "bbox": [2.0, 2.0, 3.8, 2.9]},
                        ],
                    }
                ],
            }
        ]
    }
    plan_208 = plan_furniture_from_ir(ir_208, catalog_path=missing_csv)
    assert plan_208["items"][0]["category"] == "cabinet"
    assert plan_208["items"][0]["skip_calc_surface"] is True


def test_missing_catalog_plan_is_honest_geometry_heuristic(tmp_path: Path) -> None:
    """CSV 不存在时计划整体 ok 且诚实标 geometry_heuristic，绝不伪造 catalog 命中。"""
    missing = tmp_path / "no_such_catalog.csv"
    cat = load_furniture_catalog(missing)
    assert cat["catalog_found"] is False
    assert cat["catalog_source"] == "geometry_heuristic"
    assert cat["catalog_sha256"] is None
    assert cat["items"] == []

    ir = {
        "storeys": [
            {
                "level": 1,
                "spaces": [
                    {
                        "id": "R1",
                        "name": "会议室",
                        "polygon": [[0.0, 0.0], [8.0, 0.0], [8.0, 6.0], [0.0, 6.0]],
                        "furniture": [
                            {"id": "DESK_A", "room_id": "R1", "bbox": [1.0, 1.0, 2.4, 1.75]},
                        ],
                    }
                ],
            }
        ]
    }
    plan = plan_furniture_from_ir(ir, catalog_path=missing)
    assert plan["ok"] is True
    assert plan["catalog_source"] == "geometry_heuristic"
    assert plan["catalog_sha256"] is None
    assert plan["count"] == 1
    # 每条家具只能走启发式，绝不能被伪造为 csv 命中
    assert all(item["match_source"] == "heuristic" for item in plan["items"])
    assert all(item["matched_file"] is None for item in plan["items"])


def test_plan_furniture_from_ir_empty_furniture_returns_zero(tmp_path: Path) -> None:
    """空 IR 家具：count == 0 且 items == []，不抛异常。"""
    missing = tmp_path / "none.csv"
    ir = {
        "storeys": [
            {
                "level": 1,
                "spaces": [
                    {
                        "id": "EMPTY_ROOM",
                        "name": "空房",
                        "polygon": [[0.0, 0.0], [6.0, 0.0], [6.0, 4.0], [0.0, 4.0]],
                        "furniture": [],
                    }
                ],
            }
        ]
    }
    plan = plan_furniture_from_ir(ir, catalog_path=missing)
    assert plan["ok"] is True
    assert plan["count"] == 0
    assert plan["items"] == []
    assert plan["by_category"] == {}


def _write_min_catalog(tmp_path: Path) -> Path:
    csv_path = tmp_path / "mini_catalog.csv"
    csv_path.write_text(
        "\n".join(
            [
                "category,dim_source,dim_x_m,dim_y_m,dim_z_m,subcategory,file,name_main",
                "Moebel,parsed,1.4,0.75,0.74,Tische,desk_a.stf,DeskA",
                "Moebel,parsed,0.5,0.5,0.9,Stuehle,chair_a.stf,ChairA",
            ]
        ),
        encoding="utf-8",
    )
    return csv_path


def test_match_furniture_bbox_rotation_and_point_order_independent(tmp_path: Path) -> None:
    """同一矩形以不同点序/角点排列传入，应命中同一最近邻（旋转/顺序无关）。"""
    cat = load_furniture_catalog(_write_min_catalog(tmp_path))
    assert cat["catalog_found"] is True
    assert cat["indoor_parsed_rows"] == 2

    orders = [
        [1.0, 1.0, 2.4, 1.75],
        [2.4, 1.75, 1.0, 1.0],
        [1.0, 1.75, 2.4, 1.0],
        [2.4, 1.0, 1.0, 1.75],
    ]
    results = [match_furniture_item({"id": "X", "bbox": o}, cat) for o in orders]
    files = {r["matched_file"] for r in results}
    cats = {r["category"] for r in results}
    heights = {r["height_m"] for r in results}
    assert files == {"desk_a.stf"}
    assert cats == {"table"}
    assert heights == {0.74}
    # 归一化包围盒也应一致
    bboxes = {tuple(r["bbox"]) for r in results}
    assert bboxes == {(1.0, 1.0, 2.4, 1.75)}


def test_category_keyword_and_height_boundaries_without_csv(tmp_path: Path) -> None:
    """无 CSV 时关键词类别与高度边界：table 0.68~0.82、whiteboard==1.20、cabinet 0.50~2.30。"""
    cat = load_furniture_catalog(tmp_path / "absent.csv")
    assert cat["catalog_source"] == "geometry_heuristic"

    table = match_furniture_item({"id": "DESK", "bbox": [1.0, 1.0, 2.4, 1.75]}, cat)
    assert table["category"] == "table"
    assert 0.68 <= table["height_m"] <= 0.82
    assert table["skip_calc_surface"] is False

    whiteboard = match_furniture_item({"id": "WB_1", "bbox": [0.0, 0.0, 0.07, 1.88]}, cat)
    assert whiteboard["category"] == "whiteboard"
    assert whiteboard["height_m"] == 1.20
    assert whiteboard["skip_calc_surface"] is True

    cabinet = match_furniture_item(
        {"id": "CAB_1", "bbox": [0.0, 0.0, 1.2, 0.45]},
        cat,
        exclude_reason="柜/架（非桌面）",
    )
    assert cabinet["category"] == "cabinet"
    assert 0.50 <= cabinet["height_m"] <= 2.30
    assert cabinet["skip_calc_surface"] is True

    # 关键词驱动：名称含 board 直接判白板；名称含 cabinet 直接判柜
    wb_kw = match_furniture_item({"id": "F1", "name": "whiteboard panel", "bbox": [0.0, 0.0, 1.2, 0.9]}, cat)
    assert wb_kw["category"] == "whiteboard"
    cab_kw = match_furniture_item({"id": "F2", "name": "storage cabinet", "bbox": [0.0, 0.0, 1.2, 0.6]}, cat)
    assert cab_kw["category"] == "cabinet"
    assert 0.50 <= cab_kw["height_m"] <= 2.30

