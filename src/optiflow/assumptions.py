# -*- coding: utf-8 -*-
"""M1 · 认知边界与输入假设三态审计器（100% 离线确定性）。

三态分类（spec §3 M1）：
- ``known_from_source``：图纸或确认配置中明确提取并通过门禁的值；
- ``assumed_with_default``：按工程惯例先取默认值继续计算，必须显式挂牌、可修改并进报告；
- ``must_ask``：缺失或冲突会导致计算口径完全错误或合规失效，未确认前拦截进入自动优化。
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Tuple

from .eval_plan import _extract_spaces_and_main, build_eval_plan
from .geometry import polygon_area
from .illuminance_calibration import DIALux_ILLUMINANCE_CALIBRATION
from .purpose_infer import infer_room_and_furniture_purpose

STATUS_KNOWN = "known_from_source"
STATUS_ASSUMED = "assumed_with_default"
STATUS_MUST_ASK = "must_ask"

DEFAULT_ROOM_HEIGHT_M = 3.0
DEFAULT_WORK_PLANE_M = 0.75
DEFAULT_REFLECTANCE: Dict[str, float] = {"ceiling": 0.70, "wall": 0.50, "floor": 0.20}
DEFAULT_MF = 0.80
DEFAULT_BUDGET_TIER = "standard"

CALIBRATION_UNVERIFIED = "uncalibrated_relative_ranking_only"
CALIBRATION_BAND = "calibrated_with_band"


def _item(
    *,
    key: str,
    label: str,
    status: str,
    value: Any,
    source: str,
    confidence: float,
    impact_level: str,
    rationale: str,
    editable: bool = True,
    options: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    rec: Dict[str, Any] = {
        "key": key,
        "label": label,
        "status": status,
        "value": value,
        "source": source,
        "confidence": round(max(0.0, min(1.0, float(confidence))), 3),
        "impact_level": impact_level,
        "rationale": rationale,
        "editable": bool(editable),
    }
    if options is not None:
        rec["options"] = list(options)
    return rec


def _pos_float(val: Any) -> Optional[float]:
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if num > 0.0 else None


def _check_lamp_groups(lamp_plan: Optional[Dict[str, Any]]) -> Tuple[str, Any, str, float, str]:
    """检查 lamp_plan 分组是否带有效 IES SHA-256 指纹及是否存在符号映射冲突。"""
    if not isinstance(lamp_plan, dict) or not (lamp_plan.get("groups") or []):
        return (
            STATUS_ASSUMED,
            {"mapped_groups": 0, "ies_bound_groups": 0},
            "default_lambertian_placeholder",
            0.40,
            "尚未绑定灯具选型方案（lamp_plan.json），进程内暂按默认 3000 lm 朗伯估算；正式送算前须绑定原厂 IES。",
        )

    groups = [g for g in (lamp_plan.get("groups") or []) if isinstance(g, dict)]
    sym_to_skus: Dict[str, set[str]] = {}
    missing_ies: List[str] = []
    explicit_conflicts: List[str] = []
    for g in groups:
        sym = str(g.get("symbol") or g.get("id") or "").strip()
        sku = str(g.get("sku") or g.get("model") or "").strip()
        sha = str(g.get("ies_sha256") or "").strip()
        if g.get("conflict"):
            explicit_conflicts.append(sym or sku or "group")
        if sym and sku:
            sym_to_skus.setdefault(sym, set()).add(sku)
        if not sha:
            missing_ies.append(sym or sku or str(g.get("id") or "group"))

    dup_conflicts = [sym for sym, skus in sym_to_skus.items() if len(skus) > 1]
    if explicit_conflicts or dup_conflicts:
        conflict_names = sorted(set(explicit_conflicts + dup_conflicts))
        return (
            STATUS_MUST_ASK,
            {"conflicts": conflict_names, "mapped_groups": len(groups)},
            "lamp_plan_conflict",
            0.20,
            f"存在多类灯具符号映射冲突（{', '.join(conflict_names)}），同一符号被映射到多个型号，须人工裁决。",
        )
    if missing_ies:
        return (
            STATUS_MUST_ASK,
            {"missing_ies": missing_ies, "mapped_groups": len(groups)},
            "lamp_plan_missing_ies_sha256",
            0.30,
            f"以下灯组缺少 IES SHA-256 指纹校验（{', '.join(missing_ies[:5])}），无法保证配光保真度。",
        )
    return (
        STATUS_KNOWN,
        {
            "mapped_groups": len(groups),
            "ies_bound_groups": len(groups),
            "skus": sorted({str(g.get("sku") or g.get("model") or "") for g in groups}),
        },
        "lamp_plan_ies_sha256_verified",
        0.98,
        f"全部 {len(groups)} 组灯具已绑定原厂 IES 并带 SHA-256 指纹。",
    )


def build_physics_boundary(calibration_report: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """生成 M1 物理误差边界与两档校准状态声明。"""
    rep = calibration_report if isinstance(calibration_report, dict) else {}
    calibrated = bool(rep.get("calibrated"))
    summary = rep.get("summary") if isinstance(rep.get("summary"), dict) else {}
    band = rep.get("calibration_band") if isinstance(rep.get("calibration_band"), dict) else None

    if calibrated and band is not None:
        status = CALIBRATION_BAND
        note = (
            f"已完成 {summary.get('n_distinct_rooms', 0)} 个独立房型（含盲测 {summary.get('n_blind_distinct_rooms', 0)} 房）"
            "DIALux Oracle 校准，可输出 80%/95% 预测误差带；最终合规仍以 DIALux 实测为准。"
        )
    else:
        status = CALIBRATION_UNVERIFIED
        n_dist = int(summary.get("n_distinct_rooms") or 1)
        note = (
            f"当前仅积累 {n_dist} 种独立房型对账（< 20 房或盲测未达标，示例：{DIALux_ILLUMINANCE_CALIBRATION['algorithm']['illuminance_lx']} lx "
            f"vs DIALux {DIALux_ILLUMINANCE_CALIBRATION['dialux']['illuminance_lx']} lx），"
            "进程内直接照度引擎不含墙顶互反射，严守 uncalibrated_relative_ranking_only。"
        )

    return {
        "calibration_status": status,
        "calibrated": calibrated,
        "known_limitations": [
            "进程内直接照度（evaluate_ies_field）不计算墙面/顶棚二次互反射，真实空间均值通常高于直接照度。",
            "不建模大面积镜面反射或极端细长/遮挡复杂空间的多次折射。",
            "高房间指数 K>=3 空间，互反射增量占比可能进一步放大（需多房 Oracle 校准）。",
        ],
        "calibration_band": band,
        "summary_note": note,
    }


def audit_assumptions(
    ir: Dict[str, Any],
    *,
    eval_plan: Optional[Dict[str, Any]] = None,
    lamp_plan: Optional[Dict[str, Any]] = None,
    interior_context: Optional[Dict[str, Any]] = None,
    criteria: Optional[Dict[str, Any]] = None,
    user_overrides: Optional[Dict[str, Any]] = None,
    calibration_report: Optional[Dict[str, Any]] = None,
    user_hint: str = "",
) -> Dict[str, Any]:
    """对输入上下文执行 M1 三态审计，返回结构化 ``assumptions.json`` 载荷。"""
    if not isinstance(ir, dict):
        raise ValueError("ir 必须是 JSON 对象")

    overrides = dict(user_overrides or {})
    spaces, main = _extract_spaces_and_main(ir)
    main_poly = list(main.get("polygon") or [])
    area_m2 = (
        round(polygon_area(main_poly), 2)
        if len(main_poly) >= 3
        else float(main.get("area_m2") or 0.0)
    )
    ep = eval_plan if isinstance(eval_plan, dict) else build_eval_plan(ir)
    purp = infer_room_and_furniture_purpose(ir, user_hint=user_hint, llm_config={"enabled": False})
    rc = purp.get("room_candidate") or {}
    ctx = interior_context if isinstance(interior_context, dict) else {}
    crit = criteria if isinstance(criteria, dict) else {}

    items: List[Dict[str, Any]] = []

    # 1. 房间几何与面积
    if len(main_poly) >= 3 and area_m2 > 0.0:
        items.append(
            _item(
                key="room_geometry",
                label="主房间轮廓与净面积",
                status=STATUS_KNOWN,
                value={"room_id": main.get("id") or main.get("name"), "area_m2": area_m2, "vertices": len(main_poly)},
                source="dxf_ir",
                confidence=1.0,
                impact_level="high",
                rationale=f"从图纸轮廓提取主房间（{area_m2} m²，{len(main_poly)} 顶点）。",
                editable=False,
            )
        )
    else:
        items.append(
            _item(
                key="room_geometry",
                label="主房间轮廓与净面积",
                status=STATUS_MUST_ASK,
                value=None,
                source="missing",
                confidence=0.0,
                impact_level="high",
                rationale="IR 中缺少有效主房间多边形，无法进行几何与照度建模。",
                editable=False,
            )
        )

    # 2. 空间用途与目标照度/LPD 口径
    has_override_target = any(k in overrides for k in ("room_purpose", "target_lx", "room_purpose_and_target"))
    crit_lux = _pos_float(crit.get("illuminance_avg") or crit.get("target_lx"))
    crit_confirmed = bool(crit.get("confirmed") or crit.get("overridden"))
    purp_conf = float(rc.get("confidence") or 0.0)
    if has_override_target:
        val = overrides.get("room_purpose_and_target") or {
            "room_type": overrides.get("room_purpose") or rc.get("room_type"),
            "target_lx": float(overrides.get("target_lx") or crit_lux or rc.get("target_lux") or 300.0),
        }
        items.append(
            _item(
                key="room_purpose_and_target",
                label="空间用途与国标照度阈值",
                status=STATUS_KNOWN,
                value=val,
                source="user_confirmed",
                confidence=1.0,
                impact_level="high",
                rationale="用户已显式确认空间用途与目标照度口径。",
            )
        )
    elif crit_lux is not None and (crit_confirmed or purp_conf >= 0.70):
        items.append(
            _item(
                key="room_purpose_and_target",
                label="空间用途与国标照度阈值",
                status=STATUS_KNOWN,
                value={"room_type": rc.get("room_type") or "已配判据", "target_lx": crit_lux},
                source="criteria_and_purpose",
                confidence=max(0.85, purp_conf),
                impact_level="high",
                rationale=f"已对齐判据目标照度 {crit_lux} lx（{rc.get('citation') or '国标复核表'}）。",
            )
        )
    elif purp_conf >= 0.70:
        items.append(
            _item(
                key="room_purpose_and_target",
                label="空间用途与国标照度阈值",
                status=STATUS_KNOWN,
                value={"room_type": rc.get("room_type"), "target_lx": rc.get("target_lux")},
                source="purpose_infer_high_conf",
                confidence=purp_conf,
                impact_level="high",
                rationale=str(rc.get("basis") or "匹配房间命名与用途"),
            )
        )
    else:
        items.append(
            _item(
                key="room_purpose_and_target",
                label="空间用途与国标照度阈值",
                status=STATUS_MUST_ASK,
                value={"suggested_room_type": rc.get("room_type"), "suggested_target_lx": rc.get("target_lux", 300.0)},
                source="purpose_infer_low_conf",
                confidence=purp_conf,
                impact_level="high",
                rationale=(
                    f"图纸未明确空间功能（置信度 {purp_conf:.2f} < 0.70），"
                    "普通会议室 300 lx 与视频会议室 750 lx 阈值差异极大，进入自动优化前须人工确认。"
                ),
                options=["普通办公室 (300 lx)", "会议室 (300 lx)", "视频会议室 (750 lx)", "教室 (300 lx)"],
            )
        )

    # 3. 评估计划与 ask 家具
    asks = [a for a in (ep.get("asks") or []) if isinstance(a, dict)]
    surfaces = [s for s in (ep.get("surfaces") or []) if isinstance(s, dict)]
    points = [p for p in (ep.get("points") or []) if isinstance(p, dict)]
    unresolved_asks = [a for a in asks if a.get("id") not in (overrides.get("eval_asks") or {}) and "eval_asks" not in overrides]
    if unresolved_asks:
        items.append(
            _item(
                key="eval_asks",
                label="待裁决评估对象（圆桌/模糊家具）",
                status=STATUS_MUST_ASK,
                value={"ask_count": len(unresolved_asks), "ask_ids": [a.get("id") for a in unresolved_asks]},
                source="eval_plan",
                confidence=0.35,
                impact_level="high",
                rationale=f"发现 {len(unresolved_asks)} 个 `evaluation_mode=ask` 家具项，未确认前禁止擅自按工作面判 U0。",
                options=["按计算面 (surface)", "按计算点 (point)"],
            )
        )
    else:
        items.append(
            _item(
                key="eval_targets",
                label="工作面与计算点评估口径",
                status=STATUS_KNOWN,
                value={"surfaces": len(surfaces), "points": len(points), "asks_resolved": len(asks)},
                source="eval_plan" if not asks else "user_confirmed",
                confidence=0.95,
                impact_level="medium",
                rationale=f"已划分主工作面 {len(surfaces)} 个、独立计算点 {len(points)} 个。",
            )
        )

    # 4. 灯具 IES 绑定与符号映射冲突
    l_status, l_val, l_src, l_conf, l_why = _check_lamp_groups(lamp_plan)
    if l_status == STATUS_MUST_ASK and overrides.get("luminaire_ies_binding"):
        l_status = STATUS_KNOWN
        l_src = "user_confirmed"
        l_conf = 0.90
        l_why = "用户已确认灯具映射覆盖。"
    items.append(
        _item(
            key="luminaire_ies_binding",
            label="灯具 IES 配光与分组映射",
            status=l_status,
            value=l_val,
            source=l_src,
            confidence=l_conf,
            impact_level="high",
            rationale=l_why,
        )
    )

    # 5. 安装净高 / 层高（assumed_with_default）
    ov_h = _pos_float(overrides.get("room_height_m"))
    ir_h = _pos_float(ctx.get("ceiling_height_m") or main.get("ceiling_height_m") or main.get("ceil_h") or main.get("height"))
    if ov_h is not None:
        h_status, h_val, h_src, h_conf, h_why = STATUS_KNOWN, ov_h, "user_confirmed", 1.0, f"用户确认净高 {ov_h} m。"
    elif ir_h is not None:
        h_status, h_val, h_src, h_conf, h_why = STATUS_KNOWN, ir_h, "ir_or_interior", 0.90, f"取自图纸/室内语境层高 {ir_h} m。"
    else:
        h_status = STATUS_ASSUMED
        h_val = DEFAULT_ROOM_HEIGHT_M
        h_src = "engineering_default"
        h_conf = 0.55
        h_why = f"图纸未标定净高（或 z=0），暂按工程默认 {DEFAULT_ROOM_HEIGHT_M} m 计算。"
    items.append(
        _item(
            key="room_height_m",
            label="房间净高 / 吊顶高度 (m)",
            status=h_status,
            value=h_val,
            source=h_src,
            confidence=h_conf,
            impact_level="high",
            rationale=h_why,
        )
    )

    # 6. 工作面高度（assumed_with_default）
    ov_wp = _pos_float(overrides.get("work_plane_m"))
    ctx_wp = _pos_float(ctx.get("work_plane_m"))
    if ov_wp is not None:
        wp_status, wp_val, wp_src, wp_conf, wp_why = STATUS_KNOWN, ov_wp, "user_confirmed", 1.0, f"用户确认工作面高度 {ov_wp} m。"
    elif ctx_wp is not None:
        wp_status, wp_val, wp_src, wp_conf, wp_why = STATUS_KNOWN, ctx_wp, "interior_context", 0.90, f"取自室内语境工作面 {ctx_wp} m。"
    else:
        wp_status = STATUS_ASSUMED
        wp_val = DEFAULT_WORK_PLANE_M
        wp_src = "engineering_default"
        wp_conf = 0.70
        wp_why = f"按办公桌面惯例假设工作面高度 {DEFAULT_WORK_PLANE_M} m。"
    items.append(
        _item(
            key="work_plane_m",
            label="工作面高度 (m)",
            status=wp_status,
            value=wp_val,
            source=wp_src,
            confidence=wp_conf,
            impact_level="medium",
            rationale=wp_why,
        )
    )

    # 7. 三面反射比（assumed_with_default）
    ov_refl = overrides.get("reflectance")
    ctx_refl = ctx.get("surface_reflectances") or main.get("surface_reflectances")
    if isinstance(ov_refl, dict) and ov_refl:
        r_status, r_val, r_src, r_conf, r_why = STATUS_KNOWN, dict(ov_refl), "user_confirmed", 1.0, "用户已指定顶/墙/地反射比。"
    elif isinstance(ctx_refl, dict) and any(ctx_refl.get(k) is not None for k in ("ceiling", "wall", "floor")):
        merged_r = {**DEFAULT_REFLECTANCE, **{k: float(v) for k, v in ctx_refl.items() if k in DEFAULT_REFLECTANCE and v is not None}}
        r_status, r_val, r_src, r_conf, r_why = STATUS_KNOWN, merged_r, "interior_context", 0.90, "取自 interior_context 表面反射比。"
    else:
        r_status = STATUS_ASSUMED
        r_val = dict(DEFAULT_REFLECTANCE)
        r_src = "engineering_default"
        r_conf = 0.60
        r_why = "未提供装修材质反射比，暂按标准 70/50/20（顶 0.70 / 墙 0.50 / 地 0.20）挂牌估算。"
    items.append(
        _item(
            key="reflectance",
            label="表面反射比 (顶/墙/地)",
            status=r_status,
            value=r_val,
            source=r_src,
            confidence=r_conf,
            impact_level="medium",
            rationale=r_why,
        )
    )

    # 8. 维护系数 MF（assumed_with_default）
    ov_mf = _pos_float(overrides.get("maintenance_factor"))
    ctx_mf = _pos_float(ctx.get("maintenance_factor") or crit.get("maintenance_factor"))
    if ov_mf is not None:
        mf_status, mf_val, mf_src, mf_conf, mf_why = STATUS_KNOWN, ov_mf, "user_confirmed", 1.0, f"用户确认维护系数 MF={ov_mf}。"
    elif ctx_mf is not None:
        mf_status, mf_val, mf_src, mf_conf, mf_why = STATUS_KNOWN, ctx_mf, "criteria_or_context", 0.90, f"取自配置/国标维护系数 MF={ctx_mf}。"
    else:
        mf_status = STATUS_ASSUMED
        mf_val = DEFAULT_MF
        mf_src = "gb_50034_table_4_1_4_default"
        mf_conf = 0.75
        mf_why = f"按 GB/T 50034-2024 表 4.1.4 常规室内 LED 默认维护系数 MF={DEFAULT_MF}。"
    items.append(
        _item(
            key="maintenance_factor",
            label="维护系数 (MF)",
            status=mf_status,
            value=mf_val,
            source=mf_src,
            confidence=mf_conf,
            impact_level="high",
            rationale=mf_why,
        )
    )

    # 9. 预算等级（assumed_with_default）
    ov_budget = overrides.get("budget_tier")
    if ov_budget:
        b_status, b_val, b_src, b_conf, b_why = STATUS_KNOWN, str(ov_budget), "user_confirmed", 1.0, f"用户指定预算等级：{ov_budget}。"
    else:
        b_status, b_val, b_src, b_conf, b_why = (
            STATUS_ASSUMED,
            DEFAULT_BUDGET_TIER,
            "engineering_default",
            0.65,
            f"未声明成本约束，暂按常规级（{DEFAULT_BUDGET_TIER}）筛选灯具。",
        )
    items.append(
        _item(
            key="budget_tier",
            label="工程预算等级",
            status=b_status,
            value=b_val,
            source=b_src,
            confidence=b_conf,
            impact_level="low",
            rationale=b_why,
            options=["economy", "standard", "premium"],
        )
    )

    counts = {
        STATUS_KNOWN: sum(1 for it in items if it["status"] == STATUS_KNOWN),
        STATUS_ASSUMED: sum(1 for it in items if it["status"] == STATUS_ASSUMED),
        STATUS_MUST_ASK: sum(1 for it in items if it["status"] == STATUS_MUST_ASK),
    }
    must_ask_keys = [it["key"] for it in items if it["status"] == STATUS_MUST_ASK]
    boundary = build_physics_boundary(calibration_report)

    return {
        "ok": True,
        "schema_version": "1.0",
        "can_proceed_auto_optimize": len(must_ask_keys) == 0,
        "must_ask_keys": must_ask_keys,
        "summary": {
            "total": len(items),
            **counts,
        },
        "items": items,
        "physics_boundary": boundary,
        "calibration_status": boundary["calibration_status"],
        "requires_confirmation": True,
        "space_count": len(spaces),
    }


def apply_assumption_overrides(
    audit_result: Dict[str, Any],
    overrides: Dict[str, Any],
) -> Dict[str, Any]:
    """返回用户确认后的新假设快照（纯函数，不修改输入字典）。"""
    out = copy.deepcopy(audit_result)
    ov = dict(overrides or {})
    new_items: List[Dict[str, Any]] = []
    for it in out.get("items") or []:
        rec = dict(it)
        key = str(rec.get("key") or "")
        if key in ov and ov[key] is not None:
            rec["value"] = ov[key]
            rec["status"] = STATUS_KNOWN
            rec["source"] = "user_confirmed"
            rec["confidence"] = 1.0
            rec["rationale"] = f"用户已确认：{ov[key]}"
        new_items.append(rec)

    must_ask_keys = [it["key"] for it in new_items if it["status"] == STATUS_MUST_ASK]
    out["items"] = new_items
    out["must_ask_keys"] = must_ask_keys
    out["can_proceed_auto_optimize"] = len(must_ask_keys) == 0
    out["summary"] = {
        "total": len(new_items),
        STATUS_KNOWN: sum(1 for it in new_items if it["status"] == STATUS_KNOWN),
        STATUS_ASSUMED: sum(1 for it in new_items if it["status"] == STATUS_ASSUMED),
        STATUS_MUST_ASK: len(must_ask_keys),
    }
    return out


__all__ = [
    "CALIBRATION_BAND",
    "CALIBRATION_UNVERIFIED",
    "DEFAULT_BUDGET_TIER",
    "DEFAULT_MF",
    "DEFAULT_REFLECTANCE",
    "DEFAULT_ROOM_HEIGHT_M",
    "DEFAULT_WORK_PLANE_M",
    "STATUS_ASSUMED",
    "STATUS_KNOWN",
    "STATUS_MUST_ASK",
    "apply_assumption_overrides",
    "audit_assumptions",
    "build_physics_boundary",
]
