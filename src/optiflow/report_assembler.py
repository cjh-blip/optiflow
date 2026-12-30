"""结果包 → 照明设计报告（Markdown 组装器）。

铁律（功能规格 ④.4）：**指标数值必须来自 DIALux 导出**（结果包就是它的机读副本），
本组装器只做组织与文字，不生成任何数值；缺的写「未取证」，绝不补齐。

报告 7 块（对齐第一次答辩 PPT 要素）：
1. 灯具选型列表  2. 照明效果（6 项指标）  3. 渲染效果  4. 对标国标
5. 价格          6. 节能                7. 结论与未取证项

六项指标口径固定，不增不减：维持平均照度 / UGR / U₀ / Ra / CCT / LPD。

工作面口径（2026-12-08 用户决定）：**多工作面就是一个工作面一行**，各自报自己的
Ē 与 U₀，不合并、不加权、不取最不利（GB 50034 按场所逐行判，标准里没有「把 N 张
桌面并成一个数」这一步）；单工作面的表格形状与历史逐字相同。计算点另成一行，只有
E、**没有 U₀ 字段**——evo 不替计算点算均匀度，缺失绝不能看起来像「算出来是 0」。

灯库接入（可选）：灯具选型列表可对灯库 JSON 逐行校验、缺值时按库值补依据；
路径由参数或环境变量 GUANGSHU_LAMP_LIB 给出，未接入如实标注。
护栏同 plan.light_backcalc：只校验、不推荐、不排灯位。
"""
from __future__ import annotations

import math
import re
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from optiflow.lamp_library import load_lamp_library, lookup

__all__ = ["assemble_report", "metrics_rows", "workplane_rows", "point_rows"]

STANDARD = "GB/T 50034-2024"

#: 六项指标：(结果包取值路径, 判据表 metric 名, 显示名, 单位)
_METRICS: List[Dict[str, Any]] = [
    {"label": "维持平均照度 Ē", "unit": "lx", "pkg": ("workplane", "illuminance", "avg_lx"), "crit": "illuminance_avg"},
    {"label": "统一眩光值 UGR", "unit": "—", "pkg": ("workplane", "ugr"), "crit": "ugr"},
    {"label": "照度均匀度 U₀", "unit": "—", "pkg": ("workplane", "illuminance", "uniformity_u0"), "crit": "uniformity_u0"},
    {"label": "显色指数 Ra", "unit": "—", "pkg": ("metrics_extra", "ra"), "crit": "ra"},
    {"label": "相关色温 CCT", "unit": "K", "pkg": ("metrics_extra", "cct_k"), "crit": "cct_k"},
    {"label": "照明功率密度 LPD", "unit": "W/m²", "pkg": ("metrics_extra", "lpd_w_m2"), "crit": "lpd_target"},
]


def _dig(data: Dict[str, Any], path: Sequence[str]) -> Any:
    cur: Any = data
    for key in path:
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur


def _workplane_list(pkg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """``workplane`` 既可能是单个工作面 dict，也可能是多个工作面的 list。

    为什么要有这个：报表解析器一格一面时给的是 dict（形状与历史一致），
    多个工作面时给的是同形状 dict 的 list。这里把两种形态拉平给上层用，
    但**不合并**它们——合并是产品决定，不是这一层的权力。
    """
    wp = pkg.get("workplane")
    if isinstance(wp, list):
        return [w for w in wp if isinstance(w, dict)]
    if isinstance(wp, dict) and wp:
        return [wp]
    return []


def _point_list(pkg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """计算点行（解析器给的顶层 ``points``）：一个点只有照度，没有均匀度。"""
    pts = pkg.get("points")
    if not isinstance(pts, list):
        return []
    return [p for p in pts if isinstance(p, dict)]


def _ugr_records(pkg: Dict[str, Any]) -> Any:
    """UGR 记录：单面时与旧口径逐字相同；多面时跨面收集（UGR 不按面归属）。

    多工作面报表里 UGR 块按计算点给（「计算点 n (RUG)」），解析器不把它塞进某一行
    （那会假装某个面测了这组眩光值），所以这里跨行收集，指标表照旧取最不利值。
    """
    faces = _workplane_list(pkg)
    if len(faces) > 1:
        recs = [r for f in faces if isinstance(f.get("ugr"), list) for r in f["ugr"]]
        return recs or None
    wp = pkg.get("workplane")
    return wp.get("ugr") if isinstance(wp, dict) else None


def _face_name(face: Dict[str, Any], index: int) -> str:
    """工作面行名：解析器带过来的 name；没有就给序号（12 张桌不能印成 12 个同一个数）。"""
    name = face.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return f"工作面 {index}"


def _criteria_index(criteria: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """判据表 → {metric 名: 判据行}（取第一个场景，即会议室）。"""
    if not criteria:
        return {}
    scenes = criteria.get("scenes") or {}
    for scene in scenes.values():
        return {c.get("metric"): c for c in scene.get("criteria", []) if c.get("metric")}
    return {}


def _fmt_num(value: Any, unit: str = "") -> str:
    if value is None:
        return "未取证"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = f"{value}"
    return f"{text} {unit}".strip() if unit and unit not in ("—", "-") else text


_OP_SYM = {">=": "≥", "<=": "≤"}


def _crit_text(rule: Dict[str, Any]) -> str:
    """判据行的阈值文本：`≤ 19` 这种规范写法。"""
    op = _OP_SYM.get(rule.get("op") or "", rule.get("op") or "")
    return f"{op} {_fmt_num(rule.get('value'), rule.get('unit', ''))}".strip()


def _judge(value: Any, op: Optional[str], threshold: Any) -> str:
    if value is None:
        return "—（无实测值）"
    if threshold is None or not op:
        return "—（标准未规定）"
    try:
        ok = float(value) >= float(threshold) if op == ">=" else float(value) <= float(threshold)
    except (TypeError, ValueError):
        return "—"
    return "达标" if ok else "未达标"


def _block_header(title: str) -> str:
    return f"## {title}\n"


def _backcalc_basis(crit: Optional[Dict[str, Any]], pkg: Dict[str, Any]) -> Dict[str, Any]:
    """选灯反推依据（`plan.light_backcalc` 同一口径，2026-10-16 选灯入口②）。

    面积＝结果包各房间合计；目标照度＝判据表 `illuminance_avg`；LPD 上限＝`lpd_target`。
    拿不齐就不编数：返回 `ok=False` 与原因，选型表「依据」列如实写「未取证」。
    """
    areas = [r.get("area_m2") for r in (pkg.get("rooms") or [])
             if isinstance(r.get("area_m2"), (int, float)) and r.get("area_m2") > 0]
    area = round(sum(areas), 2) if areas else None
    rules = crit or {}
    lux_rule = rules.get("illuminance_avg") or {}
    target = lux_rule.get("value") if lux_rule.get("unit") == "lx" else None
    if area is None:
        return {"ok": False, "why": "缺结果包房间面积"}
    if not isinstance(target, (int, float)) or target <= 0:
        return {"ok": False, "why": "缺判据表照度目标"}
    from optiflow.light_selection import backcalc

    lpd_rule = rules.get("lpd_target") or {}
    lpd_cap = lpd_rule.get("value") if lpd_rule.get("unit") == "W/m²" else None
    try:
        bc = backcalc(area_m2=area, target_lux=float(target),
                      lpd_cap=float(lpd_cap) if lpd_cap is not None else None)
    except (TypeError, ValueError) as exc:
        return {"ok": False, "why": f"反推参数不合法（{exc}）"}
    return {"ok": True, "area": area, "target": target, "lpd_cap": lpd_cap, "bc": bc}


def _basis_cell(item: Dict[str, Any], basis: Dict[str, Any],
                lib_row: Optional[Dict[str, Any]] = None) -> str:
    """选型表单行的依据格：本行配得够不够（总通量必比，功率只在有上限时比）。

    接入点 B（灯库回退）：结果包缺单灯通量/功率、而灯库有该 sku 的可追溯值时，
    改用灯库额定值参与比对并在格内标注来源；库也补不上才写未取证。
    无回退时输出与旧版逐字相同。
    """
    if not basis.get("ok"):
        return f"未取证（{basis.get('why')}）"
    n, flux, power = item.get("count"), item.get("flux_lm"), item.get("power_w")
    tags: List[str] = []
    if not isinstance(flux, (int, float)) and lib_row is not None \
            and isinstance(lib_row.get("flux_lm"), (int, float)):
        flux = lib_row["flux_lm"]
        tags.append("灯库额定Φ")
    if not isinstance(power, (int, float)) and lib_row is not None \
            and isinstance(lib_row.get("power_w"), (int, float)):
        power = lib_row["power_w"]
        tags.append("灯库额定P")
    total = basis["bc"].get("total_flux_lm")
    if not n or not isinstance(flux, (int, float)) or total is None:
        return "未取证（缺数量或光通量）"
    supply = n * flux
    tag = f"〔{'＋'.join(tags)}〕" if tags else ""
    bits = [f"需 Φ {_fmt_num(total, 'lm')}；配 {n}×{_fmt_num(flux)}＝{_fmt_num(round(supply))} lm "
            f"{'✓' if supply >= total else '✗'}{tag}"]
    budget = basis["bc"].get("power_budget_w")
    if budget is not None and isinstance(power, (int, float)):
        p = round(n * power, 1)
        bits.append(f"P {_fmt_num(p, 'W')} {'≤' if p <= budget else '>'} 上限 {_fmt_num(budget, 'W')} "
                    f"{'✓' if p <= budget else '✗'}")
    return "；".join(bits)


def _library_check_cell(item: Dict[str, Any], lib: Dict[str, Any]) -> str:
    """接入点 A·逐行对库校验：sku 命中就核数值（1% 容差吸收实测链与库额定的取整差）。
    未命中如实写库外——库外不是错误，只是无据可校。"""
    row = lookup(lib, item.get("sku"))
    if row is None:
        return "库外（无据可校）"
    diffs: List[str] = []
    for key, label, unit in (("flux_lm", "Φ", "lm"), ("power_w", "P", "W")):
        pv, lv = item.get(key), row.get(key)
        if isinstance(pv, (int, float)) and isinstance(lv, (int, float)) and lv:
            if abs(pv - lv) / abs(lv) > 0.01:
                diffs.append(f"{label} 库 {_fmt_num(lv, unit)} vs 包 {_fmt_num(pv, unit)}")
    if diffs:
        return "⚠ 库内值不符：" + "；".join(diffs)
    return f"✓ 库内（Φ {_fmt_num(row.get('flux_lm'), 'lm')}／P {_fmt_num(row.get('power_w'), 'W')}）"


def _preselect_block(lib: Optional[Dict[str, Any]], lib_status: str,
                     basis: Dict[str, Any]) -> List[str]:
    """接入点 A·预选型：结果包无灯具列表时，拿灯库候选 × 反推需求出比对表。

    护栏（与 plan.light_backcalc 同）：行序＝灯库录入顺序（不排序）、不推荐、不排灯位；
    最少盏数＝⌈需Φ÷单灯Φ⌉；功率对照只在给了 LPD 上限时给，缺的写未取证。
    """
    if lib is None:
        return ["> 未取证：结果包中没有可用的灯具列表。", f"> 灯库校验：{lib_status}。"]
    if not basis.get("ok"):
        return ["> 未取证：结果包中没有可用的灯具列表。",
                f"> 灯库预选型：未取证（{basis.get('why')}，无法比对需求；灯库已读 {len(lib['items'])} 条）。"]
    need = basis["bc"].get("total_flux_lm")
    budget = basis["bc"].get("power_budget_w")
    lines = ["> 结果包无灯具列表，下表为**灯库预选型**（按灯库录入顺序，不排序、不推荐、不排灯位）：", "",
             "| 型号 | 制造商 | 编号 | 单灯功率 | 光通量 | 光效 | 按需最少盏数 | 盏数总功率对照 |",
             "|---|---|---|---:|---:|---:|---:|---|"]
    srcs: List[str] = []
    for row in lib["items"]:
        if not isinstance(row, dict):
            continue
        flux, power = row.get("flux_lm"), row.get("power_w")
        n_int: Optional[int] = None
        if isinstance(flux, (int, float)) and flux > 0 and isinstance(need, (int, float)) and need > 0:
            n_int = math.ceil(need / flux)
        n_cell = "未取证（缺单灯通量）" if n_int is None else f"{n_int} 盏"
        if budget is None:
            p_cell = "—（未给 LPD 上限）"
        elif n_int is None:
            p_cell = "未取证"
        elif not isinstance(power, (int, float)):
            p_cell = "未取证（缺单灯功率）"
        else:
            p = round(n_int * power, 1)
            p_cell = (f"{_fmt_num(p, 'W')} {'≤' if p <= budget else '>'} 天花板 {_fmt_num(budget, 'W')} "
                      f"{'✓' if p <= budget else '✗'}")
        lines.append(f"| {row.get('model') or '—'} | {row.get('manufacturer') or '—'} | {row.get('sku') or '—'} "
                     f"| {_fmt_num(power, 'W')} | {_fmt_num(flux, 'lm')} | {_fmt_num(row.get('efficacy_lm_w'), 'lm/W')} "
                     f"| {n_cell} | {p_cell} |")
        if row.get("source"):
            srcs.append(f"- {row.get('sku')}：{row['source']}")
    lines.append("")
    if srcs:
        lines += ["出处：", *srcs, ""]
    tail = f"口径：灯库 {lib.get('version') or '—'} × 反推需求（需 Φ {_fmt_num(need, 'lm')}"
    if budget is not None:
        tail += f"，功率天花板 {_fmt_num(budget, 'W')}"
    tail += "）；最少盏数＝⌈需Φ÷单灯Φ⌉；灯库只校验不推荐、不排灯位。"
    lines.append(tail)
    return lines


def _luminaire_block(pkg: Dict[str, Any], crit: Optional[Dict[str, Any]] = None,
                     lamp_lib: Optional[str] = None) -> str:
    lib, lib_status = load_lamp_library(lamp_lib)
    luminaires = pkg.get("luminaires") or []
    lines = [_block_header("1. 灯具选型列表"), ""]
    if not luminaires or luminaires[0].get("count") is None:
        return "\n".join(lines + _preselect_block(lib, lib_status, _backcalc_basis(crit, pkg)))
    basis = _backcalc_basis(crit, pkg)
    head = "| 型号 | 制造商 | 编号 | 数量 | 单灯功率 | 光通量 | 发光效率 | 依据（选灯反推） |"
    sep = "|---|---|---|---:|---:|---:|---:|---|"
    if lib is not None:
        head += " 灯库校验 |"
        sep += "---|"
    lines += [head, sep]
    for item in luminaires:
        cells = (
            f"| {item.get('model') or '—'} | {item.get('manufacturer') or '—'} | {item.get('sku') or '—'} "
            f"| {_fmt_num(item.get('count'), '件')} | {_fmt_num(item.get('power_w'), 'W')} "
            f"| {_fmt_num(item.get('flux_lm'), 'lm')} | {_fmt_num(item.get('efficacy_lm_w'), 'lm/W')} "
            f"| {_basis_cell(item, basis, lookup(lib, item.get('sku')))} |"
        )
        if lib is not None:
            cells += f" {_library_check_cell(item, lib)} |"
        lines.append(cells)
    positions = (luminaires[0].get("positions") or []) if luminaires else []
    if positions:
        lines.append("")
        lines.append(f"逐灯位置表：{len(positions)} 盏（X / Y / 安装高度，完整数据见结果包 `luminaires[].positions`）。")
    total_flux = _dig(pkg, ("metrics_extra", "flux_total_lm"))
    total_power = _dig(pkg, ("metrics_extra", "power_total_w"))
    if total_flux is not None or total_power is not None:
        lines.append("")
        lines.append(f"合计：Φ {_fmt_num(total_flux, 'lm')} ／ P {_fmt_num(total_power, 'W')}。")
    if basis.get("ok"):
        bc = basis["bc"]
        used = bc.get("params_used") or {}
        tail = (f"选灯反推：面积 {basis['area']} ㎡ × 目标 {basis['target']} lx"
                f"，CU {used.get('cu')} × MF {used.get('mf')}"
                f" → 需总光通量 {_fmt_num(bc.get('total_flux_lm'), 'lm')}")
        if bc.get("power_budget_w") is not None:
            tail += (f"；LPD 上限 {basis['lpd_cap']} W/㎡"
                     f" → 功率天花板 {_fmt_num(bc.get('power_budget_w'), 'W')}")
        lines.append("")
        lines.append(tail + "（口径＝plan.light_backcalc：不排灯位、不推荐型号）")
    # 灯库状态行：接入与否都留一行，读报告的人一眼看到校验开没开（接入点 A/B 状态均在此）
    if lib is not None:
        hits = sum(1 for it in luminaires if lookup(lib, it.get("sku")))
        lines.append("")
        lines.append(f"灯库校验：✓ 库内 {hits} 行 ／ 库外 {len(luminaires) - hits} 行"
                     f"（灯库 {lib.get('version') or '—'}，只校验不推荐、不排灯位）。")
    else:
        lines.append("")
        lines.append(f"灯库校验：{lib_status}。")
    return "\n".join(lines)


def _ugr_point_line(pkg: Dict[str, Any]) -> Optional[str]:
    """UGR 观察点明细行（需求 1 的报告层落点）：点名 + 索引 + 最不利值 + 评估条件。

    指标表只放最不利值；逐点明细靠这一行落到报告里，否则观察点标识在交付物中无痕。
    """
    points = _ugr_records(pkg)
    if not isinstance(points, list):
        return None
    segs: List[str] = []
    for p in points:
        if not isinstance(p, dict) or p.get("ugr_max") is None:
            continue
        name = " ".join(str(x) for x in (p.get("index"), p.get("point")) if x) or "观察点"
        seg = f"{name} {_fmt_num(p['ugr_max'])}"
        cond: List[str] = []
        if p.get("max_at_deg") is not None:
            cond.append(f"最不利 {_fmt_num(p['max_at_deg'])}°")
        if p.get("target") is not None:
            cond.append(f"目标 ≤ {_fmt_num(p['target'])}")
        if p.get("range_from") is not None and p.get("range_to") is not None:
            cond.append(f"观察范围 {_fmt_num(p['range_from'])}°–{_fmt_num(p['range_to'])}°")
        if p.get("step") is not None:
            cond.append(f"步进 {_fmt_num(p['step'])}°")
        if p.get("height_m") is not None:
            cond.append(f"高度 {_fmt_num(p['height_m'], 'm')}")
        if p.get("source") == "summary":
            cond.append("摘要行")
        if cond:
            seg += "（" + "，".join(cond) + "）"
        segs.append(seg)
    return "UGR 观察点：" + "；".join(segs) + "。" if segs else None


def _metric_value(pkg: Dict[str, Any], metric: Dict[str, Any]) -> Any:
    """取一项指标的实测值。UGR 为点记录列表时取**最不利值**（与报告同口径）。"""
    value = _ugr_records(pkg) if metric["crit"] == "ugr" else _dig(pkg, metric["pkg"])
    if isinstance(value, list):
        value = max(
            (p.get("ugr_max") for p in value
             if isinstance(p, dict) and p.get("ugr_max") is not None),
            default=None,
        )
    return value


def _fmt_metric_value(pkg: Dict[str, Any], metric: Dict[str, Any], value: Any) -> str:
    """实测值文案。CCT 混色温时显示范围＋注记（缺陷 2：单值化掩盖混装灯具）。"""
    if metric["crit"] == "cct_k":
        mixed = _dig(pkg, ("metrics_extra", "cct_mixed_k"))
        if isinstance(mixed, list) and len(mixed) > 1:
            return f"{_fmt_num(min(mixed))}–{_fmt_num(max(mixed))} K（混色温）"
    return _fmt_num(value, metric["unit"])


def _evidence(rule: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """判据溯源结构：标准号 / 表号 / 条款号 / 双页码 / 条文原文 / 复核状态。

    为什么要三道全齐才输出：一条依据只说得出「表 5.3.2」却说不出条款号，
    看的人无法回原文核——半条依据比没有依据更容易误导。三者缺一即返回 None，
    页码与原文缺失则填 None（宁缺不猜，不编造页码）。
    """
    if not rule:
        return None
    standard = rule.get("standard")
    table = rule.get("table")
    clause = rule.get("clause")
    if not (standard and table and clause):
        return None
    return {
        "standard": standard,
        "table": table,
        "clause": clause,
        "page_pdf": rule.get("page_pdf"),
        "page_print": rule.get("page_print"),
        "quote": rule.get("quote"),
        "status": rule.get("status"),
    }


def _workplane_row_data(pkg: Dict[str, Any],
                        crit: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """每个工作面一行：自己的 Ē 与 U₀、各自的判据与判定（缺外部判据时回退该面自带预设目标）。"""
    lux_ext = crit.get("illuminance_avg") or {}
    u0_ext = crit.get("uniformity_u0") or {}
    rows: List[Dict[str, Any]] = []
    for i, face in enumerate(_workplane_list(pkg), start=1):
        ill = face.get("illuminance") if isinstance(face.get("illuminance"), dict) else {}
        avg, u = ill.get("avg_lx"), ill.get("uniformity_u0")
        lux = lux_ext or (
            {
                "metric": "illuminance_avg",
                "op": ">=",
                "value": float(ill["target_lx"]),
                "unit": "lx",
                "source_tag": "DIALux 预设",
            }
            if _valid_pos_num(ill.get("target_lx"))
            else {}
        )
        u0 = u0_ext or (
            {
                "metric": "uniformity_u0",
                "op": ">=",
                "value": float(ill["target_u0"]),
                "unit": "—",
                "source_tag": "DIALux 预设",
            }
            if _valid_pos_num(ill.get("target_u0"))
            else {}
        )
        rows.append({
            "name": _face_name(face, i),
            "judged": "surface",
            "avg_lx": avg,
            "avgText": _fmt_num(avg, "lx"),
            "avgThreshold": _fmt_rule_threshold(lux),
            "avgVerdict": _judge(avg, lux.get("op"), lux.get("value")),
            "uniformity_u0": u,
            "u0Text": _fmt_num(u),
            "u0Threshold": _fmt_rule_threshold(u0),
            "u0Verdict": _judge(u, u0.get("op"), u0.get("value")),
        })
    return rows


def _point_row_data(pkg: Dict[str, Any],
                    crit: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """每个计算点一行：只有 E。

    **没有 uniformity 字段**——不是 0、不是 "-"、不是 "":计算点没有 U₀ 这个数,
    缺失的键不能让下游读成「均匀度 0」。阈值沿用维持平均照度判据,作参考;
    均匀度对该点不适用,理由写在报告的那一行注记里。
    """
    lux = crit.get("illuminance_avg") or {}
    rows: List[Dict[str, Any]] = []
    for i, point in enumerate(_point_list(pkg), start=1):
        ill = point.get("illuminance") if isinstance(point.get("illuminance"), dict) else {}
        e = ill.get("avg_lx")
        name = point.get("name")
        rows.append({
            "name": name.strip() if isinstance(name, str) and name.strip() else f"计算点 {i}",
            "judged": "point",
            "e_lx": e,
            "eText": _fmt_num(e, "lx"),
            "eThreshold": _crit_text(lux) if lux else "—（标准未规定）",
            "eVerdict": _judge(e, lux.get("op"), lux.get("value")),
        })
    return rows


def workplane_rows(pkg: Dict[str, Any],
                   criteria: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """每个工作面一行（数据层，口径＝用户 2026-12-08 的决定：一格一面）。

    返回 ``[{name, judged: "surface", avg_lx, avgText, avgThreshold, avgVerdict,
    uniformity_u0, u0Text, u0Threshold, u0Verdict}]``，顺序按结果包里的顺序。

    为什么不做加权合并 / 取最不利:GB 50034 按场所逐行判,标准里没有「把 N 张桌面
    合并成一个 Ē」这一步;加权或取最不利都是凭空造一个标准中不存在的数。
    """
    return _workplane_row_data(pkg, _criteria_index(criteria))


def point_rows(pkg: Dict[str, Any],
               criteria: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """每个计算点一行（数据层）：``[{name, judged: "point", e_lx, eText, eThreshold, eVerdict}]``。

    行里**没有** uniformity / uniformity_u0 键:计算点只有照度。
    """
    return _point_row_data(pkg, _criteria_index(criteria))


def metrics_rows(pkg: Dict[str, Any],
                 criteria: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """六项指标**作为数据**（不是 markdown）。

    为什么要有这个：报告是给人看的，界面与断言要的是数据。原先只有 `_effect_block`
    里那段拼字串，谁想拿数据就只能去解析 markdown；这一层把两者拉到同一处，
    报告块与数据不可能再分叉。

    返回：[{key, label, unit, value, valueText, threshold, verdict, source, evidence}]，
    顺序固定。`evidence` 是判据溯源（标准号/表号/条款号/双页码/条文原文），
    无判据或三者不全时为 None（见 `_evidence`）。
    """
    crit = _criteria_index(criteria)
    rows: List[Dict[str, Any]] = []
    for metric in _METRICS:
        value = _metric_value(pkg, metric)
        rule = _effective_rule(pkg, crit, metric["crit"])
        rows.append({
            "key": metric["crit"],
            "label": metric["label"],
            "unit": metric["unit"],
            "value": value,
            "valueText": _fmt_metric_value(pkg, metric, value),
            "threshold": _fmt_rule_threshold(rule),
            "verdict": _judge(value, rule.get("op"), rule.get("value")),
            "source": f"{rule.get('standard', '')} {rule.get('table', '')}".strip() if rule else "",
            "evidence": _evidence(rule),
        })
    return rows


def _is_prediction_package(pkg: Dict[str, Any]) -> bool:
    """这个结果包是不是「算法预测」而不是「DIALux 实算」。

    判据只有一条：包里有 ``value_source == "estimated"``，或者顶层
    ``kind``/``schema_version`` 指向 report_package v2 的预测包。

    为什么必须有它：``report_package`` v2 里的 ``estimated_lux`` 是 LayoutPlan
    的预测值，形状与实算包长得像；不设闸的话「预估值」会被渲染到「实测值」表头
    下面，读者没有任何办法分辨——这正是 2026-11 评审最致命的一类错。
    """
    if str(pkg.get("value_source") or "") == "estimated":
        return True
    if str(pkg.get("kind") or "") == "algorithm_prediction":
        return True
    rooms = pkg.get("rooms")
    if isinstance(rooms, list) and rooms:
        if any(isinstance(r, dict) and r.get("value_source") == "estimated"
               for r in rooms):
            return True
    return False


def _ceiling_note(pkg: Dict[str, Any]) -> Optional[str]:
    """层高被假设过吗——缺层高这件事必须在报告里说出来，不能藏在默认值里。

    三处旗标（包顶层 / ``meta`` / ``_meta``）**全部**收集，任一为 ``caller`` / ``config``
    就整句不印，只有全是 ``default`` 才印，数字取 ``rooms[].height_m``（页面上真用的那个数）。
    **别把它简化回读单一字段**：旗标互相矛盾时，沉默才是对的——一句错的假设比沉默更糟，
    因为它看起来可核对（2026-12-08 实测出过 meta 说 default、房间却按调用方 5.0 m 算）。
    没有任何旗标时返回 None，由 ``_assumption_notes`` 只印包里自带的人话 ``assumptions``。
    """
    # 两个位置都认：顶层（summary 层写的）与 _meta（解析时写的）。两边都必须说
    # 「default」才敢印这句话——任何一边说「调用方/配置给了值」，就什么都不说。
    # 理由：2026-12-08 实测出过 meta 说 default、而房间其实按调用方 5.0 m 算的情形
    # （@verifier #111）。一句错的假设比沉默更糟，因为它看起来可核对。
    flags = []
    top = pkg.get("ceil_h_source")
    if isinstance(top, str) and top:
        flags.append(top)
    for key in ("meta", "_meta"):          # 结果包用 meta，IR 用 _meta，两处都认
        block = pkg.get(key)
        if isinstance(block, dict):
            value = block.get("ceil_h_source")
            if isinstance(value, str) and value:
                flags.append(value)
    if not flags or any(f in ("caller", "config") for f in flags):
        return None
    if "default" not in flags:
        return None
    heights = sorted({
        r.get("height_m") for r in (pkg.get("rooms") or [])
        if isinstance(r, dict) and isinstance(r.get("height_m"), (int, float))
    })
    if not heights:
        return ("层高未提供，按默认值假设（影响房间指数与利用系数；有实测值请重填）")
    if len(heights) == 1:
        return (f"层高未提供，按 {_fmt_num(heights[0], 'm')} 假设"
                "（影响房间指数与利用系数；有实测值请重填）")
    return (f"层高未提供，各房间按 {_fmt_num(heights[0], 'm')}–{_fmt_num(heights[-1], 'm')} "
            "默认值假设（影响房间指数与利用系数；有实测值请重填）")


def _assumption_notes(pkg: Dict[str, Any]) -> List[str]:
    """报告要说的假设：结果包自带的人话假设 ＋ 层高是否被假设过。

    为什么两路都认：算法侧把假设放 ``assumptions``（``TaskSpec.extra`` → LayoutPlan），
    解析侧把「层高是不是默认值」放 ``_meta.ceil_h_source``；两条链目前都没接到报告，
    所以这里只读、不猜：给了就印，没给就不印。
    """
    raw = pkg.get("assumptions")
    notes = [str(a).strip() for a in raw if str(a).strip()] if isinstance(raw, list) else []
    ceiling = _ceiling_note(pkg)
    if ceiling and not any(("层高" in n or "净高" in n) for n in notes):
        notes.insert(0, ceiling)
    return notes


def _valid_pos_num(v: Any) -> bool:
    import math
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) and float(v) > 0


def _pdf_fallback_rule(pkg: Dict[str, Any], metric_key: str) -> Dict[str, Any]:
    """当未提供外部判据表时，回退读取 DIALux PDF 自带的工作面目标值并显式标注来源。

    多工作面时仅当所有含有效目标的面数值一致才返回房间级回退规则，避免误把首面阈值
    套用到其他工作面。
    """
    faces = _workplane_list(pkg)
    if not faces:
        return {}
    field = "target_lx" if metric_key == "illuminance_avg" else ("target_u0" if metric_key == "uniformity_u0" else "")
    if not field:
        return {}
    vals: List[float] = []
    for face in faces:
        ill = face.get("illuminance") if isinstance(face.get("illuminance"), dict) else {}
        raw = ill.get(field)
        if _valid_pos_num(raw):
            vals.append(float(raw))
    if not vals:
        return {}
    if len(faces) > 1 and any(abs(v - vals[0]) > 1e-6 for v in vals[1:]):
        return {}
    return {
        "metric": metric_key,
        "op": ">=",
        "value": vals[0],
        "unit": "lx" if field == "target_lx" else "—",
        "standard": "DIALux 预设",
        "table": "",
        "source_tag": "DIALux 预设",
    }


_TW_RANGE_RE = re.compile(r"(?<!\d)(2700|3000|3500|4000|5000|5700|6000|6500)\s*[-~～]\s*(2700|3000|3500|4000|5000|5700|6000|6500)\s*K?(?!\d)", re.IGNORECASE)
_EXPLICIT_CCT_RE = re.compile(r"(?<!\d)(2700|3000|3500|4000|5000|5700|6000|6500)\s*K(?![a-z0-9])", re.IGNORECASE)
_BARE_CCT_RE = re.compile(r"(?:^|[-_\s/])(2700|3000|3500|4000|5000|5700|6000|6500)(?=$|[-_\s/])", re.IGNORECASE)
_NON_CCT_NEXT_RE = re.compile(r"^\s*[-_\s]*(?:lm|lumen|h|hr|hrs|w|mm|ip\d*)\b", re.IGNORECASE)


def _extract_nominal_cct(model: str) -> Optional[int]:
    if not model or _TW_RANGE_RE.search(model):
        return None
    m_exp = _EXPLICIT_CCT_RE.search(model)
    if m_exp:
        return int(m_exp.group(1))
    for m in _BARE_CCT_RE.finditer(model):
        tail = model[m.end():]
        if _NON_CCT_NEXT_RE.match(tail):
            continue
        return int(m.group(1))
    return None


def _ies_metadata_warnings(pkg: Dict[str, Any]) -> List[str]:
    """交叉检查灯具型号标称色温与 PDF 读出 CCT / Ra 是否存在疑似默认回落偏差。"""
    warnings: List[str] = []
    cct = _dig(pkg, ("metrics_extra", "cct_k"))
    ra = _dig(pkg, ("metrics_extra", "ra"))
    if _valid_pos_num(cct):
        for lum in pkg.get("luminaires") or []:
            if not isinstance(lum, dict):
                continue
            model = str(lum.get("model") or "")
            nominal = _extract_nominal_cct(model)
            if nominal is not None and abs(nominal - float(cct)) >= 500:
                warnings.append(
                    f"灯具型号 `{model}` 标称色温约为 {nominal} K，但 PDF 报表读出 {_fmt_num(cct, 'K')}"
                    "（可能因 IES 缺失色温扩展字段导致 DIALux 回落默认值）。"
                )
    if _valid_pos_num(ra) and abs(float(ra) - 100.0) < 1e-6:
        warnings.append(
            "PDF 报表读出 Ra=100（常见于由 LDT 转换且缺失显色指数标签的 IES 文件，DIALux 默认填 100，请以厂商规格书核实）。"
        )
    return warnings


def _effective_rule(pkg: Dict[str, Any], crit: Dict[str, Dict[str, Any]], metric_key: str) -> Dict[str, Any]:
    rule = crit.get(metric_key) or {}
    if rule:
        return rule
    return _pdf_fallback_rule(pkg, metric_key)


def _fmt_rule_threshold(rule: Dict[str, Any]) -> str:
    if not rule:
        return "—（标准未规定）"
    txt = _crit_text(rule) or "—（标准未规定）"
    tag = str(rule.get("source_tag") or "").strip()
    if tag and txt != "—（标准未规定）":
        return f"{txt}（{tag}）"
    return txt


def _metric_table(pkg: Dict[str, Any], crit: Dict[str, Dict[str, Any]],
                  metrics: Sequence[Dict[str, Any]], value_header: str) -> List[str]:
    """六项指标的 markdown 表（行序＝ ``metrics`` 给的顺序）。"""
    out = [f"| 指标 | {value_header} | 判据阈值 | 判定 |", "|---|---:|---:|---|"]
    for metric in metrics:
        value = _metric_value(pkg, metric)
        rule = _effective_rule(pkg, crit, metric["crit"])
        # 无判据时写「—（标准未规定）」，与 JS 侧 metrics.js 逐字一致（
        # 2026-10-13 由跨语言一致性断言抓出：原先这里写「—」，两侧措辞不同）。
        threshold = _fmt_rule_threshold(rule)
        out.append(
            f"| {metric['label']} | {_fmt_metric_value(pkg, metric, value)} "
            f"| {threshold} | {_judge(value, rule.get('op'), rule.get('value'))} |"
        )
    return out


def _workplane_table(pkg: Dict[str, Any], crit: Dict[str, Dict[str, Any]]) -> List[str]:
    """一个工作面一行：Ē 和 U₀ 各自带判据与判定（不合并，不取最不利）。"""
    out = [
        "| 工作面 | Ē | 判据阈值 | 判定 | U₀ | 判据阈值 | 判定 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for row in _workplane_row_data(pkg, crit):
        out.append(
            f"| {row['name']} | {row['avgText']} | {row['avgThreshold']} | {row['avgVerdict']} "
            f"| {row['u0Text']} | {row['u0Threshold']} | {row['u0Verdict']} |"
        )
    return out


def _point_table(pkg: Dict[str, Any], crit: Dict[str, Dict[str, Any]]) -> List[str]:
    """一个计算点一行：只有 E，没有 U₀ 这一列。"""
    out = ["| 计算点 | E | 判据阈值 | 判定 |", "|---|---:|---:|---:|"]
    for row in _point_row_data(pkg, crit):
        out.append(
            f"| {row['name']} | {row['eText']} | {row['eThreshold']} | {row['eVerdict']} |"
        )
    return out


def _effect_block(pkg: Dict[str, Any], crit: Dict[str, Dict[str, Any]]) -> str:
    """明效果块。

    表头按数据来源切换：实算包写「实测值」，预测包写「预估值」并加一行说明。
    这不是措辞洁癖——两种数的可信度差一个量级，混在一个表头下就是误导。

    工作面一个还是多个，表格形状不同（2026-12-08 用户决定：多工作面就是每工作面
    一个，不合并）：
      * 单个工作面 → 原来的六项指标表，逐字不变（调用方与 JS 侧都在依赖它）；
      * 多个工作面 → 「一格一面」表（每面自己的 Ē 与 U₀）＋ 其余四项指标表。
    计算点在任何情况下都另起一表：只有 E，没有 U₀ 列。
    """
    predicted = _is_prediction_package(pkg)
    value_header = "预估值" if predicted else "实测值"
    lines = [_block_header("2. 照明效果（六项指标）"), ""]
    if predicted:
        lines.append("> ⚠ 本表为**算法预估**（未经 DIALux 实算），"
                     "不得作为验收或合规结论依据。")
        lines.append("")
    faces = _workplane_list(pkg)
    multi = len(faces) > 1
    if not multi:
        lines.extend(_metric_table(pkg, crit, _METRICS, value_header))
    else:
        lines.extend(_workplane_table(pkg, crit))
        lines.append("")
        lines.append("> 一格一面：每个工作面各自报 Ē 与 U₀，不合并、不加权、不取最不利"
                     "——GB 50034 按场所逐行判，标准里没有「把 N 张桌面并成一个数」这一步。")
        lines.append("")
        rest = [m for m in _METRICS if m["crit"] not in ("illuminance_avg", "uniformity_u0")]
        lines.extend(_metric_table(pkg, crit, rest, value_header))
    points = _point_row_data(pkg, crit)
    if points:
        lines.append("")
        lines.append("> 计算点只报该点照度，不报均匀度——evo 不替计算点计算 U₀；"
                     "阈值沿用维持平均照度判据，作参考。")
        lines.append("")
        lines.extend(_point_table(pkg, crit))
    ugr_line = _ugr_point_line(pkg)
    if ugr_line:
        lines.append("")
        lines.append(ugr_line)
    ies_warns = _ies_metadata_warnings(pkg)
    if ies_warns:
        lines.append("")
        for w in ies_warns:
            lines.append(f"> ⚠ 元数据提示：{w}")
    if multi:
        bits: List[str] = []
        for i, face in enumerate(faces, start=1):
            ill = face.get("illuminance") if isinstance(face.get("illuminance"), dict) else {}
            seg: List[str] = []
            if ill.get("emin_lx") is not None and ill.get("emax_lx") is not None:
                seg.append(f"E最小 {_fmt_num(ill['emin_lx'], 'lx')} / "
                           f"E最大 {_fmt_num(ill['emax_lx'], 'lx')}")
            if ill.get("uniformity_g2") is not None:
                seg.append(f"g2 {ill['uniformity_g2']}")
            if seg:
                bits.append(f"{_face_name(face, i)}：" + " / ".join(seg))
        if bits:
            lines.append("")
            lines.append("补充：" + "；".join(bits) + "。")
    else:
        illum = _dig(pkg, ("workplane", "illuminance")) or {}
        extra_bits = []
        if illum.get("emin_lx") is not None and illum.get("emax_lx") is not None:
            extra_bits.append(f"E最小 {_fmt_num(illum['emin_lx'], 'lx')} / "
                              f"E最大 {_fmt_num(illum['emax_lx'], 'lx')}")
        if illum.get("uniformity_g2") is not None:
            extra_bits.append(f"g2 {illum['uniformity_g2']}")
        if extra_bits:
            lines.append("")
            lines.append("补充：" + "；".join(extra_bits) + "。")
    notes = _assumption_notes(pkg)
    if notes:
        lines.append("")
        lines.append("### 假设（可核对）")
        lines.append("")
        for note in notes:
            lines.append(f"- {note}")
    return "\n".join(lines)


def _render_block(images: Optional[Sequence[Any]]) -> str:
    """图件块。元素可以是路径字符串，也可以是 ``{path, caption}`` 字典。

    带 caption 时同时写入图注——交付件里必须能让读者分清图是什么
    （例：DIALux 报表页的照度网格视图 ≠ 光线追踪渲染图）。
    """
    lines = [_block_header("3. 渲染效果"), ""]
    if not images:
        lines.append("> 未取证：渲染图/伪彩照度图尚未导出（待真机单点出图后补入）。")
        return "\n".join(lines)
    for item in images:
        if isinstance(item, dict):
            image = item.get("path") or item.get("src")
            caption = item.get("caption")
        else:
            image, caption = item, None
        if not image:
            continue
        lines.append(f"![{caption or '渲染效果'}]({image})")
        if caption:
            lines.append("")
            lines.append(f"*图：{caption}*")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _quote_lines(rules: Sequence[Dict[str, Any]]) -> List[str]:
    """「依据原文」小节：每条款一行，同条款去重（按首次出现顺序）。

    为什么要去重：会议室的照度/UGR/均匀度/Ra 四条判据都引 5.3.2，重复四遍
    只会让报告变长而不会多出一丝信息。无条款号的旧判据表不出这个小节。
    """
    seen: Dict[str, Dict[str, Any]] = {}
    for rule in rules:
        clause = rule.get("clause")
        if clause and clause not in seen:
            seen[clause] = rule
    if not seen:
        return []
    lines = ["", "### 依据原文", ""]
    for clause, rule in seen.items():
        standard = rule.get("standard") or STANDARD
        pages = []
        if rule.get("page_print"):
            pages.append(f"印刷 {rule['page_print']}")
        if rule.get("page_pdf"):
            pages.append(f"PDF {rule['page_pdf']}")
        where = f"{standard}，" + " / ".join(pages) if pages else standard
        head = f"- **{clause} 条**（{where}）"
        quote = rule.get("quote")
        lines.append(f"{head}：{quote}" if quote else head)
    return lines


def _standard_block(
    crit: Dict[str, Dict[str, Any]],
    criteria_raw: Optional[Dict[str, Any]],
    pkg: Optional[Dict[str, Any]] = None,
) -> str:
    lines = [_block_header("4. 对标国标"), ""]
    if not crit:
        has_pdf_target = False
        if isinstance(pkg, dict):
            has_pdf_target = any(
                _valid_pos_num(((f.get("illuminance") or {}).get("target_lx")))
                or _valid_pos_num(((f.get("illuminance") or {}).get("target_u0")))
                for f in _workplane_list(pkg)
            )
        if has_pdf_target:
            lines.append("> 未提供外部国标判据表（第 2 节已按 DIALux PDF 预设目标值标示参考判定）。")
        else:
            lines.append("> 未取证：未提供判据表。")
        return "\n".join(lines)
    lines.append("| 指标 | 阈值 | 出处 |")
    lines.append("|---|---:|---|")
    for metric in _METRICS:
        rule = crit.get(metric["crit"])
        if not rule:
            continue
        source = f"{rule.get('standard', STANDARD)} {rule.get('table', '—')}"
        bits = []
        if rule.get("page_print"):
            bits.append(f"印刷 {rule['page_print']}")
        if rule.get("page_pdf"):
            bits.append(f"PDF {rule['page_pdf']}")
        if bits:
            source += "（" + " / ".join(bits) + "）"
        lines.append(
            f"| {metric['label']} | {_crit_text(rule)} | {source} |"
        )
    cct = crit.get("cct_k")
    if cct is None:
        lines.append(f"| 相关色温 CCT | —（{STANDARD} 未对会议室规定色温限值） | — |")
    lines.extend(_quote_lines([r for r in (crit.get(m["crit"]) for m in _METRICS) if r]))
    if criteria_raw and criteria_raw.get("unevidenced"):
        lines.append("")
        lines.append("未取证项（不参与判定）：")
        for item in criteria_raw["unevidenced"]:
            lines.append(f"- {item.get('item')}：{item.get('reason')}")
    return "\n".join(lines)


def _price_block(price: Optional[Dict[str, Any]]) -> str:
    lines = [_block_header("5. 价格"), ""]
    if not price:
        lines.append("> 未取证：灯具采购价与安装费明细待团队补充；对标口径见《详细计算过程文档》。")
        return "\n".join(lines)
    source = price.get("source")
    rows = price.get("items") or []
    if rows:
        lines.append("| 项目 | 单价 | 数量 | 小计 |")
        lines.append("|---|---:|---:|---:|")
        for item in rows:
            lines.append(
                f"| {item.get('name')} | {_fmt_num(item.get('unit_price'), '元')} "
                f"| {item.get('qty') or '—'} | {_fmt_num(item.get('subtotal'), '元')} |"
            )
    if price.get("total") is not None:
        lines.append("")
        lines.append(f"含税总价：**{_fmt_num(price['total'], '元')}**（估算范围 {price.get('range') or '—'}）。")
    if source:
        lines.append("")
        lines.append(f"> 口径说明：{source}")
    return "\n".join(lines)


def _energy_block(pkg: Dict[str, Any], price: Optional[Dict[str, Any]]) -> str:
    metrics = pkg.get("metrics_extra") or {}
    lines = [_block_header("6. 节能"), ""]
    energy = metrics.get("energy_kwh_a")
    energy_max = metrics.get("energy_max_kwh_a")
    if energy is None:
        lines.append("> 能耗估算未取证（报表未含该页）。")
        return "\n".join(lines)
    lines.append(f"- 年能耗估算：**{_fmt_num(energy, 'kWh/a')}**"
                 + (f"（上限 {_fmt_num(energy_max, 'kWh/a')}）" if energy_max is not None else ""))
    lpd = metrics.get("lpd_w_m2")
    if lpd is not None:
        lines.append(f"- 照明功率密度：{_fmt_num(lpd, 'W/m²')}")
    if price and price.get("electricity_price") and price.get("annual_saving_kwh"):
        saving_kwh = price["annual_saving_kwh"]
        cost = saving_kwh * price["electricity_price"]
        lines.append(f"- 年节电量估算：{_fmt_num(saving_kwh, 'kWh/a')} → 年节电费约 {_fmt_num(round(cost), '元')}"
                     f"（电价 {price['electricity_price']} 元/kWh，估算口径）")
    else:
        lines.append("- 节电对比：未取证（需对照方案能耗与电价口径）。")
    return "\n".join(lines)


def _missing_block(pkg: Dict[str, Any], price: Optional[Dict[str, Any]],
                   images: Optional[Sequence[str]]) -> str:
    lines = [_block_header("7. 结论与未取证项"), ""]
    missing = list(pkg.get("_missing") or [])
    if price is None:
        missing.append("价格数据（灯具采购价 / 安装费）")
    if not images:
        missing.append("渲染图 / 伪彩照度图")
    if _ugr_records(pkg) is None:
        missing.append("UGR 实测值（报表未含眩光计算页）")
    lines.append("**结论**：以上指标均来自 DIALux 导出（机读结果包），AI 只做组织与文字。")
    if _is_prediction_package(pkg):
        lines[-1] = ("**结论**：以上指标为**算法预估**（未进 DIALux 实算），"
                     "本报告不能作为验收或合规依据；实算结论须以 DIALux 回读报表为准。")
    lines.append("")
    if missing:
        lines.append("**未取证项**：")
        for item in missing:
            lines.append(f"- {item}：待补充，不参与判定。")
    else:
        lines.append("**未取证项**：无。")
    return "\n".join(lines)


def assemble_report(
    package: Dict[str, Any],
    *,
    criteria: Optional[Dict[str, Any]] = None,
    price: Optional[Dict[str, Any]] = None,
    render_images: Optional[Sequence[Any]] = None,
    project_name: str = "会议室照明设计",
    generated_on: Optional[str] = None,
    lamp_lib: Optional[str] = None,
) -> str:
    """结果包（＋判据表/价格/图件）→ 报告 Markdown。

    ``render_images`` 元素为路径字符串或 ``{path, caption}``（带图注）。
    ``lamp_lib``＝灯库 JSON 路径；缺省读环境变量 ``GUANGSHU_LAMP_LIB``，
    都没有则灯库校验如实标未接入（不编数）。
    """
    crit = _criteria_index(criteria)
    source_pdf = (package.get("artifacts") or {}).get("report_pdf")
    lines: List[str] = [
        f"# {project_name} · 照明设计报告",
        "",
        f"> 生成日期：{generated_on or date.today().isoformat()} ｜ 数据来源：DIALux 报表"
        + (f"（`{source_pdf}`）" if source_pdf else "")
        + " ｜ 机读通道：报表 PDF → 结果包（schema v1）",
        "> 口径：六项指标固定（维持平均照度 / UGR / U₀ / Ra / CCT / LPD）；数值全部来自 DIALux 导出，未取证项显式标注。",
        "",
        "---",
        "",
    ]
    lines.append(_luminaire_block(package, crit, lamp_lib))
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(_effect_block(package, crit))
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(_render_block(render_images))
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(_standard_block(crit, criteria, package))
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(_price_block(price))
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(_energy_block(package, price))
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(_missing_block(package, price, render_images))
    lines.append("")
    return "\n".join(lines)


def markdown_to_docx(markdown_text: str, out_path: Path, *,
                     reference: Optional[Path] = None) -> Path:
    """Markdown → DOCX（pandoc，带中文 reference 模板），并给表格补边框。

    依赖：pypandoc_binary（自带 pandoc）。缺依赖时给出明确安装提示。
    """
    from pathlib import Path as _Path

    try:
        import pypandoc
    except ImportError as exc:  # pragma: no cover - 环境相关
        raise RuntimeError("导出 DOCX 需要 pandoc：pip install pypandoc_binary") from exc

    out = _Path(out_path)
    ref = reference if reference is not None else (_Path(__file__).parent / "assets" / "reference_zh.docx")
    args = [f"--reference-doc={ref}"] if ref and _Path(ref).exists() else []
    pypandoc.convert_text(markdown_text, "docx", format="gfm",
                          outputfile=str(out), extra_args=args)

    # 后处理：直接给每个表格加边框（样式继承在部分渲染器里不稳，直接格式化最可靠）
    try:
        import docx
        from docx.oxml import parse_xml
        from docx.oxml.ns import nsdecls

        document = docx.Document(str(out))
        border_xml = (
            '<w:tblBorders %s>'
            '<w:top w:val="single" w:sz="4" w:color="808080"/>'
            '<w:left w:val="single" w:sz="4" w:color="808080"/>'
            '<w:bottom w:val="single" w:sz="4" w:color="808080"/>'
            '<w:right w:val="single" w:sz="4" w:color="808080"/>'
            '<w:insideH w:val="single" w:sz="4" w:color="808080"/>'
            '<w:insideV w:val="single" w:sz="4" w:color="808080"/>'
            '</w:tblBorders>' % nsdecls('w'))
        for table in document.tables:
            table._tbl.tblPr.append(parse_xml(border_xml))
        document.save(str(out))
    except ImportError:  # pragma: no cover - 没 python-docx 就跳过打磨
        pass
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse
    import json
    from pathlib import Path

    ap = argparse.ArgumentParser(
        prog="python -m optiflow.report_assembler",
        description="结果包 JSON → 照明设计报告（Markdown）",
    )
    ap.add_argument("package", help="结果包 JSON 路径")
    ap.add_argument("-o", "--out", help="输出 Markdown 路径（缺省打印到 stdout）")
    ap.add_argument("--criteria", help="判据表 JSON 路径")
    ap.add_argument("--price", help="价格 JSON 路径（可选）")
    ap.add_argument("--lamp-lib", help="灯库 JSON 路径（缺省读环境变量 GUANGSHU_LAMP_LIB）")
    ap.add_argument("--image", action="append", default=None, help="渲染图路径（可多次）")
    ap.add_argument("--docx", help="同时导出 DOCX（需要 pypandoc_binary）")
    ap.add_argument("--project-name", default="会议室照明设计")
    args = ap.parse_args(argv)

    package = json.loads(Path(args.package).read_text(encoding="utf-8"))
    criteria = json.loads(Path(args.criteria).read_text(encoding="utf-8")) if args.criteria else None
    price = json.loads(Path(args.price).read_text(encoding="utf-8")) if args.price else None
    text = assemble_report(
        package, criteria=criteria, price=price,
        render_images=args.image, project_name=args.project_name,
        lamp_lib=args.lamp_lib,
    )
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"报告已写入：{args.out}")
    else:
        print(text)
    if args.docx:
        docx_path = markdown_to_docx(text, Path(args.docx))
        print(f"DOCX 已写入：{docx_path}")
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main())
