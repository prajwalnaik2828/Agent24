"""Test helpers for Phase 3 browser and mock portal lifecycle."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from typing import Any

from agent.config import Config
from agent.errors import BrowserError
from agent.models import FillResult, PageInfo, SubmitResult
from scripts.seed_data import seed_catalog, seed_database

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def make_test_config(
    data_dir: Path,
    portal_url: str = "http://127.0.0.1:5055",
    trace_dir: Path | None = None,
) -> Config:
    """Create valid test Config instance pointing to temporary dirs."""
    traces = trace_dir if trace_dir is not None else (data_dir.parent / "traces")
    traces.mkdir(parents=True, exist_ok=True)
    inbox = data_dir.parent / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    control = data_dir.parent / "control"
    control.mkdir(parents=True, exist_ok=True)

    return Config(
        mock_mode=True,
        llm_provider="mock",
        llm_model="",
        llm_api_key="",
        max_steps_per_run=40,
        max_run_seconds=300,
        max_cost_usd=1.0,
        portal_url=portal_url,
        trace_dir=traces,
        inbox_dir=inbox,
        control_dir=control,
        data_dir=data_dir,
        browser_headless=True,
    )


def find_free_port() -> int:
    """Acquire a temporary free localhost TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_data_dir(tmp_path: Path) -> Path:
    """Create and seed synthetic history, catalog, and customer profile in tmp_path."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    seed_database(data_dir / "history.sqlite")
    seed_catalog(data_dir / "catalog.json")

    real_profile = PROJECT_ROOT / "data" / "profile.json"
    if real_profile.is_file():
        shutil.copy2(real_profile, data_dir / "profile.json")
    else:
        sample_profile = {
            "account_holder": "Sam Rivera",
            "contact_email": "sam.rivera@example.com",
        }
        (data_dir / "profile.json").write_text(json.dumps(sample_profile, indent=2) + "\n", encoding="utf-8")
    return data_dir


def start_portal(data_dir: Path) -> tuple[subprocess.Popen, str]:
    """Launch mock_portal as an isolated background subprocess and poll /health."""
    port = find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    cmd = [
        sys.executable,
        "-m",
        "mock_portal",
        "--port",
        str(port),
        "--data-dir",
        str(data_dir),
    ]
    proc = subprocess.Popen(
        cmd,
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    deadline = time.time() + 30.0
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/health", timeout=1.0) as resp:
                if resp.status == 200:
                    return proc, base_url
        except Exception:
            time.sleep(0.2)

    proc.kill()
    raise RuntimeError(f"mock_portal failed to start on port {port} within 30 seconds")


def stop_portal(proc: subprocess.Popen) -> None:
    """Terminate and clean up mock portal background process."""
    try:
        proc.terminate()
        proc.wait(timeout=3.0)
    except Exception:
        proc.kill()


class FakeBrowser:
    """Deterministic in-memory browser test double recording invocations."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._closed = False
        self.error_to_raise: Exception | None = None
        self.fill_override: dict[str, str] | None = None
        self.screenshot_counter = 0
        self.on_open: Any | None = None
        self.on_fill: Any | None = None
        self.action_hook: Any | None = None

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def is_closed(self) -> bool:
        return self._closed

    def open(self, url: str) -> PageInfo:
        if self._closed:
            raise BrowserError("browser is closed")
        if self.on_open is not None:
            self.on_open()
        if self.action_hook is not None:
            self.action_hook("open", url)
        if self.error_to_raise is not None:
            raise self.error_to_raise
        self.screenshot_counter += 1
        self.calls.append({"method": "open", "url": url})
        return PageInfo(url=url, title="fake", status=200, screenshot="01-open.png")

    def fill(self, fields: dict[str, str]) -> FillResult:
        if self._closed:
            raise BrowserError("browser is closed")
        if self.on_fill is not None:
            self.on_fill()
        if self.action_hook is not None:
            self.action_hook("fill", fields)
        if self.error_to_raise is not None:
            raise self.error_to_raise
        self.screenshot_counter += 1
        self.calls.append({"method": "fill", "fields": fields})
        values = self.fill_override if self.fill_override is not None else dict(fields)
        return FillResult(
            filled=list(fields.keys()),
            values=values,
            screenshot="02-fill.png",
            submit_clicked=False,
        )

    def close(self) -> None:
        self._closed = True


class FakeSubmitter:
    """Test double for FormSubmitter that records calls and verifies consumption status."""

    def __init__(self, store: Any = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.store = store
        self.status_at_call: str | None = None

    def submit(self, payload: dict[str, Any]) -> SubmitResult:
        if self.store is not None:
            self.store.mark_consumed(payload["run_id"])
            rec = self.store.get(payload["run_id"])
            if rec is not None:
                self.status_at_call = rec.status
        self.calls.append({"payload": payload, "status_at_call": self.status_at_call})
        return SubmitResult(submission_id="sub-0001", screenshot="03-submit.png")
