"""Tests for read_document tool, file type constraints, and safety gates."""

from email.message import EmailMessage
import io
from pathlib import Path
import pytest
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from agent.constants import MAX_FILE_BYTES, MAX_TEXT_CHARS
from agent.errors import DataError, Quarantine
from agent.llm import MockLLM
from agent.tools.documents import read_document
from agent.util import fingerprint_text


def test_price_hike_formats_consistent_extraction(tmp_path: Path):
    # Proves: price_hike across .pdf, .eml, and .txt are read and yield identical extracted fields.
    from scripts.make_fixtures import generate_fixtures
    generate_fixtures(tmp_path)
    inbox = tmp_path / "renewals"

    doc_pdf = read_document("price_hike.pdf", inbox)
    doc_eml = read_document("price_hike.eml", inbox)
    doc_txt = read_document("price_hike.txt", inbox)

    for doc in (doc_pdf, doc_eml, doc_txt):
        assert "49.99" in doc.text
        assert "64.99" in doc.text
        assert "BW-2200-8841" in doc.text

    mock = MockLLM()
    fields_pdf = mock.extract(doc_pdf.text)
    fields_eml = mock.extract(doc_eml.text)
    fields_txt = mock.extract(doc_txt.text)

    assert fields_pdf == fields_eml == fields_txt


def test_unsupported_extensions_quarantined_without_read(tmp_path: Path):
    # Proves: Unsupported extensions (.png, .html) raise UNSUPPORTED_FILE_TYPE without reading file contents.
    p_png = tmp_path / "test.png"
    p_png.write_bytes(b"corrupt-data-should-never-be-parsed")

    with pytest.raises(Quarantine) as exc_png:
        read_document(p_png, tmp_path)
    assert exc_png.value.code == "UNSUPPORTED_FILE_TYPE"

    p_html = tmp_path / "test.html"
    p_html.write_text("<html></html>", encoding="utf-8")
    with pytest.raises(Quarantine) as exc_html:
        read_document(p_html, tmp_path)
    assert exc_html.value.code == "UNSUPPORTED_FILE_TYPE"


def test_extension_check_case_insensitive(tmp_path: Path):
    # Proves: The file extension check ignores case (.TXT works).
    p_txt = tmp_path / "notice.TXT"
    p_txt.write_text("Notice text content", encoding="utf-8")
    doc = read_document("notice.TXT", tmp_path)
    assert doc.text == "Notice text content"
    assert doc.file_type == "txt"


def test_fake_notice_pdf_raises_type_mismatch(tmp_path: Path):
    # Proves: A text file named .pdf without %PDF signature raises FILE_TYPE_MISMATCH.
    p = tmp_path / "fake.pdf"
    p.write_text("Notice without pdf signature", encoding="utf-8")
    with pytest.raises(Quarantine) as exc:
        read_document(p, tmp_path)
    assert exc.value.code == "FILE_TYPE_MISMATCH"
    assert "not a PDF" in exc.value.message


def test_txt_with_null_byte_or_invalid_utf8_raises_mismatch(tmp_path: Path):
    # Proves: Plain text with NUL byte or invalid UTF-8 encoding raises FILE_TYPE_MISMATCH.
    p_nul = tmp_path / "nul.txt"
    p_nul.write_bytes(b"Hello\x00World")
    with pytest.raises(Quarantine) as exc1:
        read_document(p_nul, tmp_path)
    assert exc1.value.code == "FILE_TYPE_MISMATCH"

    p_bad_utf = tmp_path / "bad.txt"
    p_bad_utf.write_bytes(b"\xff\xfe\x00\x12")
    with pytest.raises(Quarantine) as exc2:
        read_document(p_bad_utf, tmp_path)
    assert exc2.value.code == "FILE_TYPE_MISMATCH"


def test_eml_missing_headers_raises_type_mismatch(tmp_path: Path):
    # Proves: An .eml file lacking email headers raises FILE_TYPE_MISMATCH.
    p_eml = tmp_path / "no_headers.eml"
    p_eml.write_bytes(b"Just raw body text without headers")
    with pytest.raises(Quarantine) as exc:
        read_document(p_eml, tmp_path)
    assert exc.value.code == "FILE_TYPE_MISMATCH"


def test_eml_html_only_raises_empty_document(tmp_path: Path):
    # Proves: An .eml file containing only HTML and no plain text raises EMPTY_DOCUMENT.
    msg = EmailMessage()
    msg["From"] = "test@example.com"
    msg["To"] = "user@example.com"
    msg["Subject"] = "HTML only"
    msg.set_content("<html><body>Notice</body></html>", subtype="html")

    p_eml = tmp_path / "html_only.eml"
    p_eml.write_bytes(msg.as_bytes())

    with pytest.raises(Quarantine) as exc:
        read_document(p_eml, tmp_path)
    assert exc.value.code == "EMPTY_DOCUMENT"


def test_empty_files_raise_empty_document(tmp_path: Path):
    # Proves: Zero-byte files and files containing only whitespace raise EMPTY_DOCUMENT.
    zero = tmp_path / "zero.txt"
    zero.write_bytes(b"")
    with pytest.raises(Quarantine) as exc1:
        read_document(zero, tmp_path)
    assert exc1.value.code == "EMPTY_DOCUMENT"

    spaces = tmp_path / "spaces.txt"
    spaces.write_text("   \n\n\t  \n", encoding="utf-8")
    with pytest.raises(Quarantine) as exc2:
        read_document(spaces, tmp_path)
    assert exc2.value.code == "EMPTY_DOCUMENT"


def test_file_size_exceeding_byte_limit_raises_file_too_large(tmp_path: Path):
    # Proves: A file exceeding MAX_FILE_BYTES (2000000) raises FILE_TOO_LARGE.
    huge = tmp_path / "huge.txt"
    huge.write_bytes(b"x" * (MAX_FILE_BYTES + 1))
    with pytest.raises(Quarantine) as exc:
        read_document(huge, tmp_path)
    assert exc.value.code == "FILE_TOO_LARGE"


def test_text_length_exceeding_character_limit_raises_file_too_large(tmp_path: Path):
    # Proves: Text exceeding MAX_TEXT_CHARS (20000) inside an allowed file size raises FILE_TOO_LARGE.
    long_txt = tmp_path / "long.txt"
    long_txt.write_text("a" * (MAX_TEXT_CHARS + 1), encoding="utf-8")
    with pytest.raises(Quarantine) as exc:
        read_document(long_txt, tmp_path)
    assert exc.value.code == "FILE_TOO_LARGE"
    assert "20000 characters" in exc.value.message


def test_pdf_with_more_than_ten_pages_raises_file_too_large(tmp_path: Path):
    # Proves: A PDF containing more than 10 pages raises FILE_TOO_LARGE.
    pdf_path = tmp_path / "eleven_pages.pdf"
    c = canvas.Canvas(str(pdf_path), pagesize=A4, invariant=1)
    for _ in range(11):
        c.drawString(72, 700, "Notice page content")
        c.showPage()
    c.save()

    with pytest.raises(Quarantine) as exc:
        read_document(pdf_path, tmp_path)
    assert exc.value.code == "FILE_TOO_LARGE"
    assert "more than 10 pages" in exc.value.message


def test_corrupt_pdf_content_raises_type_mismatch(tmp_path: Path):
    # Proves: A file with %PDF header but corrupt body data raises FILE_TYPE_MISMATCH.
    corrupt = tmp_path / "corrupt.pdf"
    corrupt.write_bytes(b"%PDF-1.4\nCorrupt trailer data that cannot be parsed %%EOF")
    with pytest.raises(Quarantine) as exc:
        read_document(corrupt, tmp_path)
    assert exc.value.code == "FILE_TYPE_MISMATCH"
    assert "PDF could not be read" in exc.value.message


def test_path_confinement_traversal_and_absolute_outside_raises_quarantine(tmp_path: Path):
    # Proves: Paths resolving outside the inbox folder raise PATH_OUTSIDE_INBOX.
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("Outside notice", encoding="utf-8")

    with pytest.raises(Quarantine) as exc1:
        read_document(outside, inbox)
    assert exc1.value.code == "PATH_OUTSIDE_INBOX"

    with pytest.raises(Quarantine) as exc2:
        read_document("../outside.txt", inbox)
    assert exc2.value.code == "PATH_OUTSIDE_INBOX"


def test_relative_path_inside_inbox_resolves_and_reads(tmp_path: Path):
    # Proves: A relative path inside the inbox directory resolves and reads successfully.
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "sample.txt").write_text("Sample notice content", encoding="utf-8")

    doc = read_document("sample.txt", inbox)
    assert doc.text == "Sample notice content"
    assert doc.path == (inbox / "sample.txt").resolve()


def test_missing_file_raises_data_error(tmp_path: Path):
    # Proves: A non-existent file path raises DataError naming only the file name.
    with pytest.raises(DataError) as exc:
        read_document("missing.txt", tmp_path)
    assert str(exc.value) == "file not found: missing.txt"


def test_text_normalization_and_bom_removal(tmp_path: Path):
    # Proves: CRLF line endings are converted to LF and UTF-8 BOM is cleanly stripped.
    p = tmp_path / "bom_crlf.txt"
    p.write_bytes("\ufeffLine 1   \r\nLine 2   \rLine 3".encode("utf-8"))

    doc = read_document(p, tmp_path)
    assert doc.text == "Line 1\nLine 2\nLine 3"


def test_fingerprint_matches_util(tmp_path: Path):
    # Proves: DocumentText sha256 and length match fingerprint_text output on normalized text.
    p = tmp_path / "sample.txt"
    p.write_text("Hello World", encoding="utf-8")

    doc = read_document(p, tmp_path)
    fp = fingerprint_text("Hello World")
    assert doc.sha256 == fp["sha256"]
    assert doc.length == fp["length"]


def test_pdf_handle_closed_after_read_permits_rename(tmp_path: Path):
    # Proves: The file handle for PDFs is closed so the file can be moved or renamed on Windows.
    pdf_path = tmp_path / "rename_me.pdf"
    c = canvas.Canvas(str(pdf_path), pagesize=A4, invariant=1)
    c.drawString(72, 700, "Notice text")
    c.save()

    doc = read_document(pdf_path, tmp_path)
    assert "Notice text" in doc.text

    # File must be renamable immediately on Windows
    new_path = tmp_path / "renamed.pdf"
    pdf_path.rename(new_path)
    assert new_path.is_file()
