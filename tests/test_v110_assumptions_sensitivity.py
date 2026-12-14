# -*- coding: utf-8 -*-
"""v1.1.0 单元测试：M1 输入假设三态审计 + M4 What-If 敏感性扫描（<150 ms）与防幻觉校核闸。"""
from __future__ import annotations

import json
from pathlib import Path

from optiflow import assumptions, sensitivity
from optiflow.algo import IesDistribution, Lambertian, PhotoFixture
from optiflow.eval_plan import _extract_spaces_and_main

ROOT = Path(__file__).resolve().parent.parent


def _small_meeting_ir() -> dict:
    return {
        "schema_version": "0.1",
        "storeys": [
            {
                "level": 1,
                "spaces": [
                    {
                        "id": "R1",
                        "name": "小会议室",
                        "ceil_h": 3.0,
                        "polygon": [[0.0, 0.0], [8.0, 0.0], [8.0, 6.0], [0.0, 6.0]],
                        "area_m2": 48.0,
                        "luminaires": [
                            {"id": f"L{i+1}", "symbol": "PANEL-1", "kind": "point", "x": x, "y": y, "z": 3.0}
                            for i, (x, y) in enumerate(
                                [(2.0, 1.5), (6.0, 1.5), (2.0, 4.5), (6.0, 4.5)]
                            )
                        ],
                    },
                    {
                        "id": "furn-desk-1",
                        "name": "家具_会议桌_01",
                        "height_m": 0.75,
                        "polygon": [[2.0, 2.0], [6.0, 2.0], [6.0, 4.0], [2.0, 4.0]],
                    },
                ],
            }
        ],
    }


def _round_table_ambiguous_ir() -> dict:
    ir = _small_meeting_ir()
    # 去掉房间中文命名并加入圆桌（触发 must_ask）
    ir["storeys"][0]["spaces"][0]["name"] = "ROOM_A"
    ir["storeys"][0]["spaces"].append(
        {
            "id": "furn-round",
            "name": "家具_ROUND_01",
            "polygon": [
                [4.0, 3.0],
                [4.7, 3.3],
                [5.0, 4.0],
                [4.7, 4.7],
                [4.0, 5.0],
                [3.3, 4.7],
                [3.0, 4.0],
                [3.3, 3.3],
            ],
        }
    )
    return ir


def test_assumptions_three_states_208_and_small_meeting() -> None:
    mvp3_ir = json.loads((ROOT / "tests" / "fixtures" / "mvp3_ir.json").read_text(encoding="utf-8"))
    res_208 = assumptions.audit_assumptions(mvp3_ir)
    assert res_208["ok"] is True
    assert res_208["calibration_status"] == assumptions.CALIBRATION_UNVERIFIED
    # mvp3_ir 无空间命名与明确判据时，room_purpose_and_target 应拦截进 must_ask
    assert res_208["can_proceed_auto_optimize"] is False
    assert "room_purpose_and_target" in res_208["must_ask_keys"]
    by_key = {it["key"]: it for it in res_208["items"]}
    assert by_key["room_geometry"]["status"] == assumptions.STATUS_KNOWN
    assert by_key["reflectance"]["status"] == assumptions.STATUS_ASSUMED
    assert by_key["maintenance_factor"]["status"] == assumptions.STATUS_ASSUMED

    # 圆桌问询拦截 + 冲突 lamp_plan 拦截
    amb_ir = _round_table_ambiguous_ir()
    conflict_lp = {
        "groups": [
            {"id": "g1", "symbol": "PANEL", "sku": "SKU-A", "ies_sha256": "abc"},
            {"id": "g2", "symbol": "PANEL", "sku": "SKU-B", "ies_sha256": "def"},
        ]
    }
    res_amb = assumptions.audit_assumptions(amb_ir, lamp_plan=conflict_lp)
    assert res_amb["can_proceed_auto_optimize"] is False
    assert "eval_asks" in res_amb["must_ask_keys"]
    assert "luminaire_ies_binding" in res_amb["must_ask_keys"]

    # 小会议室确认覆盖后可放行自动优化
    lp_ok = {
        "groups": [
            {"id": "g1", "symbol": "PANEL-1", "sku": "OPPLE-35W", "ies_sha256": "deadbeef" * 8},
        ]
    }
    res_small = assumptions.audit_assumptions(
        _small_meeting_ir(),
        lamp_plan=lp_ok,
        criteria={"illuminance_avg": 300.0, "confirmed": True},
    )
    assert res_small["can_proceed_auto_optimize"] is True
    assert res_small["summary"]["must_ask"] == 0

    confirmed = assumptions.apply_assumption_overrides(
        res_208,
        {"room_purpose_and_target": {"room_type": "会议室", "target_lx": 300.0}},
    )
    assert confirmed["can_proceed_auto_optimize"] is True
    # 原对象保持不可变
    assert res_208["can_proceed_auto_optimize"] is False


def test_what_if_sensitivity_208_under_150ms_and_rejection_ledger() -> None:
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

    # 预热一次（避免首次 import/numpy 缓存波动），再测热扫描耗时
    _ = sensitivity.run_what_if_sensitivity(main["polygon"], fixtures, mount_height_m=3.98)
    report = sensitivity.run_what_if_sensitivity(
        main["polygon"],
        fixtures,
        mount_height_m=3.98,
        target_lx=300.0,
        target_u0=0.60,
        lpd_limit=8.0,
    )
    assert report["ok"] is True
    assert report["calibration_status"] == "uncalibrated_relative_ranking_only"
    assert report["elapsed_ms"] < 150.0, f"What-If 耗时超标: {report['elapsed_ms']} ms"
    assert [d["id"] for d in report["dimensions"]] == [
        "reflectance",
        "maintenance_factor",
        "mount_height_z",
        "dali_dimming",
    ]
    assert "predicted_avg_lx" in report["baseline"]

    ledger = sensitivity.build_rejection_ledger(
        [
            {"id": "Plan A", "label": "Plan A 优选", "predicted_avg_lx": 360.0, "predicted_u0": 0.72, "predicted_lpd_w_m2": 6.2},
            {"id": "Plan B", "label": "Plan B 高功率", "predicted_avg_lx": 520.0, "predicted_u0": 0.75, "predicted_lpd_w_m2": 9.4},
            {"id": "Plan C", "label": "Plan C 边缘暗区", "predicted_avg_lx": 320.0, "predicted_u0": 0.52, "predicted_lpd_w_m2": 5.8},
        ],
        selected_id="Plan A",
        target_lx=300.0,
        target_u0=0.60,
        lpd_limit=8.0,
    )
    assert len(ledger["rejected"]) == 2
    assert "LPD 超限" in ledger["rejected"][0]["reason_text"]
    assert "均匀度不足" in ledger["rejected"][1]["reason_text"]


def test_anti_hallucination_guard_reverse_validation() -> None:
    truth = {
        "assumptions": {"summary": {"known_from_source": 4, "assumed_with_default": 5, "must_ask": 0}},
        "sensitivity_report": {
            "calibration_status": "uncalibrated_relative_ranking_only",
            "baseline": {
                "predicted_avg_lx": 512.0,
                "predicted_u0": 0.74,
                "predicted_installed_lpd_w_m2": 6.4,
                "target_lx": 300.0,
                "target_u0": 0.60,
                "lpd_limit": 8.0,
            },
            "dimensions": [
                {"id": "dali_dimming", "cases": [{"predicted_power_saving_pct": 37.5, "predicted_dimmed_avg_lx": 320.0, "predicted_dimmed_lpd_w_m2": 4.0}]}
            ],
        },
    }

    # 1) 反向验证：向 LLM 解释输出桩注入错误照度（888.8 lx 与虚假 U0=0.95）→ 必须拦截并回退
    bad_res = sensitivity.generate_design_explanation(
        truth,
        llm_callable=lambda _p: "方案平均照度达到 888.8 lx，均匀度 U₀=0.95，满足要求。",
    )
    assert bad_res["mode"] == "llm_rejected_fallback"
    assert bad_res["guard"]["passed"] is False
    assert len(bad_res["guard"]["violations"]) >= 2
    assert "512.0 lx" in bad_res["text"]
    assert "888.8" not in bad_res["text"]

    # 2) 还原真实照度数值 → 防篡改校核通过，全绿放行
    good_res = sensitivity.generate_design_explanation(
        truth,
        llm_callable=lambda _p: "方案预估平均照度为 512.0 lx（目标 300.0 lx），均匀度 U₀=0.74，LPD=6.4 W/m²，经 DALI 调光可节能 37.5%。",
    )
    assert good_res["mode"] == "llm_verified"
    assert good_res["guard"]["passed"] is True
    assert good_res["guard"]["violations"] == []
