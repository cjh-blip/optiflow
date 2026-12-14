# -*- coding: utf-8 -*-
"""v1.5.0 单元测试：M5 跨项目经验账本增删改查、标签匹配与软提示约束。"""
from __future__ import annotations

from pathlib import Path

from optiflow import lessons_memory as lm


def test_lessons_crud_tag_matching_and_soft_advisory(tmp_path: Path) -> None:
    # 1) Create
    r1 = lm.add_lesson(
        tmp_path,
        category="lamp_performance_note",
        title="OPPLE-35W 实测互反射偏高",
        content="在 208 会议室实测比直射预估高 ~15%，建议保留 15% 余量。",
        tags={"room_type": "视频会议室", "lamp_model": "OPPLE-35W", "ies_sha256": "deadbeef12345678"},
        source_run_id="run-001",
    )
    assert r1["ok"] is True and r1["advisory_only"] is True and r1["hard_filter"] is False
    lid1 = r1["entry"]["id"]

    r2 = lm.add_lesson(
        tmp_path,
        category="user_preference",
        title="通用办公优先低 UGR 线型灯",
        content="会议室与办公区优先控制 UGR <= 19。",
        tags={},
        source_run_id="run-002",
        pinned=True,
    )
    lid2 = r2["entry"]["id"]

    r3 = lm.add_lesson(
        tmp_path,
        category="rejection_feedback",
        title="展厅高功耗射灯被否决",
        content="LPD 超 11 W/m2 触发 Gate 2 否决。",
        tags={"room_type": "展厅", "lamp_model": "SPOT-80W"},
        source_run_id="run-003",
    )
    lid3 = r3["entry"]["id"]

    # 写盘位置严格落在 BASE/memory/lessons_ledger.json
    assert Path(r1["ledger_path"]) == tmp_path / "memory" / "lessons_ledger.json"
    assert Path(r1["ledger_path"]).is_file()

    # 2) Query with deterministic tag matching (pinned + tag match, non-matching excluded unless global pref)
    q_meet = lm.query_lessons(tmp_path, room_type="视频会议室", ies_sha256="deadbeef")
    assert q_meet["advisory_only"] is True and q_meet["hard_filter"] is False
    ids = [e["id"] for e in q_meet["entries"]]
    assert lid2 in ids and lid1 in ids and lid3 not in ids
    assert ids[0] == lid2  # pinned entry first

    # 3) Update (ignore / unpin)
    upd = lm.update_lesson(tmp_path, lid1, ignored=True)
    assert upd["entry"]["ignored"] is True
    q_after_ign = lm.query_lessons(tmp_path, room_type="视频会议室")
    assert all(e["id"] != lid1 for e in q_after_ign["entries"])
    q_incl = lm.query_lessons(tmp_path, room_type="视频会议室", include_ignored=True)
    assert any(e["id"] == lid1 for e in q_incl["entries"])

    # 4) Delete
    dres = lm.delete_lesson(tmp_path, lid3)
    assert dres["ok"] is True and dres["remaining"] == 2
