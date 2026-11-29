"""Document-level codes shared by the pipeline, the database and the API.

Statuses and stages live in `domain.status`; departments in `db.models.Department`.
"""

from enum import StrEnum


class ContentKind(StrEnum):
    """What the text stage found the file to be."""

    XML = "xml"  # KSeF FA(3) XML: parsed deterministically, never sent to a model
    TEXT = "text"  # a PDF with a usable text layer
    IMAGE = "image"  # a photo, a scan, or a PDF without (enough) text, rendered to pages
    EMAIL = "email"  # an .eml message


class DocType(StrEnum):
    """Document types the classifier chooses from (`unknown` goes to a person)."""

    INVOICE = "invoice"
    TRAINEE_REQUEST = "trainee_request"
    CUSTOMER_EMAIL = "customer_email"
    UNKNOWN = "unknown"


class FieldState(StrEnum):
    """The state of one extracted field, shown next to it in the panel (no percentages)."""

    CONFIRMED = "confirmed"  # a rule passed, or the value is grounded in the source text
    UNCERTAIN = "uncertain"  # could be grounded, but was not
    RULE_FAILED = "rule_failed"
    MODEL_JUDGEMENT = "model_judgement"  # not in the text by nature (category, summary)


class FindingTarget(StrEnum):
    """Which data a finding describes (`validation_results.target`).

    The pipeline's findings describe `extracted`; when a person approves with corrected
    data, the validate-stage rules are re-run on `final` and stored with target `final`
    next to them (GraphQL `finalFindings` / `finalFieldStates`). The pipeline only ever
    replaces its own (`extracted`) rows.
    """

    EXTRACTED = "extracted"
    FINAL = "final"
