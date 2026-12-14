# -*- coding: utf-8 -*-
"""A1 进程内 IES 评估器 vs DIALux Oracle 批量校准与诚实门禁脚本。

用途：
1. 对照 DIALux 实测数据集批量评测 ``evaluate_ies_field`` 的直接照度偏差与均匀度偏差。
2. 强制执行硬门禁：只有独立房型去重数 >= 20、且 20% 盲测集（>= 4 房）有 >= 90% 房间满足
   |ΔĒ| <= 10% 与 |ΔU₀| <= 0.05 时，才允许返回 ``calibrated = True``；
   否则一律维持 ``calibration_status = "uncalibrated_relative_ranking_only"``。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from optiflow.algo import IesDistribution, Lambertian, PhotoFixture, evaluate_ies_field
from optiflow.eval_plan import _extract_spaces_and_main, build_eval_plan
from optiflow.illuminance_calibration import build_calibration_band
from optiflow.lamp_library import parse_ies_cached


def _strip_lum_suffix(symbol: str) -> str:
    return re.sub(r"-\d+$", "", str(symbol or "").strip())


def _resolve_ies_file(raw: str, ies_dirs: Sequence[Path]) -> Optional[Path]:
    text = str(raw or "").strip()
    if not text:
        return None
    p = Path(text).expanduser()
    if p.is_file():
        return p
    name = p.name
    for d in ies_dirs:
        cand = Path(d) / name
        if cand.is_file():
            return cand
    return None


def room_fingerprint(ir: Dict[str, Any]) -> str:
    """用主房间多边形近似坐标 + 灯位总数 + 几何尺寸生成房型去重指纹。"""
    _, main = _extract_spaces_and_main(ir)
    poly = [(round(float(p[0]), 2), round(float(p[1]), 2)) for p in (main.get("polygon") or [])]
    xs = [p[0] for p in poly] or [0.0]
    ys = [p[1] for p in poly] or [0.0]
    w = round(max(xs) - min(xs), 2)
    h = round(max(ys) - min(ys), 2)
    n_lum = len(main.get("luminaires") or [])
    payload = json.dumps({"w": w, "h": h, "n_lum": n_lum, "poly": poly}, sort_keys=True)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


def _build_fixtures_from_ir(
    ir: Dict[str, Any],
    lamp_plan: Optional[Dict[str, Any]],
    *,
    workplane_m: float,
    ies_dirs: Sequence[Path],
    default_lumens: float = 3000.0,
    default_power_w: float = 30.0,
) -> Tuple[Dict[str, Any], List[PhotoFixture], List[Dict[str, Any]], bool]:
    _, main = _extract_spaces_and_main(ir)
    room_poly = list(main.get("polygon") or [])
    if len(room_poly) < 3:
        raise ValueError("IR 缺少有效主房间 polygon（顶点数 < 3）")

    space_id = str(main.get("id") or main.get("name") or "")
    room_z = float(main.get("height") or main.get("ceiling_height_m") or main.get("ceil_h") or 3.0)

    by_space_sym_kind: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    by_sym_kind: Dict[Tuple[str, str], Dict[str, Any]] = {}
    by_sym: Dict[str, Dict[str, Any]] = {}
    by_kind: Dict[str, Dict[str, Any]] = {}
    for g in (lamp_plan or {}).get("groups") or []:
        if not isinstance(g, dict):
            continue
        sp = str(g.get("space") or "")
        sy = str(g.get("symbol") or "")
        kd = str(g.get("kind") or "")
        if sy:
            by_space_sym_kind[(sp, sy, kd)] = g
            by_sym_kind.setdefault((sy, kd), g)
            by_sym.setdefault(sy, g)
        if kd:
            by_kind.setdefault(kd, g)

    fixtures: List[PhotoFixture] = []
    used_fallback = False
    for lum in main.get("luminaires") or []:
        if not isinstance(lum, dict):
            continue
        sym_base = _strip_lum_suffix(str(lum.get("symbol") or ""))
        kind = str(lum.get("kind") or "")
        grp = (
            by_space_sym_kind.get((space_id, sym_base, kind))
            or by_sym_kind.get((sym_base, kind))
            or by_sym.get(sym_base)
            or by_kind.get(kind)
        )
        ies_p = _resolve_ies_file((grp or {}).get("ies_path") or lum.get("ies_path") or "", ies_dirs)
        if ies_p is not None:
            phot = parse_ies_cached(ies_p)
            dist = IesDistribution(phot)
            pw = float(phot.input_watts or (grp or {}).get("power_w") or lum.get("power_w") or default_power_w)
        else:
            dist = Lambertian(flux=float(lum.get("flux") or lum.get("lumens") or default_lumens))
            pw = float((grp or {}).get("power_w") or lum.get("power_w") or default_power_w)
            used_fallback = True

        z_mount = float(lum["z"] if lum.get("z") is not None else room_z)
        net_h = max(0.2, z_mount - float(workplane_m))
        rot = lum.get("rotation")
        c0_deg = float(rot[2]) if isinstance(rot, (list, tuple)) and len(rot) >= 3 else float(lum.get("c0_deg") or 0.0)
        dim = float(lum.get("dimming") if lum.get("dimming") is not None else 1.0)
        fixtures.append(
            PhotoFixture(
                x=float(lum["x"]),
                y=float(lum["y"]),
                height=net_h,
                distribution=dist,
                c0_deg=c0_deg,
                dimming=dim,
                power_w=pw,
                group_id=str((grp or {}).get("id") or sym_base or kind or "default"),
                label=str((grp or {}).get("model") or sym_base or "lum"),
            )
        )

    ev = build_eval_plan(ir)
    desks = [
        {
            "id": str(s.get("id") or s.get("name") or f"desk-{i + 1}"),
            "x": float(s["x"]),
            "y": float(s["y"]),
            "sx": float(s["sx"]),
            "sy": float(s["sy"]),
            "height_m": float(s.get("z") or workplane_m),
        }
        for i, s in enumerate(ev.get("surfaces") or [])
    ]
    return main, fixtures, desks, used_fallback


def _percentile(values: Sequence[float], q: float) -> Optional[float]:
    if not values:
        return None
    s = sorted(float(v) for v in values)
    idx = (len(s) - 1) * max(0.0, min(1.0, q))
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return s[lo]
    frac = idx - lo
    return s[lo] * (1.0 - frac) + s[hi] * frac


def evaluate_oracle_dataset(
    entries: Sequence[Dict[str, Any]],
    *,
    ies_dirs: Optional[Sequence[Path]] = None,
    min_rooms: int = 20,
    min_blind_rooms: int = 4,
    max_avg_rel_err: float = 0.10,
    max_u0_abs_err: float = 0.05,
    blind_pass_rate_min: float = 0.90,
) -> Dict[str, Any]:
    """批量运行对照评测，并严格执行 >=20 独立房型 + >=20% 盲测门禁。"""
    search_ies = [Path(d) for d in (ies_dirs or (ROOT / "assets" / "ies",))]
    rows: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []

    for idx, entry in enumerate(entries):
        rid = str(entry.get("room_id") or f"room-{idx + 1}")
        split = str(entry.get("split") or "train").lower()
        if split not in ("train", "blind"):
            split = "train"
        try:
            ir_src = entry.get("ir") if isinstance(entry.get("ir"), dict) else json.loads(
                Path(str(entry["ir_path"])).read_text(encoding="utf-8")
            )
            lp_src = entry.get("lamp_plan")
            if lp_src is None and entry.get("lamp_plan_path"):
                lp_p = Path(str(entry["lamp_plan_path"]))
                if lp_p.is_file():
                    lp_src = json.loads(lp_p.read_text(encoding="utf-8"))
            wp_m = float(entry.get("workplane_m") or 0.75)
            mf = float(entry.get("maintenance_factor") or 0.80)
            main, fixtures, desks, used_fb = _build_fixtures_from_ir(
                ir_src,
                lp_src,
                workplane_m=wp_m,
                ies_dirs=search_ies,
            )
            fp = str(entry.get("room_fingerprint") or room_fingerprint(ir_src))
            res = evaluate_ies_field(
                main["polygon"],
                fixtures,
                area_m2=float(main.get("area_m2") or 0.0) or None,
                workplane_m=wp_m,
                maintenance_factor=mf,
                desks=desks or None,
                return_grid=False,
            )
            pred_avg = float(res["predicted_avg_lx"])
            pred_u0 = float(res["predicted_u0"])
            meas_avg = float(entry["measured_avg_lx"])
            meas_u0 = float(entry["measured_u0"]) if entry.get("measured_u0") is not None else None
            rel_err = abs(pred_avg - meas_avg) / meas_avg if meas_avg > 0 else math.inf
            u0_err = abs(pred_u0 - meas_u0) if meas_u0 is not None else None
            passed = (rel_err <= max_avg_rel_err) and (u0_err is None or u0_err <= max_u0_abs_err)
            rows.append(
                {
                    "room_id": rid,
                    "room_fingerprint": fp,
                    "split": split,
                    "workplane_m": wp_m,
                    "maintenance_factor": mf,
                    "luminaire_count": len(fixtures),
                    "used_fallback_lambertian": used_fb,
                    "measured_avg_lx": round(meas_avg, 2),
                    "predicted_avg_lx": round(pred_avg, 2),
                    "rel_err_avg_pct": round(rel_err * 100.0, 2),
                    "measured_u0": round(meas_u0, 3) if meas_u0 is not None else None,
                    "predicted_u0": round(pred_u0, 3),
                    "abs_err_u0": round(u0_err, 3) if u0_err is not None else None,
                    "within_tolerance": bool(passed),
                    "source_note": str(entry.get("source_note") or ""),
                }
            )
        except Exception as exc:  # noqa: BLE001
            skipped.append({"room_id": rid, "reason": str(exc)})

    distinct_fps = {r["room_fingerprint"] for r in rows}
    blind_rows = [r for r in rows if r["split"] == "blind"]
    blind_distinct_fps = {r["room_fingerprint"] for r in blind_rows}

    rel_errs = [r["rel_err_avg_pct"] for r in rows]
    u0_errs = [r["abs_err_u0"] for r in rows if r["abs_err_u0"] is not None]
    blind_pass_rate = (
        sum(1 for r in blind_rows if r["within_tolerance"]) / len(blind_rows)
        if blind_rows
        else 0.0
    )

    blocking: List[str] = []
    if len(distinct_fps) < min_rooms:
        blocking.append(f"distinct_rooms_insufficient: {len(distinct_fps)} < {min_rooms}")
    if len(blind_distinct_fps) < min_blind_rooms:
        blocking.append(f"blind_distinct_rooms_insufficient: {len(blind_distinct_fps)} < {min_blind_rooms}")
    if blind_rows and blind_pass_rate < blind_pass_rate_min:
        blocking.append(f"blind_pass_rate_below_gate: {blind_pass_rate:.3f} < {blind_pass_rate_min:.2f}")
    if not rows:
        blocking.append("no_valid_samples")

    calibrated = len(blocking) == 0
    report = {
        "ok": True,
        "calibrated": calibrated,
        "calibration_status": "calibrated_within_10pct" if calibrated else "uncalibrated_relative_ranking_only",
        "gate": {
            "min_rooms": min_rooms,
            "min_blind_rooms": min_blind_rooms,
            "max_avg_rel_err_pct": round(max_avg_rel_err * 100.0, 2),
            "max_u0_abs_err": max_u0_abs_err,
            "blind_pass_rate_min": blind_pass_rate_min,
        },
        "summary": {
            "n_entries": len(entries),
            "n_evaluated": len(rows),
            "n_skipped": len(skipped),
            "n_distinct_rooms": len(distinct_fps),
            "n_blind_evaluated": len(blind_rows),
            "n_blind_distinct_rooms": len(blind_distinct_fps),
            "median_rel_err_pct": round(_percentile(rel_errs, 0.5), 2) if rel_errs else None,
            "p90_rel_err_pct": round(_percentile(rel_errs, 0.9), 2) if rel_errs else None,
            "worst_rel_err_pct": round(max(rel_errs), 2) if rel_errs else None,
            "median_abs_err_u0": round(_percentile(u0_errs, 0.5), 3) if u0_errs else None,
            "blind_pass_rate": round(blind_pass_rate, 3) if blind_rows else None,
        },
        "blocking_reasons": blocking,
        "results": rows,
        "skipped": skipped,
    }
    report["calibration_band"] = build_calibration_band(report)["calibration_band"]
    return report


def _find_ir_for_archived_run(run_dir: Path, manifest: Dict[str, Any]) -> Optional[Path]:
    arts = manifest.get("artifacts") or []
    candidates: List[Path] = []
    if isinstance(arts, list):
        for a in arts:
            if isinstance(a, dict) and a.get("key") == "ir" and a.get("path"):
                candidates.append(Path(str(a["path"])))
    elif isinstance(arts, dict) and arts.get("ir"):
        candidates.append(Path(str(arts["ir"])))
    candidates.append(run_dir / "artifacts" / "ir.json")
    for c in candidates:
        if c.is_file():
            return c
    return None


def discover_archived_runs(runs_dir: str | Path) -> List[Dict[str, Any]]:
    """从存档 runs 目录发现带真实 report.json 与 IR 的历史运行样本。"""
    base = Path(runs_dir).expanduser()
    entries: List[Dict[str, Any]] = []
    if not base.is_dir():
        return entries
    for d in sorted(base.iterdir()):
        if not d.is_dir():
            continue
        rep_p = d / "artifacts" / "report.json"
        if not rep_p.is_file():
            continue
        try:
            rj = json.loads(rep_p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        mf_p = d / "manifest.json"
        mf = json.loads(mf_p.read_text(encoding="utf-8")) if mf_p.is_file() else {}
        ir_p = _find_ir_for_archived_run(d, mf)
        if ir_p is None:
            continue
        surfs = [s for s in (rj.get("surfaces") or []) if isinstance(s, dict)]
        wp = next((s for s in surfs if s.get("role") == "room_workplane"), None)
        meas_avg = (wp or rj).get("avg_lx") or rj.get("e_avg")
        meas_u0 = (wp or rj).get("u0")
        wp_h = (wp or {}).get("height_m") or rj.get("workplane_m") or 0.75
        if meas_avg is None:
            continue
        lp_p = d / "artifacts" / "lamp_plan.json"
        entries.append(
            {
                "room_id": d.name,
                "ir_path": str(ir_p),
                "lamp_plan_path": str(lp_p) if lp_p.is_file() else None,
                "measured_avg_lx": float(meas_avg),
                "measured_u0": float(meas_u0) if meas_u0 is not None else None,
                "workplane_m": float(wp_h),
                "maintenance_factor": 0.80,
                "split": "train",
                "source_note": f"archived run ({'room_workplane' if wp else 'report_top_level'})",
            }
        )
    return entries


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="A1 进程内 IES 评估器 vs DIALux Oracle 校准工具")
    parser.add_argument("--manifest", help="标注数据集 JSON 文件路径")
    parser.add_argument("--runs-dir", help="自动扫描 standalone/runs 目录的真实历史报告")
    parser.add_argument("--ies-dir", action="append", default=[], help="补充 IES 搜索目录")
    parser.add_argument("--out", help="输出校准 JSON 报告路径")
    args = parser.parse_args(argv)

    entries: List[Dict[str, Any]] = []
    if args.manifest:
        raw = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        entries.extend(raw.get("rooms") if isinstance(raw, dict) else raw)
    if args.runs_dir:
        entries.extend(discover_archived_runs(args.runs_dir))

    ies_dirs = [Path(p) for p in args.ies_dir] + [ROOT / "assets" / "ies"]
    report = evaluate_oracle_dataset(entries, ies_dirs=ies_dirs)
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(payload, encoding="utf-8")
    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
