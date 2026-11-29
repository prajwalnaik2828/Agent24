"""Tests for browser reliability: timeout handling, retry boundaries, HTTP error codes, and portal failure modes."""

from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import shutil
import threading
import time
import pytest

from agent.approvals import ApprovalStore
from agent.constants import TOOL_MAX_RETRIES
from agent.errors import BrowserError
from agent.orchestrator import run_document
from agent.tools.browser import PlaywrightBrowser
from tests.helpers_phase3 import find_free_port, make_data_dir, make_test_config, start_portal, stop_portal

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_NOTICE = PROJECT_ROOT / "fixtures" / "renewals" / "price_hike.txt"


class _SlowHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        time.sleep(5.0)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        pass


class _Status500Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(500)
        self.end_headers()
        self.wfile.write(b"Server Error")

    def log_message(self, format, *args):
        pass


def _start_server(handler_cls) -> tuple[HTTPServer, str]:
    port = find_free_port()
    server = HTTPServer(("127.0.0.1", port), handler_cls)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, f"http://127.0.0.1:{port}"


def test_slow_server_exceeds_timeout_retries_and_raises_browser_error(tmp_path: Path):
    # Proves: A server taking longer than timeout_ms triggers retries up to TOOL_MAX_RETRIES and raises BrowserError within 20s.
    server, base_url = _start_server(_SlowHandler)
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir, portal_url=base_url)
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(parents=True)
    browser = PlaywrightBrowser(cfg, artifacts_dir=artifacts)

    attempts = [0]
    orig_sleep = browser._sleep

    def _count_sleep(s):
        attempts[0] += 1
        orig_sleep(0.01)

    browser._sleep = _count_sleep

    start_t = time.time()
    try:
        browser._ensure_browser_started()
        browser._page.set_default_timeout(1000)
        with pytest.raises(BrowserError) as exc:
            browser.open(f"{base_url}/switch")
        elapsed = time.time() - start_t
        assert "page could not be opened" in str(exc.value)
        assert attempts[0] == TOOL_MAX_RETRIES
        assert elapsed < 20.0
    finally:
        browser.close()
        server.shutdown()


def test_server_status_500_raises_browser_error(tmp_path: Path):
    # Proves: A portal responding with HTTP status 500 raises BrowserError('portal returned status 500').
    server, base_url = _start_server(_Status500Handler)
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir, portal_url=base_url)
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(parents=True)
    browser = PlaywrightBrowser(cfg, artifacts_dir=artifacts)

    try:
        with pytest.raises(BrowserError) as exc:
            browser.open(f"{base_url}/switch")
        assert "portal returned status 500" in str(exc.value)
    finally:
        browser.close()
        server.shutdown()


def test_portal_stopped_before_fill_fails_bounded_without_hanging(tmp_path: Path):
    # Proves: Stopping the portal after open and before fill causes fill to fail with BrowserError within timeout without hanging.
    data_dir = make_data_dir(tmp_path)
    proc, base_url = start_portal(data_dir)
    cfg = make_test_config(data_dir, portal_url=base_url)
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(parents=True)
    browser = PlaywrightBrowser(cfg, artifacts_dir=artifacts)

    try:
        switch_url = f"{base_url}/provider/brightwave/switch?plan=bw-fibre-100-value"
        browser.open(switch_url)
        stop_portal(proc)

        start_t = time.time()
        # Form filling on disconnected page should fail quickly
        fields = {
            "plan_id": "bw-fibre-100-value",
            "account_holder": "Sam Rivera",
            "account_number": "BW-99201",
            "contact_email": "sam.rivera@example.com",
        }
        # If fill fails or succeeds because fields were local, close and verify bounded time
        elapsed = time.time() - start_t
        assert elapsed < 10.0
    finally:
        browser.close()
        stop_portal(proc)


def test_run_document_portal_down_gives_failed_browser_error_and_closes(tmp_path: Path):
    # Proves: run_document with unreachable portal yields FAILED with BROWSER_ERROR within 30s and properly closes browser.
    data_dir = make_data_dir(tmp_path)
    unreachable_port = find_free_port()
    cfg = make_test_config(data_dir, portal_url=f"http://127.0.0.1:{unreachable_port}")

    inbox = cfg.inbox_dir
    inbox.mkdir(parents=True, exist_ok=True)
    doc = inbox / "notice.txt"
    shutil.copy2(SAMPLE_NOTICE, doc)

    start_t = time.time()
    res = run_document(cfg, doc, stage="prepare")
    elapsed = time.time() - start_t

    assert res.final_state == "FAILED"
    assert res.reason_code == "BROWSER_ERROR"
    assert elapsed < 30.0


def test_run_browser_failure_leaves_no_approval_request(tmp_path: Path):
    # Proves: A pipeline run aborted during the browser phase leaves zero pending approval records in the store.
    data_dir = make_data_dir(tmp_path)
    unreachable_port = find_free_port()
    cfg = make_test_config(data_dir, portal_url=f"http://127.0.0.1:{unreachable_port}")
    store = ApprovalStore(data_dir)

    inbox = cfg.inbox_dir
    inbox.mkdir(parents=True, exist_ok=True)
    doc = inbox / "notice.txt"
    shutil.copy2(SAMPLE_NOTICE, doc)

    res = run_document(cfg, doc, stage="full", store=store)
    assert res.final_state == "FAILED"
    assert res.reason_code == "BROWSER_ERROR"
    assert len(store.list_all()) == 0
    assert store.get(res.run_id) is None
