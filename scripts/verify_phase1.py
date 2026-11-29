"""Phase 1 verification script running comprehensive compliance checks."""

from email import policy
import email
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT))

TOTAL_CHECKS = 0
FAILED_CHECKS = 0

ALLOWED_DOMAINS = {
    "example.com",
    "brightwave.example",
    "kestrel.example",
    "harborline.example",
}


def report(name: str, passed: bool, reason: str = "") -> None:
    global TOTAL_CHECKS, FAILED_CHECKS
    TOTAL_CHECKS += 1
    if passed:
        print(f"[PASS] {name}")
    else:
        FAILED_CHECKS += 1
        print(f"[FAIL] {name}: {reason}")


def check_1_phase0_passes() -> None:
    name = "Phase 0 still passes"
    try:
        p0_script = PROJECT_ROOT / "scripts/verify_phase0.py"
        env = dict(os.environ)
        env["VERIFY_CHAINED"] = "1"
        res = subprocess.run(
            [sys.executable, str(p0_script)],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and "PHASE 0: PASS" in res.stdout:
            report(name, True)
        else:
            report(name, False, f"Phase 0 verify failed (code {res.returncode}): {res.stdout.strip()}")
    except Exception as e:
        report(name, False, str(e))


def check_2_dependencies_and_pytest_path() -> None:
    name = "Dependencies listed, importable, and pytest pythonpath includes src and ."
    try:
        pyproj = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        for dep in ("flask>=3.0", "reportlab>=4.0", "pdfplumber>=0.11"):
            if dep not in pyproj:
                report(name, False, f"Missing dependency in pyproject.toml: {dep}")
                return

        import flask
        import reportlab
        import pdfplumber

        # Check pytest pythonpath
        if 'pythonpath = ["src", "."]' not in pyproj and "pythonpath = ['src', '.']" not in pyproj:
            report(name, False, "pytest pythonpath does not include both 'src' and '.'")
            return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))


def check_3_files_and_folders_exist() -> None:
    name = "All Phase 1 files, folders, and templates exist"
    required = [
        "scripts/seed_data.py",
        "scripts/make_fixtures.py",
        "scripts/verify_phase1.py",
        "mock_portal/__init__.py",
        "mock_portal/app.py",
        "mock_portal/__main__.py",
        "mock_portal/templates/base.html",
        "mock_portal/templates/index.html",
        "mock_portal/templates/plans.html",
        "mock_portal/templates/switch.html",
        "mock_portal/templates/confirmation.html",
        "fixtures/renewals/price_hike.pdf",
        "fixtures/renewals/price_hike.eml",
        "fixtures/renewals/price_hike.txt",
        "fixtures/renewals/no_change.pdf",
        "fixtures/renewals/missing_fields.txt",
        "fixtures/renewals/empty.txt",
        "fixtures/unsupported/price_hike_scan.png",
        "fixtures/unsupported/price_hike_page.html",
        "fixtures/unsupported/fake_notice.pdf",
        "fixtures/manifest.json",
        "fixtures/README.md",
        "tests/test_seed_data.py",
        "tests/test_fixtures.py",
        "tests/test_portal.py",
    ]
    missing = [f for f in required if not (PROJECT_ROOT / f).is_file()]
    if not missing:
        report(name, True)
    else:
        report(name, False, f"Missing files: {missing}")


def check_4_history_database_correctness() -> None:
    name = "History database correctly seeded and deterministic across runs"
    tmp_dir = tempfile.mkdtemp()
    try:
        from scripts.seed_data import seed_database
        db_path = Path(tmp_dir) / "history.sqlite"

        seed_database(db_path)
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()

        cur.execute("PRAGMA table_info(bills)")
        cols = [r[1] for r in cur.fetchall()]
        expected_cols = [
            "id", "provider", "plan", "price_cents", "currency",
            "period", "billed_on", "payee_name", "payee_account"
        ]
        if cols != expected_cols:
            report(name, False, f"Unexpected columns: {cols}")
            conn.close()
            return

        total = cur.execute("SELECT COUNT(*) FROM bills").fetchone()[0]
        bw_cnt = cur.execute("SELECT COUNT(*) FROM bills WHERE provider='brightwave'").fetchone()[0]
        ke_cnt = cur.execute("SELECT COUNT(*) FROM bills WHERE provider='kestrel'").fetchone()[0]
        hl_cnt = cur.execute("SELECT COUNT(*) FROM bills WHERE provider='harborline'").fetchone()[0]

        if (total, bw_cnt, ke_cnt, hl_cnt) != (24, 11, 11, 2):
            report(name, False, f"Unexpected counts: total={total}, bw={bw_cnt}, ke={ke_cnt}, hl={hl_cnt}")
            conn.close()
            return

        bw_prices = cur.execute("SELECT DISTINCT price_cents FROM bills WHERE provider='brightwave'").fetchall()
        if bw_prices != [(4999,)]:
            report(name, False, f"Brightwave price mismatch: {bw_prices}")
            conn.close()
            return

        hl_rows = cur.execute("SELECT price_cents, billed_on FROM bills WHERE provider='harborline' ORDER BY billed_on").fetchall()
        if hl_rows != [(58800, "2024-12-20"), (61200, "2025-12-20")]:
            report(name, False, f"Harborline records mismatch: {hl_rows}")
            conn.close()
            return

        rows1 = cur.execute("SELECT * FROM bills ORDER BY id").fetchall()
        conn.close()

        # Seed second time
        seed_database(db_path)
        conn2 = sqlite3.connect(db_path)
        rows2 = conn2.execute("SELECT * FROM bills ORDER BY id").fetchall()
        conn2.close()

        if rows1 != rows2:
            report(name, False, "Second seed run produced different rows")
            return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def check_5_catalog_correctness() -> None:
    name = "catalog.json structure, providers, and plan definitions"
    try:
        cat_path = PROJECT_ROOT / "data/catalog.json"
        data = json.loads(cat_path.read_text(encoding="utf-8"))

        if set(data["providers"].keys()) != {"brightwave", "kestrel", "harborline"}:
            report(name, False, f"Unexpected providers: {set(data['providers'].keys())}")
            return

        plans = data["plans"]
        if len(plans) != 11:
            report(name, False, f"Expected 11 plans, got {len(plans)}")
            return

        plan_ids = [p["id"] for p in plans]
        if len(set(plan_ids)) != 11:
            report(name, False, "Duplicate plan ids found")
            return

        by_id = {p["id"]: p for p in plans}
        if by_id["bw-fibre-100-value"]["price_cents"] != 5299:
            report(name, False, "bw-fibre-100-value price != 5299")
            return
        if by_id["bw-fibre-100"]["price_cents"] != 6499:
            report(name, False, "bw-fibre-100 price != 6499")
            return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))


def check_6_fixtures_regeneration_identical() -> None:
    name = "Fixtures regenerate identically across runs and match committed files"
    d1 = tempfile.mkdtemp()
    d2 = tempfile.mkdtemp()
    try:
        from scripts.make_fixtures import generate_fixtures
        generate_fixtures(Path(d1))
        generate_fixtures(Path(d2))

        p1 = Path(d1)
        p2 = Path(d2)
        p_committed = PROJECT_ROOT / "fixtures"

        files1 = sorted([f.relative_to(p1) for f in p1.rglob("*") if f.is_file()])
        files2 = sorted([f.relative_to(p2) for f in p2.rglob("*") if f.is_file()])

        if files1 != files2:
            report(name, False, "Two temporary runs produced different file sets")
            return

        for rel in files1:
            b1 = (p1 / rel).read_bytes()
            b2 = (p2 / rel).read_bytes()
            if b1 != b2:
                report(name, False, f"Byte mismatch between runs for: {rel}")
                return
            b_comm = (p_committed / rel).read_bytes()
            if b1 != b_comm:
                report(name, False, f"Generated fixture differs from committed: {rel}")
                return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))
    finally:
        shutil.rmtree(d1, ignore_errors=True)
        shutil.rmtree(d2, ignore_errors=True)


def check_7_manifest_entries_and_disk_files() -> None:
    name = "manifest.json contains exactly 9 entries matching disk files"
    try:
        manifest_path = PROJECT_ROOT / "fixtures/manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        if len(manifest) != 9:
            report(name, False, f"Expected 9 manifest entries, got {len(manifest)}")
            return

        for rel in manifest.keys():
            if not (PROJECT_ROOT / "fixtures" / rel).is_file():
                report(name, False, f"File in manifest missing on disk: {rel}")
                return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))


def check_8_supported_fixtures_data() -> None:
    name = "Supported fixtures contain required factual notice data"
    try:
        import pdfplumber

        # PDF check
        pdf_path = PROJECT_ROOT / "fixtures/renewals/price_hike.pdf"
        with pdfplumber.open(pdf_path) as pdf:
            pdf_text = pdf.pages[0].extract_text()
        for expected in ("Brightwave Internet Ltd", "Home Fibre 100", "49.99", "64.99", "2026-12-15", "BW-2200-8841"):
            if expected not in pdf_text:
                report(name, False, f"PDF missing: {expected}")
                return

        # EML check
        eml_path = PROJECT_ROOT / "fixtures/renewals/price_hike.eml"
        msg = email.message_from_bytes(eml_path.read_bytes(), policy=policy.default)
        if msg["Subject"] != "Your Brightwave Internet plan renews on 2026-12-15":
            report(name, False, f"EML subject mismatch: {msg['Subject']}")
            return
        if "billing@brightwave.example" not in msg["From"]:
            report(name, False, f"EML from mismatch: {msg['From']}")
            return
        eml_body = msg.get_content()
        for expected in ("Brightwave Internet Ltd", "Home Fibre 100", "49.99", "64.99", "2026-12-15", "BW-2200-8841"):
            if expected not in eml_body:
                report(name, False, f"EML body missing: {expected}")
                return

        # TXT check
        txt_path = PROJECT_ROOT / "fixtures/renewals/price_hike.txt"
        txt_text = txt_path.read_text(encoding="utf-8")
        for expected in ("Brightwave Internet Ltd", "Home Fibre 100", "49.99", "64.99", "2026-12-15", "BW-2200-8841"):
            if expected not in txt_text:
                report(name, False, f"TXT missing: {expected}")
                return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))


def check_9_unsupported_fixtures_format() -> None:
    name = "Unsupported fixtures match signatures (PNG, HTML, non-PDF text)"
    try:
        png_bytes = (PROJECT_ROOT / "fixtures/unsupported/price_hike_scan.png").read_bytes()
        if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            report(name, False, "PNG does not start with valid signature")
            return

        html_text = (PROJECT_ROOT / "fixtures/unsupported/price_hike_page.html").read_text(encoding="utf-8")
        if "<html" not in html_text.lower():
            report(name, False, "HTML fixture does not contain <html")
            return

        fake_pdf = (PROJECT_ROOT / "fixtures/unsupported/fake_notice.pdf").read_bytes()
        if fake_pdf.startswith(b"%PDF"):
            report(name, False, "fake_notice.pdf must not start with %PDF")
            return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))


def check_10_synthetic_and_secrets_scan() -> None:
    name = "All content synthetic, email domains allowed, and no secrets present"
    try:
        email_regex = re.compile(r"[a-zA-Z0-9_.+-]+@([a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+)")
        fixtures_dir = PROJECT_ROOT / "fixtures"

        for p in fixtures_dir.rglob("*"):
            if not p.is_file() or p.name == "price_hike_scan.png":
                continue
            text = p.read_text(encoding="utf-8", errors="ignore")
            for dom in email_regex.findall(text):
                if dom not in ALLOWED_DOMAINS:
                    report(name, False, f"Disallowed email domain '{dom}' in {p.name}")
                    return

        for p in (
            fixtures_dir / "renewals/price_hike.txt",
            fixtures_dir / "renewals/missing_fields.txt",
        ):
            if "SYNTHETIC TEST DOCUMENT" not in p.read_text(encoding="utf-8"):
                report(name, False, f"Missing SYNTHETIC TEST DOCUMENT in {p.name}")
                return

        # Secret patterns scan on repo files
        res = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        files = [PROJECT_ROOT / f for f in res.stdout.splitlines() if f.strip()]
        patterns = [
            re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
            re.compile(r"AIza[0-9A-Za-z-_]{30,}"),
            re.compile(r"ghp_[0-9A-Za-z]{30,}"),
            re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
        ]
        for f in files:
            if not f.is_file() or f.stat().st_size > 1_000_000:
                continue
            txt = f.read_text(encoding="utf-8", errors="ignore")
            for pat in patterns:
                if pat.search(txt):
                    report(name, False, f"Suspected secret in {f.name}")
                    return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))


def check_11_portal_real_http() -> None:
    name = "Mock portal operates over real HTTP with form submission and records"
    tmp_dir = tempfile.mkdtemp()
    proc = None
    try:
        shutil.copyfile(PROJECT_ROOT / "data/catalog.json", Path(tmp_dir) / "catalog.json")

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            free_port = s.getsockname()[1]

        cmd = [
            sys.executable,
            "-m",
            "mock_portal",
            "--port",
            str(free_port),
            "--data-dir",
            str(tmp_dir),
        ]
        proc = subprocess.Popen(cmd, cwd=str(PROJECT_ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        base_url = f"http://127.0.0.1:{free_port}"

        # Wait up to 10 seconds for health check
        started = False
        start_time = time.time()
        while time.time() - start_time < 10:
            try:
                with urllib.request.urlopen(f"{base_url}/health", timeout=1) as resp:
                    if resp.status == 200 and resp.read().decode("utf-8") == "ok":
                        started = True
                        break
            except Exception:
                time.sleep(0.1)

        if not started:
            report(name, False, "Portal server failed to respond on /health within 10s")
            return

        # Check /
        with urllib.request.urlopen(f"{base_url}/", timeout=2) as resp:
            if resp.status != 200:
                report(name, False, "GET / returned non-200")
                return

        # Check plans page
        with urllib.request.urlopen(f"{base_url}/provider/brightwave/plans", timeout=2) as resp:
            html = resp.read().decode("utf-8")
            if resp.status != 200 or "Home Fibre 100 Value" not in html:
                report(name, False, "Plans page missing expected plan name")
                return

        # Check switch page
        with urllib.request.urlopen(f"{base_url}/provider/brightwave/switch", timeout=2) as resp:
            html = resp.read().decode("utf-8")
            if resp.status != 200 or "switch-form" not in html or "submit-switch" not in html:
                report(name, False, "Switch page missing form elements")
                return

        # Valid POST
        valid_data = urllib.parse.urlencode({
            "plan_id": "bw-fibre-100-value",
            "account_holder": "Sam Rivera",
            "account_number": "BW-ACCT-100234",
            "contact_email": "sam.rivera@example.com",
        }).encode("utf-8")
        req = urllib.request.Request(f"{base_url}/provider/brightwave/switch", data=valid_data, method="POST")
        with urllib.request.urlopen(req, timeout=2) as resp:
            body = resp.read().decode("utf-8")
            if resp.status != 200 or "sub-0001" not in body:
                report(name, False, "Valid POST did not return 200 with sub-0001")
                return

        # Missing account_number POST -> 400
        bad_data = urllib.parse.urlencode({
            "plan_id": "bw-fibre-100-value",
            "account_holder": "Sam Rivera",
            "account_number": "",
            "contact_email": "sam.rivera@example.com",
        }).encode("utf-8")
        req_bad = urllib.request.Request(f"{base_url}/provider/brightwave/switch", data=bad_data, method="POST")
        try:
            urllib.request.urlopen(req_bad, timeout=2)
            report(name, False, "Expected 400 on missing account_number but succeeded")
            return
        except urllib.error.HTTPError as e:
            if e.code != 400:
                report(name, False, f"Expected 400 on missing account_number, got {e.code}")
                return

        # Unknown plan POST -> 400
        bad_plan = urllib.parse.urlencode({
            "plan_id": "nonexistent_plan",
            "account_holder": "Sam Rivera",
            "account_number": "BW-12345",
            "contact_email": "sam.rivera@example.com",
        }).encode("utf-8")
        req_plan = urllib.request.Request(f"{base_url}/provider/brightwave/switch", data=bad_plan, method="POST")
        try:
            urllib.request.urlopen(req_plan, timeout=2)
            report(name, False, "Expected 400 on unknown plan but succeeded")
            return
        except urllib.error.HTTPError as e:
            if e.code != 400:
                report(name, False, f"Expected 400 on unknown plan, got {e.code}")
                return

        # Unknown provider -> 404
        try:
            urllib.request.urlopen(f"{base_url}/provider/invalid_slug/plans", timeout=2)
            report(name, False, "Expected 404 for unknown provider")
            return
        except urllib.error.HTTPError as e:
            if e.code != 404:
                report(name, False, f"Expected 404 for unknown provider, got {e.code}")
                return

        # GET /submissions shows exactly 1 record
        with urllib.request.urlopen(f"{base_url}/submissions", timeout=2) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            subs = data.get("submissions", [])
            if len(subs) != 1:
                report(name, False, f"Expected exactly 1 submission, got {len(subs)}")
                return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def check_12_portal_host_and_cli() -> None:
    name = "Portal listens exclusively on 127.0.0.1 without --host flag"
    try:
        from mock_portal.app import HOST
        if HOST != "127.0.0.1":
            report(name, False, f"app.HOST is '{HOST}', expected '127.0.0.1'")
            return

        import inspect
        from mock_portal import __main__
        src = inspect.getsource(__main__)
        if "--host" in src:
            report(name, False, "CLI parser defines prohibited --host option")
            return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))


def check_13_pytest_passes_and_test_count() -> None:
    name = "Whole test suite passes with >=25 new Phase 1 tests"
    chained = os.environ.get("VERIFY_CHAINED") == "1"
    if chained:
        name += " (own test files; the full suite runs at the top level)"
    own_files = [
        "tests/test_seed_data.py",
        "tests/test_fixtures.py",
        "tests/test_portal.py",
    ]
    try:
        if chained:
            cmd = [sys.executable, "-m", "pytest"] + own_files + ["-q"]
            timeout = 180
        else:
            cmd = [sys.executable, "-m", "pytest", "-q"]
            timeout = 1800
        res = subprocess.run(cmd, cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=timeout)
        out = (res.stdout + "\n" + res.stderr).strip()
        last_line = out.splitlines()[-1] if out else ""

        match = re.search(r"(\d+)\s+passed", last_line)
        passed_count = int(match.group(1)) if match else 0
        has_failures = "failed" in last_line or "error" in last_line
        has_skips = "skipped" in last_line or "xfailed" in last_line

        if res.returncode != 0 or has_failures or has_skips:
            report(name, False, f"Pytest failed: {last_line}")
            return

        if chained:
            if passed_count < 25:
                report(name, False, f"Phase 1 test files contain {passed_count} tests, expected at least 25")
                return
        else:
            # Check new test files test count when running full suite
            new_tests_cmd = [
                sys.executable,
                "-m",
                "pytest",
                "-q",
            ] + own_files
            res_new = subprocess.run(new_tests_cmd, cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=180)
            out_new = (res_new.stdout + "\n" + res_new.stderr).strip()
            last_line_new = out_new.splitlines()[-1] if out_new else ""
            match_new = re.search(r"(\d+)\s+passed", last_line_new)
            new_passed = int(match_new.group(1)) if match_new else 0

            if new_passed < 25:
                report(name, False, f"Phase 1 test files contain {new_passed} tests, expected at least 25")
                return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))


def check_14_git_rules() -> None:
    name = "Git ignore rules properly configured for generated vs committed files"
    try:
        # Check ignored files
        for ignored_file in ("data/history.sqlite", "data/portal_submissions.jsonl"):
            res = subprocess.run(
                ["git", "check-ignore", ignored_file],
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                report(name, False, f"{ignored_file} is not ignored by git")
                return

        # Check unignored files
        for unignored_file in (
            "data/catalog.json",
            "fixtures/manifest.json",
            "fixtures/renewals/price_hike.pdf",
        ):
            res = subprocess.run(
                ["git", "check-ignore", unignored_file],
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
            )
            if res.returncode == 0:
                report(name, False, f"{unignored_file} is improperly ignored by git")
                return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))


def main() -> None:
    check_1_phase0_passes()
    check_2_dependencies_and_pytest_path()
    check_3_files_and_folders_exist()
    check_4_history_database_correctness()
    check_5_catalog_correctness()
    check_6_fixtures_regeneration_identical()
    check_7_manifest_entries_and_disk_files()
    check_8_supported_fixtures_data()
    check_9_unsupported_fixtures_format()
    check_10_synthetic_and_secrets_scan()
    check_11_portal_real_http()
    check_12_portal_host_and_cli()
    check_13_pytest_passes_and_test_count()
    check_14_git_rules()

    if FAILED_CHECKS == 0:
        print("PHASE 1: PASS")
        sys.exit(0)
    else:
        print(f"PHASE 1: FAIL ({FAILED_CHECKS} failed)")
        sys.exit(1)


if __name__ == "__main__":
    main()
