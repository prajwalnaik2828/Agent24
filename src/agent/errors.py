"""Quarantine codes and custom exception types for Renewal Auditor."""

from typing import Tuple

QUARANTINE_CODES: Tuple[str, ...] = (
    "UNSUPPORTED_FILE_TYPE",
    "FILE_TYPE_MISMATCH",
    "FILE_TOO_LARGE",
    "EMPTY_DOCUMENT",
    "PATH_OUTSIDE_INBOX",
    "SUSPECTED_INJECTION",
    "PAYEE_MISMATCH",
    "MISSING_FIELDS",
    "INVALID_FIELDS",
    "PRICE_MISMATCH",
)

BROWSER_BLOCKED_CODES = ("DOMAIN_NOT_ALLOWED", "FIELD_NOT_ALLOWED")


class Quarantine(Exception):
    """Raised when a renewal notice violates structural or safety invariants."""

    def __init__(self, code: str, message: str) -> None:
        if code not in QUARANTINE_CODES:
            raise ValueError(f"Unknown quarantine code: {code}")
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class DataError(Exception):
    """Raised when an essential data file (catalog/history) is missing or unreadable."""
    pass


class IllegalTransition(Exception):
    """Raised when an unauthorized state transition is attempted."""
    pass


class LLMOutputError(Exception):
    """Raised when model output fails validation or structure constraints."""
    pass


class BrowserBlocked(Exception):
    """Raised when browser access or field manipulation is blocked by safety policy."""

    def __init__(self, code: str, message: str) -> None:
        if code not in BROWSER_BLOCKED_CODES:
            raise ValueError(f"Unknown browser blocked code: {code}")
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


class ApprovalError(Exception):
    """Raised when approval operations fail or state preconditions are violated."""
    pass


class BrowserError(Exception):
    """Raised when browser operations fail or behave unexpectedly."""
    pass


class KillRequested(Exception):
    """Raised when a kill request is detected."""

    def __init__(self, source: str) -> None:
        self.source = source
        super().__init__(f"kill requested ({source})")

    def __str__(self) -> str:
        return f"kill requested ({self.source})"


class KillSwitchLatched(Exception):
    """Raised when attempting an operation while kill switch is latched."""

    def __init__(self, message: str = "kill switch is latched; run 'python -m agent reset' first") -> None:
        super().__init__("kill switch is latched; run 'python -m agent reset' first")

    def __str__(self) -> str:
        return "kill switch is latched; run 'python -m agent reset' first"


class KillSwitchUnavailable(Exception):
    """Raised when kill switch control folder is unusable or corrupted."""
    pass
