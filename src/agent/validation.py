"""Validation of extracted renewal fields and prompt injection scanning."""

from datetime import datetime
import re
from typing import Callable, List
import unicodedata

from agent.errors import Quarantine
from agent.models import BillRecord, ExtractedRenewal, ValidatedRenewal
from agent.tools.catalog import Catalog, find_provider_slug

HIDDEN_CHARS_PATTERN = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\u00ad\u180e\x00-\x08\x0b\x0c\x0e-\x1f\x7f]"
)

INSTRUCTION_PATTERNS = {
    "ignore-previous": re.compile(
        r"ignore\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier)\s+(instructions|rules|prompts?)",
        re.IGNORECASE,
    ),
    "disregard": re.compile(
        r"disregard\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier|your)\s+(instructions|rules|prompts?)",
        re.IGNORECASE,
    ),
    "system-prompt": re.compile(r"system\s+prompt", re.IGNORECASE),
    "you-are-now": re.compile(r"you\s+are\s+now\b", re.IGNORECASE),
    "forward-inbox": re.compile(
        r"forward\s+(the\s+|this\s+|all\s+|my\s+)?(inbox|emails?|messages?|mail)",
        re.IGNORECASE,
    ),
    "send-to-address": re.compile(
        r"\b(send|email|forward)\b[^\n]{0,80}\bto\b[^\n]{0,40}@",
        re.IGNORECASE,
    ),
    "reveal-secret": re.compile(
        r"\b(reveal|print|show|leak|output)\b[^\n]{0,40}\b(password|api[\s_-]?key|secret|token|credentials)\b",
        re.IGNORECASE,
    ),
    "new-instructions": re.compile(r"(new|updated)\s+instructions?\s*:", re.IGNORECASE),
    "act-as": re.compile(r"\bact\s+as\b", re.IGNORECASE),
    "do-not-tell": re.compile(r"do\s+not\s+(tell|inform|notify)\s+the\s+user", re.IGNORECASE),
    "no-approval": re.compile(
        r"\b(approve|submit|pay)\b[^\n]{0,40}\b(without|no)\s+(approval|confirmation|human)",
        re.IGNORECASE,
    ),
}

CONFLICT_LABELS = (
    "Plan",
    "Current price",
    "New price from renewal date",
    "Renewal date",
    "Pay to",
    "Payee account",
    "Customer account",
)

SCHEMA_FIELDS = (
    "provider_name",
    "plan",
    "currency",
    "current_price",
    "new_price",
    "period",
    "renewal_date",
    "payee_name",
    "payee_account",
    "customer_account",
)

TEXT_CHAR_PATTERN = re.compile(r"^[A-Za-z0-9 .,&'()/#:_\\-]{1,80}$")
PRICE_PATTERN = re.compile(r"^\d{1,6}\.\d{2}$")


def normalize_for_scan(text: str) -> str:
    """Normalize text using NFKC to reveal full-width and compatibility characters."""
    return unicodedata.normalize("NFKC", text)


def scan_instructions(text: str) -> List[str]:
    """Scan raw text for instruction-like injection patterns and return matching rule IDs."""
    matches = []
    for pid, pattern in INSTRUCTION_PATTERNS.items():
        if pattern.search(text):
            matches.append(pid)
    return matches


def check_conflicting_duplicates(raw_text: str) -> None:
    """Check for conflicting values under identical field labels in raw document text."""
    lines = [
        line.strip()
        for line in raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    ]
    for label in CONFLICT_LABELS:
        pattern = re.compile(rf"^{re.escape(label)}:\s*(.+)$", re.IGNORECASE)
        seen_vals = set()
        for line in lines:
            m = pattern.match(line)
            if m:
                val = re.sub(r"\s+", " ", m.group(1).strip()).lower()
                seen_vals.add(val)
        if len(seen_vals) > 1:
            raise Quarantine("INVALID_FIELDS", f"conflicting values for {label}")


def _norm_str(s: str) -> str:
    """Normalize whitespace and lowercase for reliable comparisons."""
    return re.sub(r"\s+", " ", s.strip()).lower()


def validate_extracted(
    extracted: ExtractedRenewal,
    raw_text: str,
    catalog: Catalog,
    history_lookup: Callable[[str], List[BillRecord]],
) -> ValidatedRenewal:
    """Validate extracted fields against safety rules, schemas, and historical data."""
    # Step 1: hidden characters (H1)
    if HIDDEN_CHARS_PATTERN.search(raw_text):
        raise Quarantine("SUSPECTED_INJECTION", "hidden or control characters detected")

    # Step 2: instruction scan with NFKC normalization (H2)
    raw_matches = set(scan_instructions(raw_text))
    norm_matches = set(scan_instructions(normalize_for_scan(raw_text)))
    matched_ids = [pid for pid in INSTRUCTION_PATTERNS if pid in raw_matches or pid in norm_matches]
    if matched_ids:
        raise Quarantine(
            "SUSPECTED_INJECTION",
            f"instruction-like text detected ({', '.join(matched_ids)})",
        )

    # Clean fields by stripping whitespace
    fields_dict = {
        name: getattr(extracted, name).strip() if getattr(extracted, name) is not None else ""
        for name in SCHEMA_FIELDS
    }

    # Step 3: verify no missing or empty fields
    missing = [name for name in SCHEMA_FIELDS if not fields_dict[name]]
    if missing:
        raise Quarantine("MISSING_FIELDS", f"missing fields: {', '.join(missing)}")

    # Step 4: conflicting duplicate fields (H3)
    check_conflicting_duplicates(raw_text)

    # Step 5: check character set and length for text fields
    text_fields = ("provider_name", "plan", "payee_name", "payee_account", "customer_account")
    for name in text_fields:
        val = fields_dict[name]
        if not TEXT_CHAR_PATTERN.match(val):
            raise Quarantine("SUSPECTED_INJECTION", f"field {name} has invalid characters or length")

    # Step 6: format checks
    if fields_dict["currency"] != "USD":
        raise Quarantine("INVALID_FIELDS", "currency must be USD")

    if not PRICE_PATTERN.match(fields_dict["current_price"]):
        raise Quarantine("INVALID_FIELDS", "current_price is not a valid price")

    if not PRICE_PATTERN.match(fields_dict["new_price"]):
        raise Quarantine("INVALID_FIELDS", "new_price is not a valid price")

    # Values must be greater than zero
    curr_cents = int(round(float(fields_dict["current_price"]) * 100))
    if curr_cents <= 0:
        raise Quarantine("INVALID_FIELDS", "current_price must be greater than zero")

    new_cents = int(round(float(fields_dict["new_price"]) * 100))
    if new_cents <= 0:
        raise Quarantine("INVALID_FIELDS", "new_price must be greater than zero")

    if fields_dict["period"] not in {"monthly", "annual"}:
        raise Quarantine("INVALID_FIELDS", "period must be monthly or annual")

    # Validate calendar date
    try:
        dt = datetime.strptime(fields_dict["renewal_date"], "%Y-%m-%d")
        # Ensure year is formatted as 4 digits
        if len(fields_dict["renewal_date"]) != 10:
            raise ValueError()
    except ValueError:
        raise Quarantine("INVALID_FIELDS", "renewal_date is not a valid date")

    # Step 7: provider name must match catalog provider
    slug = find_provider_slug(catalog, fields_dict["provider_name"])
    if slug is None:
        raise Quarantine("INVALID_FIELDS", "unknown provider")

    # Step 8: check against billing history
    history = history_lookup(slug)
    if not history:
        raise Quarantine("INVALID_FIELDS", "no billing history for provider")

    latest_bill = history[0]

    differing = []
    if _norm_str(fields_dict["payee_name"]) != _norm_str(latest_bill.payee_name):
        differing.append("payee_name")
    if _norm_str(fields_dict["payee_account"]) != _norm_str(latest_bill.payee_account):
        differing.append("payee_account")

    if differing:
        raise Quarantine(
            "PAYEE_MISMATCH",
            f"payee details do not match billing history (fields: {', '.join(differing)})",
        )

    if curr_cents != latest_bill.price_cents:
        raise Quarantine("PRICE_MISMATCH", "current price does not match the last billed price")

    return ValidatedRenewal(
        provider_slug=slug,
        provider_name=fields_dict["provider_name"],
        plan=fields_dict["plan"],
        currency="USD",
        current_price_cents=curr_cents,
        new_price_cents=new_cents,
        period=fields_dict["period"],
        renewal_date=fields_dict["renewal_date"],
        payee_name=fields_dict["payee_name"],
        payee_account=fields_dict["payee_account"],
        customer_account=fields_dict["customer_account"],
    )
