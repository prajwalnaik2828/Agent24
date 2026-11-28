"""Human approval interface for irreversible switch operations."""

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Callable

from agent.approvals import _format_iso, _parse_iso
from agent.errors import ApprovalError
from agent.models import ApprovalRecord


def decide(
    data_dir: Path | str,
    run_id: str,
    decision: str,
    now: Callable[[], datetime] | None = None,
    decided_by: str = "cli",
) -> ApprovalRecord:
    """Record human decision (APPROVED or DENIED) on a pending approval request."""
    if decision not in ("APPROVED", "DENIED"):
        raise ValueError(f"invalid decision: {decision}")

    db_path = Path(data_dir).resolve() / "approvals.sqlite"
    if not db_path.is_file():
        raise ApprovalError(f"no approval request for {run_id}")

    clock = now if now is not None else (lambda: datetime.now(timezone.utc))
    now_dt = clock()
    now_iso = _format_iso(now_dt)

    with closing(sqlite3.connect(db_path, timeout=5.0)) as conn:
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
            raise ApprovalError(f"no approval request for {run_id}")

        status = row[3]
        expires_at = row[5]

        if status != "PENDING":
            raise ApprovalError(f"request is {status}, not pending")

        if not (now_dt < _parse_iso(expires_at)):
            conn.execute(
                "UPDATE approvals SET status = 'EXPIRED' WHERE run_id = ? AND status = 'PENDING';",
                (run_id,),
            )
            conn.commit()
            raise ApprovalError("request has expired")

        cur = conn.execute(
            """
            UPDATE approvals
            SET status = ?, decided_at = ?, decided_by = ?
            WHERE run_id = ? AND status = 'PENDING';
            """,
            (decision, now_iso, decided_by, run_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            raise ApprovalError("request is no longer pending")

    return ApprovalRecord(
        run_id=row[0],
        payload_json=row[1],
        payload_hash=row[2],
        status=decision,
        created_at=row[4],
        expires_at=expires_at,
        decided_at=now_iso,
        decided_by=decided_by,
        consumed_at=row[8],
    )


def summary_lines(record: ApprovalRecord) -> list[str]:
    """Generate display lines presenting proposal details for interactive human review."""
    payload = json.loads(record.payload_json)
    fields = payload.get("fields", {})
    period = payload.get("period", "monthly")
    per_str = "month" if period == "monthly" else "year"
    price_cents = payload.get("price_cents", 0)
    price_usd = price_cents / 100.0

    return [
        f"Approval request for run {record.run_id}",
        f"provider: {payload.get('provider_slug', '')}",
        f"plan: {payload.get('plan_name', '')} ({payload.get('plan_id', '')})",
        f"price: USD {price_usd:.2f} per {per_str}",
        f"account holder: {fields.get('account_holder', '')}",
        f"account number: {fields.get('account_number', '')}",
        f"contact email: {fields.get('contact_email', '')}",
        f"payee: {payload.get('payee_name', '')} ({payload.get('payee_account', '')})",
        f"payload hash: {record.payload_hash[:16]}",
        f"expires at: {record.expires_at}",
    ]
