"""Tool registry builder for Renewal Auditor pipeline."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agent.approvals import ApprovalStore
from agent.config import Config
from agent.tools.browser import BrowserDriver, PlaywrightBrowser, browser_fill_tool, browser_open_tool
from agent.tools.catalog import search_alternatives
from agent.tools.documents import read_document
from agent.tools.history import query_history
from agent.tools.submit import FormSubmitter, PlaywrightSubmitter

if TYPE_CHECKING:
    from agent.executor import ToolRegistry


def build_registry(
    config: Config,
    browser: BrowserDriver | None = None,
    with_approval: bool = False,
    submitter: FormSubmitter | None = None,
    store: ApprovalStore | None = None,
) -> ToolRegistry:
    """Construct ToolRegistry exposing pipeline tools, browser tools, and approval-gated tools."""
    from agent.executor import ToolRegistry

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

    if with_approval:
        if browser is None:
            raise ValueError("browser is required when with_approval=True")

        effective_store = store if store is not None else ApprovalStore(config.data_dir)
        effective_submitter = (
            submitter
            if submitter is not None
            else PlaywrightSubmitter(browser, effective_store)
        )

        registry.register(
            "request_approval",
            lambda payload: effective_store.create_request(payload["run_id"], payload),
        )

        def _do_submit(run_id: str, payload: dict[str, Any]) -> Any:
            if run_id != payload.get("run_id"):
                raise ValueError("run_id differs from payload['run_id']")
            return effective_submitter.submit(payload)

        registry.register("submit_switch", _do_submit)

    return registry
