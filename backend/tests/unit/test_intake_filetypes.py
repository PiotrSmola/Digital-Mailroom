import pytest

from digital_mailroom.intake.filetypes import (
    EML,
    JPEG,
    MAX_FILENAME_LENGTH,
    PDF,
    PNG,
    XML,
    FileType,
    detect_file_type,
    display_filename,
)

MAIL = b"From: Jan <jan@example.com>\r\nSubject: Faktura\r\nDate: Mon, 2 Nov 2026\r\n\r\nBody\r\n"


@pytest.mark.parametrize(
    ("head", "filename", "expected"),
    [
        (b"%PDF-1.7\n%\xe2\xe3", "scan.pdf", PDF),
        (b"\xff\xd8\xff\xe0\x00\x10JFIF", "photo.jpeg", JPEG),
        (b"\x89PNG\r\n\x1a\n\x00\x00", "x.png", PNG),
        (b'<?xml version="1.0"?><Faktura/>', "fa.xml", XML),
        (b'\xef\xbb\xbf  <?xml version="1.0"?><Faktura/>', None, XML),
        (b"<Faktura xmlns='x'/>", "FA.XML", XML),
        (MAIL, "message.eml", EML),
        # The content decides, not the name: a PDF called .jpg is a PDF.
        (b"%PDF-1.4", "holiday.jpg", PDF),
    ],
)
def test_accepted_types_are_detected_from_content(
    head: bytes, filename: str | None, expected: FileType
) -> None:
    assert detect_file_type(head, filename=filename) == expected


def test_mail_is_accepted_with_the_declared_type_instead_of_the_extension() -> None:
    assert detect_file_type(MAIL, filename="upload", content_type="message/rfc822") == EML


@pytest.mark.parametrize(
    ("head", "filename", "content_type"),
    [
        (b"MZ\x90\x00\x03\x00\x00\x00", "invoice.pdf", "application/pdf"),  # an executable
        (b"PK\x03\x04", "invoice.docx", None),
        (b"plain text that is not mail", "notes.eml", None),
        (MAIL, "notes.txt", "text/plain"),  # mail-like text needs .eml or message/rfc822
        (b"<html><body>x</body></html>", "page.html", "text/html"),  # no XML declaration
        (b"GIF89a", "a.gif", "image/gif"),
        (b"", "empty.pdf", None),
    ],
)
def test_other_content_is_refused(head: bytes, filename: str, content_type: str | None) -> None:
    assert detect_file_type(head, filename=filename, content_type=content_type) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Faktura 1/2026.pdf", "2026.pdf"),  # a slash is a path separator
        ("C:\\Users\\jan\\faktura.pdf", "faktura.pdf"),
        ("../../etc/passwd", "passwd"),
        ("faktura\u202egpj.pdf", "fakturagpj.pdf"),  # bidirectional override removed
        ("a\x00b\r\nc.pdf", "abc.pdf"),
        ("Zażółć.pdf", "Zażółć.pdf"),
        ("  ", "document.pdf"),
        ("..", "document.pdf"),
        (None, "document.pdf"),
    ],
)
def test_display_filename_is_safe(raw: str | None, expected: str) -> None:
    assert display_filename(raw, PDF) == expected


def test_display_filename_is_shortened_keeping_the_extension() -> None:
    name = display_filename("x" * 400 + ".pdf", PDF)

    assert len(name) == MAX_FILENAME_LENGTH
    assert name.endswith(".pdf")
