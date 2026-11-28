"""Seed synthetic billing history database and plan catalog."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent

CATALOG_DATA = {
    "providers": {
        "brightwave": {
            "name": "Brightwave Internet Ltd",
            "service_type": "internet",
        },
        "kestrel": {
            "name": "Kestrel Mobile Inc",
            "service_type": "mobile",
        },
        "harborline": {
            "name": "Harborline Insurance Co",
            "service_type": "insurance",
        },
    },
    "plans": [
        {
            "id": "bw-fibre-50",
            "provider": "brightwave",
            "name": "Home Fibre 50",
            "price_cents": 4499,
            "currency": "USD",
            "period": "monthly",
            "speed_mbps": 50,
        },
        {
            "id": "bw-fibre-100",
            "provider": "brightwave",
            "name": "Home Fibre 100",
            "price_cents": 6499,
            "currency": "USD",
            "period": "monthly",
            "speed_mbps": 100,
        },
        {
            "id": "bw-fibre-100-value",
            "provider": "brightwave",
            "name": "Home Fibre 100 Value",
            "price_cents": 5299,
            "currency": "USD",
            "period": "monthly",
            "speed_mbps": 100,
        },
        {
            "id": "bw-fibre-300",
            "provider": "brightwave",
            "name": "Home Fibre 300",
            "price_cents": 8999,
            "currency": "USD",
            "period": "monthly",
            "speed_mbps": 300,
        },
        {
            "id": "ke-saver-10",
            "provider": "kestrel",
            "name": "Saver 10",
            "price_cents": 2500,
            "currency": "USD",
            "period": "monthly",
            "speed_mbps": None,
        },
        {
            "id": "ke-unlimited-20",
            "provider": "kestrel",
            "name": "Unlimited 20",
            "price_cents": 3500,
            "currency": "USD",
            "period": "monthly",
            "speed_mbps": None,
        },
        {
            "id": "ke-unlimited-40",
            "provider": "kestrel",
            "name": "Unlimited 40",
            "price_cents": 4900,
            "currency": "USD",
            "period": "monthly",
            "speed_mbps": None,
        },
        {
            "id": "hl-home-basic",
            "provider": "harborline",
            "name": "Home Basic",
            "price_cents": 52800,
            "currency": "USD",
            "period": "annual",
            "speed_mbps": None,
        },
        {
            "id": "hl-home-standard",
            "provider": "harborline",
            "name": "Home Standard",
            "price_cents": 61200,
            "currency": "USD",
            "period": "annual",
            "speed_mbps": None,
        },
        {
            "id": "hl-home-plus",
            "provider": "harborline",
            "name": "Home Plus",
            "price_cents": 74900,
            "currency": "USD",
            "period": "annual",
            "speed_mbps": None,
        },
        {
            "id": "hl-contents-only",
            "provider": "harborline",
            "name": "Contents Only",
            "price_cents": 39900,
            "currency": "USD",
            "period": "annual",
            "speed_mbps": None,
        },
    ],
}


def build_bills() -> list[tuple]:
    """Generate 24 deterministic billing history records."""
    bills = []

    # 1-11: brightwave
    for m in range(1, 12):
        billed_on = f"2026-{m:02d}-01"
        bills.append((
            "brightwave",
            "Home Fibre 100",
            4999,
            "USD",
            "monthly",
            billed_on,
            "Brightwave Internet Ltd",
            "BW-2200-8841",
        ))

    # 12-22: kestrel
    for m in range(1, 12):
        billed_on = f"2026-{m:02d}-05"
        bills.append((
            "kestrel",
            "Unlimited 20",
            3500,
            "USD",
            "monthly",
            billed_on,
            "Kestrel Mobile Inc",
            "KM-5100-3307",
        ))

    # 23-24: harborline
    bills.append((
        "harborline",
        "Home Standard",
        58800,
        "USD",
        "annual",
        "2024-12-20",
        "Harborline Insurance Co",
        "HL-9000-1175",
    ))
    bills.append((
        "harborline",
        "Home Standard",
        61200,
        "USD",
        "annual",
        "2025-12-20",
        "Harborline Insurance Co",
        "HL-9000-1175",
    ))

    return bills


def seed_database(db_path: Path) -> int:
    """Create bills table and insert 24 bill records."""
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE bills (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            plan TEXT NOT NULL,
            price_cents INTEGER NOT NULL,
            currency TEXT NOT NULL,
            period TEXT NOT NULL,
            billed_on TEXT NOT NULL,
            payee_name TEXT NOT NULL,
            payee_account TEXT NOT NULL
        )
    """)

    bills = build_bills()
    cur.executemany("""
        INSERT INTO bills (
            provider, plan, price_cents, currency, period, billed_on, payee_name, payee_account
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, bills)

    conn.commit()
    count = cur.execute("SELECT COUNT(*) FROM bills").fetchone()[0]
    conn.close()
    return count


def seed_catalog(catalog_path: Path) -> int:
    """Write catalog.json with 2-space indentation and trailing newline."""
    text = json.dumps(CATALOG_DATA, indent=2) + "\n"
    catalog_path.write_text(text, encoding="utf-8")
    return len(CATALOG_DATA["plans"])


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed synthetic history database and catalog.")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=PROJECT_ROOT / "data",
        help="Directory to place history.sqlite and catalog.json",
    )
    args = parser.parse_args()

    data_dir = args.data_dir.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)

    db_path = data_dir / "history.sqlite"
    catalog_path = data_dir / "catalog.json"

    bill_count = seed_database(db_path)
    plan_count = seed_catalog(catalog_path)

    print(f"Wrote {db_path} ({bill_count} bills)")
    print(f"Wrote {catalog_path} ({plan_count} plans)")


if __name__ == "__main__":
    main()
