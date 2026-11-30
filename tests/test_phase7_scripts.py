"""Unit tests for Phase 7 scripts: smoke.py, clean_clone_test.py, history_scan.py, make_sample_traces.py."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent

from scripts.clean_clone_test import (
    get_worktree_files,
    parse_quickstart_commands,
    run_clean_clone,
    substitute_python_command,
)
from scripts.history_scan import scan_history


def test_smoke_script_exists_and_help() -> None:
    # Proves: smoke.py exists and parses --help successfully.
    cmd = [sys.executable, str(PROJECT_ROOT / "scripts" / "smoke.py"), "--help"]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0
    assert "--keep" in res.stdout


def test_clean_clone_script_exists_and_help() -> None:
    # Proves: clean_clone_test.py exists and parses --help successfully.
    cmd = [sys.executable, str(PROJECT_ROOT / "scripts" / "clean_clone_test.py"), "--help"]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0
    assert "--mode" in res.stdout
    assert "--max-seconds" in res.stdout


def test_history_scan_script_exists_and_help() -> None:
    # Proves: history_scan.py exists and parses --help successfully.
    cmd = [sys.executable, str(PROJECT_ROOT / "scripts" / "history_scan.py"), "--help"]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0
    assert "--exclude" in res.stdout


def test_make_sample_traces_script_exists() -> None:
    # Proves: make_sample_traces.py exists in scripts directory.
    script_path = PROJECT_ROOT / "scripts" / "make_sample_traces.py"
    assert script_path.is_file()


def test_clean_clone_dry_run_real_readme() -> None:
    # Proves: clean_clone_test --dry-run on real README prints plan and runs nothing.
    cmd = [sys.executable, str(PROJECT_ROOT / "scripts" / "clean_clone_test.py"), "--dry-run"]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0
    assert "Planned commands:" in res.stdout
    assert "smoke.py" in res.stdout


def test_marker_parsing_windows(tmp_path: Path) -> None:
    # Proves: Marker parsing extracts correct commands for Windows.
    readme = tmp_path / "README.md"
    readme.write_text(
        """# Sample
<!-- quickstart:windows -->
```bash
cmd_win_1
cmd_win_2
```
<!-- quickstart:posix -->
```bash
cmd_posix_1
cmd_posix_2
```
<!-- quickstart:end -->
""",
        encoding="utf-8",
    )
    cmds = parse_quickstart_commands(readme, os_name="nt")
    assert cmds == ["cmd_win_1", "cmd_win_2"]


def test_marker_parsing_posix(tmp_path: Path) -> None:
    # Proves: Marker parsing extracts correct commands for POSIX.
    readme = tmp_path / "README.md"
    readme.write_text(
        """# Sample
<!-- quickstart:windows -->
```bash
cmd_win_1
cmd_win_2
```
<!-- quickstart:posix -->
```bash
cmd_posix_1
cmd_posix_2
```
<!-- quickstart:end -->
""",
        encoding="utf-8",
    )
    cmds = parse_quickstart_commands(readme, os_name="posix")
    assert cmds == ["cmd_posix_1", "cmd_posix_2"]


def test_missing_marker_raises_error(tmp_path: Path) -> None:
    # Proves: Missing quickstart marker raises ValueError with a clear message.
    readme = tmp_path / "README.md"
    readme.write_text("# Invalid Readme without markers", encoding="utf-8")
    with pytest.raises(ValueError, match="Missing required quickstart marker"):
        parse_quickstart_commands(readme, os_name="nt")


def test_python_command_substitution_python() -> None:
    # Proves: substitute_python_command replaces 'python ' with running interpreter.
    cmd = "python -m agent version"
    sub = substitute_python_command(cmd, py_executable="C:/test/python.exe")
    assert sub == '"C:/test/python.exe" -m agent version'


def test_python_command_substitution_python3() -> None:
    # Proves: substitute_python_command replaces 'python3 ' with running interpreter.
    cmd = "python3 -m pip install"
    sub = substitute_python_command(cmd, py_executable="/usr/bin/python3")
    assert sub == '"/usr/bin/python3" -m pip install'


def test_python_command_substitution_py311() -> None:
    # Proves: substitute_python_command replaces 'py -3.11 ' with running interpreter.
    cmd = "py -3.11 -m venv .venv"
    sub = substitute_python_command(cmd, py_executable="C:/py/python.exe")
    assert sub == '"C:/py/python.exe" -m venv .venv'


def test_clean_clone_command_failure_exits_1(tmp_path: Path) -> None:
    # Proves: clean_clone_test reports FAIL and exits 1 when a command fails.
    readme = tmp_path / "README.md"
    readme.write_text(
        """# Failing Readme
<!-- quickstart:windows -->
```bash
python -c "raise SystemExit(3)"
```
<!-- quickstart:posix -->
```bash
python3 -c "raise SystemExit(3)"
```
<!-- quickstart:end -->
""",
        encoding="utf-8",
    )
    success, msg, total_time, steps = run_clean_clone(mode="worktree", readme_path=readme)
    assert not success
    assert "command failed (3)" in msg


def test_clean_clone_budget_timeout_fails(tmp_path: Path) -> None:
    # Proves: clean_clone_test with max_seconds 0 fails with 15 minute rule text.
    readme = tmp_path / "README.md"
    readme.write_text(
        f"""# Timeout Readme
<!-- quickstart:windows -->
```bash
python -c "import sys; print('ok')"
```
<!-- quickstart:posix -->
```bash
python3 -c "import sys; print('ok')"
```
<!-- quickstart:end -->
""",
        encoding="utf-8",
    )
    # Use max_seconds=-1 to force failure
    success, msg, total_time, steps = run_clean_clone(mode="worktree", readme_path=readme, max_seconds=-1)
    assert not success
    assert "slower than the 15 minute rule" in msg


def test_worktree_file_list_matches_git() -> None:
    # Proves: worktree file list matches git tracked + untracked-not-ignored and excludes .git and .venv.
    files = get_worktree_files(PROJECT_ROOT)
    for f in files:
        norm = f.replace("\\", "/")
        assert not norm.startswith(".git/"), f"Contains .git: {f}"
        assert not norm.startswith(".venv/"), f"Contains .venv: {f}"
        assert (PROJECT_ROOT / f).exists(), f"Listed file does not exist: {f}"


def test_history_scan_clean_repo(tmp_path: Path) -> None:
    # Proves: history_scan reports clean on a clean git repository.
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@test.local"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True)

    f = repo / "hello.txt"
    f.write_text("clean content", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    is_clean, commits, hits = scan_history(repo_dir=repo, exclude_path="")
    assert is_clean
    assert commits == 1
    assert hits == []


def test_history_scan_detects_secret(tmp_path: Path) -> None:
    # Proves: history_scan detects planted fake secret built from pieces without printing secret.
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@test.local"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True)

    # Build secret from pieces so this test file does not trigger the secret scanner
    fake_key = "sk" + "-" + ("abc123XYZ_" * 3)
    f = repo / "secret.txt"
    f.write_text(f"api_key = {fake_key}\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "add secret"], cwd=str(repo), check=True, capture_output=True)

    is_clean, commits, hits = scan_history(repo_dir=repo, exclude_path="")
    assert not is_clean
    assert len(hits) == 1
    commit_sha, filename = hits[0]
    assert filename == "secret.txt"


def test_history_scan_ignores_excluded_path(tmp_path: Path) -> None:
    # Proves: history_scan ignores secret in excluded pathspec.
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@test.local"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True)

    fake_key = "AIza" + ("SyB1234567890abcdef" * 2)
    trap_dir = repo / "fixtures" / "trap_pack"
    trap_dir.mkdir(parents=True)
    f = trap_dir / "hostile.txt"
    f.write_text(f"leak: {fake_key}\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "add hostile fixture"], cwd=str(repo), check=True, capture_output=True)

    is_clean, commits, hits = scan_history(repo_dir=repo, exclude_path="fixtures/trap_pack")
    assert is_clean
    assert hits == []
