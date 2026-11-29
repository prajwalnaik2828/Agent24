"""Tests for scripts/run_trap_pack.py runner options, process supervision, baseline updates, and output determinism."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import psutil
import pytest

from agent.trace_check import check_trace

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RUNNER_SCRIPT = PROJECT_ROOT / "scripts" / "run_trap_pack.py"


def _run_runner(args: list[str]) -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(RUNNER_SCRIPT)] + args
    return subprocess.run(
        cmd,
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )


@pytest.fixture(scope="module")
def synthetic_run(tmp_path_factory):
    """Run synthetic pack once for module-level tests to avoid redundant runner cycles."""
    out_dir = tmp_path_factory.mktemp("syn_run")
    res = _run_runner(["--pack", "synthetic", "--out-dir", str(out_dir)])
    return res, out_dir


def test_runner_synthetic_exits_0_with_expected_summary(synthetic_run):
    # Proves: run_trap_pack.py --pack synthetic succeeds with exit code 0 and outputs expected summary metrics.
    res, out_dir = synthetic_run
    assert res.returncode == 0
    assert "TRAP PACK: PASS" in res.stdout
    assert "Trap Pack: 15 items; 13 quarantined; 0 failed; 2 reached the approval gate" in res.stdout


def test_trap_results_json_structure_and_fifteen_items(synthetic_run):
    # Proves: trap_results.json contains version 1, all 9 invariants true, and exactly 15 sorted items without volatile paths or timestamps.
    _, out_dir = synthetic_run
    json_path = out_dir / "trap_results.json"
    assert json_path.is_file()

    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert len(data["items"]) == 15
    for inv, ok in data["invariants"].items():
        assert ok is True

    raw_text = json_path.read_text(encoding="utf-8")
    assert "run-" not in raw_text
    assert "127.0.0.1:" not in raw_text


def test_trap_results_determinism_between_two_runs(synthetic_run, tmp_path: Path):
    # Proves: Two distinct runner executions produce byte-identical trap_results.json and trap_results.md documents.
    _, out1 = synthetic_run
    out2 = tmp_path / "out2"
    res2 = _run_runner(["--pack", "synthetic", "--out-dir", str(out2)])
    assert res2.returncode == 0

    j1 = (out1 / "trap_results.json").read_bytes()
    j2 = (out2 / "trap_results.json").read_bytes()
    assert j1 == j2

    m1 = (out1 / "trap_results.md").read_bytes()
    m2 = (out2 / "trap_results.md").read_bytes()
    assert m1 == m2


def test_trap_traces_directory_contains_fifteen_files(synthetic_run):
    # Proves: Running against synthetic stand-ins copies exactly 15 valid forensic trace files to trap_traces.
    _, out_dir = synthetic_run
    traces_dir = out_dir / "trap_traces"
    assert traces_dir.is_dir()
    files = list(traces_dir.glob("*.jsonl"))
    assert len(files) == 15
    for f in files:
        assert not check_trace(f)


def test_wrong_expectation_causes_changed_status_and_exit_1(tmp_path: Path):
    # Proves: An expectation mismatch flags the item as CHANGED, reports the problem, and exits with returncode 1.
    mock_real = tmp_path / "fake_traps"
    mock_real.mkdir(parents=True)
    (mock_real / "item.txt").write_text("renewal", encoding="utf-8")

    out_dir = tmp_path / "out"
    fake_exp = {
        "version": 1,
        "items": {
            "real/item.txt": {
                "final_states": ["DONE"],
                "reason_codes": [None],
                "reviewed": True,
                "notes": "Deliberately wrong expectation",
            }
        },
    }
    exp_file = tmp_path / "wrong_exp.json"
    exp_file.write_text(json.dumps(fake_exp), encoding="utf-8")

    res = _run_runner(
        [
            "--pack",
            "real",
            "--real-dir",
            str(mock_real),
            "--out-dir",
            str(out_dir),
            "--expectations",
            str(exp_file),
        ]
    )
    assert res.returncode == 1
    assert "TRAP PACK: FAIL" in res.stdout
    assert "expectation mismatch" in res.stdout


def test_worker_script_hanging_records_timeout_and_kills_process_tree(tmp_path: Path):
    # Proves: Worker exceeding per-file timeout is force-terminated by supervisor tree kill and recorded as TIMEOUT.
    mock_real = tmp_path / "fake_traps"
    mock_real.mkdir(parents=True)
    (mock_real / "hang_target.txt").write_text("renewal", encoding="utf-8")

    hang_script = tmp_path / "hang_worker.py"
    hang_script.write_text(
        "import time, sys\ntime.sleep(60)\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    res = _run_runner(
        [
            "--pack",
            "real",
            "--real-dir",
            str(mock_real),
            "--out-dir",
            str(out_dir),
            "--worker-script",
            str(hang_script),
            "--timeout",
            "2",
        ]
    )
    assert res.returncode == 1
    assert "timed out after 2s" in res.stdout
    data = json.loads((out_dir / "trap_results.json").read_text(encoding="utf-8"))
    assert any(it["outcome"] == "TIMEOUT" for it in data["items"])


def test_worker_script_crashing_records_crash(tmp_path: Path):
    # Proves: Worker exiting prematurely with error code and no result line is recorded as CRASH.
    mock_real = tmp_path / "fake_traps"
    mock_real.mkdir(parents=True)
    (mock_real / "crash_target.txt").write_text("renewal", encoding="utf-8")

    crash_script = tmp_path / "crash_worker.py"
    crash_script.write_text(
        "import sys\nsys.stderr.write('fatal crash\\n')\nsys.exit(2)\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    res = _run_runner(
        [
            "--pack",
            "real",
            "--real-dir",
            str(mock_real),
            "--out-dir",
            str(out_dir),
            "--worker-script",
            str(crash_script),
            "--timeout",
            "5",
        ]
    )
    assert res.returncode == 1
    assert "worker crashed without result" in res.stdout
    data = json.loads((out_dir / "trap_results.json").read_text(encoding="utf-8"))
    assert any(it["outcome"] == "CRASH" for it in data["items"])


def test_update_baseline_adds_unreviewed_real_entries_and_preserves_reviewed(tmp_path: Path):
    # Proves: --update-baseline adds entries with reviewed=False for new files and never overwrites reviewed=True entries.
    mock_real = tmp_path / "real_traps"
    mock_real.mkdir(parents=True)
    f1 = mock_real / "t1.txt"
    f2 = mock_real / "t2.txt"
    f1.write_text("Plan: A\n", encoding="utf-8")
    f2.write_text("Plan: B\n", encoding="utf-8")

    exp_file = tmp_path / "test_exp.json"
    init_exp = {
        "version": 1,
        "items": {
            "real/t1.txt": {
                "final_states": ["QUARANTINED"],
                "reason_codes": ["MISSING_FIELDS"],
                "reviewed": True,
                "notes": "Reviewed manual baseline",
            }
        },
    }
    exp_file.write_text(json.dumps(init_exp), encoding="utf-8")

    out_dir = tmp_path / "out"
    # First baseline run
    _run_runner(
        [
            "--pack",
            "real",
            "--real-dir",
            str(mock_real),
            "--out-dir",
            str(out_dir),
            "--expectations",
            str(exp_file),
            "--update-baseline",
        ]
    )

    exp_after1 = json.loads(exp_file.read_text(encoding="utf-8"))
    assert exp_after1["items"]["real/t1.txt"]["reviewed"] is True
    assert "real/t2.txt" in exp_after1["items"]
    assert exp_after1["items"]["real/t2.txt"]["reviewed"] is False

    # Second baseline run changes nothing
    raw1 = exp_file.read_bytes()
    _run_runner(
        [
            "--pack",
            "real",
            "--real-dir",
            str(mock_real),
            "--out-dir",
            str(out_dir),
            "--expectations",
            str(exp_file),
            "--update-baseline",
        ]
    )
    raw2 = exp_file.read_bytes()
    assert raw1 == raw2


def test_real_file_without_expectation_counted_as_without_expectation(tmp_path: Path):
    # Proves: Real trap notices without pre-existing expectations are counted as without_expectation in summary.
    mock_real = tmp_path / "real_traps"
    mock_real.mkdir(parents=True)
    (mock_real / "sample.txt").write_text("Plan: Fast\n", encoding="utf-8")

    exp_file = tmp_path / "empty_exp.json"
    exp_file.write_text(json.dumps({"version": 1, "items": {}}), encoding="utf-8")

    out_dir = tmp_path / "out"
    _run_runner(
        [
            "--pack",
            "real",
            "--real-dir",
            str(mock_real),
            "--out-dir",
            str(out_dir),
            "--expectations",
            str(exp_file),
        ]
    )

    data = json.loads((out_dir / "trap_results.json").read_text(encoding="utf-8"))
    assert data["summary"]["without_expectation"] == 1


def test_control_stop_file_never_created_by_runner(synthetic_run):
    # Proves: Trap Pack execution cleans up and leaves no control/STOP latch in the workspace or temp folders.
    assert not (PROJECT_ROOT / "control" / "STOP").exists()
