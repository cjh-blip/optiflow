# -*- coding: utf-8 -*-
"""M4 · What-If 4 维反事实敏感性扫描、淘汰账本、防篡改校核闸与报告片段渲染。

设计纪律：
- 仅 Python 标准库 + NumPy；100% 离线确定性可跑。
- 全量预估指标强制带 ``predicted_`` 前缀，标定状态默认 ``uncalibrated_relative_ranking_only``。
- What-If 4 维扰动全扫描耗时目标 < 150 ms。
- LLM 润色必须经过 ``verify_explanation_numbers`` 防篡改校核，异常即回退确定性模板。
"""
from __future__ import annotations

import html as _html
import re
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from .algo.dimming import optimize_dali_dimming
from .algo.lumen import room_index, uf_lookup
from .algo.photometry_eval import (
    CALIBRATION_STATUS,
    PREDICTED_DISCLAIMER,
    _fixture_power_w,
    _norm_ring,
    _stats_for_values,
    build_response_matrix,
    sample_polygon_grid,
)
from .algo.uniformity import PhotoFixture
from .geometry import polygon_area
from .llm_client import chat_json, resolve_llm_config

_CLAIM_PATTERNS: Tuple[Tuple[str, str, float], ...] = (
    ("illuminance_lx", r"(-?\d+(?:\.\d+)?)\s*(?:lx|lux)\b", 0.5),
    ("u0", r"(?:U0|U₀|均匀度(?:\s*U[0₀])?)\s*(?:[:=≈为是]|<=|>=|<|>)?\s*(\d+(?:\.\d+)?)", 0.015),
    ("lpd_w_m2", r"(-?\d+(?:\.\d+)?)\s*W/m[²2]", 0.08),
    ("lpd_tag", r"LPD\s*(?:[:=≈为是]|<=|>=|<|>)?\s*(\d+(?:\.\d+)?)", 0.08),
    ("percent", r"([+-]?\d+(?:\.\d+)?)\s*%", 0.25),
    ("power_w", r"(-?\d+(?:\.\d+)?)\s*W\b(?!/m)", 0.5),
    ("flux_lm", r"(-?\d+(?:\.\d+)?)\s*lm\b", 5.0),
    ("pdf_page", r"(?:PDF\s*第\s*|p\.)(\d+)\s*页?", 0.0),
)


def _room_dims_from_ring(ring: Sequence[Tuple[float, float]]) -> Tuple[float, float, float]:
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    length = max(1.0, max(xs) - min(xs))
    width = max(1.0, max(ys) - min(ys))
    area = float(polygon_area(ring))
    return length, width, area


def _safe_uf(k_val: float, ceil_r: float, wall_r: float) -> float:
    c = max(0.30, min(0.80, float(ceil_r)))
    w = max(0.10, min(0.70, float(wall_r)))
    return float(uf_lookup(k_val, c, w))


def run_what_if_sensitivity(
    room_polygon: Sequence[Any],
    fixtures: Sequence[PhotoFixture],
    *,
    area_m2: Optional[float] = None,
    mount_height_m: float = 3.0,
    workplane_m: float = 0.75,
    reflectance: Tuple[float, float, float] = (0.70, 0.50, 0.20),
    maintenance_factor: float = 0.80,
    target_lx: float = 300.0,
    target_u0: float = 0.60,
    lpd_limit: float = 8.0,
    spacing: float = 0.65,
    margin: float = 0.50,
    occlusion: bool = True,
) -> Dict[str, Any]:
    """执行 4 维（反射比/MF/挂高Z/DALI调光）毫秒级 What-If 敏感性扫描。"""
    t0 = time.perf_counter()
    ring = _norm_ring(room_polygon)
    length, width, poly_area = _room_dims_from_ring(ring)
    area = float(area_m2) if area_m2 and area_m2 > 0 else poly_area
    _, _, _, room_pts = sample_polygon_grid(ring, spacing=spacing, margin=margin)

    weights = np.asarray([float(f.dimming) for f in fixtures], dtype=np.float64) if fixtures else np.zeros((0,), dtype=np.float64)
    powers = np.asarray([_fixture_power_w(f) for f in fixtures], dtype=np.float64) if fixtures else np.zeros((0,), dtype=np.float64)
    installed_w = float(np.sum(powers))
    installed_lpd = (installed_w / area) if area > 0 else 0.0

    A_base = build_response_matrix(
        room_pts,
        fixtures,
        maintenance_factor=maintenance_factor,
        walls=ring,
        occlusion=occlusion,
    )
    E_base = A_base @ weights if fixtures else np.zeros((len(room_pts),), dtype=np.float64)
    base_stats = _stats_for_values(E_base)
    base_avg = float(base_stats["predicted_avg_lx"])
    base_u0 = float(base_stats["predicted_u0"])

    # 1) 表面反射比扰动（基于 lumen.py 利用系数比值映射互反射弹性）
    eff_mount = max(workplane_m + 0.5, float(mount_height_m))
    k_val = room_index(length, width, eff_mount, workplane_m)
    c_base, w_base, f_base = reflectance
    uf_base = _safe_uf(k_val, c_base, w_base)
    refl_cases: List[Dict[str, Any]] = []
    for label, c_r, w_r, f_r in (
        ("地面改浅瓷砖 (0.10→0.30)", c_base, w_base, 0.30),
        ("地面改深地毯 (0.20→0.10)", c_base, w_base, 0.10),
        ("墙面降为深色 (0.50→0.30)", c_base, 0.30, f_base),
        ("顶/墙低反射 (0.50/0.30)", 0.50, 0.30, 0.10),
        ("高反装修 (0.80/0.70)", 0.80, 0.70, 0.30),
    ):
        uf_new = _safe_uf(k_val, c_r, w_r)
        floor_factor = 1.0 + 0.14 * (f_r - f_base)
        scale = (uf_new / uf_base) * floor_factor if uf_base > 0 else 1.0
        pred_lx = round(base_avg * scale, 1)
        delta_pct = round((scale - 1.0) * 100.0, 1)
        headroom_pct = round(max(0.0, (1.0 - float(target_lx) / pred_lx) * 100.0), 1) if pred_lx > float(target_lx) else 0.0
        refl_cases.append({
            "scenario": label,
            "reflectance": {"ceiling": c_r, "wall": w_r, "floor": f_r},
            "uf": round(uf_new, 4),
            "predicted_avg_lx": pred_lx,
            "delta_avg_pct": delta_pct,
            "predicted_dimming_headroom_pct": headroom_pct,
            "predicted_meets_target": pred_lx >= float(target_lx),
        })

    # 2) 维护系数 MF 扰动（线性缩放）
    mf_cases: List[Dict[str, Any]] = []
    for label, mf_new in (
        ("重积尘工况 (MF=0.70)", 0.70),
        ("标准办公 (MF=0.80)", 0.80),
        ("洁净高维护 (MF=0.85)", 0.85),
    ):
        ratio = mf_new / float(maintenance_factor) if maintenance_factor > 0 else 1.0
        pred_lx = round(base_avg * ratio, 1)
        margin_pct = round(((pred_lx - float(target_lx)) / float(target_lx)) * 100.0, 1) if target_lx > 0 else 0.0
        mf_cases.append({
            "scenario": label,
            "maintenance_factor": mf_new,
            "predicted_avg_lx": pred_lx,
            "predicted_u0": base_u0,
            "delta_avg_pct": round((ratio - 1.0) * 100.0, 1),
            "target_margin_pct": margin_pct,
            "predicted_meets_target": pred_lx >= float(target_lx),
        })

    # 3) 吊顶挂高 Z 扰动 (±0.3 m)
    z_cases: List[Dict[str, Any]] = []
    for label, dz in (("吊顶降高 -0.3 m", -0.3), ("基准挂高 +0.0 m", 0.0), ("吊顶抬高 +0.3 m", 0.3)):
        if dz == 0.0 or not fixtures:
            st_z = base_stats
        else:
            shifted = [
                PhotoFixture(
                    x=f.x,
                    y=f.y,
                    height=max(0.5, float(f.height) + dz),
                    distribution=f.distribution,
                    c0_deg=f.c0_deg,
                    dimming=f.dimming,
                    power_w=f.power_w,
                    group_id=f.group_id,
                    label=f.label,
                )
                for f in fixtures
            ]
            A_z = build_response_matrix(room_pts, shifted, maintenance_factor=maintenance_factor, walls=ring, occlusion=occlusion)
            st_z = _stats_for_values(A_z @ weights)
        d_pct = round(((st_z["predicted_avg_lx"] - base_avg) / base_avg) * 100.0, 1) if base_avg > 0 else 0.0
        z_cases.append({
            "scenario": label,
            "delta_z_m": dz,
            "predicted_avg_lx": st_z["predicted_avg_lx"],
            "predicted_u0": st_z["predicted_u0"],
            "delta_avg_pct": d_pct,
            "delta_u0": round(st_z["predicted_u0"] - base_u0, 3),
        })

    # 4) DALI 调光裕量
    if fixtures and float(np.sum(A_base)) > 0:
        dim_res = optimize_dali_dimming(
            A_base,
            powers,
            area_m2=area,
            target_lx=float(target_lx),
            target_u0=float(target_u0),
            objective="energy",
            max_iter=120,
        )
        aft = dim_res.get("after") or {}
        dlt = dim_res.get("delta") or {}
        dim_summary = {
            "achievable": bool(dim_res.get("achievable")),
            "predicted_installed_lpd_w_m2": round(installed_lpd, 2),
            "predicted_dimmed_avg_lx": aft.get("predicted_avg_lx", base_avg),
            "predicted_dimmed_u0": aft.get("predicted_u0", base_u0),
            "predicted_dimmed_lpd_w_m2": aft.get("dimmed_lpd_w_m2", round(installed_lpd, 2)),
            "predicted_power_saving_pct": dlt.get("power_saving_pct", 0.0),
            "predicted_lpd_compliant": float(aft.get("dimmed_lpd_w_m2", installed_lpd)) <= float(lpd_limit),
        }
    else:
        dim_summary = {
            "achievable": False,
            "predicted_installed_lpd_w_m2": round(installed_lpd, 2),
            "predicted_dimmed_avg_lx": base_avg,
            "predicted_dimmed_u0": base_u0,
            "predicted_dimmed_lpd_w_m2": round(installed_lpd, 2),
            "predicted_power_saving_pct": 0.0,
            "predicted_lpd_compliant": installed_lpd <= float(lpd_limit),
        }

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "ok": True,
        "schema_version": "1.0",
        "elapsed_ms": elapsed_ms,
        "calibration_status": CALIBRATION_STATUS,
        "disclaimer": PREDICTED_DISCLAIMER,
        "baseline": {
            **base_stats,
            "area_m2": round(area, 2),
            "fixture_count": len(fixtures),
            "predicted_installed_power_w": round(installed_w, 2),
            "predicted_installed_lpd_w_m2": round(installed_lpd, 2),
            "target_lx": float(target_lx),
            "target_u0": float(target_u0),
            "lpd_limit": float(lpd_limit),
        },
        "dimensions": [
            {"id": "reflectance", "name": "表面反射比扰动", "cases": refl_cases},
            {"id": "maintenance_factor", "name": "维护系数 (MF) 扰动", "cases": mf_cases},
            {"id": "mount_height_z", "name": "吊顶挂高 Z 扰动 (±0.3 m)", "cases": z_cases},
            {"id": "dali_dimming", "name": "DALI 调光裕量", "cases": [dim_summary]},
        ],
    }


def build_rejection_ledger(
    candidates: Sequence[Dict[str, Any]],
    *,
    selected_id: Optional[str] = None,
    target_lx: float = 300.0,
    target_u0: float = 0.60,
    lpd_limit: float = 8.0,
) -> Dict[str, Any]:
    """产出「为何选 Plan A」及「Plan B/C 为何被淘汰」结构化淘汰账本。"""
    cands = [dict(c) for c in candidates if isinstance(c, dict)]
    if not cands:
        return {"selected": None, "rejected": [], "summary": "暂无对比候选方案。"}

    chosen = None
    if selected_id:
        for c in cands:
            if str(c.get("id") or c.get("label") or "") == str(selected_id):
                chosen = c
                break
    if chosen is None:
        chosen = cands[0]

    chosen_id = str(chosen.get("id") or chosen.get("label") or "Plan A")
    rejected: List[Dict[str, Any]] = []
    for idx, c in enumerate(cands):
        cid = str(c.get("id") or c.get("label") or f"Plan-{idx + 1}")
        if c is chosen or cid == chosen_id:
            continue
        avg_lx = float(c.get("predicted_avg_lx") or c.get("avg_lx") or 0.0)
        u0 = float(c.get("predicted_u0") or c.get("u0") or 0.0)
        lpd = float(c.get("predicted_lpd_w_m2") or c.get("lpd_w_m2") or 0.0)
        reasons: List[str] = []
        if avg_lx < float(target_lx):
            reasons.append(f"照度不足：{avg_lx:.1f} < {float(target_lx):.1f} lx")
        if u0 < float(target_u0):
            reasons.append(f"均匀度不足：U₀={u0:.2f} < {float(target_u0):.2f}")
        if lpd > float(lpd_limit):
            reasons.append(f"LPD 超限：{lpd:.2f} > {float(lpd_limit):.2f} W/m²")
        if not reasons:
            c_lpd = float(chosen.get("predicted_lpd_w_m2") or chosen.get("lpd_w_m2") or 0.0)
            if lpd > c_lpd + 0.1:
                reasons.append(f"能耗高于首选方案（{lpd:.2f} vs {c_lpd:.2f} W/m²）")
            else:
                reasons.append("综合加权排序劣于首选方案")
        rejected.append({
            "id": cid,
            "label": str(c.get("label") or cid),
            "predicted_avg_lx": avg_lx,
            "predicted_u0": u0,
            "predicted_lpd_w_m2": lpd,
            "reasons": reasons,
            "reason_text": "；".join(reasons),
        })

    sel_reason = (
        f"选定 {chosen.get('label') or chosen_id}："
        f"预估平均照度 {float(chosen.get('predicted_avg_lx') or chosen.get('avg_lx') or 0.0):.1f} lx，"
        f"U₀={float(chosen.get('predicted_u0') or chosen.get('u0') or 0.0):.2f}，"
        f"LPD={float(chosen.get('predicted_lpd_w_m2') or chosen.get('lpd_w_m2') or 0.0):.2f} W/m²。"
    )
    return {
        "selected": {
            "id": chosen_id,
            "label": str(chosen.get("label") or chosen_id),
            "reason_text": sel_reason,
        },
        "rejected": rejected,
        "summary": sel_reason,
    }


def _collect_truth_numbers(obj: Any, out: List[float]) -> None:
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float)):
        v = float(obj)
        if np.isfinite(v):
            out.append(v)
        return
    if isinstance(obj, dict):
        for v in obj.values():
            _collect_truth_numbers(v, out)
        return
    if isinstance(obj, (list, tuple)):
        for v in obj:
            _collect_truth_numbers(v, out)
        return
    if isinstance(obj, str):
        for m in re.finditer(r"-?\d+(?:\.\d+)?", obj):
            try:
                out.append(float(m.group(0)))
            except ValueError:
                pass


def verify_explanation_numbers(
    text: str,
    truth_payload: Dict[str, Any],
    *,
    rel_tol: float = 0.02,
) -> Dict[str, Any]:
    """LLM 数值防篡改校核闸：提取文本中的量化数值并与上游确定性 JSON 核对。"""
    truth_nums: List[float] = []
    _collect_truth_numbers(truth_payload, truth_nums)
    # 补充正负绝对值，方便匹配「-25%」与「节能 25%」两种表达
    expanded = set(truth_nums) | {abs(x) for x in truth_nums}

    checked: List[Dict[str, Any]] = []
    violations: List[Dict[str, Any]] = []
    src = str(text or "")
    for kind, pattern, abs_tol in _CLAIM_PATTERNS:
        for m in re.finditer(pattern, src, flags=re.IGNORECASE):
            raw = m.group(1)
            try:
                val = float(raw)
            except ValueError:
                continue
            if kind == "pdf_page":
                matched = any(abs(val - t) < 1e-6 for t in expanded)
            else:
                tol = max(abs_tol, rel_tol * abs(val))
                matched = any(abs(val - t) <= tol for t in expanded)
            item = {"kind": kind, "raw": m.group(0), "value": val, "matched": matched}
            checked.append(item)
            if not matched:
                violations.append(item)

    passed = len(violations) == 0
    return {
        "ok": passed,
        "passed": passed,
        "checked_count": len(checked),
        "violations": violations,
        "action": "accepted" if passed else "fallback_to_deterministic",
    }


def _deterministic_explanation(truth_payload: Dict[str, Any]) -> str:
    assump = truth_payload.get("assumptions") or {}
    sens = truth_payload.get("sensitivity_report") or {}
    base = sens.get("baseline") or {}
    ledger = truth_payload.get("rejection_ledger") or {}

    parts: List[str] = []
    if base:
        parts.append(
            f"当前方案预估平均照度 {base.get('predicted_avg_lx', '—')} lx，"
            f"均匀度 U₀={base.get('predicted_u0', '—')}，"
            f"装机功率密度 LPD={base.get('predicted_installed_lpd_w_m2', '—')} W/m²"
            f"（目标 {base.get('target_lx', 300)} lx / U₀≥{base.get('target_u0', 0.6)} / LPD≤{base.get('lpd_limit', 8.0)} W/m²；"
            f"标定状态：{sens.get('calibration_status', CALIBRATION_STATUS)}）。"
        )
    if assump:
        sm = assump.get("summary") or {}
        parts.append(
            f"输入假设审计：已知 {sm.get('known_from_source', 0)} 项、"
            f"工程默认 {sm.get('assumed_with_default', 0)} 项、"
            f"待追问 {sm.get('must_ask', 0)} 项。"
        )
    for dim in sens.get("dimensions") or []:
        if dim.get("id") == "dali_dimming" and (dim.get("cases") or []):
            c0 = dim["cases"][0]
            parts.append(
                f"DALI 调光裕量：可节能 {c0.get('predicted_power_saving_pct', 0)}%，"
                f"调光后预估 {c0.get('predicted_dimmed_avg_lx', '—')} lx / LPD {c0.get('predicted_dimmed_lpd_w_m2', '—')} W/m²。"
            )
    if ledger.get("rejected"):
        rej_txt = "；".join(f"{r['label']}（{r['reason_text']}）" for r in ledger["rejected"][:3])
        parts.append(f"淘汰对比：{rej_txt}。")
    return " ".join(parts) or "已完成离线确定性假设审计与敏感性分析，所有数值均源自进程内计算，终审以 DIALux 实测为准。"


def generate_design_explanation(
    truth_payload: Dict[str, Any],
    *,
    llm_config: Optional[Dict[str, Any]] = None,
    llm_callable: Optional[Callable[[Dict[str, Any]], str]] = None,
) -> Dict[str, Any]:
    """生成经过防篡改校核闸验证的方案可解释说明（失败即回退确定性模板）。"""
    det_text = _deterministic_explanation(truth_payload)
    det_guard = verify_explanation_numbers(det_text, truth_payload)

    cand_text: Optional[str] = None
    if llm_callable is not None:
        cand_text = str(llm_callable(truth_payload) or "").strip()
    else:
        cfg = resolve_llm_config(llm_config)
        if cfg["configured"]:
            resp = chat_json(
                '你是照明设计解释助手。仅根据给定事实 JSON 用中文写 2-3 句摘要，严禁编造或改动任何数值。输出 {"explanation":"..."}',
                str(truth_payload)[:3500],
                config=cfg,
            )
            if resp.get("ok") and isinstance(resp.get("data"), dict):
                cand_text = str(resp["data"].get("explanation") or "").strip() or None

    if cand_text:
        guard = verify_explanation_numbers(cand_text, truth_payload)
        if guard["passed"]:
            return {
                "ok": True,
                "mode": "llm_verified",
                "text": cand_text,
                "deterministic_text": det_text,
                "guard": guard,
                "warning": None,
            }
        return {
            "ok": True,
            "mode": "llm_rejected_fallback",
            "text": det_text,
            "rejected_candidate": cand_text,
            "deterministic_text": det_text,
            "guard": guard,
            "warning": f"检测到大模型说明包含未核准数值（{len(guard['violations'])} 处），已拦截并回退至确定性模板。",
        }

    return {
        "ok": True,
        "mode": "deterministic",
        "text": det_text,
        "deterministic_text": det_text,
        "guard": det_guard,
        "warning": None,
    }


def render_meta_html_sections(
    *,
    assumptions: Optional[Dict[str, Any]] = None,
    sensitivity_report: Optional[Dict[str, Any]] = None,
    decision_gates: Optional[Dict[str, Any]] = None,
) -> str:
    """生成嵌入 `方案报告.html` 的元认知假设表、What-If 表与决策门留痕片段。"""
    blocks: List[str] = []
    if isinstance(assumptions, dict) and (assumptions.get("items") or []):
        rows = []
        for it in assumptions["items"]:
            st = str(it.get("status") or "")
            cls = "ok" if st == "known_from_source" else ("warn" if st == "must_ask" else "info")
            val_str = _html.escape(str(it.get("value")))
            rows.append(
                f"<tr><td>{_html.escape(str(it.get('label') or it.get('key') or ''))}</td>"
                f"<td><span class='pill {cls}'>{_html.escape(st)}</span></td>"
                f"<td><code>{val_str}</code></td>"
                f"<td>{_html.escape(str(it.get('rationale') or ''))}</td></tr>"
            )
        blocks.append(
            '<section class="card"><h2>输入假设审计声明（M1）</h2>'
            '<table><thead><tr><th>参数</th><th>状态</th><th>取值</th><th>依据</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></section>'
        )

    if isinstance(sensitivity_report, dict) and (sensitivity_report.get("dimensions") or []):
        s_rows = []
        for dim in sensitivity_report["dimensions"]:
            dname = str(dim.get("name") or dim.get("id") or "")
            for c in dim.get("cases") or []:
                scen = str(c.get("scenario") or "DALI 最优节能")
                avg_v = c.get("predicted_avg_lx", c.get("predicted_dimmed_avg_lx", "—"))
                u0_v = c.get("predicted_u0", c.get("predicted_dimmed_u0", "—"))
                extra = (
                    f"节能 {c.get('predicted_power_saving_pct')}%"
                    if "predicted_power_saving_pct" in c
                    else f"ΔĒ={c.get('delta_avg_pct', 0)}%"
                )
                s_rows.append(
                    f"<tr><td>{_html.escape(dname)}</td><td>{_html.escape(scen)}</td>"
                    f"<td class='num'>{_html.escape(str(avg_v))} lx</td>"
                    f"<td class='num'>{_html.escape(str(u0_v))}</td>"
                    f"<td>{_html.escape(extra)}</td></tr>"
                )
        ledger = sensitivity_report.get("rejection_ledger") or {}
        rej_html = ""
        if ledger.get("rejected"):
            rej_lis = "".join(
                f"<li><b>{_html.escape(str(r.get('label')))}</b>：{_html.escape(str(r.get('reason_text')))}</li>"
                for r in ledger["rejected"]
            )
            rej_html = f"<p class='note'>淘汰对比：</p><ul>{rej_lis}</ul>"
        blocks.append(
            '<section class="card"><h2>What-If 敏感性扫描（M4 · 仅进程内预估）</h2>'
            '<table><thead><tr><th>维度</th><th>情景</th><th class="num">预估 Ē</th><th class="num">预估 U₀</th><th>变化/裕量</th></tr></thead>'
            f'<tbody>{"".join(s_rows)}</tbody></table>{rej_html}</section>'
        )

    if isinstance(decision_gates, dict) and (decision_gates.get("gates") or {}):
        g_rows = []
        for gname, gdata in decision_gates["gates"].items():
            if not isinstance(gdata, dict):
                continue
            g_rows.append(
                f"<tr><td><code>{_html.escape(str(gname))}</code></td>"
                f"<td>{_html.escape(str(gdata.get('decision') or '—'))}</td>"
                f"<td>{_html.escape(str(gdata.get('decided_at') or '—'))}</td>"
                f"<td>{_html.escape(str(gdata.get('note') or '—'))}</td></tr>"
            )
        if g_rows:
            blocks.append(
                '<section class="card"><h2>三大黄金决策门留痕（M5）</h2>'
                '<table><thead><tr><th>决策门</th><th>结论</th><th>时间</th><th>备注</th></tr></thead>'
                f'<tbody>{"".join(g_rows)}</tbody></table></section>'
            )
    return "\n  ".join(blocks)


def render_meta_markdown_sections(
    *,
    assumptions: Optional[Dict[str, Any]] = None,
    sensitivity_report: Optional[Dict[str, Any]] = None,
    decision_gates: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """生成嵌入 `交接摘要.md` 的假设声明、What-If 与决策门 Markdown 章节。"""
    lines: List[str] = []
    if isinstance(assumptions, dict) and (assumptions.get("items") or []):
        lines += ["## 输入假设声明（M1）", "", "| 参数 | 状态 | 取值 |", "|---|---|---|"]
        for it in assumptions["items"]:
            lines.append(f"| {it.get('label') or it.get('key')} | `{it.get('status')}` | `{it.get('value')}` |")
        lines.append("")
    if isinstance(sensitivity_report, dict) and (sensitivity_report.get("dimensions") or []):
        lines += ["## What-If 敏感性扫描（M4 · predicted_ 预估）", "", "| 维度 | 情景 | 预估 Ē (lx) | 预估 U₀ |", "|---|---|---:|---:|"]
        for dim in sensitivity_report["dimensions"]:
            for c in dim.get("cases") or []:
                avg_v = c.get("predicted_avg_lx", c.get("predicted_dimmed_avg_lx", "—"))
                u0_v = c.get("predicted_u0", c.get("predicted_dimmed_u0", "—"))
                lines.append(f"| {dim.get('name')} | {c.get('scenario', 'DALI 调光')} | {avg_v} | {u0_v} |")
        lines.append("")
    if isinstance(decision_gates, dict) and (decision_gates.get("gates") or {}):
        lines += ["## 决策门留痕（M5）", ""]
        for gname, gdata in decision_gates["gates"].items():
            if isinstance(gdata, dict):
                lines.append(f"- `{gname}`：{gdata.get('decision', '—')}（{gdata.get('decided_at', '—')}）")
        lines.append("")
    return lines


__all__ = [
    "build_rejection_ledger",
    "generate_design_explanation",
    "render_meta_html_sections",
    "render_meta_markdown_sections",
    "run_what_if_sensitivity",
    "verify_explanation_numbers",
]
