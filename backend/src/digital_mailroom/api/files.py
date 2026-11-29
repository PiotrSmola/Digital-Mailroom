"""Serving stored files safely: headers for `/api/documents/{id}/file` and page previews.

`docs/api/openapi.yaml` (`getDocumentFile`, `getDocumentPage`) and README decision 12:

- PDF, JPEG and PNG are `inline` (the panel shows them in `<iframe>`/`<img>`) unless
  `download=1`; **XML and e-mails are always `attachment`**: an XML file with an XHTML
  namespace (or an .eml with HTML) rendered in the panel's origin could run script.
- `X-Content-Type-Options: nosniff` on every file response, so a browser never
  second-guesses the canonical type; XML additionally gets
  `Content-Security-Policy: sandbox; default-src 'none'` (defence in depth).
- `ETag: "<sha256>"` (pages: `"<sha256>-<n>"`) with `Cache-Control: private, no-cache`:
  the browser revalidates on every use, so access is checked every time; a matching
  `If-None-Match` answers `304` without a body.
- The file name goes into `Content-Disposition` as RFC 6266 `filename*=UTF-8''...` plus
  an ASCII `filename="..."` fallback; it never contains quotes, separators or control
  characters.

    return file_response(
        request, path, content_type=document.content_type,
        filename=document.original_filename, etag=document.sha256, download=download,
    )
"""

import re
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import Final, Literal
from urllib.parse import quote

from fastapi import Request, Response, status
from fastapi.responses import FileResponse

# Types the panel may show in its own origin.
INLINE_CONTENT_TYPES: Final = frozenset({"application/pdf", "image/jpeg", "image/png"})
# Types never rendered by the browser in the panel's origin: always downloaded.
ATTACHMENT_ONLY_CONTENT_TYPES: Final = frozenset({"application/xml", "message/rfc822"})
XML_CONTENT_SECURITY_POLICY: Final = "sandbox; default-src 'none'"
CACHE_CONTROL: Final = "private, no-cache"
FALLBACK_FILENAME: Final = "document"

Disposition = Literal["inline", "attachment"]

_UNSAFE_ASCII: Final = re.compile(r"[^A-Za-z0-9 ._()+-]")


def _base_type(content_type: str) -> str:
    return content_type.split(";", 1)[0].strip().lower()


def disposition_for(content_type: str, *, download: bool) -> Disposition:
    """`inline` only for PDF/JPEG/PNG without `download`; everything else `attachment`."""
    if download or _base_type(content_type) not in INLINE_CONTENT_TYPES:
        return "attachment"
    return "inline"


def _clean_name(filename: str) -> str:
    """Drop control characters, path separators and quotes; keep the rest (Unicode)."""
    name = "".join(
        char
        for char in unicodedata.normalize("NFC", filename)
        if unicodedata.category(char)[0] != "C" and char not in '/\\"'
    ).strip()
    return name or FALLBACK_FILENAME


def content_disposition(disposition: Disposition, filename: str) -> str:
    """`inline; filename="Faktura_1.pdf"; filename*=UTF-8''Faktura%C5%821.pdf`."""
    name = _clean_name(filename)
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    ascii_name = _UNSAFE_ASCII.sub("_", ascii_name).strip() or FALLBACK_FILENAME
    return f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"


def quoted_etag(tag: str) -> str:
    return f'"{tag}"'


def file_headers(
    *, content_type: str, filename: str, etag: str, disposition: Disposition
) -> dict[str, str]:
    """Every header a stored file (or a page preview) is served with."""
    headers = {
        "Content-Disposition": content_disposition(disposition, filename),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": CACHE_CONTROL,
        "ETag": quoted_etag(etag),
    }
    if _base_type(content_type) == "application/xml":
        headers["Content-Security-Policy"] = XML_CONTENT_SECURITY_POLICY
    return headers


def etag_matches(request: Request, etag: str) -> bool:
    """Whether `If-None-Match` lists `etag` (weak or strong) or is `*`."""
    header = request.headers.get("if-none-match")
    if not header:
        return False
    wanted = quoted_etag(etag)
    for candidate in header.split(","):
        value = candidate.strip()
        if value == "*" or value.removeprefix("W/") == wanted:
            return True
    return False


def not_modified(headers: Mapping[str, str]) -> Response:
    """`304` with the validators and the security headers, no body."""
    kept = {k: v for k, v in headers.items() if k != "Content-Disposition"}
    return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=kept)


def file_response(
    request: Request,
    path: Path,
    *,
    content_type: str,
    filename: str,
    etag: str,
    download: bool = False,
    disposition: Disposition | None = None,
) -> Response:
    """The stored file at `path` with the contract's headers (or `304`).

    `disposition` forces one (page previews are always `inline`); by default it follows
    `disposition_for(content_type, download=download)`, so XML and e-mails are
    attachments whatever the caller asks for.
    """
    chosen = disposition or disposition_for(content_type, download=download)
    if chosen == "inline" and _base_type(content_type) not in INLINE_CONTENT_TYPES:
        chosen = "attachment"  # never inline a type outside the allow-list
    headers = file_headers(
        content_type=content_type, filename=filename, etag=etag, disposition=chosen
    )
    if etag_matches(request, etag):
        return not_modified(headers)
    return FileResponse(path, media_type=content_type, headers=headers)
