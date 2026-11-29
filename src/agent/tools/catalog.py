"""Catalog lookup and alternative plan search tools."""

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any, Dict, List

from agent.errors import DataError
from agent.models import CatalogPlan


@dataclass
class Catalog:
    """Catalog holding provider specifications and plan options."""
    providers: Dict[str, Dict[str, Any]]
    plans: List[CatalogPlan]


def _normalize_name(name: str) -> str:
    """Trim, collapse multiple spaces, and convert to lowercase."""
    return re.sub(r"\s+", " ", name.strip()).lower()


def load_catalog(data_dir: Path | str) -> Catalog:
    """Load and parse catalog.json from the specified data directory."""
    cat_path = Path(data_dir).resolve() / "catalog.json"
    if not cat_path.is_file():
        raise DataError(f"catalog.json not found in {data_dir}. Run: python scripts/seed_data.py")

    try:
        data = json.loads(cat_path.read_text(encoding="utf-8"))
    except Exception as e:
        raise DataError("catalog.json is invalid") from e

    if not isinstance(data, dict):
        raise DataError("catalog.json is invalid")
    if "providers" not in data or not isinstance(data["providers"], dict):
        raise DataError("catalog.json is invalid")
    if "plans" not in data or not isinstance(data["plans"], list):
        raise DataError("catalog.json is invalid")

    try:
        plans = []
        for p in data["plans"]:
            if not isinstance(p, dict):
                raise ValueError("plan entry must be a dictionary")
            plans.append(
                CatalogPlan(
                    id=p["id"],
                    provider=p["provider"],
                    name=p["name"],
                    price_cents=p["price_cents"],
                    currency=p["currency"],
                    period=p["period"],
                    speed_mbps=p.get("speed_mbps"),
                )
            )
    except Exception as e:
        raise DataError("catalog.json is invalid") from e

    return Catalog(providers=data["providers"], plans=plans)


def find_provider_slug(catalog: Catalog, name: str) -> str | None:
    """Find provider slug matching the given provider name."""
    norm_target = _normalize_name(name)
    for slug, info in catalog.providers.items():
        if _normalize_name(info.get("name", "")) == norm_target:
            return slug
    return None


def find_current_plan(catalog: Catalog, provider_slug: str, plan_name: str) -> CatalogPlan | None:
    """Find existing catalog plan by provider slug and normalized plan name."""
    norm_target = _normalize_name(plan_name)
    for p in catalog.plans:
        if p.provider == provider_slug and _normalize_name(p.name) == norm_target:
            return p
    return None


def search_alternatives(
    provider: str,
    max_price_cents: int,
    period: str,
    data_dir: Path | str,
) -> List[CatalogPlan]:
    """Search catalog for strictly cheaper plans matching provider and billing period."""
    catalog = load_catalog(data_dir)
    matches = [
        p
        for p in catalog.plans
        if p.provider == provider
        and p.period == period
        and p.price_cents < max_price_cents
    ]
    # Sorted by price ascending, then id ascending
    matches.sort(key=lambda p: (p.price_cents, p.id))
    return matches
