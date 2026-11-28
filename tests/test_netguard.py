"""Tests for netguard origin checking and URL allowlisting."""

import pytest

from agent.netguard import allowed_origin, is_allowed_url

TEST_ORIGIN = ("http", "127.0.0.1", 5055)


def test_allowed_urls_reference_examples():
    # Proves: all reference allowed URLs for 127.0.0.1:5055 pass validation
    allowed = [
        "http://127.0.0.1:5055/",
        "http://127.0.0.1:5055",
        "http://127.0.0.1:5055/provider/brightwave/switch?plan=bw-fibre-100-value",
        "HTTP://127.0.0.1:5055/x",
    ]
    for url in allowed:
        assert is_allowed_url(url, TEST_ORIGIN) is True, f"Failed for {url}"


def test_denied_urls_reference_examples():
    # Proves: all reference forbidden and malformed URLs are rejected
    denied = [
        "http://127.0.0.1:5056/",
        "https://127.0.0.1:5055/",
        "http://localhost:5055/",
        "http://127.0.0.1.evil.example:5055/",
        "http://user:pw@127.0.0.1:5055/",
        "http://127.0.0.1:5055@evil.example/",
        "http://evil.example/",
        "http://127.0.0.1/",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "data:text/html,hi",
        "//evil.example/",
        "http://127.0.0.1:5055/\n",
        " http://127.0.0.1:5055/",
        "http://127.0.0.1:99999/",
        "",
    ]
    for url in denied:
        assert is_allowed_url(url, TEST_ORIGIN) is False, f"Should be denied: {url}"


def test_non_text_input_rejected():
    # Proves: non-string inputs are cleanly rejected without raising exceptions
    assert is_allowed_url(None, TEST_ORIGIN) is False
    assert is_allowed_url(12345, TEST_ORIGIN) is False
    assert is_allowed_url(["http://127.0.0.1:5055/"], TEST_ORIGIN) is False


def test_allowed_origin_parsing():
    # Proves: allowed_origin extracts scheme, lowercased host, and port correctly
    assert allowed_origin("http://127.0.0.1:5055") == ("http", "127.0.0.1", 5055)
    assert allowed_origin("http://127.0.0.1:5055/") == ("http", "127.0.0.1", 5055)
    assert allowed_origin("http://localhost:8080/") == ("http", "localhost", 8080)
    assert allowed_origin("HTTP://LOCALHOST:8080") == ("http", "localhost", 8080)


def test_allowed_origin_default_port_80():
    # Proves: allowed_origin defaults missing port to 80
    assert allowed_origin("http://127.0.0.1") == ("http", "127.0.0.1", 80)
    assert allowed_origin("http://localhost") == ("http", "localhost", 80)
