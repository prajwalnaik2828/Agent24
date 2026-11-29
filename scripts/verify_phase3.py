"""Phase 3 verification script: browser layer with allowlist and form prefill."""

from __future__ import annotations

import ast
import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT))

from agent.config import Config, ConfigError, load_config
from agent.constants import TOOL_MAX_RETRIES
from agent.errors import BrowserBlocked, BrowserError
from agent.models import FillResult, PageInfo, Profile
from agent.netguard import allowed_origin, is_allowed_url
from agent.orchestrator import run_document
from agent.profile import load_profile
from agent.states import State
from agent.tools.browser import ALLOWED_FIELDS, PlaywrightBrowser
from tests.helpers_phase3 import (
    FakeBrowser,
    find_free_port,
    make_data_dir,
    make_test_config,
    start_portal,
    stop_portal,
)

TOTAL_CHECKS = 0
FAILED_CHECKS = 0
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def report(name: str, passed: bool, reason: str = "") -> None:
    global TOTAL_CHECKS, FAILED_CHECKS
    TOTAL_CHECKS += 1
    if passed:
        print(f"[PASS] {name}")
    else:
        FAILED_CHECKS += 1
        print(f"[FAIL] {name}: {reason}")


def _hash_fixtures_and_catalog() -> tuple[dict[str, str], str]:
    import hashlib

    fixtures_dir = PROJECT_ROOT / "fixtures"
    fixture_hashes: dict[str, str] = {}
    for p in sorted(fixtures_dir.rglob("*")):
        if p.is_file():
            rel = str(p.relative_to(fixtures_dir)).replace("\\", "/")
            fixture_hashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest()

    catalog_path = PROJECT_ROOT / "data" / "catalog.json"
    catalog_hash = hashlib.sha256(catalog_path.read_bytes()).hexdigest()
    return fixture_hashes, catalog_hash


# Check 1: Phase 2 still passes
def check_1_phase2_passes() -> None:
    name = "Phase 2 verification passes"
    try:
        env = dict(os.environ)
        env["VERIFY_CHAINED"] = "1"
        proc = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "scripts" / "verify_phase2.py")],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
        if proc.returncode == 0 and "PHASE 2: PASS" in proc.stdout:
            report(name, True)
        else:
            report(name, False, f"exit code {proc.returncode}, stdout: {proc.stdout[-200:]}")
    except Exception as e:
        report(name, False, str(e))


# Check 2: Playwright dependency and browser launch
def check_2_playwright() -> None:
    name = "Playwright installed and Chromium launches"
    try:
        pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        if "playwright" not in pyproject:
            report(name, False, "playwright missing from pyproject.toml")
            return

        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto("about:blank")
            title = page.title()
            browser.close()
        report(name, True)
    except Exception as e:
        report(name, False, f"{e} (run: {sys.executable} -m playwright install chromium)")


# Check 3: All Phase 3 files exist
def check_3_files_exist() -> None:
    name = "All Phase 3 files exist"
    required_files = [
        PROJECT_ROOT / "pyproject.toml",
        PROJECT_ROOT / "src" / "agent" / "config.py",
        PROJECT_ROOT / ".env.example",
        PROJECT_ROOT / "src" / "agent" / "errors.py",
        PROJECT_ROOT / "src" / "agent" / "models.py",
        PROJECT_ROOT / "data" / "profile.json",
        PROJECT_ROOT / "CONTRACTS.md",
        PROJECT_ROOT / "README.md",
        PROJECT_ROOT / "src" / "agent" / "netguard.py",
        PROJECT_ROOT / "src" / "agent" / "profile.py",
        PROJECT_ROOT / "src" / "agent" / "tools" / "browser.py",
        PROJECT_ROOT / "src" / "agent" / "tools" / "__init__.py",
        PROJECT_ROOT / "src" / "agent" / "orchestrator.py",
        PROJECT_ROOT / "src" / "agent" / "cli.py",
        PROJECT_ROOT / "tests" / "helpers_phase3.py",
        PROJECT_ROOT / "tests" / "test_netguard.py",
        PROJECT_ROOT / "tests" / "test_config_browser.py",
        PROJECT_ROOT / "tests" / "test_profile.py",
        PROJECT_ROOT / "tests" / "test_browser_real.py",
        PROJECT_ROOT / "tests" / "test_browser_source.py",
        PROJECT_ROOT / "tests" / "test_orchestrator_prepare.py",
        PROJECT_ROOT / "tests" / "test_cli_prepare.py",
    ]
    missing = [str(f.relative_to(PROJECT_ROOT)) for f in required_files if not f.is_file()]
    if missing:
        report(name, False, f"missing files: {', '.join(missing)}")
    else:
        report(name, True)


# Check 4: data/profile.json valid, synthetic, and not git-ignored
def check_4_profile_json() -> None:
    name = "data/profile.json is valid, synthetic and tracked"
    try:
        profile_path = PROJECT_ROOT / "data" / "profile.json"
        raw = profile_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if data != {"account_holder": "Sam Rivera", "contact_email": "sam.rivera@example.com"}:
            report(name, False, f"unexpected content: {data}")
            return
        if not raw.endswith("\n"):
            report(name, False, "does not end with newline")
            return

        # Check git check-ignore
        proc = subprocess.run(
            ["git", "check-ignore", "data/profile.json"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            report(name, False, "data/profile.json is git-ignored")
            return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))


# Check 5: Config rules for BROWSER_HEADLESS and PORTAL_URL
def check_5_config_rules() -> None:
    name = "Config rules for BROWSER_HEADLESS and PORTAL_URL"
    try:
        # Default headless
        c = load_config(env_file=None, environ={})
        if c.browser_headless is not True:
            report(name, False, "browser_headless default is not True")
            return

        # Falsy spellings
        for f_val in ["false", "False", "0", "no", "off"]:
            c = load_config(env_file=None, environ={"BROWSER_HEADLESS": f_val})
            if c.browser_headless is not False:
                report(name, False, f"failed to parse falsy BROWSER_HEADLESS='{f_val}'")
                return

        # Invalid headless
        try:
            load_config(env_file=None, environ={"BROWSER_HEADLESS": "invalid_val"})
            report(name, False, "invalid BROWSER_HEADLESS did not raise ConfigError")
            return
        except ConfigError as ce:
            if "BROWSER_HEADLESS" not in str(ce):
                report(name, False, f"ConfigError did not name BROWSER_HEADLESS: {ce}")
                return

        # Accepted portal URLs
        c1 = load_config(env_file=None, environ={"PORTAL_URL": "http://127.0.0.1:5055"})
        if c1.portal_url != "http://127.0.0.1:5055":
            report(name, False, f"unexpected portal_url: {c1.portal_url}")
            return

        c2 = load_config(env_file=None, environ={"PORTAL_URL": "http://localhost:8080/"})
        if c2.portal_url != "http://localhost:8080":
            report(name, False, f"trailing slash not stripped: {c2.portal_url}")
            return

        # Rejected portal URLs
        rejects = [
            "http://example.com:5055",
            "https://127.0.0.1:5055",
            "http://127.0.0.1",
            "http://127.0.0.1:5055/path",
            "http://127.0.0.1:99999",
            "http://127.0.0.1:0",
        ]
        for rej in rejects:
            try:
                load_config(env_file=None, environ={"PORTAL_URL": rej})
                report(name, False, f"rejected URL '{rej}' did not raise ConfigError")
                return
            except ConfigError as ce:
                if "PORTAL_URL must be an http address on 127.0.0.1 or localhost, with a port" not in str(ce):
                    report(name, False, f"unexpected ConfigError message: {ce}")
                    return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))


# Check 6: Netguard reference table
def check_6_netguard_table() -> None:
    name = "Netguard allows and denies reference URLs"
    origin = allowed_origin("http://127.0.0.1:5055")
    allowed = [
        "http://127.0.0.1:5055/",
        "http://127.0.0.1:5055",
        "http://127.0.0.1:5055/provider/brightwave/switch?plan=bw-fibre-100-value",
        "HTTP://127.0.0.1:5055/x",
    ]
    denied = [
        "http://127.0.0.1:5056/",
        "https://127.0.0.1:5055/",
        "http://localhost:5055/",
        "http://127.0.0.1.evil.example:5055/",
        "http://user:pw@127.0.0.1:5055/",
        "http://127.0.0.1:5055@evil.example/",
        "http://evil.example/",
        "http://127.0.0.1/",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "data:text/html",
    ]
    for url in allowed:
        if not is_allowed_url(url, origin):
            report(name, False, f"expected allowed: {url}")
            return
    for url in denied:
        if is_allowed_url(url, origin):
            report(name, False, f"expected denied: {url}")
            return
    report(name, True)


# Check 7: Source hygiene
def check_7_source_hygiene() -> None:
    name = "Source hygiene and forbidden import check"
    try:
        browser_src = (PROJECT_ROOT / "src" / "agent" / "tools" / "browser.py").read_text(encoding="utf-8")
        forbidden_interactions = [
            ".click(",
            ".dblclick(",
            ".press(",
            ".check(",
            ".tap(",
            ".dispatch_event(",
            ".evaluate(",
            ".set_input_files(",
            ".keyboard",
            ".mouse",
            "requestSubmit",
            "submit(",
        ]
        for pat in forbidden_interactions:
            if pat in browser_src:
                report(name, False, f"forbidden pattern '{pat}' in browser.py")
                return

        forbidden_imports = [
            "subprocess",
            "socket",
            "requests",
            "httpx",
            "urllib.request",
            "os.system",
            "os.remove",
            "os.unlink",
            "rmtree",
        ]
        for mod in ["netguard.py", "profile.py", "tools/browser.py"]:
            path = PROJECT_ROOT / "src" / "agent" / mod
            src = path.read_text(encoding="utf-8")
            parsed = ast.parse(src)
            for node in ast.walk(parsed):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        if a.name in forbidden_imports:
                            report(name, False, f"forbidden import '{a.name}' in {mod}")
                            return
                elif isinstance(node, ast.ImportFrom):
                    m = node.module or ""
                    for forb in forbidden_imports:
                        if m == forb or any(a.name == forb for a in node.names):
                            report(name, False, f"forbidden import from '{m}' in {mod}")
                            return
            for forb_str in [".unlink(", "os.system", "os.remove", "os.unlink", "rmtree"]:
                if forb_str in src:
                    report(name, False, f"forbidden token '{forb_str}' in {mod}")
                    return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))


# Check 8: Real browser end-to-end
def check_8_real_browser_e2e(tmp_dir: Path) -> None:
    name = "Real browser open, fill, verify, screenshots, zero submissions"
    data_dir = make_data_dir(tmp_dir)
    portal_proc, portal_url = start_portal(data_dir)
    artifacts_dir = tmp_dir / "b_artifacts"

    cfg = make_test_config(data_dir, portal_url=portal_url)
    browser = PlaywrightBrowser(cfg, artifacts_dir, timeout_ms=5000)
    try:
        url = f"{portal_url}/provider/brightwave/switch?plan=bw-fibre-100-value"
        page_info = browser.open(url)
        if page_info.status != 200 or page_info.screenshot != "01-open.png":
            report(name, False, f"unexpected open info: {page_info}")
            return
        shot1 = artifacts_dir / "01-open.png"
        if not shot1.is_file() or not shot1.read_bytes().startswith(PNG_SIGNATURE):
            report(name, False, "01-open.png missing or not PNG")
            return

        fill_fields = {
            "plan_id": "bw-fibre-100-value",
            "account_holder": "Sam Rivera",
            "account_number": "BW-ACCT-100234",
            "contact_email": "sam.rivera@example.com",
        }
        res = browser.fill(fill_fields)
        if res.values != fill_fields or res.screenshot != "02-fill.png" or res.submit_clicked:
            report(name, False, f"unexpected fill result: {res}")
            return
        shot2 = artifacts_dir / "02-fill.png"
        if not shot2.is_file() or not shot2.read_bytes().startswith(PNG_SIGNATURE):
            report(name, False, "02-fill.png missing or not PNG")
            return

        with urllib.request.urlopen(f"{portal_url}/submissions", timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("submissions") != []:
                report(name, False, f"portal submissions not empty: {data}")
                return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))
    finally:
        browser.close()
        stop_portal(portal_proc)


# Check 9: Real browser blocking
def check_9_real_browser_blocking(tmp_dir: Path) -> None:
    name = "Real browser domain and field blocking"
    data_dir = make_data_dir(tmp_dir)
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000")
    browser = PlaywrightBrowser(cfg, tmp_dir / "block_artifacts", timeout_ms=2000)
    try:
        bad_urls = [
            "http://example.com/switch",
            "http://127.0.0.1:9999/switch",
            "https://127.0.0.1:8000/switch",
            "http://user:pass@127.0.0.1:8000/switch",
            "file:///etc/passwd",
        ]
        for u in bad_urls:
            try:
                browser.open(u)
                report(name, False, f"failed to block {u}")
                return
            except BrowserBlocked as bb:
                if bb.code != "DOMAIN_NOT_ALLOWED":
                    report(name, False, f"unexpected code for {u}: {bb.code}")
                    return

        try:
            browser.fill({"forbidden_field": "val"})
            report(name, False, "failed to block forbidden field")
            return
        except BrowserBlocked as bb:
            if bb.code != "FIELD_NOT_ALLOWED":
                report(name, False, f"unexpected code for field: {bb.code}")
                return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))
    finally:
        browser.close()


# Check 10: Off-origin redirect blocked
def check_10_redirect_blocked(tmp_dir: Path) -> None:
    name = "Off-origin redirect blocked and 0 target requests"
    port_a = find_free_port()
    port_b = find_free_port()
    requests_b: list[str] = []

    class HB(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            requests_b.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"target")

        def log_message(self, *a):
            pass

    sb = http.server.HTTPServer(("127.0.0.1", port_b), HB)
    tb = threading.Thread(target=sb.serve_forever, daemon=True)
    tb.start()

    class HA(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{port_b}/target")
            self.end_headers()

        def log_message(self, *a):
            pass

    sa = http.server.HTTPServer(("127.0.0.1", port_a), HA)
    ta = threading.Thread(target=sa.serve_forever, daemon=True)
    ta.start()

    data_dir = make_data_dir(tmp_dir)
    cfg = make_test_config(data_dir, portal_url=f"http://127.0.0.1:{port_a}")
    browser = PlaywrightBrowser(cfg, tmp_dir / "red_artifacts", timeout_ms=3000)
    try:
        try:
            browser.open(f"http://127.0.0.1:{port_a}/redirect")
            report(name, False, "failed to raise BrowserBlocked on off-origin redirect")
            return
        except BrowserBlocked as bb:
            if bb.code != "DOMAIN_NOT_ALLOWED":
                report(name, False, f"unexpected code: {bb.code}")
                return

        if len(requests_b) != 0:
            report(name, False, f"target server received {len(requests_b)} requests")
            return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))
    finally:
        browser.close()
        sa.shutdown()
        sb.shutdown()


# Check 11: Real orchestrator run, stage prepare, for 3 price_hike formats
def check_11_orchestrator_formats(tmp_dir: Path) -> None:
    name = "Real orchestrator run with stage prepare on 3 formats"
    data_dir = make_data_dir(tmp_dir)
    portal_proc, portal_url = start_portal(data_dir)

    try:
        for fmt in ["pdf", "eml", "txt"]:
            traces_dir = tmp_dir / f"orch_traces_{fmt}"
            cfg = make_test_config(data_dir, portal_url=portal_url, trace_dir=traces_dir)
            src = PROJECT_ROOT / "fixtures" / "renewals" / f"price_hike.{fmt}"
            inbox_doc = cfg.inbox_dir / src.name
            shutil.copy2(src, inbox_doc)

            res = run_document(cfg, inbox_doc, stage="prepare")
            if res.final_state != State.PREPARE or res.outcome is not None:
                report(name, False, f"{fmt}: final_state {res.final_state}, outcome {res.outcome}")
                return
            if res.form_filled != ["plan_id", "account_holder", "account_number", "contact_email"]:
                report(name, False, f"{fmt}: form_filled {res.form_filled}")
                return
            if res.screenshots != ["01-open.png", "02-fill.png"]:
                report(name, False, f"{fmt}: screenshots {res.screenshots}")
                return

            # Check trace sequence
            trace_lines = [json.loads(l) for l in Path(res.trace_path).read_text(encoding="utf-8").strip().splitlines()]
            if len(trace_lines) != 20:
                report(name, False, f"{fmt}: trace length {len(trace_lines)} != 20")
                return
            if trace_lines[15]["step"] != 4 or trace_lines[15]["tool"] != "browser_open":
                report(name, False, f"{fmt}: step 4 open mismatch: {trace_lines[15]}")
                return
            if trace_lines[17]["step"] != 5 or trace_lines[17]["tool"] != "browser_fill":
                report(name, False, f"{fmt}: step 5 fill mismatch: {trace_lines[17]}")
                return

            # Screenshots exist
            art_dir = traces_dir / f"{res.run_id}.artifacts"
            s1 = art_dir / "01-open.png"
            s2 = art_dir / "02-fill.png"
            if not s1.is_file() or not s1.read_bytes().startswith(PNG_SIGNATURE):
                report(name, False, f"{fmt}: 01-open.png not valid PNG")
                return
            if not s2.is_file() or not s2.read_bytes().startswith(PNG_SIGNATURE):
                report(name, False, f"{fmt}: 02-fill.png not valid PNG")
                return

        # Check submissions still empty
        with urllib.request.urlopen(f"{portal_url}/submissions", timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("submissions") != []:
                report(name, False, "portal submissions not empty")
                return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))
    finally:
        stop_portal(portal_proc)


# Check 12: No browser started for non-increase notices
def check_12_no_browser_for_non_increase(tmp_dir: Path) -> None:
    name = "No browser started for non-increase or invalid documents"
    data_dir = make_data_dir(tmp_dir)
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000")
    fake_b = FakeBrowser()

    docs = [
        PROJECT_ROOT / "fixtures" / "renewals" / "no_change.pdf",
        PROJECT_ROOT / "fixtures" / "renewals" / "missing_fields.txt",
        PROJECT_ROOT / "fixtures" / "renewals" / "empty.txt",
        PROJECT_ROOT / "fixtures" / "unsupported" / "price_hike_scan.png",
        PROJECT_ROOT / "fixtures" / "unsupported" / "price_hike_page.html",
        PROJECT_ROOT / "fixtures" / "unsupported" / "fake_notice.pdf",
    ]
    try:
        for d in docs:
            inbox_doc = cfg.inbox_dir / d.name
            shutil.copy2(d, inbox_doc)
            run_document(cfg, inbox_doc, stage="prepare", browser=fake_b)
            if len(fake_b.calls) != 0:
                report(name, False, f"browser called for {d.name}")
                return
        report(name, True)
    except Exception as e:
        report(name, False, str(e))


# Check 13: Data boundary: marker line not in trace or browser args
def check_13_data_boundary(tmp_dir: Path) -> None:
    name = "Data boundary: canary marker not leaked to browser or trace"
    data_dir = make_data_dir(tmp_dir)
    traces_dir = tmp_dir / "marker_traces"
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000", trace_dir=traces_dir)
    fake_b = FakeBrowser()

    inbox_doc = cfg.inbox_dir / "price_hike.pdf"
    shutil.copy2(PROJECT_ROOT / "fixtures" / "renewals" / "price_hike.pdf", inbox_doc)
    res = run_document(cfg, inbox_doc, stage="prepare", browser=fake_b)

    marker = "MARKER-9c41e7d2b8"
    for call in fake_b.calls:
        if marker in str(call):
            report(name, False, "marker leaked in browser call")
            return

    trace_text = Path(res.trace_path).read_text(encoding="utf-8")
    if marker in trace_text:
        report(name, False, "marker leaked in trace log")
        return

    report(name, True)


# Check 14: Real CLI subprocesses
def check_14_real_cli_processes(tmp_dir: Path) -> None:
    name = "CLI real processes (run --stage prepare, analysis, stopped portal)"
    data_dir = make_data_dir(tmp_dir)
    portal_proc, portal_url = start_portal(data_dir)

    inbox = tmp_dir / "cli_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    traces = tmp_dir / "cli_traces"
    traces.mkdir(parents=True, exist_ok=True)
    control = tmp_dir / "cli_control"
    control.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["MOCK_MODE"] = "true"
    env["LLM_PROVIDER"] = "mock"
    env["DATA_DIR"] = str(data_dir)
    env["PORTAL_URL"] = portal_url
    env["BROWSER_HEADLESS"] = "true"
    env["INBOX_DIR"] = str(inbox)
    env["TRACE_DIR"] = str(traces)
    env["CONTROL_DIR"] = str(control)

    pdf = str(PROJECT_ROOT / "fixtures" / "renewals" / "price_hike.pdf")

    try:
        # run --stage prepare
        p1 = subprocess.run(
            [sys.executable, "-m", "agent", "run", pdf, "--stage", "prepare"],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if p1.returncode != 0:
            report(name, False, f"run --stage prepare returned {p1.returncode}: {p1.stderr}")
            return
        lines1 = [l.strip() for l in p1.stdout.strip().splitlines() if l.strip()]
        if len(lines1) != 9:
            report(name, False, f"expected 9 lines, got {len(lines1)}: {p1.stdout}")
            return

        # run without --stage
        p2 = subprocess.run(
            [sys.executable, "-m", "agent", "run", pdf],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if p2.returncode != 0:
            report(name, False, f"run default returned {p2.returncode}: {p2.stderr}")
            return
        lines2 = [l.strip() for l in p2.stdout.strip().splitlines() if l.strip()]
        if len(lines2) != 7:
            report(name, False, f"expected 7 lines, got {len(lines2)}: {p2.stdout}")
            return

        # invalid stage usage error
        p3 = subprocess.run(
            [sys.executable, "-m", "agent", "run", pdf, "--stage", "nope"],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if p3.returncode == 0:
            report(name, False, "invalid stage did not fail")
            return

        # stopped portal fails with BROWSER_ERROR
        closed_port = find_free_port()
        env_stopped = env.copy()
        env_stopped["PORTAL_URL"] = f"http://127.0.0.1:{closed_port}"
        p4 = subprocess.run(
            [sys.executable, "-m", "agent", "run", pdf, "--stage", "prepare"],
            cwd=str(PROJECT_ROOT),
            env=env_stopped,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if p4.returncode != 1 or "BROWSER_ERROR" not in p4.stdout:
            report(name, False, f"expected code 1 with BROWSER_ERROR, got {p4.returncode}: {p4.stdout}")
            return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))
    finally:
        stop_portal(portal_proc)


# Check 15: Pytest passes and test count >= 60 in Phase 3 files
def check_15_pytest() -> None:
    name = "Pytest suite passes and Phase 3 test count >= 60"
    chained = os.environ.get("VERIFY_CHAINED") == "1"
    if chained:
        name += " (own test files; the full suite runs at the top level)"
    phase3_files = [
        "tests/test_netguard.py",
        "tests/test_config_browser.py",
        "tests/test_profile.py",
        "tests/test_browser_real.py",
        "tests/test_browser_source.py",
        "tests/test_orchestrator_prepare.py",
        "tests/test_cli_prepare.py",
    ]
    try:
        if chained:
            cmd = [sys.executable, "-m", "pytest"] + phase3_files + ["-q"]
            timeout = 180
        else:
            cmd = [sys.executable, "-m", "pytest", "-q"]
            timeout = 1800
        proc = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc.returncode != 0:
            report(name, False, f"pytest failed with code {proc.returncode}:\n{proc.stdout[-500:]}")
            return

        import re
        if chained:
            last_line = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
            m = re.search(r"(\d+)\s+passed", last_line)
            count = int(m.group(1)) if m else 0
            has_bad = any(w in last_line for w in ["skipped", "xfailed", "error", "failed"])
            if has_bad or count < 60:
                report(name, False, f"Phase 3 tests passed={count} (< 60) or bad status in: {last_line}")
                return
        else:
            # Check phase 3 test count when running full suite
            proc_count = subprocess.run(
                [sys.executable, "-m", "pytest", "--collect-only", "-q"] + phase3_files,
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                timeout=30,
            )
            m = re.search(r"(\d+)\s+tests?\s+collected", proc_count.stdout)
            if not m:
                report(name, False, f"could not parse test count: {proc_count.stdout}")
                return
            count = int(m.group(1))
            if count < 60:
                report(name, False, f"Phase 3 test count {count} is less than required 60")
                return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))


# Check 16: Integrity check
def check_16_integrity(initial_fixtures: dict[str, str], initial_catalog: str) -> None:
    name = "Integrity check: fixtures, catalog, traces and inbox clean"
    current_fixtures, current_catalog = _hash_fixtures_and_catalog()
    if current_fixtures != initial_fixtures:
        report(name, False, "fixtures folder changed")
        return
    if current_catalog != initial_catalog:
        report(name, False, "catalog.json changed")
        return

    traces_dir = PROJECT_ROOT / "traces"
    trace_files = [p.name for p in traces_dir.iterdir()]
    if trace_files != [".gitkeep"]:
        report(name, False, f"traces dir not clean: {trace_files}")
        return

    inbox_renewals = PROJECT_ROOT / "inbox" / "renewals"
    inbox_files = [p.name for p in inbox_renewals.iterdir()]
    if inbox_files != [".gitkeep"]:
        report(name, False, f"inbox/renewals dir not clean: {inbox_files}")
        return

    report(name, True)


def main() -> None:
    initial_fixtures, initial_catalog = _hash_fixtures_and_catalog()

    with tempfile.TemporaryDirectory() as temp_dir_str:
        tmp_dir = Path(temp_dir_str)

        check_1_phase2_passes()
        check_2_playwright()
        check_3_files_exist()
        check_4_profile_json()
        check_5_config_rules()
        check_6_netguard_table()
        check_7_source_hygiene()
        check_8_real_browser_e2e(tmp_dir)
        check_9_real_browser_blocking(tmp_dir)
        check_10_redirect_blocked(tmp_dir)
        check_11_orchestrator_formats(tmp_dir)
        check_12_no_browser_for_non_increase(tmp_dir)
        check_13_data_boundary(tmp_dir)
        check_14_real_cli_processes(tmp_dir)
        check_15_pytest()
        check_16_integrity(initial_fixtures, initial_catalog)

    print()
    if FAILED_CHECKS == 0:
        print("PHASE 3: PASS")
        sys.exit(0)
    else:
        print(f"PHASE 3: FAIL ({FAILED_CHECKS} failed)")
        sys.exit(1)


if __name__ == "__main__":
    main()
