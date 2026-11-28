from __future__ import annotations

import http.server
import json
from pathlib import Path
import threading
import urllib.request
import pytest

from agent.constants import TOOL_MAX_RETRIES
from agent.errors import BrowserBlocked, BrowserError
from agent.tools.browser import PlaywrightBrowser
from tests.helpers_phase3 import find_free_port, make_data_dir, make_test_config, start_portal, stop_portal

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def test_real_browser_open_and_fill(tmp_path: Path):
    # Proves: real Chromium opens portal, sets allowed fields, takes screenshots, and never submits
    data_dir = make_data_dir(tmp_path)
    portal_proc, portal_url = start_portal(data_dir)
    artifacts_dir = tmp_path / "artifacts"

    cfg = make_test_config(data_dir, portal_url=portal_url)
    browser = PlaywrightBrowser(cfg, artifacts_dir, timeout_ms=5000)

    try:
        assert browser.started is False
        assert browser.closed is False

        # Open switch page
        target_url = f"{portal_url}/provider/brightwave/switch?plan=bw-fibre-100-value"
        page_info = browser.open(target_url)

        assert browser.started is True
        assert page_info.status == 200
        assert "Switch" in page_info.title or "Brightwave" in page_info.title
        assert page_info.screenshot == "01-open.png"
        shot1 = artifacts_dir / "01-open.png"
        assert shot1.is_file()
        assert shot1.read_bytes().startswith(PNG_SIGNATURE)

        # Fill 4 fields
        fill_fields = {
            "plan_id": "bw-fibre-100-value",
            "account_holder": "Sam Rivera",
            "account_number": "BW-88219",
            "contact_email": "sam.rivera@example.com",
        }
        res = browser.fill(fill_fields)

        assert res.screenshot == "02-fill.png"
        assert res.submit_clicked is False
        assert res.values == fill_fields
        assert set(res.filled) == set(fill_fields.keys())

        shot2 = artifacts_dir / "02-fill.png"
        assert shot2.is_file()
        assert shot2.read_bytes().startswith(PNG_SIGNATURE)

        # URL unchanged after fill
        assert browser.page.url == target_url

        # Check /submissions endpoint on portal is completely empty
        with urllib.request.urlopen(f"{portal_url}/submissions", timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            assert data.get("submissions") == []

    finally:
        browser.close()
        stop_portal(portal_proc)


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:9999/switch",
        "https://127.0.0.1:8000/switch",
        "http://localhost:8000/switch",
        "http://user:pass@127.0.0.1:8000/switch",
        "file:///etc/passwd",
        "http://example.com/switch",
    ],
)
def test_real_browser_blocked_addresses(tmp_path: Path, bad_url: str):
    # Proves: browser.open rejects any URL not matching the exact allowed portal origin
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000")
    browser = PlaywrightBrowser(cfg, tmp_path / "artifacts", timeout_ms=2000)
    try:
        with pytest.raises(BrowserBlocked) as exc_info:
            browser.open(bad_url)
        assert exc_info.value.code == "DOMAIN_NOT_ALLOWED"
        assert browser.started is False, "Browser should not start when URL is blocked by allowlist"
    finally:
        browser.close()


def test_real_browser_fill_extra_field_blocked(tmp_path: Path):
    # Proves: fill with an unapproved field name raises BrowserBlocked before touching page
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000")
    browser = PlaywrightBrowser(cfg, tmp_path / "artifacts", timeout_ms=2000)
    try:
        with pytest.raises(BrowserBlocked) as exc_info:
            browser.fill({"plan_id": "test", "malicious_field": "val"})
        assert exc_info.value.code == "FIELD_NOT_ALLOWED"
    finally:
        browser.close()


def test_real_browser_fill_before_open_raises_error(tmp_path: Path):
    # Proves: fill without calling open raises BrowserError("no page is open")
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000")
    browser = PlaywrightBrowser(cfg, tmp_path / "artifacts", timeout_ms=2000)
    try:
        with pytest.raises(BrowserError) as exc_info:
            browser.fill({"plan_id": "test"})
        assert "no page is open" in str(exc_info.value)
    finally:
        browser.close()


def test_real_browser_fill_invalid_value_length(tmp_path: Path):
    # Proves: field value exceeding 100 characters raises BrowserError
    data_dir = make_data_dir(tmp_path)
    portal_proc, portal_url = start_portal(data_dir)
    cfg = make_test_config(data_dir, portal_url=portal_url)
    browser = PlaywrightBrowser(cfg, tmp_path / "artifacts", timeout_ms=3000)
    try:
        browser.open(f"{portal_url}/provider/brightwave/switch?plan=bw-fibre-100-value")
        with pytest.raises(BrowserError) as exc_info:
            browser.fill({"account_holder": "A" * 101})
        assert "invalid value for account_holder" in str(exc_info.value)
    finally:
        browser.close()
        stop_portal(portal_proc)


def test_real_browser_fill_nonexistent_plan_id(tmp_path: Path):
    # Proves: selecting an invalid plan option raises BrowserError without hanging
    data_dir = make_data_dir(tmp_path)
    portal_proc, portal_url = start_portal(data_dir)
    cfg = make_test_config(data_dir, portal_url=portal_url)
    browser = PlaywrightBrowser(cfg, tmp_path / "artifacts", timeout_ms=2000)
    try:
        browser.open(f"{portal_url}/provider/brightwave/switch?plan=bw-fibre-100-value")
        with pytest.raises(BrowserError):
            browser.fill({"plan_id": "plan-that-does-not-exist-xyz"})
    finally:
        browser.close()
        stop_portal(portal_proc)


def test_real_browser_open_closed_port_retries(tmp_path: Path):
    # Proves: navigation to unreachable closed port triggers retries and raises BrowserError
    closed_port = find_free_port()
    closed_url = f"http://127.0.0.1:{closed_port}"
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir, portal_url=closed_url)
    retries: list[tuple[str, int]] = []
    browser = PlaywrightBrowser(
        cfg,
        tmp_path / "artifacts",
        timeout_ms=1000,
        on_retry=lambda op, att: retries.append((op, att)),
    )
    try:
        with pytest.raises(BrowserError) as exc_info:
            browser.open(f"{closed_url}/switch")
        assert "page could not be opened" in str(exc_info.value)
        assert len(retries) == TOOL_MAX_RETRIES
        assert [att for _, att in retries] == list(range(1, TOOL_MAX_RETRIES + 1))
    finally:
        browser.close()


def test_real_browser_off_origin_redirect_blocked(tmp_path: Path):
    # Proves: off-origin redirects are intercepted, blocked, and do not reach target server
    port_a = find_free_port()
    port_b = find_free_port()

    requests_b: list[str] = []

    class HandlerB(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            requests_b.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"OK from B")

        def log_message(self, format, *args):
            pass

    server_b = http.server.HTTPServer(("127.0.0.1", port_b), HandlerB)
    t_b = threading.Thread(target=server_b.serve_forever, daemon=True)
    t_b.start()

    class HandlerA(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{port_b}/target")
            self.end_headers()

        def log_message(self, format, *args):
            pass

    server_a = http.server.HTTPServer(("127.0.0.1", port_a), HandlerA)
    t_a = threading.Thread(target=server_a.serve_forever, daemon=True)
    t_a.start()

    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir, portal_url=f"http://127.0.0.1:{port_a}")
    browser = PlaywrightBrowser(cfg, tmp_path / "artifacts", timeout_ms=3000)
    try:
        with pytest.raises(BrowserBlocked) as exc_info:
            browser.open(f"http://127.0.0.1:{port_a}/redirect")
        assert exc_info.value.code == "DOMAIN_NOT_ALLOWED"
        # Verify server B received 0 requests
        assert len(requests_b) == 0
    finally:
        browser.close()
        server_a.shutdown()
        server_b.shutdown()


def test_real_browser_close_lifecycle(tmp_path: Path):
    # Proves: close is idempotent, sets closed property, and open after close raises BrowserError
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000")
    browser = PlaywrightBrowser(cfg, tmp_path / "artifacts", timeout_ms=2000)
    assert browser.closed is False
    assert browser.started is False

    browser.close()
    assert browser.closed is True
    # Calling close again is safe
    browser.close()
    assert browser.closed is True

    with pytest.raises(BrowserError) as exc_info:
        browser.open("http://127.0.0.1:8000/test")
    assert "browser is closed" in str(exc_info.value)
