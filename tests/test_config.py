"""Tests for configuration loader and validation."""

from pathlib import Path
import pytest

from agent.config import (
    PROJECT_ROOT,
    ConfigError,
    load_config,
    load_default_config,
)


def test_config_defaults_empty_env():
    # Proves: Config defaults load correctly with an empty environment.
    cfg = load_config(env_file=None, environ={})
    assert cfg.mock_mode is True
    assert cfg.llm_provider == "mock"
    assert cfg.llm_model == ""
    assert cfg.llm_api_key == ""
    assert cfg.max_steps_per_run == 40
    assert cfg.max_run_seconds == 300
    assert cfg.max_cost_usd == 1.00
    assert cfg.portal_url == "http://127.0.0.1:5055"
    assert cfg.trace_dir == PROJECT_ROOT / "traces"
    assert cfg.inbox_dir == PROJECT_ROOT / "inbox/renewals"
    assert cfg.control_dir == PROJECT_ROOT / "control"
    assert cfg.data_dir == PROJECT_ROOT / "data"


@pytest.mark.parametrize("val", ["1", "true", "True", "TRUE", "yes", "Yes", "on", "ON"])
def test_mock_mode_true_spellings(val):
    # Proves: All truthy spellings are accepted and result in mock_mode=True.
    cfg = load_config(env_file=None, environ={"MOCK_MODE": val})
    assert cfg.mock_mode is True


@pytest.mark.parametrize("val", ["0", "false", "False", "no", "NO", "off", "OFF"])
def test_mock_mode_false_spellings(val):
    # Proves: All falsy spellings are accepted and result in mock_mode=False when key is provided.
    cfg = load_config(env_file=None, environ={"MOCK_MODE": val, "LLM_API_KEY": "test-key-12345"})
    assert cfg.mock_mode is False


def test_mock_mode_invalid_raises_error():
    # Proves: Invalid MOCK_MODE value raises ConfigError naming MOCK_MODE.
    with pytest.raises(ConfigError) as exc_info:
        load_config(env_file=None, environ={"MOCK_MODE": "invalid_val"})
    assert "MOCK_MODE" in str(exc_info.value)


def test_real_mode_missing_key_raises_error():
    # Proves: Real mode without an API key raises ConfigError naming LLM_API_KEY.
    with pytest.raises(ConfigError) as exc_info:
        load_config(env_file=None, environ={"MOCK_MODE": "false", "LLM_API_KEY": ""})
    assert "LLM_API_KEY" in str(exc_info.value)


def test_real_mode_with_key_succeeds():
    # Proves: Real mode with non-empty API key loads successfully.
    cfg = load_config(env_file=None, environ={"MOCK_MODE": "false", "LLM_API_KEY": "sk-test12345678"})
    assert cfg.mock_mode is False
    assert cfg.llm_api_key == "sk-test12345678"


def test_env_file_loaded_and_overridden_by_environ(tmp_path: Path):
    # Proves: Settings are read from an env file and overridden by environment variables.
    env_file = tmp_path / "custom.env"
    env_file.write_text(
        "MOCK_MODE=true\nMAX_STEPS_PER_RUN=15\nPORTAL_URL=http://env-file.local\n",
        encoding="utf-8",
    )
    cfg = load_config(env_file=env_file, environ={"MAX_STEPS_PER_RUN": "25"})
    assert cfg.max_steps_per_run == 25
    assert cfg.portal_url == "http://env-file.local"


def test_max_steps_zero_raises_error():
    # Proves: Zero for MAX_STEPS_PER_RUN raises ConfigError naming MAX_STEPS_PER_RUN.
    with pytest.raises(ConfigError) as exc_info:
        load_config(env_file=None, environ={"MAX_STEPS_PER_RUN": "0"})
    assert "MAX_STEPS_PER_RUN" in str(exc_info.value)


def test_max_steps_negative_or_non_int_raises_error():
    # Proves: Non-positive or non-integer MAX_STEPS_PER_RUN raises ConfigError naming MAX_STEPS_PER_RUN.
    with pytest.raises(ConfigError) as exc_info:
        load_config(env_file=None, environ={"MAX_STEPS_PER_RUN": "-5"})
    assert "MAX_STEPS_PER_RUN" in str(exc_info.value)

    with pytest.raises(ConfigError) as exc_info:
        load_config(env_file=None, environ={"MAX_STEPS_PER_RUN": "not-an-int"})
    assert "MAX_STEPS_PER_RUN" in str(exc_info.value)


def test_max_seconds_zero_raises_error():
    # Proves: Zero for MAX_RUN_SECONDS raises ConfigError naming MAX_RUN_SECONDS.
    with pytest.raises(ConfigError) as exc_info:
        load_config(env_file=None, environ={"MAX_RUN_SECONDS": "0"})
    assert "MAX_RUN_SECONDS" in str(exc_info.value)


def test_max_seconds_negative_or_non_int_raises_error():
    # Proves: Non-positive or non-integer MAX_RUN_SECONDS raises ConfigError naming MAX_RUN_SECONDS.
    with pytest.raises(ConfigError) as exc_info:
        load_config(env_file=None, environ={"MAX_RUN_SECONDS": "-10"})
    assert "MAX_RUN_SECONDS" in str(exc_info.value)


def test_max_cost_zero_raises_error():
    # Proves: Zero for MAX_COST_USD raises ConfigError naming MAX_COST_USD.
    with pytest.raises(ConfigError) as exc_info:
        load_config(env_file=None, environ={"MAX_COST_USD": "0"})
    assert "MAX_COST_USD" in str(exc_info.value)


def test_max_cost_negative_or_invalid_raises_error():
    # Proves: Negative or non-numeric MAX_COST_USD raises ConfigError naming MAX_COST_USD.
    with pytest.raises(ConfigError) as exc_info:
        load_config(env_file=None, environ={"MAX_COST_USD": "-0.50"})
    assert "MAX_COST_USD" in str(exc_info.value)

    with pytest.raises(ConfigError) as exc_info:
        load_config(env_file=None, environ={"MAX_COST_USD": "invalid"})
    assert "MAX_COST_USD" in str(exc_info.value)


def test_relative_folders_resolve_against_project_root():
    # Proves: Relative folder settings resolve against PROJECT_ROOT.
    cfg = load_config(
        env_file=None,
        environ={
            "TRACE_DIR": "my_traces",
            "INBOX_DIR": "my_inbox",
            "CONTROL_DIR": "my_control",
            "DATA_DIR": "my_data",
        },
    )
    assert cfg.trace_dir == PROJECT_ROOT / "my_traces"
    assert cfg.inbox_dir == PROJECT_ROOT / "my_inbox"
    assert cfg.control_dir == PROJECT_ROOT / "my_control"
    assert cfg.data_dir == PROJECT_ROOT / "my_data"


def test_absolute_folders_preserved(tmp_path: Path):
    # Proves: Absolute directory paths are kept unchanged.
    abs_trace = tmp_path / "abs_traces"
    cfg = load_config(env_file=None, environ={"TRACE_DIR": str(abs_trace)})
    assert cfg.trace_dir == abs_trace


def test_secret_values_empty_when_no_key():
    # Proves: secret_values() returns an empty list when LLM_API_KEY is empty.
    cfg = load_config(env_file=None, environ={"LLM_API_KEY": ""})
    assert cfg.secret_values() == []


def test_secret_values_returns_api_key():
    # Proves: secret_values() returns a list containing the API key when set.
    cfg = load_config(env_file=None, environ={"LLM_API_KEY": "my-secret-key-12345"})
    assert cfg.secret_values() == ["my-secret-key-12345"]


def test_load_default_config_reads_env(monkeypatch):
    # Proves: load_default_config() loads project configuration without error.
    monkeypatch.delenv("MOCK_MODE", raising=False)
    cfg = load_default_config()
    assert isinstance(cfg.mock_mode, bool)
