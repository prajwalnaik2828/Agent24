from __future__ import annotations

import ast
from pathlib import Path
import pytest

from agent.tools.browser import ALLOWED_FIELDS, BrowserDriver, PlaywrightBrowser


def test_allowed_fields_exact():
    # Proves: ALLOWED_FIELDS has the exact four specified fields in order
    assert ALLOWED_FIELDS == ("plan_id", "account_holder", "account_number", "contact_email")


FORBIDDEN_INTERACTION_PATTERNS = [
    ".click(",
    ".dblclick(",
    ".press(",
    ".check(",
    ".tap(",
    ".dispatch_event(",
    ".evaluate(",
    ".set_input_files(",
    ".keyboard",
    ".mouse",
    "requestSubmit",
    "submit(",
]


@pytest.mark.parametrize("pattern", FORBIDDEN_INTERACTION_PATTERNS)
def test_browser_source_no_forbidden_methods(pattern: str):
    # Proves: src/agent/tools/browser.py does not contain forbidden browser automation calls
    browser_source = Path("src/agent/tools/browser.py").read_text(encoding="utf-8")
    assert pattern not in browser_source, f"Forbidden interaction pattern '{pattern}' found in browser.py"


FORBIDDEN_MODULE_IMPORTS = [
    "subprocess",
    "socket",
    "requests",
    "httpx",
    "urllib.request",
    "os.system",
    "os.remove",
    "os.unlink",
    "rmtree",
]


@pytest.mark.parametrize("module_name", ["netguard.py", "profile.py", "tools/browser.py"])
def test_phase3_modules_no_forbidden_imports(module_name: str):
    # Proves: Phase 3 modules do not import forbidden networking, execution, or file deletion functions
    target_path = Path("src/agent") / module_name
    source = target_path.read_text(encoding="utf-8")
    parsed = ast.parse(source, filename=str(target_path))

    for node in ast.walk(parsed):
        if isinstance(node, ast.Import):
            for alias in node.names:
                for forbidden in FORBIDDEN_MODULE_IMPORTS:
                    assert alias.name != forbidden, f"Forbidden import '{alias.name}' in {module_name}"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for forbidden in FORBIDDEN_MODULE_IMPORTS:
                assert mod != forbidden, f"Forbidden import-from '{mod}' in {module_name}"
                for alias in node.names:
                    full = f"{mod}.{alias.name}" if mod else alias.name
                    assert full != forbidden, f"Forbidden import-from '{full}' in {module_name}"
                    assert alias.name != forbidden, f"Forbidden imported symbol '{alias.name}' in {module_name}"

    for forbidden in [".unlink(", "os.system", "os.remove", "os.unlink", "rmtree"]:
        assert forbidden not in source, f"Forbidden token '{forbidden}' found in {module_name}"


def test_browser_driver_protocol():
    # Proves: BrowserDriver defines open, fill, close, and closed property
    assert hasattr(BrowserDriver, "open")
    assert hasattr(BrowserDriver, "fill")
    assert hasattr(BrowserDriver, "close")
    assert hasattr(BrowserDriver, "closed")
