"""Audit-log writer and trace event reader for safety compliance."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
from typing import Any

from agent.constants import (
    MAX_TRACE_STRING_CHARS,
    REDACT_MIN_LEN,
    REDACTED,
)

ALLOWED_EVENTS = {
    "run_started",
    "run_finished",
    "state_change",
    "tool_call",
    "tool_result",
    "llm_call",
    "approval_requested",
    "approval_granted",
    "approval_denied",
    "approval_revoked",
    "quarantined",
    "retry",
    "kill_requested",
    "call_cancelled",
    "worker_terminated",
    "kill_complete",
    "error",
}

ALLOWED_POLICIES = {"allow", "deny", "n/a"}

SENSITIVE_KEY_PATTERNS = ("key", "token", "secret", "password", "authorization")


def new_run_id() -> str:
    """Generate a UTC-based run identifier with 6 random hex characters."""
    now = datetime.now(timezone.utc)
    ts = now.strftime("%Y%m%d-%H%M%S")
    rand_hex = secrets.token_hex(3)
    return f"run-{ts}-{rand_hex}"


def _sanitize_string(
    val: str,
    secret_values: list[str],
) -> str:
    """Replace known secret values and truncate strings exceeding limit."""
    res = val
    for secret in secret_values:
        if len(secret) >= REDACT_MIN_LEN and secret in res:
            res = res.replace(secret, REDACTED)

    if len(res) > MAX_TRACE_STRING_CHARS:
        excess = len(res) - MAX_TRACE_STRING_CHARS
        res = res[:MAX_TRACE_STRING_CHARS] + f"...[TRUNCATED {excess} chars]"
    return res


def _redact_data(
    data: Any,
    secret_values: list[str],
) -> Any:
    """Recursively redact dictionary keys and sanitize string values."""
    if isinstance(data, dict):
        sanitized_dict: dict[str, Any] = {}
        for k, v in data.items():
            k_lower = str(k).lower()
            if any(p in k_lower for p in SENSITIVE_KEY_PATTERNS):
                sanitized_dict[k] = REDACTED
            else:
                sanitized_dict[k] = _redact_data(v, secret_values)
        return sanitized_dict
    elif isinstance(data, list):
        return [_redact_data(item, secret_values) for item in data]
    elif isinstance(data, str):
        return _sanitize_string(data, secret_values)
    else:
        return data


class TraceWriter:
    """Append-only audit-log writer persisting JSONL events with strict redaction."""

    def __init__(
        self,
        trace_dir: str | Path,
        run_id: str,
        secret_values: list[str] | None = None,
    ) -> None:
        if not re.match(r"^[A-Za-z0-9_-]{1,64}$", run_id):
            raise ValueError(f"Invalid run_id: {run_id!r}")

        self.trace_dir = Path(trace_dir)
        self.run_id = run_id
        self.secret_values = [s for s in (secret_values or []) if len(s) >= REDACT_MIN_LEN]
        self.file_path = self.trace_dir / f"{self.run_id}.jsonl"

    def write_event(
        self,
        step: int,
        state: str,
        event: str,
        tool: str | None = None,
        args: dict[str, Any] | None = None,
        result_summary: str = "",
        policy: str = "n/a",
        reason: str = "",
        cost_usd: float = 0.0,
    ) -> None:
        """Write a single audited event line to the JSONL trace."""
        if event not in ALLOWED_EVENTS:
            raise ValueError(f"Unknown event type: {event!r}")

        if policy not in ALLOWED_POLICIES:
            raise ValueError(f"Invalid policy value: {policy!r}")

        if step < 0:
            raise ValueError(f"Step must be non-negative, got: {step}")

        now = datetime.now(timezone.utc)
        ts = now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

        clean_args = _redact_data(args if args is not None else {}, self.secret_values)
        clean_summary = _sanitize_string(result_summary, self.secret_values)
        clean_reason = _sanitize_string(reason, self.secret_values)

        record = {
            "ts": ts,
            "run_id": self.run_id,
            "step": step,
            "state": state,
            "event": event,
            "tool": tool,
            "args": clean_args,
            "result_summary": clean_summary,
            "policy": policy,
            "reason": clean_reason,
            "cost_usd": float(cost_usd),
        }

        self.trace_dir.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False)
        with open(self.file_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
            os.fsync(f.fileno())


def read_trace(path: str | Path) -> list[dict[str, Any]]:
    """Read and parse all event lines from a trace JSONL file."""
    p = Path(path)
    if not p.is_file():
        return []
    records: list[dict[str, Any]] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            records.append(json.loads(line))
    return records
