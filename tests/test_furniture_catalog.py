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
