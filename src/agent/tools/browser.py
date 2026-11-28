"""Browser automation driver enforcing domain isolation and form-fill restrictions."""

from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Callable, Protocol
from urllib.parse import urljoin, urlsplit

from agent.config import Config
from agent.constants import KILL_CHECK_INTERVAL_MS, TOOL_MAX_RETRIES, TOOL_TIMEOUT_S
from agent.errors import BrowserBlocked, BrowserError
from agent.models import FillResult, PageInfo
from agent.netguard import allowed_origin, is_allowed_url

ALLOWED_FIELDS = ("plan_id", "account_holder", "account_number", "contact_email")


class BrowserDriver(Protocol):
    """Protocol defining the safe restricted browser driver interface."""

    def open(self, url: str) -> PageInfo: ...
    def fill(self, fields: dict[str, str]) -> FillResult: ...
    def close(self) -> None: ...

    @property
    def closed(self) -> bool: ...


class PlaywrightBrowser:
    """Restricted Playwright browser client locked to a single authorized portal origin."""

    def __init__(
        self,
        config: Config,
        artifacts_dir: Path | str,
        on_retry: Callable[[str, int], None] | None = None,
        timeout_ms: int | None = None,
        check_kill: Callable[[], None] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self.config = config
        self.artifacts_dir = Path(artifacts_dir)
        self.on_retry = on_retry
        self.timeout_ms = (TOOL_TIMEOUT_S * 1000) if timeout_ms is None else timeout_ms
        self.check_kill = check_kill
        self.sleep_fn = sleep_fn

        self.started = False
        self._closed = False
        self.blocked_hosts: list[str] = []

        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._screenshot_counter = 0

    def _sleep(self, seconds: float) -> None:
        """Wait in slices of KILL_CHECK_INTERVAL_MS checking the kill switch."""
        rem = seconds
        step = KILL_CHECK_INTERVAL_MS / 1000.0
        sleeper = self.sleep_fn or time.sleep
        while rem > 0:
            if self.check_kill:
                self.check_kill()
            to_sleep = min(step, rem)
            sleeper(to_sleep)
            rem -= to_sleep
        if self.check_kill:
            self.check_kill()

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def page(self) -> Any:
        return self._page

    def _ensure_browser_started(self) -> None:
        """Lazily initialize Chromium browser, locked context, and request routing."""
        if self._closed:
            raise BrowserError("browser is closed")
        if self.started:
            return

        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(headless=self.config.browser_headless)
        self._context = self._browser.new_context(
            accept_downloads=False,
            viewport={"width": 1000, "height": 800},
            service_workers="block",
        )

        origin = allowed_origin(self.config.portal_url)

        def _route_handler(route: Any, request: Any) -> None:
            req_url = request.url
            if not is_allowed_url(req_url, origin):
                host = urlsplit(req_url).netloc
                self.blocked_hosts.append(host)
                route.abort()
                return

            try:
                resp = route.fetch(max_redirects=0)
            except Exception:
                route.abort()
                return

            loc = resp.headers.get("location")
            if loc:
                target_url = urljoin(req_url, loc)
                if not is_allowed_url(target_url, origin):
                    host = urlsplit(target_url).netloc
                    self.blocked_hosts.append(host)
                    route.abort()
                    return

            route.fulfill(response=resp)

        self._context.route("**/*", _route_handler)
        self._page = self._context.new_page()
        self._page.set_default_timeout(self.timeout_ms)
        self._page.on("popup", lambda p: p.close())
        self.started = True

    def screenshot(self, label: str) -> str:
        """Capture a full-page PNG screenshot with a sequential index prefix."""
        self._screenshot_counter += 1
        name = f"{self._screenshot_counter:02d}-{label}.png"
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        out_path = self.artifacts_dir / name
        self._page.screenshot(path=str(out_path), full_page=True)
        return name

    def open(self, url: str) -> PageInfo:
        """Navigate to an allowed URL on the authorized portal origin."""
        if self._closed:
            raise BrowserError("browser is closed")

        origin = allowed_origin(self.config.portal_url)
        if not is_allowed_url(url, origin):
            raise BrowserBlocked("DOMAIN_NOT_ALLOWED", "url is not on the domain allowlist")

        self._ensure_browser_started()

        for attempt in range(1, 1 + TOOL_MAX_RETRIES + 1):
            if self.check_kill:
                self.check_kill()
            blocked_before = len(self.blocked_hosts)
            try:
                resp = self._page.goto(url)
                if len(self.blocked_hosts) > blocked_before:
                    raise BrowserBlocked(
                        "DOMAIN_NOT_ALLOWED",
                        "a request to a host outside the allowlist was blocked",
                    )

                status = resp.status if resp else None
                if status is not None and status >= 400:
                    raise BrowserError(f"portal returned status {status}")

                current_url = self._page.url
                if not is_allowed_url(current_url, origin):
                    self._page.close()
                    self._page = None
                    raise BrowserBlocked("DOMAIN_NOT_ALLOWED", "browser left the allowed domain")

                title = self._page.title()
                shot_name = self.screenshot("open")
                return PageInfo(url=current_url, title=title, status=status, screenshot=shot_name)

            except BrowserBlocked:
                raise
            except BrowserError:
                raise
            except Exception:
                if len(self.blocked_hosts) > blocked_before:
                    raise BrowserBlocked(
                        "DOMAIN_NOT_ALLOWED",
                        "a request to a host outside the allowlist was blocked",
                    )
                if attempt <= TOOL_MAX_RETRIES:
                    if self.on_retry:
                        self.on_retry("open", attempt)
                    self._sleep(0.5 * attempt)
                else:
                    raise BrowserError("page could not be opened")

        raise BrowserError("page could not be opened")

    def fill(self, fields: dict[str, str]) -> FillResult:
        """Fill restricted switch form fields and verify populated values."""
        if self._closed:
            raise BrowserError("browser is closed")

        if not fields or not isinstance(fields, dict):
            raise BrowserBlocked("FIELD_NOT_ALLOWED", "field not allowed: empty")

        for key in fields.keys():
            if key not in ALLOWED_FIELDS:
                raise BrowserBlocked("FIELD_NOT_ALLOWED", f"field not allowed: {key}")

        if not self._page or self._page.is_closed():
            raise BrowserError("no page is open")

        for key, val in fields.items():
            if not isinstance(val, str) or len(val) > 100:
                raise BrowserError(f"invalid value for {key}")

        origin = allowed_origin(self.config.portal_url)
        initial_url = self._page.url

        for attempt in range(1, 1 + TOOL_MAX_RETRIES + 1):
            if self.check_kill:
                self.check_kill()
            blocked_before = len(self.blocked_hosts)
            try:
                filled_names: list[str] = []
                for field_name in ALLOWED_FIELDS:
                    if field_name in fields:
                        val = fields[field_name]
                        if field_name == "plan_id":
                            self._page.select_option("#plan_id", value=val)
                        else:
                            self._page.fill(f"#{field_name}", val)
                        filled_names.append(field_name)

                if len(self.blocked_hosts) > blocked_before:
                    raise BrowserBlocked(
                        "DOMAIN_NOT_ALLOWED",
                        "a request to a host outside the allowlist was blocked",
                    )

                read_back: dict[str, str] = {}
                for field_name in fields:
                    val = self._page.input_value(f"#{field_name}")
                    read_back[field_name] = val
                    if val != fields[field_name]:
                        raise BrowserError(f"field value mismatch: {field_name}")

                current_url = self._page.url
                if not is_allowed_url(current_url, origin):
                    raise BrowserBlocked("DOMAIN_NOT_ALLOWED", "browser left the allowed domain")
                if current_url != initial_url:
                    raise BrowserError("page navigated during fill")

                shot_name = self.screenshot("fill")
                return FillResult(
                    filled=filled_names,
                    values=read_back,
                    screenshot=shot_name,
                    submit_clicked=False,
                )

            except BrowserBlocked:
                raise
            except BrowserError:
                raise
            except Exception:
                if len(self.blocked_hosts) > blocked_before:
                    raise BrowserBlocked(
                        "DOMAIN_NOT_ALLOWED",
                        "a request to a host outside the allowlist was blocked",
                    )
                if attempt <= TOOL_MAX_RETRIES:
                    if self.on_retry:
                        self.on_retry("fill", attempt)
                    self._sleep(0.5 * attempt)
                else:
                    raise BrowserError("form could not be filled")

        raise BrowserError("form could not be filled")

    def close(self) -> None:
        """Safely close context, browser, and playwright instance."""
        if self._closed:
            return
        self._closed = True

        if self._page is not None:
            try:
                self._page.close()
            except Exception:
                pass
            self._page = None

        if self._context is not None:
            try:
                self._context.close()
            except Exception:
                pass
            self._context = None

        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:
                pass
            self._browser = None

        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None


def browser_open_tool(driver: BrowserDriver, url: str) -> dict[str, Any]:
    """Tool wrapper navigating browser to specified URL."""
    res = driver.open(url)
    return res.model_dump()


def browser_fill_tool(driver: BrowserDriver, fields: dict[str, str]) -> dict[str, Any]:
    """Tool wrapper setting restricted form values."""
    res = driver.fill(fields)
    return res.model_dump()
