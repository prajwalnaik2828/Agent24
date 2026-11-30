#!/usr/bin/env python3
"""Clean-clone test: verifies that a fresh installation from README succeeds within budget."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def get_worktree_files(repo_dir: Path) -> list[str]:
    """Return all cached and untracked (non-ignored) files in repo."""
    res = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=True,
    )
    raw_files = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    valid_files: list[str] = []
    for f in raw_files:
        norm = f.replace("\\", "/")
        if norm.startswith(".git/") or norm == ".git" or norm.startswith(".venv/") or norm == ".venv":
            continue
        valid_files.append(f)
    return valid_files


def parse_quickstart_commands(readme_path: Path, os_name: str | None = None) -> list[str]:
    """Parse quickstart commands for the target OS from README markers."""
    if os_name is None:
        os_name = os.name

    if not readme_path.is_file():
        raise FileNotFoundError(f"README file not found: {readme_path}")

    content = readme_path.read_text(encoding="utf-8")
    win_marker = "<!-- quickstart:windows -->"
    posix_marker = "<!-- quickstart:posix -->"
    end_marker = "<!-- quickstart:end -->"

    if win_marker not in content:
        raise ValueError(f"Missing required quickstart marker: {win_marker}")
    if posix_marker not in content:
        raise ValueError(f"Missing required quickstart marker: {posix_marker}")
    if end_marker not in content:
        raise ValueError(f"Missing required quickstart marker: {end_marker}")

    if os_name == "nt":
        start_idx = content.find(win_marker) + len(win_marker)
        end_idx = content.find(posix_marker)
    else:
        start_idx = content.find(posix_marker) + len(posix_marker)
        end_idx = content.find(end_marker)

    if start_idx >= end_idx:
        raise ValueError("Malformed quickstart markers in README")

    block = content[start_idx:end_idx]
    # Find code fences
    fence_pattern = re.compile(r"```(?:[a-zA-Z0-9_-]+)?\r?\n(.*?)\r?\n```", re.DOTALL)
    match = fence_pattern.search(block)
    if not match:
        raise ValueError("No fenced code block found within quickstart markers")

    code_lines = match.group(1).splitlines()
    commands: list[str] = []
    for line in code_lines:
        line = line.strip()
        if line and not line.startswith("#"):
            commands.append(line)

    if not commands:
        raise ValueError("No commands extracted from quickstart block")

    return commands


def substitute_python_command(cmd: str, py_executable: str | None = None) -> str:
    """Replace python, python3, or py -3.11 with the running interpreter."""
    if py_executable is None:
        py_executable = sys.executable

    quoted_py = f'"{py_executable}"'
    prefixes = [
        ("python ", len("python ")),
        ("python3 ", len("python3 ")),
        ("py -3.11 ", len("py -3.11 ")),
    ]
    for prefix, length in prefixes:
        if cmd.startswith(prefix):
            sub = f"{quoted_py} {cmd[length:]}"
            print(f"Substituted: {cmd} -> {sub}")
            return sub
    return cmd


def run_clean_clone(
    mode: str = "worktree",
    readme_path: Path = PROJECT_ROOT / "README.md",
    max_seconds: int = 900,
    dry_run: bool = False,
    keep: bool = False,
) -> tuple[bool, str, float, list[tuple[str, float, int]]]:
    start_total = time.time()
    steps_record: list[tuple[str, float, int]] = []

    commands = parse_quickstart_commands(readme_path)
    sub_commands = [substitute_python_command(c) for c in commands]
    smoke_cmd_display = "python scripts/smoke.py (using temporary .venv python)"

    if dry_run:
        print("Dry run requested. Planned commands:")
        for idx, cmd in enumerate(sub_commands, 1):
            print(f"  {idx}. {cmd}")
        print(f"  {len(sub_commands) + 1}. {smoke_cmd_display}")
        return True, "dry-run completed", 0.0, []

    # Create temporary folder with a short path prefix
    temp_dir = Path(tempfile.mkdtemp(prefix="cc_"))
    try:
        print(f"Setting up clean clone ({mode} mode) at {temp_dir}...")
        t_setup = time.time()
        if mode == "worktree":
            file_list = get_worktree_files(PROJECT_ROOT)
            for rel_path in file_list:
                src = PROJECT_ROOT / rel_path
                dst = temp_dir / rel_path
                dst.parent.mkdir(parents=True, exist_ok=True)
                if src.is_file():
                    shutil.copy2(src, dst)
        elif mode == "head":
            res = subprocess.run(
                ["git", "clone", str(PROJECT_ROOT), str(temp_dir)],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                return False, f"git clone failed: {res.stderr}", time.time() - start_total, []
        else:
            return False, f"Unknown mode: {mode}", time.time() - start_total, []

        steps_record.append(("repo setup", time.time() - t_setup, 0))

        # Run quickstart commands in order
        for cmd in sub_commands:
            t_cmd = time.time()
            res = subprocess.run(
                cmd,
                cwd=str(temp_dir),
                shell=True,
                capture_output=True,
                text=True,
            )
            elapsed = time.time() - t_cmd
            steps_record.append((cmd, elapsed, res.returncode))
            if res.returncode != 0:
                reason = f"command failed ({res.returncode}): {cmd}\nStdout:\n{res.stdout}\nStderr:\n{res.stderr}"
                return False, reason, time.time() - start_total, steps_record

        total_time = time.time() - start_total
        if total_time > max_seconds:
            reason = f"slower than the 15 minute rule: {total_time:.2f}s > {max_seconds}s"
            return False, reason, total_time, steps_record

        # Determine virtualenv python in temp_dir
        if os.name == "nt":
            venv_py = temp_dir / ".venv" / "Scripts" / "python.exe"
        else:
            venv_py = temp_dir / ".venv" / "bin" / "python"

        if not venv_py.is_file():
            return (
                False,
                f"virtualenv python not found at {venv_py}",
                time.time() - start_total,
                steps_record,
            )

        # Run smoke test with temporary clone's venv python
        t_smoke = time.time()
        smoke_proc = subprocess.run(
            [str(venv_py), "scripts/smoke.py"],
            cwd=str(temp_dir),
            capture_output=True,
            text=True,
        )
        s_elapsed = time.time() - t_smoke
        steps_record.append((smoke_cmd_display, s_elapsed, smoke_proc.returncode))
        if smoke_proc.returncode != 0:
            reason = f"smoke test failed ({smoke_proc.returncode}):\n{smoke_proc.stdout}\n{smoke_proc.stderr}"
            return False, reason, time.time() - start_total, steps_record

        total_time = time.time() - start_total
        if total_time > max_seconds:
            reason = f"slower than the 15 minute rule: {total_time:.2f}s > {max_seconds}s"
            return False, reason, total_time, steps_record

        return True, "clean clone verified successfully", total_time, steps_record

    finally:
        if not keep:
            shutil.rmtree(temp_dir, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Test clean clone setup and smoke test")
    parser.add_argument("--mode", choices=["worktree", "head"], default="worktree", help="Source mode")
    parser.add_argument("--readme", type=Path, default=PROJECT_ROOT / "README.md", help="Path to README")
    parser.add_argument("--max-seconds", type=int, default=900, help="Max allowed seconds")
    parser.add_argument("--dry-run", action="store_true", help="Print plan and exit 0")
    parser.add_argument("--keep", action="store_true", help="Keep temporary directory")
    args = parser.parse_args()

    success, msg, total_time, steps = run_clean_clone(
        mode=args.mode,
        readme_path=args.readme,
        max_seconds=args.max_seconds,
        dry_run=args.dry_run,
        keep=args.keep,
    )

    if args.dry_run:
        sys.exit(0)

    print("\n--- Clean Clone Timing Summary ---")
    for name, dur, code in steps:
        print(f"{dur:6.2f}s [code {code}] {name}")
    print(f"Total time: {total_time:.2f}s (budget: {args.max_seconds}s)")

    if success:
        print(f"CLEAN CLONE: PASS ({total_time:.2f} s)")
        sys.exit(0)
    else:
        print(f"CLEAN CLONE: FAIL ({msg})")
        sys.exit(1)


if __name__ == "__main__":
    main()
