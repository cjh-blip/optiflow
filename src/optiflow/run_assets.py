"""Run-scoped asset storage with atomic manifest writes and path-traversal guards.

Pure stdlib (reusing ``atomic_write_bytes`` and ``sha256_bytes`` from ``optiflow.fsutil``).
Assets live under ``<state_root>/runs/<run_id>/assets/`` alongside
``assets_manifest.json``.
"""
from __future__ import annotations

import copy
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .fsutil import atomic_write_bytes, sha256_bytes

RUNS_DIR = "runs"
ASSETS_DIR = "assets"
ASSETS_MANIFEST_NAME = "assets_manifest.json"
SCHEMA_VERSION = 1


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_run_id(run_id: str) -> str:
    safe = (run_id or "").strip()
    if not safe or safe == "." or any(tok in safe for tok in ("/", "\\", ":", "..", "\x00")):
        raise ValueError(f"run_id 不合法：{run_id!r}")
    return safe


def _safe_asset_key(key: str) -> str:
    safe = (key or "").strip()
    if not safe or safe == "." or any(tok in safe for tok in ("/", "\\", ":", "..", "\x00", ".")):
        raise ValueError(f"asset key 不合法：{key!r}")
    return safe


def _safe_suffix(suffix: str) -> str:
    clean = (suffix or "").strip()
    if not clean:
        return ""
    if any(tok in clean for tok in ("/", "\\", ":", "..", "\x00")):
        raise ValueError(f"asset suffix 不合法：{suffix!r}")
    if not clean.startswith("."):
        clean = f".{clean}"
    if clean == "." or clean.count(".") != 1:
        raise ValueError(f"asset suffix 不合法：{suffix!r}")
    return clean


def _is_within(base: Path, target: Path) -> bool:
    try:
        target.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


class RunAssetStore:
    """Thread-safe per-run asset store backed by ``assets_manifest.json``."""

    def __init__(self, state_root: Path | str) -> None:
        self.state_root = Path(state_root)
        self._runs_dir = self.state_root / RUNS_DIR
        self._lock = threading.RLock()

    def assets_dir(self, run_id: str) -> Path:
        safe = _safe_run_id(run_id)
        target = self._runs_dir / safe / ASSETS_DIR
        if not _is_within(self._runs_dir, target):
            raise ValueError(f"run_id 越界：{run_id!r}")
        return target

    def manifest_path(self, run_id: str) -> Path:
        return self.assets_dir(run_id) / ASSETS_MANIFEST_NAME

    def _load_manifest_unlocked(self, run_id: str) -> Dict[str, Any]:
        safe = _safe_run_id(run_id)
        path = self.manifest_path(safe)
        if not path.is_file():
            return {
                "schema_version": SCHEMA_VERSION,
                "run_id": safe,
                "updated_at": _now_iso(),
                "assets": {},
            }
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            raise ValueError(f"assets manifest 顶层不是对象：{path}")
        assets = doc.get("assets")
        if not isinstance(assets, dict):
            assets = {}
        doc["assets"] = assets
        doc.setdefault("schema_version", SCHEMA_VERSION)
        doc.setdefault("run_id", safe)
        return doc

    def _save_manifest_unlocked(self, run_id: str, doc: Dict[str, Any]) -> Path:
        doc["updated_at"] = _now_iso()
        path = self.manifest_path(run_id)
        raw = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")
        return atomic_write_bytes(path, raw)

    def write_asset(
        self,
        run_id: str,
        key: str,
        data: bytes | str,
        *,
        suffix: str = ".svg",
        kind: str = "viz",
        label: str = "",
        source_track: str = "estimated",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Atomically write an asset file and register it in ``assets_manifest.json``."""
        safe_rid = _safe_run_id(run_id)
        safe_key = _safe_asset_key(key)
        norm_suffix = _safe_suffix(suffix)
        payload = data.encode("utf-8") if isinstance(data, str) else bytes(data)

        filename = f"{safe_key}{norm_suffix}"
        base_dir = self.assets_dir(safe_rid)
        target = base_dir / filename
        if not _is_within(base_dir, target):
            raise ValueError(f"asset 路径越界：{filename!r}")

        with self._lock:
            atomic_write_bytes(target, payload)
            resolved = target.resolve()
            entry: Dict[str, Any] = {
                "key": safe_key,
                "filename": filename,
                "path": str(resolved),
                "bytes": len(payload),
                "sha256": sha256_bytes(payload),
                "kind": str(kind),
                "label": str(label),
                "source_track": str(source_track),
                "created_at": _now_iso(),
                "metadata": copy.deepcopy(metadata) if metadata is not None else {},
            }
            manifest = self._load_manifest_unlocked(safe_rid)
            manifest["assets"][safe_key] = entry
            self._save_manifest_unlocked(safe_rid, manifest)
            return copy.deepcopy(entry)

    def list_assets(
        self,
        run_id: str,
        *,
        kind: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """List registered assets for ``run_id``, optionally filtered by ``kind``."""
        safe_rid = _safe_run_id(run_id)
        with self._lock:
            manifest = self._load_manifest_unlocked(safe_rid)
            out: List[Dict[str, Any]] = []
            for entry in manifest["assets"].values():
                if not isinstance(entry, dict):
                    continue
                if kind is not None and entry.get("kind") != kind:
                    continue
                out.append(copy.deepcopy(entry))
            return out

    def get_asset(self, run_id: str, key: str) -> Optional[Dict[str, Any]]:
        """Return the manifest entry for ``key``, or ``None`` if absent."""
        safe_rid = _safe_run_id(run_id)
        safe_key = _safe_asset_key(key)
        with self._lock:
            manifest = self._load_manifest_unlocked(safe_rid)
            entry = manifest["assets"].get(safe_key)
            return copy.deepcopy(entry) if isinstance(entry, dict) else None

    def resolve_asset_path(self, run_id: str, key: str) -> Path:
        """Resolve a manifest-whitelisted asset path.

        Raises ``KeyError`` if ``key`` is invalid, unknown, missing on disk, or
        escapes the run's ``assets/`` directory.
        """
        safe_rid = _safe_run_id(run_id)
        try:
            safe_key = _safe_asset_key(key)
        except ValueError as exc:
            raise KeyError(f"非法 asset key：{key!r}") from exc

        base_dir = self.assets_dir(safe_rid)
        with self._lock:
            manifest = self._load_manifest_unlocked(safe_rid)
            entry = manifest["assets"].get(safe_key)
            if not isinstance(entry, dict):
                raise KeyError(f"运行 {safe_rid} 没有名为 {safe_key!r} 的资产")
            filename = entry.get("filename")
            if (
                not isinstance(filename, str)
                or not filename
                or any(tok in filename for tok in ("/", "\\", ":", "..", "\x00"))
            ):
                raise KeyError(f"资产 {safe_key!r} 的文件名不合法：{filename!r}")
            candidate = (base_dir / filename).resolve()
            if not _is_within(base_dir, candidate):
                raise KeyError(f"资产 {safe_key!r} 路径越界：{candidate}")
            if not candidate.is_file():
                raise KeyError(f"资产 {safe_key!r} 文件不存在：{candidate}")
            return candidate

    def images_dict_for_report(self, run_id: str) -> Dict[str, str]:
        """Return ``{key: absolute_path_str}`` for existing whitelisted assets."""
        safe_rid = _safe_run_id(run_id)
        with self._lock:
            manifest = self._load_manifest_unlocked(safe_rid)
            result: Dict[str, str] = {}
            for key in manifest["assets"]:
                try:
                    resolved = self.resolve_asset_path(safe_rid, str(key))
                except KeyError:
                    continue
                result[str(key)] = str(resolved)
            return result


def save_viz_asset(
    store: RunAssetStore,
    run_id: str,
    *,
    kind: str,
    svg_text: str,
    key: Optional[str] = None,
    label: str = "",
    source_track: str = "estimated",
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Convenience helper to save an SVG visualization asset into ``store``."""
    target_key = key if key is not None else kind
    return store.write_asset(
        run_id,
        target_key,
        svg_text,
        suffix=".svg",
        kind=kind,
        label=label,
        source_track=source_track,
        metadata=metadata,
    )


__all__ = [
    "ASSETS_DIR",
    "ASSETS_MANIFEST_NAME",
    "RUNS_DIR",
    "RunAssetStore",
    "SCHEMA_VERSION",
    "save_viz_asset",
]
