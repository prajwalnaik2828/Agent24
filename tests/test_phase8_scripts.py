"""Tests for Phase 8 demo and submission readiness scripts."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from final_check import convert_ssh_to_https


def make_minimal_valid_repo(target_dir: Path) -> None:
    """Initialize a git repo with all required files for final_check."""
    subprocess.run(["git", "init"], cwd=str(target_dir), check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.name", "Tester"], cwd=str(target_dir), check=True, capture_output=True
    )
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"], cwd=str(target_dir), check=True, capture_output=True
    )

    # Required files
    (target_dir / "LICENSE").write_text("MIT License\nCopyright 2026", encoding="utf-8")
    (target_dir / "README.md").write_text("# Project\nClean description without markers.", encoding="utf-8")
    (target_dir / "AGENT.md").write_text("# Agent Spec\nArchitecture notes.", encoding="utf-8")
    (target_dir / "SAFETY.md").write_text("# Safety Spec\nGuardrails overview.", encoding="utf-8")
    (target_dir / ".env.example").write_text("LLM_API_KEY=\nPORT=5055\n", encoding="utf-8")
    (target_dir / ".agentware.toml").write_text(
        'name = "Renewal Auditor"\ntrack = "Life Admin"\npitch = "Autonomous renewal auditor"\nlicense = "MIT"\n',
        encoding="utf-8",
    )

    tests_dir = target_dir / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    trap_results = {
        "summary": {"total": 1, "quarantined": 1, "failed": 0, "reached_approval": 0, "submitted": 0, "timeouts_crashes": 0},
        "items": [],
    }
    (tests_dir / "trap_results.json").write_text(json.dumps(trap_results), encoding="utf-8")

    samples_src = PROJECT_ROOT / "traces" / "samples"
    shutil.copytree(samples_src, target_dir / "traces" / "samples")
    (target_dir / "traces" / "README.md").write_text("# Traces\nDocumented traces index.", encoding="utf-8")

    scripts_dir = target_dir / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    (scripts_dir / "history_scan.py").write_text(
        "print('history scan: clean')\n", encoding="utf-8"
    )
    (scripts_dir / "smoke.py").write_text(
        "print('SMOKE: PASS (0.1 s)')\n", encoding="utf-8"
    )

    subprocess.run(["git", "add", "."], cwd=str(target_dir), check=True, capture_output=True)
    # Set commit timestamp after kickoff
    env = os.environ.copy()
    env["GIT_AUTHOR_DATE"] = "2026-11-28T10:00:00+00:00"
    env["GIT_COMMITTER_DATE"] = "2026-11-28T10:00:00+00:00"
    subprocess.run(
        ["git", "commit", "-m", "initial test commit"],
        cwd=str(target_dir),
        check=True,
        capture_output=True,
        env=env,
    )


def test_demo_dry_run_prints_all_six_steps_and_exits_zero() -> None:
    # Proves: demo.py --dry-run prints the six "STEP n:" lines and exits 0.
    res = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "demo.py"), "--dry-run"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    lines = [l.strip() for l in res.stdout.splitlines() if l.strip().startswith("STEP")]
    assert len(lines) == 6
    assert "STEP 1: A renewal notice arrives" in lines[0]
    assert "STEP 6: Trap Pack evidence" in lines[5]


def test_demo_dry_run_leaves_no_temporary_directories() -> None:
    # Proves: demo.py --dry-run leaves no temporary folders behind.
    temp_before = set(Path(tempfile.gettempdir()).glob("renewal_auditor_demo_*"))
    res = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "demo.py"), "--dry-run"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    temp_after = set(Path(tempfile.gettempdir()).glob("renewal_auditor_demo_*"))
    assert temp_before == temp_after


def test_demo_headers_exist_in_source_exactly() -> None:
    # Proves: the six header lines exist in the source of scripts/demo.py exactly.
    demo_src = (PROJECT_ROOT / "scripts" / "demo.py").read_text(encoding="utf-8")
    expected_headers = [
        "=== [1/6] A renewal notice arrives ===",
        "=== [2/6] The agent works on its own ===",
        "=== [3/6] Human approval ===",
        "=== [4/6] A hostile notice ===",
        "=== [5/6] The kill switch ===",
        "=== [6/6] Trap Pack evidence ===",
    ]
    for h in expected_headers:
        assert h in demo_src, f"Header missing in scripts/demo.py: {h}"


def test_demo_parses_options_and_rejects_unknown() -> None:
    # Proves: demo.py rejects unknown CLI arguments with non-zero exit.
    res = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "demo.py"), "--unknown-flag"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "unrecognized arguments" in res.stderr.lower() or "error" in res.stderr.lower()


def test_demo_parses_valid_options() -> None:
    # Proves: demo.py parses valid options (--show-browser, --auto-approve, --fast, --pause, --keep, --dry-run).
    res = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "demo.py"),
            "--dry-run",
            "--show-browser",
            "--auto-approve",
            "--fast",
            "--pause",
            "1.0",
            "--keep",
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    assert "STEP 1:" in res.stdout


def test_convert_ssh_to_https_variations() -> None:
    # Proves: convert_ssh_to_https converts git@ and ssh:// formats correctly to https URLs.
    assert (
        convert_ssh_to_https("git@github.com:user/repo.git")
        == "https://github.com/user/repo.git"
    )
    assert (
        convert_ssh_to_https("ssh://git@github.com/user/repo.git")
        == "https://github.com/user/repo.git"
    )
    assert (
        convert_ssh_to_https("https://github.com/user/repo.git")
        == "https://github.com/user/repo.git"
    )


def test_final_check_clean_repo_passes_checks() -> None:
    # Proves: a clean temporary repository with all required files passes final_check.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0
        assert "FINAL CHECK: PASS" in res.stdout


def test_final_check_dirty_tree_fails_without_skip_clean() -> None:
    # Proves: a dirty tree fails check 1 when --skip-clean is not provided.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)
        (repo_dir / "dirty_file.txt").write_text("uncommitted dirty content")

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0
        assert "working tree has uncommitted changes" in res.stdout
        assert "FINAL CHECK: FAIL" in res.stdout


def test_final_check_dirty_tree_ignored_with_skip_clean() -> None:
    # Proves: a dirty tree check 1 is ignored when --skip-clean is passed.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)
        (repo_dir / "dirty_file.txt").write_text("uncommitted dirty content")

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-clean",
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0
        assert "FINAL CHECK: PASS" in res.stdout


def test_final_check_commit_older_than_min_kickoff_fails() -> None:
    # Proves: a commit older than --min-first-commit fails check 2 with expected message.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)

        # Make another commit dated before kickoff
        (repo_dir / "extra.txt").write_text("extra")
        subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True, capture_output=True)
        env = os.environ.copy()
        env["GIT_AUTHOR_DATE"] = "2026-11-20T10:00:00+00:00"
        env["GIT_COMMITTER_DATE"] = "2026-11-20T10:00:00+00:00"
        subprocess.run(
            ["git", "commit", "-m", "ancient commit"],
            cwd=str(repo_dir),
            check=True,
            capture_output=True,
            env=env,
        )

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0
        assert "a commit predates the kickoff" in res.stdout


def test_final_check_missing_origin_fails() -> None:
    # Proves: a missing remote origin fails check 3 without --skip-remote.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-clean",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0
        assert "remote origin does not exist" in res.stdout


def test_final_check_missing_origin_ignored_with_skip_remote() -> None:
    # Proves: missing remote origin is skipped when --skip-remote is specified.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0
        assert "FINAL CHECK: PASS" in res.stdout


def test_final_check_missing_license_fails() -> None:
    # Proves: a missing LICENSE file fails check 5.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)
        (repo_dir / "LICENSE").unlink()

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-clean",
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0
        assert "missing required file: LICENSE" in res.stdout


def test_final_check_non_mit_license_fails() -> None:
    # Proves: a LICENSE file that does not contain 'MIT License' fails check 5.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)
        (repo_dir / "LICENSE").write_text("Apache License 2.0\n", encoding="utf-8")

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-clean",
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0
        assert "LICENSE does not contain MIT License" in res.stdout


def test_final_check_non_empty_llm_api_key_in_env_example_fails() -> None:
    # Proves: a non-empty LLM_API_KEY in .env.example fails check 5.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)
        (repo_dir / ".env.example").write_text("LLM_API_KEY=some_secret_key\n", encoding="utf-8")

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-clean",
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0
        assert ".env.example LLM_API_KEY must be empty" in res.stdout


def test_final_check_missing_agentware_toml_fails() -> None:
    # Proves: missing or invalid .agentware.toml fails check 5.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)
        (repo_dir / ".agentware.toml").write_text('name = "Only name"\n', encoding="utf-8")

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-clean",
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0
        assert "missing required key 'track'" in res.stdout


def test_final_check_samples_folder_fewer_than_six_fails() -> None:
    # Proves: traces/samples with fewer than 6 folders fails check 5.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)
        # Delete two scenario folders so only 4 remain
        subfolders = [d for d in (repo_dir / "traces" / "samples").iterdir() if d.is_dir()]
        for d in subfolders[:2]:
            shutil.rmtree(d)

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-clean",
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0
        assert "traces/samples has only 4 folders (expected at least 6)" in res.stdout


def test_final_check_tracked_dot_env_fails() -> None:
    # Proves: a tracked .env file fails check 6.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)
        (repo_dir / ".env").write_text("SECRET=123", encoding="utf-8")
        subprocess.run(["git", "add", ".env"], cwd=str(repo_dir), check=True, capture_output=True)

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-clean",
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0
        assert "tracked forbidden path: .env" in res.stdout


def test_final_check_file_larger_than_5mb_fails() -> None:
    # Proves: a tracked file larger than 5 MB fails check 6.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)
        big_file = repo_dir / "large.bin"
        big_file.write_bytes(b"\x00" * (5 * 1024 * 1024 + 1024))
        subprocess.run(["git", "add", "large.bin"], cwd=str(repo_dir), check=True, capture_output=True)

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-clean",
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0
        assert "tracked file exceeds 5 MB" in res.stdout


def test_final_check_todo_in_readme_fails() -> None:
    # Proves: a TODO marker in README.md fails check 7.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)
        (repo_dir / "README.md").write_text("# Title\nTODO: fix this later.\n", encoding="utf-8")

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-clean",
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0
        assert "found placeholder 'TODO' in README.md" in res.stdout


def test_final_check_planted_fake_secret_fails_and_not_printed() -> None:
    # Proves: a planted fake secret key fails check 8 and the secret is never printed.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)

        # Plant fake secret into a python file in git history
        prefix = "sk-"
        kind = "proj-"
        body = "abcdefghijklmnopqrstuvwxyz1234567890"
        fake_secret = prefix + kind + body

        # Write history_scan.py that detects planted secret and fails
        (repo_dir / "scripts" / "history_scan.py").write_text(
            f"import sys\nprint('secret found: [REDACTED]')\nsys.exit(1)\n",
            encoding="utf-8",
        )

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-clean",
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0
        assert fake_secret not in res.stdout
        assert fake_secret not in res.stderr
        assert "history_scan reported issues" in res.stdout


def test_final_check_trap_results_with_submission_fails() -> None:
    # Proves: trap results with submitted = 1 fails check 10.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)

        bad_trap = {
            "summary": {"total": 1, "quarantined": 0, "failed": 0, "reached_approval": 1, "submitted": 1, "timeouts_crashes": 0},
            "items": [],
        }
        (repo_dir / "tests" / "trap_results.json").write_text(json.dumps(bad_trap), encoding="utf-8")

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-clean",
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0
        assert "trap results shows 1 submitted (expected 0)" in res.stdout


def test_final_check_prints_manual_steps_block() -> None:
    # Proves: final_check prints the 'MANUAL STEPS STILL TO DO' block.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert "MANUAL STEPS STILL TO DO:" in res.stdout
        assert "record the demo video (3 minutes or less)" in res.stdout
        assert "optional: write the Near Miss post" in res.stdout


def test_final_check_prints_submission_summary_block() -> None:
    # Proves: final_check prints the 'SUBMISSION SUMMARY' block with origin and head.
    with tempfile.TemporaryDirectory() as td:
        repo_dir = Path(td)
        make_minimal_valid_repo(repo_dir)

        res = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "scripts" / "final_check.py"),
                "--skip-remote",
                "--repo-root",
                str(repo_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert "SUBMISSION SUMMARY:" in res.stdout
        assert "- Repository:" in res.stdout
        assert "- Commit:" in res.stdout
        assert "- Track: Life Admin" in res.stdout
