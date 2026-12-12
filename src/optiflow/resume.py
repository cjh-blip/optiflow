"""A2 基于产物硬证据的五步断点续跑与幂等恢复引擎。

与旧切片式 `group.py`（`SkipToStart`）不同：每一步能否跳过**只看磁盘产物与 `.evo` STEP
容器硬证据**，绝不轻信内存标志。一旦某一步 `k` 需要重做，下游所有步骤 `j > k` 级联失效并按序
重跑；`replace_from_plan` / `calc_objects` 的半成品恢复严格走清零起点或 `room_lamps_ready.evo`
快照回退，杜绝 56 盏叠灯或计算点重复叠加。
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union

from .adapters.dialux.evo_container import inspect_evo_container
from .fsutil import sha256_file
from .run_manifest import RunManifest, RunStatus

RESUME_STEPS: Tuple[str, ...] = (
    "parse_inputs",
    "import_stf",
    "replace_from_plan",
    "calc_objects",
    "calculate_report",
)

LAMPS_READY_SNAPSHOT = "room_lamps_ready.evo"

PdfGate = Callable[[Path], Tuple[bool, str]]


def default_pdf_gate(pdf_path: Path) -> Tuple[bool, str]:
    """默认 PDF 完整性闸：存在且 >= 2 页 & >= 200 字（缺少 PDF 库时诚实退化为头校验）。"""
    path = Path(pdf_path)
    if not path.is_file():
        return False, f"缺少 {path.name}"
    size = path.stat().st_size
    if size < 100:
        return False, f"{path.name} 过小（{size} 字节）"

    try:
        import fitz  # type: ignore

        try:
            doc = fitz.open(str(path))
            try:
                pages = len(doc)
                chars = sum(len(page.get_text("text") or "") for page in doc)
            finally:
                doc.close()
        except Exception as exc:  # noqa: BLE001
            return False, f"{path.name} PDF 解析失败：{exc}"
        if pages < 2 or chars < 200:
            return False, f"{path.name} 仅 {pages} 页 / {chars} 字（需 >=2 页且 >=200 字）"
        return True, f"{pages} 页 / {chars} 字"
    except ImportError:
        pass

    try:
        from pypdf import PdfReader  # type: ignore

        try:
            reader = PdfReader(str(path))
            pages = len(reader.pages)
            chars = sum(len((p.extract_text() or "")) for p in reader.pages)
        except Exception as exc:  # noqa: BLE001
            return False, f"{path.name} PDF 解析失败：{exc}"
        if pages < 2 or chars < 200:
            return False, f"{path.name} 仅 {pages} 页 / {chars} 字（需 >=2 页且 >=200 字）"
        return True, f"{pages} 页 / {chars} 字"
    except ImportError:
        pass

    head = path.read_bytes()[:16]
    if not head.startswith(b"%PDF-"):
        return False, f"{path.name} 不是有效 PDF 文件头"
    return True, f"仅核对 PDF 文件头与大小（{size} 字节，本环境未装 pypdf/fitz）"


def _as_manifest_dict(manifest: Union[RunManifest, Dict[str, Any]]) -> Dict[str, Any]:
    if isinstance(manifest, RunManifest):
        return manifest.to_dict()
    return dict(manifest)


def _read_json_opt(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _expected_lamp_counts(
    manifest_dict: Dict[str, Any], art_dir: Path
) -> Tuple[Optional[int], Optional[int]]:
    """从 lamp_plan.json 或 manifest.selection 推导期望总灯数与原型数。"""
    lamp_plan = _read_json_opt(art_dir / "lamp_plan.json")
    if lamp_plan:
        groups = [g for g in (lamp_plan.get("groups") or []) if isinstance(g, dict)]
        total = lamp_plan.get("total_count")
        if total is None and groups:
            total = sum(int(g.get("count") or 0) for g in groups)
        models = {
            str(g.get("model") or g.get("sku") or "").strip()
            for g in groups
            if str(g.get("model") or g.get("sku") or "").strip()
        }
        proto_count = len(models) if models else (len(groups) or None)
        if total is not None:
            return int(total), proto_count

    sel = manifest_dict.get("selection") or {}
    if isinstance(sel, dict) and sel:
        items = [i for i in (sel.get("items") or []) if isinstance(i, dict)]
        total = sel.get("total_count")
        if total is None and items:
            total = sum(int(i.get("count") or 0) for i in items)
        skus = {str(i.get("sku") or i.get("name") or "").strip() for i in items}
        skus.discard("")
        proto_count = len(skus) if skus else (len(items) or None)
        if total is not None:
            return int(total), proto_count

    return None, None


def _expected_calc_names(art_dir: Path) -> Tuple[bool, Set[str], Set[str]]:
    eval_plan = _read_json_opt(art_dir / "eval_plan.json")
    if not eval_plan:
        return False, set(), set()
    surfaces = {
        str(s.get("name") or s.get("id") or "").strip()
        for s in (eval_plan.get("surfaces") or [])
        if isinstance(s, dict)
    }
    points = {
        str(p.get("name") or p.get("id") or "").strip()
        for p in (eval_plan.get("points") or [])
        if isinstance(p, dict)
    }
    surfaces.discard("")
    points.discard("")
    return True, surfaces, points


def _step_3_passes(
    evo_info: Dict[str, Any],
    expected_total: Optional[int],
    expected_protos: Optional[int],
) -> Tuple[bool, str]:
    if not evo_info.get("ok"):
        return False, str(evo_info.get("error") or "room.evo 无法读取")
    lum_cnt = int(evo_info.get("luminaire_count") or 0)
    proto_cnt = int(evo_info.get("prototype_count") or 0)
    ph_cnt = int(evo_info.get("placeholder_count") or 0)
    mode = str(evo_info.get("replacement_mode") or "unknown")

    if expected_total is not None and expected_total > 0:
        if lum_cnt != expected_total:
            return False, f"灯数不符：期望 {expected_total}，.evo 实际 {lum_cnt}"
    elif lum_cnt <= 0:
        return False, ".evo 内灯具数为 0"

    if ph_cnt > 0 or mode in ("placeholder_only", "partial_placeholder", "empty", "unknown"):
        return False, f"存在占位符原型或未完成换型（mode={mode}, placeholder={ph_cnt}）"

    if expected_protos is not None and expected_protos > 0 and proto_cnt != expected_protos:
        return False, f"原型数不符：期望 {expected_protos}，.evo 实际 {proto_cnt}"

    return True, f"实算灯数 {lum_cnt} / 原型 {proto_cnt} / 无占位符"


def inspect_resume_state(
    manifest: Union[RunManifest, Dict[str, Any]],
    artifact_dir: str | Path,
    *,
    pdf_gate: Optional[PdfGate] = None,
) -> Dict[str, Any]:
    """只读核查磁盘产物与 .evo 容器，生成五步断点续跑决策计划。"""
    md = _as_manifest_dict(manifest)
    art_dir = Path(artifact_dir)
    gate = pdf_gate or default_pdf_gate

    expected_total, expected_protos = _expected_lamp_counts(md, art_dir)
    has_eval_plan, exp_surfaces, exp_points = _expected_calc_names(art_dir)

    artifacts_by_key = {
        str(a.get("key") or ""): a
        for a in (md.get("artifacts") or [])
        if isinstance(a, dict)
    }

    # ── Step 1: parse_inputs ──
    ir_file = art_dir / "ir.json"
    stf_file = art_dir / "room.stf"
    trace_file = art_dir / "stf_luminaires.json"
    s1_missing = [f.name for f in (ir_file, stf_file, trace_file) if not f.is_file()]
    s1_hash_mismatch: List[str] = []
    if not s1_missing:
        for key, disk_file in (("ir", ir_file), ("stf", stf_file)):
            reg = artifacts_by_key.get(key)
            if reg and reg.get("sha256"):
                if sha256_file(disk_file) != reg["sha256"]:
                    s1_hash_mismatch.append(f"{disk_file.name} sha256 与 manifest 不一致")
    if s1_missing:
        step1 = ("run", "rerun_offline", f"缺少输入产物：{', '.join(s1_missing)}")
    elif s1_hash_mismatch:
        step1 = ("run", "rerun_offline", "；".join(s1_hash_mismatch))
    else:
        step1 = ("skip", "none", "ir.json / room.stf / stf_luminaires.json 存在且校验一致")

    # ── 容器快检（供 Step 2–5 共用）──
    evo_file = art_dir / "room.evo"
    evo_info: Dict[str, Any] = (
        inspect_evo_container(evo_file) if evo_file.is_file() else {"ok": False, "error": "缺少 room.evo"}
    )
    snap_file = art_dir / LAMPS_READY_SNAPSHOT
    snap_info: Optional[Dict[str, Any]] = (
        inspect_evo_container(snap_file) if snap_file.is_file() else None
    )
    has_lamps_snapshot = bool(
        snap_info and _step_3_passes(snap_info, expected_total, expected_protos)[0]
    )

    # ── Step 2: import_stf ──
    if not evo_file.is_file():
        step2 = ("run", "reimport_clean_stf", "缺少 room.evo")
    elif not evo_info.get("ok"):
        step2 = ("run", "reimport_clean_stf", str(evo_info.get("error") or "room.evo 损坏"))
    elif not stf_file.is_file():
        step2 = ("run", "reimport_clean_stf", "缺少上游 room.stf，无法核验同源")
    else:
        stf_sha = sha256_file(stf_file)
        embedded_shas = {e.get("sha256") for e in (evo_info.get("stf_entries") or [])}
        if stf_sha in embedded_shas:
            step2 = ("skip", "none", f"room.evo 内嵌 STF sha256={stf_sha[:12]}… 与 room.stf 一致")
        else:
            step2 = ("run", "reimport_clean_stf", "room.evo 内嵌 STF 与 room.stf 不一致，需重新洁净导入")

    # ── Step 3: replace_from_plan ──
    if not evo_file.is_file() or not evo_info.get("ok"):
        step3 = ("run", "reimport_and_batch_replace", "缺少有效 room.evo，需回到 STF 起点整批换型")
    else:
        ok3, msg3 = _step_3_passes(evo_info, expected_total, expected_protos)
        if ok3:
            step3 = ("skip", "none", msg3)
        else:
            step3 = ("run", "reimport_and_batch_replace", msg3)

    # ── Step 4: calc_objects ──
    if not has_eval_plan or (not exp_surfaces and not exp_points):
        step4 = ("skip", "none", "无需放置计算对象（无非空 eval_plan.json）")
    else:
        got_surfaces = {str(s).strip() for s in (evo_info.get("calc_surfaces") or []) if str(s).strip()}
        got_points = {str(p).strip() for p in (evo_info.get("calc_points") or []) if str(p).strip()}
        if evo_info.get("ok") and got_surfaces == exp_surfaces and got_points == exp_points:
            step4 = (
                "skip",
                "none",
                f"计算面 {len(got_surfaces)} / 计算点 {len(got_points)} 与 eval_plan.json 完全一致",
            )
        else:
            rec4 = (
                "restore_snapshot_and_place_calc"
                if has_lamps_snapshot
                else "reimport_replace_and_place_calc"
            )
            step4 = (
                "run",
                rec4,
                (
                    f"计算对象不一致（期望面 {len(exp_surfaces)}/点 {len(exp_points)}，"
                    f"实有面 {len(got_surfaces)}/点 {len(got_points)}）"
                ),
            )

    # ── Step 5: calculate_report ──
    results_info = evo_info.get("results") or {}
    rsl_ts = results_info.get("latest_zip_mtime")
    saved_at = (md.get("details") or {}).get("calc_objects_saved_at")
    pdf_file = art_dir / "report.pdf"
    if not evo_info.get("ok") or not results_info.get("has_results"):
        step5 = ("run", "recalculate_and_export", ".evo 内缺少 .rsl 仿真结果")
    elif saved_at is not None and rsl_ts is not None and float(rsl_ts) < float(saved_at) - 2.0:
        step5 = ("run", "recalculate_and_export", ".evo 内 .rsl 时间早于计算对象保存时间，需重算")
    else:
        pdf_ok, pdf_msg = gate(pdf_file)
        if pdf_ok:
            step5 = ("skip", "none", f".evo 含最新结果且 report.pdf 通过闸门（{pdf_msg}）")
        else:
            step5 = ("run", "recalculate_and_export", f"report.pdf 未过闸门：{pdf_msg}")

    raw_steps = (
        ("parse_inputs", step1),
        ("import_stf", step2),
        ("replace_from_plan", step3),
        ("calc_objects", step4),
        ("calculate_report", step5),
    )

    # 单调级联约束：一旦前面步骤需重跑，下游所有步骤一律标为 run（禁止跳步复用脏容器）
    steps_out: List[Dict[str, Any]] = []
    first_run_seen = False
    for step_id, (raw_status, recovery, evidence) in raw_steps:
        if first_run_seen and raw_status == "skip":
            cascaded = True
            status_final = "run"
            if step_id == "calc_objects" and (not has_eval_plan or (not exp_surfaces and not exp_points)):
                rec_final = "none"
            elif step_id == "import_stf":
                rec_final = "reimport_clean_stf"
            elif step_id == "replace_from_plan":
                rec_final = "reimport_and_batch_replace"
            elif step_id == "calc_objects":
                rec_final = "reimport_replace_and_place_calc"
            else:
                rec_final = "recalculate_and_export"
            ev_final = f"上游步骤需重跑，级联失效（原判据：{evidence}）"
        else:
            cascaded = False
            status_final = raw_status
            rec_final = recovery
            ev_final = evidence
            if raw_status == "run":
                first_run_seen = True
        steps_out.append({
            "id": step_id,
            "status": status_final,
            "recovery": rec_final,
            "evidence": ev_final,
            "cascaded": cascaded,
        })

    skipped_steps = [s["id"] for s in steps_out if s["status"] == "skip"]
    pending_steps = [s["id"] for s in steps_out if s["status"] == "run"]
    status_str = str(md.get("status") or "")
    can_resume = status_str in (RunStatus.INTERRUPTED.value, RunStatus.READY.value)

    return {
        "can_resume": can_resume,
        "run_id": md.get("run_id"),
        "status": status_str,
        "stage": md.get("stage"),
        "steps": steps_out,
        "skipped_steps": skipped_steps,
        "pending_steps": pending_steps,
        "next_step": pending_steps[0] if pending_steps else None,
        "has_lamps_snapshot": has_lamps_snapshot,
        "evo_summary": {
            "ok": evo_info.get("ok"),
            "luminaire_count": evo_info.get("luminaire_count"),
            "prototype_count": evo_info.get("prototype_count"),
            "placeholder_count": evo_info.get("placeholder_count"),
            "replacement_mode": evo_info.get("replacement_mode"),
            "has_results": results_info.get("has_results", False),
        },
    }


def _sync_artifact_hash(manifest: RunManifest, key: str, path: Path, *, source: str, step: str) -> None:
    if path.is_file():
        manifest.add_artifact(key, path, source=source, step=step, replace=True)


def execute_resume(
    workflow: Any,
    run_id: str,
    executor: Callable[[str, Dict[str, Any]], Optional[Dict[str, Any]]],
    *,
    dry_run: bool = False,
    allow_failed: bool = False,
    pdf_gate: Optional[PdfGate] = None,
) -> Dict[str, Any]:
    """按五步硬证据计划执行断点续跑。"""
    manifest = workflow.get(run_id)
    art_dir = workflow.store.artifact_dir(run_id)
    art_dir.mkdir(parents=True, exist_ok=True)
    plan = inspect_resume_state(manifest, art_dir, pdf_gate=pdf_gate)

    if dry_run:
        return {
            "ok": True,
            "run_id": run_id,
            "dry_run": True,
            **plan,
        }

    workflow.reopen_for_resume(run_id, allow_failed=allow_failed)

    def record_skips(m: RunManifest) -> None:
        for st in plan["steps"]:
            if st["status"] == "skip":
                m.record_receipt(
                    f"resume.skip.{st['id']}",
                    True,
                    detail=st["evidence"],
                    raw={"step": st["id"], "skipped": True},
                )

    workflow._mutate(run_id, record_skips)

    executed_steps: List[str] = []
    for st in plan["steps"]:
        if st["status"] != "run":
            continue
        step_id = st["id"]

        if step_id == "calc_objects" and st["recovery"] == "restore_snapshot_and_place_calc":
            snap_file = art_dir / LAMPS_READY_SNAPSHOT
            evo_file = art_dir / "room.evo"
            if snap_file.is_file():
                shutil.copy2(snap_file, evo_file)
                workflow._mutate(
                    run_id,
                    lambda m: m.record_receipt(
                        "resume.restore_snapshot",
                        True,
                        detail=f"从 {LAMPS_READY_SNAPSHOT} 回退恢复干净换型起点后再放置计算对象",
                    ),
                )

        workflow.begin_activity(run_id, f"resume.{step_id}", run_id)
        try:
            ctx = {
                "run_id": run_id,
                "artifact_dir": art_dir,
                "step": st,
                "plan": plan,
                "manifest": workflow.status(run_id),
            }
            step_res = executor(step_id, ctx) or {}
        except Exception as exc:
            workflow.fail(run_id, f"续跑步骤 {step_id} 失败：{exc}")
            raise

        def after_step(m: RunManifest) -> None:
            if step_id == "parse_inputs":
                _sync_artifact_hash(m, "ir", art_dir / "ir.json", source="input", step="parse")
                _sync_artifact_hash(m, "stf", art_dir / "room.stf", source="input", step="inputs")
            elif step_id == "import_stf":
                _sync_artifact_hash(m, "dialux_project", art_dir / "room.evo", source="dialux_project", step="import_stf")
            elif step_id == "replace_from_plan":
                evo_file = art_dir / "room.evo"
                if evo_file.is_file():
                    shutil.copy2(evo_file, art_dir / LAMPS_READY_SNAPSHOT)
                    _sync_artifact_hash(m, "dialux_project", evo_file, source="dialux_project", step="replace_from_plan")
                    m.record_receipt(
                        "resume.snapshot_lamps_ready",
                        True,
                        detail=f"已备份干净换型快照 {LAMPS_READY_SNAPSHOT}",
                    )
            elif step_id == "calc_objects":
                evo_file = art_dir / "room.evo"
                m.details["calc_objects_saved_at"] = time.time()
                _sync_artifact_hash(m, "dialux_project", evo_file, source="dialux_project", step="calc_objects")
            elif step_id == "calculate_report":
                _sync_artifact_hash(m, "dialux_project", art_dir / "room.evo", source="dialux_project", step="calculate_report")
                _sync_artifact_hash(m, "dialux_report_pdf", art_dir / "report.pdf", source="dialux_report", step="calculate_report")

            detail = str(step_res.get("detail") or f"完成续跑步骤 {step_id}")
            m.record_receipt(
                f"resume.{step_id}",
                True,
                detail=detail,
                raw=dict(step_res) if isinstance(step_res, dict) else {},
            )

        workflow._mutate(run_id, after_step)
        workflow.end_activity(run_id, f"完成续跑步骤 {step_id}")
        executed_steps.append(step_id)

    final_manifest = workflow.get(run_id)
    post_check = inspect_resume_state(final_manifest, art_dir, pdf_gate=pdf_gate)
    return {
        "ok": True,
        "run_id": run_id,
        "dry_run": False,
        "executed_steps": executed_steps,
        "skipped_steps": plan["skipped_steps"],
        "plan": plan,
        "post_check": post_check,
        "manifest": final_manifest.to_dict(),
    }


__all__ = [
    "LAMPS_READY_SNAPSHOT",
    "RESUME_STEPS",
    "default_pdf_gate",
    "execute_resume",
    "inspect_resume_state",
]
