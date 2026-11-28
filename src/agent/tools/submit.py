"""Submission tool for executing human-approved plan switches on the portal."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from agent.errors import ApprovalError, BrowserBlocked, BrowserError
from agent.models import SubmitResult
from agent.netguard import allowed_origin, is_allowed_url

if TYPE_CHECKING:
    from agent.approvals import ApprovalStore
    from agent.tools.browser import PlaywrightBrowser


class FormSubmitter(Protocol):
    """Protocol for submitting switches on the provider portal."""

    def submit(self, payload: dict[str, Any]) -> SubmitResult:
        ...


class PlaywrightSubmitter:
    """Restricted form submitter for the mock portal; the only class permitted to click."""

    def __init__(self, browser: PlaywrightBrowser, store: ApprovalStore) -> None:
        self.browser = browser
        self.store = store

    def submit(self, payload: dict[str, Any]) -> SubmitResult:
        page = self.browser.page
        if page is None:
            raise BrowserError("no page is open")

        origin = allowed_origin(payload["portal_origin"])
        if not is_allowed_url(page.url, origin):
            raise BrowserBlocked("DOMAIN_NOT_ALLOWED", f"page URL {page.url} is off-origin")

        current_fields = {
            "plan_id": page.input_value("#plan_id"),
            "account_holder": page.input_value("#account_holder"),
            "account_number": page.input_value("#account_number"),
            "contact_email": page.input_value("#contact_email"),
        }
        if current_fields != payload["fields"]:
            raise BrowserError("form changed since approval")

        consumed = self.store.mark_consumed(payload["run_id"])
        if not consumed:
            raise ApprovalError("approval could not be consumed")

        page.click("#submit-switch")

        page.wait_for_selector("#submission-id", timeout=5000)
        submission_id = page.inner_text("#submission-id").strip()

        if not is_allowed_url(page.url, origin):
            raise BrowserBlocked("DOMAIN_NOT_ALLOWED", f"page URL {page.url} is off-origin after submission")

        screenshot_name = self.browser.screenshot("submit")
        return SubmitResult(submission_id, screenshot_name)
