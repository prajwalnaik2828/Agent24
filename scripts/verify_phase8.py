#!/usr/bin/env python3
"""Verification script for Phase 8: Demo Staging and Submission Readiness."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent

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


# Check 1: No product change
def check_1() -> None:
    name = "Check 1: No product code changed"
    paths_to_check = [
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
        "scripts/verify_phase7.py",
    ]
    # Check tracked existing files from HEAD
    cmd = ["git", "diff", "--quiet", "HEAD", "--"] + paths_to_check
    res = subprocess.run(cmd, cwd=str(PROJECT_ROOT), capture_output=True)
    if res.returncode != 0:
        diff_res = subprocess.run(
            ["git", "diff", "--name-only", "HEAD", "--"] + paths_to_check,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        report(name, False, f"files modified:\n{diff_res.stdout.strip()}")
        return

    # Check that existing test files were not modified
    existing_tests = [
        "tests/test_approvals.py",
        "tests/test_browser.py",
        "tests/test_cli.py",
        "tests/test_config.py",
        "tests/test_contracts.py",
        "tests/test_executor.py",
        "tests/test_human_approval.py",
        "tests/test_intake.py",
        "tests/test_intake_cli.py",
        "tests/test_kill_evidence.py",
        "tests/test_killswitch.py",
        "tests/test_live_monitor.py",
        "tests/test_mock_portal.py",
        "tests/test_monitor.py",
        "tests/test_netguard.py",
        "tests/test_orchestrator.py",
        "tests/test_policy.py",
        "tests/test_replay.py",
        "tests/test_supervisor.py",
        "tests/test_trace.py",
        "tests/test_trace_check.py",
        "tests/test_trap_pack.py",
        "tests/test_validation.py",
        "tests/test_watch.py",
        "tests/test_docs_sync.py",
        "tests/test_phase7_scripts.py",
    ]
    tests_cmd = ["git", "diff", "--quiet", "HEAD", "--"] + existing_tests
    res_tests = subprocess.run(tests_cmd, cwd=str(PROJECT_ROOT), capture_output=True)
    if res_tests.returncode != 0:
        diff_tests = subprocess.run(
            ["git", "diff", "--name-only", "HEAD", "--"] + existing_tests,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        report(name, False, f"existing test files modified:\n{diff_tests.stdout.strip()}")
        return

    report(name, True)


# Check 2: All Phase 8 files exist
def check_2() -> None:
    name = "Check 2: All Phase 8 files exist"
    required = [
        "scripts/demo.py",
        "scripts/final_check.py",
        "tests/test_phase8_scripts.py",
        "scripts/verify_phase8.py",
    ]
    missing = [f for f in required if not (PROJECT_ROOT / f).is_file()]
    if missing:
        report(name, False, f"missing files: {missing}")
    else:
        report(name, True)


# Check 3: scripts/smoke.py passes
def check_3() -> None:
    name = "Check 3: Smoke test passes (scripts/smoke.py)"
    res = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "smoke.py")],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    if res.returncode == 0 and "SMOKE: PASS" in res.stdout:
        report(name, True)
    else:
        report(name, False, f"smoke.py failed:\n{res.stdout}\n{res.stderr}")


# Check 4: scripts/demo.py --dry-run prints six steps
def check_4() -> None:
    name = "Check 4: demo.py --dry-run prints six steps and exits 0"
    res = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "demo.py"), "--dry-run"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    if res.returncode != 0:
        report(name, False, f"exit code {res.returncode}")
        return
    steps = [l for l in res.stdout.splitlines() if l.strip().startswith("STEP")]
    if len(steps) != 6:
        report(name, False, f"expected 6 steps, got {len(steps)}")
        return
    report(name, True)


# Check 5: scripts/demo.py --auto-approve --fast runs end-to-end
def check_5() -> None:
    name = "Check 5: demo.py --auto-approve --fast runs end-to-end and submits"
    res = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "demo.py"), "--auto-approve", "--fast"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    if res.returncode != 0:
        report(name, False, f"demo failed with code {res.returncode}:\n{res.stdout}\n{res.stderr}")
        return
    if "DEMO COMPLETE" not in res.stdout:
        report(name, False, "output does not contain 'DEMO COMPLETE'")
        return
    if "The portal received 1 submission" not in res.stdout:
        report(name, False, "output does not contain 'The portal received 1 submission'")
        return
    report(name, True)


# Check 6: scripts/final_check.py --skip-clean --skip-remote prints FINAL CHECK: PASS
def check_6() -> None:
    name = "Check 6: final_check.py --skip-clean --skip-remote prints FINAL CHECK: PASS"
    res = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "final_check.py"), "--skip-clean", "--skip-remote"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    if res.returncode == 0 and "FINAL CHECK: PASS" in res.stdout:
        report(name, True)
    else:
        report(name, False, f"final_check.py failed:\n{res.stdout}\n{res.stderr}")


# Check 7: pytest passes for phase8, docs_sync, phase7 with >= 20 phase8 tests and no skips
def check_7() -> None:
    name = "Check 7: Pytest passes for Phase 8, doc sync, and Phase 7 tests without skips"
    test_files = [
        "tests/test_phase8_scripts.py",
        "tests/test_docs_sync.py",
        "tests/test_phase7_scripts.py",
    ]
    res = subprocess.run(
        [sys.executable, "-m", "pytest"] + test_files + ["-q"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=300,
    )
    if res.returncode != 0:
        report(name, False, f"pytest failed:\n{res.stdout}\n{res.stderr}")
        return
    if "skipped" in res.stdout.lower():
        report(name, False, f"tests were skipped:\n{res.stdout}")
        return

    # Count phase8 tests specifically
    res_p8 = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/test_phase8_scripts.py", "-q"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    m = re.search(r"(\d+) passed", res_p8.stdout)
    p8_count = int(m.group(1)) if m else 0
    if p8_count < 20:
        report(name, False, f"test_phase8_scripts count {p8_count} < 20")
        return

    report(name, True)


# Check 8: Nothing leaked
def check_8(orig_hashes: dict[str, str]) -> None:
    name = "Check 8: Nothing leaked, directories clean, hashes unchanged"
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
    print("           VERIFYING PHASE 8 (DEMO & READINESS)   ", flush=True)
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
        check_8(orig_hashes)
    except Exception as exc:
        report("Unhandled exception during verification", False, str(exc))

    print("=" * 50, flush=True)
    if FAIL_COUNT == 0:
        print("PHASE 8: PASS", flush=True)
        sys.exit(0)
    else:
        print(f"PHASE 8: FAIL ({FAIL_COUNT} failed)", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
