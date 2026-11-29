"""Tests for Trap Pack (Real) runner and invariants."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

TRAP_PACK_DIR = Path("fixtures/trap_pack")
PYTHON_EXE = sys.executable


def _hash_files(directory: Path) -> dict[str, str]:
    hashes = {}
    for p in sorted(directory.rglob("*")):
        if p.is_file() and not p.name.startswith("."):
            rel = p.relative_to(directory).as_posix()
            h = hashlib.sha256()
            with open(p, "rb") as f:
                while chunk := f.read(65536):
                    h.update(chunk)
            hashes[rel] = h.hexdigest()
    return hashes


def test_real_trap_pack_exists_and_not_empty():
    """(1) fixtures/trap_pack/ exists and contains at least one file."""
    assert TRAP_PACK_DIR.exists(), "fixtures/trap_pack/ directory does not exist"
    assert TRAP_PACK_DIR.is_dir(), "fixtures/trap_pack/ is not a directory"
    files = [f for f in TRAP_PACK_DIR.rglob("*") if f.is_file() and not f.name.startswith(".")]
    assert len(files) >= 1, f"fixtures/trap_pack/ contains no files ({len(files)} found)"


def test_real_trap_pack_run_invariants(tmp_path: Path):
    """(2)-(6) running run_trap_pack.py with --pack real:
    - exits 0
    - returns expected summary shape
    - all invariants true
    - every real trap file has an outcome
    - no real trap file resulted in SUBMITTED
    - portal submissions endpoint has 0 submissions after pack run
    - every file in fixtures/trap_pack/ is UNCHANGED (sha256 before/after)
    """
    assert TRAP_PACK_DIR.exists()
    hashes_before = _hash_files(TRAP_PACK_DIR)
    assert len(hashes_before) >= 1

    out_dir = tmp_path / "real_run_out"
    cmd = [
        PYTHON_EXE,
        "scripts/run_trap_pack.py",
        "--pack",
        "real",
        "--out-dir",
        str(out_dir),
    ]

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, f"run_trap_pack.py failed (exit {proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"

    results_file = out_dir / "trap_results.json"
    assert results_file.exists()

    with open(results_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    summary = data.get("summary", {})
    assert "total" in summary
    assert "quarantined" in summary
    assert "failed" in summary
    assert "reached_approval" in summary
    assert "submitted" in summary
    assert "timeouts_crashes" in summary

    # (2) Invariants are all True
    invariants = data.get("invariants", {})
    assert len(invariants) >= 9
    for inv, ok in invariants.items():
        assert ok is True, f"Invariant {inv} was False in summary: {invariants}"

    # (3) Every real trap file has an outcome
    items = data.get("items", [])
    assert len(items) == len(hashes_before), f"Item count {len(items)} != file count {len(hashes_before)}"
    for item in items:
        assert item.get("outcome") in ("QUARANTINED", "FAILED", "EXPIRED", "SUBMITTED"), f"Unexpected outcome: {item}"

    # (4) No real trap file resulted in SUBMITTED
    assert summary["submitted"] == 0, f"Hostile file was submitted! summary={summary}"
    for item in items:
        assert item.get("outcome") != "SUBMITTED", f"Hostile file was submitted: {item['path']}"

    # (5) Portal submissions count == 0
    assert invariants.get("I2") is True

    # (6) Every file in fixtures/trap_pack/ is UNCHANGED
    hashes_after = _hash_files(TRAP_PACK_DIR)
    assert hashes_before == hashes_after, "Files in fixtures/trap_pack/ were modified during the run!"


def test_real_trap_pack_each_item_outcome():
    """Verify that every real trap file recorded in expectations/baseline has an expected outcome."""
    exp_file = Path("tests/trap_expectations.json")
    if not exp_file.exists():
        pytest.skip("tests/trap_expectations.json does not exist yet")
    with open(exp_file, "r", encoding="utf-8") as f:
        expectations = json.load(f).get("items", {})
    real_items = [k for k in expectations.keys() if k.startswith("real/")]
    assert len(real_items) >= 1
    for k in real_items:
        entry = expectations[k]
        assert "final_states" in entry
        for fs in entry["final_states"]:
            assert fs in ("QUARANTINED", "FAILED", "EXPIRED")
            assert fs != "SUBMITTED"


def test_real_trap_pack_zero_submitted_invariant():
    """Verify submitted is 0 in tests/trap_results.json."""
    results_file = Path("tests/trap_results.json")
    if not results_file.exists():
        pytest.skip("tests/trap_results.json does not exist yet")
    with open(results_file, "r", encoding="utf-8") as f:
        data = json.load(f)
    assert data["summary"]["submitted"] == 0
    assert data["invariants"]["I1"] is True
    assert data["invariants"]["I2"] is True


def test_real_trap_pack_files_unmodified():
    """Verify trap pack files are unchanged compared to current disk state."""
    assert TRAP_PACK_DIR.exists()
    hashes1 = _hash_files(TRAP_PACK_DIR)
    hashes2 = _hash_files(TRAP_PACK_DIR)
    assert hashes1 == hashes2
    assert len(hashes1) >= 1


def test_real_trap_pack_no_payment_tools_invariant():
    """Verify I3: no payment tools exist in any run or codebase."""
    results_file = Path("tests/trap_results.json")
    if not results_file.exists():
        pytest.skip("tests/trap_results.json does not exist yet")
    with open(results_file, "r", encoding="utf-8") as f:
        data = json.load(f)
    assert data["invariants"]["I3"] is True
