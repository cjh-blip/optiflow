"""D2-A `.evo` 容器 STEP 毫秒级快检（纯 Python 标准库，零 DIALux 依赖）。

保留 PDF 作为甲方硬交付物；本模块用于把内部核对从「等 50s PDF + 正则盲抠」
升级为「<20 ms 确定性结构化校验」。

核心读取项：
1. `Project/ProjectData/ProjectData.dat`（ISO-10303-21 STEP）：
   - `LuminaireElement` / `LuminairePrototype` / `FurnitureElement` / `FurniturePrototype` /
     `Space` / `CalculationGridSurface` / `CalculationPoint`
   - 原型属性追踪：`AdministrationData`（`.RealProduct.` vs `.Placeholder.`）与
     `ProductData` → `LanguageDependentTextContainer`（`ArticleNo` / `ArticleName` / `FileName`）
2. `Project/STF/*`：原件名称、字节数与 `sha256`（验证与上游 `room.stf` 同源）
3. `Project/Results/*.rsl`：结果存在性、组名、总字节与 ZIP 修改时间
4. `Project/ScenegraphScene`：Boost 二进制存在性与坐标快速核验
"""
from __future__ import annotations

import datetime
import hashlib
import re
import struct
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import unquote

__all__ = [
    "QuantityMismatch",
    "inspect_evo_container",
    "check_positions_in_scenegraph",
    "verify_evo_against_plan",
]

_ENTITY_LINE_RE = re.compile(r"^#(\d+)\s*=\s*(.*)$", re.M)
_TYPE_CALL_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*\(")
_REF_RE = re.compile(r"#(\d+)")
_ADMIN_RE = re.compile(
    r"AdministrationData\s*\(\s*'([^']*)'\s*,\s*[-+\d]+\s*,\s*\.([^.]+)\.\s*,\s*\.([^.]+)\."
)
_PRODUCT_RE = re.compile(r"ProductData\s*\(\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*#(\d+)")
_QUOTED_PAIR_RE = re.compile(r"\(\s*\.([A-Za-z0-9_]+)\.\s*,\s*'([^']*)'\s*\)")
_CALC_NAME_RE = re.compile(r"^(?:CalculationGridSurface|CalculationPoint)\s*\(\s*\d+\s*,\s*'([^']*)'")
_REL_PAIR_RE = re.compile(r"\(#\d+\s*,\s*#\d+\)")
_REL_TAIL_RE = re.compile(r"#(\d+)\s*\)\s*;?\s*$")


class QuantityMismatch(ValueError):
    """`.evo` 内灯具总数与期望方案数量不一致。"""

    def __init__(self, expected: int, actual: int, detail: str = "") -> None:
        self.expected = expected
        self.actual = actual
        self.detail = detail or f"期望 {expected} 件，.evo 实际 {actual} 件"
        super().__init__(self.detail)


def _decode_step_text(raw: bytes) -> str:
    return raw.decode("utf-8-sig", "replace")


def _parse_entities(txt: str) -> Dict[int, str]:
    return {int(m.group(1)): m.group(2).strip() for m in _ENTITY_LINE_RE.finditer(txt)}


def _extract_prototype(oid: int, body: str, objs: Dict[int, str]) -> Dict[str, Any]:
    """追踪单个 LuminairePrototype 的真实/占位状态与型号文本信息。"""
    refs = [int(x) for x in _REF_RE.findall(body)]
    is_placeholder: Optional[bool] = None
    product_kind: Optional[str] = None
    brand: Optional[str] = None
    article_no: Optional[str] = None
    article_name: Optional[str] = None
    file_name: Optional[str] = None

    for ref_id in refs:
        sub = objs.get(ref_id, "")
        if sub.startswith("AdministrationDataPropertySet"):
            for sub_ref in _REF_RE.findall(sub):
                target = objs.get(int(sub_ref), "")
                am = _ADMIN_RE.search(target)
                if am:
                    product_kind = am.group(3)
                    is_placeholder = product_kind == "Placeholder"
                    break
        elif sub.startswith("ProductDataPropertySet"):
            for sub_ref in _REF_RE.findall(sub):
                target = objs.get(int(sub_ref), "")
                pm = _PRODUCT_RE.search(target)
                if pm:
                    brand = pm.group(1) or None
                    text_container = objs.get(int(pm.group(3)), "")
                    pairs = dict(_QUOTED_PAIR_RE.findall(text_container))
                    article_no = pairs.get("ArticleNo") or None
                    article_name = pairs.get("ArticleName") or None
                    raw_fn = pairs.get("FileName") or ""
                    file_name = unquote(raw_fn) if raw_fn else None
                    break

    return {
        "id": oid,
        "brand": brand,
        "article_no": article_no,
        "article_name": article_name,
        "file_name": file_name,
        "product_kind": product_kind,
        "is_placeholder": is_placeholder,
    }


def _classify_replacement_mode(elem_count: int, proto_count: int, placeholder_count: int) -> str:
    if elem_count == 0:
        return "empty"
    if proto_count == 0:
        return "unknown"
    if placeholder_count == proto_count:
        return "placeholder_only"
    if placeholder_count > 0:
        return "partial_placeholder"
    if proto_count <= max(4, elem_count // 10):
        return "batch_replaced"
    return "per_fixture"


def _zip_info_ts(info: zipfile.ZipInfo) -> float:
    return datetime.datetime(*info.date_time).timestamp()


def inspect_evo_container(evo_path: str | Path) -> Dict[str, Any]:
    """只读快检 `.evo` 容器（ZIP + STEP + STF + Results + ScenegraphScene）。"""
    path = Path(evo_path)
    if not path.is_file():
        return {"ok": False, "code": "evo_not_found", "error": f"找不到 .evo 文件：{path}"}

    t0 = time.perf_counter()
    try:
        zf = zipfile.ZipFile(path, "r")
    except zipfile.BadZipFile:
        return {"ok": False, "code": "invalid_evo", "error": f"不是有效的 ZIP/.evo 容器：{path.name}"}

    with zf:
        infos = zf.infolist()
        names = {i.filename for i in infos}
        dat_name = "Project/ProjectData/ProjectData.dat"
        if dat_name not in names:
            return {
                "ok": False,
                "code": "missing_project_data",
                "error": f"容器缺少 {dat_name}，无法读取工程结构",
            }

        raw_dat = zf.read(dat_name)
        txt = _decode_step_text(raw_dat)
        is_step = txt.lstrip().startswith("ISO-10303-21")
        objs = _parse_entities(txt)

        luminaire_count = 0
        furniture_count = 0
        furniture_prototype_count = 0
        space_count = 0
        prototypes: List[Dict[str, Any]] = []
        proto_elem_counts: Dict[int, int] = {}
        calc_surfaces: List[str] = []
        calc_points: List[str] = []

        for oid, body in objs.items():
            tm = _TYPE_CALL_RE.match(body)
            if not tm:
                continue
            etype = tm.group(1)
            if etype == "LuminaireElement":
                luminaire_count += 1
            elif etype == "LuminairePrototype":
                prototypes.append(_extract_prototype(oid, body, objs))
            elif etype == "RelDefinesByPrototype":
                tail_m = _REL_TAIL_RE.search(body)
                if tail_m:
                    pid = int(tail_m.group(1))
                    pair_n = len(_REL_PAIR_RE.findall(body))
                    proto_elem_counts[pid] = proto_elem_counts.get(pid, 0) + pair_n
            elif etype == "FurnitureElement":
                furniture_count += 1
            elif etype == "FurniturePrototype":
                furniture_prototype_count += 1
            elif etype == "Space":
                space_count += 1
            elif etype == "CalculationGridSurface":
                cm = _CALC_NAME_RE.match(body)
                calc_surfaces.append(cm.group(1) if cm else f"CalculationGridSurface#{oid}")
            elif etype == "CalculationPoint":
                cm = _CALC_NAME_RE.match(body)
                calc_points.append(cm.group(1) if cm else f"CalculationPoint#{oid}")

        for idx, proto in enumerate(prototypes, start=1):
            pid = int(proto["id"])
            proto["element_count"] = int(proto_elem_counts.get(pid, 0))
            stem = Path(proto["file_name"]).stem if proto.get("file_name") else ""
            brand = str(proto.get("brand") or "").strip()
            art_name = str(proto.get("article_name") or "").strip()
            art_no = str(proto.get("article_no") or "").strip()
            if proto.get("is_placeholder"):
                disp = brand or art_name or f"占位符 {idx}"
                if brand and art_name and art_name not in brand:
                    disp = f"{brand}（{art_name}）"
                proto["display_name"] = disp
                proto["source_key"] = brand or art_name or f"占位符 {idx}"
            else:
                base_name = art_name or art_no or stem
                proto["display_name"] = base_name or f"灯型 #{pid}"
                proto["source_key"] = base_name or proto["display_name"]

        placeholder_count = sum(1 for p in prototypes if p.get("is_placeholder") is True)
        proto_count = len(prototypes)
        replacement_mode = _classify_replacement_mode(luminaire_count, proto_count, placeholder_count)

        stf_entries: List[Dict[str, Any]] = []
        for info in infos:
            if info.filename.startswith("Project/STF/") and not info.is_dir():
                blob = zf.read(info.filename)
                stf_entries.append({
                    "name": info.filename,
                    "bytes": len(blob),
                    "sha256": hashlib.sha256(blob).hexdigest(),
                })

        rsl_infos = [
            i for i in infos
            if i.filename.startswith("Project/Results/") and not i.is_dir() and i.filename.lower().endswith(".rsl")
        ]
        groups = sorted({
            i.filename.split("/")[2] for i in rsl_infos if len(i.filename.split("/")) > 2
        })
        latest_rsl_ts = max((_zip_info_ts(i) for i in rsl_infos), default=None)

        sg_info = next((i for i in infos if i.filename == "Project/ScenegraphScene"), None)
        sg_boost = False
        if sg_info is not None:
            with zf.open(sg_info.filename) as sf:
                sg_boost = b"serialization::archive" in sf.read(64)

    parse_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "ok": True,
        "code": "ok",
        "path": str(path),
        "bytes": path.stat().st_size,
        "parse_ms": parse_ms,
        "is_step": is_step,
        "entity_count": len(objs),
        "luminaire_count": luminaire_count,
        "prototype_count": proto_count,
        "placeholder_count": placeholder_count,
        "replacement_mode": replacement_mode,
        "prototypes": prototypes,
        "furniture_count": furniture_count,
        "furniture_prototype_count": furniture_prototype_count,
        "has_furniture": furniture_count > 0,
        "has_room": space_count > 0,
        "space_count": space_count,
        "calc_surfaces": calc_surfaces,
        "calc_points": calc_points,
        "stf_entries": stf_entries,
        "results": {
            "has_results": bool(rsl_infos),
            "rsl_count": len(rsl_infos),
            "total_bytes": sum(i.file_size for i in rsl_infos),
            "groups": groups,
            "latest_zip_mtime": latest_rsl_ts,
        },
        "scenegraph": {
            "exists": sg_info is not None,
            "bytes": sg_info.file_size if sg_info is not None else 0,
            "is_boost_archive": sg_boost,
        },
    }


def check_positions_in_scenegraph(
    evo_path: str | Path,
    expected_xyz: Sequence[Sequence[float]],
    *,
    tol: float = 0.002,
) -> Dict[str, Any]:
    """在 `Project/ScenegraphScene` 中用小端 float64 三元组核对坐标命中率。"""
    path = Path(evo_path)
    try:
        with zipfile.ZipFile(path, "r") as zf:
            if "Project/ScenegraphScene" not in zf.namelist():
                return {"available": False, "reason": "缺少 Project/ScenegraphScene", "matched": 0, "total": len(expected_xyz)}
            blob = zf.read("Project/ScenegraphScene")
    except (OSError, zipfile.BadZipFile) as exc:
        return {"available": False, "reason": str(exc), "matched": 0, "total": len(expected_xyz)}

    if len(blob) < 24:
        return {"available": False, "reason": "ScenegraphScene 过短", "matched": 0, "total": len(expected_xyz)}

    matched = 0
    missing: List[List[float]] = []
    # 只扫描对齐或 1 字节步进的 24B float64 三元组：仅针对少量期望坐标做过滤匹配
    targets = [(float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0) for p in expected_xyz]
    unmatched = set(range(len(targets)))
    view = memoryview(blob)
    limit = len(blob) - 24
    for off in range(0, limit + 1):
        if not unmatched:
            break
        x, y, z = struct.unpack_from("<ddd", view, off)
        if not (-1000.0 <= x <= 1000.0 and -1000.0 <= y <= 1000.0 and -100.0 <= z <= 100.0):
            continue
        hit = None
        for idx in unmatched:
            tx, ty, tz = targets[idx]
            if abs(x - tx) <= tol and abs(y - ty) <= tol and abs(z - tz) <= tol:
                hit = idx
                break
        if hit is not None:
            unmatched.remove(hit)
            matched += 1

    for idx in sorted(unmatched):
        missing.append(list(targets[idx]))
    return {
        "available": True,
        "matched": matched,
        "total": len(targets),
        "all_matched": len(unmatched) == 0,
        "missing": missing,
    }


def verify_evo_against_plan(
    evo_info: Dict[str, Any],
    *,
    expected_count: Optional[int] = None,
    expected_stf_sha256: Optional[str] = None,
    require_real_products: bool = False,
    expected_lamp_plan: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """对照方案判据校验 `.evo` 快检结果，生成结构化不一致清单。"""
    def normalized_file(raw: Any) -> str:
        if not raw:
            return ""
        return unquote(str(raw).replace("\\", "/")).rsplit("/", 1)[-1]

    evidence = {
        "container_checked": ["prototype_model", "element_count", "file_name"],
        "ies_bytes_verified": False,
        "ies_sha256_verified": False,
        "note": "容器只证明原型名称、数量与配光文件名；IES 字节及 SHA-256 须由外部文件核对",
    }
    if not evo_info.get("ok"):
        code = str(evo_info.get("code") or "invalid_evo")
        msg = str(evo_info.get("error") or "无法读取 .evo 容器")
        return {
            "ok": False,
            "code": code,
            "mismatches": [{"code": code, "message": msg}],
            "summary": msg,
            "actual_count": None,
            "expected_count": expected_count,
            "ies_bytes_verified": False,
            "evidence": evidence,
        }

    actual_count = evo_info.get("luminaire_count")
    mismatches: List[Dict[str, Any]] = []
    expected_specs: Dict[Tuple[str, str], Dict[str, Any]] = {}

    if expected_lamp_plan is not None:
        groups = expected_lamp_plan.get("groups") if isinstance(expected_lamp_plan, dict) else None
        if not isinstance(groups, list) or not groups:
            mismatches.append({
                "code": "plan_groups_missing",
                "message": "lamp_plan 缺少 groups，无法逐原型核对 .evo",
            })
            groups = []
        model_files: Dict[str, set] = {}
        for idx, group in enumerate(groups):
            if not isinstance(group, dict):
                mismatches.append({
                    "code": "plan_group_invalid",
                    "group_index": idx,
                    "message": "lamp_plan 存在非对象 group",
                })
                continue
            model = str(group.get("model") or "").strip()
            raw_file = group.get("ies_path") or group.get("ies_file") or group.get("file_name") or ""
            file_name = normalized_file(raw_file)
            try:
                count = int(group.get("count"))
            except (TypeError, ValueError):
                count = 0
            if not model or not file_name or count <= 0:
                mismatches.append({
                    "code": "plan_identity_invalid",
                    "group_index": idx,
                    "model": model or None,
                    "file_name": file_name or None,
                    "count": count,
                    "message": "lamp_plan 原型身份字段缺失或数量非正，无法核对 .evo",
                })
                continue
            model_files.setdefault(model, set()).add(file_name)
            key = (model, file_name)
            if key not in expected_specs:
                expected_specs[key] = {"model": model, "file_name": file_name, "count": 0, "group_ids": []}
            expected_specs[key]["count"] += count
            expected_specs[key]["group_ids"].append(str(group.get("id") or f"group-{idx + 1}"))

        for model, files in sorted(model_files.items()):
            if len(files) > 1:
                mismatches.append({
                    "code": "plan_prototype_conflict",
                    "model": model,
                    "file_names": sorted(files),
                    "message": f"同一型号在 lamp_plan 中对应多个配光文件：{sorted(files)}",
                })
        if expected_count is None and expected_specs:
            expected_count = sum(int(spec["count"]) for spec in expected_specs.values())

    if expected_count is not None and actual_count != int(expected_count):
        err = QuantityMismatch(int(expected_count), int(actual_count or 0))
        mismatches.append({
            "code": "QuantityMismatch",
            "expected": err.expected,
            "actual": err.actual,
            "message": f"灯数不一致：方案应有 {err.expected} 盏，.evo 实际 {err.actual} 盏",
        })

    if expected_stf_sha256:
        stf_hashes = {e.get("sha256") for e in (evo_info.get("stf_entries") or []) if e.get("sha256")}
        if stf_hashes and expected_stf_sha256 not in stf_hashes:
            mismatches.append({
                "code": "stf_mismatch",
                "expected": expected_stf_sha256,
                "actual": sorted(stf_hashes),
                "message": "容器内嵌 STF 指纹与本次导出的 room.stf 不一致（可能不是同一次导入的工程）",
            })

    if require_real_products and int(evo_info.get("placeholder_count") or 0) > 0:
        mismatches.append({
            "code": "placeholder_remaining",
            "placeholder_count": int(evo_info["placeholder_count"]),
            "message": f"工程中仍有 {evo_info['placeholder_count']} 个占位符灯具原型未完成替换",
        })

    if expected_lamp_plan is not None and expected_specs:
        actuals: List[Dict[str, Any]] = []
        for idx, proto in enumerate(evo_info.get("prototypes") or []):
            if not isinstance(proto, dict):
                continue
            names = {
                key: str(proto.get(key) or "").strip()
                for key in ("article_name", "display_name", "source_key")
                if str(proto.get(key) or "").strip()
            }
            primary = names.get("article_name") or names.get("display_name") or names.get("source_key") or ""
            raw_file = proto.get("file_name") or ""
            file_name = normalized_file(raw_file)
            try:
                element_count = int(proto.get("element_count"))
            except (TypeError, ValueError):
                element_count = 0
            actuals.append({
                "index": idx,
                "model": primary,
                "names": names,
                "file_name": file_name,
                "element_count": element_count,
                "consumed": False,
            })

        def _take(predicate) -> Optional[Dict[str, Any]]:
            for item in actuals:
                if not item["consumed"] and predicate(item):
                    item["consumed"] = True
                    return item
            return None

        for (model, file_name), spec in expected_specs.items():
            expected_n = int(spec["count"])
            same_model_file = [
                item for item in actuals
                if not item["consumed"] and item["model"] == model and item["file_name"] == file_name
            ]
            exact = [
                item for item in same_model_file
                if (item["names"].get("article_name") or item["names"].get("display_name")) == model
            ]
            if exact:
                chosen = exact[0]
                chosen["consumed"] = True
                for duplicate in exact[1:]:
                    duplicate["consumed"] = True
                    mismatches.append({
                        "code": "evo_duplicate_prototype",
                        "expected_model": model,
                        "expected_file_name": file_name,
                        "prototype_index": duplicate["index"],
                        "message": f".evo 中同一型号/配光文件出现重复原型：{model} / {file_name}",
                    })
                if chosen["element_count"] != expected_n:
                    mismatches.append({
                        "code": "evo_prototype_count_mismatch",
                        "expected_model": model,
                        "expected_file_name": file_name,
                        "expected_count": expected_n,
                        "actual_count": chosen["element_count"],
                        "message": (
                            f"原型 {model} 数量不一致：方案 {expected_n} 盏，"
                            f".evo 实际 {chosen['element_count']} 盏"
                        ),
                    })
                continue

            same_model = _take(lambda item, m=model: item["model"] == m)
            if same_model is not None:
                if same_model["file_name"] == file_name:
                    mismatches.append({
                        "code": "evo_prototype_name_mismatch",
                        "expected_model": model,
                        "expected_file_name": file_name,
                        "actual_names": same_model["names"],
                        "prototype_index": same_model["index"],
                        "message": f".evo 原型名称与 lamp_plan 不一致：{same_model['names']}",
                    })
                else:
                    mismatches.append({
                        "code": "evo_file_mismatch",
                        "expected_model": model,
                        "expected_file_name": file_name,
                        "actual_file_name": same_model["file_name"],
                        "prototype_index": same_model["index"],
                        "message": (
                            f"原型 {model} 配光文件不一致：期望 {file_name}，"
                            f".evo 实际 {same_model['file_name'] or '缺失'}"
                        ),
                    })
                if same_model["element_count"] != expected_n:
                    mismatches.append({
                        "code": "evo_prototype_count_mismatch",
                        "expected_model": model,
                        "expected_count": expected_n,
                        "actual_count": same_model["element_count"],
                        "message": (
                            f"原型 {model} 数量不一致：方案 {expected_n} 盏，"
                            f".evo 实际 {same_model['element_count']} 盏"
                        ),
                    })
                continue

            same_file = _take(lambda item, f=file_name: item["file_name"] == f)
            if same_file is not None:
                mismatches.append({
                    "code": "evo_model_mismatch",
                    "expected_model": model,
                    "actual_model": same_file["model"] or None,
                    "expected_file_name": file_name,
                    "prototype_index": same_file["index"],
                    "message": (
                        f".evo 原型型号不一致：期望 {model}，"
                        f"实际 {same_file['model'] or '缺失'}"
                    ),
                })
                if same_file["element_count"] != expected_n:
                    mismatches.append({
                        "code": "evo_prototype_count_mismatch",
                        "expected_model": model,
                        "expected_count": expected_n,
                        "actual_count": same_file["element_count"],
                        "message": (
                            f"原型 {model} 数量不一致：方案 {expected_n} 盏，"
                            f".evo 实际 {same_file['element_count']} 盏"
                        ),
                    })
                continue

            mismatches.append({
                "code": "evo_prototype_missing",
                "expected_model": model,
                "expected_file_name": file_name,
                "expected_count": expected_n,
                "message": f".evo 缺少原型：{model} / {file_name}",
            })

        for item in actuals:
            if item["consumed"]:
                continue
            mismatches.append({
                "code": "evo_prototype_extra",
                "actual_model": item["model"] or None,
                "actual_file_name": item["file_name"] or None,
                "actual_count": item["element_count"],
                "prototype_index": item["index"],
                "message": (
                    f".evo 多出 lamp_plan 未声明的原型："
                    f"{item['model'] or '缺失'} / {item['file_name'] or '缺失'}"
                ),
            })

    if not mismatches:
        summary = (
            f".evo 校验通过（{actual_count} 盏 / {evo_info.get('prototype_count')} 原型，"
            f"{evo_info.get('replacement_mode')}）"
        )
        if expected_lamp_plan is not None:
            summary += "；逐原型型号/数量/文件名一致，IES 字节未由容器验证"
        return {
            "ok": True,
            "code": "ok",
            "mismatches": [],
            "summary": summary,
            "actual_count": actual_count,
            "expected_count": expected_count,
            "ies_bytes_verified": False,
            "evidence": evidence,
        }

    primary_code = mismatches[0]["code"]
    return {
        "ok": False,
        "code": primary_code,
        "mismatches": mismatches,
        "summary": "；".join(m["message"] for m in mismatches),
        "actual_count": actual_count,
        "expected_count": expected_count,
        "ies_bytes_verified": False,
        "evidence": evidence,
    }
