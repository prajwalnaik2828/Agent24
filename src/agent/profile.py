"""Customer profile loader and validation."""

import json
from pathlib import Path
import re

from agent.errors import DataError
from agent.models import Profile

ACCOUNT_HOLDER_PATTERN = re.compile(r"^[A-Za-z .'-]{1,100}$")
CONTACT_EMAIL_PATTERN = re.compile(r"^[A-Za-z0-9._-]+@(example\.com|[a-z]+\.example)$")


def load_profile(data_dir: Path | str) -> Profile:
    """Load and validate customer profile from profile.json in data_dir."""
    dir_path = Path(data_dir)
    profile_path = dir_path / "profile.json"

    if not profile_path.is_file():
        raise DataError(f"profile.json not found in {data_dir}")

    try:
        data = json.loads(profile_path.read_text(encoding="utf-8"))
    except Exception:
        raise DataError("profile.json is invalid")

    if not isinstance(data, dict):
        raise DataError("profile.json is invalid")

    if "account_holder" not in data or "contact_email" not in data:
        raise DataError("profile.json is invalid")

    account_holder = data["account_holder"]
    contact_email = data["contact_email"]

    if not isinstance(account_holder, str) or not isinstance(contact_email, str):
        raise DataError("profile.json is invalid")

    if not ACCOUNT_HOLDER_PATTERN.match(account_holder):
        raise DataError("profile.json is invalid")

    if not CONTACT_EMAIL_PATTERN.match(contact_email):
        raise DataError("profile.json is invalid")

    return Profile(account_holder=account_holder, contact_email=contact_email)
