"""Task 3.2：.evo 内 LuminaireElement Z 坐标存储机制只读实证测试（结案 z=0 vs z=4.0 待查项）。"""
from __future__ import annotations

import re
import struct
import zipfile
from pathlib import Path
from typing import Dict, List, Set

import pytest

_EVO_CD64 = Path(r"D:\homework\optiflow-app\standalone\runs\run-cd64e714ee\artifacts\room.evo")
_EVO_0172 = Path(r"D:\homework\optiflow-app\standalone\runs\run-0172a8f813\artifacts\room.evo")
_EVO_4M_ARR = Path(r"D:\光枢\02_真机与DIALux\DIALux重建资产_20260910\room_4m.evo")
_EVO_E2E_ARR = Path(r"D:\光枢\02_真机与DIALux\真机产物_e2e_B\room.evo")


def _parse_step_entities(dat_text: str) -> Dict[str, str]:
    return {
        m.group(1): m.group(2)
        for m in re.finditer(r"^(#\d+)\s*=\s*(.+?);", dat_text, flags=re.MULTILINE)
    }


def _coord_z(expr: str) -> float:
    m = re.search(r"CoordSys3D\s*\(\(([^)]+)\)", expr)
    assert m, f"找不到 CoordSys3D 坐标：{expr}"
    return float(m.group(1).split(",")[2])


def _extract_z_facts(evo_path: Path) -> Dict[str, object]:
    with zipfile.ZipFile(evo_path, "r") as zf:
        dat = zf.read("Project/ProjectData/ProjectData.dat").decode("utf-8", errors="replace")
        sg = zf.read("Project/ScenegraphScene") if "Project/ScenegraphScene" in zf.namelist() else b""
    ents = _parse_step_entities(dat)
    lum_zs: Set[float] = set()
    arr_zs: Set[float] = set()
    lum_count = 0
    for expr in ents.values():
        if expr.startswith("LuminaireElement ("):
            lum_count += 1
            for ref in re.findall(r"#\d+", expr):
                if ref in ents and ents[ref].startswith("CoordSys3D"):
                    lum_zs.add(round(_coord_z(ents[ref]), 4))
                    break
        elif expr.startswith("LuminaireArrangement ("):
            for ref in re.findall(r"#\d+", expr):
                if ref in ents and ents[ref].startswith("CoordSys3D"):
                    arr_zs.add(round(_coord_z(ents[ref]), 4))
                    break
    return {
        "lum_count": lum_count,
        "lum_zs": sorted(lum_zs),
        "arr_zs": sorted(arr_zs),
        "sg": sg,
    }


def _has_float64(blob: bytes, target: float) -> bool:
    needle = struct.pack("<d", target)
    return needle in blob


def test_stf_route_evo_stores_world_z_directly_on_luminaire_elements() -> None:
    """D1 STF 导入通道：无 LuminaireArrangement，28 盏灯各自 CoordSys3D 直接存绝对挂高 3.98 m。"""
    if not _EVO_CD64.is_file() or not _EVO_0172.is_file():
        pytest.skip("本机缺少 208 真实 .evo 测试资产")

    for evo in (_EVO_CD64, _EVO_0172):
        facts = _extract_z_facts(evo)
        assert facts["lum_count"] == 28
        assert facts["arr_zs"] == []
        assert facts["lum_zs"] == [3.98]
        assert _has_float64(facts["sg"], 3.98)


def test_arrangement_route_evo_stores_local_zero_z_under_arrangement_origin() -> None:
    """排布通道实证：LuminaireElement 存局部 z=0.0，真世界高度 4.0 存在父 LuminaireArrangement 原点上。"""
    existing: List[Path] = [p for p in (_EVO_4M_ARR, _EVO_E2E_ARR) if p.is_file()]
    if not existing:
        pytest.skip("本机缺少排布通道 .evo 参考资产")

    for evo in existing:
        facts = _extract_z_facts(evo)
        assert facts["lum_count"] > 0
        assert facts["lum_zs"] == [0.0]
        assert facts["arr_zs"] == [4.0]
        assert _has_float64(facts["sg"], 4.0)
