"""Phase 0 verification script running comprehensive compliance checks."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

TOTAL_CHECKS = 0
FAILED_CHECKS = 0


def report(name: str, passed: bool, reason: str = "") -> None:
    global TOTAL_CHECKS, FAILED_CHECKS
    TOTAL_CHECKS += 1
    if passed:
        print(f"[PASS] {name}")
    else:
        FAILED_CHECKS += 1
        print(f"[FAIL] {name}: {reason}")


def check_python_version() -> None:
    name = "Python is 3.11 or newer"
    try:
        vi = sys.version_info
        if vi >= (3, 11):
            report(name, True)
        else:
            report(name, False, f"Detected Python version {vi.major}.{vi.minor}, expected >= 3.11")
    except Exception as e:
        report(name, False, str(e))


def check_files_and_folders() -> None:
    name = "All project files, folders, and .gitkeep files exist"
    required = [
        "LICENSE",
        ".gitignore",
        ".env.example",
        "README.md",
        "pyproject.toml",
        "inbox/renewals/.gitkeep",
        "traces/.gitkeep",
        "control/.gitkeep",
        "data/.gitkeep",
        "fixtures/.gitkeep",
        "mock_portal/.gitkeep",
        "src/agent/__init__.py",
        "src/agent/__main__.py",
        "src/agent/constants.py",
        "src/agent/util.py",
        "src/agent/config.py",
        "src/agent/trace.py",
        "src/agent/context.py",
        "src/agent/policy.py",
        "src/agent/executor.py",
        "src/agent/cli.py",
        "tests/test_config.py",
        "tests/test_trace.py",
        "tests/test_executor.py",
        "tests/test_policy.py",
        "tests/test_cli.py",
        "scripts/verify_phase0.py",
    ]
    missing = [f for f in required if not (PROJECT_ROOT / f).is_file()]
    if not missing:
        report(name, True)
    else:
        report(name, False, f"Missing files: {missing}")


def check_license() -> None:
    name = "LICENSE is valid MIT with required copyright"
    try:
        p = PROJECT_ROOT / "LICENSE"
        content = p.read_text(encoding="utf-8")
        if "MIT" in content and "Copyright (c) 2026 The Renewal Auditor authors" in content:
            report(name, True)
        else:
            report(name, False, "LICENSE does not contain MIT text or required copyright line")
    except Exception as e:
        report(name, False, str(e))


def check_gitignore() -> None:
    name = ".gitignore contains all required entries"
    try:
        content = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
        required_patterns = [
            ".env",
            ".venv/",
            "__pycache__/",
            "*.egg-info/",
            ".pytest_cache/",
            "control/STOP",
        ]
        missing = [pat for pat in required_patterns if pat not in content]
        if not missing:
            report(name, True)
        else:
            report(name, False, f"Missing patterns: {missing}")
    except Exception as e:
        report(name, False, str(e))


def check_env_example() -> None:
    name = ".env.example contains 12 settings and empty API key"
    try:
        content = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
        expected_keys = [
            "MOCK_MODE",
            "LLM_PROVIDER",
            "LLM_MODEL",
            "LLM_API_KEY",
            "MAX_STEPS_PER_RUN",
            "MAX_RUN_SECONDS",
            "MAX_COST_USD",
            "PORTAL_URL",
            "TRACE_DIR",
            "INBOX_DIR",
            "CONTROL_DIR",
            "DATA_DIR",
        ]
        missing = []
        api_key_empty = False
        for line in content.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip()
                if k == "LLM_API_KEY" and v == "":
                    api_key_empty = True

        for k in expected_keys:
            if not re.search(rf"^{k}\s*=", content, re.MULTILINE):
                missing.append(k)

        if not missing and api_key_empty:
            report(name, True)
        else:
            reasons = []
            if missing:
                reasons.append(f"missing {missing}")
            if not api_key_empty:
                reasons.append("LLM_API_KEY is not empty")
            report(name, False, "; ".join(reasons))
    except Exception as e:
        report(name, False, str(e))


def check_git_status() -> None:
    name = "Git repository initialized and .env ignored and untracked"
    try:
        git_dir = PROJECT_ROOT / ".git"
        if not git_dir.exists():
            report(name, False, ".git directory not found")
            return

        res_ignore = subprocess.run(
            ["git", "check-ignore", ".env"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        if res_ignore.returncode != 0:
            report(name, False, ".env is not ignored by git")
            return

        res_tracked = subprocess.run(
            ["git", "ls-files", ".env"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        if res_tracked.stdout.strip():
            report(name, False, ".env is tracked in git")
            return

        report(name, True)
    except Exception as e:
        report(name, False, str(e))


def check_pytest_run() -> None:
    name = "Pytest passes with at least 40 tests and no skips/failures"
    chained = os.environ.get("VERIFY_CHAINED") == "1"
    if chained:
        name += " (own test files; the full suite runs at the top level)"
    own_files = [
        "tests/test_config.py",
        "tests/test_trace.py",
        "tests/test_executor.py",
        "tests/test_policy.py",
        "tests/test_cli.py",
    ]
    try:
        if chained:
            cmd = [sys.executable, "-m", "pytest"] + own_files + ["-q"]
            timeout = 180
        else:
            cmd = [sys.executable, "-m", "pytest", "-q"]
            timeout = 1800
        res = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        output = res.stdout + "\n" + res.stderr
        last_line = output.strip().splitlines()[-1] if output.strip() else ""

        match = re.search(r"(\d+)\s+passed", last_line)
        passed_count = int(match.group(1)) if match else 0

        has_failures = "failed" in last_line or "error" in last_line
        has_skips = "skipped" in last_line or "xfailed" in last_line

        if res.returncode == 0 and passed_count >= 40 and not has_failures and not has_skips:
            report(name, True)
        else:
            report(
                name,
                False,
                f"passed={passed_count} (min 40 required), returncode={res.returncode}, summary='{last_line}'",
            )
    except Exception as e:
        report(name, False, str(e))


def check_cli_version() -> None:
    name = "CLI version command outputs renewal-auditor 0.1.0"
    try:
        cmd = [sys.executable, "-m", "agent", "version"]
        res = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        out = res.stdout.strip()
        if res.returncode == 0 and out == "renewal-auditor 0.1.0":
            report(name, True)
        else:
            report(name, False, f"returncode={res.returncode}, output={out!r}")
    except Exception as e:
        report(name, False, str(e))


def check_end_to_end_executor() -> None:
    name = "End-to-end tool execution and secret redaction verification"
    temp_dir = tempfile.mkdtemp()
    try:
        from agent import policy
        from agent.config import load_config
        from agent.context import RunContext
        from agent.executor import ToolRegistry, execute_tool
        from agent.policy import PolicyDecision
        from agent.trace import TraceWriter, read_trace

        orig_check = policy.check
        policy.check = lambda tool, args, ctx: PolicyDecision(True, "test-allow-all", "TEST")
        try:
            secret = "super_confidential_secret_value"
            cfg = load_config(env_file=None, environ={})
            writer = TraceWriter(temp_dir, "run-e2e-check", secret_values=[secret])
            ctx = RunContext(run_id="run-e2e-check", config=cfg, trace=writer)

            registry = ToolRegistry()
            registry.register("echo", lambda x: f"Echo: {x}")

            arg_val = f"data_with_{secret}"
            result = execute_tool(ctx, "echo", {"x": arg_val}, registry=registry)

            if result != f"Echo: {arg_val}":
                report(name, False, f"Unexpected tool result: {result}")
                return

            events = read_trace(writer.file_path)
            if len(events) != 2:
                report(name, False, f"Expected exactly 2 trace lines, found {len(events)}")
                return

            call_ev, result_ev = events[0], events[1]
            raw_text = Path(writer.file_path).read_text(encoding="utf-8")
            if secret in raw_text:
                report(name, False, "Secret appeared in trace file text")
                return

            expected_fields = {
                "ts",
                "run_id",
                "step",
                "state",
                "event",
                "tool",
                "args",
                "result_summary",
                "policy",
                "reason",
                "cost_usd",
            }
            if set(call_ev.keys()) != expected_fields or set(result_ev.keys()) != expected_fields:
                report(name, False, "Trace event missing required 11 fields")
                return

            if call_ev["event"] != "tool_call" or call_ev["tool"] != "echo" or call_ev["policy"] != "allow":
                report(name, False, f"Unexpected tool_call attributes: {call_ev}")
                return

            if result_ev["event"] != "tool_result" or result_ev["tool"] != "echo":
                report(name, False, f"Unexpected tool_result attributes: {result_ev}")
                return

            report(name, True)
        finally:
            policy.check = orig_check
    except Exception as e:
        report(name, False, str(e))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def check_secret_patterns_in_repo() -> None:
    name = "Repository scan for exposed secrets"
    try:
        res = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        files = [PROJECT_ROOT / f for f in res.stdout.splitlines() if f.strip()]

        patterns = [
            (re.compile(r"sk-[A-Za-z0-9_-]{20,}"), "sk- token pattern"),
            (re.compile(r"AIza[0-9A-Za-z-_]{30,}"), "Google API key pattern"),
            (re.compile(r"ghp_[0-9A-Za-z]{30,}"), "GitHub token pattern"),
            (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "Private key header"),
        ]

        found_secrets = []
        for file_path in files:
            if not file_path.is_file():
                continue
            if file_path.stat().st_size > 1_000_000:
                continue
            try:
                text = file_path.read_text(encoding="utf-8", errors="ignore")
                for pat, desc in patterns:
                    if pat.search(text):
                        found_secrets.append(f"{file_path.name} ({desc})")
            except Exception:
                continue

        if not found_secrets:
            report(name, True)
        else:
            report(name, False, f"Suspected secrets in: {found_secrets}")
    except Exception as e:
        report(name, False, str(e))


def main() -> None:
    check_python_version()
    check_files_and_folders()
    check_license()
    check_gitignore()
    check_env_example()
    check_git_status()
    check_pytest_run()
    check_cli_version()
    check_end_to_end_executor()
    check_secret_patterns_in_repo()

    if FAILED_CHECKS == 0:
        print("PHASE 0: PASS")
        sys.exit(0)
    else:
        print(f"PHASE 0: FAIL ({FAILED_CHECKS} failed)")
        sys.exit(1)


if __name__ == "__main__":
    main()
