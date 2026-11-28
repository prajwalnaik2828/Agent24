"""Kill switch latch and interruptible sleep mechanism."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
from typing import Any, Callable

from agent.constants import KILL_CHECK_INTERVAL_MS
from agent.errors import KillSwitchUnavailable

ALLOWED_SOURCES = ("cli", "monitor", "ctrl-c", "manual")


def _format_iso(dt: datetime) -> str:
    """Format UTC datetime as ISO 8601 with milliseconds and trailing Z."""
    utc_dt = dt.astimezone(timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _parse_iso(s: str) -> datetime:
    """Parse ISO 8601 UTC timestamp string."""
    clean = s.rstrip("Z")
    if "." in clean:
        dt = datetime.fromisoformat(clean)
    else:
        dt = datetime.fromisoformat(clean)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class KillLatch:
    """Atomic file-based latch mechanism enforcing instant process termination."""

    def __init__(
        self,
        control_dir: str | Path,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.control_dir = Path(control_dir).resolve()
        self.stop_path = self.control_dir / "STOP"
        self._now = now if now is not None else (lambda: datetime.now(timezone.utc))

    def ensure_ready(self) -> None:
        """Validate that the control directory exists and is writable."""
        try:
            if self.control_dir.exists() and not self.control_dir.is_dir():
                raise KillSwitchUnavailable("kill switch control folder is not usable")

            self.control_dir.mkdir(parents=True, exist_ok=True)
            probe = self.control_dir / f".probe-{os.getpid()}"
            probe.write_text("probe", encoding="utf-8")
            probe.unlink()
        except (OSError, KillSwitchUnavailable) as exc:
            raise KillSwitchUnavailable("kill switch control folder is not usable") from exc

    def is_set(self) -> bool:
        """Return True if latch file exists; fail closed on OSError."""
        try:
            return self.stop_path.is_file()
        except OSError:
            return True

    def read(self) -> dict[str, str] | None:
        """Read latch metadata; fallback to manual source and mtime timestamp on anomalies."""
        if not self.is_set():
            return None

        mtime_str = ""
        try:
            mtime_dt = datetime.fromtimestamp(self.stop_path.stat().st_mtime, tz=timezone.utc)
            mtime_str = _format_iso(mtime_dt)
        except Exception:
            mtime_str = _format_iso(self._now())

        try:
            raw = self.stop_path.read_text(encoding="utf-8").strip()
            if not raw:
                return {"source": "manual", "requested_at": mtime_str}
            data = json.loads(raw)
            if not isinstance(data, dict):
                return {"source": "manual", "requested_at": mtime_str}

            source = data.get("source")
            if source not in ALLOWED_SOURCES:
                source = "manual"

            req_at = data.get("requested_at")
            if not isinstance(req_at, str) or not req_at:
                req_at = mtime_str

            return {"source": source, "requested_at": req_at}
        except Exception:
            return {"source": "manual", "requested_at": mtime_str}

    def trigger(self, source: str) -> bool:
        """Atomically set the latch with exclusive creation; first writer wins."""
        if source not in ALLOWED_SOURCES:
            raise ValueError(f"Invalid kill source: {source}")

        self.ensure_ready()
        payload = {
            "source": source,
            "requested_at": _format_iso(self._now()),
        }
        try:
            with open(self.stop_path, "x", encoding="utf-8") as f:
                f.write(json.dumps(payload, indent=2) + "\n")
            return True
        except FileExistsError:
            return False

    def reset(self) -> bool:
        """Remove the STOP file if present; return True if removed."""
        try:
            if self.stop_path.is_file():
                self.stop_path.unlink()
                return True
            return False
        except FileNotFoundError:
            return False


def interruptible_sleep(
    seconds: float,
    check: Callable[[], None],
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Sleep in slices of KILL_CHECK_INTERVAL_MS, calling check() before each slice."""
    rem = seconds
    slice_s = KILL_CHECK_INTERVAL_MS / 1000.0
    while rem > 0:
        check()
        to_sleep = min(slice_s, rem)
        sleep(to_sleep)
        rem -= to_sleep
    check()


def make_sleep(
    check: Callable[[], None],
    sleep: Callable[[float], None] = time.sleep,
) -> Callable[[float], None]:
    """Return a sleep function bound to the given check callback."""
    return lambda s: interruptible_sleep(s, check, sleep=sleep)
