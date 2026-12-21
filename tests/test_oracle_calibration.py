# -*- coding: utf-8 -*-
"""Tests for A1 Oracle calibration harness and honest >=20-room gate."""
from __future__ import annotations

import copy
import json
from pathlib import Path

from optiflow.algo import Lambertian, PhotoFixture, evaluate_ies_field
from scripts.calibrate_oracle import discover_archived_runs, evaluate_oracle_dataset


def _make_rect_ir(width: float, depth: float, ceil_h: float = 3.2, nx: int = 2, ny: int = 2) -> dict:
    lums = []
    idx = 0
    for ix in range(nx):
        for iy in range(ny):
            idx += 1
            x = round((ix + 0.5) * width / nx, 3)
            y = round((iy + 0.5) * depth / ny, 3)
            lums.append(
                {
                    "symbol": f"CIRCLE-r7.6-{idx}",
                    "kind": "point",
                    "x": x,
                    "y": y,
                    "z": ceil_h,
                    "flux": 3600.0,
                    "power_w": 32.0,
                }
            )
    return {
        "storeys": [
            {
                "name": "F1",
                "spaces": [
                    {
                        "id": f"room-{width:.1f}x{depth:.1f}",
                        "name": "会议室",
                        "ceil_h": ceil_h,
                        "polygon": [[0.0, 0.0], [width, 0.0], [width, depth], [0.0, depth]],
                        "area_m2": round(width * depth, 2),
                        "luminaires": lums,
                    }
                ],
            }
        ]
    }


def _oracle_entry(width: float, depth: float, split: str = "train", avg_scale: float = 1.0) -> dict:
    ir = _make_rect_ir(width, depth)
    sp = ir["storeys"][0]["spaces"][0]
    fixtures = [
        PhotoFixture(
            x=lum["x"],
            y=lum["y"],
            height=lum["z"] - 0.75,
            distribution=Lambertian(flux=3600.0),
            power_w=32.0,
        )
        for lum in sp["luminaires"]
    ]
    truth = evaluate_ies_field(sp["polygon"], fixtures, workplane_m=0.75, maintenance_factor=0.80)
    return {
        "room_id": f"room-{width:.1f}x{depth:.1f}-{split}",
        "ir": ir,
        "measured_avg_lx": truth["predicted_avg_lx"] * avg_scale,
        "measured_u0": truth["predicted_u0"],
        "workplane_m": 0.75,
        "maintenance_factor": 0.80,
        "split": split,
    }


def test_refuses_calibration_below_20_distinct_rooms() -> None:
    # 19 distinct rooms + 6 duplicate fingerprints = 25 entries, still < 20 distinct rooms
    entries = [_oracle_entry(6.0 + 0.5 * i, 5.0, split="blind" if i < 5 else "train") for i in range(19)]
    for j in range(6):
        dup = copy.deepcopy(entries[0])
        dup["room_id"] = f"dup-{j}"
        entries.append(dup)

    rep = evaluate_oracle_dataset(entries)
    assert rep["calibrated"] is False
    assert rep["calibration_status"] == "uncalibrated_relative_ranking_only"
    assert rep["summary"]["n_distinct_rooms"] == 19
    assert any("distinct_rooms_insufficient" in r for r in rep["blocking_reasons"])


def test_passes_calibration_when_20_distinct_rooms_and_blind_pass() -> None:
    entries = [
        _oracle_entry(5.0 + 0.4 * i, 4.0 + 0.2 * (i % 5), split="blind" if i >= 16 else "train")
        for i in range(20)
    ]
    rep = evaluate_oracle_dataset(entries)
    assert rep["calibrated"] is True
    assert rep["calibration_status"] == "calibrated_within_10pct"
    assert rep["summary"]["n_distinct_rooms"] == 20
    assert rep["summary"]["n_blind_distinct_rooms"] == 4
    assert rep["summary"]["blind_pass_rate"] == 1.0
    assert rep["blocking_reasons"] == []


def test_fails_calibration_when_blind_error_exceeds_threshold() -> None:
    entries = [_oracle_entry(5.0 + 0.4 * i, 4.5, split="train") for i in range(16)]
    # 4 blind rooms with 35% mismatch against measured
    entries.extend(_oracle_entry(12.0 + 0.4 * i, 5.5, split="blind", avg_scale=1.35) for i in range(4))
    rep = evaluate_oracle_dataset(entries)
    assert rep["calibrated"] is False
    assert rep["calibration_status"] == "uncalibrated_relative_ranking_only"
    assert rep["summary"]["blind_pass_rate"] == 0.0
    assert any("blind_pass_rate_below_gate" in r for r in rep["blocking_reasons"])


def test_discover_archived_runs_and_evaluate(tmp_path: Path) -> None:
    r1 = tmp_path / "run-demo" / "artifacts"
    r1.mkdir(parents=True)
    ir = _make_rect_ir(8.0, 6.0)
    (r1 / "ir.json").write_text(json.dumps(ir), encoding="utf-8")
    (r1 / "report.json").write_text(
        json.dumps({"surfaces": [{"role": "room_workplane", "height_m": 0.75, "avg_lx": 500.0, "u0": 0.65}]}),
        encoding="utf-8",
    )
    entries = discover_archived_runs(tmp_path)
    assert len(entries) == 1
    rep = evaluate_oracle_dataset(entries)
    assert rep["calibrated"] is False
    assert rep["summary"]["n_evaluated"] == 1
    assert rep["results"][0]["room_id"] == "run-demo"
