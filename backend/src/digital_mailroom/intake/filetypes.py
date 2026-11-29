"""Which uploads intake accepts, decided from the file's first bytes, and display names.

The type comes from the content (magic bytes), never from the client's Content-Type: a
PDF named `scan.jpg` is stored as a PDF. The file name's extension (or the declared
content type) is only consulted where the content alone is ambiguous: an e-mail message
has no magic number, so it also needs `.eml` or `message/rfc822`, and XML without an
`<?xml` declaration needs `.xml`. XML may be UTF-8 or UTF-16 (with its byte order mark).
"""

import dataclasses
import re
import unicodedata
from pathlib import PurePosixPath
from typing import Final

# How many leading bytes `detect_file_type` looks at.
SNIFF_BYTES: Final = 4096
# `documents.original_filename` is VARCHAR(255).
MAX_FILENAME_LENGTH: Final = 255
FALLBACK_STEM: Final = "document"

_UTF8_BOM: Final = b"\xef\xbb\xbf"
_UTF16_BOMS: Final = ((b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"))
_XML_ELEMENT_START: Final = re.compile(rb"<[A-Za-z_]")
# RFC 5322: a header field name is printable US-ASCII except the colon.
_FIRST_HEADER_LINE: Final = re.compile(rb"^[\x21-\x39\x3b-\x7e]+:")
_MAIL_HEADER: Final = re.compile(
    rb"^(?:from|to|cc|subject|date|message-id|mime-version|received|return-path|"
    rb"delivered-to|reply-to|sender):",
    re.IGNORECASE | re.MULTILINE,
)


@dataclasses.dataclass(frozen=True, slots=True)
class FileType:
    """An accepted file type: the stored extension and the canonical content type."""

    extension: str  # lower-case with the dot, as `stored_path_for` takes it
    content_type: str


PDF: Final = FileType(".pdf", "application/pdf")
JPEG: Final = FileType(".jpg", "image/jpeg")
PNG: Final = FileType(".png", "image/png")
XML: Final = FileType(".xml", "application/xml")
EML: Final = FileType(".eml", "message/rfc822")

ACCEPTED_TYPES: Final = (PDF, JPEG, PNG, XML, EML)


def _extension(filename: str | None) -> str:
    return PurePosixPath((filename or "").replace("\\", "/")).suffix.lower()


def _media_type(content_type: str | None) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


def _looks_like_mail(text: bytes) -> bool:
    """The start of an RFC 5322 message: header lines, at least one of them a common one."""
    if not _FIRST_HEADER_LINE.match(text):
        return False
    headers = re.split(rb"\r?\n\r?\n", text, maxsplit=1)[0]
    return _MAIL_HEADER.search(headers) is not None


def _xml_text(head: bytes) -> bytes:
    """The first bytes as UTF-8, for the XML and e-mail checks.

    KSeF allows UTF-16 documents; XML in UTF-16 must start with a byte order mark (XML
    1.0, section 4.3.3), so the BOM tells the encoding. The head may end in the middle of
    a character; that part is dropped.
    """
    for bom, encoding in _UTF16_BOMS:
        if head.startswith(bom):
            return head[len(bom) :].decode(encoding, "ignore").encode("utf-8")
    return head.removeprefix(_UTF8_BOM)


def detect_file_type(
    head: bytes, *, filename: str | None = None, content_type: str | None = None
) -> FileType | None:
    """The accepted type of a file starting with `head` (its first bytes), or None.

    `filename` and `content_type` are what the client sent; see the module docstring for
    when they matter.
    """
    if head.startswith(b"%PDF-"):
        return PDF
    if head.startswith(b"\xff\xd8\xff"):
        return JPEG
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG

    text = _xml_text(head).lstrip(b" \t\r\n")
    extension = _extension(filename)
    if text.startswith(b"<?xml") or (
        extension == ".xml" and _XML_ELEMENT_START.match(text) is not None
    ):
        return XML
    if (extension == ".eml" or _media_type(content_type) == EML.content_type) and _looks_like_mail(
        text
    ):
        return EML
    return None


def display_filename(raw: str | None, file_type: FileType) -> str:
    """The client's file name, made safe to store and show (never used as a path).

    Keeps the last path component only, drops control and formatting characters
    (including bidirectional overrides), normalises to NFC and shortens it to
    `MAX_FILENAME_LENGTH` characters, keeping a short extension. An empty result becomes
    `document<ext>`.
    """
    name = unicodedata.normalize("NFC", raw or "")
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C").strip()
    if name in ("", ".", ".."):
        return FALLBACK_STEM + file_type.extension
    if len(name) > MAX_FILENAME_LENGTH:
        stem, dot, suffix = name.rpartition(".")
        if dot and stem and len(suffix) <= 16:
            name = stem[: MAX_FILENAME_LENGTH - len(suffix) - 1].rstrip() + "." + suffix
        else:
            name = name[:MAX_FILENAME_LENGTH]
    return name
