"""照度算法口径的单例校准记录（与 U0 校准分开）。

样本仍是 36 盏 OPPLE / 9.57 × 12.97 × 3.0 m / 工作面 0.85 m 那一组：
- DIALux 实算：714 lx，MF 0.80，反射系数 70/50/20，36 × 3500 lm；
- 算法：603.9 lx，K=2.5613，UF=0.7437，MF=0.80。

由 E = N·Φ·UF·MF/A 反推，DIALux 的等效 UF 为 0.8792；算法表值 0.7437，
差 0.1355。反射率相同、MF 只扣一次（603.9 / 0.8 = 754.9，603.9 × 0.8 =
483.1，714 不在双扣位置），所以主因是 UF 表低估了含反射的总利用系数，
灯配光差异也可能贡献一部分。不能把这条和 U0 校准合并成一句「校准」。
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

DIALux_ILLUMINANCE_CALIBRATION: Dict[str, Any] = {
    "case": "DIALux d90a5afe / 36 盏 OPPLE 面板灯",
    "room_m": [9.57, 12.97, 3.0],
    "area_m2": 124.12,
    "work_plane_m": 0.85,
    "count": 36,
    "flux_per_fixture_lm": 3500.0,
    "maintenance_factor": 0.80,
    "reflectance": {"ceiling": 0.70, "wall": 0.50, "floor": 0.20},
    "algorithm": {
        "illuminance_lx": 603.9,
        "room_index": 2.5613,
        "uf": 0.7437,
        "e_without_mf_lx": 754.9,
        "e_double_mf_lx": 483.1,
    },
    "dialux": {
        "illuminance_lx": 714.0,
        "implied_uf": 0.8792,
        "maintenance_factor": 0.80,
        "reflectance": {"ceiling": 0.70, "wall": 0.50, "floor": 0.20},
    },
    "algorithm_minus_dialux_pct": -15.42,
    "uf_gap": 0.1355,
    "source": (
        "D:/光枢/02_真机与DIALux/历史重写前备份_20261027/"
        "OptiFlow-pre-rewrite-20261027/build/dialux/dialux-d90a5afe.stf；"
        "照明优化/_dwg_analysis/执行日志_20261006_SOP复跑.md: "
        "714 lx / 0.68 / MF 0.80 / 反射 70/50/20 / 36 件 3500 lm"
    ),
    "finding": (
        "反射率一致、MF 只扣一次，不是这两项；算法 UF 表 0.7437 对 DIALux "
        "反推 0.8792 低 0.1355，主因是 UF 表没有把二次反射充分计入（灯配光差异"
        "也可能贡献）。在照度链路定下来之前，LPD 只写算法口径，不写结论。"
    ),
}


def calibration_assumption() -> str:
    """给 LayoutPlan.assumptions 的一句话；与 U0 校准分开写。"""
    return (
        "照度口径校准（单例）：同一组 36 盏 OPPLE 坐标（9.57×12.97×3.0 m，"
        "工作面 0.85 m，反射 70/50/20，MF 0.80）算法 603.9 lx，DIALux 714 lx，"
        "偏差 −15.4%；算法 K=2.5613、UF=0.7437，DIALux 反推 UF=0.8792，"
        "UF 差 0.1355。反射率一致、MF 只扣一次；主因是 UF 表低估含反射的利用系数。"
        "LPD 只写算法口径，暂不作结论"
    )


def k_scaling_assumption() -> str:
    """K 越大缺口的预期区间，未验证；用于大空间预警。"""
    return (
        "照度缺口预期随房间指数 K 增大：当前两点 K=1.55 约 8.5%~11.8%、"
        "K=2.56 约 15.4%；K=3~4 的大空间（展厅/厂房）预期缺口可能 20%~25%，"
        "这是未验证的预期，需第三个 K≥3 的校准点确认，不能据此直接改 UF 表"
    )


def calibration_metric_status() -> str:
    """给 RoomPlan.metric_status 的短状态；与 U0 的状态分开。"""
    return "single_case:-15.4%"


def _quantile(vals: Sequence[float], q: float) -> float:
    s = sorted(float(v) for v in vals)
    if not s:
        return 0.0
    idx = (len(s) - 1) * max(0.0, min(1.0, q))
    lo, hi = int(math.floor(idx)), int(math.ceil(idx))
    if lo == hi:
        return s[lo]
    return s[lo] * (1.0 - (idx - lo)) + s[hi] * (idx - lo)


def build_calibration_band(
    oracle_report: Optional[Dict[str, Any]],
    *,
    predicted_avg_lx: Optional[float] = None,
) -> Dict[str, Any]:
    """根据 Oracle 对账报告与 >=20 房/盲测门禁输出两档校准误差带。"""
    rep = oracle_report if isinstance(oracle_report, dict) else {}
    summary = rep.get("summary") if isinstance(rep.get("summary"), dict) else {}
    gate = rep.get("gate") if isinstance(rep.get("gate"), dict) else {}
    min_rooms = int(gate.get("min_rooms") or 20)
    min_blind = int(gate.get("min_blind_rooms") or 4)
    min_rate = float(gate.get("blind_pass_rate_min") or 0.90)

    n_dist = int(summary.get("n_distinct_rooms") or 0)
    n_blind = int(summary.get("n_blind_distinct_rooms") or 0)
    b_rate = summary.get("blind_pass_rate")
    calibrated = bool(
        rep.get("calibrated")
        and n_dist >= min_rooms
        and n_blind >= min_blind
        and b_rate is not None
        and float(b_rate) >= min_rate
    )

    if not calibrated:
        reasons = list(rep.get("blocking_reasons") or [])
        if not reasons:
            reasons.append("oracle_gate_not_met")
        return {
            "calibrated": False,
            "calibration_status": "uncalibrated_relative_ranking_only",
            "n_distinct_rooms": n_dist,
            "n_blind_distinct_rooms": n_blind,
            "blocking_reasons": reasons,
            "calibration_band": None,
        }

    results = [r for r in (rep.get("results") or []) if isinstance(r, dict) and r.get("rel_err_avg_pct") is not None]
    errs = [float(r["rel_err_avg_pct"]) for r in results]
    p80 = round(_quantile(errs, 0.80) if errs else float(summary.get("p90_rel_err_pct") or 10.0), 2)
    p95 = round(_quantile(errs, 0.95) if errs else float(summary.get("worst_rel_err_pct") or 12.0), 2)
    band: Dict[str, Any] = {
        "n_distinct_rooms": n_dist,
        "n_blind_distinct_rooms": n_blind,
        "blind_pass_rate": round(float(b_rate), 3),
        "p80_rel_err_pct": p80,
        "p95_rel_err_pct": p95,
    }
    if predicted_avg_lx is not None and predicted_avg_lx > 0:
        p_lx = float(predicted_avg_lx)
        band["predicted_avg_lx"] = round(p_lx, 1)
        band["band_80_lx"] = [round(p_lx * (1.0 - p80 / 100.0), 1), round(p_lx * (1.0 + p80 / 100.0), 1)]
        band["band_95_lx"] = [round(p_lx * (1.0 - p95 / 100.0), 1), round(p_lx * (1.0 + p95 / 100.0), 1)]

    return {
        "calibrated": True,
        "calibration_status": "calibrated_with_band",
        "n_distinct_rooms": n_dist,
        "n_blind_distinct_rooms": n_blind,
        "blocking_reasons": [],
        "calibration_band": band,
    }


__all__ = [
    "DIALux_ILLUMINANCE_CALIBRATION",
    "build_calibration_band",
    "calibration_assumption",
    "calibration_metric_status",
    "k_scaling_assumption",
]
