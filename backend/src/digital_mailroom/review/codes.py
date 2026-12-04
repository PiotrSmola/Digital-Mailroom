"""Codes of the review actions, as the API contract spells them (`docs/api/`)."""

from enum import StrEnum


class DocumentAction(StrEnum):
    """What the current user may do with a document now (GraphQL `DocumentAction`)."""

    APPROVE = "approve"  # POST /approve without data
    APPROVE_WITH_CORRECTIONS = "approve_with_corrections"  # POST /approve with data
    REJECT = "reject"
    RETRY = "retry"
    RECLASSIFY = "reclassify"


class RejectionReason(StrEnum):
    """Why a person rejected a document (`documents.rejection_reason`)."""

    DUPLICATE = "duplicate"
    NOT_FOR_ORGANIZATION = "not_for_organization"
    ILLEGIBLE = "illegible"
    INCORRECT_CONTENT = "incorrect_content"
    UNSUPPORTED_DOCUMENT = "unsupported_document"
    OTHER = "other"  # needs a note


class ReviewAction(StrEnum):
    """A human action in the review journal (`review_changes.action`, GraphQL `ReviewAction`)."""

    ASSIGN = "assign"
    APPROVE = "approve"
    REJECT = "reject"
    RETRY = "retry"
    RECLASSIFY = "reclassify"


class ReviewDecision(StrEnum):
    """GraphQL `Review.decision`."""

    APPROVED = "approved"
    REJECTED = "rejected"
