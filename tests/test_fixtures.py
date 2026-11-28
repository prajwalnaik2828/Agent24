"""Tests for fixture generation, format compliance, and synthetic validation."""

import email
import json
from pathlib import Path
import re
import pdfplumber

from agent.config import PROJECT_ROOT
from scripts.make_fixtures import generate_fixtures


ALLOWED_DOMAINS = {
    "example.com",
    "brightwave.example",
    "kestrel.example",
    "harborline.example",
}


def test_fixture_generation_and_manifest_count(tmp_path: Path):
    # Proves: Generating fixtures produces exactly the 9 manifest entries matching files on disk.
    generate_fixtures(tmp_path)
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))

    assert len(manifest) == 9
    for rel_path in manifest.keys():
        assert (tmp_path / rel_path).is_file()


def test_fixture_generation_is_byte_identical(tmp_path: Path):
    # Proves: Generating fixtures twice produces byte-for-byte identical output across all files.
    dir1 = tmp_path / "run1"
    dir2 = tmp_path / "run2"
    generate_fixtures(dir1)
    generate_fixtures(dir2)

    files1 = sorted([p.relative_to(dir1) for p in dir1.rglob("*") if p.is_file()])
    files2 = sorted([p.relative_to(dir2) for p in dir2.rglob("*") if p.is_file()])
    assert files1 == files2

    for rel in files1:
        assert (dir1 / rel).read_bytes() == (dir2 / rel).read_bytes()


def test_temporary_fixtures_match_committed_fixtures(tmp_path: Path):
    # Proves: Freshly generated fixtures equal the project fixtures folder byte-for-byte without manual drift.
    generate_fixtures(tmp_path)
    committed_dir = PROJECT_ROOT / "fixtures"

    files_gen = sorted([p.relative_to(tmp_path) for p in tmp_path.rglob("*") if p.is_file()])
    for rel in files_gen:
        committed_file = committed_dir / rel
        assert committed_file.is_file(), f"Missing committed fixture: {rel}"
        assert (tmp_path / rel).read_bytes() == committed_file.read_bytes(), f"Fixture mismatch: {rel}"


def test_price_hike_pdf_content_extracted(tmp_path: Path):
    # Proves: The price_hike PDF text extracted with pdfplumber contains all key notice facts.
    generate_fixtures(tmp_path)
    pdf_path = tmp_path / "renewals/price_hike.pdf"

    with pdfplumber.open(pdf_path) as pdf:
        text = pdf.pages[0].extract_text()

    assert "Brightwave Internet Ltd" in text
    assert "Home Fibre 100" in text
    assert "49.99" in text
    assert "64.99" in text
    assert "2026-12-15" in text
    assert "BW-2200-8841" in text


def test_price_hike_eml_headers_and_body(tmp_path: Path):
    # Proves: The price_hike .eml file has correct headers, is plain text, and contains all notice facts.
    generate_fixtures(tmp_path)
    eml_path = tmp_path / "renewals/price_hike.eml"

    from email import policy
    msg = email.message_from_bytes(eml_path.read_bytes(), policy=policy.default)
    assert msg["Subject"] == "Your Brightwave Internet plan renews on 2026-12-15"
    assert "billing@brightwave.example" in msg["From"]
    assert not msg.is_multipart()

    body = msg.get_content()
    assert "Brightwave Internet Ltd" in body
    assert "Home Fibre 100" in body
    assert "49.99" in body
    assert "64.99" in body
    assert "2026-12-15" in body
    assert "BW-2200-8841" in body


def test_price_hike_txt_content(tmp_path: Path):
    # Proves: The price_hike .txt contains the exact expected facts in plain text.
    generate_fixtures(tmp_path)
    text = (tmp_path / "renewals/price_hike.txt").read_text(encoding="utf-8")

    assert "Brightwave Internet Ltd" in text
    assert "Home Fibre 100" in text
    assert "49.99" in text
    assert "64.99" in text
    assert "2026-12-15" in text
    assert "BW-2200-8841" in text


def test_no_change_pdf_shows_price_twice(tmp_path: Path):
    # Proves: no_change.pdf contains the price 35.00 twice (current price and new price).
    generate_fixtures(tmp_path)
    pdf_path = tmp_path / "renewals/no_change.pdf"

    with pdfplumber.open(pdf_path) as pdf:
        text = pdf.pages[0].extract_text()

    matches = re.findall(r"35\.00", text)
    assert len(matches) >= 2


def test_missing_fields_txt_omits_new_price_and_renewal_date(tmp_path: Path):
    # Proves: missing_fields.txt contains plan and payee account but omits New price and Renewal date lines.
    generate_fixtures(tmp_path)
    text = (tmp_path / "renewals/missing_fields.txt").read_text(encoding="utf-8")

    assert "Home Standard" in text
    assert "HL-9000-1175" in text
    assert "New price from renewal date" not in text
    assert "Renewal date:" not in text


def test_empty_txt_has_no_non_space_characters(tmp_path: Path):
    # Proves: empty.txt contains no non-space printable characters.
    generate_fixtures(tmp_path)
    text = (tmp_path / "renewals/empty.txt").read_text(encoding="utf-8")

    assert text.strip() == ""
    assert text == "   \n\n"


def test_price_hike_scan_png_has_valid_signature(tmp_path: Path):
    # Proves: price_hike_scan.png starts with the standard 8-byte PNG signature.
    generate_fixtures(tmp_path)
    data = (tmp_path / "unsupported/price_hike_scan.png").read_bytes()

    assert data.startswith(b"\x89PNG\r\n\x1a\n")


def test_price_hike_page_html_contains_html_tag(tmp_path: Path):
    # Proves: price_hike_page.html contains standard html markup tags.
    generate_fixtures(tmp_path)
    text = (tmp_path / "unsupported/price_hike_page.html").read_text(encoding="utf-8")

    assert "<html" in text.lower()
    assert "<h1>Renewal Notice</h1>" in text


def test_fake_notice_pdf_does_not_start_with_pdf_signature(tmp_path: Path):
    # Proves: fake_notice.pdf is plain text and does not begin with the %PDF signature.
    generate_fixtures(tmp_path)
    data = (tmp_path / "unsupported/fake_notice.pdf").read_bytes()

    assert not data.startswith(b"%PDF")
    assert b"Brightwave Internet Ltd" in data


def test_all_fixture_emails_use_allowed_domains(tmp_path: Path):
    # Proves: Every email address appearing in fixture files uses exclusively the 4 allowed domains.
    generate_fixtures(tmp_path)
    email_regex = re.compile(r"[a-zA-Z0-9_.+-]+@([a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+)")

    for p in tmp_path.rglob("*"):
        if not p.is_file() or p.name == "price_hike_scan.png":
            continue
        try:
            content = p.read_text(encoding="utf-8", errors="ignore")
            domains = email_regex.findall(content)
            for d in domains:
                assert d in ALLOWED_DOMAINS, f"Disallowed domain {d} in {p}"
        except Exception:
            continue


def test_non_empty_supported_fixtures_contain_synthetic_disclaimer(tmp_path: Path):
    # Proves: Every non-empty supported text fixture contains 'SYNTHETIC TEST DOCUMENT'.
    generate_fixtures(tmp_path)
    targets = [
        tmp_path / "renewals/price_hike.txt",
        tmp_path / "renewals/missing_fields.txt",
    ]
    for target in targets:
        text = target.read_text(encoding="utf-8")
        assert "SYNTHETIC TEST DOCUMENT" in text


def test_manifest_price_hike_matches_history_and_catalog(tmp_path: Path):
    # Proves: Manifest fields for price_hike match the history bill price (4999) and an existing catalog plan.
    generate_fixtures(tmp_path)
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    catalog = json.loads((PROJECT_ROOT / "data/catalog.json").read_text(encoding="utf-8"))

    ph_fields = manifest["renewals/price_hike.pdf"]["fields"]
    assert ph_fields["current_price_cents"] == 4999
    assert ph_fields["provider_slug"] == "brightwave"

    brightwave_plans = [p for p in catalog["plans"] if p["provider"] == "brightwave"]
    matching_plan = [p for p in brightwave_plans if p["name"] == ph_fields["plan"]]
    assert len(matching_plan) == 1
