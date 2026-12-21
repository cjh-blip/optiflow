"""D2-A `.evo` 容器 STEP 毫秒级快检单测 + 真实工程对账。"""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from optiflow.adapters.dialux.evo_container import (
    QuantityMismatch,
    inspect_evo_container,
    verify_evo_against_plan,
)

_REAL_RUN_DIR = Path(r"D:\homework\optiflow-app\standalone\runs\run-cd64e714ee\artifacts")
_REAL_EVOS = [
    Path(r"D:\homework\optiflow-app\standalone\runs\run-cd64e714ee\artifacts\room.evo"),
    Path(r"D:\homework\optiflow-app\standalone\runs\run-4ede9ce64c\artifacts\room.evo"),
    Path(r"D:\homework\optiflow-app\standalone\runs\run-0172a8f813\artifacts\room.evo"),
    Path(r"D:\光枢\02_真机与DIALux\DIALux重建资产_20260910\208_rebuilt_trial.evo"),
    Path(r"D:\光枢\02_真机与DIALux\DIALux重建资产_20260910\room_4m.evo"),
]
_PLACEHOLDER_EVO = Path(r"D:\homework\optiflow-app\standalone\runs\run-0172a8f813\artifacts\room.evo")


def _make_synthetic_evo(
    path: Path,
    *,
    elem_count: int = 28,
    proto_kinds: tuple[str, ...] = ("RealProduct", "RealProduct"),
    furniture_count: int = 0,
    furniture_proto_count: int = 0,
    stf_bytes: bytes = b"[VERSION]\nSTF=1.0\n",
    with_rsl: bool = True,
    proto_names: tuple[str, ...] | None = None,
    proto_files: tuple[str, ...] | None = None,
    element_counts: tuple[int, ...] | None = None,
) -> Path:
    lines = ["ISO-10303-21;", "HEADER;", "ENDSEC;", "DATA;"]
    oid = 1
    proto_ids = []
    for idx, kind in enumerate(proto_kinds, start=1):
        pid = oid
        oid += 1
        admin_ps_id = oid
        admin_id = oid + 1
        prod_ps_id = oid + 2
        prod_id = oid + 3
        text_id = oid + 4
        oid += 5
        proto_ids.append(pid)
        lines.append(
            f"#{pid} = LuminairePrototype ({idx}, 'g-{idx}', (#{admin_ps_id}, #{prod_ps_id}), #999, #998);"
        )
        lines.append(f"#{admin_ps_id} = AdministrationDataPropertySet ({idx}, 'a-{idx}', #{pid}, #{admin_id});")
        lines.append(
            f"#{admin_id} = AdministrationData ('00-01', -1, .StandardFile., .{kind}.);"
        )
        lines.append(f"#{prod_ps_id} = ProductDataPropertySet ({idx}, 'p-{idx}', #{pid}, #{prod_id});")
        lines.append(f"#{prod_id} = ProductData ('OPPLE', '', #{text_id}, $);")
        lines.append(
            f"#{text_id} = LanguageDependentTextContainer (((0, ((.ArticleNo., '100{idx}'), "
            f"(.ArticleName., '{(proto_names or ('Model-1', 'Model-2'))[min(idx - 1, len(proto_names or ('Model-1', 'Model-2')) - 1)]}'), "
            f"(.FileName., '{(proto_files or ('lamp_1%2Eies', 'lamp_2%2Eies'))[min(idx - 1, len(proto_files or ('lamp_1%2Eies', 'lamp_2%2Eies')) - 1)]}')))));"
        )
    elem_ids: list[int] = []
    for e_idx in range(1, elem_count + 1):
        eid = oid
        oid += 1
        elem_ids.append(eid)
        lines.append(f"#{eid} = LuminaireElement ({e_idx}, 'e-{e_idx}', (0,0,0), #1, #2, #3);")
    if proto_ids and elem_ids:
        if len(proto_ids) == 1:
            pairs = ", ".join(f"(#{eid}, #900)" for eid in elem_ids)
            lines.append(f"#{oid} = RelDefinesByPrototype (1, 'rel-1', ({pairs}), #{proto_ids[0]});")
            oid += 1
        else:
            if element_counts:
                groups = []
                offset = 0
                for wanted in element_counts:
                    groups.append(elem_ids[offset:offset + wanted])
                    offset += wanted
                if offset < len(elem_ids):
                    groups[-1].extend(elem_ids[offset:])
            else:
                split = len(elem_ids) // 2
                groups = [elem_ids[:split], elem_ids[split:]]
            for idx, grp in enumerate(groups, start=1):
                if not grp:
                    continue
                pairs = ", ".join(f"(#{eid}, #{900 + idx})" for eid in grp)
                pid_ref = proto_ids[min(idx - 1, len(proto_ids) - 1)]
                lines.append(f"#{oid} = RelDefinesByPrototype ({idx}, 'rel-{idx}', ({pairs}), #{pid_ref});")
                oid += 1
    for fp_idx in range(1, furniture_proto_count + 1):
        fpid = oid
        oid += 1
        lines.append(f"#{fpid} = FurniturePrototype ({fp_idx}, 'fp-{fp_idx}', (), #999, #998);")
    for f_idx in range(1, furniture_count + 1):
        fid = oid
        oid += 1
        lines.append(f"#{fid} = FurnitureElement ({f_idx}, 'f-{f_idx}', (), #1, #2, #3);")
    lines.append(f"#{oid} = Space (1, 'Room', (#1));")
    lines.append("ENDSEC;")
    lines.append("END-ISO-10303-21;")

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Project/ProjectData/ProjectData.dat", "\n".join(lines).encode("utf-8"))
        zf.writestr("Project/STF/test.tmp", stf_bytes)
        if with_rsl:
            zf.writestr("Project/Results/Scene1/Dataillumqt0.rsl", b"RSL_BYTES")
        zf.writestr("Project/ScenegraphScene", b"22 serialization::archive 18 ...")
    return path


def test_synthetic_batch_replaced_container_and_stf_sha256(tmp_path: Path) -> None:
    stf_blob = b"STF_CONTENT_FOR_HASH_CHECK"
    evo = _make_synthetic_evo(tmp_path / "batch.evo", elem_count=28, proto_kinds=("RealProduct", "RealProduct"), stf_bytes=stf_blob)
    info = inspect_evo_container(evo)

    assert info["ok"] is True
    assert info["is_step"] is True
    assert info["luminaire_count"] == 28
    assert info["prototype_count"] == 2
    assert info["placeholder_count"] == 0
    assert info["replacement_mode"] == "batch_replaced"
    assert info["space_count"] == 1
    assert info["prototypes"][0]["brand"] == "OPPLE"
    assert info["prototypes"][0]["article_name"] == "Model-1"
    assert info["prototypes"][0]["file_name"] == "lamp_1.ies"
    assert info["prototypes"][0]["element_count"] == 14
    assert info["prototypes"][1]["element_count"] == 14
    assert info["prototypes"][0]["display_name"] == "Model-1"
    assert info["prototypes"][0]["source_key"] == "Model-1"
    assert info["results"]["has_results"] is True
    assert info["results"]["rsl_count"] == 1
    assert info["scenegraph"]["is_boost_archive"] is True

    expected_sha = hashlib.sha256(stf_blob).hexdigest()
    assert info["stf_entries"][0]["sha256"] == expected_sha

    v_ok = verify_evo_against_plan(info, expected_count=28, expected_stf_sha256=expected_sha, require_real_products=True)
    assert v_ok["ok"] is True and v_ok["code"] == "ok"


def _plan(models=("MODEL-A", "MODEL-B"), counts=(16, 12), files=("a%2Eies", "b%2Eies")):
    return {
        "groups": [
            {"id": f"g{i + 1}", "model": models[i], "count": counts[i],
             "ies_path": f"C:/ies/{files[i]}", "ies_sha256": f"{i}" * 64}
            for i in range(len(models))
        ]
    }


def test_verify_evo_against_plan_success_and_failures(tmp_path: Path) -> None:
    plan = _plan()
    evo = _make_synthetic_evo(
        tmp_path / "ok.evo", elem_count=28,
        proto_kinds=("RealProduct", "RealProduct"),
        proto_names=("MODEL-A", "MODEL-B"),
        proto_files=("a%2Eies", "b%2Eies"),
        element_counts=(16, 12),
    )
    info = inspect_evo_container(evo)
    verdict = verify_evo_against_plan(info, expected_lamp_plan=plan, require_real_products=True)
    assert verdict["ok"] is True and verdict["code"] == "ok"
    assert verdict["ies_bytes_verified"] is False
    assert verdict["evidence"]["ies_sha256_verified"] is False
    assert "IES 字节未由容器验证" in verdict["summary"]

    missing_proto = _make_synthetic_evo(
        tmp_path / "missing.evo", elem_count=12, proto_kinds=("RealProduct",),
        proto_names=("MODEL-A",), proto_files=("a%2Eies",),
    )
    verdict = verify_evo_against_plan(inspect_evo_container(missing_proto), expected_lamp_plan=plan)
    assert verdict["ok"] is False
    assert any(m["code"] == "evo_prototype_missing" for m in verdict["mismatches"])

    extra_proto = _make_synthetic_evo(
        tmp_path / "extra.evo", elem_count=40,
        proto_kinds=("RealProduct", "RealProduct", "RealProduct"),
        proto_names=("MODEL-A", "MODEL-B", "MODEL-C"),
        proto_files=("a%2Eies", "b%2Eies", "c%2Eies"),
        element_counts=(16, 12, 12),
    )
    verdict = verify_evo_against_plan(inspect_evo_container(extra_proto), expected_lamp_plan=plan)
    assert verdict["ok"] is False
    assert any(m["code"] == "evo_prototype_extra" for m in verdict["mismatches"])

    bad_count = _make_synthetic_evo(
        tmp_path / "count.evo", elem_count=28,
        proto_kinds=("RealProduct", "RealProduct"),
        proto_names=("MODEL-A", "MODEL-B"),
        proto_files=("a%2Eies", "b%2Eies"),
        element_counts=(14, 14),
    )
    verdict = verify_evo_against_plan(inspect_evo_container(bad_count), expected_lamp_plan=plan)
    assert verdict["ok"] is False
    assert any(m["code"] == "evo_prototype_count_mismatch" for m in verdict["mismatches"])

    bad_model = _make_synthetic_evo(
        tmp_path / "model.evo", elem_count=28,
        proto_kinds=("RealProduct", "RealProduct"),
        proto_names=("WRONG", "MODEL-B"),
        proto_files=("a%2Eies", "b%2Eies"),
        element_counts=(16, 12),
    )
    verdict = verify_evo_against_plan(inspect_evo_container(bad_model), expected_lamp_plan=plan)
    assert verdict["ok"] is False
    assert any(m["code"] == "evo_model_mismatch" for m in verdict["mismatches"])

    bad_file = _make_synthetic_evo(
        tmp_path / "file.evo", elem_count=28,
        proto_kinds=("RealProduct", "RealProduct"),
        proto_names=("MODEL-A", "MODEL-B"),
        proto_files=("wrong%2Eies", "b%2Eies"),
        element_counts=(16, 12),
    )
    verdict = verify_evo_against_plan(inspect_evo_container(bad_file), expected_lamp_plan=plan)
    assert verdict["ok"] is False
    assert any(m["code"] == "evo_file_mismatch" for m in verdict["mismatches"])

    duplicate = _make_synthetic_evo(
        tmp_path / "duplicate.evo", elem_count=28,
        proto_kinds=("RealProduct", "RealProduct"),
        proto_names=("MODEL-A", "MODEL-A"),
        proto_files=("a%2Eies", "a%2Eies"),
        element_counts=(16, 12),
    )
    verdict = verify_evo_against_plan(inspect_evo_container(duplicate), expected_lamp_plan=_plan(counts=(28, 0)))
    assert verdict["ok"] is False
    assert any(m["code"] in {"plan_identity_invalid", "evo_duplicate_prototype"} for m in verdict["mismatches"])

    ph_evo = _make_synthetic_evo(
        tmp_path / "placeholder.evo", elem_count=28,
        proto_kinds=("Placeholder", "Placeholder"),
        proto_names=("MODEL-A", "MODEL-B"),
        proto_files=("a%2Eies", "b%2Eies"),
        element_counts=(16, 12),
    )
    verdict = verify_evo_against_plan(
        inspect_evo_container(ph_evo), expected_lamp_plan=plan, require_real_products=True
    )
    assert verdict["ok"] is False
    assert any(m["code"] == "placeholder_remaining" for m in verdict["mismatches"])


def test_placeholder_partial_and_corrupt_containers(tmp_path: Path) -> None:
    ph_evo = _make_synthetic_evo(tmp_path / "ph.evo", elem_count=28, proto_kinds=("Placeholder", "Placeholder"))
    ph_info = inspect_evo_container(ph_evo)
    assert ph_info["replacement_mode"] == "placeholder_only"
    assert ph_info["placeholder_count"] == 2
    v_ph = verify_evo_against_plan(ph_info, expected_count=28, require_real_products=True)
    assert v_ph["ok"] is False and v_ph["code"] == "placeholder_remaining"

    part_evo = _make_synthetic_evo(tmp_path / "part.evo", elem_count=28, proto_kinds=("RealProduct", "Placeholder"))
    part_info = inspect_evo_container(part_evo)
    assert part_info["replacement_mode"] == "partial_placeholder"
    assert part_info["placeholder_count"] == 1

    bad_zip = tmp_path / "bad.evo"
    bad_zip.write_bytes(b"not a zip")
    bad_info = inspect_evo_container(bad_zip)
    assert bad_info["ok"] is False and bad_info["code"] == "invalid_evo"

    no_dat = tmp_path / "nodat.evo"
    with zipfile.ZipFile(no_dat, "w") as zf:
        zf.writestr("other.txt", "x")
    no_dat_info = inspect_evo_container(no_dat)
    assert no_dat_info["ok"] is False and no_dat_info["code"] == "missing_project_data"


def test_quantity_mismatch_28_vs_26(tmp_path: Path) -> None:
    evo = _make_synthetic_evo(tmp_path / "m.evo", elem_count=28, proto_kinds=("RealProduct", "RealProduct"))
    info = inspect_evo_container(evo)
    verdict = verify_evo_against_plan(info, expected_count=26)
    assert verdict["ok"] is False
    assert verdict["code"] == "QuantityMismatch"
    assert verdict["mismatches"][0]["expected"] == 26
    assert verdict["mismatches"][0]["actual"] == 28
    err = QuantityMismatch(26, 28)
    assert err.expected == 26 and err.actual == 28


def test_real_five_evos_fast_parse_and_report_parity() -> None:
    existing = [p for p in _REAL_EVOS if p.is_file()]
    if len(existing) < 5:
        pytest.skip("本机缺少 5 份真实 .evo 样本")

    for p in existing:
        info = inspect_evo_container(p)
        assert info["ok"] is True
        assert info["is_step"] is True
        assert info["parse_ms"] < 50.0, f"{p} 解析过慢：{info['parse_ms']} ms"

    rep_json = _REAL_RUN_DIR / "report.json"
    if rep_json.is_file():
        rep = json.loads(rep_json.read_text(encoding="utf-8"))
        cd_info = inspect_evo_container(_REAL_RUN_DIR / "room.evo")
        assert cd_info["luminaire_count"] == rep["luminaire_count"] == 28
        assert cd_info["prototype_count"] == len(rep["luminaire_types"]) == 2
        assert cd_info["replacement_mode"] == "batch_replaced"
        assert cd_info["placeholder_count"] == 0

    if _PLACEHOLDER_EVO.is_file():
        ph = inspect_evo_container(_PLACEHOLDER_EVO)
        assert ph["placeholder_count"] == 2
        assert ph["replacement_mode"] == "placeholder_only"

    room_4m = Path(r"D:\光枢\02_真机与DIALux\DIALux重建资产_20260910\room_4m.evo")
    if room_4m.is_file():
        r4 = inspect_evo_container(room_4m)
        assert r4["furniture_count"] == 1
        assert r4["has_furniture"] is True
        assert r4["has_room"] is True

    cd_evo = _REAL_RUN_DIR / "room.evo"
    if cd_evo.is_file():
        cd = inspect_evo_container(cd_evo)
        assert cd["furniture_count"] == 0
        assert cd["has_furniture"] is False
        assert cd["has_room"] is True


def test_furniture_element_detection(tmp_path: Path) -> None:
    empty_evo = _make_synthetic_evo(tmp_path / "empty_furn.evo", furniture_count=0, furniture_proto_count=0)
    info0 = inspect_evo_container(empty_evo)
    assert info0["furniture_count"] == 0
    assert info0["furniture_prototype_count"] == 0
    assert info0["has_furniture"] is False
    assert info0["has_room"] is True

    with_furn_evo = _make_synthetic_evo(
        tmp_path / "with_furn.evo",
        furniture_count=13,
        furniture_proto_count=3,
    )
    info13 = inspect_evo_container(with_furn_evo)
    assert info13["furniture_count"] == 13
    assert info13["furniture_prototype_count"] == 3
    assert info13["has_furniture"] is True
    assert info13["has_room"] is True


def test_furniture_prototype_count_separate_from_element_and_luminaire(tmp_path: Path) -> None:
    """FurniturePrototype 与 FurnitureElement 各自独立计数，且不污染灯具计数。"""
    evo = _make_synthetic_evo(
        tmp_path / "sep.evo",
        elem_count=4,
        proto_kinds=("RealProduct",),
        furniture_count=5,
        furniture_proto_count=2,
    )
    info = inspect_evo_container(evo)
    assert info["ok"] is True
    # 灯具：4 个 element + 1 个 prototype
    assert info["luminaire_count"] == 4
    assert info["prototype_count"] == 1
    # 家具：element 与 prototype 分开计数
    assert info["furniture_count"] == 5
    assert info["furniture_prototype_count"] == 2
    assert info["has_furniture"] is True
    assert info["has_room"] is True


def test_corrupt_and_truncated_evo_return_error_without_exception(tmp_path: Path) -> None:
    """损坏 / 非 zip / 截断的 .evo 必须返回错误码，不抛未捕获异常。"""
    non_zip = tmp_path / "not_zip.evo"
    non_zip.write_bytes(b"this is definitely not a zip archive")
    info_non_zip = inspect_evo_container(non_zip)
    assert info_non_zip["ok"] is False
    assert info_non_zip["code"] == "invalid_evo"
    verdict = verify_evo_against_plan(info_non_zip, expected_count=1)
    assert verdict["ok"] is False

    truncated = tmp_path / "truncated.evo"
    with zipfile.ZipFile(truncated, "w") as zf:
        zf.writestr("Project/ProjectData/ProjectData.dat", b"ISO-10303-21;")
    truncated.write_bytes(truncated.read_bytes()[:12])  # 截断 zip 头
    info_trunc = inspect_evo_container(truncated)
    assert info_trunc["ok"] is False
    assert info_trunc["code"] == "invalid_evo"


def test_empty_evo_without_space_or_furniture(tmp_path: Path) -> None:
    """空 .evo（无 Space 无家具）→ has_room / has_furniture 均为 False。"""
    empty = tmp_path / "empty.evo"
    lines = [
        "ISO-10303-21;",
        "HEADER;",
        "ENDSEC;",
        "DATA;",
        "#1 = LuminaireElement (1, 'e-1', (0,0,0), #2, #3, #4);",
        "ENDSEC;",
        "END-ISO-10303-21;",
    ]
    with zipfile.ZipFile(empty, "w") as zf:
        zf.writestr("Project/ProjectData/ProjectData.dat", "\n".join(lines).encode("utf-8"))
    info = inspect_evo_container(empty)
    assert info["ok"] is True
    assert info["space_count"] == 0
    assert info["furniture_count"] == 0
    assert info["has_room"] is False
    assert info["has_furniture"] is False


def test_prototype_element_counts_and_display_names_on_real_and_synthetic(tmp_path: Path) -> None:
    """原型 element_count / display_name / source_key 对真实与合成 .evo 准确一致。"""
    ph = _make_synthetic_evo(tmp_path / "ph_rel.evo", elem_count=10, proto_kinds=("Placeholder", "Placeholder"))
    ph_info = inspect_evo_container(ph)
    assert [p["element_count"] for p in ph_info["prototypes"]] == [5, 5]
    assert ph_info["prototypes"][0]["display_name"] == "OPPLE（Model-1）"
    assert ph_info["prototypes"][0]["source_key"] == "OPPLE"

    cd_evo = _REAL_RUN_DIR / "room.evo"
    if cd_evo.is_file():
        cd = inspect_evo_container(cd_evo)
        counts = sorted(p["element_count"] for p in cd["prototypes"])
        assert counts == [12, 16]
        assert sum(counts) == 28
        for p in cd["prototypes"]:
            assert p["display_name"]
            assert p["source_key"]

    if _PLACEHOLDER_EVO.is_file():
        ph_real = inspect_evo_container(_PLACEHOLDER_EVO)
        assert sorted(p["element_count"] for p in ph_real["prototypes"]) == [12, 16]
        assert [p["source_key"] for p in ph_real["prototypes"]] == ["占位符 1", "占位符 2"]

