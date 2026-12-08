# -*- coding: utf-8 -*-
"""灯库读档：解析链（参数 > 环境变量 > 未接入）、坏档不抛、按 sku 索引。

铁律：读档任何失败都返回 (None, 人话原因)，绝不抛进报告——报告层只负责如实标注。
护栏：只校验不推荐、不排灯位（本模块连「排序」都没有，索引保持录入顺序）。
"""
from __future__ import annotations

import json
from pathlib import Path

from optiflow.lamp_library import ENV_KEY, load_lamp_library, lookup

LIB_DOC = {
    "version": "lamp-library-v0",
    "items": [
        {"sku": "LMP-A", "manufacturer": "Acme", "model": "Panel-36", "kind": "point",
         "flux_lm": 4200.0, "power_w": 36.0, "efficacy_lm_w": 116.7,
         "source": "目录册 P12", "notes": ""},
        {"sku": "LMP-B", "manufacturer": "Bee", "model": "Tube-18", "kind": "linear",
         "flux_lm": 1800.0, "power_w": 18.0, "efficacy_lm_w": 100.0,
         "source": "实测链 2026-10-11", "notes": ""},
    ],
}


def _write(tmp_path: Path, doc, name: str = "lamp.json") -> str:
    path = tmp_path / name
    text = doc if isinstance(doc, str) else json.dumps(doc, ensure_ascii=False)
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_default_library_loads_without_env(monkeypatch) -> None:
    """v1：不设环境变量也读得到内置灯库（设计链不能靠环境变量才活）。"""
    monkeypatch.delenv(ENV_KEY, raising=False)
    lib, status = load_lamp_library(None)
    assert status == "ok"
    assert lib is not None and len(lib["items"]) >= 20
    assert lib["origin"].endswith("lamp_library.json")
    assert lib["photometry_ready"] > 0          # 内置库必须带得动真实 IES
    assert all(r["ies_status"].startswith(("ok", "不可用", "未接入")) for r in lib["items"])


def test_explicit_off_is_unevidenced_not_error(monkeypatch) -> None:
    """想关掉就明确关：GUANGSHU_LAMP_LIB=off → 「未接入」并说清是关掉的，不抛错。"""
    monkeypatch.setenv(ENV_KEY, "off")
    lib, status = load_lamp_library(None)
    assert lib is None
    assert "未接入" in status and "明确关闭" in status


def test_explicit_beats_env(monkeypatch, tmp_path) -> None:
    """参数优先于环境变量。"""
    a = _write(tmp_path, LIB_DOC, "a.json")
    b = _write(tmp_path, {**LIB_DOC, "version": "other"}, "b.json")
    monkeypatch.setenv(ENV_KEY, b)
    lib, status = load_lamp_library(a)
    assert status == "ok" and lib["version"] == "lamp-library-v0"


def test_missing_path_says_which(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv(ENV_KEY, raising=False)
    lib, status = load_lamp_library(str(tmp_path / "不存在.json"))
    assert lib is None and "路径不存在" in status


def test_broken_json_never_raises(monkeypatch) -> None:
    """坏 JSON / 空 items / 无 sku 全部降级为人话，不抛栈。"""
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        bad = Path(d) / "bad.json"
        bad.write_text("{oops", encoding="utf-8")
        lib, status = load_lamp_library(str(bad))
        assert lib is None and "不可读" in status

        empty = Path(d) / "empty.json"
        empty.write_text(json.dumps({"items": []}), encoding="utf-8")
        lib, status = load_lamp_library(str(empty))
        assert lib is None and "items" in status

        nosku = Path(d) / "nosku.json"
        nosku.write_text(json.dumps({"items": [{"flux_lm": 1}]}), encoding="utf-8")
        lib, status = load_lamp_library(str(nosku))
        assert lib is None and "sku" in status


def test_env_broken_path_never_falls_back_to_builtin(monkeypatch) -> None:
    """环境变量指向不存在的路径 → 命名原因 + 一份不加载；**不许静默回落内置库**。"""
    monkeypatch.setenv(ENV_KEY, r"C:\no\such\dir\lamp_library.json")
    lib, status = load_lamp_library(None)
    assert lib is None
    assert "未接入" in status and "路径不存在" in status

    monkeypatch.setenv(ENV_KEY, "0")            # 只有 off 是关闭哨兵，0 当路径处理
    lib, status = load_lamp_library(None)
    assert lib is None and "路径不存在" in status


def test_empty_env_means_builtin_default(monkeypatch) -> None:
    """空串按「没设」处理 → 内置默认库，而不是报错。"""
    monkeypatch.setenv(ENV_KEY, "   ")
    lib, status = load_lamp_library(None)
    assert status == "ok" and lib is not None and lib["total"] >= 20


def test_beam_angle_is_2x_half_angle_from_the_axis_not_from_the_peak(tmp_path) -> None:
    """光束角定义钉死：2×半峰角，从**光轴 θ=0** 量起，不是「峰值角到半峰角的距离×2」。

    这两件事在本库的真实配光上差一倍：几款面板灯的峰值在 θ=11~26°（略呈蝶形），
    以峰值角为起点会把 78° 的光束角算成 35.7°。
    """
    from optiflow.lamp_library import parse_ies

    def build(vertical: str, candela: str) -> Path:
        p = tmp_path / "probe.ies"
        p.write_text(
            "IESNA:LM-63-2002\n[MANUFAC] Probe\nTILT=NONE\n"
            f"1 -1 1 {len(vertical.split())} 1 1 2 0 0 0\n1 1 10\n"
            f"{vertical}\n0\n{candela}\n",
            encoding="utf-8")
        return p

    # 平顶配光：到 30° 还有 500cd，之后掉下去 → 半峰角 30°，光束角 60°
    ph = parse_ies(build("0 10 20 30 40", "1000 1000 1000 500 100"))
    assert ph.beam_angle_deg == 60.0

    # 蝶形配光：峰值在 20°（1000），光轴只有 900 —— 仍按光轴量，还是 60°
    ph = parse_ies(build("0 10 20 30 40", "900 950 1000 500 100"))
    assert ph.peak_candela == 1000.0
    assert ph.beam_angle_deg == 60.0

    # 一路不落半峰（真·漫射）→ None，不硬凑
    ph = parse_ies(build("0 45 90 135 180", "100 100 100 100 100"))
    assert ph.beam_angle_deg is None


def test_builtin_library_anchor_is_two_levels_above_the_package_dir() -> None:
    """内置灯库的锚点是**包目录往上两级**（`<repo>/src/optiflow` → `<repo>`），

    不是「`__file__` 往上两级」——后者会算到 `<repo>/src/assets/ies`，那里什么都没有，
    而打包时这类错一级正是「exe 起得来、灯库却找不到」的静默形状。
    """
    import optiflow.lamp_library as L

    cands = L.candidate_library_paths()
    pkg_dir = L._PKG_DIR
    assert cands[0] == pkg_dir.parents[1] / "assets" / "ies" / "lamp_library.json"
    assert cands[0].is_file(), "内置灯库必须随仓存在"
    assert cands[1] == pkg_dir.parent / "assets" / "ies" / "lamp_library.json"
    assert len(cands) >= 2, "扁平/打包布局也要有候选"
    assert L.default_library_path() == cands[0]

    # 反面：若把锚点写成「__file__ 往上两级」，得到的是 <repo>/src/assets/ies —— 不存在。
    # 差一级的后果就是打包后「exe 起得来、灯库找不到」，所以这条要钉住。
    wrong = Path(L.__file__).resolve().parents[1] / "assets" / "ies" / "lamp_library.json"
    assert not wrong.is_file()


def test_missing_builtin_library_reports_every_path_searched(monkeypatch) -> None:
    """内置灯库不在时，报错里要列出**找过哪几条路**，否则只能靠猜。"""
    import optiflow.lamp_library as L

    ghost = Path.home() / "_no_such_optiflow_dir" / "assets" / "ies" / "lamp_library.json"
    monkeypatch.setattr(L, "candidate_library_paths", lambda: [ghost, ghost.with_name("b.json")])
    monkeypatch.delenv(ENV_KEY, raising=False)
    lib, why = L.load_lamp_library(None)
    assert lib is None
    assert "标库缺失" in why or "灯库缺失" in why
    assert str(ghost) in why and "b.json" in why


def test_declared_but_unreadable_ies_fails_loudly(monkeypatch, tmp_path) -> None:
    """索引声明了配光却一份都读不出来 → 整库报「不可用」并点名原因，不给静默的 0。"""
    (tmp_path / "truncated.ies").write_text("IESNA91\n[MANUFAC] X\n", encoding="utf-8")
    (tmp_path / "noties.ies").write_text("hello world\n", encoding="utf-8")
    lib_dir = {"version": "v1", "items": [
        {"sku": "A", "ies_file": "truncated.ies"},
        {"sku": "B", "ies_file": "noties.ies"},
        {"sku": "C", "ies_file": "根本没有这个文件.ies"},
    ]}
    lib, status = load_lamp_library(_write(tmp_path, lib_dir, "lamp_library.json"))
    assert lib is None
    assert "不可用" in status and "3 条" in status
    assert "TILT" in status or "不是 IES" in status or "不存在" in status


def test_index_lookup_and_order_kept(monkeypatch, tmp_path) -> None:
    """按 sku 命中/未命中；条目顺序＝录入顺序（不排序）；重复 sku 取首条。"""
    doc = {"version": "v0", "items": [
        {"sku": "X1", "flux_lm": 100.0},
        {"sku": "X2", "flux_lm": 200.0},
        {"sku": "X1", "flux_lm": 999.0},
    ]}
    lib, status = load_lamp_library(_write(tmp_path, doc))
    assert status == "ok"
    assert [r["sku"] for r in lib["items"]] == ["X1", "X2", "X1"]   # 原样保留
    assert lookup(lib, "X2")["flux_lm"] == 200.0
    assert lookup(lib, "X1")["flux_lm"] == 100.0                    # 重复取首条
    assert lookup(lib, "NOPE") is None
    assert lookup(lib, None) is None and lookup(None, "X1") is None
