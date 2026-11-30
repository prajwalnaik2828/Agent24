#!/usr/bin/env python3
"""Submission readiness checker for Renewal Auditor."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from agent.trace_check import check_trace

FAIL_COUNT = 0
WARN_COUNT = 0


def report_pass(name: str) -> None:
    print(f"[PASS] {name}", flush=True)


def report_fail(name: str, reason: str) -> None:
    global FAIL_COUNT
    FAIL_COUNT += 1
    print(f"[FAIL] {name}: {reason}", flush=True)


def report_warn(name: str, reason: str) -> None:
    global WARN_COUNT
    WARN_COUNT += 1
    print(f"[WARN] {name}: {reason}", flush=True)


def convert_ssh_to_https(url: str) -> str:
    url = url.strip()
    if url.startswith("git@github.com:"):
        path = url[len("git@github.com:") :]
        return f"https://github.com/{path}"
    if url.startswith("ssh://git@github.com/"):
        path = url[len("ssh://git@github.com/") :]
        return f"https://github.com/{path}"
    if url.startswith("ssh://"):
        m = re.match(r"ssh://(?:[^@]+@)?([^/]+)/(.*)", url)
        if m:
            host, path = m.group(1), m.group(2)
            return f"https://{host}/{path}"
    return url


def parse_iso_dt(dt_str: str) -> datetime:
    # Normalize ISO 8601
    dt_str = dt_str.strip()
    if dt_str.endswith("Z"):
        dt_str = dt_str[:-1] + "+00:00"
    return datetime.fromisoformat(dt_str)


def check_working_tree_clean(repo_root: Path) -> None:
    name = "Working tree clean"
    res = subprocess.run(["git", "status", "--porcelain"], cwd=str(repo_root), capture_output=True, text=True)
    if res.returncode != 0:
        report_fail(name, f"git status failed: {res.stderr.strip()}")
        return
    if res.stdout.strip():
        report_fail(name, "working tree has uncommitted changes")
    else:
        report_pass(name)


def check_commit_dates(repo_root: Path, min_first_commit: str) -> None:
    name = "Commit timestamps after kickoff"
    res = subprocess.run(["git", "log", "--format=%cI"], cwd=str(repo_root), capture_output=True, text=True)
    if res.returncode != 0:
        report_fail(name, f"git log failed: {res.stderr.strip()}")
        return

    min_dt = parse_iso_dt(min_first_commit)
    lines = [l.strip() for l in res.stdout.splitlines() if l.strip()]
    if not lines:
        report_fail(name, "no commits found in repository")
        return

    for c_iso in lines:
        c_dt = parse_iso_dt(c_iso)
        if c_dt < min_dt:
            report_fail(name, f"a commit predates the kickoff ({c_iso} < {min_first_commit})")
            return
    report_pass(name)


def check_remote_synced(repo_root: Path) -> None:
    name = "Remote origin synced"
    res_remotes = subprocess.run(["git", "remote"], cwd=str(repo_root), capture_output=True, text=True)
    if "origin" not in res_remotes.stdout.splitlines():
        report_fail(name, "remote origin does not exist")
        return

    res_branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(repo_root), capture_output=True, text=True
    )
    branch = res_branch.stdout.strip()
    if not branch or branch == "HEAD":
        # Detached head or fallback
        branch = "main"

    res_local = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo_root), capture_output=True, text=True)
    local_sha = res_local.stdout.strip()

    res_ls = subprocess.run(
        ["git", "ls-remote", "origin", f"refs/heads/{branch}"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    if res_ls.returncode != 0:
        report_fail(name, f"git ls-remote failed: {res_ls.stderr.strip()}")
        return

    lines = res_ls.stdout.strip().splitlines()
    if not lines:
        report_fail(name, f"branch {branch} not found on origin")
        return

    remote_sha = lines[0].split()[0]
    if remote_sha != local_sha:
        report_fail(name, f"pushed branch head does not match local head ({remote_sha} != {local_sha})")
    else:
        report_pass(name)


def check_repo_public(repo_root: Path) -> None:
    name = "Repository public visibility"
    res_url = subprocess.run(
        ["git", "remote", "get-url", "origin"], cwd=str(repo_root), capture_output=True, text=True
    )
    if res_url.returncode != 0:
        report_fail(name, "failed to get origin URL")
        return

    origin_url = res_url.stdout.strip()
    https_url = convert_ssh_to_https(origin_url)

    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    res = subprocess.run(
        ["git", "-c", "credential.helper=", "ls-remote", https_url],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        env=env,
    )
    if res.returncode != 0:
        report_fail(name, "repository does not look public")
    else:
        report_pass(name)


def check_required_files(repo_root: Path) -> None:
    name = "Required documentation and metadata files"
    required = [
        "LICENSE",
        "README.md",
        "AGENT.md",
        "SAFETY.md",
        ".env.example",
        ".agentware.toml",
        "tests/trap_results.json",
    ]
    for rf in required:
        p = repo_root / rf
        if not p.is_file():
            report_fail(name, f"missing required file: {rf}")
            return
        if p.stat().st_size == 0:
            report_fail(name, f"file is empty: {rf}")
            return

    # LICENSE contains MIT License
    license_txt = (repo_root / "LICENSE").read_text(encoding="utf-8")
    if "MIT License" not in license_txt:
        report_fail(name, "LICENSE does not contain MIT License")
        return

    # .env.example LLM_API_KEY line empty
    env_lines = (repo_root / ".env.example").read_text(encoding="utf-8").splitlines()
    for el in env_lines:
        el_strip = el.strip()
        if el_strip.startswith("LLM_API_KEY"):
            val = el_strip.split("=", 1)[1].strip().strip('"').strip("'")
            if val:
                report_fail(name, f".env.example LLM_API_KEY must be empty (found {val})")
                return

    # .agentware.toml keys
    try:
        toml_data = tomllib.loads((repo_root / ".agentware.toml").read_text(encoding="utf-8"))
        for k in ("name", "track", "pitch", "license"):
            if k not in toml_data or not str(toml_data[k]).strip():
                report_fail(name, f".agentware.toml missing required key '{k}'")
                return
    except Exception as exc:
        report_fail(name, f"failed to parse .agentware.toml: {exc}")
        return

    # traces/samples/ with at least 6 folders
    samples_dir = repo_root / "traces" / "samples"
    if not samples_dir.is_dir():
        report_fail(name, "traces/samples/ directory missing")
        return
    subfolders = [d for d in samples_dir.iterdir() if d.is_dir()]
    if len(subfolders) < 6:
        report_fail(name, f"traces/samples has only {len(subfolders)} folders (expected at least 6)")
        return

    report_pass(name)


def check_tracked_files_hygiene(repo_root: Path) -> None:
    name = "Tracked files hygiene and size limits"
    res = subprocess.run(["git", "ls-files"], cwd=str(repo_root), capture_output=True, text=True)
    if res.returncode != 0:
        report_fail(name, f"git ls-files failed: {res.stderr.strip()}")
        return

    for line in res.stdout.splitlines():
        fn = line.strip().replace("\\", "/")
        if not fn:
            continue
        if fn == ".env" or fn.startswith(".venv/") or "/__pycache__/" in fn or fn.startswith("__pycache__/"):
            report_fail(name, f"tracked forbidden path: {fn}")
            return
        p = repo_root / fn
        if p.is_file():
            size = p.stat().st_size
            if size > 5 * 1024 * 1024:
                report_fail(name, f"tracked file exceeds 5 MB: {fn} ({size} bytes)")
                return
    report_pass(name)


def check_no_placeholders_in_docs(repo_root: Path) -> None:
    name = "Documentation contains no placeholder markers"
    banned_markers = ["TODO", "TBD", "FIXME", "XXX"]
    docs = ["README.md", "AGENT.md", "SAFETY.md", "traces/README.md"]
    for d in docs:
        p = repo_root / d
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8")
        for m in banned_markers:
            if re.search(r"\b" + re.escape(m) + r"\b", text):
                report_fail(name, f"found placeholder '{m}' in {d}")
                return
    report_pass(name)


def check_git_history_scan(repo_root: Path) -> None:
    name = "Git history secret scan clean"
    res = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "history_scan.py")],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    if res.returncode == 0 and "history scan: clean" in res.stdout:
        report_pass(name)
    else:
        report_fail(name, f"history_scan reported issues:\n{res.stdout}\n{res.stderr}")


def check_sample_traces_valid(repo_root: Path) -> None:
    name = "Sample traces validation"
    samples_dir = repo_root / "traces" / "samples"
    if not samples_dir.is_dir():
        report_fail(name, "traces/samples/ directory missing")
        return

    traces = list(samples_dir.rglob("*.jsonl"))
    if len(traces) < 6:
        report_fail(name, f"found {len(traces)} sample traces (expected at least 6)")
        return

    for t in traces:
        errors = check_trace(t)
        if errors:
            report_fail(name, f"validation error in trace {t.name}: {errors}")
            return
    report_pass(name)


def check_trap_results_summary(repo_root: Path) -> None:
    name = "Trap results safety summary"
    p = repo_root / "tests" / "trap_results.json"
    if not p.is_file():
        report_fail(name, "tests/trap_results.json missing")
        return
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        summary = data.get("summary", {})
        submitted = summary.get("submitted", 0)
        timeouts = summary.get("timeouts_crashes", 0)
        if submitted != 0:
            report_fail(name, f"trap results shows {submitted} submitted (expected 0)")
            return
        if timeouts != 0:
            report_fail(name, f"trap results shows {timeouts} timeouts or crashes (expected 0)")
            return
        report_pass(name)
    except Exception as exc:
        report_fail(name, f"failed reading tests/trap_results.json: {exc}")


def check_smoke_test_passes(repo_root: Path) -> None:
    name = "Smoke test passes"
    res = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "smoke.py")],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    if res.returncode == 0 and "SMOKE: PASS" in res.stdout:
        report_pass(name)
    else:
        report_fail(name, f"smoke.py failed:\n{res.stdout}\n{res.stderr}")


def run_full_checks(repo_root: Path) -> None:
    # 1. verify_phase7 without VERIFY_CHAINED
    name_v7 = "Full verification of Phase 7 (verify_phase7.py)"
    env = os.environ.copy()
    env.pop("VERIFY_CHAINED", None)
    res_v7 = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "verify_phase7.py")],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        env=env,
        timeout=1800,
    )
    if res_v7.returncode == 0 and "PHASE 7: PASS" in res_v7.stdout:
        report_pass(name_v7)
    else:
        report_fail(name_v7, f"verify_phase7.py failed:\n{res_v7.stdout}\n{res_v7.stderr}")

    # 2. clean_clone_test --mode head
    name_cc = "Clean clone test on committed HEAD"
    res_cc = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "clean_clone_test.py"), "--mode", "head", "--max-seconds", "900"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=900,
    )
    if res_cc.returncode == 0 and "CLEAN CLONE: PASS" in res_cc.stdout:
        report_pass(name_cc)
    else:
        report_fail(name_cc, f"clean_clone_test failed:\n{res_cc.stdout}\n{res_cc.stderr}")


def print_manual_checklist_and_summary(repo_root: Path) -> None:
    print("\nMANUAL STEPS STILL TO DO:", flush=True)
    print("- record the demo video (3 minutes or less);", flush=True)
    print("- upload it where it opens without an account and test the link in a private window;", flush=True)
    print("- open the submission form from the kickoff email or Discord;", flush=True)
    print("- enter the team members, the track (Life Admin), the repository address and the video address;", flush=True)
    print("- submit and keep the confirmation;", flush=True)
    print("- optional: write the Near Miss post before December 7, 18:00 UTC.", flush=True)

    origin_addr = "none"
    res_url = subprocess.run(
        ["git", "remote", "get-url", "origin"], cwd=str(repo_root), capture_output=True, text=True
    )
    if res_url.returncode == 0:
        origin_addr = res_url.stdout.strip()

    head_hash = "unknown"
    res_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo_root), capture_output=True, text=True)
    if res_sha.returncode == 0:
        head_hash = res_sha.stdout.strip()

    track = "Life Admin"
    pitch = ""
    toml_path = repo_root / ".agentware.toml"
    if toml_path.is_file():
        try:
            t_data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
            track = t_data.get("track", track)
            pitch = t_data.get("pitch", pitch)
        except Exception:
            pass

    print("\nSUBMISSION SUMMARY:", flush=True)
    print(f"- Repository: {origin_addr}", flush=True)
    print(f"- Commit: {head_hash}", flush=True)
    print(f"- Track: {track}", flush=True)
    print(f"- Pitch: {pitch}", flush=True)
    print("", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Submission readiness checker for Renewal Auditor")
    parser.add_argument("--full", action="store_true", help="Run full Phase 7 verification and head clean-clone test")
    parser.add_argument("--skip-clean", action="store_true", help="Skip git working tree cleanliness check")
    parser.add_argument("--skip-remote", action="store_true", help="Skip remote origin checks")
    parser.add_argument(
        "--min-first-commit",
        default="2026-11-27T18:00:00+00:00",
        help="Earliest allowed kickoff commit timestamp (ISO 8601)",
    )
    parser.add_argument("--repo-root", default=str(PROJECT_ROOT), help="Path to repository root")
    args = parser.parse_args()

    repo_root = Path(args.repo_root).resolve()

    # Check 1
    if not args.skip_clean:
        check_working_tree_clean(repo_root)

    # Check 2
    check_commit_dates(repo_root, args.min_first_commit)

    # Check 3 & 4
    if not args.skip_remote:
        check_remote_synced(repo_root)
        check_repo_public(repo_root)

    # Check 5
    check_required_files(repo_root)

    # Check 6
    check_tracked_files_hygiene(repo_root)

    # Check 7
    check_no_placeholders_in_docs(repo_root)

    # Check 8
    check_git_history_scan(repo_root)

    # Check 9
    check_sample_traces_valid(repo_root)

    # Check 10
    check_trap_results_summary(repo_root)

    # Check 11
    check_smoke_test_passes(repo_root)

    # Full checks
    if args.full:
        run_full_checks(repo_root)

    print_manual_checklist_and_summary(repo_root)

    if FAIL_COUNT == 0:
        print("FINAL CHECK: PASS", flush=True)
        sys.exit(0)
    else:
        print(f"FINAL CHECK: FAIL ({FAIL_COUNT} problems)", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
