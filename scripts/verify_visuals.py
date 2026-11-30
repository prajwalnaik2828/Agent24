#!/usr/bin/env python3
"""Verification script for Complete Visuals Upgrade: Dashboard, Demo, and Visual Verification."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error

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


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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


# Check 1: Pytest passes for dashboard and related suites with >= 45 tests
def check_1() -> None:
    name = "Check 1: Pytest passes for test_dashboard.py and related test suites"
    test_files = [
        "tests/test_dashboard.py",
        "tests/test_phase8_scripts.py",
        "tests/test_docs_sync.py",
        "tests/test_phase7_scripts.py",
    ]
    cmd = [sys.executable, "-m", "pytest"] + test_files + ["-v"]
    res = subprocess.run(cmd, cwd=str(PROJECT_ROOT), capture_output=True, text=True)
    if res.returncode != 0:
        report(name, False, f"pytest failed with code {res.returncode}:\n{res.stdout}\n{res.stderr}")
        return

    # Check no skipped tests
    if "skipped" in res.stdout:
        # Verify if count is > 0 skipped
        m_skip = re.search(r"(\d+)\s+skipped", res.stdout)
        if m_skip and int(m_skip.group(1)) > 0:
            report(name, False, f"found skipped tests in output: {m_skip.group(0)}")
            return

    # Check at least 45 tests in test_dashboard.py
    cmd_dash = [sys.executable, "-m", "pytest", "tests/test_dashboard.py", "-v"]
    res_dash = subprocess.run(cmd_dash, cwd=str(PROJECT_ROOT), capture_output=True, text=True)
    passed_dash = len(re.findall(r"tests/test_dashboard\.py::\S+\s+PASSED", res_dash.stdout))
    if passed_dash < 45:
        report(name, False, f"expected at least 45 tests in test_dashboard.py, got {passed_dash}")
        return

    report(name, True)


# Check 2: verify_phase8.py passes
def check_2() -> None:
    name = "Check 2: scripts/verify_phase8.py passes and prints PHASE 8: PASS"
    res = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "verify_phase8.py")],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=240,
    )
    if res.returncode != 0 or "PHASE 8: PASS" not in res.stdout:
        report(name, False, f"verify_phase8.py failed with code {res.returncode}:\n{res.stdout}\n{res.stderr}")
        return
    report(name, True)


# Check 3: final_check.py passes
def check_3() -> None:
    name = "Check 3: scripts/final_check.py --skip-clean --skip-remote passes and prints FINAL CHECK: PASS"
    res = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "final_check.py"), "--skip-clean", "--skip-remote"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )
    if res.returncode != 0 or "FINAL CHECK: PASS" not in res.stdout:
        report(name, False, f"final_check.py failed with code {res.returncode}:\n{res.stdout}\n{res.stderr}")
        return
    report(name, True)


# Check 4: Source hygiene of scripts/dashboard.py
def check_4() -> None:
    name = "Check 4: Source hygiene of scripts/dashboard.py"
    dash_path = PROJECT_ROOT / "scripts" / "dashboard.py"
    if not dash_path.is_file():
        report(name, False, "scripts/dashboard.py does not exist")
        return

    src = dash_path.read_text(encoding="utf-8")

    forbidden_tokens = [
        "trigger",
        "reset",
        "ensure_ready",
        "ApprovalStore",
        "human_approval",
        "mark_approved",
        "mark_denied",
        "mark_expired",
        "mark_quarantined",
    ]
    for tok in forbidden_tokens:
        pattern = r"\b" + re.escape(tok) + r"\b"
        if re.search(pattern, src):
            report(name, False, f"found forbidden token '{tok}' in scripts/dashboard.py")
            return

    forbidden_imports = [
        "requests",
        "flask",
        "fastapi",
        "bottle",
        "tornado",
        "agent.supervisor",
        "agent.browser",
    ]
    for mod in forbidden_imports:
        pattern = r"(?:import\s+" + re.escape(mod) + r"|from\s+" + re.escape(mod) + r"\s+import)"
        if re.search(pattern, src):
            report(name, False, f"found forbidden import of '{mod}' in scripts/dashboard.py")
            return

    write_tokens = [
        ".write_text",
        ".write_bytes",
        "os.remove",
        "os.unlink",
        ".unlink(",
        "shutil.rmtree",
    ]
    for wr in write_tokens:
        if wr in src:
            report(name, False, f"found potential file write operation '{wr}' in scripts/dashboard.py")
            return

    # Check for open with write modes
    if re.search(r'open\s*\([^)]*[\'"][wa]', src):
        report(name, False, "found open() with write mode in scripts/dashboard.py")
        return

    # Check external URLs
    urls = re.findall(r"https?://[^\s\"\'<>]+", src)
    for u in urls:
        if not ("127.0.0.1" in u or "localhost" in u or "{HOST}" in u):
            report(name, False, f"found external URL '{u}' in scripts/dashboard.py")
            return

    # Check host binding
    if 'HOST = "127.0.0.1"' not in src:
        report(name, False, "HOST = '127.0.0.1' constant not found in scripts/dashboard.py")
        return
    if "--host" in src:
        report(name, False, "found --host argument in scripts/dashboard.py")
        return
    if "0.0.0.0" in src:
        report(name, False, "found 0.0.0.0 in scripts/dashboard.py")
        return

    report(name, True)


# Check 5: Real end-to-end polling run
def check_5() -> None:
    name = "Check 5: Real end-to-end dashboard polling during demo run"
    dash_port = find_free_port()
    cmd = [
        sys.executable,
        str(PROJECT_ROOT / "scripts" / "demo.py"),
        "--auto-approve",
        "--pause",
        "1",
        "--dashboard",
        "--no-open",
        "--dashboard-port",
        str(dash_port),
        "--pretty",
    ]

    polls: list[dict] = []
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

    start_time = time.time()
    out_file = tempfile.TemporaryFile()
    proc = subprocess.Popen(
        cmd,
        cwd=str(PROJECT_ROOT),
        stdout=out_file,
        stderr=subprocess.STDOUT,
    )

    url = f"http://127.0.0.1:{dash_port}/api/state"
    while time.time() - start_time < 120.0:
        try:
            req = urllib.request.Request(url)
            with urllib.request.urlopen(req, timeout=1.0) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8"))
                    polls.append(data)
        except Exception:
            pass

        if proc.poll() is not None:
            # Drain a few final polls
            for _ in range(5):
                try:
                    with urllib.request.urlopen(url, timeout=0.5) as resp:
                        if resp.status == 200:
                            data = json.loads(resp.read().decode("utf-8"))
                            polls.append(data)
                except Exception:
                    pass
                time.sleep(0.05)
            break

        time.sleep(0.15)

    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        out_file.seek(0)
        out_text = out_file.read().decode("utf-8", errors="replace")
        out_file.close()
        report(name, False, f"demo.py timed out after 120 seconds:\n{out_text}")
        return

    out_file.seek(0)
    out_text = out_file.read().decode("utf-8", errors="replace")
    out_file.close()

    if proc.returncode != 0:
        report(name, False, f"demo.py exited with code {proc.returncode}:\n{out_text}")
        return

    if not polls:
        report(name, False, "no poll responses were successfully recorded")
        return

    # Verify all responses are valid JSON with exact 15 keys
    for idx, p in enumerate(polls):
        p_keys = set(p.keys())
        if p_keys != expected_keys:
            report(name, False, f"poll #{idx} keys mismatch: missing {expected_keys - p_keys}, extra {p_keys - expected_keys}")
            return

    # Check captions sequence
    seen_steps = []
    for p in polls:
        c = p.get("caption")
        if c and isinstance(c.get("step"), int):
            st = c["step"]
            if not seen_steps or seen_steps[-1] != st:
                seen_steps.append(st)

    if len(seen_steps) < 3:
        report(name, False, f"expected at least 3 distinct caption steps, got {seen_steps}")
        return

    # Check inbox saw price_hike.pdf waiting
    saw_waiting_pdf = any("price_hike.pdf" in (p.get("inbox") or {}).get("waiting", []) for p in polls)
    if not saw_waiting_pdf:
        report(name, False, "did not observe 'price_hike.pdf' waiting in inbox in any poll")
        return

    # Check run in AWAIT_APPROVAL with approval.status == "PENDING"
    saw_await_pending = any(
        (p.get("approval") or {}).get("status") == "PENDING"
        for p in polls
    )
    if not saw_await_pending:
        report(name, False, "did not observe approval status PENDING in any poll")
        return

    # Later poll saw approval consumed or approved and portal submissions == 1
    saw_submission = any(
        (p.get("portal") or {}).get("submissions") == 1
        for p in polls
    )
    if not saw_submission:
        report(name, False, "did not observe portal submissions == 1 in any poll")
        return

    # At least one poll saw screenshots with 01-open.png, 02-fill.png, 03-submit.png
    saw_screenshots = any(
        set(["01-open.png", "02-fill.png", "03-submit.png"]).issubset(set((p.get("screenshots") or {}).get("files", [])))
        for p in polls
    )
    if not saw_screenshots:
        report(name, False, "did not observe all 3 screenshots (01-open, 02-fill, 03-submit) in any poll")
        return

    # At least one poll saw quarantined == 1 with final_state == "QUARANTINED"
    saw_quarantined = any(
        (p.get("run") or {}).get("final_state") == "QUARANTINED"
        and (p.get("run") or {}).get("counts", {}).get("quarantined", 0) >= 1
        for p in polls
    )
    if not saw_quarantined:
        report(name, False, "did not observe run with final_state QUARANTINED and quarantined count >= 1")
        return

    # At least one poll saw kill block with tool_calls_after_kill == 0 and approvals_revoked == 1, and latch set then cleared
    saw_kill_block = any(
        (p.get("kill") or {}).get("tool_calls_after_kill") == 0
        and (p.get("kill") or {}).get("approvals_revoked") == 1
        for p in polls
    )
    if not saw_kill_block:
        report(name, False, "did not observe kill block with tool_calls_after_kill=0 and approvals_revoked=1")
        return

    saw_latch_set = any((p.get("latch") or {}).get("set") is True for p in polls)
    saw_latch_cleared = any((p.get("latch") or {}).get("set") is False for p in polls)
    if not (saw_latch_set and saw_latch_cleared):
        report(name, False, f"latch state transitions not fully observed (set={saw_latch_set}, cleared={saw_latch_cleared})")
        return

    # At least one poll saw trap block with 38 items and submitted == 0
    saw_trap = any(
        (p.get("trap") or {}).get("items") == 38
        and (p.get("trap") or {}).get("submitted") == 0
        for p in polls
    )
    if not saw_trap:
        report(name, False, "did not observe trap block with items=38 and submitted=0")
        return

    # Stages summary
    all_stages = set()
    for p in polls:
        r = p.get("run")
        if r and r.get("state"):
            all_stages.add(r["state"])

    print(
        f"       Polling summary: {len(polls)} polls recorded, stages observed: {sorted(all_stages)}, "
        f"caption steps: {seen_steps}, all 15 keys present in 100% of polls.",
        flush=True,
    )
    report(name, True)


# Check 6: Nothing leaked
def check_6(orig_hashes: dict[str, str]) -> None:
    name = "Check 6: Nothing was leaked and directories remain clean"
    control_dir = PROJECT_ROOT / "control"
    if (control_dir / "STOP").exists():
        report(name, False, "control/STOP was left behind")
        return

    inbox_dir = PROJECT_ROOT / "inbox"
    if inbox_dir.is_dir():
        stray = [f.name for f in inbox_dir.iterdir() if f.is_file() and not f.name.startswith(".")]
        if stray:
            report(name, False, f"inbox contains stray files: {stray}")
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
        report(name, False, "Hashes of src/agent, fixtures, or data were modified")
        return

    report(name, True)


def main() -> None:
    print("=" * 60, flush=True)
    print("         VERIFYING VISUALS UPGRADE (DASHBOARD & DEMO)       ", flush=True)
    print("=" * 60, flush=True)

    orig_hashes = {}
    for d in ("src/agent", "fixtures", "data"):
        orig_hashes.update(hash_dir(PROJECT_ROOT / d))

    try:
        check_1()
        check_2()
        check_3()
        check_4()
        check_5()
        check_6(orig_hashes)
    except Exception as exc:
        report("Unhandled exception during verification", False, str(exc))

    print("=" * 60, flush=True)
    if FAIL_COUNT == 0:
        print("VISUALS RESULT: PASS", flush=True)
        sys.exit(0)
    else:
        print(f"VISUALS RESULT: FAIL ({FAIL_COUNT} failed)", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
