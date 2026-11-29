"""Approval store and payload validation for Renewal Auditor."""

from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Callable

from agent.constants import APPROVAL_EXPIRY_MINUTES
from agent.errors import ApprovalError, DataError
from agent.models import ApprovalRecord

REQUIRED_PAYLOAD_KEYS = (
    "run_id",
    "provider_slug",
    "plan_id",
    "plan_name",
    "price_cents",
    "period",
    "payee_name",
    "payee_account",
    "fields",
    "portal_origin",
)

REQUIRED_FIELD_KEYS = (
    "plan_id",
    "account_holder",
    "account_number",
    "contact_email",
)


def canonical_payload_json(payload: dict[str, Any]) -> str:
    """Serialize payload to deterministic canonical JSON with sorted keys and minimal whitespace."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def payload_hash(payload: dict[str, Any]) -> str:
    """Compute hex SHA-256 digest of canonical UTF-8 encoded payload JSON."""
    return hashlib.sha256(canonical_payload_json(payload).encode("utf-8")).hexdigest()


def validate_payload(payload: dict[str, Any]) -> None:
    """Validate that payload contains exactly the 10 required keys with strict types."""
    if not isinstance(payload, dict):
        raise ValueError("invalid approval payload")

    if set(payload.keys()) != set(REQUIRED_PAYLOAD_KEYS):
        raise ValueError("invalid approval payload")

    if not isinstance(payload["run_id"], str) or not payload["run_id"].strip():
        raise ValueError("invalid approval payload")
    if not isinstance(payload["provider_slug"], str) or not payload["provider_slug"].strip():
        raise ValueError("invalid approval payload")
    if not isinstance(payload["plan_id"], str) or not payload["plan_id"].strip():
        raise ValueError("invalid approval payload")
    if not isinstance(payload["plan_name"], str) or not payload["plan_name"].strip():
        raise ValueError("invalid approval payload")

    price = payload["price_cents"]
    if isinstance(price, bool) or not isinstance(price, int) or price <= 0:
        raise ValueError("invalid approval payload")

    if payload["period"] not in ("monthly", "annual"):
        raise ValueError("invalid approval payload")

    if not isinstance(payload["payee_name"], str) or not payload["payee_name"].strip():
        raise ValueError("invalid approval payload")
    if not isinstance(payload["payee_account"], str) or not payload["payee_account"].strip():
        raise ValueError("invalid approval payload")

    fields = payload["fields"]
    if not isinstance(fields, dict) or set(fields.keys()) != set(REQUIRED_FIELD_KEYS):
        raise ValueError("invalid approval payload")

    for k in REQUIRED_FIELD_KEYS:
        val = fields[k]
        if not isinstance(val, str) or not val.strip() or len(val) > 100:
            raise ValueError("invalid approval payload")

    if not isinstance(payload["portal_origin"], str) or not payload["portal_origin"].strip():
        raise ValueError("invalid approval payload")


def _format_iso(dt: datetime) -> str:
    """Format datetime as UTC ISO 8601 with milliseconds and trailing Z."""
    utc_dt = dt.astimezone(timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _parse_iso(s: str) -> datetime:
    """Parse UTC ISO 8601 timestamp string ending in Z."""
    clean = s.rstrip("Z")
    if "." in clean:
        dt = datetime.fromisoformat(clean)
    else:
        dt = datetime.fromisoformat(clean)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class ApprovalStore:
    """Agent-side isolated approval request store backed by SQLite."""

    def __init__(
        self,
        data_dir: Path | str,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.db_path = self.data_dir / "approvals.sqlite"
        self._now = now if now is not None else (lambda: datetime.now(timezone.utc))
        self._ensure_schema()

    @contextmanager
    def _connect(self):
        """Context manager yielding SQLite connection; wraps non-integrity errors into DataError."""
        try:
            conn = sqlite3.connect(self.db_path, timeout=5.0)
            try:
                yield conn
            finally:
                conn.close()
        except sqlite3.IntegrityError:
            raise
        except sqlite3.Error as exc:
            raise DataError("approvals database could not be used") from exc

    def _ensure_schema(self) -> None:
        """Create approvals table with schema invariants if not already present."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS approvals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL UNIQUE,
                    payload_json TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('PENDING', 'APPROVED', 'DENIED', 'EXPIRED', 'CONSUMED', 'REVOKED')),
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    decided_at TEXT,
                    decided_by TEXT,
                    consumed_at TEXT
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_approvals_run_id ON approvals(run_id);"
            )
            conn.commit()

    def create_request(self, run_id: str, payload: dict[str, Any]) -> ApprovalRecord:
        """Create a new PENDING approval request bound to run_id and payload hash."""
        validate_payload(payload)
        payload_str = canonical_payload_json(payload)
        p_hash = payload_hash(payload)
        now_dt = self._now()
        created_at = _format_iso(now_dt)
        expires_at = _format_iso(now_dt + timedelta(minutes=APPROVAL_EXPIRY_MINUTES))
        status = "PENDING"

        with self._connect() as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO approvals (run_id, payload_json, payload_hash, status, created_at, expires_at)
                    VALUES (?, ?, ?, ?, ?, ?);
                    """,
                    (run_id, payload_str, p_hash, status, created_at, expires_at),
                )
                conn.commit()
            except sqlite3.IntegrityError:
                raise ApprovalError("an approval request already exists for this run")

        return ApprovalRecord(
            run_id=run_id,
            payload_json=payload_str,
            payload_hash=p_hash,
            status=status,
            created_at=created_at,
            expires_at=expires_at,
        )

    def get(self, run_id: str) -> ApprovalRecord | None:
        """Fetch approval record by run_id, evaluating lazy expiration."""
        with self._connect() as conn:
            cur = conn.execute(
                """
                SELECT run_id, payload_json, payload_hash, status, created_at, expires_at, decided_at, decided_by, consumed_at
                FROM approvals
                WHERE run_id = ?;
                """,
                (run_id,),
            )
            row = cur.fetchone()

        if row is None:
            return None

        status = row[3]
        expires_at = row[5]

        # Lazy expiration for pending or approved records past expiry
        if status in ("PENDING", "APPROVED"):
            if not (self._now() < _parse_iso(expires_at)):
                self.mark_expired(run_id)
                status = "EXPIRED"

        return ApprovalRecord(
            run_id=row[0],
            payload_json=row[1],
            payload_hash=row[2],
            status=status,
            created_at=row[4],
            expires_at=expires_at,
            decided_at=row[6],
            decided_by=row[7],
            consumed_at=row[8],
        )

    def list_all(self) -> list[ApprovalRecord]:
        """List all approval records ordered by database insertion id."""
        with self._connect() as conn:
            cur = conn.execute(
                """
                SELECT run_id, payload_json, payload_hash, status, created_at, expires_at, decided_at, decided_by, consumed_at
                FROM approvals
                ORDER BY id ASC;
                """
            )
            rows = cur.fetchall()

        records = []
        for row in rows:
            rec = self.get(row[0])
            if rec is not None:
                records.append(rec)
        return records

    def mark_expired(self, run_id: str) -> bool:
        """Mark record EXPIRED only if in PENDING or APPROVED status and expired."""
        with self._connect() as conn:
            cur = conn.execute(
                "SELECT status, expires_at FROM approvals WHERE run_id = ?;",
                (run_id,),
            )
            row = cur.fetchone()
            if row is None:
                return False
            status, expires_at = row[0], row[1]
            if status not in ("PENDING", "APPROVED"):
                return False
            if self._now() < _parse_iso(expires_at):
                return False

            cur = conn.execute(
                """
                UPDATE approvals
                SET status = 'EXPIRED'
                WHERE run_id = ? AND status IN ('PENDING', 'APPROVED');
                """,
                (run_id,),
            )
            conn.commit()
            return cur.rowcount > 0

    def mark_consumed(self, run_id: str) -> bool:
        """Single conditional consumption update requiring APPROVED status."""
        consumed_at = _format_iso(self._now())
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE approvals
                SET status = 'CONSUMED', consumed_at = ?
                WHERE run_id = ? AND status = 'APPROVED';
                """,
                (consumed_at, run_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def mark_revoked(self, run_id: str) -> bool:
        """Revoke pending or approved approval request upon kill switch event."""
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE approvals
                SET status = 'REVOKED'
                WHERE run_id = ? AND status IN ('PENDING', 'APPROVED');
                """,
                (run_id,),
            )
            conn.commit()
            return cur.rowcount == 1
