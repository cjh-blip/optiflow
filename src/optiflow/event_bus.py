"""Append-only event bus with monotonic sequence numbers and SSE formatting.

Pure standard library implementation. Events are appended as UTF-8 JSONL to:
  - ``<state_root>/runs/events.jsonl`` (global stream)
  - ``<state_root>/runs/<run_id>/events.jsonl`` (optional per-run mirror)
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

RUNS_DIR = "runs"
EVENTS_FILENAME = "events.jsonl"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_run_id(run_id: str) -> str:
    safe = (run_id or "").strip()
    if not safe or safe == "." or any(tok in safe for tok in ("/", "\\", ":", "..", "\x00")):
        raise ValueError(f"run_id 不合法：{run_id!r}")
    return safe


def _ensure_within(base: Path, target: Path, label: str) -> Path:
    resolved_base = base.resolve()
    resolved_target = target.resolve()
    try:
        resolved_target.relative_to(resolved_base)
    except ValueError as exc:
        raise ValueError(f"{label} 越界：{target}") from exc
    return resolved_target


class EventBus:
    """Thread-safe append-only JSONL event log with SSE helpers."""

    def __init__(self, state_root: Path | str) -> None:
        self.state_root = Path(state_root)
        self._runs_dir = self.state_root / RUNS_DIR
        self._global_path = self._runs_dir / EVENTS_FILENAME
        self._lock = threading.RLock()
        self._seq = self._load_last_seq()

    @property
    def global_log_path(self) -> Path:
        return self._global_path

    @property
    def last_seq(self) -> int:
        with self._lock:
            return self._seq

    def run_log_path(self, run_id: str) -> Path:
        safe = _safe_run_id(run_id)
        target = self._runs_dir / safe / EVENTS_FILENAME
        _ensure_within(self._runs_dir, target, "run_id")
        return target

    def _load_last_seq(self) -> int:
        if not self._global_path.is_file():
            return 0
        max_seq = 0
        try:
            with self._global_path.open("r", encoding="utf-8") as fh:
                for raw_line in fh:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(obj, dict):
                        seq = obj.get("seq")
                        if isinstance(seq, int) and not isinstance(seq, bool) and seq > max_seq:
                            max_seq = seq
        except OSError:
            return max_seq
        return max_seq

    @staticmethod
    def _append_line(path: Path, encoded_line: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("ab") as fh:
            fh.write(encoded_line)
            fh.flush()

    def emit(
        self,
        event_type: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        run_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Append an event to global JSONL (and per-run mirror when ``run_id`` is set)."""
        clean_type = str(event_type or "").strip()
        if not clean_type:
            raise ValueError("event_type 不能为空")
        safe_rid = _safe_run_id(run_id) if run_id is not None else None
        run_path = self.run_log_path(safe_rid) if safe_rid is not None else None
        body = dict(payload) if payload is not None else {}

        with self._lock:
            self._seq += 1
            event: Dict[str, Any] = {
                "seq": self._seq,
                "ts": _now_iso(),
                "type": clean_type,
                "run_id": safe_rid,
                "payload": body,
            }
            line = (json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
            self._append_line(self._global_path, line)
            if run_path is not None:
                self._append_line(run_path, line)
            return dict(event)

    def read_since(
        self,
        last_seq: int = 0,
        *,
        run_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Read events with ``seq > last_seq``, optionally filtered by ``run_id``."""
        safe_rid = _safe_run_id(run_id) if run_id is not None else None
        since = int(last_seq)
        with self._lock:
            if not self._global_path.is_file():
                return []
            out: List[Dict[str, Any]] = []
            try:
                with self._global_path.open("r", encoding="utf-8") as fh:
                    for raw_line in fh:
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            event = json.loads(line)
                        except ValueError:
                            continue
                        if not isinstance(event, dict):
                            continue
                        seq = event.get("seq")
                        if not isinstance(seq, int) or isinstance(seq, bool) or seq <= since:
                            continue
                        if safe_rid is not None and event.get("run_id") != safe_rid:
                            continue
                        out.append(event)
            except OSError:
                return []
            return out

    @staticmethod
    def format_sse(event: Dict[str, Any]) -> bytes:
        """Encode one event dict as a Server-Sent Events UTF-8 frame."""
        seq = event.get("seq", "")
        ev_type = str(event.get("type") or "message").replace("\r", " ").replace("\n", " ")
        data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        return f"id: {seq}\nevent: {ev_type}\ndata: {data}\n\n".encode("utf-8")

    def iter_sse(
        self,
        last_seq: int = 0,
        *,
        run_id: Optional[str] = None,
        poll_interval: float = 0.1,
        heartbeat_s: float = 15.0,
        stop_event: Optional[threading.Event] = None,
        max_events: Optional[int] = None,
        once: bool = False,
    ) -> Iterator[bytes]:
        """Yield SSE frames for missed and newly emitted events.

        - Stops after draining currently available events when ``once=True``.
        - Stops as soon as ``max_events`` events have been yielded.
        - Otherwise polls every ``poll_interval`` seconds until ``stop_event`` is set,
          emitting ``b": ping\\n\\n"`` when idle for at least ``heartbeat_s`` seconds.
        """
        safe_rid = _safe_run_id(run_id) if run_id is not None else None
        cursor = int(last_seq)
        emitted = 0
        interval = max(0.0, float(poll_interval))
        heartbeat = float(heartbeat_s)
        last_activity = time.monotonic()

        if max_events is not None and emitted >= max_events:
            return

        while True:
            events = self.read_since(cursor, run_id=safe_rid)
            if events:
                for event in events:
                    seq = event.get("seq")
                    if isinstance(seq, int) and not isinstance(seq, bool) and seq > cursor:
                        cursor = seq
                    yield self.format_sse(event)
                    emitted += 1
                    last_activity = time.monotonic()
                    if max_events is not None and emitted >= max_events:
                        return
                if once:
                    return
                continue

            if once:
                return

            if stop_event is not None and stop_event.is_set():
                return

            now = time.monotonic()
            if heartbeat > 0 and (now - last_activity) >= heartbeat:
                yield b": ping\n\n"
                last_activity = now

            if stop_event is not None:
                if stop_event.wait(interval):
                    return
            else:
                time.sleep(interval)


__all__ = ["EVENTS_FILENAME", "EventBus", "RUNS_DIR"]
