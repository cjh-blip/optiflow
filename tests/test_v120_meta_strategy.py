# -*- coding: utf-8 -*-
"""v1.2.0 单元测试：M2 4 套策略画像差异化推荐与 Tier 0/1 算力分级基准。"""
from __future__ import annotations

import json
from pathlib import Path

from optiflow import meta_strategy
from optiflow.algo import IesDistribution, Lambertian, PhotoFixture
from optiflow.eval_plan import _extract_spaces_and_main

ROOT = Path(__file__).resolve().parent.parent


def _build_fixtures_for_208():
    mvp3_ir = json.loads((ROOT / "tests" / "fixtures" / "mvp3_ir.json").read_text(encoding="utf-8"))
    _, main = _extract_spaces_and_main(mvp3_ir)
    ies_path = ROOT / "assets" / "ies" / "nvc_npn4502_40w.ies"
    dist = IesDistribution.from_ies_file(ies_path) if ies_path.is_file() else Lambertian(flux=3600.0)
    fixtures = [
        PhotoFixture(
            x=float(lum["x"]),
            y=float(lum["y"]),
            height=max(0.5, float(lum.get("z") or 3.98) - 0.75),
            distribution=dist,
            power_w=40.0,
            group_id="g1",
            label="NVC-40W",
        )
        for lum in main["luminaires"]
    ]
    return mvp3_ir, main, fixtures


def test_four_strategy_profiles_produce_differentiated_pareto_plans() -> None:
    mvp3_ir, main, fixtures = _build_fixtures_for_208()

    # 预热一次
    _ = meta_strategy.run_compute_tier_router(main["polygon"], fixtures, strategy_id="general_office", ir=mvp3_ir)

    results = {}
    for sid in ("precision_functional", "general_office", "accent_commercial", "energy_strict"):
        res = meta_strategy.run_compute_tier_router(
            main["polygon"],
            fixtures,
            strategy_id=sid,
            ir=mvp3_ir,
            mount_height_m=3.98,
            target_lx=300.0,
            target_u0=0.60,
            lpd_limit=8.0,
        )
        assert res["ok"] is True
        assert res["calibration_status"] == "uncalibrated_relative_ranking_only"
        assert res["requires_confirmation"] is True and res["applied"] is False
        assert res["timings_ms"]["tier0_ms"] < 2.0, f"Tier 0 超时: {res['timings_ms']['tier0_ms']} ms"
        assert res["timings_ms"]["tier1_ms"] < 150.0, f"Tier 1 过慢: {res['timings_ms']['tier1_ms']} ms"
        assert len(res["pareto_front_ids"]) >= 2
        for cand in res["tier1_pareto"]:
            assert "predicted_avg_lx" in cand
            assert "predicted_u0" in cand
            assert "predicted_lpd_w_m2" in cand
        results[sid] = res

    # 4 套策略应产出差异化排序与推荐
    rec_ids = {sid: r["recommended_candidate_id"] for sid, r in results.items()}
    assert rec_ids["energy_strict"] == "dimmed_energy"
    assert rec_ids["accent_commercial"] == "accent_contrast"
    assert rec_ids["precision_functional"] in ("dimmed_uniformity", "full_power")
    assert len(set(rec_ids.values())) >= 3


def test_semantic_profile_auto_selection() -> None:
    p_cls = meta_strategy.select_strategy_profile(user_hint="多媒体教室 课桌均匀度")
    assert p_cls["id"] == "precision_functional"

    p_exh = meta_strategy.select_strategy_profile(user_hint="展厅重点陈列照明")
    assert p_exh["id"] == "accent_commercial"

    p_ene = meta_strategy.select_strategy_profile(user_hint="绿建改造 LPD 严控")
    assert p_ene["id"] == "energy_strict"

    p_def = meta_strategy.select_strategy_profile(user_hint="普通办公室")
    assert p_def["id"] == "general_office"
