"""Task 3.2：ManifestStore.reap_interrupted() 遵守 .server.lock 防双实例互杀测试。"""
from __future__ import annotations

import json
import os
from pathlib import Path

from optiflow.run_manifest import ManifestStore, RunManifest, RunStatus, SERVER_LOCK_NAME


def _seed_running_manifest(store: ManifestStore, run_id: str, *, pid: int) -> str:
    manifest = RunManifest(
        run_id=run_id,
        project_id="proj-lock",
        pid=pid,
        started_at=100.0,
        input={"kind": "dxf", "path": "C:/demo.dxf"},
    )
    manifest.mark_running()
    store.save(manifest)
    return manifest.run_id


def test_reap_skipped_when_live_server_lock_held_by_other_pid(tmp_path: Path) -> None:
    store = ManifestStore(tmp_path)
    alive_pid = os.getpid()
    rid = _seed_running_manifest(store, "run-lock-1", pid=alive_pid)

    lock_file = store.root / SERVER_LOCK_NAME
    lock_file.write_text(
        json.dumps({"pid": alive_pid, "active": True, "port": 8790}),
        encoding="utf-8",
    )

    # 另一个“后启动”的服务进程调用 reap_interrupted（其 pid != alive_pid）→ 必须放过
    touched = store.reap_interrupted(pid=alive_pid + 99999)
    assert touched == []
    assert store.load(rid).status is RunStatus.RUNNING


def test_reap_proceeds_when_lock_released_or_stale_or_absent(tmp_path: Path) -> None:
    store = ManifestStore(tmp_path)
    rid = _seed_running_manifest(store, "run-lock-released", pid=999_991)

    lock_file = store.root / SERVER_LOCK_NAME
    # 1) 已显式释放（active=False）→ 正常认账
    lock_file.write_text(
        json.dumps({"pid": os.getpid(), "active": False}),
        encoding="utf-8",
    )
    assert store.reap_interrupted(pid=999_992) == [rid]
    assert store.load(rid).status is RunStatus.INTERRUPTED

    # 2) 不可能存活的高位死 PID 残留锁 → 自动视为过期锁并正常认账
    rid2 = _seed_running_manifest(store, "run-lock-stale", pid=999_993)
    lock_file.write_text(
        json.dumps({"pid": 999_999_991, "active": True}),
        encoding="utf-8",
    )
    assert store.reap_interrupted(pid=999_994) == [rid2]
    assert store.load(rid2).status is RunStatus.INTERRUPTED

    # 3) 完全没有锁文件时保持原行为不变
    store_nolock = ManifestStore(tmp_path / "nolock")
    rid3 = _seed_running_manifest(store_nolock, "run-lock-none", pid=999_995)
    assert store_nolock.reap_interrupted(pid=999_996) == [rid3]
