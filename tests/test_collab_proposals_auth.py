# -*- coding: utf-8 -*-
"""Tests for optiflow.human_auth and optiflow.proposals."""
from __future__ import annotations

import copy
import hashlib
import json
from http.client import HTTPMessage
from pathlib import Path

import pytest

from optiflow.human_auth import (
    COOKIE_NAME,
    CSRF_HEADER,
    HumanApprovalGuard,
    mask_secret,
    sanitize_settings,
)
from optiflow.proposals import ProposalStore, StaleConflictError


def _valid_headers(guard: HumanApprovalGuard, *, host: str = "127.0.0.1:8765") -> dict[str, str]:
    return {
        "Host": host,
        "Origin": f"http://{host}",
        "Referer": f"http://{host}/index.html",
        "Cookie": f"other=1; {COOKIE_NAME}={guard.cookie_token}",
        CSRF_HEADER: guard.csrf_token,
    }


class TestHumanApprovalGuard:
    def test_valid_request_passes(self) -> None:
        guard = HumanApprovalGuard()
        ok, reason = guard.verify_request(_valid_headers(guard))
        assert ok is True
        assert reason == "ok"

    def test_valid_ipv6_and_localhost_pass(self) -> None:
        guard = HumanApprovalGuard()
        ok6, reason6 = guard.verify_request(_valid_headers(guard, host="[::1]:8765"))
        assert ok6 is True
        assert reason6 == "ok"

        ok_local, reason_local = guard.verify_request(_valid_headers(guard, host="localhost:9000"))
        assert ok_local is True
        assert reason_local == "ok"

    def test_case_insensitive_headers_and_httpmessage(self) -> None:
        guard = HumanApprovalGuard()
        msg = HTTPMessage()
        msg.add_header("host", "127.0.0.1:8765")
        msg.add_header("cookie", f"a=b; {COOKIE_NAME}={guard.cookie_token}")
        msg.add_header(CSRF_HEADER.lower(), guard.csrf_token)
        ok, reason = guard.verify_request(msg)
        assert ok is True
        assert reason == "ok"

    def test_missing_and_wrong_cookie_rejected(self) -> None:
        guard = HumanApprovalGuard()
        h_missing = _valid_headers(guard)
        del h_missing["Cookie"]
        assert guard.verify_request(h_missing)[0] is False

        h_other = _valid_headers(guard)
        h_other["Cookie"] = "foo=bar"
        assert guard.verify_request(h_other)[0] is False

        h_wrong = _valid_headers(guard)
        h_wrong["Cookie"] = f"{COOKIE_NAME}=wrong-token"
        assert guard.verify_request(h_wrong)[0] is False

    def test_missing_and_wrong_csrf_rejected(self) -> None:
        guard = HumanApprovalGuard()
        h_missing = _valid_headers(guard)
        del h_missing[CSRF_HEADER]
        assert guard.verify_request(h_missing)[0] is False

        h_wrong = _valid_headers(guard)
        h_wrong[CSRF_HEADER] = "wrong-csrf"
        assert guard.verify_request(h_wrong)[0] is False

    def test_bad_host_origin_referer_rejected(self) -> None:
        guard = HumanApprovalGuard()

        h_no_host = _valid_headers(guard)
        del h_no_host["Host"]
        assert guard.verify_request(h_no_host)[0] is False

        h_bad_host = _valid_headers(guard)
        h_bad_host["Host"] = "evil.example.com:8765"
        assert guard.verify_request(h_bad_host)[0] is False

        h_bad_origin = _valid_headers(guard)
        h_bad_origin["Origin"] = "https://evil.example.com"
        assert guard.verify_request(h_bad_origin)[0] is False

        h_null_origin = _valid_headers(guard)
        h_null_origin["Origin"] = "null"
        assert guard.verify_request(h_null_origin)[0] is False

        h_bad_referer = _valid_headers(guard)
        h_bad_referer["Referer"] = "http://evil.example.com/phish"
        assert guard.verify_request(h_bad_referer)[0] is False

    def test_forged_caller_header_ignored(self) -> None:
        guard = HumanApprovalGuard()
        headers = {
            "Host": "127.0.0.1:8765",
            "X-Caller": "human",
            "caller": "human",
        }
        ok, reason = guard.verify_request(headers)
        assert ok is False
        assert "cookie" in reason

    def test_cookie_header_value_attributes(self) -> None:
        guard = HumanApprovalGuard()
        hdr = guard.cookie_header_value()
        assert hdr == f"{COOKIE_NAME}={guard.cookie_token}; HttpOnly; SameSite=Strict; Path=/"

    def test_inject_into_html_with_and_without_head(self) -> None:
        guard = HumanApprovalGuard()
        html = "<html><HEAD><title>OptiFlow</title></HEAD><body></body></html>"
        injected = guard.inject_into_html(html)
        assert f'<meta name="optiflow-csrf" content="{guard.csrf_token}">' in injected
        assert f"window.__OPTIFLOW_HUMAN_TOKEN__ = {json.dumps(guard.csrf_token)};" in injected
        assert injected.index("optiflow-csrf") < injected.index("</HEAD>")

        no_head = "<div>hello</div>"
        injected2 = guard.inject_into_html(no_head)
        assert injected2.endswith(no_head)
        assert f'content="{guard.csrf_token}"' in injected2

    def test_mask_secret(self) -> None:
        assert mask_secret("") == ""
        assert mask_secret("12345678") == "***"
        assert mask_secret("abc") == "***"
        assert mask_secret("sk-1234567890abcd") == "sk-1...abcd"

    def test_sanitize_settings_recursive_no_mutation(self) -> None:
        raw = {
            "provider": "openai",
            "api_key": "sk-1234567890wxyz",
            "max_tokens": 2048,
            "nested": {
                "api_key": "",
                "auth_token": "tok-short",
                "client_secret": "sec-1234567890",
                "db_password": "pw-abcdefghijkl",
                "endpoint": "http://127.0.0.1:3425",
            },
            "profiles": [
                {"name": "p1", "api_key": "prof-9876543210"},
            ],
        }
        snapshot = copy.deepcopy(raw)
        clean = sanitize_settings(raw)

        # Input must never be mutated.
        assert raw == snapshot

        assert clean["api_key"] == "sk-1...wxyz"
        assert clean["has_api_key"] is True
        assert clean["max_tokens"] == 2048
        assert clean["nested"]["api_key"] == ""
        assert clean["nested"]["has_api_key"] is False
        assert clean["nested"]["auth_token"] == "tok-...hort"
        assert clean["nested"]["client_secret"] == "sec-...7890"
        assert clean["nested"]["db_password"] == "pw-a...ijkl"
        assert clean["nested"]["endpoint"] == "http://127.0.0.1:3425"
        assert clean["profiles"][0]["api_key"] == "prof...3210"
        assert clean["profiles"][0]["has_api_key"] is True


class TestProposalStore:
    def test_propose_only_and_sha256(self, tmp_path: Path) -> None:
        store = ProposalStore(tmp_path)
        prop = store.create_proposal(
            room_id="A",
            run_id="run-1",
            title="Raise lux",
            summary="Set target lux to 500",
            patch={"notes": "adjusted"},
            intent_text="目标照度设为 500 lx，净高 3.2 m",
        )
        assert prop["status"] == "pending"
        assert prop["slot_key"] == "room:A"
        assert prop["room_id"] == "A"
        assert prop["base_rev"] == 0
        assert prop["base_rev_label"] == "r0"
        assert any(a["action"] == "set_target_lux" for a in prop["actions"])
        assert any(a["action"] == "set_ceil_h" for a in prop["actions"])

        expected_sha = hashlib.sha256(
            json.dumps(
                {"patch": prop["patch"], "actions": prop["actions"]},
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()
        assert prop["payload_sha256"] == expected_sha

        # Official state must remain untouched before human approval.
        slot = store.get_slot("room:A")
        assert slot["rev"] == 0
        assert slot["rev_label"] == "r0"
        assert slot["official_state"] == {}

    def test_accept_r0_to_r1_and_undo(self, tmp_path: Path) -> None:
        store = ProposalStore(tmp_path)
        prop = store.create_proposal(
            room_id="lab",
            intent_text="目标照度改为 400 lx，筛选 4000K 面板灯",
            patch={"meta": {"author": "ai"}},
        )
        res = store.accept_proposal(prop["proposal_id"], note="looks good")
        assert res["prev_rev"] == 0
        assert res["new_rev"] == 1
        assert res["new_rev_label"] == "r1"
        assert res["proposal"]["status"] == "accepted"
        assert res["proposal"]["accept_note"] == "looks good"
        assert res["proposal"]["accepted_rev"] == 1
        assert res["slot"]["official_state"]["target_lux"] == 400.0
        assert res["slot"]["official_state"]["lamp_kind"] == "panel"
        assert res["slot"]["official_state"]["lamp_cct_k"] == 4000
        assert res["slot"]["official_state"]["meta"] == {"author": "ai"}

        undone = store.undo_slot("room:lab", note="revert test")
        assert undone["undone_proposal_id"] == prop["proposal_id"]
        assert undone["restored_from_rev"] == 1
        assert undone["rev"] == 0
        assert undone["rev_label"] == "r0"
        assert undone["slot"]["official_state"] == {}
        assert store.get_proposal(prop["proposal_id"])["status"] == "undone"

        with pytest.raises(ValueError):
            store.undo_slot("room:lab")

    def test_stale_conflict_on_concurrent_and_explicit_base_rev(self, tmp_path: Path) -> None:
        store = ProposalStore(tmp_path)
        p1 = store.create_proposal(room_id="R1", patch={"target_lux": 300})
        p2 = store.create_proposal(room_id="R1", patch={"target_lux": 500})

        store.accept_proposal(p1["proposal_id"])

        with pytest.raises(StaleConflictError) as exc_info:
            store.accept_proposal(p2["proposal_id"])
        assert exc_info.value.code == "STALE_CONFLICT"
        assert exc_info.value.slot_key == "room:R1"
        assert exc_info.value.expected_rev == 0
        assert exc_info.value.actual_rev == 1
        assert store.get_proposal(p2["proposal_id"])["status"] == "stale"

        # Explicit mismatched expected_base_rev marks proposal stale too.
        p3 = store.create_proposal(room_id="R1", patch={"target_lux": 600})
        with pytest.raises(StaleConflictError) as exc_info2:
            store.accept_proposal(p3["proposal_id"], expected_base_rev=0)
        assert exc_info2.value.expected_rev == 0
        assert exc_info2.value.actual_rev == 1
        assert store.get_proposal(p3["proposal_id"])["status"] == "stale"

    def test_multi_room_batch_isolated_slots(self, tmp_path: Path) -> None:
        store = ProposalStore(tmp_path)
        p_a = store.create_proposal(room_id="A", patch={"target_lux": 300})
        p_b = store.create_proposal(room_id="B", patch={"target_lux": 500})
        p_c = store.create_proposal(title="Standalone", patch={"flag": True})

        assert p_a["slot_key"] == "room:A"
        assert p_b["slot_key"] == "room:B"
        assert p_c["slot_key"] == f"proposal:{p_c['proposal_id']}"

        res_a = store.accept_proposal(p_a["proposal_id"])
        assert res_a["new_rev_label"] == "r1"
        # room:B must still be pending and unaffected.
        assert store.get_proposal(p_b["proposal_id"])["status"] == "pending"

        res_b = store.accept_proposal(p_b["proposal_id"])
        assert res_b["new_rev_label"] == "r1"
        assert store.get_slot("room:A")["official_state"] == {"target_lux": 300}
        assert store.get_slot("room:B")["official_state"] == {"target_lux": 500}

        res_c = store.accept_proposal(p_c["proposal_id"])
        assert res_c["new_rev_label"] == "r1"
        assert len(store.list_slots()) == 3

    def test_reject_and_persistence_across_reload(self, tmp_path: Path) -> None:
        store = ProposalStore(tmp_path)
        p_ok = store.create_proposal(room_id="office", patch={"target_lux": 350})
        p_rej = store.create_proposal(room_id="office", patch={"target_lux": 900})

        store.accept_proposal(p_ok["proposal_id"])
        rejected = store.reject_proposal(p_rej["proposal_id"], note="too bright")
        assert rejected["status"] == "rejected"
        assert rejected["reject_note"] == "too bright"

        with pytest.raises(ValueError):
            store.accept_proposal(p_rej["proposal_id"])
        with pytest.raises(ValueError):
            store.reject_proposal(p_ok["proposal_id"])

        reloaded = ProposalStore(tmp_path)
        assert reloaded.get_slot("room:office")["rev"] == 1
        assert reloaded.get_slot("room:office")["official_state"] == {"target_lux": 350}
        assert reloaded.get_proposal(p_ok["proposal_id"])["status"] == "accepted"
        assert reloaded.get_proposal(p_rej["proposal_id"])["status"] == "rejected"
        assert len(reloaded.list_proposals(room_id="office")) == 2
        assert len(reloaded.list_proposals(status="rejected")) == 1
        assert reloaded.get_slot("room:never-created")["rev"] == 0

    def test_apply_criteria_action(self, tmp_path: Path) -> None:
        store = ProposalStore(tmp_path)
        prop = store.create_proposal(
            room_id="meeting",
            intent_text="按视频会议国标判据设置",
        )
        assert any(a["action"] == "apply_criteria" for a in prop["actions"])
        res = store.accept_proposal(prop["proposal_id"])
        criteria = res["slot"]["official_state"]["criteria"]
        assert criteria["illuminance_avg"] == 750.0
        assert criteria["uniformity_u0"] == 0.60
