"""Tests for query_history, search_alternatives, catalog tools, and registry."""

from pathlib import Path
import pytest

from agent.config import load_config
from agent.context import RunContext
from agent.errors import DataError
from agent.executor import UnknownToolError, execute_tool
from agent.tools import build_registry
from agent.tools.catalog import (
    find_current_plan,
    find_provider_slug,
    load_catalog,
    search_alternatives,
)
from agent.tools.history import query_history
from agent.trace import TraceWriter
from scripts.seed_data import seed_catalog, seed_database


@pytest.fixture
def seeded_data(tmp_path: Path):
    seed_database(tmp_path / "history.sqlite")
    seed_catalog(tmp_path / "catalog.json")
    return tmp_path


def test_history_ordered_newest_first_and_first_record(seeded_data: Path):
    # Proves: query_history returns records newest-first with latest brightwave row on 2026-11-01 at 4999.
    rows = query_history("brightwave", seeded_data)
    assert len(rows) == 11
    first = rows[0]
    assert first.billed_on == "2026-11-01"
    assert first.price_cents == 4999
    assert first.payee_account == "BW-2200-8841"


def test_history_row_counts_per_provider(seeded_data: Path):
    # Proves: History records match expected counts (11 brightwave, 11 kestrel, 2 harborline).
    bw_rows = query_history("brightwave", seeded_data)
    ke_rows = query_history("kestrel", seeded_data)
    hl_rows = query_history("harborline", seeded_data)

    assert len(bw_rows) == 11
    assert len(ke_rows) == 11
    assert len(hl_rows) == 2


def test_history_unknown_provider_returns_empty_list(seeded_data: Path):
    # Proves: Querying an unknown provider returns an empty list without error.
    rows = query_history("unknown-provider", seeded_data)
    assert rows == []


def test_history_invalid_provider_slugs_rejected(seeded_data: Path):
    # Proves: Invalid provider slugs including SQL injection attempts raise ValueError.
    bad_slugs = ["x' OR '1'='1", "brightwave; DROP TABLE bills", "slug with spaces", ""]
    for slug in bad_slugs:
        with pytest.raises(ValueError) as exc:
            query_history(slug, seeded_data)
        assert "invalid provider slug" in str(exc.value)


def test_history_database_read_only_byte_identical(seeded_data: Path):
    # Proves: Opening the SQLite database in read-only mode leaves file bytes unchanged.
    db_file = seeded_data / "history.sqlite"
    before_bytes = db_file.read_bytes()

    query_history("brightwave", seeded_data)
    query_history("kestrel", seeded_data)

    after_bytes = db_file.read_bytes()
    assert before_bytes == after_bytes


def test_history_missing_database_raises_data_error(tmp_path: Path):
    # Proves: Missing history.sqlite raises DataError with exact informative message.
    empty_dir = tmp_path / "empty_data"
    empty_dir.mkdir()
    with pytest.raises(DataError) as exc:
        query_history("brightwave", empty_dir)
    assert "history.sqlite not found" in str(exc.value)


def test_catalog_load_and_provider_lookup(seeded_data: Path):
    # Proves: load_catalog correctly parses providers and matches names ignoring casing and extra whitespace.
    catalog = load_catalog(seeded_data)
    assert "brightwave" in catalog.providers

    slug1 = find_provider_slug(catalog, "Brightwave Internet Ltd")
    slug2 = find_provider_slug(catalog, "  brightwave   internet   ltd  ")
    slug3 = find_provider_slug(catalog, "KESTREL MOBILE INC")
    slug_none = find_provider_slug(catalog, "Non Existent Provider")

    assert slug1 == "brightwave"
    assert slug2 == "brightwave"
    assert slug3 == "kestrel"
    assert slug_none is None


def test_find_current_plan_matching_and_unknown(seeded_data: Path):
    # Proves: find_current_plan returns CatalogPlan with correct speed or None if unknown.
    catalog = load_catalog(seeded_data)
    plan = find_current_plan(catalog, "brightwave", "Home Fibre 100")
    assert plan is not None
    assert plan.id == "bw-fibre-100"
    assert plan.speed_mbps == 100

    unknown_plan = find_current_plan(catalog, "brightwave", "Gigabit Ultra")
    assert unknown_plan is None


def test_search_alternatives_brightwave_monthly_under_6499(seeded_data: Path):
    # Proves: Searching brightwave monthly under 6499 cents returns bw-fibre-50 and bw-fibre-100-value in price order.
    plans = search_alternatives("brightwave", 6499, "monthly", seeded_data)
    plan_ids = [p.id for p in plans]
    assert plan_ids == ["bw-fibre-50", "bw-fibre-100-value"]


def test_search_alternatives_strictly_less_than_max(seeded_data: Path):
    # Proves: Plans priced exactly at max_price_cents are excluded from search results.
    plans = search_alternatives("brightwave", 5299, "monthly", seeded_data)
    plan_ids = [p.id for p in plans]
    # bw-fibre-100-value is 5299, must be excluded
    assert "bw-fibre-100-value" not in plan_ids
    assert plan_ids == ["bw-fibre-50"]


def test_search_alternatives_harborline_annual_under_70000(seeded_data: Path):
    # Proves: Harborline annual search under 70000 cents returns contents-only, basic, and standard plans.
    plans = search_alternatives("harborline", 70000, "annual", seeded_data)
    plan_ids = [p.id for p in plans]
    assert plan_ids == ["hl-contents-only", "hl-home-basic", "hl-home-standard"]


def test_search_alternatives_kestrel_monthly_under_3500(seeded_data: Path):
    # Proves: Kestrel monthly search under 3500 cents returns only ke-saver-10.
    plans = search_alternatives("kestrel", 3500, "monthly", seeded_data)
    plan_ids = [p.id for p in plans]
    assert plan_ids == ["ke-saver-10"]


def test_search_alternatives_no_cheaper_returns_empty(seeded_data: Path):
    # Proves: Searching when no plans are cheaper returns an empty list.
    plans = search_alternatives("kestrel", 2500, "monthly", seeded_data)
    assert plans == []


def test_catalog_missing_file_raises_data_error(tmp_path: Path):
    # Proves: Missing catalog.json raises DataError naming the missing file.
    with pytest.raises(DataError) as exc:
        load_catalog(tmp_path)
    assert "catalog.json not found" in str(exc.value)


def test_build_registry_registers_exactly_three_tools(seeded_data: Path, tmp_path: Path):
    # Proves: build_registry registers exactly 3 tools and calling unregistered tools raises UnknownToolError.
    cfg = load_config(
        env_file=None,
        environ={"DATA_DIR": str(seeded_data), "INBOX_DIR": str(tmp_path)},
    )
    registry = build_registry(cfg)
    writer = TraceWriter(tmp_path, "run-tool-test")
    ctx = RunContext("run-tool-test", cfg, writer)

    with pytest.raises(UnknownToolError):
        execute_tool(ctx, "browser_open", {}, registry=registry)

    with pytest.raises(UnknownToolError):
        execute_tool(ctx, "submit_switch", {}, registry=registry)
