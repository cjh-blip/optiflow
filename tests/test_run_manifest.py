"""运行清单：一次运行的身份、阶段、产物证据。

钉住四件：
1. 清单能原子落盘、读回，版本不符要报错而不是猜；
2. 输入指纹稳定，换输入/换确认必须变；
3. 产物登记带 bytes + sha256，key 不能穿越，也不能悄悄换文件；
4. 阶段只能向前，终态不能复活；重启认账只认别人的 pid。
"""
from __future__ import annotations

import json
import os

import pytest

from optiflow.run_manifest import (
    ManifestError,
    ManifestStore,
    RunManifest,
    RunStatus,
    WorkflowStage,
    fingerprint_of,
)


def _manifest(run_id: str = "run-x", *, pid: int | None = None) -> RunManifest:
    return RunManifest(
        run_id=run_id,
        project_id="p1",
        pid=pid,
        input={"kind": "dxf", "path": "C:/demo.dxf"},
        input_fingerprint=fingerprint_of({"kind": "dxf", "path": "C:/demo.dxf"}),
    )


# ---------------------------------------------------------------- 落盘与版本

def test_manifest_roundtrip(tmp_path) -> None:
    store = ManifestStore(tmp_path)
    original = _manifest(pid=os.getpid())
    store.save(original)

    loaded = store.load("run-x")
    assert loaded.run_id == "run-x"
    assert loaded.project_id == "p1"
    assert loaded.stage is WorkflowStage.QUEUED
    assert loaded.status is RunStatus.QUEUED
    assert loaded.input_fingerprint == original.input_fingerprint
    assert loaded.pid == os.getpid()


def test_schema_version_mismatch_is_refused(tmp_path) -> None:
    store = ManifestStore(tmp_path)
    path = store.path_of("run-old")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema_version": 0, "run_id": "run-old", "project_id": "p1",
        "input": {}, "input_fingerprint": "",
    }), encoding="utf-8")

    with pytest.raises(ManifestError) as err:
        store.load("run-old")
    assert err.value.code == "too_old"


def test_run_id_path_traversal_rejected(tmp_path) -> None:
    store = ManifestStore(tmp_path)
    for bad in ("../evil", "a/b", "a\\b", "c:", ""):
        with pytest.raises(ValueError):
            store.path_of(bad)


# ---------------------------------------------------------------- 指纹

def test_fingerprint_stable_and_order_insensitive() -> None:
    a = fingerprint_of({"b": 2, "a": 1})
    b = fingerprint_of({"a": 1, "b": 2})
    assert a == b
    assert a != fingerprint_of({"a": 1, "b": 3})


def test_confirmation_fingerprint_uses_its_own_namespace() -> None:
    value = {"rooms": {"r1": True}}
    assert fingerprint_of(value) != fingerprint_of(value, namespace="confirmations")


# ---------------------------------------------------------------- 阶段与产物

def test_stage_moves_forward_only_and_delivered_is_done() -> None:
    manifest = _manifest()
    manifest.mark_running()
    manifest.advance(WorkflowStage.PARSED)
    manifest.advance(WorkflowStage.CONFIRMED)

    with pytest.raises(ValueError, match="只能向前"):
        manifest.advance(WorkflowStage.PARSED)

    manifest.advance(WorkflowStage.DELIVERED)
    assert manifest.stage is WorkflowStage.DELIVERED
    assert manifest.status is RunStatus.DONE
    # 终态不能复活
    with pytest.raises(ValueError, match="终态"):
        manifest.advance(WorkflowStage.REAL_RESULTS)


def test_artifact_registration_records_size_and_hash(tmp_path) -> None:
    store = ManifestStore(tmp_path)
    manifest = _manifest()
    store.save(manifest)

    data = b'{"rooms": 1}'
    path = store.write_artifact("run-x", "ir", data)
    ref = manifest.add_artifact("ir", path, source="input", step="parse")

    assert ref.bytes == len(data)
    assert ref.sha256
    assert ref.path == str(path.resolve())
    # 同 key 同内容重复登记是幂等的
    again = manifest.add_artifact("ir", path, source="input", step="parse")
    assert again.sha256 == ref.sha256
    # 同 key 换文件必须显式 replace
    other = store.write_artifact("run-x", "ir2", b"x")
    with pytest.raises(ValueError, match="已登记"):
        manifest.add_artifact("ir", other)


def test_artifact_key_rejects_extension_and_traversal(tmp_path) -> None:
    store = ManifestStore(tmp_path)
    with pytest.raises(ValueError, match="扩展名"):
        store.write_artifact("run-x", "ir.json", b"{}")
    with pytest.raises(ValueError):
        store.write_artifact("run-x", "../evil", b"{}")


# ---------------------------------------------------------------- 重启认账

def test_reap_marks_other_pid_interrupted(tmp_path) -> None:
    store = ManifestStore(tmp_path)
    running = _manifest("run-running", pid=999_999)
    running.mark_running()
    running.advance(WorkflowStage.PARSED)
    store.save(running)

    touched = store.reap_interrupted(pid=os.getpid())
    assert touched == ["run-running"]
    loaded = store.load("run-running")
    assert loaded.status is RunStatus.INTERRUPTED
    assert "中断" in (loaded.error or "")


def test_reap_skips_own_pid_and_terminal(tmp_path) -> None:
    store = ManifestStore(tmp_path)
    mine = _manifest("run-mine", pid=os.getpid())
    mine.mark_running()
    store.save(mine)

    done = _manifest("run-done", pid=999_999)
    done.mark_running()
    done.advance(WorkflowStage.DELIVERED)
    store.save(done)

    assert store.reap_interrupted(pid=os.getpid()) == []
    assert store.load("run-mine").status is RunStatus.RUNNING
    assert store.load("run-done").status is RunStatus.DONE
