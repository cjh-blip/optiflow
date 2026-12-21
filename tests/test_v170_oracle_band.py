# -*- coding: utf-8 -*-
"""v1.7.0 单元测试：Oracle 20+ 房门禁与 M1 assumptions.py 两档误差带联动。"""
from __future__ import annotations

from optiflow import assumptions
from optiflow.algo import Lambertian, PhotoFixture, evaluate_ies_field
from optiflow.illuminance_calibration import build_calibration_band
from scripts.calibrate_oracle import evaluate_oracle_dataset


def _make_ir_and_entry(w: float, d: float, split: str, scale: float = 1.0) -> dict:
    lums = [
        {"symbol": f"C-{i}", "kind": "point", "x": round((ix + 0.5) * w / 2, 3), "y": round((iy + 0.5) * d / 2, 3), "z": 3.0, "flux": 3600.0, "power_w": 32.0}
        for i, (ix, iy) in enumerate(((0, 0), (0, 1), (1, 0), (1, 1)))
    ]
    ir = {
        "storeys": [
            {
                "name": "F1",
                "spaces": [
                    {
                        "id": f"R-{w:.1f}-{d:.1f}",
                        "name": "会议室",
                        "ceil_h": 3.0,
                        "polygon": [[0.0, 0.0], [w, 0.0], [w, d], [0.0, d]],
                        "area_m2": round(w * d, 2),
                        "luminaires": lums,
                    }
                ],
            }
        ]
    }
    fx = [PhotoFixture(x=lum["x"], y=lum["y"], height=2.25, distribution=Lambertian(flux=3600.0), power_w=32.0) for lum in lums]
    pred = evaluate_ies_field([[0.0, 0.0], [w, 0.0], [w, d], [0.0, d]], fx, workplane_m=0.75, maintenance_factor=0.80)
    return {
        "room_id": f"R-{w:.1f}-{d:.1f}-{split}",
        "ir": ir,
        "measured_avg_lx": pred["predicted_avg_lx"] * scale,
        "measured_u0": pred["predicted_u0"],
        "split": split,
    }


def test_calibration_band_two_tier_gate_and_assumptions_link() -> None:
    # 1) < 20 独立房型必须维持 uncalibrated_relative_ranking_only
    small_entries = [_make_ir_and_entry(6.0 + 0.5 * i, 5.0, "blind" if i < 4 else "train") for i in range(10)]
    rep_small = evaluate_oracle_dataset(small_entries)
    assert rep_small["calibrated"] is False
    assert rep_small["calibration_band"] is None

    band_small = build_calibration_band(rep_small, predicted_avg_lx=400.0)
    assert band_small["calibration_status"] == "uncalibrated_relative_ranking_only"
    assert band_small["band_80_lx"] if "band_80_lx" in band_small else True
    assert band_small["calibration_band"] is None

    a_small = assumptions.audit_assumptions(small_entries[0]["ir"], calibration_report=rep_small)
    assert a_small["calibration_status"] == assumptions.CALIBRATION_UNVERIFIED

    # 2) >= 20 独立房型 + 盲测达标 -> 升级为 calibrated_with_band 并输出 80%/95% 区间
    full_entries = [
        _make_ir_and_entry(5.0 + 0.4 * i, 4.0 + 0.2 * (i % 5), "blind" if i >= 16 else "train", scale=1.03)
        for i in range(20)
    ]
    rep_full = evaluate_oracle_dataset(full_entries)
    assert rep_full["calibrated"] is True
    assert isinstance(rep_full["calibration_band"], dict)

    band_full = build_calibration_band(rep_full, predicted_avg_lx=400.0)
    assert band_full["calibration_status"] == "calibrated_with_band"
    b = band_full["calibration_band"]
    assert len(b["band_80_lx"]) == 2 and len(b["band_95_lx"]) == 2
    assert b["band_80_lx"][0] < 400.0 < b["band_80_lx"][1]

    a_full = assumptions.audit_assumptions(full_entries[0]["ir"], calibration_report=rep_full)
    assert a_full["calibration_status"] == assumptions.CALIBRATION_BAND
    assert a_full["physics_boundary"]["calibration_band"] is not None
