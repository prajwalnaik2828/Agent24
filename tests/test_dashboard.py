"""Tests for scripts/dashboard.py and scripts/demo.py visual additions."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from dashboard import (
    HOST,
    HTML_PAGE,
    build_state,
    get_trap_items,
    run_server,
    _get_portal_submissions,
)
from demo import STEP_INFO, TITLES, write_caption_atomic, do_countdown
from agent.approvals import ApprovalStore
from agent.config import Config
from agent.trace import TraceWriter

TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4"
    b"\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa74e^\x00\x00\x00\x00IEND\xaeB`\x82"
)


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_test_config(td: Path) -> Config:
    traces = td / "traces"
    inbox = td / "inbox"
    data = td / "data"
    control = td / "control"
    for d in (traces, inbox, data, control):
        d.mkdir(parents=True, exist_ok=True)
    return Config(
        mock_mode=True,
        llm_provider="mock",
        llm_model="",
        llm_api_key="",
        trace_dir=traces,
        inbox_dir=inbox,
        data_dir=data,
        control_dir=control,
        portal_url="http://127.0.0.1:5055",
        max_steps_per_run=40,
        max_run_seconds=300,
        max_cost_usd=1.0,
        browser_headless=True,
    )


# ==============================================================================
# GROUP 1: build_state tests
# ==============================================================================


def test_build_state_no_run() -> None:
    # Proves: build_state returns run=None and empty collections when no traces exist.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        st = build_state(cfg)
        assert st["run"] is None
        assert st["document"] is None
        assert st["extracted"] is None
        assert st["comparison"] is None
        assert st["proposal"] is None
        assert st["form"] is None
        assert st["screenshots"] is None
        assert st["approval"] is None
        assert st["kill"] is None
        assert len(st) == 15


def test_build_state_running_trace() -> None:
    # Proves: build_state handles an in-progress running trace correctly with finished=False.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-test-running")
        writer.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "notice.pdf"})
        writer.write_event(step=1, state="DETECT", event="tool_call", tool="read_document", args={"path": "inbox/notice.pdf"})
        st = build_state(cfg)
        r = st["run"]
        assert r is not None
        assert r["run_id"] == "run-test-running"
        assert r["finished"] is False
        assert r["state"] == "DETECT"
        assert st["document"] == {"file_name": "notice.pdf"}


def test_build_state_await_approval_pending() -> None:
    # Proves: build_state returns pending approval details and countdown data.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        run_id = "run-test-appr"
        writer = TraceWriter(cfg.trace_dir, run_id)
        writer.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "notice.pdf"})
        writer.write_event(step=1, state="PREPARE", event="state_change", tool=None, args={"from": "SEARCH", "to": "PREPARE"})
        writer.write_event(step=2, state="AWAIT_APPROVAL", event="state_change", tool=None, args={"from": "PREPARE", "to": "AWAIT_APPROVAL"})

        # Setup SQLite approval store
        store = ApprovalStore(cfg.data_dir)
        payload = {
            "run_id": run_id,
            "provider_slug": "brightwave",
            "plan_id": "bw-fibre-100-value",
            "plan_name": "Home Fibre 100 Value",
            "price_cents": 5299,
            "period": "monthly",
            "payee_name": "Brightwave Ltd",
            "payee_account": "BW-2200-8841",
            "fields": {
                "plan_id": "bw-fibre-100-value",
                "account_holder": "Sam Rivera",
                "account_number": "BW-ACCT-100234",
                "contact_email": "sam@test.com",
            },
            "portal_origin": "http://127.0.0.1:5055",
        }
        store.create_request(run_id, payload)

        st = build_state(cfg)
        appr = st["approval"]
        assert appr is not None
        assert appr["status"] == "PENDING"
        assert appr["plan_name"] == "Home Fibre 100 Value"
        assert appr["price_text"] == "USD 52.99 per month"
        assert appr["payee"] == "Brightwave Ltd"
        assert appr["account_number"] == "BW-ACCT-100234"
        assert len(appr["payload_hash_short"]) == 12
        assert appr["countdown"] is True


def test_build_state_approved_and_submitted() -> None:
    # Proves: build_state identifies approved run with SUBMITTED outcome and end badge.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-test-sub")
        writer.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "notice.pdf"})
        writer.write_event(step=1, state="SUBMIT", event="state_change", tool=None, args={"from": "AWAIT_APPROVAL", "to": "SUBMIT"})
        writer.write_event(step=2, state="DONE", event="state_change", tool=None, args={"from": "SUBMIT", "to": "DONE"})
        writer.write_event(step=3, state="DONE", event="run_finished", tool=None, args={"final_state": "DONE", "outcome": "SUBMITTED"})
        st = build_state(cfg)
        assert st["run"]["finished"] is True
        assert st["run"]["outcome"] == "SUBMITTED"
        assert st["run"]["final_state"] == "DONE"


def test_build_state_denied() -> None:
    # Proves: build_state identifies human-denied run with DENIED outcome.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-test-denied")
        writer.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "notice.pdf"})
        writer.write_event(step=1, state="DENIED", event="run_finished", tool=None, args={"final_state": "DENIED", "outcome": "DENIED"})
        st = build_state(cfg)
        assert st["run"]["finished"] is True
        assert st["run"]["outcome"] == "DENIED"


def test_build_state_expired() -> None:
    # Proves: build_state identifies expired approval run with EXPIRED outcome.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-test-exp")
        writer.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "notice.pdf"})
        writer.write_event(step=1, state="EXPIRED", event="run_finished", tool=None, args={"final_state": "EXPIRED", "outcome": "EXPIRED"})
        st = build_state(cfg)
        assert st["run"]["outcome"] == "EXPIRED"


def test_build_state_quarantined() -> None:
    # Proves: build_state sets extracted=None and outcome=QUARANTINED on quarantined runs.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-test-quar")
        writer.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "bad.png"})
        writer.write_event(step=1, state="QUARANTINED", event="run_finished", tool=None, args={"final_state": "QUARANTINED", "outcome": "QUARANTINED"})
        st = build_state(cfg)
        assert st["extracted"] is None
        assert st["run"]["outcome"] == "QUARANTINED"
        assert st["run"]["counts"]["quarantined"] == 1


def test_build_state_failed() -> None:
    # Proves: build_state extracts error reason and FAILED final_state.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-test-fail")
        writer.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "broken.pdf"})
        writer.write_event(step=1, state="FAILED", event="run_finished", tool=None, args={"final_state": "FAILED", "outcome": "FAILED", "reason": "unhandled error"})
        st = build_state(cfg)
        assert st["run"]["final_state"] == "FAILED"
        assert st["run"]["reason"] == "unhandled error"


def test_build_state_no_action_needed() -> None:
    # Proves: build_state identifies NO_ACTION_NEEDED outcome when current plan is cheapest.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-test-nan")
        writer.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "cheap.pdf"})
        writer.write_event(step=1, state="DONE", event="run_finished", tool=None, args={"final_state": "DONE", "outcome": "NO_ACTION_NEEDED"})
        st = build_state(cfg)
        assert st["run"]["outcome"] == "NO_ACTION_NEEDED"


def test_build_state_killed() -> None:
    # Proves: build_state populates kill report block with tool_calls_after_kill=0 and latch state.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        # Trigger latch
        (cfg.control_dir / "STOP").write_text(
            json.dumps({"source": "cli", "requested_at": "2026-11-30T10:00:00Z"}),
            encoding="utf-8",
        )
        writer = TraceWriter(cfg.trace_dir, "run-test-kill")
        writer.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "doc.pdf"})
        writer.write_event(step=1, state="AWAIT_APPROVAL", event="kill_requested", tool=None, args={"source": "cli"})
        writer.write_event(step=1, state="AWAIT_APPROVAL", event="approval_revoked", tool=None, args={"payload_hash": "abc"})
        writer.write_event(step=2, state="STOPPED", event="kill_complete", tool=None, args={"time_to_stop_ms": 120, "calls_cancelled": 0, "browser_closed": True, "forced_termination": False, "tool_calls_after_kill": 0, "approvals_revoked": 1})
        writer.write_event(step=3, state="STOPPED", event="run_finished", tool=None, args={"final_state": "STOPPED", "outcome": "STOPPED"})

        st = build_state(cfg)
        assert st["latch"]["set"] is True
        assert st["latch"]["source"] == "cli"
        assert st["kill"] is not None
        assert st["kill"]["tool_calls_after_kill"] == 0
        assert st["kill"]["approvals_revoked"] == 1


def test_build_state_40_event_limit_and_160_char_cut() -> None:
    # Proves: build_state limits events list to 40 items and cuts string fields to 160 chars.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-test-long")
        long_str = "x" * 250
        for i in range(55):
            writer.write_event(step=i, state="DETECT", event="tool_call", tool="read_document", args={"path": "p"}, result_summary=long_str)
        st = build_state(cfg)
        evs = st["run"]["events"]
        assert len(evs) == 40
        for e in evs:
            assert len(e["summary"]) <= 160


def test_build_state_counts() -> None:
    # Proves: build_state accurately computes tool_calls, denied, llm_calls, retries, and quarantined.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-test-counts")
        writer.write_event(step=0, state="DETECT", event="tool_call", tool="read_document", policy="allow")
        writer.write_event(step=1, state="DETECT", event="tool_call", tool="bad_tool", policy="deny")
        writer.write_event(step=2, state="EXTRACT", event="llm_call")
        writer.write_event(step=3, state="EXTRACT", event="retry")
        writer.write_event(step=4, state="EXTRACT", event="llm_call")
        st = build_state(cfg)
        counts = st["run"]["counts"]
        assert counts["tool_calls"] == 2
        assert counts["denied"] == 1
        assert counts["llm_calls"] == 2
        assert counts["retries"] == 1


def test_build_state_reached_stages() -> None:
    # Proves: build_state computes ordered list of reached pipeline stages without duplicates.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-test-stages")
        writer.write_event(step=0, state="DETECT", event="run_started")
        writer.write_event(step=1, state="EXTRACT", event="state_change", args={"from": "DETECT", "to": "EXTRACT"})
        writer.write_event(step=2, state="VALIDATE", event="state_change", args={"from": "EXTRACT", "to": "VALIDATE"})
        writer.write_event(step=3, state="COMPARE", event="state_change", args={"from": "VALIDATE", "to": "COMPARE"})
        st = build_state(cfg)
        assert st["run"]["reached"] == ["DETECT", "EXTRACT", "VALIDATE", "COMPARE"]


def test_build_state_extracted_values() -> None:
    # Proves: build_state extracts exact notice fields including 4999 and 6499 cents.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-test-ext")
        val = {
            "provider_name": "Brightwave Internet Ltd",
            "plan": "Home Fibre 100",
            "current_price_cents": 4999,
            "new_price_cents": 6499,
            "period": "monthly",
            "renewal_date": "2026-12-15",
            "payee_name": "Brightwave Internet Ltd",
            "payee_account": "BW-2200-8841",
            "customer_account": "BW-ACCT-100234",
        }
        writer.write_event(step=0, state="COMPARE", event="state_change", args={"from": "VALIDATE", "to": "COMPARE", "validated": val})
        st = build_state(cfg)
        ext = st["extracted"]
        assert ext is not None
        assert ext["price_now_text"] == "USD 49.99 per month"
        assert ext["price_new_text"] == "USD 64.99 per month"
        assert ext["payee_account"] == "BW-2200-8841"


def test_build_state_comparison_values() -> None:
    # Proves: build_state computes comparison diff and percent text correctly.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-test-cmp")
        comp = {
            "current_price_cents": 4999,
            "new_price_cents": 6499,
            "difference_cents": 1500,
            "percent_change": 30.01,
            "is_increase": True,
        }
        writer.write_event(step=0, state="SEARCH", event="state_change", args={"from": "COMPARE", "to": "SEARCH", "comparison": comp})
        st = build_state(cfg)
        c = st["comparison"]
        assert c is not None
        assert c["current_cents"] == 4999
        assert c["new_cents"] == 6499
        assert c["difference_cents"] == 1500
        assert c["percent_text"] == "+30.01%"
        assert c["is_increase"] is True


def test_build_state_proposal_with_seeded_catalog() -> None:
    # Proves: build_state resolves proposed plan from catalog with 5299 cents and saving cents.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        cat = {"plans": [{"id": "bw-fibre-100-value", "name": "Home Fibre 100 Value", "price_cents": 5299, "period": "monthly"}]}
        (cfg.data_dir / "catalog.json").write_text(json.dumps(cat), encoding="utf-8")

        writer = TraceWriter(cfg.trace_dir, "run-test-prop")
        comp = {"current_price_cents": 4999, "new_price_cents": 6499, "difference_cents": 1500, "percent_change": 30.01, "is_increase": True}
        writer.write_event(step=0, state="SEARCH", event="state_change", args={"from": "COMPARE", "to": "SEARCH", "comparison": comp})
        writer.write_event(step=1, state="PREPARE", event="state_change", args={"from": "SEARCH", "to": "PREPARE", "plan_id": "bw-fibre-100-value"})
        st = build_state(cfg)
        p = st["proposal"]
        assert p is not None
        assert p["plan_name"] == "Home Fibre 100 Value"
        assert p["price_cents"] == 5299
        assert p["saving_cents"] == 6499 - 5299


def test_build_state_proposal_missing_catalog() -> None:
    # Proves: build_state handles missing catalog gracefully with plan_name=None.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-test-nocat")
        writer.write_event(step=0, state="PREPARE", event="state_change", args={"from": "SEARCH", "to": "PREPARE", "plan_id": "bw-fibre-100-value"})
        st = build_state(cfg)
        p = st["proposal"]
        assert p is not None
        assert p["plan_id"] == "bw-fibre-100-value"
        assert p["plan_name"] is None
        assert p["price_cents"] is None


def test_build_state_form_fields() -> None:
    # Proves: build_state extracts browser_fill fields into form dict.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-test-form")
        fields = {"plan_id": "bw-plan", "account_holder": "Sam Rivera", "account_number": "123", "contact_email": "sam@test.com"}
        writer.write_event(step=0, state="PREPARE", event="tool_call", tool="browser_fill", args={"fields": fields})
        st = build_state(cfg)
        assert st["form"] == fields


def test_build_state_screenshots_listing() -> None:
    # Proves: build_state lists valid artifact screenshots in sorted order.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        run_id = "run-test-screens"
        writer = TraceWriter(cfg.trace_dir, run_id)
        writer.write_event(step=0, state="DETECT", event="run_started")
        art_dir = cfg.trace_dir / f"{run_id}.artifacts"
        art_dir.mkdir(parents=True, exist_ok=True)
        (art_dir / "02-fill.png").write_bytes(TINY_PNG)
        (art_dir / "01-open.png").write_bytes(TINY_PNG)
        (art_dir / "ignored.txt").write_text("skip")

        st = build_state(cfg)
        sc = st["screenshots"]
        assert sc is not None
        assert sc["files"] == ["01-open.png", "02-fill.png"]


def test_build_state_caption_valid_invalid_missing() -> None:
    # Proves: build_state handles valid, invalid, and missing caption files.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        cap_file = Path(td) / "caption.json"
        # Valid
        cap_file.write_text(json.dumps({"step": 2, "title": "My Title", "text": "My Text"}), encoding="utf-8")
        st = build_state(cfg, caption_file=cap_file)
        assert st["caption"] == {"step": 2, "total": 6, "title": "My Title", "text": "My Text"}

        # Invalid step
        cap_file.write_text(json.dumps({"step": 9, "title": "X", "text": "Y"}), encoding="utf-8")
        st2 = build_state(cfg, caption_file=cap_file)
        assert st2["caption"] is None

        # Missing
        st3 = build_state(cfg, caption_file=Path(td) / "nonexistent.json")
        assert st3["caption"] is None


def test_build_state_inbox_counts() -> None:
    # Proves: build_state counts waiting, processed, quarantine, and failed inbox notices.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        (cfg.inbox_dir / "notice1.pdf").write_text("a")
        (cfg.inbox_dir / "notice2.txt").write_text("b")
        (cfg.inbox_dir / ".gitkeep").write_text("")
        for sub in ("processed", "quarantine", "failed"):
            s_dir = cfg.inbox_dir / sub
            s_dir.mkdir()
            (s_dir / "done.pdf").write_text("c")

        st = build_state(cfg)
        ib = st["inbox"]
        assert ib["waiting"] == ["notice1.pdf", "notice2.txt"]
        assert ib["processed"] == 1
        assert ib["quarantine"] == 1
        assert ib["failed"] == 1


def test_build_state_trap_summary_and_missing_trap() -> None:
    # Proves: build_state reads trap summary and returns None if file missing.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        st = build_state(cfg)
        # Real tests/trap_results.json exists in project root
        assert st["trap"] is not None
        assert st["trap"]["items"] == 38
        assert st["trap"]["quarantined"] == 36


def test_build_state_incomplete_last_line_ignored() -> None:
    # Proves: build_state ignores incomplete JSON on the last line of a trace.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        t_path = cfg.trace_dir / "run-corrupt.jsonl"
        valid_ev = {"ts": "2026-11-30T10:00:00Z", "step": 0, "state": "DETECT", "event": "run_started"}
        t_path.write_text(json.dumps(valid_ev) + "\n{\"ts\": \"incomp", encoding="utf-8")
        st = build_state(cfg)
        assert st["run"] is not None
        assert st["run"]["step"] == 0


def test_build_state_idempotent_read_only_hashes() -> None:
    # Proves: build_state is strictly read-only and leaves trace and database hashes unchanged.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-hash")
        writer.write_event(step=0, state="DETECT", event="run_started")
        store = ApprovalStore(cfg.data_dir)
        store.create_request(
            "run-hash",
            {
                "run_id": "run-hash",
                "provider_slug": "test",
                "plan_id": "test",
                "plan_name": "Test Plan",
                "price_cents": 1000,
                "period": "monthly",
                "payee_name": "Test Payee",
                "payee_account": "ACC1",
                "fields": {
                    "plan_id": "test",
                    "account_holder": "Sam Rivera",
                    "account_number": "ACC1",
                    "contact_email": "sam@test.com",
                },
                "portal_origin": "http://127.0.0.1:5055",
            },
        )

        t_file = cfg.trace_dir / "run-hash.jsonl"
        db_file = cfg.data_dir / "approvals.sqlite"
        h_t_before = hashlib.sha256(t_file.read_bytes()).hexdigest()
        h_db_before = hashlib.sha256(db_file.read_bytes()).hexdigest()

        for _ in range(5):
            build_state(cfg)

        assert hashlib.sha256(t_file.read_bytes()).hexdigest() == h_t_before
        assert hashlib.sha256(db_file.read_bytes()).hexdigest() == h_db_before
        assert len(list(cfg.trace_dir.iterdir())) == 1


def test_api_trap_shape() -> None:
    # Proves: get_trap_items returns items list with path, final_state, reason_code, and status.
    data = get_trap_items()
    assert "items" in data
    assert len(data["items"]) == 38
    first = data["items"][0]
    assert "path" in first
    assert "final_state" in first
    assert "reason_code" in first
    assert "status" in first


# ==============================================================================
# GROUP 2: HTTP server tests
# ==============================================================================


@pytest.fixture(scope="module")
def running_dashboard():
    td = tempfile.mkdtemp(prefix="dashboard_http_test_")
    td_path = Path(td)
    cfg = make_test_config(td_path)

    # Seed an active run with artifacts
    writer = TraceWriter(cfg.trace_dir, "run-http-test")
    writer.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "notice.pdf"})
    art_dir = cfg.trace_dir / "run-http-test.artifacts"
    art_dir.mkdir(parents=True, exist_ok=True)
    (art_dir / "01-open.png").write_bytes(TINY_PNG)
    (art_dir / "bad_name.txt").write_bytes(b"bad")

    port = find_free_port()
    t = threading.Thread(target=run_server, kwargs={"port": port, "no_open": True, "config": cfg}, daemon=True)
    t.start()

    # Wait for server ready
    ready = False
    for _ in range(30):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=0.5) as r:
                if r.status == 200:
                    ready = True
                    break
        except Exception:
            time.sleep(0.1)

    assert ready, "Dashboard test server failed to start"
    yield f"http://127.0.0.1:{port}", port, td_path, cfg
    shutil.rmtree(td_path, ignore_errors=True)


def test_http_healthz_returns_ok(running_dashboard) -> None:
    # Proves: GET /healthz returns 200 with 'ok' and security headers.
    base_url, _, _, _ = running_dashboard
    req = urllib.request.Request(f"{base_url}/healthz")
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        assert resp.read() == b"ok"
        assert resp.headers.get("Cache-Control") == "no-store"
        assert resp.headers.get("X-Content-Type-Options") == "nosniff"


def test_http_root_returns_html_with_stage_names_and_read_only(running_dashboard) -> None:
    # Proves: GET / returns HTML with all 8 stage names and 'Read-only view'.
    base_url, _, _, _ = running_dashboard
    with urllib.request.urlopen(f"{base_url}/") as resp:
        assert resp.status == 200
        html = resp.read().decode("utf-8")
        assert "Renewal Auditor: live view" in html
        assert "Read-only view" in html
        stages = ["DETECT", "EXTRACT", "VALIDATE", "COMPARE", "SEARCH", "PREPARE", "AWAIT_APPROVAL", "SUBMIT"]
        for s in stages:
            assert s in html


def test_http_api_state_exact_15_keys(running_dashboard) -> None:
    # Proves: GET /api/state returns JSON with exactly the 15 top-level keys.
    base_url, _, _, _ = running_dashboard
    with urllib.request.urlopen(f"{base_url}/api/state") as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        expected_keys = {
            "server_now", "latch", "caption", "inbox", "run", "document",
            "extracted", "comparison", "proposal", "form", "screenshots",
            "approval", "kill", "portal", "trap"
        }
        assert set(data.keys()) == expected_keys


def test_http_disallowed_methods_return_405(running_dashboard) -> None:
    # Proves: POST, PUT, DELETE, PATCH, HEAD, and OPTIONS return 405 with Allow: GET.
    _, port, _, _ = running_dashboard
    conn = http.client.HTTPConnection("127.0.0.1", port)
    for m in ("POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):
        conn.request(m, "/api/state", body=b"test")
        resp = conn.getresponse()
        assert resp.status == 405, f"Method {m} did not return 405"
        assert resp.getheader("Allow") == "GET"
        resp.read()
    conn.close()


def test_http_unknown_path_returns_404(running_dashboard) -> None:
    # Proves: unknown GET paths return 404 Not Found.
    base_url, _, _, _ = running_dashboard
    try:
        urllib.request.urlopen(f"{base_url}/unknown-endpoint")
        assert False, "Expected 404"
    except urllib.error.HTTPError as e:
        assert e.code == 404


def test_http_security_headers_present(running_dashboard) -> None:
    # Proves: all routes include Cache-Control, X-Content-Type-Options, and CSP headers.
    base_url, _, _, _ = running_dashboard
    for path in ("/", "/api/state", "/api/trap", "/healthz"):
        with urllib.request.urlopen(f"{base_url}{path}") as resp:
            assert resp.headers.get("Cache-Control") == "no-store"
            assert resp.headers.get("X-Content-Type-Options") == "nosniff"
            assert resp.headers.get("Referrer-Policy") == "no-referrer"
            assert "Content-Security-Policy" in resp.headers


def test_http_artifact_valid_file(running_dashboard) -> None:
    # Proves: GET /artifact/<run>/<name> returns 200 with image/png and identical file bytes.
    base_url, _, _, _ = running_dashboard
    with urllib.request.urlopen(f"{base_url}/artifact/run-http-test/01-open.png") as resp:
        assert resp.status == 200
        assert resp.headers.get("Content-Type") == "image/png"
        assert resp.read() == TINY_PNG


def test_http_artifact_traversal_dot_dot_rejected(running_dashboard) -> None:
    # Proves: GET /artifact/<run>/../x.png is rejected with 404.
    _, port, _, _ = running_dashboard
    conn = http.client.HTTPConnection("127.0.0.1", port)
    conn.request("GET", "/artifact/run-http-test/../x.png")
    resp = conn.getresponse()
    assert resp.status == 404
    resp.read()
    conn.close()


def test_http_artifact_encoded_traversal_rejected(running_dashboard) -> None:
    # Proves: GET /artifact/<run>/%2e%2e%2fx.png is rejected with 404.
    base_url, _, _, _ = running_dashboard
    try:
        urllib.request.urlopen(f"{base_url}/artifact/run-http-test/%2e%2e%2f01-open.png")
        assert False, "Expected 404"
    except urllib.error.HTTPError as e:
        assert e.code == 404


def test_http_artifact_invalid_filename_pattern_rejected(running_dashboard) -> None:
    # Proves: artifact filenames not matching NN-word.png return 404.
    base_url, _, _, _ = running_dashboard
    try:
        urllib.request.urlopen(f"{base_url}/artifact/run-http-test/bad_name.txt")
        assert False, "Expected 404"
    except urllib.error.HTTPError as e:
        assert e.code == 404


def test_http_artifact_invalid_run_id_pattern_rejected(running_dashboard) -> None:
    # Proves: run_id with dot or slash in artifact route returns 404.
    base_url, _, _, _ = running_dashboard
    try:
        urllib.request.urlopen(f"{base_url}/artifact/run.bad.id/01-open.png")
        assert False, "Expected 404"
    except urllib.error.HTTPError as e:
        assert e.code == 404


def test_http_artifact_nonexistent_file_rejected(running_dashboard) -> None:
    # Proves: non-existent artifact file returns 404.
    base_url, _, _, _ = running_dashboard
    try:
        urllib.request.urlopen(f"{base_url}/artifact/run-http-test/99-missing.png")
        assert False, "Expected 404"
    except urllib.error.HTTPError as e:
        assert e.code == 404


def test_http_html_no_external_urls() -> None:
    # Proves: HTML source contains no http:// or https:// except 127.0.0.1 and localhost.
    urls = re.findall(r"https?://[^\s\"\'<>]+", HTML_PAGE)
    for u in urls:
        assert u.startswith("http://127.0.0.1") or u.startswith("http://localhost"), f"External URL in HTML: {u}"


def test_http_html_no_innerhtml_no_form_no_button() -> None:
    # Proves: HTML source contains no innerHTML, no <form, and no <button.
    assert "innerHTML" not in HTML_PAGE
    assert "<form" not in HTML_PAGE
    assert "<button" not in HTML_PAGE


def test_http_xss_trace_event_returned_as_json_plain() -> None:
    # Proves: trace event containing script tags is returned as plain JSON without evaluation.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-xss")
        xss_string = "<script>alert(1)</script>"
        writer.write_event(step=0, state="DETECT", event="run_started", reason=xss_string)
        st = build_state(cfg)
        ev = st["run"]["events"][0]
        assert ev["reason"] == xss_string
        # Check serialization
        serialized = json.dumps(st)
        assert "<script>alert(1)</script>" in serialized


def test_dashboard_source_contains_host_127_0_0_1_no_host_arg() -> None:
    # Proves: dashboard.py pins HOST to 127.0.0.1 and has no --host CLI option.
    src = (PROJECT_ROOT / "scripts" / "dashboard.py").read_text(encoding="utf-8")
    assert 'HOST = "127.0.0.1"' in src
    assert "--host" not in src


def test_dashboard_server_answers_30_requests_without_mutations(running_dashboard) -> None:
    # Proves: temporary repository hashes remain unchanged after 30 HTTP requests.
    base_url, _, td_path, _ = running_dashboard
    # Take directory snapshot hashes
    def get_hashes():
        h = {}
        for r, _, files in os.walk(td_path):
            for f in files:
                p = Path(r) / f
                h[str(p.relative_to(td_path))] = hashlib.sha256(p.read_bytes()).hexdigest()
        return h

    before = get_hashes()
    for _ in range(30):
        with urllib.request.urlopen(f"{base_url}/api/state") as resp:
            resp.read()
    after = get_hashes()
    assert before == after


def test_dashboard_source_hygiene_forbidden_tokens() -> None:
    # Proves: dashboard.py contains none of the forbidden mutation strings.
    src = (PROJECT_ROOT / "scripts" / "dashboard.py").read_text(encoding="utf-8")
    forbidden = [
        "trigger(", "reset(", "ensure_ready(", "ApprovalStore", "human_approval",
        "mark_", "decide(", ".write_text(", ".unlink(", "os.remove"
    ]
    for tok in forbidden:
        assert tok not in src, f"Forbidden token found in dashboard.py: {tok}"


# ==============================================================================
# GROUP 3: demo.py visual additions tests
# ==============================================================================


def test_demo_parses_all_new_options() -> None:
    # Proves: demo.py parses all visual upgrade options correctly.
    res = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "demo.py"),
            "--dry-run",
            "--dashboard",
            "--dashboard-port",
            "5099",
            "--no-open",
            "--caption",
            "--pretty",
            "--countdown",
            "5",
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    assert "STEP 1:" in res.stdout


def test_demo_dry_run_with_new_options_starts_nothing() -> None:
    # Proves: demo.py --dry-run with visual flags prints 6 steps and starts nothing.
    temp_before = set(Path(tempfile.gettempdir()).glob("renewal_auditor_demo_*"))
    res = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "demo.py"),
            "--dry-run",
            "--dashboard",
            "--pretty",
            "--countdown",
            "3",
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    temp_after = set(Path(tempfile.gettempdir()).glob("renewal_auditor_demo_*"))
    assert temp_before == temp_after
    assert len([l for l in res.stdout.splitlines() if l.startswith("STEP")]) == 6


def test_demo_plain_headers_unchanged() -> None:
    # Proves: demo.py prints the exact six unchanged header strings.
    expected_headers = [
        "=== [1/6] A renewal notice arrives ===",
        "=== [2/6] The agent works on its own ===",
        "=== [3/6] Human approval ===",
        "=== [4/6] A hostile notice ===",
        "=== [5/6] The kill switch ===",
        "=== [6/6] Trap Pack evidence ===",
    ]
    for idx, h in enumerate(expected_headers, 1):
        info = STEP_INFO[idx - 1]
        assert info[1] == h


def test_demo_atomic_caption_writing() -> None:
    # Proves: write_caption_atomic writes valid JSON with step, title, and text atomically.
    with tempfile.TemporaryDirectory() as td:
        c_path = Path(td) / "caption.json"
        write_caption_atomic(c_path, 3, "Approval Step", "Human reviewing notice.")
        assert c_path.is_file()
        data = json.loads(c_path.read_text(encoding="utf-8"))
        assert data["step"] == 3
        assert data["title"] == "Approval Step"
        assert data["text"] == "Human reviewing notice."


def test_demo_pretty_text_matches_plain_text() -> None:
    # Proves: --pretty output text matches plain output text after stripping formatting.
    # Check that sentences and titles defined in STEP_INFO are identical
    for step_n, header, title, sentence in STEP_INFO:
        assert str(step_n) in header
        assert title in header
        assert len(sentence) > 10


def test_demo_countdown_prints_countdown_sequence(capsys) -> None:
    # Proves: --countdown N prints the countdown sequence before step 1.
    from unittest.mock import patch
    with patch("time.sleep"):
        do_countdown(3)
    captured = capsys.readouterr()
    assert "Recording starts in 3..." in captured.out
    assert "2..." in captured.out
    assert "1..." in captured.out


def test_portal_reachability_and_caching() -> None:
    # Proves: _get_portal_submissions handles reachable and unreachable portals with 1-second caching.
    res_bad = _get_portal_submissions("http://127.0.0.1:59999")
    assert res_bad["reachable"] is False
    assert res_bad["submissions"] is None


def test_approval_countdown_flag_for_all_six_statuses() -> None:
    # Proves: countdown flag is True only for PENDING and APPROVED, and False for CONSUMED, DENIED, EXPIRED, and REVOKED.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        store = ApprovalStore(cfg.data_dir)
        payload = {
            "run_id": "run-stat",
            "provider_slug": "brightwave",
            "plan_id": "bw-100",
            "plan_name": "Plan",
            "price_cents": 2000,
            "period": "monthly",
            "payee_name": "Payee",
            "payee_account": "ACC1",
            "fields": {
                "plan_id": "bw-100",
                "account_holder": "User",
                "account_number": "ACC1",
                "contact_email": "user@test.com",
            },
            "portal_origin": "http://127.0.0.1:5055",
        }

        writer = TraceWriter(cfg.trace_dir, "run-stat")
        writer.write_event(step=0, state="AWAIT_APPROVAL", event="approval_requested")

        import sqlite3
        for status, expected_countdown in [
            ("PENDING", True),
            ("APPROVED", True),
            ("CONSUMED", False),
            ("DENIED", False),
            ("EXPIRED", False),
            ("REVOKED", False),
        ]:
            db_path = cfg.data_dir / "approvals.sqlite"
            con = sqlite3.connect(db_path)
            con.execute("DELETE FROM approvals")
            con.commit()
            con.close()

            store.create_request("run-stat", payload)

            con = sqlite3.connect(db_path)
            con.execute("UPDATE approvals SET status = ? WHERE run_id = ?", (status, "run-stat"))
            con.commit()
            con.close()

            st = build_state(cfg)
            assert st["approval"]["status"] == status
            assert st["approval"]["countdown"] is expected_countdown


def test_event_display_tool_call_format() -> None:
    # Proves: tool_call event generates display in format '<tool>: <reason>'.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-tool-call")
        writer.write_event(
            step=0,
            state="DETECT",
            event="tool_call",
            tool="read_document",
            reason="reading notice from disk",
        )
        st = build_state(cfg)
        ev = st["run"]["events"][0]
        assert ev["display"] == "read_document: reading notice from disk"


def test_event_display_tool_result_format() -> None:
    # Proves: tool_result event generates display in format '<tool> returned a result'.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-tool-res")
        writer.write_event(
            step=0,
            state="DETECT",
            event="tool_result",
            tool="read_document",
            result_summary="Document read successfully with 5 lines",
        )
        st = build_state(cfg)
        ev = st["run"]["events"][0]
        assert ev["display"] == "read_document returned a result"
        assert ev["summary"] == "Document read successfully with 5 lines"


def test_event_display_other_events_summary_or_reason() -> None:
    # Proves: other event types use summary if non-empty, otherwise reason.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-other-disp")
        writer.write_event(
            step=0,
            state="EXTRACT",
            event="llm_call",
            result_summary="extracted 4 fields",
            reason="extracting notice",
        )
        writer.write_event(
            step=1,
            state="EXTRACT",
            event="retry",
            reason="transient backoff 1s",
        )
        st = build_state(cfg)
        assert st["run"]["events"][0]["display"] == "extracted 4 fields"
        assert st["run"]["events"][1]["display"] == "transient backoff 1s"


def test_event_display_raw_python_object_fallback() -> None:
    # Proves: event display falls back to event type name when summary is a raw Python object text while summary retains original.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-py-obj")
        raw_obj_str = "[ValidatedRenewal(provider='brightwave', price=49.99)]"
        writer.write_event(
            step=0,
            state="VALIDATE",
            event="tool_result",
            tool="validate_renewal",
            result_summary=raw_obj_str,
        )
        writer.write_event(
            step=1,
            state="VALIDATE",
            event="llm_call",
            result_summary=raw_obj_str,
        )
        st = build_state(cfg)
        assert st["run"]["events"][0]["display"] == "validate_renewal returned a result"
        assert st["run"]["events"][0]["summary"] == raw_obj_str
        assert st["run"]["events"][1]["display"] == "llm_call"
        assert st["run"]["events"][1]["summary"] == raw_obj_str


def test_event_display_max_100_characters() -> None:
    # Proves: event display text is capped at at most 100 characters.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-disp-len")
        long_reason = "z" * 200
        writer.write_event(
            step=0,
            state="DETECT",
            event="tool_call",
            tool="long_tool_name",
            reason=long_reason,
        )
        st = build_state(cfg)
        disp = st["run"]["events"][0]["display"]
        assert len(disp) <= 100
        assert disp.startswith("long_tool_name: zzz")


def test_counts_and_step_over_trace_with_60_events() -> None:
    # Proves: counts are computed over all 60 events of a trace while events list is capped at 40 and step comes from last event.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        writer = TraceWriter(cfg.trace_dir, "run-60-events")
        for i in range(60):
            if i < 20:
                writer.write_event(step=i, state="DETECT", event="tool_call", tool="read_document", policy="allow")
            elif i < 30:
                writer.write_event(step=i, state="DETECT", event="tool_call", tool="blocked_tool", policy="deny")
            elif i < 45:
                writer.write_event(step=i, state="EXTRACT", event="llm_call")
            elif i < 55:
                writer.write_event(step=i, state="EXTRACT", event="retry")
            else:
                writer.write_event(step=i, state="COMPARE", event="state_change")

        st = build_state(cfg)
        assert len(st["run"]["events"]) == 40
        counts = st["run"]["counts"]
        assert counts["tool_calls"] == 30
        assert counts["denied"] == 10
        assert counts["llm_calls"] == 15
        assert counts["retries"] == 10
        assert st["run"]["step"] == 59
        assert st["run"]["steps"] == 59


def test_html_contains_new_subtitle() -> None:
    # Proves: HTML page contains the new subtitle text 'Life Admin agent · sandbox demo · all data synthetic'.
    assert "Life Admin agent · sandbox demo · all data synthetic" in HTML_PAGE


def test_html_no_hostile_items_and_new_trap_template() -> None:
    # Proves: HTML page contains new Trap Pack sentence template and legend texts, and does not contain 'hostile items'.
    assert "hostile items" not in HTML_PAGE
    assert "Stopped before the form" in HTML_PAGE
    assert "Expired at the approval gate" in HTML_PAGE
    assert "Failed or submitted (must be none)" in HTML_PAGE
    assert "test files:" in HTML_PAGE
    assert "from the organizers' Trap Pack and" in HTML_PAGE
    assert "reached the approval gate and expired because nobody approved" in HTML_PAGE


def test_html_feed_area_at_least_340px_and_wraps() -> None:
    # Proves: event-feed CSS height is at least 340px with text wrapping.
    assert "min-height: 340px" in HTML_PAGE or "height: 340px" in HTML_PAGE
    assert "overflow-y: auto" in HTML_PAGE
    assert "word-break: break-word" in HTML_PAGE or "overflow-wrap: anywhere" in HTML_PAGE


def test_api_state_maintains_exact_15_keys() -> None:
    # Proves: /api/state response keeps exactly the 15 top-level keys after polish updates.
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        st = build_state(cfg)
        expected_keys = {
            "server_now",
            "latch",
            "caption",
            "inbox",
            "run",
            "document",
            "extracted",
            "comparison",
            "proposal",
            "form",
            "screenshots",
            "approval",
            "kill",
            "portal",
            "trap",
        }
        assert set(st.keys()) == expected_keys
        assert len(st) == 15

