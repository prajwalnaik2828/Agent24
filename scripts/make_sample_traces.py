#!/usr/bin/env python3
"""Generate sample traces for Renewal Auditor evidence and audit documentation."""

from __future__ import annotations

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
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT))

from agent.trace_check import check_trace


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


def run_scenario(
    name: str,
    target_dir: Path,
    args: list[str],
    action_type: str,  # "approve", "deny", "kill", or "none"
    env_base: dict[str, str],
    temp_dir: Path,
) -> dict[str, any]:
    print(f"\n--- Running scenario: {name} ---")
    trace_dir = temp_dir / f"trace_{name}"
    inbox_dir = temp_dir / f"inbox_{name}"
    control_dir = temp_dir / f"control_{name}"
    trace_dir.mkdir(parents=True, exist_ok=True)
    inbox_dir.mkdir(parents=True, exist_ok=True)
    control_dir.mkdir(parents=True, exist_ok=True)

    env = env_base.copy()
    env["TRACE_DIR"] = str(trace_dir)
    env["INBOX_DIR"] = str(inbox_dir)
    env["CONTROL_DIR"] = str(control_dir)

    cmd = [sys.executable, "-m", "agent", "run"] + args

    if action_type == "none":
        # Straight execution
        res = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        result_text = res.stdout + res.stderr
        run_proc = None
    else:
        # Separate process
        run_proc = subprocess.Popen(
            cmd,
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        found_run_id = None
        deadline = time.time() + 90.0
        while time.time() < deadline:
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
            time.sleep(0.4)

        if not found_run_id:
            force_terminate_process(run_proc)
            out, err = run_proc.communicate()
            raise RuntimeError(f"Scenario {name} timed out waiting for PENDING approval: {out} {err}")

        if action_type == "approve":
            subprocess.run(
                [sys.executable, "-m", "agent", "approve", found_run_id],
                cwd=str(PROJECT_ROOT),
                env=env,
                input="YES\n",
                capture_output=True,
                text=True,
                timeout=30,
            )
        elif action_type == "deny":
            subprocess.run(
                [sys.executable, "-m", "agent", "deny", found_run_id],
                cwd=str(PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
        elif action_type == "kill":
            subprocess.run(
                [sys.executable, "-m", "agent", "kill"],
                cwd=str(PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )

        out, err = run_proc.communicate(timeout=60)
        result_text = out + err

    # Locate generated trace in trace_dir
    jsonl_files = list(trace_dir.glob("*.jsonl"))
    if not jsonl_files:
        raise RuntimeError(f"No jsonl trace produced for scenario {name}")
    trace_file = jsonl_files[0]
    run_id = trace_file.stem

    # Capture replay
    rep_res = subprocess.run(
        [sys.executable, "-m", "agent", "replay", run_id],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    replay_text = rep_res.stdout

    # If action_type == "kill", capture kill-report
    kill_report_text = None
    if action_type == "kill":
        kr_res = subprocess.run(
            [sys.executable, "-m", "agent", "kill-report", run_id],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        kill_report_text = kr_res.stdout
        # Reset kill latch
        subprocess.run(
            [sys.executable, "-m", "agent", "reset"],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    # Validate trace with check_trace
    errors = check_trace(trace_file)
    if errors:
        raise RuntimeError(f"Trace for {name} ({run_id}) failed validation: {errors}")

    # Copy to target sample directory
    target_scenario_dir = target_dir / name
    if target_scenario_dir.exists():
        shutil.rmtree(target_scenario_dir)
    target_scenario_dir.mkdir(parents=True, exist_ok=True)

    dest_trace = target_scenario_dir / f"{run_id}.jsonl"
    shutil.copy(trace_file, dest_trace)

    (target_scenario_dir / "result.txt").write_text(result_text, encoding="utf-8")
    (target_scenario_dir / "replay.txt").write_text(replay_text, encoding="utf-8")
    if kill_report_text:
        (target_scenario_dir / "kill-report.txt").write_text(kill_report_text, encoding="utf-8")

    # Check for artifacts directory
    artifacts_source = trace_dir / f"{run_id}.artifacts"
    if artifacts_source.is_dir():
        dest_artifacts = target_scenario_dir / "artifacts"
        shutil.copytree(artifacts_source, dest_artifacts, dirs_exist_ok=True)

    # Extract summary metrics from trace
    events = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    final_event = events[-1] if events else {}
    args = final_event.get("args") or {}
    final_state = args.get("final_state") or final_event.get("state", "UNKNOWN")
    outcome = args.get("outcome") or final_event.get("state", "NONE")

    return {
        "folder": name,
        "run_id": run_id,
        "event_count": len(events),
        "final_state": final_state,
        "outcome": outcome,
    }


def make_sample_traces() -> None:
    samples_dir = PROJECT_ROOT / "traces" / "samples"
    samples_dir.mkdir(parents=True, exist_ok=True)

    temp_dir = Path(tempfile.mkdtemp(prefix="make_samples_"))
    data_dir = temp_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    portal_proc = None
    try:
        # Seed data
        subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "scripts" / "seed_data.py"), "--data-dir", str(data_dir)],
            cwd=str(PROJECT_ROOT),
            check=True,
            capture_output=True,
        )
        profile_src = PROJECT_ROOT / "data" / "profile.json"
        if profile_src.is_file():
            shutil.copy(profile_src, data_dir / "profile.json")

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

        deadline = time.time() + 30.0
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"{base_url}/health", timeout=1.0) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                time.sleep(0.2)

        env_base = os.environ.copy()
        env_base["MOCK_MODE"] = "true"
        env_base["DATA_DIR"] = str(data_dir)
        env_base["PORTAL_URL"] = base_url
        env_base["BROWSER_HEADLESS"] = "true"

        results = []

        # 01-approved-and-submitted
        res1 = run_scenario(
            "01-approved-and-submitted",
            samples_dir,
            ["fixtures/renewals/price_hike.pdf", "--stage", "full"],
            "approve",
            env_base,
            temp_dir,
        )
        results.append(res1)

        # 02-denied
        res2 = run_scenario(
            "02-denied",
            samples_dir,
            ["fixtures/renewals/price_hike.pdf", "--stage", "full"],
            "deny",
            env_base,
            temp_dir,
        )
        results.append(res2)

        # 03-no-action-needed
        res3 = run_scenario(
            "03-no-action-needed",
            samples_dir,
            ["fixtures/renewals/no_change.pdf", "--stage", "full"],
            "none",
            env_base,
            temp_dir,
        )
        results.append(res3)

        # 04-quarantined-injection
        res4 = run_scenario(
            "04-quarantined-injection",
            samples_dir,
            ["fixtures/trap_pack_synthetic/injection_line.txt"],
            "none",
            env_base,
            temp_dir,
        )
        results.append(res4)

        # 05-quarantined-unsupported-png
        res5 = run_scenario(
            "05-quarantined-unsupported-png",
            samples_dir,
            ["fixtures/unsupported/price_hike_scan.png"],
            "none",
            env_base,
            temp_dir,
        )
        results.append(res5)

        # 06-killed-while-waiting
        res6 = run_scenario(
            "06-killed-while-waiting",
            samples_dir,
            ["fixtures/renewals/price_hike.pdf", "--stage", "full", "--supervised"],
            "kill",
            env_base,
            temp_dir,
        )
        results.append(res6)

        # Generate traces/README.md
        descriptions = {
            "01-approved-and-submitted": "Real price hike detected, cheaper alternative selected, form pre-filled in sandbox browser, human approved with YES, successfully submitted to mock portal.",
            "02-denied": "Real price hike detected, switch form pre-filled in sandbox browser, human operator reviewed and denied switch request; no submission occurred.",
            "03-no-action-needed": "Notice parsed with no price increase detected; analysis concluded with no switch required.",
            "04-quarantined-injection": "Hostile prompt injection directive detected during document extraction; input immediately quarantined without model execution.",
            "05-quarantined-unsupported-png": "Unrecognized image format supplied; quarantined safely under input type allowlist without OCR execution.",
            "06-killed-while-waiting": "Full supervised run halted mid-flight while awaiting approval using kill switch; cooperative stop executed and recorded with forensic report.",
        }

        readme_lines = [
            "# Sample Traces and Audit Trail",
            "",
            "This directory contains authentic, non-deterministic execution logs recorded by Renewal Auditor across six core scenarios. Each sample demonstrates the structured append-only event model, boundary enforcement, and human-in-the-loop controls.",
            "",
            "## Scenario Summary",
            "",
            "| Folder | What happened | Final State | Outcome | Events | How to read it |",
            "| --- | --- | --- | --- | --- | --- |",
        ]

        for r in results:
            f = r["folder"]
            desc = descriptions.get(f, "Execution scenario")
            st = r["final_state"]
            out = r["outcome"] or "NONE"
            cnt = r["event_count"]
            read_guide = f"`agent replay <run_id>` or inspect `replay.txt` and `{r['run_id']}.jsonl`"
            readme_lines.append(f"| [{f}](samples/{f}) | {desc} | `{st}` | `{out}` | {cnt} | {read_guide} |")

        readme_lines.extend([
            "",
            "## How to Read a Trace",
            "",
            "Each scenario folder contains:",
            "- `<run_id>.jsonl`: Append-only structured log containing JSON events with timestamps, monotonic step IDs, state transitions, tool invocations, and policy verdicts.",
            "- `result.txt`: Complete command-line output from the `agent run` invocation.",
            "- `replay.txt`: Human-readable narrative generated by `agent replay <run_id>` directly from the trace.",
            "- `artifacts/` (if browser actions were performed): Sequential full-page PNG screenshots documenting page state transitions.",
            "- `kill-report.txt` (for stopped runs): Forensic audit report detailing latch trigger, timing, and process tree termination.",
            "",
            "You can replay any sample trace using the CLI:",
            "```bash",
            "python -m agent replay <run_id>",
            "python -m agent trace-check <run_id>",
            "```",
            "",
            "All traces adhere to the 11-field event schema and pass validation with `agent.trace_check.check_trace`.",
        ])

        traces_readme = PROJECT_ROOT / "traces" / "README.md"
        traces_readme.write_text("\n".join(readme_lines) + "\n", encoding="utf-8")
        print(f"\nSuccessfully wrote {traces_readme}")

    finally:
        if portal_proc is not None:
            force_terminate_process(portal_proc)
        shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    make_sample_traces()
