"""Task 2.4：OptiFlow indoor context merger（interior_context）与 STF 分区挂高/反射比单测。"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import jsonschema
import pytest

from optiflow.adapters.dialux.stf import ir_to_stf
from optiflow.interior_context import (
    extract_room_reflectances,
    merge_interior_context,
    resolve_luminaire_z,
)

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "spec" / "ir.schema.json"


def _base_ir() -> dict:
    return {
        "schema_version": "0.1",
        "project": {"name": "room-512", "source": {"dwg": "a.dxf"}, "units": "m"},
        "storeys": [
            {
                "level": 1,
                "spaces": [
                    {
                        "id": "S1",
                        "name": "主会议室",
                        "ceil_h": 3.18,
                        "polygon": [[0, 0], [10, 0], [10, 8], [0, 8]],
                        "luminaires": [
                            {"symbol": "L-A", "x": 5.0, "y": 4.0, "z": 3.18, "catalog_match": True},
                            {"symbol": "L-B", "x": 1.0, "y": 4.0, "z": 3.18, "catalog_match": True},
                            {
                                "symbol": "L-C",
                                "x": 5.0,
                                "y": 4.0,
                                "z": 2.45,
                                "z_override": True,
                                "catalog_match": True,
                            },
                        ],
                        "furniture": [{"id": "F1", "room_id": "S1", "polygon": [[3, 3], [7, 3], [7, 5], [3, 5]], "bbox": [3, 3, 7, 5], "area_m2": 8.0, "kind": "table", "height_m": 0.75, "rotation": 0.0, "confidence": 0.9}],
                    }
                ],
            }
        ],
    }


def test_merge_flat_interior_context_nested_zones_and_immutability() -> None:
    ir = _base_ir()
    snapshot = copy.deepcopy(ir)

    interior = {
        "openings": [
            {"name": "西窗1", "kind": "window", "center": [0.0, 4.0], "width_m": 2.0, "height": 1.8, "reflectance": 0.04, "opaque": True}
        ],
        "ceiling_zones": [
            # 外大区 3.18m，内嵌套小区 2.76m → (5.0, 4.0) 命中嵌套，按面积最小取 2.76m
            {"id": "Z_OUTER", "polygon": [[0, 0], [10, 0], [10, 8], [0, 8]], "height_m": 3.18},
            {"id": "Z_INNER", "polygon": [[3, 2], [7, 2], [7, 6], [3, 6]], "height_m": 2.76},
        ],
        "surface_reflectances": {
            "ceiling": 0.72,
            "wall": 0.50,
            "floor": 0.22,
            "window_no_daylight": 0.04,
        },
        "furniture": [
            {"id": "F1", "room_id": "S1", "polygon": [[3, 3], [7, 3], [7, 5], [3, 5]], "bbox": [3, 3, 7, 5], "area_m2": 8.0, "kind": "table", "height_m": 0.75, "rotation": 0.0, "confidence": 0.9},
            {"id": "F_EXTRA", "room_id": "S1", "polygon": [[1, 1], [2, 1], [2, 2], [1, 2]], "bbox": [1, 1, 2, 2], "area_m2": 1.0, "kind": "desk", "height_m": 0.75, "rotation": 0.0, "confidence": 0.8},
        ],
    }

    merged = merge_interior_context(ir, interior)
    assert ir == snapshot  # 不得原地修改调用方传入的 IR

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.validate(instance=merged, schema=schema)

    sp = merged["storeys"][0]["spaces"][0]
    assert len(sp["openings"]) == 1
    assert len(sp["furniture"]) == 2  # F1 不重复追加
    lums = sp["luminaires"]
    assert lums[0]["z"] == pytest.approx(2.76)
    assert lums[0]["ceiling_zone_id"] == "Z_INNER"
    assert lums[1]["z"] == pytest.approx(3.18)
    assert lums[1]["ceiling_zone_id"] == "Z_OUTER"
    assert lums[2]["z"] == pytest.approx(2.45)  # z_override 优先

    refl = extract_room_reflectances(sp)
    assert refl["ceiling"] == pytest.approx(0.72)
    assert refl["wall"] == pytest.approx(0.50)
    assert refl["floor"] == pytest.approx(0.22)
    assert refl["window_no_daylight"] == pytest.approx(0.04)

    stf_text = ir_to_stf(merged)
    assert "R_Ceiling=0.72" in stf_text
    assert "R_Wall=0.5" in stf_text
    assert "R_Floor=0.22" in stf_text
    assert "Lum1.Pos=5 4 2.76" in stf_text
    assert "Lum2.Pos=1 4 3.18" in stf_text
    assert "Lum3.Pos=5 4 2.45" in stf_text


def test_merge_multi_room_mapping_and_validation_errors() -> None:
    ir = _base_ir()
    ir["storeys"][0]["spaces"].append(
        {"id": "S2", "name": "走廊", "ceil_h": 2.6, "polygon": [[10, 0], [12, 0], [12, 8], [10, 8]], "luminaires": [{"symbol": "C", "x": 11, "y": 4, "z": 2.6, "catalog_match": True}]}
    )
    merged = merge_interior_context(
        ir,
        {
            "spaces": {
                "S2": {
                    "surface_reflectances": {"ceiling": 0.65},
                    "ceiling_zones": [{"id": "CORR", "polygon": [[10, 0], [12, 0], [12, 8], [10, 8]], "height_m": 2.4}],
                }
            }
        },
    )
    s1 = merged["storeys"][0]["spaces"][0]
    s2 = merged["storeys"][0]["spaces"][1]
    assert "surface_reflectances" not in s1
    assert s2["luminaires"][0]["z"] == pytest.approx(2.4)
    assert s2["surface_reflectances"]["ceiling"] == pytest.approx(0.65)

    with pytest.raises(ValueError, match=r"\[0, 1\]"):
        merge_interior_context(_base_ir(), {"surface_reflectances": {"ceiling": 1.2}})
    with pytest.raises(ValueError, match="> 0"):
        merge_interior_context(_base_ir(), {"ceiling_zones": [{"polygon": [[0, 0], [2, 0], [2, 2], [0, 2]], "height_m": -0.5}]})


def test_resolve_luminaire_z_boundary_fallback() -> None:
    space = {
        "ceiling_zones": [{"id": "Z1", "polygon": [[0, 0], [4, 0], [4, 4], [0, 4]], "height_m": 2.76}]
    }
    assert resolve_luminaire_z({"x": 0.0, "y": 2.0, "z": 3.0}, space, 3.0) == (2.76, "Z1")
    assert resolve_luminaire_z({"x": 8.0, "y": 2.0, "z": 3.0}, space, 3.0) == (3.0, None)
    assert resolve_luminaire_z({"x": 8.0, "y": 2.0, "z": 0}, space, 3.1) == (3.1, None)
