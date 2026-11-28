"""Tests for Phase 3 browser configuration rules."""

import pytest

from agent.config import ConfigError, load_config


def test_browser_headless_default():
    # Proves: BROWSER_HEADLESS defaults to True when not provided
    cfg = load_config(environ={})
    assert cfg.browser_headless is True


def test_browser_headless_spellings():
    # Proves: BROWSER_HEADLESS accepts standard truthy and falsy values
    for val in ("1", "true", "True", "YES", "on"):
        cfg = load_config(environ={"BROWSER_HEADLESS": val})
        assert cfg.browser_headless is True

    for val in ("0", "false", "False", "NO", "off"):
        cfg = load_config(environ={"BROWSER_HEADLESS": val})
        assert cfg.browser_headless is False


def test_browser_headless_invalid_value_error():
    # Proves: invalid BROWSER_HEADLESS value raises ConfigError mentioning BROWSER_HEADLESS
    with pytest.raises(ConfigError) as exc:
        load_config(environ={"BROWSER_HEADLESS": "maybe"})
    assert "BROWSER_HEADLESS" in str(exc.value)


def test_portal_url_valid_formats():
    # Proves: PORTAL_URL accepts 127.0.0.1 and localhost with valid ports and strips trailing slash
    cfg1 = load_config(environ={"PORTAL_URL": "http://127.0.0.1:5055"})
    assert cfg1.portal_url == "http://127.0.0.1:5055"

    cfg2 = load_config(environ={"PORTAL_URL": "http://localhost:8080/"})
    assert cfg2.portal_url == "http://localhost:8080"


def test_portal_url_invalid_formats_exact_message():
    # Proves: invalid PORTAL_URL values raise ConfigError with exact expected message
    expected_msg = "PORTAL_URL must be an http address on 127.0.0.1 or localhost, with a port"

    invalid_urls = [
        "http://example.com:5055",
        "https://127.0.0.1:5055",
        "http://127.0.0.1",
        "http://127.0.0.1:5055/path",
        "http://127.0.0.1:99999",
        "http://127.0.0.1:0",
    ]
    for bad_url in invalid_urls:
        with pytest.raises(ConfigError, match=f"^{expected_msg}$"):
            load_config(environ={"PORTAL_URL": bad_url})
