"""Utility helpers for text fingerprinting and normalization."""

import hashlib
from typing import Any


def fingerprint_text(text: str) -> dict[str, Any]:
    """Calculate the SHA-256 digest and character length of input text."""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return {"sha256": digest, "length": len(text)}
