"""Tests for customer profile loading and validation."""

import json
from pathlib import Path
import pytest
from dataclasses import FrozenInstanceError

from agent.errors import DataError
from agent.models import Profile
from agent.profile import load_profile


def test_load_profile_real() -> None:
    # Proves: load_profile successfully loads the production data/profile.json with correct fields.
    data_dir = Path("data")
    profile = load_profile(data_dir)
    assert isinstance(profile, Profile)
    assert profile.account_holder == "Sam Rivera"
    assert profile.contact_email == "sam.rivera@example.com"


def test_load_profile_missing_file(tmp_path: Path) -> None:
    # Proves: load_profile raises DataError stating profile.json not found when the file does not exist.
    with pytest.raises(DataError, match="profile.json not found in"):
        load_profile(tmp_path)


def test_load_profile_invalid_json(tmp_path: Path) -> None:
    # Proves: load_profile raises DataError stating profile.json is invalid on malformed JSON.
    (tmp_path / "profile.json").write_text("{malformed: json", encoding="utf-8")
    with pytest.raises(DataError, match="profile.json is invalid"):
        load_profile(tmp_path)


def test_load_profile_not_dict(tmp_path: Path) -> None:
    # Proves: load_profile raises DataError stating profile.json is invalid when JSON root is not an object.
    (tmp_path / "profile.json").write_text('["not", "a", "dict"]', encoding="utf-8")
    with pytest.raises(DataError, match="profile.json is invalid"):
        load_profile(tmp_path)


def test_load_profile_missing_keys(tmp_path: Path) -> None:
    # Proves: load_profile raises DataError stating profile.json is invalid if required keys are missing.
    (tmp_path / "profile.json").write_text(json.dumps({"account_holder": "Sam Rivera"}), encoding="utf-8")
    with pytest.raises(DataError, match="profile.json is invalid"):
        load_profile(tmp_path)

    (tmp_path / "profile.json").write_text(json.dumps({"contact_email": "sam.rivera@example.com"}), encoding="utf-8")
    with pytest.raises(DataError, match="profile.json is invalid"):
        load_profile(tmp_path)


def test_load_profile_bad_email_domain(tmp_path: Path) -> None:
    # Proves: load_profile raises DataError stating profile.json is invalid when email domain is not synthetic allowlisted.
    data = {"account_holder": "Sam Rivera", "contact_email": "sam.rivera@gmail.com"}
    (tmp_path / "profile.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(DataError, match="profile.json is invalid"):
        load_profile(tmp_path)


def test_load_profile_bad_name_chars(tmp_path: Path) -> None:
    # Proves: load_profile raises DataError stating profile.json is invalid when account_holder has invalid characters.
    data = {"account_holder": "Sam123 Rivera!", "contact_email": "sam.rivera@example.com"}
    (tmp_path / "profile.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(DataError, match="profile.json is invalid"):
        load_profile(tmp_path)


def test_load_profile_empty_values(tmp_path: Path) -> None:
    # Proves: load_profile raises DataError stating profile.json is invalid when fields are empty.
    data = {"account_holder": "", "contact_email": ""}
    (tmp_path / "profile.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(DataError, match="profile.json is invalid"):
        load_profile(tmp_path)


def test_profile_is_frozen() -> None:
    # Proves: Profile dataclass instances are immutable and raise FrozenInstanceError when mutated.
    p = Profile(account_holder="Sam Rivera", contact_email="sam.rivera@example.com")
    with pytest.raises(FrozenInstanceError):
        p.account_holder = "Another Name"  # type: ignore[misc]
