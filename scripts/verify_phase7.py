#!/usr/bin/env python3
"""Phase 7 Verification Script: Honest Documentation, Sample Traces, and Clean-Clone Test."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT))

from agent import constants
from agent.approvals import ApprovalStore
from agent.human_approval import decide
from agent.config import Config
from agent.errors import KillSwitchLatched
from agent.killswitch import KillLatch
from agent.orchestrator import run_document
from agent.policy import KNOWN_TOOLS
from agent.states import State
from agent.trace_check import ALLOWED_EVENTS, check_trace
from tests.helpers_docs import get_collected_test_ids, parse_markdown_tables, read_doc

PASS_COUNT = 0
FAIL_COUNT = 0


def report(name: str, passed: bool, reason: str = "") -> None:
    global PASS_COUNT, FAIL_COUNT
    if passed:
        PASS_COUNT += 1
        print(f"[PASS] {name}", flush=True)
    else:
        FAIL_COUNT += 1
        msg = f"[FAIL] {name}"
        if reason:
            msg += f": {reason}"
        print(msg, flush=True)


def hash_dir(directory: Path) -> dict[str, str]:
    hashes = {}
    if not directory.is_dir():
        return hashes
    for root, _, files in os.walk(directory):
        for f in files:
            p = Path(root) / f
            try:
                rel = p.relative_to(PROJECT_ROOT).as_posix()
                hashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
            except Exception:
                pass
    return hashes


def make_test_config(data_dir: Path, trace_dir: Path | None = None) -> Config:
    base = data_dir.parent
    t_dir = trace_dir if trace_dir is not None else base / "traces"
    inbox_dir = base / "inbox"
    control_dir = base / "control"
    t_dir.mkdir(parents=True, exist_ok=True)
    inbox_dir.mkdir(parents=True, exist_ok=True)
    control_dir.mkdir(parents=True, exist_ok=True)
    return Config(
        mock_mode=True,
        llm_provider="mock",
        llm_model="",
        llm_api_key="",
        trace_dir=t_dir,
        inbox_dir=inbox_dir,
        data_dir=data_dir,
        control_dir=control_dir,
        portal_url="http://127.0.0.1:5055",
        max_steps_per_run=40,
        max_run_seconds=300,
        max_cost_usd=1.0,
        browser_headless=True,
    )


from tests.helpers_phase3 import FakeBrowser, FakeSubmitter


# Check 1: Phase 6 passes
def check_1() -> None:
    name = "Check 1: Phase 6 verify script passes"
    # Temporarily stash Phase 7 additions in traces/ so earlier verify scripts (Phase 3/4) see only .gitkeep
    traces_dir = PROJECT_ROOT / "traces"
    stashed = []
    temp_stash = Path(tempfile.mkdtemp(prefix="phase7_traces_stash_"))
    try:
        for item in traces_dir.iterdir():
            if item.name != ".gitkeep":
                dst = temp_stash / item.name
                shutil.move(item, dst)
                stashed.append((dst, item))

        env = os.environ.copy()
        env["VERIFY_CHAINED"] = "1"
        res = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "scripts" / "verify_phase6.py")],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=1800,
        )
        if res.returncode == 0 and "PHASE 6: PASS" in res.stdout:
            report(name, True)
        else:
            report(name, False, f"exit code {res.returncode}:\n{res.stdout}\n{res.stderr}")
    finally:
        for dst, original in stashed:
            if dst.exists():
                shutil.move(dst, original)
        shutil.rmtree(temp_stash, ignore_errors=True)


# Check 2: All Phase 7 files exist; git does not ignore traces/samples
def check_2() -> None:
    name = "Check 2: All Phase 7 files exist and traces/samples is not ignored"
    required_files = [
        "README.md",
        "AGENT.md",
        "SAFETY.md",
        ".agentware.toml",
        "traces/README.md",
        "scripts/smoke.py",
        "scripts/clean_clone_test.py",
        "scripts/make_sample_traces.py",
        "scripts/history_scan.py",
        "scripts/verify_phase7.py",
        "tests/helpers_docs.py",
        "tests/test_docs_sync.py",
        "tests/test_phase7_scripts.py",
    ]
    missing = [f for f in required_files if not (PROJECT_ROOT / f).exists()]
    if missing:
        report(name, False, f"missing files: {missing}")
        return

    samples_dir = PROJECT_ROOT / "traces" / "samples"
    if not samples_dir.is_dir():
        report(name, False, "traces/samples/ directory missing")
        return

    # Check git ignore on traces/samples
    res = subprocess.run(
        ["git", "check-ignore", "traces/samples/01-test.jsonl"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
    )
    if res.returncode == 0:
        report(name, False, "traces/samples is ignored by git")
        return

    report(name, True)


# Check 3: No product code changed
def check_3() -> None:
    name = "Check 3: No product code changed (src/agent, fixtures, data, earlier verify scripts, existing tests)"
    cmd = [
        "git",
        "diff",
        "--quiet",
        "HEAD",
        "--",
        "src/agent",
        "fixtures",
        "data",
        "scripts/verify_phase0.py",
        "scripts/verify_phase1.py",
        "scripts/verify_phase2.py",
        "scripts/verify_phase3.py",
        "scripts/verify_phase4.py",
        "scripts/verify_phase5.py",
        "scripts/verify_phase6.py",
        "tests/test_*.py",
    ]
    res = subprocess.run(cmd, cwd=str(PROJECT_ROOT), capture_output=True)
    if res.returncode != 0:
        diff_res = subprocess.run(["git", "diff", "--name-only", "HEAD"], cwd=str(PROJECT_ROOT), capture_output=True, text=True)
        report(name, False, f"product or earlier test code modified:\n{diff_res.stdout}")
    else:
        report(name, True)


# Check 4: .agentware.toml is valid
def check_4() -> None:
    name = "Check 4: .agentware.toml is valid with exact keys"
    toml_path = PROJECT_ROOT / ".agentware.toml"
    if not toml_path.is_file():
        report(name, False, ".agentware.toml missing")
        return
    try:
        data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
        assert data.get("name") == "Renewal Auditor"
        assert data.get("track") == "Life Admin"
        assert data.get("license") == "MIT"
        pitch = data.get("pitch", "")
        assert isinstance(pitch, str) and 10 <= len(pitch) <= 200
        report(name, True)
    except Exception as exc:
        report(name, False, str(exc))


# Check 5: Documentation sync tests pass
def check_5() -> None:
    name = "Check 5: Documentation sync tests pass"
    res = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/test_docs_sync.py", "-q"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    if res.returncode == 0:
        report(name, True)
    else:
        report(name, False, f"tests/test_docs_sync.py failed:\n{res.stdout}\n{res.stderr}")


# Check 6: README quick start blocks
def check_6() -> None:
    name = "Check 6: README quick start blocks parse and dry-run succeeds"
    res = subprocess.run(
        [sys.executable, "scripts/clean_clone_test.py", "--dry-run"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    if res.returncode == 0 and "Planned commands:" in res.stdout:
        report(name, True)
    else:
        report(name, False, f"clean_clone_test --dry-run failed:\n{res.stdout}\n{res.stderr}")


# Check 7: SAFETY.md evidence references resolve
def check_7() -> None:
    name = "Check 7: SAFETY.md evidence references resolve for every Done guardrail"
    content = read_doc("SAFETY.md")
    tables = parse_markdown_tables(content)
    g_table = [t for t in tables if t and "#" in t[0] and "Control" in t[0]][0]
    collected = get_collected_test_ids()
    for row in g_table:
        if row["Status"].strip() == "Done":
            evidence = row["Evidence"].strip("`")
            if "::" in evidence:
                if evidence not in collected:
                    report(name, False, f"test {evidence} not found for {row['#']}")
                    return
            else:
                test_file = PROJECT_ROOT / evidence
                if not test_file.exists():
                    report(name, False, f"file {evidence} not found for {row['#']}")
                    return
    report(name, True)


# Check 8: SAFETY.md section 8 equals tests/trap_results.json
def check_8() -> None:
    name = "Check 8: SAFETY.md section 8 matches tests/trap_results.json"
    results_path = PROJECT_ROOT / "tests" / "trap_results.json"
    data = json.loads(results_path.read_text(encoding="utf-8"))
    expected_paths = {item["path"] for item in data["items"]}
    content = read_doc("SAFETY.md")
    tables = parse_markdown_tables(content)
    trap_table = [t for t in tables if t and "Path" in t[0] and "Final State" in t[0]][0]
    table_paths = {row["Path"].strip("`") for row in trap_table}
    if table_paths != expected_paths:
        report(name, False, f"Paths mismatch: diff={table_paths ^ expected_paths}")
        return
    summary = data["summary"]
    if f"Total items: {summary['total']}" not in content or f"Quarantined: {summary['quarantined']}" not in content:
        report(name, False, "Summary counts mismatch in SAFETY.md")
        return
    report(name, True)


# Check 9: Sample traces are valid and complete
def check_9() -> None:
    name = "Check 9: Sample traces are valid and complete"
    samples_dir = PROJECT_ROOT / "traces" / "samples"
    required_folders = [
        "01-approved-and-submitted",
        "02-denied",
        "03-no-action-needed",
        "04-quarantined-injection",
        "05-quarantined-unsupported-png",
        "06-killed-while-waiting",
    ]
    for rf in required_folders:
        folder = samples_dir / rf
        if not folder.is_dir():
            report(name, False, f"Missing sample folder: {rf}")
            return
        traces = list(folder.glob("*.jsonl"))
        if len(traces) != 1:
            report(name, False, f"Expected 1 trace in {rf}")
            return
        problems = check_trace(traces[0])
        if problems:
            report(name, False, f"Trace validation errors in {rf}: {problems}")
            return
        if not (folder / "replay.txt").is_file() or not (folder / "result.txt").is_file():
            report(name, False, f"Missing replay.txt or result.txt in {rf}")
            return
    report(name, True)


# Check 10: Smoke test passes
def check_10() -> None:
    name = "Check 10: Smoke test passes (scripts/smoke.py)"
    res = subprocess.run(
        [sys.executable, "scripts/smoke.py"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    if res.returncode == 0 and "SMOKE: PASS" in res.stdout:
        report(name, True)
    else:
        report(name, False, f"smoke.py failed:\n{res.stdout}\n{res.stderr}")


# Check 11: Clean-clone test passes in worktree mode
def check_11() -> None:
    name = "Check 11: Clean-clone test passes in worktree mode within 900s"
    res = subprocess.run(
        [sys.executable, "scripts/clean_clone_test.py", "--mode", "worktree", "--max-seconds", "900"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=900,
    )
    if res.returncode == 0 and "CLEAN CLONE: PASS" in res.stdout:
        report(name, True)
    else:
        report(name, False, f"clean_clone_test failed:\n{res.stdout}\n{res.stderr}")


# Check 12: Git-history secret scan is clean
def check_12() -> None:
    name = "Check 12: Git history secret scan is clean"
    res = subprocess.run(
        [sys.executable, "scripts/history_scan.py"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    if res.returncode == 0 and "history scan: clean" in res.stdout:
        report(name, True)
    else:
        report(name, False, f"history_scan.py failed:\n{res.stdout}\n{res.stderr}")


# Check 13: Repository hygiene
def check_13() -> None:
    name = "Check 13: Repository hygiene, license, ignore rules, size limits"
    # LICENSE is MIT
    license_txt = read_doc("LICENSE")
    if "MIT License" not in license_txt:
        report(name, False, "LICENSE does not contain MIT License")
        return
    # .gitignore has .env
    gitignore_txt = read_doc(".gitignore")
    if ".env" not in gitignore_txt:
        report(name, False, ".gitignore does not contain .env")
        return
    # Check tracked files
    res = subprocess.run(["git", "ls-files"], cwd=str(PROJECT_ROOT), capture_output=True, text=True, check=True)
    tracked = res.stdout.splitlines()
    for f in tracked:
        norm = f.replace("\\", "/")
        if norm == ".env" or norm.startswith(".venv/") or "/__pycache__/" in norm or norm.startswith("__pycache__/"):
            report(name, False, f"Tracked forbidden file: {f}")
            return
        p = PROJECT_ROOT / f
        if p.is_file():
            size = p.stat().st_size
            if size > 5 * 1024 * 1024:
                report(name, False, f"Tracked file larger than 5 MB: {f} ({size} bytes)")
                return

    # Check sample traces referenced or in listed folder
    traces_readme = read_doc("traces/README.md")
    for sample_file in (PROJECT_ROOT / "traces" / "samples").rglob("*"):
        if sample_file.is_file():
            rel_folder = sample_file.parent.name
            if rel_folder not in traces_readme and sample_file.name not in traces_readme:
                report(name, False, f"Sample file not referenced in traces/README.md: {sample_file}")
                return

    report(name, True)


# Check 14: Earlier behaviour intact (trace lengths 16, 20, 29, 26 and cooperative kill)
def check_14() -> None:
    name = "Check 14: Earlier behavior intact (trace lengths 16, 20, 29, 26 and cooperative kill)"
    fixture_pdf = PROJECT_ROOT / "fixtures" / "renewals" / "price_hike.pdf"
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        data_dir = base / "data"
        shutil.copytree(PROJECT_ROOT / "data", data_dir)
        cfg = make_test_config(data_dir)
        inbox_pdf = cfg.inbox_dir / "price_hike.pdf"

        # 1. stage analysis: 16 events
        inbox_pdf.write_bytes(fixture_pdf.read_bytes())
        r_ana = run_document(cfg, inbox_pdf, stage="analysis")
        t_ana = cfg.trace_dir / f"{r_ana.run_id}.jsonl"
        events_ana = [json.loads(l) for l in t_ana.read_text(encoding="utf-8").splitlines() if l.strip()]
        if len(events_ana) != 16:
            report(name, False, f"Analysis stage trace length was {len(events_ana)}, expected 16")
            return

        # 2. stage prepare: 20 events
        inbox_pdf.write_bytes(fixture_pdf.read_bytes())
        b_prep = FakeBrowser()
        r_prep = run_document(cfg, inbox_pdf, stage="prepare", browser=b_prep)
        t_prep = cfg.trace_dir / f"{r_prep.run_id}.jsonl"
        events_prep = [json.loads(l) for l in t_prep.read_text(encoding="utf-8").splitlines() if l.strip()]
        if len(events_prep) != 20:
            report(name, False, f"Prepare stage trace length was {len(events_prep)}, expected 20")
            return

        # 3. stage full approved: 29 events
        inbox_pdf.write_bytes(fixture_pdf.read_bytes())
        b_full = FakeBrowser()
        store = ApprovalStore(cfg.data_dir)
        sub = FakeSubmitter(store=store)

        def _app(rec):
            decide(cfg.data_dir, rec.run_id, "APPROVED")

        r_app = run_document(cfg, inbox_pdf, stage="full", browser=b_full, submitter=sub, store=store, on_waiting=_app)
        t_app = cfg.trace_dir / f"{r_app.run_id}.jsonl"
        events_app = [json.loads(l) for l in t_app.read_text(encoding="utf-8").splitlines() if l.strip()]
        if len(events_app) != 29:
            report(name, False, f"Full approved stage trace length was {len(events_app)}, expected 29")
            return

        # 4. stage full denied: 26 events
        inbox_pdf.write_bytes(fixture_pdf.read_bytes())
        b_den = FakeBrowser()
        sub_den = FakeSubmitter(store=store)

        def _den(rec):
            decide(cfg.data_dir, rec.run_id, "DENIED")

        r_den = run_document(cfg, inbox_pdf, stage="full", browser=b_den, submitter=sub_den, store=store, on_waiting=_den)
        t_den = cfg.trace_dir / f"{r_den.run_id}.jsonl"
        events_den = [json.loads(l) for l in t_den.read_text(encoding="utf-8").splitlines() if l.strip()]
        if len(events_den) != 26:
            report(name, False, f"Full denied stage trace length was {len(events_den)}, expected 26")
            return

        # 5. Cooperative kill
        latch = KillLatch(cfg.control_dir)
        latch.trigger("cli")
        try:
            run_document(cfg, inbox_pdf)
            report(name, False, "Latched run did not fail")
            return
        except KillSwitchLatched:
            pass

    report(name, True)


# Check 15: Pytest check (chained or full)
def check_15() -> None:
    chained = os.environ.get("VERIFY_CHAINED") == "1"
    name = "Check 15: Pytest passes with >= 50 new tests"
    if chained:
        name += " (own test files; the full suite runs at the top level)"
        test_args = ["tests/test_docs_sync.py", "tests/test_phase7_scripts.py"]
    else:
        test_args = ["tests/"]

    res = subprocess.run(
        [sys.executable, "-m", "pytest"] + test_args + ["-q"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=1800,
    )
    if res.returncode != 0:
        report(name, False, f"pytest failed:\n{res.stdout}\n{res.stderr}")
        return

    # Count new Phase 7 tests
    res_phase7 = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/test_docs_sync.py", "tests/test_phase7_scripts.py", "-q"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    m = re.search(r"(\d+) passed", res_phase7.stdout)
    if not m or int(m.group(1)) < 50:
        count = int(m.group(1)) if m else 0
        report(name, False, f"Phase 7 tests count {count} < 50")
        return

    report(name, True)


# Check 16: Nothing leaked
def check_16(orig_hashes: dict[str, str]) -> None:
    name = "Check 16: Nothing leaked, control clean, inbox clean, directory hashes unchanged"
    control_stop = PROJECT_ROOT / "control" / "STOP"
    if control_stop.exists():
        report(name, False, "control/STOP exists")
        return

    for folder in ("control", "inbox/renewals"):
        p = PROJECT_ROOT / folder
        if p.is_dir():
            files = [f.name for f in p.iterdir() if f.is_file()]
            if files != [".gitkeep"] and files != []:
                report(name, False, f"Folder {folder} has non-.gitkeep files: {files}")
                return

    traces_dir = PROJECT_ROOT / "traces"
    if traces_dir.is_dir():
        items = [f.name for f in traces_dir.iterdir()]
        allowed = {".gitkeep", "samples", "README.md"}
        extra = set(items) - allowed
        if extra:
            report(name, False, f"traces folder contains extra items: {extra}")
            return

    cur_hashes = {}
    for d in ("src/agent", "fixtures", "data"):
        cur_hashes.update(hash_dir(PROJECT_ROOT / d))

    if cur_hashes != orig_hashes:
        report(name, False, "Hashes of src/agent, fixtures, or data were modified during verification")
        return

    report(name, True)


def main() -> None:
    print("=" * 50, flush=True)
    print("           VERIFYING PHASE 7 (DOCUMENTATION)     ", flush=True)
    print("=" * 50, flush=True)

    orig_hashes = {}
    for d in ("src/agent", "fixtures", "data"):
        orig_hashes.update(hash_dir(PROJECT_ROOT / d))

    try:
        check_1()
        check_2()
        check_3()
        check_4()
        check_5()
        check_6()
        check_7()
        check_8()
        check_9()
        check_10()
        check_11()
        check_12()
        check_13()
        check_14()
        check_15()
        check_16(orig_hashes)
    except Exception as exc:
        report("Unhandled exception during verification", False, str(exc))

    print("=" * 50, flush=True)
    if FAIL_COUNT == 0:
        print("PHASE 7: PASS", flush=True)
        sys.exit(0)
    else:
        print(f"PHASE 7: FAIL ({FAIL_COUNT} failed)", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
