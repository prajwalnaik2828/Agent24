"""Tool for querying historical billing records from SQLite database."""

from pathlib import Path
import re
import sqlite3
from typing import List

from agent.errors import DataError
from agent.models import BillRecord

PROVIDER_SLUG_PATTERN = re.compile(r"^[a-z0-9-]{1,40}$")


def query_history(provider: str, data_dir: Path | str) -> List[BillRecord]:
    """Query billing history for a given provider slug in read-only mode."""
    if not PROVIDER_SLUG_PATTERN.match(provider):
        raise ValueError("invalid provider slug")

    db_path = Path(data_dir).resolve() / "history.sqlite"
    if not db_path.is_file():
        raise DataError(f"history.sqlite not found in {data_dir}. Run: python scripts/seed_data.py")

    uri = f"file:{db_path.as_posix()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        try:
            cur = conn.cursor()
            query = """
                SELECT id, provider, plan, price_cents, currency, period, billed_on, payee_name, payee_account
                FROM bills
                WHERE provider = ?
                ORDER BY billed_on DESC, id DESC
            """
            rows = cur.execute(query, (provider,)).fetchall()
            records = [
                BillRecord(
                    id=r[0],
                    provider=r[1],
                    plan=r[2],
                    price_cents=r[3],
                    currency=r[4],
                    period=r[5],
                    billed_on=r[6],
                    payee_name=r[7],
                    payee_account=r[8],
                )
                for r in rows
            ]
            return records
        finally:
            conn.close()
    except sqlite3.Error as e:
        raise DataError("history database could not be read") from e
