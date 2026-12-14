# -*- coding: utf-8 -*-
"""M5 · 跨项目经验账本（``BASE/memory/lessons_ledger.json``，纯 JSON 确定性标签匹配）。

设计纪律：
- 仅写运行数据根 ``BASE/memory/lessons_ledger.json``，绝不写入仓库目录，也绝不进入打包产物。
- 经验仅作带来源日期的软性提示（``advisory_only=True, hard_filter=False``），支持置顶/忽略/删除，
  绝不静默硬过滤候选方案。
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

VALID_CATEGORIES = (
    "lamp_performance_note",
    "user_preference",
    "rejection_feedback",
)

_TAG_KEYS = ("room_type", "lamp_model", "ies_sha256", "ceiling_type")


def ledger_path(base_dir: str | Path) -> Path:
    return Path(base_dir) / "memory" / "lessons_ledger.json"


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _norm_tags(raw: Optional[Dict[str, Any]]) -> Dict[str, str]:
    src = raw if isinstance(raw, dict) else {}
    return {k: str(src.get(k) or "").strip() for k in _TAG_KEYS}


def load_ledger(base_dir: str | Path) -> Dict[str, Any]:
    p = ledger_path(base_dir)
    if not p.is_file():
        return {"schema_version": "1.0", "entries": []}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema_version": "1.0", "entries": []}
    if not isinstance(data, dict):
        return {"schema_version": "1.0", "entries": []}
    entries = [e for e in (data.get("entries") or []) if isinstance(e, dict)]
    return {"schema_version": str(data.get("schema_version") or "1.0"), "entries": entries}


def save_ledger(base_dir: str | Path, data: Dict[str, Any]) -> Path:
    p = ledger_path(base_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    payload = {
        "schema_version": str(data.get("schema_version") or "1.0"),
        "updated_at": _now_iso(),
        "entries": list(data.get("entries") or []),
    }
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    return p


def add_lesson(
    base_dir: str | Path,
    *,
    category: str,
    title: str,
    content: str,
    tags: Optional[Dict[str, Any]] = None,
    source_run_id: str = "",
    pinned: bool = False,
) -> Dict[str, Any]:
    cat = str(category or "").strip()
    if cat not in VALID_CATEGORIES:
        raise ValueError(f"不支持的经验类别 {cat!r}，可选：{VALID_CATEGORIES}")
    t_str = str(title or "").strip()
    c_str = str(content or "").strip()
    if not t_str or not c_str:
        raise ValueError("title 与 content 均不能为空")

    now = _now_iso()
    entry: Dict[str, Any] = {
        "id": f"lesson-{uuid.uuid4().hex[:8]}",
        "category": cat,
        "title": t_str,
        "content": c_str,
        "tags": _norm_tags(tags),
        "source_run_id": str(source_run_id or "").strip(),
        "created_at": now,
        "updated_at": now,
        "pinned": bool(pinned),
        "ignored": False,
        "advisory_only": True,
    }
    ledger = load_ledger(base_dir)
    ledger["entries"].append(entry)
    path = save_ledger(base_dir, ledger)
    return {
        "ok": True,
        "entry": entry,
        "ledger_path": str(path),
        "advisory_only": True,
        "hard_filter": False,
    }


def update_lesson(
    base_dir: str | Path,
    lesson_id: str,
    *,
    pinned: Optional[bool] = None,
    ignored: Optional[bool] = None,
    title: Optional[str] = None,
    content: Optional[str] = None,
    tags: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    lid = str(lesson_id or "").strip()
    ledger = load_ledger(base_dir)
    for idx, item in enumerate(ledger["entries"]):
        if str(item.get("id") or "") != lid:
            continue
        updated = dict(item)
        if pinned is not None:
            updated["pinned"] = bool(pinned)
        if ignored is not None:
            updated["ignored"] = bool(ignored)
        if title is not None and str(title).strip():
            updated["title"] = str(title).strip()
        if content is not None and str(content).strip():
            updated["content"] = str(content).strip()
        if tags is not None:
            updated["tags"] = _norm_tags(tags)
        updated["updated_at"] = _now_iso()
        updated["advisory_only"] = True
        ledger["entries"][idx] = updated
        path = save_ledger(base_dir, ledger)
        return {
            "ok": True,
            "entry": updated,
            "ledger_path": str(path),
            "advisory_only": True,
            "hard_filter": False,
        }
    raise KeyError(f"未找到经验条目 {lid}")


def delete_lesson(base_dir: str | Path, lesson_id: str) -> Dict[str, Any]:
    lid = str(lesson_id or "").strip()
    ledger = load_ledger(base_dir)
    before = len(ledger["entries"])
    kept = [e for e in ledger["entries"] if str(e.get("id") or "") != lid]
    if len(kept) == before:
        raise KeyError(f"未找到经验条目 {lid}")
    ledger["entries"] = kept
    path = save_ledger(base_dir, ledger)
    return {
        "ok": True,
        "deleted_id": lid,
        "remaining": len(kept),
        "ledger_path": str(path),
    }


def query_lessons(
    base_dir: str | Path,
    *,
    room_type: str = "",
    lamp_model: str = "",
    ies_sha256: str = "",
    ceiling_type: str = "",
    category: str = "",
    include_ignored: bool = False,
) -> Dict[str, Any]:
    ledger = load_ledger(base_dir)
    q_tags = {
        "room_type": str(room_type or "").strip().lower(),
        "lamp_model": str(lamp_model or "").strip().lower(),
        "ies_sha256": str(ies_sha256 or "").strip().lower(),
        "ceiling_type": str(ceiling_type or "").strip().lower(),
    }
    q_cat = str(category or "").strip()
    has_tag_query = any(q_tags.values())

    hits: List[Dict[str, Any]] = []
    for raw in ledger["entries"]:
        if not include_ignored and raw.get("ignored"):
            continue
        if q_cat and str(raw.get("category") or "") != q_cat:
            continue

        etags = _norm_tags(raw.get("tags"))
        score = 0
        reasons: List[str] = []
        if has_tag_query:
            for k, qv in q_tags.items():
                if not qv:
                    continue
                ev = etags.get(k, "").lower()
                if not ev:
                    continue
                if k == "ies_sha256":
                    if ev.startswith(qv[:8]) or qv.startswith(ev[:8]):
                        score += 3
                        reasons.append(f"{k}={etags[k][:8]}")
                elif qv in ev or ev in qv:
                    score += 2
                    reasons.append(f"{k}={etags[k]}")
            is_global_pref = all(not etags.get(k) for k in _TAG_KEYS)
            if score == 0 and not is_global_pref:
                continue

        source_tag = f"来自历史 {raw['source_run_id']}" if raw.get("source_run_id") else "本地经验账本"
        hits.append({
            **raw,
            "advisory_only": True,
            "match_score": score,
            "match_reasons": reasons,
            "source_badge": f"{source_tag} · {str(raw.get('created_at') or '')[:10]}",
        })

    hits.sort(
        key=lambda e: (
            1 if e.get("pinned") else 0,
            int(e.get("match_score") or 0),
            str(e.get("updated_at") or ""),
        ),
        reverse=True,
    )
    return {
        "ok": True,
        "advisory_only": True,
        "hard_filter": False,
        "count": len(hits),
        "entries": hits,
        "ledger_path": str(ledger_path(base_dir)),
    }


__all__ = [
    "VALID_CATEGORIES",
    "add_lesson",
    "delete_lesson",
    "ledger_path",
    "load_ledger",
    "query_lessons",
    "save_ledger",
    "update_lesson",
]
