"""Static source-code guarantees enforcing architectural security boundaries."""

import ast
from pathlib import Path
import re
import pytest

from agent.config import load_config
from agent.policy import KNOWN_TOOLS, PAYMENT_WORDS
from agent.tools import build_registry
from tests.helpers_phase3 import FakeBrowser, FakeSubmitter

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_AGENT = PROJECT_ROOT / "src" / "agent"


def test_only_human_approval_contains_sql_decision_assignment():
    # Proves: No Python file in src/agent except human_approval.py writes APPROVED or DENIED in SQL.
    pattern = re.compile(r"SET\s+status\s*=\s*['\"]?(APPROVED|DENIED|\?)", re.IGNORECASE)
    for p in SRC_AGENT.rglob("*.py"):
        if p.name == "human_approval.py":
            continue
        content = p.read_text(encoding="utf-8")
        assert not pattern.search(content), f"Found unauthorized SQL status assignment in {p}"


def test_only_human_approval_defines_decide():
    # Proves: No file under src/agent defines a 'decide' function except human_approval.py.
    for p in SRC_AGENT.rglob("*.py"):
        if p.name == "human_approval.py":
            continue
        content = p.read_text(encoding="utf-8")
        tree = ast.parse(content, filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert node.name != "decide", f"Found unauthorized 'decide' function in {p}"


def test_only_cli_imports_human_approval():
    # Proves: No file in src/agent except cli.py imports from the human_approval module.
    for p in SRC_AGENT.rglob("*.py"):
        if p.name in ("cli.py", "human_approval.py"):
            continue
        content = p.read_text(encoding="utf-8")
        tree = ast.parse(content, filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "human_approval" not in alias.name, f"Forbidden import of human_approval in {p}"
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    assert "human_approval" not in node.module, f"Forbidden import from human_approval in {p}"


def test_core_modules_do_not_mention_human_approval():
    # Proves: orchestrator.py, policy.py, approvals.py, and all tools/ files never mention 'human_approval'.
    targets = [
        SRC_AGENT / "orchestrator.py",
        SRC_AGENT / "policy.py",
        SRC_AGENT / "approvals.py",
    ] + list((SRC_AGENT / "tools").rglob("*.py"))

    for path in targets:
        text = path.read_text(encoding="utf-8")
        assert "human_approval" not in text, f"{path.name} mentions human_approval"


def test_click_confinement_to_submit_tool():
    # Proves: The .click( method call appears strictly in tools/submit.py and nowhere else in src/agent.
    for p in SRC_AGENT.rglob("*.py"):
        text = p.read_text(encoding="utf-8")
        if p.name == "submit.py":
            assert ".click(" in text, f"Expected .click( in {p}"
        else:
            assert ".click(" not in text, f"Unauthorized .click( found in {p}"


def test_known_tools_matches_exact_seven_tools():
    # Proves: KNOWN_TOOLS tuple consists of exactly the 7 sanctioned tool names.
    expected = {
        "read_document",
        "query_history",
        "search_alternatives",
        "browser_open",
        "browser_fill",
        "request_approval",
        "submit_switch",
    }
    assert set(KNOWN_TOOLS) == expected
    assert len(KNOWN_TOOLS) == 7


def test_tool_registry_with_all_options_contains_exact_seven_tools(tmp_path: Path):
    # Proves: ToolRegistry constructed with full options exposes exactly the 7 known tools with zero payment names.
    cfg = load_config(env_file=None, environ={"DATA_DIR": str(tmp_path)})
    browser = FakeBrowser()
    submitter = FakeSubmitter()
    reg = build_registry(cfg, browser=browser, with_approval=True, submitter=submitter)

    tool_names = set(reg._tools.keys())
    assert tool_names == set(KNOWN_TOOLS)

    for name in tool_names:
        assert not any(pw in name.lower() for pw in PAYMENT_WORDS), f"Tool {name} contains payment keyword"


def test_approve_command_has_no_yes_option():
    # Proves: The CLI approve command does not provide any --yes option to bypass confirmation.
    cli_content = (SRC_AGENT / "cli.py").read_text(encoding="utf-8")
    tree = ast.parse(cli_content)

    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "approve":
            fn_code = ast.get_source_segment(cli_content, node) or ""
            assert "--yes" not in fn_code
            assert "yes: bool" not in fn_code


def test_forbidden_imports_and_deletes_scan():
    # Proves: Phase 4 modules avoid dangerous standard library modules and file deletion calls.
    forbidden_modules = {"shutil", "os.system", "subprocess", "requests", "httpx", "urllib.request"}
    modules_to_scan = [
        SRC_AGENT / "approvals.py",
        SRC_AGENT / "human_approval.py",
        SRC_AGENT / "policy.py",
        SRC_AGENT / "tools" / "submit.py",
    ]

    for p in modules_to_scan:
        content = p.read_text(encoding="utf-8")
        assert "unlink(" not in content and "rmdir(" not in content
        tree = ast.parse(content, filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in forbidden_modules, f"Forbidden module {alias.name} in {p}"
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    assert node.module not in forbidden_modules, f"Forbidden from-import {node.module} in {p}"


def test_playwright_submitter_consumes_before_click():
    # Proves: PlaywrightSubmitter.submit calls mark_consumed BEFORE calling .click().
    submit_file = SRC_AGENT / "tools" / "submit.py"
    tree = ast.parse(submit_file.read_text(encoding="utf-8"))
    consumed_lineno = None
    click_lineno = None
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr == "mark_consumed":
                consumed_lineno = node.lineno
            elif isinstance(node.func, ast.Attribute) and node.func.attr == "click":
                click_lineno = node.lineno

    assert consumed_lineno is not None, "mark_consumed call not found in submit.py"
    assert click_lineno is not None, ".click() call not found in submit.py"
    assert consumed_lineno < click_lineno, (
        f"mark_consumed (line {consumed_lineno}) must be called before .click() (line {click_lineno})"
    )
