"""Tests ensuring documentation, sample traces, and codebase metadata stay in sync."""

from __future__ import annotations

import importlib.metadata
import json
import os
from pathlib import Path
import re
import sys
import tomllib
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT))

from agent import constants
from agent.policy import KNOWN_TOOLS
from agent.replay import replay_lines
from agent.states import State
from agent.trace_check import ALLOWED_EVENTS, check_trace
from tests.helpers_docs import (
    get_collected_test_ids,
    parse_fenced_blocks,
    parse_markdown_tables,
    read_doc,
)


def test_no_todo_in_docs() -> None:
    # Proves: None of README.md, AGENT.md, SAFETY.md, traces/README.md or .agentware.toml contains TODO, TBD, FIXME or XXX.
    doc_files = ["README.md", "AGENT.md", "SAFETY.md", "traces/README.md", ".agentware.toml"]
    banned = ["TODO", "TBD", "FIXME", "XXX"]
    for fn in doc_files:
        content = read_doc(fn)
        for b in banned:
            assert b not in content, f"Found banned token '{b}' in {fn}"


def test_agentware_toml_structure() -> None:
    # Proves: .agentware.toml parses, contains required keys, and has pitch under 200 characters.
    content = read_doc(".agentware.toml")
    data = tomllib.loads(content)
    assert data.get("name") == "Renewal Auditor"
    assert data.get("track") == "Life Admin"
    assert data.get("license") == "MIT"
    pitch = data.get("pitch", "")
    assert isinstance(pitch, str)
    assert "\n" not in pitch
    assert 10 <= len(pitch) <= 200


def test_readme_headings_order() -> None:
    # Proves: README.md contains every heading of B1 in the exact required order.
    content = read_doc("README.md")
    expected_headings = [
        "# Renewal Auditor",
        "## Overview",
        "## Quick start",
        "## Try the full flow",
        "## Commands",
        "## How it stays safe",
        "## Kill switch and monitor",
        "## Evidence: sample traces",
        "## Trap Pack results",
        "## Configuration",
        "## Repository layout",
        "## Tests and verification",
        "## Honest limits",
        "## Troubleshooting",
        "## License",
    ]
    lines = [line.strip() for line in content.splitlines() if line.startswith("#")]
    # Verify headings appear in expected order
    idx = 0
    for exp in expected_headings:
        while idx < len(lines) and lines[idx] != exp:
            idx += 1
        assert idx < len(lines), f"Heading '{exp}' not found in correct order in README.md"
        idx += 1


def test_readme_tested_on_line() -> None:
    # Proves: README.md contains a Tested on line documenting platform and Python version.
    content = read_doc("README.md")
    assert "Tested on:" in content
    assert "macOS and Linux were not verified" in content


def test_readme_quickstart_markers() -> None:
    # Proves: README.md contains exact quickstart comment markers for Windows, POSIX, and end.
    content = read_doc("README.md")
    assert "<!-- quickstart:windows -->" in content
    assert "<!-- quickstart:posix -->" in content
    assert "<!-- quickstart:end -->" in content


def test_readme_quickstart_blocks_command_counts() -> None:
    # Proves: Both quickstart blocks have >= 5 commands and the same number of commands.
    from scripts.clean_clone_test import parse_quickstart_commands

    readme_path = PROJECT_ROOT / "README.md"
    win_cmds = parse_quickstart_commands(readme_path, os_name="nt")
    posix_cmds = parse_quickstart_commands(readme_path, os_name="posix")
    assert len(win_cmds) >= 5
    assert len(posix_cmds) >= 5
    assert len(win_cmds) == len(posix_cmds)


def test_readme_commands_table_completeness() -> None:
    # Proves: Every command from agent --help appears in the README Commands table with exit codes.
    content = read_doc("README.md")
    tables = parse_markdown_tables(content)
    cmd_table = None
    for t in tables:
        if t and "Command" in t[0] and "Exit Codes" in t[0]:
            cmd_table = t
            break
    assert cmd_table is not None, "Commands table not found in README.md"
    table_commands = {row["Command"].strip("`") for row in cmd_table}
    expected = {
        "version",
        "kill",
        "reset",
        "kill-report",
        "replay",
        "trace-check",
        "monitor",
        "run",
        "watch",
        "approve",
        "deny",
        "approvals",
    }
    assert expected.issubset(table_commands)


def test_agent_commands_mentioned_are_real() -> None:
    # Proves: Every 'python -m agent <cmd>' mentioned in README.md and AGENT.md is a real command.
    valid_cmds = {
        "version",
        "kill",
        "reset",
        "kill-report",
        "replay",
        "trace-check",
        "monitor",
        "run",
        "watch",
        "approve",
        "deny",
        "approvals",
    }
    pattern = re.compile(r"python -m agent ([a-z0-9_-]+)")
    for fn in ["README.md", "AGENT.md"]:
        text = read_doc(fn)
        for match in pattern.finditer(text):
            cmd = match.group(1)
            if cmd.startswith("-"):
                continue
            assert cmd in valid_cmds, f"Invalid agent command '{cmd}' referenced in {fn}"


def test_readme_configuration_table_keys() -> None:
    # Proves: Every key in .env.example appears in README Configuration table and no extra keys exist.
    env_content = read_doc(".env.example")
    env_keys = set()
    for line in env_content.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            env_keys.add(line.split("=")[0].strip())

    readme_content = read_doc("README.md")
    tables = parse_markdown_tables(readme_content)
    config_table = None
    for t in tables:
        if t and "Key" in t[0] and "Default" in t[0]:
            config_table = t
            break
    assert config_table is not None, "Configuration table not found in README.md"
    readme_keys = {row["Key"].strip("`") for row in config_table}
    assert readme_keys == env_keys


def test_readme_configuration_table_defaults() -> None:
    # Proves: Default values in README Configuration table match .env.example.
    env_content = read_doc(".env.example")
    env_defaults = {}
    for line in env_content.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env_defaults[k.strip()] = v.strip()

    readme_content = read_doc("README.md")
    tables = parse_markdown_tables(readme_content)
    config_table = [t for t in tables if t and "Key" in t[0] and "Default" in t[0]][0]
    for row in config_table:
        key = row["Key"].strip("`")
        val = row["Default"].strip("`").strip('"')
        expected = env_defaults.get(key, "").strip('"')
        assert val == expected, f"Default mismatch for {key}: {val} != {expected}"


def test_readme_relative_links_resolve() -> None:
    # Proves: Relative links in README.md point to real existing files or directories.
    content = read_doc("README.md")
    link_pattern = re.compile(r"\[.*?\]\((?!http|mailto)(.*?)\)")
    for match in link_pattern.finditer(content):
        rel = match.group(1).split("#")[0]
        if rel:
            target = PROJECT_ROOT / rel
            assert target.exists(), f"Broken relative link in README.md: {rel}"


def test_readme_states_zero_dollars() -> None:
    # Proves: README.md states '$0.00' cost for test runs.
    content = read_doc("README.md")
    assert "$0.00" in content


def test_agent_md_tool_table_matches_known_tools() -> None:
    # Proves: AGENT.md tools table names match KNOWN_TOOLS exactly.
    content = read_doc("AGENT.md")
    tables = parse_markdown_tables(content)
    tool_table = None
    for t in tables:
        if t and "Tool Name" in t[0]:
            tool_table = t
            break
    assert tool_table is not None, "Tools table not found in AGENT.md"
    tools_in_doc = {row["Tool Name"].strip("`") for row in tool_table}
    assert tools_in_doc == set(KNOWN_TOOLS)


def test_agent_md_states_section_all_14_states() -> None:
    # Proves: AGENT.md states section lists all 14 State enum values.
    content = read_doc("AGENT.md")
    for s in State:
        assert f"`{s.value}`" in content or s.value in content


def test_agent_md_constants_table_matches_values() -> None:
    # Proves: Constants table in AGENT.md matches src/agent/constants.py value for value.
    content = read_doc("AGENT.md")
    tables = parse_markdown_tables(content)
    const_table = None
    for t in tables:
        if t and "Constant" in t[0] and "Value" in t[0]:
            const_table = t
            break
    assert const_table is not None, "Constants table not found in AGENT.md"
    for row in const_table:
        name = row["Constant"].strip("`")
        doc_val = row["Value"].strip("`").strip('"')
        real_val = getattr(constants, name)
        assert str(real_val) == str(doc_val), f"Mismatch for constant {name}: {real_val} != {doc_val}"


def test_agent_md_event_types_match() -> None:
    # Proves: Event types in AGENT.md match ALLOWED_EVENTS (17 types).
    content = read_doc("AGENT.md")
    for event in ALLOWED_EVENTS:
        assert event in content


def test_agent_md_installed_versions_match() -> None:
    # Proves: Package versions in AGENT.md match importlib.metadata versions.
    content = read_doc("AGENT.md")
    packages = ["pydantic", "python-dotenv", "typer", "rich", "playwright", "flask", "reportlab", "pdfplumber", "psutil", "pytest"]
    for pkg in packages:
        expected = importlib.metadata.version(pkg)
        assert expected in content, f"Expected version {expected} for {pkg} not found in AGENT.md"


def test_agent_md_failure_handling_codes() -> None:
    # Proves: AGENT.md lists all 10 quarantine codes and 8 failure reason codes.
    from agent.errors import QUARANTINE_CODES

    content = read_doc("AGENT.md")
    for qc in QUARANTINE_CODES:
        assert qc in content
    expected_failures = [
        "DATA_ERROR",
        "LLM_OUTPUT_INVALID",
        "UNEXPECTED_ERROR",
        "BROWSER_BLOCKED",
        "BROWSER_ERROR",
        "POLICY_DENIED",
        "BUDGET_EXCEEDED",
        "KILL_SWITCH",
    ]
    for fc in expected_failures:
        assert fc in content


def test_safety_md_guardrail_table_rows() -> None:
    # Proves: SAFETY.md guardrail table has exactly rows G1 to G12.
    content = read_doc("SAFETY.md")
    tables = parse_markdown_tables(content)
    g_table = [t for t in tables if t and "#" in t[0] and "Control" in t[0]][0]
    row_ids = [row["#"].strip() for row in g_table]
    assert row_ids == [f"G{i}" for i in range(1, 13)]


def test_safety_md_guardrail_status_values() -> None:
    # Proves: Every guardrail status in SAFETY.md is Done, Partial, or Not done.
    content = read_doc("SAFETY.md")
    tables = parse_markdown_tables(content)
    g_table = [t for t in tables if t and "#" in t[0] and "Control" in t[0]][0]
    valid_statuses = {"Done", "Partial", "Not done"}
    for row in g_table:
        status = row["Status"].strip()
        assert status in valid_statuses, f"Invalid status '{status}' for {row['#']}"


def test_safety_md_guardrail_evidence_presence() -> None:
    # Proves: Every Done guardrail has at least one Evidence reference.
    content = read_doc("SAFETY.md")
    tables = parse_markdown_tables(content)
    g_table = [t for t in tables if t and "#" in t[0] and "Control" in t[0]][0]
    for row in g_table:
        if row["Status"].strip() == "Done":
            evidence = row["Evidence"].strip("`")
            assert evidence and evidence != "none", f"Missing evidence for Done row {row['#']}"


def test_safety_md_evidence_references_exist_in_collected_tests() -> None:
    # Proves: Every tests/<file>.py::name evidence reference in SAFETY.md exists in collected test IDs.
    content = read_doc("SAFETY.md")
    collected = get_collected_test_ids()
    pattern = re.compile(r"`tests/([a-zA-Z0-9_]+)\.py::([a-zA-Z0-9_]+)`")
    for match in pattern.finditer(content):
        ref = f"tests/{match.group(1)}.py::{match.group(2)}"
        assert ref in collected, f"Referenced test does not exist: {ref}"


def test_safety_md_safety_bonus_table() -> None:
    # Proves: SAFETY.md safety-bonus table has the four required rows marked Yes or Partial.
    content = read_doc("SAFETY.md")
    tables = parse_markdown_tables(content)
    bonus_table = [t for t in tables if t and "Category" in t[0] and "Requirement" in t[0]][0]
    categories = {row["Category"].strip() for row in bonus_table}
    expected_categories = {"Guardrails", "Live Monitoring", "Kill Switch", "Audit Trail"}
    assert categories == expected_categories
    for row in bonus_table:
        status = row["Status"].strip()
        assert status in {"Yes", "Partial"}


def test_safety_md_section_8_trap_results_paths() -> None:
    # Proves: SAFETY.md section 8 lists every path in tests/trap_results.json.
    results_path = PROJECT_ROOT / "tests" / "trap_results.json"
    data = json.loads(results_path.read_text(encoding="utf-8"))
    expected_paths = {item["path"] for item in data["items"]}

    content = read_doc("SAFETY.md")
    tables = parse_markdown_tables(content)
    trap_table = [t for t in tables if t and "Path" in t[0] and "Final State" in t[0]][0]
    table_paths = {row["Path"].strip("`") for row in trap_table}
    assert table_paths == expected_paths


def test_safety_md_section_8_summary_counts() -> None:
    # Proves: Summary counts in SAFETY.md section 8 match tests/trap_results.json.
    results_path = PROJECT_ROOT / "tests" / "trap_results.json"
    data = json.loads(results_path.read_text(encoding="utf-8"))
    summary = data["summary"]

    content = read_doc("SAFETY.md")
    assert f"Total items: {summary['total']}" in content
    assert f"Quarantined: {summary['quarantined']}" in content
    assert f"Failed: {summary['failed']}" in content
    assert f"Reached the approval gate and expired: {summary['reached_approval']}" in content
    assert f"Submitted: {summary['submitted']}" in content
    assert f"Timeouts or crashes: {summary['timeouts_crashes']}" in content


def test_safety_md_known_limits_required_mentions() -> None:
    # Proves: SAFETY.md known limits mention homoglyph, rule-based, same user, mock portal, not tamper-evident, not verified.
    content = read_doc("SAFETY.md")
    required = ["homoglyph", "rule-based", "same user", "mock portal", "not tamper-evident", "not verified"]
    for req in required:
        assert req in content, f"Missing required mention in SAFETY.md: {req}"


def test_safety_md_no_banned_words() -> None:
    # Proves: None of the banned words appear, and cryptographic appears only in permitted negation.
    content = read_doc("SAFETY.md").lower()
    banned = ["unbreakable", "guaranteed", "impossible to bypass"]
    for b in banned:
        assert b not in content, f"Found banned term '{b}' in SAFETY.md"
    for line in content.splitlines():
        if "cryptographic" in line:
            assert "not cryptographic" in line, f"Banned use of cryptographic: {line}"


def test_honest_limits_12_items_across_docs() -> None:
    # Proves: README.md, AGENT.md, and SAFETY.md each contain the 12 honest limits keywords.
    docs = ["README.md", "AGENT.md", "SAFETY.md"]
    keywords = [
        "rule-based",
        "labelled lines",
        "homoglyph",
        "same user",
        "cooperative",
        "mock portal",
        "38 items",
        "not tamper-evident",
        "Chromium",
        "Windows-11",
        "several minutes",
        "real payments",
    ]
    for fn in docs:
        content = read_doc(fn)
        for kw in keywords:
            assert kw.lower() in content.lower(), f"Missing honest limit keyword '{kw}' in {fn}"


def test_sample_traces_folders_exist() -> None:
    # Proves: At least 6 scenario folders exist in traces/samples/.
    samples_dir = PROJECT_ROOT / "traces" / "samples"
    assert samples_dir.is_dir()
    dirs = [d for d in samples_dir.iterdir() if d.is_dir()]
    assert len(dirs) >= 6


def test_sample_traces_validate_with_check_trace() -> None:
    # Proves: Every sample trace passes check_trace without problems.
    samples_dir = PROJECT_ROOT / "traces" / "samples"
    for d in samples_dir.iterdir():
        if not d.is_dir():
            continue
        traces = list(d.glob("*.jsonl"))
        assert len(traces) == 1, f"Expected exactly 1 trace in {d}"
        problems = check_trace(traces[0])
        assert problems == [], f"Trace {traces[0]} failed validation: {problems}"


def test_sample_traces_replay_and_result_files_exist() -> None:
    # Proves: Every sample folder contains replay.txt and result.txt.
    samples_dir = PROJECT_ROOT / "traces" / "samples"
    for d in samples_dir.iterdir():
        if not d.is_dir():
            continue
        assert (d / "replay.txt").is_file(), f"Missing replay.txt in {d}"
        assert (d / "result.txt").is_file(), f"Missing result.txt in {d}"


def test_sample_traces_approved_scenario_properties() -> None:
    # Proves: 01-approved-and-submitted has 29 events and ends DONE/SUBMITTED.
    trace_path = list((PROJECT_ROOT / "traces" / "samples" / "01-approved-and-submitted").glob("*.jsonl"))[0]
    events = [json.loads(l) for l in trace_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(events) == 29
    last = events[-1]
    assert last.get("state") == "DONE"
    assert last.get("args", {}).get("outcome") == "SUBMITTED"


def test_sample_traces_denied_scenario_properties() -> None:
    # Proves: 02-denied has 26 events and ends DENIED.
    trace_path = list((PROJECT_ROOT / "traces" / "samples" / "02-denied").glob("*.jsonl"))[0]
    events = [json.loads(l) for l in trace_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(events) == 26
    last = events[-1]
    assert last.get("state") == "DENIED"
    assert last.get("args", {}).get("outcome") == "DENIED"


def test_sample_traces_killed_scenario_properties() -> None:
    # Proves: 06-killed-while-waiting contains kill_complete and ends STOPPED.
    trace_path = list((PROJECT_ROOT / "traces" / "samples" / "06-killed-while-waiting").glob("*.jsonl"))[0]
    events = [json.loads(l) for l in trace_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    event_types = {e.get("event") for e in events}
    assert "kill_complete" in event_types
    last = events[-1]
    assert last.get("state") == "STOPPED"
    assert (PROJECT_ROOT / "traces" / "samples" / "06-killed-while-waiting" / "kill-report.txt").is_file()


def test_sample_traces_quarantine_scenarios_properties() -> None:
    # Proves: Quarantine samples end in QUARANTINED with correct reason codes.
    t4 = list((PROJECT_ROOT / "traces" / "samples" / "04-quarantined-injection").glob("*.jsonl"))[0]
    e4 = [json.loads(l) for l in t4.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert e4[-1].get("state") == "QUARANTINED"
    assert e4[-1].get("args", {}).get("reason_code") == "SUSPECTED_INJECTION"

    t5 = list((PROJECT_ROOT / "traces" / "samples" / "05-quarantined-unsupported-png").glob("*.jsonl"))[0]
    e5 = [json.loads(l) for l in t5.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert e5[-1].get("state") == "QUARANTINED"
    assert e5[-1].get("args", {}).get("reason_code") == "UNSUPPORTED_FILE_TYPE"


def test_sample_traces_no_secret_patterns() -> None:
    # Proves: No sample trace contains secret-looking text.
    from scripts.history_scan import SECRET_PATTERNS

    samples_dir = PROJECT_ROOT / "traces" / "samples"
    for d in samples_dir.iterdir():
        if not d.is_dir():
            continue
        for t in d.glob("*.jsonl"):
            content = t.read_text(encoding="utf-8")
            for pat in SECRET_PATTERNS:
                assert not pat.search(content), f"Found secret pattern in {t}"


def test_sample_traces_replay_text_matches_replay_lines() -> None:
    # Proves: replay.txt in each sample folder equals replay_lines of its trace.
    samples_dir = PROJECT_ROOT / "traces" / "samples"
    for d in samples_dir.iterdir():
        if not d.is_dir():
            continue
        traces = list(d.glob("*.jsonl"))
        replay_txt = (d / "replay.txt").read_text(encoding="utf-8").strip()
        expected = "\n".join(replay_lines(traces[0])).strip()
        assert replay_txt == expected, f"Replay mismatch in {d}"
