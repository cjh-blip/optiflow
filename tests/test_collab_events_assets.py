"""Tests for EventBus, RunAssetStore, and WorkflowService event integration."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from optiflow.event_bus import EventBus
from optiflow.fsutil import sha256_bytes
from optiflow.report_assembler import assemble_report
from optiflow.run_assets import RunAssetStore, save_viz_asset
from optiflow.run_manifest import QuantityMismatch
from optiflow.service import PlatformService, build_default_registry


def _parse_sse_frame(frame: bytes) -> dict:
    text = frame.decode("utf-8")
    if text.startswith(":"):
        return {"comment": text.strip()}
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if not line:
            continue
        k, _, v = line.partition(": ")
        fields[k] = v
    return {
        "id": fields.get("id"),
        "event": fields.get("event"),
        "data": json.loads(fields["data"]),
    }


def _read_jsonl(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


# ------------------------------------------------------------ RunAssetStore

def test_two_runs_same_keys_zero_collision_and_report_integration(tmp_path: Path) -> None:
    store = RunAssetStore(tmp_path)
    keys = ("isolux", "ugr", "c0", "overlay")

    entries_a: dict[str, dict] = {}
    entries_b: dict[str, dict] = {}
    for key in keys:
        svg_a = f'<svg data-run="A" data-kind="{key}"><text>运行A-{key}</text></svg>'
        svg_b = f'<svg data-run="B" data-kind="{key}"><text>运行B-{key}</text></svg>'
        entries_a[key] = save_viz_asset(
            store, "run-a", kind=key, svg_text=svg_a, label=f"A-{key}",
            metadata={"room": "R1"},
        )
        entries_b[key] = save_viz_asset(
            store, "run-b", kind=key, svg_text=svg_b, label=f"B-{key}",
            metadata={"room": "R2"},
        )

    for key in keys:
        assert entries_a[key]["path"] != entries_b[key]["path"]
        assert Path(entries_a[key]["path"]).is_file()
        assert Path(entries_b[key]["path"]).is_file()
        assert entries_a[key]["sha256"] != entries_b[key]["sha256"]
        assert entries_a[key]["sha256"] == sha256_bytes(Path(entries_a[key]["path"]).read_bytes())
        assert entries_b[key]["sha256"] == sha256_bytes(Path(entries_b[key]["path"]).read_bytes())

    # Reload via a brand new store instance
    reloaded = RunAssetStore(tmp_path)
    listed_a = reloaded.list_assets("run-a")
    assert {e["key"] for e in listed_a} == set(keys)
    assert len(reloaded.list_assets("run-a", kind="ugr")) == 1
    assert reloaded.get_asset("run-a", "missing") is None
    assert reloaded.get_asset("run-a", "isolux")["metadata"] == {"room": "R1"}
    assert reloaded.resolve_asset_path("run-b", "c0") == Path(entries_b["c0"]["path"])

    images = reloaded.images_dict_for_report("run-a")
    assert set(images.keys()) == set(keys)
    for key in keys:
        assert Path(images[key]).is_absolute()
        assert Path(images[key]).is_file()

    # Feed into report_assembler.assemble_report
    md = assemble_report(
        {"rooms": [{"area_m2": 20.0}]},
        render_images=list(images.values()),
    )
    for key in keys:
        assert images[key] in md


def test_run_asset_path_traversal_and_manifest_escape_rejected(tmp_path: Path) -> None:
    store = RunAssetStore(tmp_path)
    entry = store.write_asset("run-safe", "isolux", "<svg/>", label="ok")

    for bad_run_id in ("../escape", "a/b", "a\\b", "c:bad", "..", "", "."):
        with pytest.raises(ValueError):
            store.assets_dir(bad_run_id)
        with pytest.raises(ValueError):
            store.write_asset(bad_run_id, "isolux", "<svg/>")

    for bad_key in ("../secret", "a/b", "a\\b", "c:bad", "foo.svg", "..", "", "."):
        with pytest.raises(ValueError):
            store.write_asset("run-safe", bad_key, "<svg/>")
        with pytest.raises(KeyError):
            store.resolve_asset_path("run-safe", bad_key)

    with pytest.raises(KeyError):
        store.resolve_asset_path("run-safe", "nonexistent")

    # Missing file on disk
    Path(entry["path"]).unlink()
    with pytest.raises(KeyError):
        store.resolve_asset_path("run-safe", "isolux")

    # Tampered manifest attempting path escape
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    manifest_path = store.manifest_path("run-safe")
    doc = json.loads(manifest_path.read_text(encoding="utf-8"))
    doc["assets"]["evil"] = {
        "key": "evil",
        "filename": "../../../secret.txt",
        "path": str(outside),
    }
    manifest_path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(KeyError):
        store.resolve_asset_path("run-safe", "evil")
    assert "evil" not in store.images_dict_for_report("run-safe")


def test_save_viz_asset_default_key_and_bytes_write(tmp_path: Path) -> None:
    store = RunAssetStore(tmp_path)
    e1 = save_viz_asset(store, "run-1", kind="isolux", svg_text="<svg>1</svg>")
    assert e1["key"] == "isolux"
    assert e1["filename"] == "isolux.svg"
    assert e1["source_track"] == "estimated"

    raw = b"\x89PNG\r\n\x1a\n"
    e2 = store.write_asset("run-1", "thumb", raw, suffix="png", kind="image", source_track="dialux")
    assert e2["filename"] == "thumb.png"
    assert e2["bytes"] == len(raw)
    assert e2["sha256"] == sha256_bytes(raw)


# ------------------------------------------------------------ EventBus

def test_event_bus_persistence_monotonic_seq_and_filtering(tmp_path: Path) -> None:
    bus1 = EventBus(tmp_path)
    e1 = bus1.emit("workflow.created", {"msg": "开始"}, run_id="run-1")
    e2 = bus1.emit("system.note", {"msg": "全局"})
    e3 = bus1.emit("workflow.stage", {"to": "parsed"}, run_id="run-2")

    assert [e1["seq"], e2["seq"], e3["seq"]] == [1, 2, 3]
    assert set(e1.keys()) == {"seq", "ts", "type", "run_id", "payload"}
    assert e2["run_id"] is None

    # Restart simulation: new instance resumes seq monotonically
    bus2 = EventBus(tmp_path)
    e4 = bus2.emit("workflow.status", {"to": "ready"}, run_id="run-1")
    assert e4["seq"] == 4

    assert [e["seq"] for e in bus2.read_since(0)] == [1, 2, 3, 4]
    assert [e["seq"] for e in bus2.read_since(2)] == [3, 4]
    assert [e["seq"] for e in bus2.read_since(0, run_id="run-1")] == [1, 4]
    assert [e["seq"] for e in bus2.read_since(1, run_id="run-1")] == [4]
    assert [e["seq"] for e in bus2.read_since(0, run_id="run-2")] == [3]

    # Per-run mirror files contain only their run's events
    run1_lines = _read_jsonl(bus2.run_log_path("run-1"))
    assert [e["seq"] for e in run1_lines] == [1, 4]
    run2_lines = _read_jsonl(bus2.run_log_path("run-2"))
    assert [e["seq"] for e in run2_lines] == [3]

    # Reject unsafe run_id
    for bad_run_id in ("../x", "a/b", "a\\b", "c:d", ".."):
        with pytest.raises(ValueError):
            bus2.emit("test.bad", {}, run_id=bad_run_id)
        with pytest.raises(ValueError):
            bus2.read_since(0, run_id=bad_run_id)


def test_event_bus_format_sse_and_iter_sse(tmp_path: Path) -> None:
    bus = EventBus(tmp_path)
    e1 = bus.emit("workflow.created", {"title": "会议室照明"}, run_id="run-1")
    e2 = bus.emit("workflow.stage", {"to": "parsed"}, run_id="run-1")

    frame = EventBus.format_sse(e1)
    assert frame.startswith(b"id: 1\nevent: workflow.created\ndata: ")
    assert frame.endswith(b"\n\n")
    assert "会议室照明".encode("utf-8") in frame
    parsed = _parse_sse_frame(frame)
    assert parsed["id"] == "1"
    assert parsed["event"] == "workflow.created"
    assert parsed["data"]["payload"] == {"title": "会议室照明"}

    # once=True drains missed events and exits
    frames_once = list(bus.iter_sse(0, once=True))
    assert len(frames_once) == 2
    assert _parse_sse_frame(frames_once[1])["data"]["seq"] == e2["seq"]

    # max_events stops after yielding N events
    frames_max = list(bus.iter_sse(0, max_events=1, poll_interval=0.01))
    assert len(frames_max) == 1
    assert _parse_sse_frame(frames_max[0])["id"] == "1"

    # Live streaming with heartbeat and stop_event
    stop = threading.Event()
    received: list[bytes] = []

    def consumer() -> None:
        for chunk in bus.iter_sse(
            last_seq=2,
            run_id="run-1",
            poll_interval=0.02,
            heartbeat_s=0.05,
            stop_event=stop,
        ):
            received.append(chunk)
            if any(c.startswith(b"id: 3") for c in received):
                stop.set()

    t = threading.Thread(target=consumer)
    t.start()
    time.sleep(0.12)  # allow at least one heartbeat ping
    bus.emit("workflow.status", {"to": "ready"}, run_id="run-1")
    t.join(timeout=3.0)
    assert not t.is_alive()
    assert any(c == b": ping\n\n" for c in received)
    data_frames = [_parse_sse_frame(c) for c in received if not c.startswith(b":")]
    assert len(data_frames) == 1
    assert data_frames[0]["id"] == "3"
    assert data_frames[0]["event"] == "workflow.status"


# ------------------------------------------------------------ WorkflowService

def test_workflow_emits_lifecycle_events_global_and_per_run(tmp_path: Path) -> None:
    service = PlatformService(build_default_registry(tmp_path), state_root=tmp_path)
    wf = service.workflow
    assert isinstance(wf.events, EventBus)
    assert isinstance(wf.assets, RunAssetStore)

    manifest = wf.create_run("p1", {"kind": "dxf", "path": "room.dxf"})
    run_id = manifest.run_id

    wf.record_action(
        run_id,
        stage="parsed",
        receipt={"action": "parse", "ok": True, "detail": "1 room"},
    )
    wf.confirm(run_id, {"rooms": {"r1": True}})
    # Idempotent same-stage call emits no new stage/status/receipt events
    before_count = len(wf.events.read_since(0, run_id=run_id))
    wf.confirm(run_id, {"rooms": {"r1": True}})
    after_count = len(wf.events.read_since(0, run_id=run_id))
    assert after_count == before_count

    wf.select(run_id, {"items": [{"count": 4, "sku": "LED-36", "name": "面板灯"}]})

    with pytest.raises(QuantityMismatch):
        wf.record_real_results(run_id, actual_count=2)

    global_events = _read_jsonl(wf.events.global_log_path)
    run_events = _read_jsonl(wf.events.run_log_path(run_id))
    assert [e["seq"] for e in global_events] == [e["seq"] for e in run_events]

    types = [e["type"] for e in run_events]
    assert "workflow.created" in types
    assert "workflow.stage" in types
    assert "workflow.status" in types
    assert "workflow.receipt" in types

    stage_targets = [e["payload"]["to"] for e in run_events if e["type"] == "workflow.stage"]
    assert stage_targets == ["parsed", "confirmed", "selected"]

    status_targets = [e["payload"]["to"] for e in run_events if e["type"] == "workflow.status"]
    assert "running" in status_targets
    assert "failed" in status_targets

    receipt_actions = [
        (e["payload"]["action"], e["payload"]["ok"])
        for e in run_events if e["type"] == "workflow.receipt"
    ]
    assert ("parse", True) in receipt_actions
    assert ("confirm", True) in receipt_actions
    assert ("select", True) in receipt_actions
    assert ("real_results", False) in receipt_actions
