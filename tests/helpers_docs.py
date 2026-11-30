"""Helper utilities for documentation tests: parsing markdown tables, fenced code blocks, and collected test IDs."""

from __future__ import annotations

import functools
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def read_doc(filename: str) -> str:
    """Read a project documentation file as text."""
    doc_path = PROJECT_ROOT / filename
    if not doc_path.is_file():
        raise FileNotFoundError(f"Documentation file not found: {doc_path}")
    return doc_path.read_text(encoding="utf-8")


def parse_fenced_blocks(text: str) -> list[tuple[str, str]]:
    """Extract all fenced code blocks as (language, code_content) tuples."""
    pattern = re.compile(r"```([a-zA-Z0-9_-]*)\r?\n(.*?)\r?\n```", re.DOTALL)
    blocks: list[tuple[str, str]] = []
    for match in pattern.finditer(text):
        lang = match.group(1).strip()
        code = match.group(2)
        blocks.append((lang, code))
    return blocks


def parse_markdown_tables(text: str) -> list[list[dict[str, str]]]:
    """Parse all markdown tables in text into list of row dictionaries."""
    lines = text.splitlines()
    tables: list[list[dict[str, str]]] = []
    current_table_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|"):
            current_table_lines.append(stripped)
        else:
            if len(current_table_lines) >= 3:
                # Minimum header, separator, at least one data row
                table = _parse_single_table(current_table_lines)
                if table:
                    tables.append(table)
            current_table_lines = []

    if len(current_table_lines) >= 3:
        table = _parse_single_table(current_table_lines)
        if table:
            tables.append(table)

    return tables


def _parse_single_table(lines: list[str]) -> list[dict[str, str]]:
    if len(lines) < 2:
        return []

    # First row: headers
    headers = [col.strip() for col in lines[0].strip("|").split("|")]
    # Second row: separator (e.g. --- | ---)
    # Remaining rows: data
    rows: list[dict[str, str]] = []
    for line in lines[2:]:
        cols = [col.strip() for col in line.strip("|").split("|")]
        if len(cols) == len(headers):
            row_dict = {headers[i]: cols[i] for i in range(len(headers))}
            rows.append(row_dict)
        elif len(cols) > len(headers):
            # Combined extra cells
            row_dict = {headers[i]: cols[i] for i in range(len(headers) - 1)}
            row_dict[headers[-1]] = "|".join(cols[len(headers) - 1 :])
            rows.append(row_dict)
    return rows


@functools.lru_cache(maxsize=1)
def get_collected_test_ids() -> set[str]:
    """Collect all test IDs across the repository using pytest --collect-only -q."""
    cmd = [sys.executable, "-m", "pytest", "--collect-only", "-q"]
    res = subprocess.run(
        cmd,
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if res.returncode != 0:
        raise RuntimeError(f"pytest --collect-only failed:\n{res.stdout}\n{res.stderr}")

    test_ids = set()
    for line in res.stdout.splitlines():
        line = line.strip()
        if "::" in line and not line.startswith("no tests") and not line.startswith("="):
            test_ids.add(line)
    return test_ids
