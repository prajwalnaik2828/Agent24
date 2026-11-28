"""Tool registry builder for Renewal Auditor pipeline."""

from __future__ import annotations

from agent.config import Config
from agent.executor import ToolRegistry
from agent.tools.browser import BrowserDriver, browser_fill_tool, browser_open_tool
from agent.tools.catalog import search_alternatives
from agent.tools.documents import read_document
from agent.tools.history import query_history


def build_registry(config: Config, browser: BrowserDriver | None = None) -> ToolRegistry:
    """Construct ToolRegistry exposing the three pipeline tools, and optionally browser tools."""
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

    if browser is not None:
        registry.register(
            "browser_open",
            lambda url: browser_open_tool(browser, url),
        )
        registry.register(
            "browser_fill",
            lambda fields: browser_fill_tool(browser, fields),
        )

    return registry
