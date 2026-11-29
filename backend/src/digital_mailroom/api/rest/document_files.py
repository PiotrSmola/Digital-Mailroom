"""The original file and page previews of one document.

`docs/api/openapi.yaml` (`getDocumentFile`, `getDocumentPage`):

- `GET /api/documents/{id}/file[?download=1]`: the stored bytes with the canonical type;
  PDF, JPEG and PNG `inline` (unless `download=1`), XML and e-mails always `attachment`;
- `GET /api/documents/{id}/pages/{n}.png`: page `n` (1-based) as PNG, always `inline`.

Both send `X-Content-Type-Options: nosniff` (also on their errors), `ETag` and
`Cache-Control: private, no-cache`, and answer a matching `If-None-Match` with `304`
(`api/files.py`). A document outside the caller's scope is `404 document_not_found`,
exactly like a missing one; access is checked on every request (no caching without
revalidation).
"""

from pathlib import Path
from typing import Annotated, Final, Literal

from fastapi import APIRouter, Query, Request, Response, status
from fastapi import Path as PathParam

from digital_mailroom.api.deps import CurrentUserDep, SessionDep, SettingsDep
from digital_mailroom.api.errors import ApiError, ErrorCode
from digital_mailroom.api.files import file_response
from digital_mailroom.log import get_logger
from digital_mailroom.pipeline.contracts import resolve_stored_path
from digital_mailroom.pipeline.isolation import IsolatedCrash, IsolatedTimeout
from digital_mailroom.review import actions, previews
from digital_mailroom.review.errors import ReviewError

logger = get_logger(__name__)

router = APIRouter(tags=["documents"])

# The contract's `{id}` path parameter: any string, so a malformed id is
# `404 document_not_found` rather than a validation error.
DocumentIdParam = Annotated[
    str,
    PathParam(alias="id", description="Document id (UUID).", json_schema_extra={"format": "uuid"}),
]
NOSNIFF: Final = {"X-Content-Type-Options": "nosniff"}
PNG_CONTENT_TYPE: Final = "image/png"

_FILE_RESPONSES: Final[dict[int | str, dict[str, object]]] = {
    status.HTTP_200_OK: {
        "description": "The file.",
        "content": {
            "application/pdf": {"schema": {"type": "string", "format": "binary"}},
            "image/jpeg": {"schema": {"type": "string", "format": "binary"}},
            "image/png": {"schema": {"type": "string", "format": "binary"}},
            "application/xml": {"schema": {"type": "string"}},
            "message/rfc822": {"schema": {"type": "string"}},
        },
    },
    status.HTTP_304_NOT_MODIFIED: {"description": "Not modified (`If-None-Match`)."},
    status.HTTP_401_UNAUTHORIZED: {"description": "`not_authenticated`."},
    status.HTTP_404_NOT_FOUND: {"description": "`document_not_found`."},
}
_PAGE_RESPONSES: Final[dict[int | str, dict[str, object]]] = {
    status.HTTP_200_OK: {
        "description": "The page.",
        "content": {"image/png": {"schema": {"type": "string", "format": "binary"}}},
    },
    status.HTTP_304_NOT_MODIFIED: {"description": "Not modified (`If-None-Match`)."},
    status.HTTP_401_UNAUTHORIZED: {"description": "`not_authenticated`."},
    status.HTTP_404_NOT_FOUND: {"description": "`document_not_found` or `page_not_found`."},
}


def _not_found(code: ErrorCode) -> ApiError:
    return ApiError(status.HTTP_404_NOT_FOUND, code, headers=NOSNIFF)


def _missing_file(document_id: object, path: Path) -> ApiError:
    # The row exists but its file does not: an operational problem, not the caller's.
    logger.error("stored_file_missing", document_id=str(document_id), path=str(path))
    return ApiError(
        status.HTTP_500_INTERNAL_SERVER_ERROR, ErrorCode.INTERNAL_ERROR, headers=NOSNIFF
    )


@router.get(
    "/{id}/file",
    summary="The original file",
    response_class=Response,
    responses=_FILE_RESPONSES,
)
async def get_document_file(
    document_id: DocumentIdParam,
    request: Request,
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
    download: Annotated[Literal["1"] | None, Query()] = None,
) -> Response:
    """The stored bytes; XML and e-mails always as an attachment."""
    try:
        document = await actions.load_document(session, user, document_id)
    except ReviewError:
        raise _not_found(ErrorCode.DOCUMENT_NOT_FOUND) from None
    finally:
        # Nothing to write: end the read transaction now (commit, not rollback, which would
        # expire the loaded row).
        await session.commit()
    path = resolve_stored_path(settings.data_dir, document.stored_path)
    if not path.is_file():
        raise _missing_file(document.id, path)
    return file_response(
        request,
        path,
        content_type=document.content_type,
        filename=document.original_filename,
        etag=document.sha256,
        download=download == "1",
    )


@router.get(
    "/{id}/pages/{n}.png",
    summary="Page preview as PNG",
    response_class=Response,
    responses=_PAGE_RESPONSES,
)
async def get_document_page(
    document_id: DocumentIdParam,
    n: Annotated[int, PathParam(ge=1, description="1-based page number.")],
    request: Request,
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
) -> Response:
    """Page `n` rendered as PNG (at most 1600 px wide), cached after the first request."""
    try:
        document = await actions.load_document(session, user, document_id)
    except ReviewError:
        raise _not_found(ErrorCode.DOCUMENT_NOT_FOUND) from None
    finally:
        await session.commit()
    content_type = document.content_type.split(";", 1)[0].strip().lower()
    if content_type not in previews.PREVIEW_CONTENT_TYPES:
        raise _not_found(ErrorCode.PAGE_NOT_FOUND)  # XML and e-mails have no pages
    if document.page_count is not None and n > document.page_count:
        raise _not_found(ErrorCode.PAGE_NOT_FOUND)

    etag = f"{document.sha256}-{n}"
    filename = f"{Path(document.original_filename).stem or 'document'}-{n}.png"
    cached = previews.cached_page_path(settings.data_dir, document.sha256, n)
    if cached.is_file():
        return _page_response(request, cached, etag=etag, filename=filename)

    source = resolve_stored_path(settings.data_dir, document.stored_path)
    if not source.is_file():
        raise _missing_file(document.id, source)
    try:
        target, rendered = await previews.page_preview(
            source,
            content_type=content_type,
            sha256=document.sha256,
            number=n,
            data_dir=settings.data_dir,
        )
    except (IsolatedTimeout, IsolatedCrash) as error:
        logger.error("page_render_failed", document_id=str(document.id), page=n, error=str(error))
        raise ApiError(
            status.HTTP_500_INTERNAL_SERVER_ERROR, ErrorCode.INTERNAL_ERROR, headers=NOSNIFF
        ) from None
    if target is None:
        if rendered is not None and rendered.problem is not None:
            logger.warning(
                "page_render_refused", document_id=str(document.id), problem=rendered.problem
            )
        raise _not_found(ErrorCode.PAGE_NOT_FOUND)
    return _page_response(request, target, etag=etag, filename=filename)


def _page_response(request: Request, path: Path, *, etag: str, filename: str) -> Response:
    return file_response(
        request,
        path,
        content_type=PNG_CONTENT_TYPE,
        filename=filename,
        etag=etag,
        disposition="inline",
    )
