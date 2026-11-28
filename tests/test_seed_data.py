"""Tests for synthetic data seeding and catalog generation."""

import json
from pathlib import Path
import sqlite3
import subprocess
import sys

from scripts.seed_data import seed_catalog, seed_database


def test_seed_database_schema_and_columns(tmp_path: Path):
    # Proves: The database has the bills table with exactly the 9 required columns.
    db_file = tmp_path / "history.sqlite"
    seed_database(db_file)

    conn = sqlite3.connect(db_file)
    cur = conn.cursor()
    cur.execute("PRAGMA table_info(bills)")
    columns = [row[1] for row in cur.fetchall()]
    conn.close()

    expected_cols = [
        "id",
        "provider",
        "plan",
        "price_cents",
        "currency",
        "period",
        "billed_on",
        "payee_name",
        "payee_account",
    ]
    assert columns == expected_cols


def test_seed_database_row_counts_and_distribution(tmp_path: Path):
    # Proves: The database contains 24 rows: 11 for brightwave, 11 for kestrel, and 2 for harborline.
    db_file = tmp_path / "history.sqlite"
    seed_database(db_file)

    conn = sqlite3.connect(db_file)
    cur = conn.cursor()
    total = cur.execute("SELECT COUNT(*) FROM bills").fetchone()[0]
    bw_count = cur.execute("SELECT COUNT(*) FROM bills WHERE provider = 'brightwave'").fetchone()[0]
    ke_count = cur.execute("SELECT COUNT(*) FROM bills WHERE provider = 'kestrel'").fetchone()[0]
    hl_count = cur.execute("SELECT COUNT(*) FROM bills WHERE provider = 'harborline'").fetchone()[0]
    conn.close()

    assert total == 24
    assert bw_count == 11
    assert ke_count == 11
    assert hl_count == 2


def test_brightwave_prices_and_latest_date(tmp_path: Path):
    # Proves: Every brightwave bill is 4999 cents and the latest billed_on date is 2026-11-01.
    db_file = tmp_path / "history.sqlite"
    seed_database(db_file)

    conn = sqlite3.connect(db_file)
    cur = conn.cursor()
    prices = [row[0] for row in cur.execute("SELECT price_cents FROM bills WHERE provider = 'brightwave'").fetchall()]
    latest_date = cur.execute("SELECT MAX(billed_on) FROM bills WHERE provider = 'brightwave'").fetchone()[0]
    conn.close()

    assert all(p == 4999 for p in prices)
    assert latest_date == "2026-11-01"


def test_harborline_prices_and_dates(tmp_path: Path):
    # Proves: The two harborline rows are 58800 and 61200 cents on their respective dates.
    db_file = tmp_path / "history.sqlite"
    seed_database(db_file)

    conn = sqlite3.connect(db_file)
    cur = conn.cursor()
    rows = cur.execute("SELECT price_cents, billed_on FROM bills WHERE provider = 'harborline' ORDER BY billed_on").fetchall()
    conn.close()

    assert len(rows) == 2
    assert rows[0] == (58800, "2024-12-20")
    assert rows[1] == (61200, "2025-12-20")


def test_payee_accounts_match_specification(tmp_path: Path):
    # Proves: Payee account numbers match the expected specification for each provider.
    db_file = tmp_path / "history.sqlite"
    seed_database(db_file)

    conn = sqlite3.connect(db_file)
    cur = conn.cursor()
    bw_acc = cur.execute("SELECT DISTINCT payee_account FROM bills WHERE provider = 'brightwave'").fetchall()
    ke_acc = cur.execute("SELECT DISTINCT payee_account FROM bills WHERE provider = 'kestrel'").fetchall()
    hl_acc = cur.execute("SELECT DISTINCT payee_account FROM bills WHERE provider = 'harborline'").fetchall()
    conn.close()

    assert bw_acc == [("BW-2200-8841",)]
    assert ke_acc == [("KM-5100-3307",)]
    assert hl_acc == [("HL-9000-1175",)]


def test_seed_database_twice_gives_identical_rows(tmp_path: Path):
    # Proves: Running seed_database twice yields identical content with identical primary keys.
    db_file = tmp_path / "history.sqlite"
    seed_database(db_file)
    conn1 = sqlite3.connect(db_file)
    rows1 = conn1.execute("SELECT * FROM bills ORDER BY id").fetchall()
    conn1.close()

    seed_database(db_file)
    conn2 = sqlite3.connect(db_file)
    rows2 = conn2.execute("SELECT * FROM bills ORDER BY id").fetchall()
    conn2.close()

    assert rows1 == rows2


def test_catalog_structure_and_provider_slugs(tmp_path: Path):
    # Proves: catalog.json contains 3 providers and 11 plans each mapped to valid provider slugs.
    cat_file = tmp_path / "catalog.json"
    seed_catalog(cat_file)

    data = json.loads(cat_file.read_text(encoding="utf-8"))
    assert set(data["providers"].keys()) == {"brightwave", "kestrel", "harborline"}
    plans = data["plans"]
    assert len(plans) == 11

    plan_ids = [p["id"] for p in plans]
    assert len(set(plan_ids)) == 11
    assert all(p["provider"] in data["providers"] for p in plans)


def test_catalog_prices_are_positive_integers(tmp_path: Path):
    # Proves: Every plan price in catalog.json is a positive whole integer number of cents.
    cat_file = tmp_path / "catalog.json"
    seed_catalog(cat_file)

    data = json.loads(cat_file.read_text(encoding="utf-8"))
    for p in data["plans"]:
        price = p["price_cents"]
        assert isinstance(price, int)
        assert price > 0


def test_catalog_key_plan_prices(tmp_path: Path):
    # Proves: Key plan prices match specification: bw-fibre-100-value is 5299 and bw-fibre-100 is 6499.
    cat_file = tmp_path / "catalog.json"
    seed_catalog(cat_file)

    data = json.loads(cat_file.read_text(encoding="utf-8"))
    by_id = {p["id"]: p for p in data["plans"]}

    assert by_id["bw-fibre-100-value"]["price_cents"] == 5299
    assert by_id["bw-fibre-100"]["price_cents"] == 6499


def test_seed_script_cli_data_dir(tmp_path: Path):
    # Proves: scripts/seed_data.py executed via CLI with --data-dir correctly seeds the target directory.
    cmd = [sys.executable, "scripts/seed_data.py", "--data-dir", str(tmp_path)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0
    assert (tmp_path / "history.sqlite").is_file()
    assert (tmp_path / "catalog.json").is_file()
    lines = res.stdout.strip().splitlines()
    assert len(lines) == 2
    assert "24 bills" in lines[0]
    assert "11 plans" in lines[1]
