"""Configuration loader and schema validation for Renewal Auditor."""

from dataclasses import dataclass
import os
from pathlib import Path
import re
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

TRUTHY_VALUES = {"1", "true", "yes", "on"}
FALSY_VALUES = {"0", "false", "no", "off"}


class ConfigError(Exception):
    """Raised when configuration values are missing, invalid, or conflicting."""
    pass


@dataclass(frozen=True)
class Config:
    """Frozen configuration settings for agent runtime."""
    mock_mode: bool
    llm_provider: str
    llm_model: str
    llm_api_key: str
    max_steps_per_run: int
    max_run_seconds: int
    max_cost_usd: float
    portal_url: str
    trace_dir: Path
    inbox_dir: Path
    control_dir: Path
    data_dir: Path
    browser_headless: bool = True

    def secret_values(self) -> list[str]:
        """Return list of non-empty secret values for redaction."""
        if self.llm_api_key:
            return [self.llm_api_key]
        return []


def _parse_env_file(path: Path) -> dict[str, str]:
    """Parse key-value pairs from a .env file without modifying the environment."""
    result: dict[str, str] = {}
    if not path.is_file():
        return result
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip("'\"")
            result[k] = v
    return result


def _resolve_dir(val: str) -> Path:
    """Resolve directory path against PROJECT_ROOT if relative."""
    p = Path(val)
    if p.is_absolute():
        return p
    return PROJECT_ROOT / p


def load_config(
    env_file: str | Path | None = None,
    environ: dict[str, str] | None = None,
) -> Config:
    """Load configuration from optional env file and environment dictionary.

    Values from env_file are read first, overridden by values in environ.
    """
    raw_values: dict[str, str] = {}

    if env_file is not None:
        raw_values.update(_parse_env_file(Path(env_file)))

    source_env = os.environ if environ is None else environ
    for k in (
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
        "BROWSER_HEADLESS",
    ):
        if k in source_env:
            raw_values[k] = source_env[k]

    # MOCK_MODE (default: true)
    raw_mock = raw_values.get("MOCK_MODE", "true").strip().lower()
    if raw_mock in TRUTHY_VALUES:
        mock_mode = True
    elif raw_mock in FALSY_VALUES:
        mock_mode = False
    else:
        raise ConfigError(f"Invalid MOCK_MODE value: {raw_values.get('MOCK_MODE')}")

    # BROWSER_HEADLESS (default: true)
    raw_headless = raw_values.get("BROWSER_HEADLESS", "true").strip().lower()
    if raw_headless in TRUTHY_VALUES:
        browser_headless = True
    elif raw_headless in FALSY_VALUES:
        browser_headless = False
    else:
        raise ConfigError(f"Invalid BROWSER_HEADLESS value: {raw_values.get('BROWSER_HEADLESS')}")

    llm_provider = raw_values.get("LLM_PROVIDER", "mock").strip()
    llm_model = raw_values.get("LLM_MODEL", "").strip()
    llm_api_key = raw_values.get("LLM_API_KEY", "").strip()

    if not mock_mode and not llm_api_key:
        raise ConfigError("LLM_API_KEY must not be empty when MOCK_MODE is false")

    # MAX_STEPS_PER_RUN (positive integer)
    raw_steps = raw_values.get("MAX_STEPS_PER_RUN", "40")
    try:
        max_steps_per_run = int(raw_steps)
        if max_steps_per_run <= 0:
            raise ValueError()
    except (ValueError, TypeError):
        raise ConfigError(f"MAX_STEPS_PER_RUN must be a whole number greater than 0, got: {raw_steps}")

    # MAX_RUN_SECONDS (positive integer)
    raw_seconds = raw_values.get("MAX_RUN_SECONDS", "300")
    try:
        max_run_seconds = int(raw_seconds)
        if max_run_seconds <= 0:
            raise ValueError()
    except (ValueError, TypeError):
        raise ConfigError(f"MAX_RUN_SECONDS must be a whole number greater than 0, got: {raw_seconds}")

    # MAX_COST_USD (positive float)
    raw_cost = raw_values.get("MAX_COST_USD", "1.00")
    try:
        max_cost_usd = float(raw_cost)
        if max_cost_usd <= 0.0:
            raise ValueError()
    except (ValueError, TypeError):
        raise ConfigError(f"MAX_COST_USD must be greater than 0, got: {raw_cost}")

    portal_url = raw_values.get("PORTAL_URL", "http://127.0.0.1:5055").strip()
    m_portal = re.match(r"^http://(127\.0\.0\.1|localhost):(\d{1,5})/?$", portal_url)
    if not m_portal or not (1 <= int(m_portal.group(2)) <= 65535):
        raise ConfigError("PORTAL_URL must be an http address on 127.0.0.1 or localhost, with a port")
    portal_url = portal_url.rstrip("/")

    trace_dir = _resolve_dir(raw_values.get("TRACE_DIR", "traces").strip())
    inbox_dir = _resolve_dir(raw_values.get("INBOX_DIR", "inbox/renewals").strip())
    control_dir = _resolve_dir(raw_values.get("CONTROL_DIR", "control").strip())
    data_dir = _resolve_dir(raw_values.get("DATA_DIR", "data").strip())

    return Config(
        mock_mode=mock_mode,
        llm_provider=llm_provider,
        llm_model=llm_model,
        llm_api_key=llm_api_key,
        max_steps_per_run=max_steps_per_run,
        max_run_seconds=max_run_seconds,
        max_cost_usd=max_cost_usd,
        portal_url=portal_url,
        trace_dir=trace_dir,
        inbox_dir=inbox_dir,
        control_dir=control_dir,
        data_dir=data_dir,
        browser_headless=browser_headless,
    )


def load_default_config() -> Config:
    """Load default project configuration from PROJECT_ROOT/.env if present."""
    env_file = PROJECT_ROOT / ".env"
    return load_config(env_file=env_file if env_file.is_file() else None)
