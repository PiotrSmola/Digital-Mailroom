"""Why a review action was refused, as codes the API returns unchanged.

Each error carries the contract's error `code` (`ErrorCode` in `docs/api/openapi.yaml`),
the HTTP status REST answers with and the `details` (snake_case keys; the API layer
converts them to camelCase). GraphQL uses the same `code` and `details` in `extensions`.
"""

from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

from digital_mailroom.domain.status import DocumentStatus


class ReviewError(Exception):
    code: ClassVar[str]
    http_status: ClassVar[int]

    def __init__(self, **details: Any) -> None:
        super().__init__(self.code)
        self.details: dict[str, Any] = details


class DocumentNotFound(ReviewError):
    """Missing, a malformed id, or outside the caller's scope (indistinguishable)."""

    code = "document_not_found"
    http_status = 404


class PageNotFound(ReviewError):
    code = "page_not_found"
    http_status = 404


class _StatusConflict(ReviewError):
    http_status = 409

    def __init__(self, status: DocumentStatus) -> None:
        super().__init__(status=status)


class DocumentVersionConflict(ReviewError):
    code = "document_version_conflict"
    http_status = 409

    def __init__(self, status: DocumentStatus, version: int) -> None:
        super().__init__(status=status, version=version)


class DocumentNotReviewable(_StatusConflict):
    code = "document_not_reviewable"


class DocumentNotRejectable(_StatusConflict):
    code = "document_not_rejectable"


class DocumentNotRetryable(_StatusConflict):
    code = "document_not_retryable"


class DocumentNotStuck(_StatusConflict):
    code = "document_not_stuck"


class DocumentNotReclassifiable(_StatusConflict):
    code = "document_not_reclassifiable"


class DocumentTypeRequired(ReviewError):
    code = "document_type_required"
    http_status = 409


class InvalidDocumentData(ReviewError):
    """The invoice model refused `data`.

    `errors` are Pydantic-style error dicts (`loc` relative to `data`, snake_case names,
    `type`); the API turns them into `details.errors[] = {path, type}` in camelCase.
    """

    code = "invalid_document_data"
    http_status = 422

    def __init__(self, errors: Sequence[Mapping[str, Any]]) -> None:
        super().__init__()
        self.errors = [dict(error) for error in errors]


class DocumentDataRequired(ReviewError):
    code = "document_data_required"
    http_status = 422


class DocumentDataNotSupported(ReviewError):
    code = "document_data_not_supported"
    http_status = 422


class NoteRequired(ReviewError):
    code = "note_required"
    http_status = 422


class AssignmentForbidden(ReviewError):
    code = "forbidden"
    http_status = 403


class InvalidReviewAssignee(ReviewError):
    code = "invalid_review_assignee"
    http_status = 422


class AssignmentVersionConflict(ReviewError):
    """The assignment changed since the user saw it (`documents.assignment_version`)."""

    code = "assignment_version_conflict"
    http_status = 409

    def __init__(self, assignment_version: int) -> None:
        super().__init__(assignment_version=assignment_version)


class ReviewAssignedElsewhere(ReviewError):
    """The pending review is assigned to another reviewer (`review.assignments`)."""

    code = "review_assigned_elsewhere"
    http_status = 403


ALL_REVIEW_ERRORS: tuple[type[ReviewError], ...] = (
    DocumentNotFound,
    PageNotFound,
    DocumentVersionConflict,
    DocumentNotReviewable,
    DocumentNotRejectable,
    DocumentNotRetryable,
    DocumentNotStuck,
    DocumentNotReclassifiable,
    DocumentTypeRequired,
    InvalidDocumentData,
    DocumentDataRequired,
    DocumentDataNotSupported,
    NoteRequired,
    AssignmentForbidden,
    InvalidReviewAssignee,
    AssignmentVersionConflict,
    ReviewAssignedElsewhere,
)
