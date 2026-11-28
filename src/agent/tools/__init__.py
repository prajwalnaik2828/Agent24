"""Tool registry builder for Renewal Auditor pipeline."""

from agent.config import Config
from agent.executor import ToolRegistry
from agent.tools.catalog import search_alternatives
from agent.tools.documents import read_document
from agent.tools.history import query_history


def build_registry(config: Config) -> ToolRegistry:
    """Construct ToolRegistry exposing only the three Phase 2 tools bound to config."""
    registry = ToolRegistry()

    registry.register(
        "read_document",
        lambda path: read_document(path, config.inbox_dir),
    )
    registry.register(
        "query_history",
        lambda provider: query_history(provider, config.data_dir),
    )
    registry.register(
        "search_alternatives",
        lambda provider, max_price_cents, period: search_alternatives(
            provider, max_price_cents, period, config.data_dir
        ),
    )

    return registry
