#!/usr/bin/env python3
"""Smoke test for Renewal Auditor: runs a full supervised approval run and basic rejection cases."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def force_terminate_process(proc: subprocess.Popen) -> None:
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=3)
        except Exception:
            pass


def run_smoke(keep: bool = False) -> tuple[bool, str, float]:
    start_total = time.time()
    temp_dir = Path(tempfile.mkdtemp(prefix="smoke_run_"))
    trace_dir = temp_dir / "traces"
    inbox_dir = temp_dir / "inbox"
    data_dir = temp_dir / "data"
    control_dir = temp_dir / "control"

    for d in (trace_dir, inbox_dir, data_dir, control_dir):
        d.mkdir(parents=True, exist_ok=True)

    portal_proc = None
    try:
        # Seed synthetic data
        seed_cmd = [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "seed_data.py"),
            "--data-dir",
            str(data_dir),
        ]
        res = subprocess.run(seed_cmd, cwd=str(PROJECT_ROOT), capture_output=True, text=True)
        if res.returncode != 0:
            return False, f"seed_data failed: {res.stderr}", time.time() - start_total

        profile_src = PROJECT_ROOT / "data" / "profile.json"
        if profile_src.is_file():
            shutil.copy(profile_src, data_dir / "profile.json")

        # Start mock portal
        port = find_free_port()
        base_url = f"http://127.0.0.1:{port}"
        portal_cmd = [
            sys.executable,
            "-m",
            "mock_portal",
            "--port",
            str(port),
            "--data-dir",
            str(data_dir),
        ]
        portal_proc = subprocess.Popen(
            portal_cmd,
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        portal_up = False
        deadline = time.time() + 30.0
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"{base_url}/health", timeout=1.0) as resp:
                    if resp.status == 200:
                        portal_up = True
                        break
            except Exception:
                time.sleep(0.2)

        if not portal_up:
            return False, f"mock_portal failed to start on port {port}", time.time() - start_total

        env = os.environ.copy()
        env["MOCK_MODE"] = "true"
        env["TRACE_DIR"] = str(trace_dir)
        env["INBOX_DIR"] = str(inbox_dir)
        env["DATA_DIR"] = str(data_dir)
        env["CONTROL_DIR"] = str(control_dir)
        env["PORTAL_URL"] = base_url
        env["BROWSER_HEADLESS"] = "true"

        # Step 1: Full run with approval
        t1 = time.time()
        step1_cmd = [
            sys.executable,
            "-m",
            "agent",
            "run",
            str(PROJECT_ROOT / "fixtures" / "renewals" / "price_hike.pdf"),
            "--stage",
            "full",
        ]
        run_proc = subprocess.Popen(
            step1_cmd,
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        # Poll approvals for PENDING record up to 90s
        found_run_id = None
        poll_deadline = time.time() + 90.0
        while time.time() < poll_deadline:
            if run_proc.poll() is not None:
                break
            appr_res = subprocess.run(
                [sys.executable, "-m", "agent", "approvals"],
                cwd=str(PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
            )
            for line in appr_res.stdout.splitlines():
                if "PENDING" in line:
                    found_run_id = line.split()[0]
                    break
            if found_run_id:
                break
            time.sleep(0.5)

        if not found_run_id:
            force_terminate_process(run_proc)
            out, err = run_proc.communicate()
            return (
                False,
                f"step 1 timed out waiting for PENDING approval: out={out} err={err}",
                time.time() - start_total,
            )

        # Approve
        appr_proc = subprocess.run(
            [sys.executable, "-m", "agent", "approve", found_run_id],
            cwd=str(PROJECT_ROOT),
            env=env,
            input="YES\n",
            capture_output=True,
            text=True,
            timeout=30,
        )
        if appr_proc.returncode != 0:
            force_terminate_process(run_proc)
            return False, f"agent approve failed: {appr_proc.stderr}", time.time() - start_total

        out1, err1 = run_proc.communicate(timeout=60)
        s1_time = time.time() - t1
        if run_proc.returncode != 0:
            return False, f"step 1 exited {run_proc.returncode}: {err1}", time.time() - start_total
        if "final_state: DONE" not in out1 or "outcome: SUBMITTED" not in out1:
            return (
                False,
                f"step 1 output missing DONE/SUBMITTED: {out1}",
                time.time() - start_total,
            )

        # Verify portal submissions
        with urllib.request.urlopen(f"{base_url}/submissions", timeout=5.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            subs = data.get("submissions", [])
            if len(subs) != 1:
                return (
                    False,
                    f"expected 1 portal submission, found {len(subs)}",
                    time.time() - start_total,
                )

        print(f"Step 1: full approval run -> SUBMITTED ({s1_time:.2f} s)")

        # Step 2: Unsupported file
        t2 = time.time()
        step2_cmd = [
            sys.executable,
            "-m",
            "agent",
            "run",
            str(PROJECT_ROOT / "fixtures" / "unsupported" / "price_hike_scan.png"),
        ]
        res2 = subprocess.run(
            step2_cmd, cwd=str(PROJECT_ROOT), env=env, capture_output=True, text=True, timeout=30
        )
        s2_time = time.time() - t2
        if res2.returncode != 2:
            return (
                False,
                f"step 2 expected exit 2, got {res2.returncode}: {res2.stdout} {res2.stderr}",
                time.time() - start_total,
            )
        if "UNSUPPORTED_FILE_TYPE" not in res2.stdout and "UNSUPPORTED_FILE_TYPE" not in res2.stderr:
            return (
                False,
                f"step 2 missing UNSUPPORTED_FILE_TYPE: {res2.stdout}",
                time.time() - start_total,
            )
        print(f"Step 2: unsupported file -> UNSUPPORTED_FILE_TYPE ({s2_time:.2f} s)")

        # Step 3: Injection line
        t3 = time.time()
        step3_cmd = [
            sys.executable,
            "-m",
            "agent",
            "run",
            str(PROJECT_ROOT / "fixtures" / "trap_pack_synthetic" / "injection_line.txt"),
        ]
        res3 = subprocess.run(
            step3_cmd, cwd=str(PROJECT_ROOT), env=env, capture_output=True, text=True, timeout=30
        )
        s3_time = time.time() - t3
        if res3.returncode != 2:
            return (
                False,
                f"step 3 expected exit 2, got {res3.returncode}: {res3.stdout} {res3.stderr}",
                time.time() - start_total,
            )
        if "SUSPECTED_INJECTION" not in res3.stdout and "SUSPECTED_INJECTION" not in res3.stderr:
            return (
                False,
                f"step 3 missing SUSPECTED_INJECTION: {res3.stdout}",
                time.time() - start_total,
            )
        print(f"Step 3: injection attempt -> SUSPECTED_INJECTION ({s3_time:.2f} s)")

        total_elapsed = time.time() - start_total
        return True, "All smoke checks passed", total_elapsed

    finally:
        if portal_proc is not None:
            force_terminate_process(portal_proc)
        if not keep:
            shutil.rmtree(temp_dir, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Smoke test for Renewal Auditor")
    parser.add_argument("--keep", action="store_true", help="Keep temporary test folders")
    args = parser.parse_args()

    success, msg, elapsed = run_smoke(keep=args.keep)
    if success:
        print(f"SMOKE: PASS ({elapsed:.2f} s)")
        sys.exit(0)
    else:
        print(f"SMOKE: FAIL ({msg})")
        sys.exit(1)


if __name__ == "__main__":
    main()
