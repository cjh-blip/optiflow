"""Task 2.1：评估计划自动生成（`evaluation_mode` + 坐席 UGR 观察点 + 全室标准网格）单测。"""
from __future__ import annotations

import math

from optiflow.eval_plan import build_eval_plan
from optiflow.geometry import point_in_polygon


def _rect_poly(x0: float, y0: float, x1: float, y1: float) -> list[list[float]]:
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def _circle_poly(cx: float, cy: float, r: float, n: int = 16) -> list[list[float]]:
    return [
        [cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n)]
        for i in range(n)
    ]


def _make_ir(furniture: list[dict], room_w: float = 10.0, room_h: float = 8.0) -> dict:
    return {
        "storeys": [{
            "name": "1F",
            "spaces": [{
                "id": "ROOM_1",
                "name": "ROOM_1",
                "polygon": _rect_poly(0.0, 0.0, room_w, room_h),
                "luminaires": [{"id": "L1", "x": 2.0, "y": 2.0, "z": 3.2}],
                "furniture": furniture,
            }],
        }]
    }


def test_large_rect_table_height_ugr_points_and_room_grid() -> None:
    """≥4.5 m² 矩形桌进 surfaces、带真实 height_m，并生成房内桌外坐席 UGR 点与固定网格。"""
    tbl_poly = _rect_poly(2.5, 2.5, 7.5, 4.5)  # 5.0 x 2.0 = 10 m²
    ir = _make_ir([{
        "id": "DESK_CONF",
        "polygon": tbl_poly,
        "bbox": [2.5, 2.5, 7.5, 4.5],
        "area_m2": 10.0,
        "height_m": 0.80,
        "rotation": 0.0,
    }])

    plan = build_eval_plan(ir)
    assert plan["summary"]["surface_count"] == 1
    assert plan["summary"]["ask_count"] == 0
    s = plan["surfaces"][0]
    assert s["z"] == 0.80
    assert s["rx"] == 0.0 and s["sx"] == 5.0 and s["sy"] == 2.0

    ugrs = plan["ugr_points"]
    assert len(ugrs) >= 4
    room_poly = ir["storeys"][0]["spaces"][0]["polygon"]
    for u in ugrs:
        assert u["z"] == 1.2
        assert point_in_polygon(u["x"], u["y"], room_poly)
        assert not (2.5 <= u["x"] <= 7.5 and 2.5 <= u["y"] <= 4.5)

    assert plan["room_grid"] is not None
    assert plan["room_grid"]["point_count"] > 0
    assert plan["room_grid"]["height_m"] == 0.75


def test_l_shaped_table_interior_point_stays_inside_polygon() -> None:
    """L 形凹多边形桌进 points，代表点严格落在多边形内（绝不落到凹角空气里）。"""
    l_poly = [
        [1.0, 1.0], [3.0, 1.0], [3.0, 1.5],
        [1.5, 1.5], [1.5, 3.0], [1.0, 3.0],
    ]
    ir = _make_ir([{
        "id": "DESK_L",
        "polygon": l_poly,
        "bbox": [1.0, 1.0, 3.0, 3.0],
        "height_m": 0.75,
        "rotation": 0.0,
    }])

    plan = build_eval_plan(ir)
    assert plan["summary"]["surface_count"] == 0
    assert plan["summary"]["point_count"] == 1
    pt = plan["points"][0]
    assert pt["judged"] == "point"
    assert point_in_polygon(pt["x"], pt["y"], l_poly)


def test_round_table_asks_and_unanswered_degrades_to_point() -> None:
    """3.1 m² 圆桌默认进 ask；未确认直接执行严格降级为 point 且不升面；用户确认可转 surface。"""
    r_poly = _circle_poly(5.0, 4.0, 1.0, n=16)  # ~3.06 m²
    ir = _make_ir([{
        "id": "ROUND_TBL",
        "polygon": r_poly,
        "bbox": [4.0, 3.0, 6.0, 5.0],
        "height_m": 0.76,
    }])

    p_ask = build_eval_plan(ir)
    assert len(p_ask["asks"]) == 1
    assert "多盖" in p_ask["asks"][0]["question"]
    assert p_ask["surfaces"] == [] and p_ask["points"] == []

    p_fallback = build_eval_plan(ir, resolve_unanswered="point")
    assert p_fallback["asks"] == []
    assert p_fallback["surfaces"] == []
    assert len(p_fallback["points"]) == 1
    assert p_fallback["points"][0]["purpose_unconfirmed"] is True
    assert "用途未确认" in p_fallback["points"][0]["note"]

    p_user_surf = build_eval_plan(ir, answers={"ROUND_TBL": "surface"})
    assert p_user_surf["asks"] == []
    assert len(p_user_surf["surfaces"]) == 1
    assert p_user_surf["surfaces"][0]["z"] == 0.76


def test_video_conference_generates_vertical_surfaces() -> None:
    tbl_poly = _rect_poly(2.5, 2.5, 7.5, 4.5)
    ir = _make_ir([{
        "id": "DESK_VC",
        "polygon": tbl_poly,
        "bbox": [2.5, 2.5, 7.5, 4.5],
        "height_m": 0.75,
    }])
    plan = build_eval_plan(ir, room_type="video_conference")
    assert len(plan["vertical_surfaces"]) == 2
    assert all(v["rx"] == 90.0 for v in plan["vertical_surfaces"])
