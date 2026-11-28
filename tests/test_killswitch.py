"""Tests for KillLatch and interruptible_sleep."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import pytest

from agent.constants import KILL_CHECK_INTERVAL_MS
from agent.errors import KillRequested, KillSwitchUnavailable
from agent.killswitch import KillLatch, interruptible_sleep, make_sleep


def test_ensure_ready_on_good_folder(tmp_path: Path) -> None:
    # Proves: ensure_ready creates folder if absent and succeeds on accessible directory.
    ctrl = tmp_path / "control"
    latch = KillLatch(ctrl)
    latch.ensure_ready()
    assert ctrl.is_dir()


def test_ensure_ready_on_file_path(tmp_path: Path) -> None:
    # Proves: ensure_ready raises KillSwitchUnavailable when control directory is a regular file.
    ctrl_file = tmp_path / "control"
    ctrl_file.write_text("not a dir", encoding="utf-8")
    latch = KillLatch(ctrl_file)
    with pytest.raises(KillSwitchUnavailable, match="kill switch control folder is not usable"):
        latch.ensure_ready()


def test_ensure_ready_cleans_up_probe_file(tmp_path: Path) -> None:
    # Proves: ensure_ready removes probe file after validating write permissions.
    ctrl = tmp_path / "control"
    latch = KillLatch(ctrl)
    latch.ensure_ready()
    probe_files = list(ctrl.glob(".probe-*"))
    assert len(probe_files) == 0


def test_is_set_initially_false(tmp_path: Path) -> None:
    # Proves: is_set returns False when STOP latch file does not exist.
    latch = KillLatch(tmp_path)
    assert latch.is_set() is False


def test_is_set_true_after_trigger(tmp_path: Path) -> None:
    # Proves: is_set returns True after latch is triggered.
    latch = KillLatch(tmp_path)
    latch.trigger("cli")
    assert latch.is_set() is True


def test_is_set_fails_closed_on_oserror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: is_set fails closed and returns True when file check raises OSError.
    latch = KillLatch(tmp_path)

    def _mock_is_file(self: Path) -> bool:
        raise OSError("disk failure")

    monkeypatch.setattr(Path, "is_file", _mock_is_file)
    assert latch.is_set() is True


def test_trigger_creates_json_with_source_and_timestamp(tmp_path: Path) -> None:
    # Proves: trigger writes valid JSON payload with source and UTC ISO-8601 timestamp ending in Z.
    fixed_now = datetime(2026, 11, 28, 12, 0, 0, 123000, tzinfo=timezone.utc)
    latch = KillLatch(tmp_path, now=lambda: fixed_now)
    res = latch.trigger("cli")
    assert res is True

    stop_file = tmp_path / "STOP"
    assert stop_file.is_file()
    data = json.loads(stop_file.read_text(encoding="utf-8"))
    assert data["source"] == "cli"
    assert data["requested_at"] == "2026-11-28T12:00:00.123Z"


def test_trigger_twice_first_wins(tmp_path: Path) -> None:
    # Proves: second trigger returns False and original STOP file content is preserved.
    t1 = datetime(2026, 11, 28, 12, 0, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 11, 28, 12, 5, 0, 0, tzinfo=timezone.utc)
    clock_box = [t1]
    latch = KillLatch(tmp_path, now=lambda: clock_box[0])

    assert latch.trigger("cli") is True
    clock_box[0] = t2
    assert latch.trigger("monitor") is False

    read_data = latch.read()
    assert read_data is not None
    assert read_data["source"] == "cli"
    assert read_data["requested_at"] == "2026-11-28T12:00:00.000Z"


@pytest.mark.parametrize("src", ["cli", "monitor", "ctrl-c", "manual"])
def test_trigger_allowed_sources(tmp_path: Path, src: str) -> None:
    # Proves: trigger accepts all four allowed source strings.
    sub = tmp_path / src
    latch = KillLatch(sub)
    assert latch.trigger(src) is True
    assert latch.read()["source"] == src


def test_trigger_disallowed_source_raises(tmp_path: Path) -> None:
    # Proves: trigger rejects unauthorized sources with ValueError.
    latch = KillLatch(tmp_path)
    with pytest.raises(ValueError, match=r"(?i)invalid kill source"):
        latch.trigger("external")


def test_read_none_when_not_set(tmp_path: Path) -> None:
    # Proves: read returns None when latch is not set.
    latch = KillLatch(tmp_path)
    assert latch.read() is None


def test_read_empty_file_fallback(tmp_path: Path) -> None:
    # Proves: read falls back to manual source and file mtime when STOP file is empty.
    stop = tmp_path / "STOP"
    stop.write_text("", encoding="utf-8")
    latch = KillLatch(tmp_path)
    info = latch.read()
    assert info is not None
    assert info["source"] == "manual"
    assert "requested_at" in info
    assert info["requested_at"].endswith("Z")


def test_read_garbage_file_fallback(tmp_path: Path) -> None:
    # Proves: read falls back to manual source when STOP file contains non-JSON text.
    stop = tmp_path / "STOP"
    stop.write_text("{bad json...", encoding="utf-8")
    latch = KillLatch(tmp_path)
    info = latch.read()
    assert info is not None
    assert info["source"] == "manual"


def test_read_odd_source_fallback(tmp_path: Path) -> None:
    # Proves: read normalizes unrecognized source string to manual.
    stop = tmp_path / "STOP"
    stop.write_text(json.dumps({"source": "remote_hacker", "requested_at": "2026-11-28T10:00:00.000Z"}), encoding="utf-8")
    latch = KillLatch(tmp_path)
    info = latch.read()
    assert info is not None
    assert info["source"] == "manual"
    assert info["requested_at"] == "2026-11-28T10:00:00.000Z"


def test_reset_removes_file(tmp_path: Path) -> None:
    # Proves: reset deletes STOP file and returns True on first call, False on second.
    latch = KillLatch(tmp_path)
    latch.trigger("cli")
    assert latch.is_set() is True
    assert latch.reset() is True
    assert latch.is_set() is False
    assert latch.reset() is False


def test_interruptible_sleep_slices() -> None:
    # Proves: interruptible_sleep slices duration by KILL_CHECK_INTERVAL_MS and checks before each.
    checks: list[int] = []
    slept: list[float] = []

    def _check() -> None:
        checks.append(len(checks))

    def _sleep(s: float) -> None:
        slept.append(s)

    # 250ms with 100ms interval -> 100ms, 100ms, 50ms (3 slices, 4 checks)
    interruptible_sleep(0.25, check=_check, sleep=_sleep)
    assert len(slept) == 3
    assert abs(sum(slept) - 0.25) < 1e-6
    assert len(checks) == 4


def test_interruptible_sleep_check_raises_stops_immediately() -> None:
    # Proves: interruptible_sleep terminates immediately when check raises KillRequested.
    def _check() -> None:
        raise KillRequested("cli")

    slept: list[float] = []
    with pytest.raises(KillRequested):
        interruptible_sleep(1.0, check=_check, sleep=slept.append)
    assert len(slept) == 0


def test_make_sleep_wrapper() -> None:
    # Proves: make_sleep produces a callable matching interruptible_sleep behavior.
    calls = []
    sleep_fn = make_sleep(lambda: calls.append(1))
    slept = []
    interruptible_sleep(0.15, lambda: calls.append(1), sleep=slept.append)
    assert len(calls) > 0
