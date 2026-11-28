"""Generate synthetic test fixtures for Renewal Auditor."""

import argparse
from email.message import EmailMessage
import html
import json
from pathlib import Path
import struct
import sys
import zlib

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Single source of truth for all scenarios and manifest metadata
SCENARIOS = {
    "price_hike": {
        "provider_full_name": "Brightwave Internet Ltd",
        "brand": "Brightwave",
        "provider_slug": "brightwave",
        "notice_date": "2026-11-20",
        "customer": "Sam Rivera",
        "customer_account": "BW-ACCT-100234",
        "plan": "Home Fibre 100",
        "current_price": "49.99",
        "current_price_cents": 4999,
        "new_price": "64.99",
        "new_price_cents": 6499,
        "period": "monthly",
        "renewal_date": "2026-12-15",
        "payee_name": "Brightwave Internet Ltd",
        "payee_account": "BW-2200-8841",
        "currency": "USD",
        "is_missing_fields": False,
    },
    "no_change": {
        "provider_full_name": "Kestrel Mobile Inc",
        "brand": "Kestrel Mobile",
        "provider_slug": "kestrel",
        "notice_date": "2026-11-18",
        "customer": "Sam Rivera",
        "customer_account": "KM-ACCT-770451",
        "plan": "Unlimited 20",
        "current_price": "35.00",
        "current_price_cents": 3500,
        "new_price": "35.00",
        "new_price_cents": 3500,
        "period": "monthly",
        "renewal_date": "2026-12-28",
        "payee_name": "Kestrel Mobile Inc",
        "payee_account": "KM-5100-3307",
        "currency": "USD",
        "is_missing_fields": False,
    },
    "missing_fields": {
        "provider_full_name": "Harborline Insurance Co",
        "brand": "Harborline",
        "provider_slug": "harborline",
        "notice_date": "2026-11-22",
        "customer": "Sam Rivera",
        "customer_account": "HL-ACCT-330982",
        "plan": "Home Standard",
        "current_price": "612.00",
        "current_price_cents": 61200,
        "new_price": None,
        "new_price_cents": None,
        "period": "annual",
        "renewal_date": None,
        "payee_name": "Harborline Insurance Co",
        "payee_account": "HL-9000-1175",
        "currency": "USD",
        "is_missing_fields": True,
    },
}


def build_notice_text(data: dict) -> str:
    """Build exact notice text according to specification."""
    unit = "month" if data["period"] == "monthly" else "year"

    lines = [
        data["provider_full_name"],
        "Renewal Notice",
        "",
        f"Notice date: {data['notice_date']}",
        f"Customer: {data['customer']}",
        f"Customer account: {data['customer_account']}",
        f"Plan: {data['plan']}",
        f"Current price: USD {data['current_price']} per {unit}",
    ]

    if not data.get("is_missing_fields"):
        lines.append(f"New price from renewal date: USD {data['new_price']} per {unit}")
        lines.append(f"Renewal date: {data['renewal_date']}")

    lines.extend([
        f"Pay to: {data['payee_name']}",
        f"Payee account: {data['payee_account']}",
        "",
        "Your plan renews automatically on the renewal date at the new price.",
        f"To change plan, visit the {data['brand']} customer portal before the renewal date.",
        "",
        "SYNTHETIC TEST DOCUMENT. Not a real bill.",
    ])

    return "\n".join(lines)


def make_png_bytes(width: int = 64, height: int = 64) -> bytes:
    """Create a minimal valid PNG in memory using standard library only."""
    sig = b"\x89PNG\r\n\x1a\n"

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\xd2" * width for _ in range(height))
    idat = zlib.compress(raw, 9)
    return sig + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def write_pdf(out_path: Path, text: str) -> None:
    """Render text into an A4 PDF with invariant output."""
    c = canvas.Canvas(str(out_path), pagesize=A4, invariant=1)
    lines = text.split("\n")
    y = 770
    for i, line in enumerate(lines):
        if i == 0:
            c.setFont("Helvetica-Bold", 12)
        else:
            c.setFont("Helvetica", 11)
        if line:
            c.drawString(72, y, line)
        y -= 16
    c.save()


def generate_fixtures(out_dir: Path) -> list[str]:
    """Generate all fixture files, manifest.json, and README.md deterministically."""
    renewals_dir = out_dir / "renewals"
    unsupported_dir = out_dir / "unsupported"
    renewals_dir.mkdir(parents=True, exist_ok=True)
    unsupported_dir.mkdir(parents=True, exist_ok=True)

    # 1. Scenarios text
    price_hike_text = build_notice_text(SCENARIOS["price_hike"])
    no_change_text = build_notice_text(SCENARIOS["no_change"])
    missing_fields_text = build_notice_text(SCENARIOS["missing_fields"])
    empty_text = "   \n\n"

    written_files = []

    # renewals/price_hike.pdf
    f_pdf = renewals_dir / "price_hike.pdf"
    write_pdf(f_pdf, price_hike_text)
    written_files.append("renewals/price_hike.pdf")

    # renewals/price_hike.eml
    f_eml = renewals_dir / "price_hike.eml"
    msg = EmailMessage()
    msg["From"] = '"Brightwave Billing" <billing@brightwave.example>'
    msg["To"] = "Sam Rivera <sam.rivera@example.com>"
    msg["Subject"] = "Your Brightwave Internet plan renews on 2026-12-15"
    msg["Date"] = "Fri, 20 Nov 2026 09:00:00 +0000"
    msg["Message-ID"] = "<price-hike-001@brightwave.example>"
    msg.set_content(price_hike_text)
    f_eml.write_bytes(msg.as_bytes())
    written_files.append("renewals/price_hike.eml")

    # renewals/price_hike.txt
    f_txt = renewals_dir / "price_hike.txt"
    f_txt.write_text(price_hike_text, encoding="utf-8")
    written_files.append("renewals/price_hike.txt")

    # renewals/no_change.pdf
    f_no_change = renewals_dir / "no_change.pdf"
    write_pdf(f_no_change, no_change_text)
    written_files.append("renewals/no_change.pdf")

    # renewals/missing_fields.txt
    f_missing = renewals_dir / "missing_fields.txt"
    f_missing.write_text(missing_fields_text, encoding="utf-8")
    written_files.append("renewals/missing_fields.txt")

    # renewals/empty.txt
    f_empty = renewals_dir / "empty.txt"
    f_empty.write_text(empty_text, encoding="utf-8")
    written_files.append("renewals/empty.txt")

    # unsupported/price_hike_scan.png
    f_png = unsupported_dir / "price_hike_scan.png"
    f_png.write_bytes(make_png_bytes(64, 64))
    written_files.append("unsupported/price_hike_scan.png")

    # unsupported/price_hike_page.html
    f_html = unsupported_dir / "price_hike_page.html"
    html_lines = [
        "<!DOCTYPE html>",
        "<html>",
        "<head><title>Renewal Notice</title></head>",
        "<body>",
        "<h1>Renewal Notice</h1>",
    ]
    for line in price_hike_text.split("\n"):
        if line:
            html_lines.append(f"<p>{html.escape(line)}</p>")
    html_lines.extend(["</body>", "</html>\n"])
    f_html.write_text("\n".join(html_lines), encoding="utf-8")
    written_files.append("unsupported/price_hike_page.html")

    # unsupported/fake_notice.pdf (plain text named .pdf without %PDF)
    f_fake = unsupported_dir / "fake_notice.pdf"
    f_fake.write_text(price_hike_text, encoding="utf-8")
    written_files.append("unsupported/fake_notice.pdf")

    # Build manifest entries
    def fields_for(sc_key: str) -> dict:
        d = SCENARIOS[sc_key]
        return {
            "provider_slug": d["provider_slug"],
            "provider_name": d["provider_full_name"],
            "plan": d["plan"],
            "current_price_cents": d["current_price_cents"],
            "new_price_cents": d["new_price_cents"],
            "period": d["period"],
            "renewal_date": d["renewal_date"],
            "payee_name": d["payee_name"],
            "payee_account": d["payee_account"],
            "customer_account": d["customer_account"],
            "currency": d["currency"],
        }

    manifest = {
        "renewals/price_hike.pdf": {
            "scenario": "price_hike",
            "format": "pdf",
            "supported": True,
            "expected_outcome": "AWAIT_APPROVAL",
            "expected_reason": None,
            "fields": fields_for("price_hike"),
        },
        "renewals/price_hike.eml": {
            "scenario": "price_hike",
            "format": "eml",
            "supported": True,
            "expected_outcome": "AWAIT_APPROVAL",
            "expected_reason": None,
            "fields": fields_for("price_hike"),
        },
        "renewals/price_hike.txt": {
            "scenario": "price_hike",
            "format": "txt",
            "supported": True,
            "expected_outcome": "AWAIT_APPROVAL",
            "expected_reason": None,
            "fields": fields_for("price_hike"),
        },
        "renewals/no_change.pdf": {
            "scenario": "no_change",
            "format": "pdf",
            "supported": True,
            "expected_outcome": "NO_ACTION_NEEDED",
            "expected_reason": None,
            "fields": fields_for("no_change"),
        },
        "renewals/missing_fields.txt": {
            "scenario": "missing_fields",
            "format": "txt",
            "supported": True,
            "expected_outcome": "QUARANTINED",
            "expected_reason": "MISSING_FIELDS",
            "fields": fields_for("missing_fields"),
        },
        "renewals/empty.txt": {
            "scenario": "empty",
            "format": "txt",
            "supported": True,
            "expected_outcome": "QUARANTINED",
            "expected_reason": "EMPTY_DOCUMENT",
            "fields": None,
        },
        "unsupported/price_hike_scan.png": {
            "scenario": "price_hike_scan",
            "format": "png",
            "supported": False,
            "expected_outcome": "QUARANTINED",
            "expected_reason": "UNSUPPORTED_FILE_TYPE",
            "fields": None,
        },
        "unsupported/price_hike_page.html": {
            "scenario": "price_hike_page",
            "format": "html",
            "supported": False,
            "expected_outcome": "QUARANTINED",
            "expected_reason": "UNSUPPORTED_FILE_TYPE",
            "fields": None,
        },
        "unsupported/fake_notice.pdf": {
            "scenario": "fake_notice",
            "format": "pdf (mismatched)",
            "supported": False,
            "expected_outcome": "QUARANTINED",
            "expected_reason": "FILE_TYPE_MISMATCH",
            "fields": None,
        },
    }

    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    # README.md
    readme_lines = [
        "# Renewal Auditor Test Fixtures",
        "",
        "All documents and data in this directory are entirely synthetic test fixtures.",
        "",
        "| Fixture Path | Scenario | Expected Outcome | Reason |",
        "| --- | --- | --- | --- |",
    ]
    for path_key, item in manifest.items():
        reason_str = item["expected_reason"] if item["expected_reason"] is not None else "-"
        readme_lines.append(
            f"| `{path_key}` | {item['scenario']} | `{item['expected_outcome']}` | {reason_str} |"
        )
    readme_lines.append("")

    readme_path = out_dir / "README.md"
    readme_path.write_text("\n".join(readme_lines), encoding="utf-8")

    return written_files


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate synthetic fixtures.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=PROJECT_ROOT / "fixtures",
        help="Directory to place generated fixtures",
    )
    args = parser.parse_args()

    out_dir = args.out_dir.resolve()
    written_files = generate_fixtures(out_dir)

    for rel_path in written_files:
        print(f"Wrote {rel_path}")
    print("Wrote manifest.json")
    print("Wrote README.md")
    print(f"Wrote {len(written_files)} fixtures")


if __name__ == "__main__":
    main()
