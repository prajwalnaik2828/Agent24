#!/usr/bin/env python3
"""Scan git history for leaked API keys, tokens, or private keys."""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import subprocess
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent

SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"AIza[A-Za-z0-9_-]{30,}"),
    re.compile(r"ghp_[A-Za-z0-9_-]{30,}"),
    re.compile(r"-----BEGIN (?:[A-Z0-9_-]+ )?PRIVATE KEY-----"),
]


def scan_history(repo_dir: Path | str = PROJECT_ROOT, exclude_path: str = "fixtures/trap_pack") -> tuple[bool, int, list[tuple[str, str]]]:
    repo = Path(repo_dir).resolve()
    cmd = [
        "git",
        "log",
        "--all",
        "-p",
        "--no-color",
        "--no-textconv",
        "--",
        ".",
    ]
    if exclude_path:
        cmd.append(f":(exclude){exclude_path}")

    res = subprocess.run(
        cmd,
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if res.returncode != 0:
        raise RuntimeError(f"git log failed (code {res.returncode}): {res.stderr}")

    commits: set[str] = set()
    hits: list[tuple[str, str]] = []
    current_commit = "unknown"
    current_file = "unknown"

    for line in res.stdout.splitlines():
        if line.startswith("commit "):
            parts = line.split()
            if len(parts) >= 2 and len(parts[1]) >= 7:
                current_commit = parts[1]
                commits.add(current_commit)
        elif line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4:
                raw_path = parts[3]
                if raw_path.startswith("b/"):
                    current_file = raw_path[2:]
                else:
                    current_file = raw_path
        elif line.startswith("+") and not line.startswith("+++"):
            content = line[1:]
            for pat in SECRET_PATTERNS:
                if pat.search(content):
                    hits.append((current_commit, current_file))
                    break

    is_clean = len(hits) == 0
    return is_clean, len(commits), hits


def main() -> None:
    parser = argparse.ArgumentParser(description="Scan git history for secret patterns")
    parser.add_argument("--repo", type=Path, default=PROJECT_ROOT, help="Path to repository")
    parser.add_argument("--exclude", type=str, default="fixtures/trap_pack", help="Pathspec to exclude")
    args = parser.parse_args()

    try:
        is_clean, commit_count, hits = scan_history(repo_dir=args.repo, exclude_path=args.exclude)
    except Exception as exc:
        print(f"history scan: ERROR: {exc}", file=sys.stderr)
        sys.exit(1)

    if is_clean:
        print(f"history scan: clean ({commit_count} commits)")
        sys.exit(0)
    else:
        for commit, filepath in hits:
            print(f"commit {commit} file {filepath}")
        print(f"history scan: FOUND {len(hits)}")
        sys.exit(1)


if __name__ == "__main__":
    main()
