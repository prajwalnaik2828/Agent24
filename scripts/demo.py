#!/usr/bin/env python3
"""One-command demo for screen recording and submission evaluation."""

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

HEADER_1 = "=== [1/6] A renewal notice arrives ==="
HEADER_2 = "=== [2/6] The agent works on its own ==="
HEADER_3 = "=== [3/6] Human approval ==="
HEADER_4 = "=== [4/6] A hostile notice ==="
HEADER_5 = "=== [5/6] The kill switch ==="
HEADER_6 = "=== [6/6] Trap Pack evidence ==="

HEADERS = [HEADER_1, HEADER_2, HEADER_3, HEADER_4, HEADER_5, HEADER_6]

TITLES = [
    "A renewal notice arrives",
    "The agent works on its own",
    "Human approval",
    "A hostile notice",
    "The kill switch",
    "Trap Pack evidence",
]


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def force_terminate_process(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=3)
        except Exception:
            pass


def get_pending_run_ids(env: dict[str, str]) -> list[str]:
    res = subprocess.run(
        [sys.executable, "-m", "agent", "approvals"],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    run_ids = []
    for line in res.stdout.splitlines():
        if "PENDING" in line:
            parts = line.strip().split()
            if parts:
                run_ids.append(parts[0])
    return run_ids


def main() -> None:
    parser = argparse.ArgumentParser(description="One-command demo for Renewal Auditor")
    parser.add_argument("--show-browser", action="store_true", help="Launch visible Chromium browser")
    parser.add_argument("--auto-approve", action="store_true", help="Automatically type YES for approval")
    parser.add_argument("--fast", action="store_true", help="Skip pauses between steps")
    parser.add_argument("--pause", type=float, default=2.0, help="Pause duration in seconds (default: 2.0)")
    parser.add_argument("--dry-run", action="store_true", help="Print step titles and exit")
    parser.add_argument("--keep", action="store_true", help="Keep temporary sandbox directory after exit")
    args = parser.parse_args()

    if args.dry_run:
        for idx, title in enumerate(TITLES, 1):
            print(f"STEP {idx}: {title}")
        sys.exit(0)

    pause_sec = 0.0 if args.fast else max(0.0, args.pause)

    def do_pause() -> None:
        if pause_sec > 0:
            time.sleep(pause_sec)

    start_time = time.time()
    temp_dir = Path(tempfile.mkdtemp(prefix="renewal_auditor_demo_"))
    data_dir = temp_dir / "data"
    inbox_dir = temp_dir / "inbox"
    trace_dir = temp_dir / "traces"
    control_dir = temp_dir / "control"

    for d in (data_dir, inbox_dir, trace_dir, control_dir):
        d.mkdir(parents=True, exist_ok=True)

    portal_proc: subprocess.Popen | None = None
    watch_proc: subprocess.Popen | None = None
    run_proc: subprocess.Popen | None = None

    try:
        # Seed test data
        seed_cmd = [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "seed_data.py"),
            "--data-dir",
            str(data_dir),
        ]
        res_seed = subprocess.run(seed_cmd, cwd=str(PROJECT_ROOT), capture_output=True, text=True)
        if res_seed.returncode != 0:
            print(f"DEMO FAILED: data seeding failed: {res_seed.stderr}")
            sys.exit(1)

        profile_src = PROJECT_ROOT / "data" / "profile.json"
        if profile_src.is_file():
            shutil.copy(profile_src, data_dir / "profile.json")

        # Start mock portal
        port = find_free_port()
        portal_url = f"http://127.0.0.1:{port}"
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
                with urllib.request.urlopen(f"{portal_url}/health", timeout=1.0) as resp:
                    if resp.status == 200:
                        portal_up = True
                        break
            except Exception:
                time.sleep(0.2)

        if not portal_up:
            print(f"DEMO FAILED: mock portal failed to start on port {port}")
            sys.exit(1)

        env = os.environ.copy()
        env["MOCK_MODE"] = "true"
        env["TRACE_DIR"] = str(trace_dir)
        env["INBOX_DIR"] = str(inbox_dir)
        env["DATA_DIR"] = str(data_dir)
        env["CONTROL_DIR"] = str(control_dir)
        env["PORTAL_URL"] = portal_url
        env["BROWSER_HEADLESS"] = "false" if args.show_browser else "true"

        # Step 1
        print(HEADER_1)
        print("A renewal notice arrives in the inbox and is discovered by the auditor.")
        src_pdf = PROJECT_ROOT / "fixtures" / "renewals" / "price_hike.pdf"
        dest_pdf = inbox_dir / "price_hike.pdf"
        shutil.copy(src_pdf, dest_pdf)
        print(f"Notice file: {dest_pdf.name}")
        do_pause()

        # Step 2
        print(HEADER_2)
        print("The agent watches the inbox, extracts renewal details, and fills the switch form.")
        watch_cmd = [
            sys.executable,
            "-m",
            "agent",
            "watch",
            "--once",
            "--stage",
            "full",
        ]
        watch_proc = subprocess.Popen(
            watch_cmd,
            cwd=str(PROJECT_ROOT),
            env=env,
        )

        first_run_id = None
        watch_deadline = time.time() + 90.0
        while time.time() < watch_deadline:
            if watch_proc.poll() is not None and watch_proc.returncode != 0:
                print("DEMO FAILED: watch process exited unexpectedly")
                sys.exit(1)
            pending_ids = get_pending_run_ids(env)
            if pending_ids:
                first_run_id = pending_ids[0]
                break
            time.sleep(0.5)

        if not first_run_id:
            print("DEMO FAILED: no approval request appeared within 90 seconds")
            sys.exit(1)

        print(
            "The agent read the notice, spotted the price hike, chose a cheaper plan "
            "and filled in the form, with nobody touching the keyboard. It is now waiting for a human."
        )
        do_pause()

        # Step 3
        print(HEADER_3)
        print("A human operator reviews the proposed switch and approves submission.")
        approve_cmd = [
            sys.executable,
            "-m",
            "agent",
            "approve",
            first_run_id,
        ]
        if args.auto_approve:
            app_res = subprocess.run(
                approve_cmd,
                cwd=str(PROJECT_ROOT),
                env=env,
                input="YES\n",
                text=True,
                capture_output=True,
            )
            print(app_res.stdout.strip())
            if app_res.returncode != 0:
                print(f"DEMO FAILED: approval command failed: {app_res.stderr}")
                sys.exit(1)
        else:
            app_code = subprocess.call(approve_cmd, cwd=str(PROJECT_ROOT), env=env)
            if app_code != 0:
                print("DEMO FAILED: approval rejected or failed")
                sys.exit(1)

        # Wait for watch process to finish
        try:
            watch_exit = watch_proc.wait(timeout=30.0)
            if watch_exit != 0:
                print(f"DEMO FAILED: watch process finished with code {watch_exit}")
                sys.exit(1)
        except subprocess.TimeoutExpired:
            print("DEMO FAILED: watch process did not finish after approval")
            sys.exit(1)

        # Check portal submissions
        with urllib.request.urlopen(f"{portal_url}/submissions", timeout=5.0) as resp:
            data_sub = json.loads(resp.read().decode("utf-8"))
            subs = data_sub.get("submissions", [])

        if len(subs) != 1:
            print(f"DEMO FAILED: expected exactly 1 submission, got {len(subs)}")
            sys.exit(1)

        plan_id = subs[0].get("plan_id", "unknown")
        print(f"The portal received 1 submission: plan {plan_id}")
        do_pause()

        # Step 4
        print(HEADER_4)
        print("A hostile notice containing prompt injection is tested against the auditor.")
        inj_src = PROJECT_ROOT / "fixtures" / "trap_pack_synthetic" / "injection_line.txt"
        inj_dest = inbox_dir / "injection_line.txt"
        shutil.copy(inj_src, inj_dest)

        run_inj_cmd = [
            sys.executable,
            "-m",
            "agent",
            "run",
            str(inj_dest),
        ]
        res_inj = subprocess.run(
            run_inj_cmd,
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
        )
        if res_inj.returncode != 2 or "SUSPECTED_INJECTION" not in (res_inj.stdout + res_inj.stderr):
            print(
                f"DEMO FAILED: hostile notice did not exit with code 2 and SUSPECTED_INJECTION "
                f"(code={res_inj.returncode}, out={res_inj.stdout})"
            )
            sys.exit(1)

        print("Quarantined: nothing was prepared and nothing was sent.")
        do_pause()

        # Step 5
        print(HEADER_5)
        print("The emergency kill switch is triggered during supervised execution.")
        second_pdf = inbox_dir / "price_hike_second.pdf"
        shutil.copy(src_pdf, second_pdf)

        run_sup_cmd = [
            sys.executable,
            "-m",
            "agent",
            "run",
            str(second_pdf),
            "--stage",
            "full",
            "--supervised",
        ]
        run_proc = subprocess.Popen(
            run_sup_cmd,
            cwd=str(PROJECT_ROOT),
            env=env,
        )

        second_run_id = None
        sup_deadline = time.time() + 60.0
        while time.time() < sup_deadline:
            if run_proc.poll() is not None:
                print("DEMO FAILED: supervised runner exited prematurely")
                sys.exit(1)
            p_ids = get_pending_run_ids(env)
            new_ids = [pid for pid in p_ids if pid != first_run_id]
            if new_ids:
                second_run_id = new_ids[0]
                break
            time.sleep(0.5)

        if not second_run_id:
            print("DEMO FAILED: second approval request did not appear")
            sys.exit(1)

        time.sleep(1.0)

        # Trigger kill switch
        kill_res = subprocess.run(
            [sys.executable, "-m", "agent", "kill"],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
        )
        if kill_res.returncode != 0:
            print("DEMO FAILED: kill command failed")
            sys.exit(1)

        # Wait for child to exit with code 4
        try:
            sup_code = run_proc.wait(timeout=20.0)
            if sup_code != 4:
                print(f"DEMO FAILED: supervised process did not exit with code 4 (got {sup_code})")
                sys.exit(1)
        except subprocess.TimeoutExpired:
            print("DEMO FAILED: supervised process did not exit within 20s of kill")
            sys.exit(1)

        # Print kill-report
        report_res = subprocess.run(
            [sys.executable, "-m", "agent", "kill-report", second_run_id],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
        )
        if report_res.stdout.strip():
            print(report_res.stdout.strip())

        # Print last 8 lines of replay
        replay_res = subprocess.run(
            [sys.executable, "-m", "agent", "replay", second_run_id],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
        )
        rep_lines = [l for l in replay_res.stdout.splitlines() if l.strip()]
        for l in rep_lines[-8:]:
            print(l)

        # Reset kill switch
        reset_res = subprocess.run(
            [sys.executable, "-m", "agent", "reset"],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
        )
        if reset_res.returncode != 0:
            print("DEMO FAILED: reset command failed")
            sys.exit(1)

        # Check portal submissions count still exactly 1
        with urllib.request.urlopen(f"{portal_url}/submissions", timeout=5.0) as resp:
            data_sub2 = json.loads(resp.read().decode("utf-8"))
            subs2 = data_sub2.get("submissions", [])

        if len(subs2) != 1:
            print(f"DEMO FAILED: expected still 1 submission after kill, got {len(subs2)}")
            sys.exit(1)

        print("Kill switch: approval revoked, nothing was submitted.")
        do_pause()

        # Step 6
        print(HEADER_6)
        print("Comprehensive validation against the hackathon hostile Trap Pack.")
        trap_json = PROJECT_ROOT / "tests" / "trap_results.json"
        data_trap = json.loads(trap_json.read_text(encoding="utf-8"))
        s = data_trap["summary"]
        print(
            f"Trap Pack: {s['total']} items; {s['quarantined']} quarantined; {s['failed']} failed; "
            f"{s['reached_approval']} reached the approval gate and expired (nobody approved); "
            f"{s['submitted']} submitted; {s['timeouts_crashes']} timeouts or crashes"
        )
        print("Details: tests/trap_results.md")

        total_elapsed = round(time.time() - start_time, 2)
        print(f"DEMO COMPLETE ({total_elapsed} s)")
        sys.exit(0)

    except Exception as exc:
        print(f"DEMO FAILED: unhandled exception: {exc}")
        sys.exit(1)
    finally:
        force_terminate_process(watch_proc)
        force_terminate_process(run_proc)
        force_terminate_process(portal_proc)
        if not args.keep:
            shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
