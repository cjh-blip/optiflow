# -*- coding: utf-8 -*-
"""Proposal store with per-slot optimistic locking (rN) and full undo.

Core invariants:
- Strictly PROPOSE_ONLY on creation: creating a proposal NEVER mutates
  ``official_state``.
- Slots are isolated per ``slot_key``:
  * explicit ``slot_key`` -> use it
  * else if ``room_id`` -> ``f"room:{room_id}"``
  * else -> ``f"proposal:{proposal_id}"``
- Accepting a proposal verifies optimistic lock against ``base_rev`` (and
  optional ``expected_base_rev``), marking the proposal ``stale`` and raising
  ``StaleConflictError`` on mismatch.
- Accepting a proposal on ``room:A`` never affects pending proposals on
  ``room:B``.
- Persisted atomically via ``atomic_write_bytes`` under
  ``<state_root>/proposals/store.json``.
"""
from __future__ import annotations

import json
import threading
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .fsutil import atomic_write_bytes, sha256_bytes
from .intent_actions import parse_controlled_intent

_SAFE_STATE_ACTIONS = frozenset(
    {
        "set_target_lux",
        "set_ceil_h",
        "set_flux",
        "filter_lamps",
        "apply_criteria",
    }
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _resolve_slot_key(
    *,
    slot_key: str | None,
    room_id: str | None,
    proposal_id: str,
) -> str:
    if slot_key is not None and str(slot_key).strip():
        return str(slot_key).strip()
    if room_id is not None and str(room_id).strip():
        return f"room:{str(room_id).strip()}"
    return f"proposal:{proposal_id}"


def _infer_room_id(slot_key: str) -> str | None:
    if slot_key.startswith("room:") and len(slot_key) > 5:
        return slot_key[5:]
    return None


def _make_empty_slot(slot_key: str, room_id: str | None = None) -> dict[str, Any]:
    return {
        "slot_key": slot_key,
        "room_id": room_id if room_id is not None else _infer_room_id(slot_key),
        "rev": 0,
        "rev_label": "r0",
        "official_state": {},
        "history": [],
        "undo_log": [],
        "updated_at": _utc_now(),
    }


def _deep_merge(target: dict[str, Any], patch: dict[str, Any]) -> None:
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_merge(target[key], value)
        else:
            target[key] = deepcopy(value)


def _apply_safe_actions(state: dict[str, Any], actions: list[dict[str, Any]]) -> None:
    for item in actions:
        if not isinstance(item, dict):
            continue
        act = str(item.get("action") or "").strip()
        if act not in _SAFE_STATE_ACTIONS:
            continue
        params = item.get("params") if isinstance(item.get("params"), dict) else {}
        if act == "set_target_lux" and "value" in params:
            state["target_lux"] = params["value"]
        elif act == "set_ceil_h" and "value" in params:
            state["ceil_h"] = params["value"]
        elif act == "set_flux" and "value" in params:
            state["flux"] = params["value"]
        elif act == "filter_lamps":
            for k in ("kind", "cct_k", "max_power", "min_flux", "q"):
                if k in params:
                    state[f"lamp_{k}"] = params[k]
        elif act == "apply_criteria":
            criteria = state.get("criteria")
            if not isinstance(criteria, dict):
                criteria = {}
                state["criteria"] = criteria
            for k, v in params.items():
                criteria[k] = deepcopy(v)


def _canonical_state_sha256(state: dict[str, Any]) -> str:
    canonical = json.dumps(
        state if isinstance(state, dict) else {},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return sha256_bytes(canonical)


def _flatten_leaf_fields(data: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """Flatten nested dict keys into dotted field paths for side-by-side diffs."""
    out: dict[str, Any] = {}
    for key in sorted(data.keys()):
        val = data[key]
        field = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(val, dict):
            if val:
                out.update(_flatten_leaf_fields(val, field))
            # Skip empty dict {} so it does not emit phantom diff rows.
        else:
            out[field] = deepcopy(val)
    return out


def _get_nested_field(data: dict[str, Any], dotted_field: str) -> Any:
    cur: Any = data
    for part in dotted_field.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return deepcopy(cur)


def _build_conflict_diff(
    current_state: dict[str, Any],
    patch: dict[str, Any],
    actions: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Build effective proposal patch and side-by-side diff rows against current_state."""
    effective_patch: dict[str, Any] = deepcopy(patch) if isinstance(patch, dict) else {}
    if isinstance(actions, list) and actions:
        _apply_safe_actions(effective_patch, actions)

    proposed_state = deepcopy(current_state) if isinstance(current_state, dict) else {}
    if isinstance(patch, dict):
        _deep_merge(proposed_state, patch)
    if isinstance(actions, list) and actions:
        _apply_safe_actions(proposed_state, actions)

    flat_patch = _flatten_leaf_fields(effective_patch)
    seen_fields: set[str] = set()
    diff_rows: list[dict[str, Any]] = []
    for field in sorted(flat_patch.keys()):
        # Detect scalar<->dict replacement so the original scalar value is not hidden as None.
        cur_parent: Any = current_state
        scalar_prefix = ""
        parts = field.split(".")
        for i, part in enumerate(parts[:-1]):
            if isinstance(cur_parent, dict) and part in cur_parent:
                nxt = cur_parent[part]
                if nxt is not None and not isinstance(nxt, dict):
                    scalar_prefix = ".".join(parts[: i + 1])
                    break
                cur_parent = nxt
            else:
                break
        eff_field = scalar_prefix or field
        if eff_field in seen_fields:
            continue
        seen_fields.add(eff_field)
        diff_rows.append(
            {
                "field": eff_field,
                "current": _get_nested_field(current_state, eff_field),
                "proposed": _get_nested_field(proposed_state, eff_field),
            }
        )
    return effective_patch, diff_rows


def _canonical_payload_sha256(
    patch: dict[str, Any],
    actions: list[dict[str, Any]],
) -> str:
    canonical = json.dumps(
        {"patch": patch, "actions": actions},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return sha256_bytes(canonical)


class StaleConflictError(RuntimeError):
    """Raised when accepting a proposal whose base revision is stale."""

    code = "STALE_CONFLICT"

    def __init__(
        self,
        message: str,
        slot_key: str,
        expected_rev: int,
        actual_rev: int,
        *,
        current_state: dict[str, Any] | None = None,
        proposal_patch: dict[str, Any] | None = None,
        diff_rows: list[dict[str, Any]] | None = None,
        base_checksum: str = "",
        current_checksum: str = "",
    ) -> None:
        super().__init__(message)
        self.slot_key = slot_key
        self.expected_rev = expected_rev
        self.actual_rev = actual_rev
        self.current_state: dict[str, Any] = (
            deepcopy(current_state) if isinstance(current_state, dict) else {}
        )
        self.proposal_patch: dict[str, Any] = (
            deepcopy(proposal_patch) if isinstance(proposal_patch, dict) else {}
        )
        self.diff_rows: list[dict[str, Any]] = (
            deepcopy(diff_rows) if isinstance(diff_rows, list) else []
        )
        self.base_checksum = str(base_checksum or "")
        self.current_checksum = str(current_checksum or "")

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": str(self),
            "code": self.code,
            "slot_key": self.slot_key,
            "expected_rev": self.expected_rev,
            "actual_rev": self.actual_rev,
            "current_state": deepcopy(self.current_state),
            "proposal_patch": deepcopy(self.proposal_patch),
            "diff_rows": deepcopy(self.diff_rows),
            "base_checksum": self.base_checksum,
            "current_checksum": self.current_checksum,
        }


class ProposalStore:
    """Thread-safe, atomically persisted store for PROPOSE_ONLY proposals."""

    def __init__(self, state_root: Path | str) -> None:
        self.state_root = Path(state_root)
        self._store_path = self.state_root / "proposals" / "store.json"
        self._lock = threading.RLock()
        self._data = self._load()

    def _load(self) -> dict[str, Any]:
        if self._store_path.exists():
            raw = json.loads(self._store_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw.setdefault("version", 1)
                raw.setdefault("slots", {})
                raw.setdefault("proposals", {})
                return raw
        return {"version": 1, "slots": {}, "proposals": {}}

    def _persist(self) -> None:
        encoded = json.dumps(
            self._data,
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8")
        atomic_write_bytes(self._store_path, encoded)

    def create_proposal(
        self,
        *,
        slot_key: str | None = None,
        room_id: str | None = None,
        run_id: str | None = None,
        title: str = "",
        summary: str = "",
        source: str = "ai",
        patch: dict[str, Any] | None = None,
        intent_text: str | None = None,
        current_state: dict[str, Any] | None = None,
        metrics_diff: dict[str, Any] | None = None,
        assets: list[dict[str, Any]] | None = None,
        base_rev: int | None = None,
    ) -> dict[str, Any]:
        """Create a pending PROPOSE_ONLY proposal without mutating official_state."""
        with self._lock:
            proposal_id = f"prop-{uuid.uuid4().hex[:10]}"
            resolved_slot_key = _resolve_slot_key(
                slot_key=slot_key,
                room_id=room_id,
                proposal_id=proposal_id,
            )
            resolved_room_id = (
                str(room_id).strip() or None if room_id is not None else None
            )
            slot = self._data["slots"].get(resolved_slot_key)
            if slot is None:
                slot = _make_empty_slot(resolved_slot_key, resolved_room_id)
                self._data["slots"][resolved_slot_key] = slot
            elif slot.get("room_id") is None and resolved_room_id is not None:
                slot["room_id"] = resolved_room_id

            actions: list[dict[str, Any]] = []
            diff: list[dict[str, Any]] = []
            rejected_actions: list[dict[str, Any]] = []
            if intent_text is not None and str(intent_text).strip():
                intent_cur = (
                    deepcopy(current_state)
                    if current_state is not None
                    else deepcopy(slot["official_state"])
                )
                parsed = parse_controlled_intent(
                    str(intent_text),
                    current_state=intent_cur,
                )
                actions = list(parsed.get("actions") or [])
                diff = list(parsed.get("diff") or [])
                rejected_actions = list(parsed.get("rejected_actions") or [])

            patch_dict = deepcopy(patch) if isinstance(patch, dict) else {}
            bound_base_rev = int(slot["rev"]) if base_rev is None else int(base_rev)
            payload_sha256 = _canonical_payload_sha256(patch_dict, actions)
            base_checksum = _canonical_state_sha256(slot.get("official_state") or {})
            now = _utc_now()

            proposal: dict[str, Any] = {
                "proposal_id": proposal_id,
                "slot_key": resolved_slot_key,
                "room_id": (
                    resolved_room_id
                    if resolved_room_id is not None
                    else slot.get("room_id")
                ),
                "run_id": run_id,
                "title": str(title or ""),
                "summary": str(summary or ""),
                "source": str(source or "ai"),
                "status": "pending",
                "base_rev": bound_base_rev,
                "base_rev_label": f"r{bound_base_rev}",
                "base_checksum": base_checksum,
                "patch": patch_dict,
                "intent_text": intent_text,
                "actions": actions,
                "diff": diff,
                "rejected_actions": rejected_actions,
                "metrics_diff": (
                    deepcopy(metrics_diff) if metrics_diff is not None else None
                ),
                "assets": deepcopy(assets) if assets is not None else [],
                "payload_sha256": payload_sha256,
                "created_at": now,
                "updated_at": now,
                "accepted_at": None,
                "accepted_rev": None,
                "accept_note": "",
                "forced_override": False,
                "overridden_from_rev": None,
                "rejected_at": None,
                "reject_note": "",
                "undone_at": None,
                "undo_note": "",
            }
            self._data["proposals"][proposal_id] = proposal
            self._persist()
            return deepcopy(proposal)

    def list_proposals(
        self,
        *,
        status: str | None = None,
        slot_key: str | None = None,
        room_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """List proposals optionally filtered by status, slot_key, or room_id."""
        with self._lock:
            results: list[dict[str, Any]] = []
            for prop in self._data["proposals"].values():
                if status is not None and prop.get("status") != status:
                    continue
                if slot_key is not None and prop.get("slot_key") != slot_key:
                    continue
                if room_id is not None and prop.get("room_id") != room_id:
                    continue
                results.append(deepcopy(prop))
            return results

    def get_proposal(self, proposal_id: str) -> dict[str, Any]:
        """Return a copy of a proposal by ID, or raise KeyError."""
        with self._lock:
            if proposal_id not in self._data["proposals"]:
                raise KeyError(proposal_id)
            return deepcopy(self._data["proposals"][proposal_id])

    def get_slot(self, slot_key: str) -> dict[str, Any]:
        """Return a copy of a slot, or a fresh r0 view if not yet persisted."""
        with self._lock:
            if slot_key in self._data["slots"]:
                return deepcopy(self._data["slots"][slot_key])
            return _make_empty_slot(slot_key)

    def list_slots(self) -> list[dict[str, Any]]:
        """Return copies of all persisted slots sorted by slot_key."""
        with self._lock:
            return [
                deepcopy(self._data["slots"][k])
                for k in sorted(self._data["slots"].keys())
            ]

    def accept_proposal(
        self,
        proposal_id: str,
        *,
        expected_base_rev: int | None = None,
        note: str = "",
        force_override: bool = False,
    ) -> dict[str, Any]:
        """Accept a pending (or stale when force_override=True) proposal on its slot."""
        with self._lock:
            if proposal_id not in self._data["proposals"]:
                raise KeyError(proposal_id)
            proposal = self._data["proposals"][proposal_id]
            allowed_statuses = ("pending", "stale") if force_override else ("pending",)
            if proposal["status"] not in allowed_statuses:
                raise ValueError(
                    f"Proposal {proposal_id} is not pending (status={proposal['status']})"
                )

            slot_key = proposal["slot_key"]
            slot = self._data["slots"].setdefault(
                slot_key,
                _make_empty_slot(slot_key, proposal.get("room_id")),
            )

            actual_rev = int(slot["rev"])
            prop_base_rev = int(proposal["base_rev"])
            exp_rev = None if expected_base_rev is None else int(expected_base_rev)
            is_stale_mismatch = actual_rev != prop_base_rev or (
                exp_rev is not None and actual_rev != exp_rev
            )
            if is_stale_mismatch and not force_override:
                stale_expected = (
                    exp_rev
                    if (exp_rev is not None and actual_rev != exp_rev)
                    else prop_base_rev
                )
                current_state = deepcopy(slot.get("official_state") or {})
                current_checksum = _canonical_state_sha256(current_state)
                if stale_expected == prop_base_rev and proposal.get("base_checksum"):
                    base_checksum = str(proposal.get("base_checksum") or "")
                else:
                    hist_match = next(
                        (
                            h.get("official_state")
                            for h in slot.get("history") or []
                            if int(h.get("rev", -1)) == stale_expected
                        ),
                        None,
                    )
                    base_checksum = (
                        _canonical_state_sha256(hist_match)
                        if isinstance(hist_match, dict)
                        else ""
                    )
                proposal_patch, diff_rows = _build_conflict_diff(
                    current_state,
                    proposal.get("patch") if isinstance(proposal.get("patch"), dict) else {},
                    proposal.get("actions") if isinstance(proposal.get("actions"), list) else [],
                )
                proposal["status"] = "stale"
                proposal["updated_at"] = _utc_now()
                self._persist()
                raise StaleConflictError(
                    f"Stale conflict on slot {slot_key}: "
                    f"expected r{stale_expected}, actual r{actual_rev}",
                    slot_key=slot_key,
                    expected_rev=stale_expected,
                    actual_rev=actual_rev,
                    current_state=current_state,
                    proposal_patch=proposal_patch,
                    diff_rows=diff_rows,
                    base_checksum=base_checksum,
                    current_checksum=current_checksum,
                )

            now = _utc_now()
            prev_rev = actual_rev
            did_override = bool(force_override and is_stale_mismatch)
            overridden_from_rev = actual_rev if did_override else None
            slot["history"].append(
                {
                    "rev": prev_rev,
                    "rev_label": f"r{prev_rev}",
                    "official_state": deepcopy(slot["official_state"]),
                    "proposal_id": proposal_id,
                    "accepted_at": now,
                    "forced_override": did_override,
                    "overridden_from_rev": overridden_from_rev,
                }
            )

            if isinstance(proposal.get("patch"), dict):
                _deep_merge(slot["official_state"], proposal["patch"])
            if isinstance(proposal.get("actions"), list):
                _apply_safe_actions(slot["official_state"], proposal["actions"])

            new_rev = prev_rev + 1
            slot["rev"] = new_rev
            slot["rev_label"] = f"r{new_rev}"
            slot["updated_at"] = now

            proposal["status"] = "accepted"
            proposal["accepted_at"] = now
            proposal["accept_note"] = str(note or "")
            proposal["accepted_rev"] = new_rev
            proposal["forced_override"] = bool(force_override)
            proposal["overridden_from_rev"] = overridden_from_rev
            proposal["updated_at"] = now

            self._persist()
            return {
                "proposal": deepcopy(proposal),
                "slot": deepcopy(slot),
                "prev_rev": prev_rev,
                "new_rev": new_rev,
                "new_rev_label": f"r{new_rev}",
                "forced_override": bool(force_override),
                "overridden_from_rev": overridden_from_rev,
            }

    def reject_proposal(
        self,
        proposal_id: str,
        *,
        note: str = "",
    ) -> dict[str, Any]:
        """Reject a pending proposal without modifying its slot."""
        with self._lock:
            if proposal_id not in self._data["proposals"]:
                raise KeyError(proposal_id)
            proposal = self._data["proposals"][proposal_id]
            if proposal["status"] != "pending":
                raise ValueError(
                    f"Proposal {proposal_id} is not pending (status={proposal['status']})"
                )
            now = _utc_now()
            proposal["status"] = "rejected"
            proposal["rejected_at"] = now
            proposal["reject_note"] = str(note or "")
            proposal["updated_at"] = now
            self._persist()
            return deepcopy(proposal)

    def undo_slot(
        self,
        slot_key: str,
        *,
        note: str = "",
    ) -> dict[str, Any]:
        """Roll back the latest accepted revision on ``slot_key``."""
        with self._lock:
            slot = self._data["slots"].get(slot_key)
            if not slot or not slot.get("history"):
                raise ValueError(f"No history to undo for slot {slot_key}")

            prev = slot["history"].pop()
            restored_from_rev = int(slot["rev"])
            now = _utc_now()

            slot["official_state"] = deepcopy(prev["official_state"])
            slot["rev"] = int(prev["rev"])
            slot["rev_label"] = f"r{slot['rev']}"
            slot["updated_at"] = now

            undone_proposal_id = prev.get("proposal_id")
            if undone_proposal_id and undone_proposal_id in self._data["proposals"]:
                prop = self._data["proposals"][undone_proposal_id]
                prop["status"] = "undone"
                prop["undone_at"] = now
                prop["undo_note"] = str(note or "")
                prop["updated_at"] = now

            slot["undo_log"].append(
                {
                    "undone_proposal_id": undone_proposal_id,
                    "restored_from_rev": restored_from_rev,
                    "restored_to_rev": slot["rev"],
                    "note": str(note or ""),
                    "undone_at": now,
                }
            )
            self._persist()
            return {
                "slot": deepcopy(slot),
                "undone_proposal_id": undone_proposal_id,
                "restored_from_rev": restored_from_rev,
                "rev": slot["rev"],
                "rev_label": slot["rev_label"],
            }


__all__ = [
    "ProposalStore",
    "StaleConflictError",
]
