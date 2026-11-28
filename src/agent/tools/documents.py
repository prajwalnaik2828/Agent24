"""Document reader tool enforcing strict type checks and size boundaries."""

from email import policy
import email
import hashlib
from pathlib import Path
import pdfplumber

from agent.constants import MAX_FILE_BYTES, MAX_PDF_PAGES, MAX_TEXT_CHARS
from agent.errors import DataError, Quarantine
from agent.models import DocumentText


def read_document(path: str | Path, inbox_dir: Path | str) -> DocumentText:
    """Read, type-check, and extract plain text from an inbox document."""
    inbox_resolved = Path(inbox_dir).resolve()
    raw_path = Path(path)
    if raw_path.is_absolute():
        target = raw_path.resolve()
    else:
        target = (inbox_resolved / raw_path).resolve()

    # Step 1: verify path confinement inside inbox
    try:
        target.relative_to(inbox_resolved)
    except ValueError:
        raise Quarantine("PATH_OUTSIDE_INBOX", "file is outside the inbox folder")

    # Step 2: verify file exists and is regular file
    if not target.is_file():
        raise DataError(f"file not found: {target.name}")

    # Step 3: check extension allowlist
    ext = target.suffix.lower()
    if ext not in {".pdf", ".eml", ".txt"}:
        ext_display = ext if ext else "(none)"
        raise Quarantine("UNSUPPORTED_FILE_TYPE", f"file type {ext_display} is not supported")

    # Step 4: size checks
    size = target.stat().st_size
    if size > MAX_FILE_BYTES:
        raise Quarantine("FILE_TOO_LARGE", f"file is larger than {MAX_FILE_BYTES} bytes")
    if size == 0:
        raise Quarantine("EMPTY_DOCUMENT", "file is empty")

    # Step 5: content signatures
    raw_bytes = target.read_bytes()
    if ext == ".pdf":
        if not raw_bytes.startswith(b"%PDF"):
            raise Quarantine("FILE_TYPE_MISMATCH", "file is named .pdf but is not a PDF")
    elif ext == ".txt":
        if b"\x00" in raw_bytes:
            raise Quarantine("FILE_TYPE_MISMATCH", "file is named .txt but is not plain text")
        try:
            raw_text_decoded = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            raise Quarantine("FILE_TYPE_MISMATCH", "file is named .txt but is not plain text")
    elif ext == ".eml":
        if b"\x00" in raw_bytes:
            raise Quarantine("FILE_TYPE_MISMATCH", "file is named .eml but has no email headers")
        msg = email.message_from_bytes(raw_bytes, policy=policy.default)
        if not (msg.get("From") or msg.get("To") or msg.get("Subject")):
            raise Quarantine("FILE_TYPE_MISMATCH", "file is named .eml but has no email headers")

    # Step 6: extract text
    if ext == ".pdf":
        try:
            with pdfplumber.open(target) as pdf:
                if len(pdf.pages) > MAX_PDF_PAGES:
                    raise Quarantine("FILE_TOO_LARGE", f"PDF has more than {MAX_PDF_PAGES} pages")
                pages_text = [p.extract_text() or "" for p in pdf.pages]
                extracted_text = "\n".join(pages_text)
        except Quarantine:
            raise
        except Exception:
            raise Quarantine("FILE_TYPE_MISMATCH", "PDF could not be read")
    elif ext == ".txt":
        extracted_text = raw_text_decoded
    elif ext == ".eml":
        body_part = msg.get_body(preferencelist=("plain",))
        if body_part is None:
            raise Quarantine("EMPTY_DOCUMENT", "email has no plain-text part")
        extracted_text = body_part.get_content()

    # Step 7: normalize line endings, BOM, and trailing spaces
    normalized = extracted_text.replace("\r\n", "\n").replace("\r", "\n")
    if normalized.startswith("\ufeff"):
        normalized = normalized[1:]
    lines = [line.rstrip(" ") for line in normalized.split("\n")]
    clean_text = "\n".join(lines)

    # Step 8: check for non-empty text
    if not clean_text.strip():
        raise Quarantine("EMPTY_DOCUMENT", "document has no text")

    # Step 9: text length check
    if len(clean_text) > MAX_TEXT_CHARS:
        raise Quarantine("FILE_TOO_LARGE", f"document text is longer than {MAX_TEXT_CHARS} characters")

    # Step 10: compute SHA256 and return DocumentText
    digest = hashlib.sha256(clean_text.encode("utf-8")).hexdigest()
    return DocumentText(
        path=target,
        file_type=ext.lstrip("."),
        text=clean_text,
        sha256=digest,
        length=len(clean_text),
    )
