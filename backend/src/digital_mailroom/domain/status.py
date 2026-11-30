"""Document statuses, pipeline stages and every allowed status change, in one place.

    RECEIVED -> TEXT_READY -> CLASSIFIED -> EXTRACTED -> (validate) -> APPROVED | NEEDS_REVIEW
    APPROVED -> EXPORTED                   (types with an exporter; otherwise APPROVED is final)
    NEEDS_REVIEW -> APPROVED | REJECTED    (a person; or -> CLASSIFIED after a manual
                                            choice of the document type)
    any processing status -> FAILED        (non-retryable error, or retries exhausted)
    FAILED -> the input status of `failed_stage`   ("retry" resumes from that stage)
    FAILED -> REJECTED                     (a person rejects it, e.g. a corrupt file)

Each stage consumes documents in exactly one status (`STAGE_INPUT`) and, on success,
moves them to one of the statuses in `STAGE_SUCCESS`. Everything else (the runner, the
retry endpoint, the review actions) asks `can_transition` before writing a status, and
the write itself is guarded by `UPDATE ... WHERE status = <expected>`.

Values are stable English codes stored in the database and returned by the API.
"""

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Final


class DocumentStatus(StrEnum):
    RECEIVED = "RECEIVED"
    TEXT_READY = "TEXT_READY"
    CLASSIFIED = "CLASSIFIED"
    EXTRACTED = "EXTRACTED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPORTED = "EXPORTED"
    FAILED = "FAILED"


class Stage(StrEnum):
    """Pipeline stages, in processing order (also the suffix of queue and routing key)."""

    TEXT = "text"
    CLASSIFY = "classify"
    EXTRACT = "extract"
    VALIDATE = "validate"
    EXPORT = "export"


class StageOutcome(StrEnum):
    """How one run of a stage ended (`stage_runs.outcome`)."""

    OK = "ok"  # the document advanced
    RETRY = "retry"  # a retryable error; the message was scheduled again
    FAILED = "failed"  # the document went to FAILED
    SKIPPED = "skipped"  # duplicate or stale message: the document was not in STAGE_INPUT


# The one status each stage processes. A message for a document in any other status is a
# duplicate (or stale) and is acknowledged without work.
STAGE_INPUT: Final[Mapping[Stage, DocumentStatus]] = MappingProxyType(
    {
        Stage.TEXT: DocumentStatus.RECEIVED,
        Stage.CLASSIFY: DocumentStatus.TEXT_READY,
        Stage.EXTRACT: DocumentStatus.CLASSIFIED,
        Stage.VALIDATE: DocumentStatus.EXTRACTED,
        Stage.EXPORT: DocumentStatus.APPROVED,
    }
)

# The status a stage normally produces.
STAGE_OUTPUT: Final[Mapping[Stage, DocumentStatus]] = MappingProxyType(
    {
        Stage.TEXT: DocumentStatus.TEXT_READY,
        Stage.CLASSIFY: DocumentStatus.CLASSIFIED,
        Stage.EXTRACT: DocumentStatus.EXTRACTED,
        Stage.VALIDATE: DocumentStatus.APPROVED,
        Stage.EXPORT: DocumentStatus.EXPORTED,
    }
)

# Every status a stage may produce on success. Classification (`unknown` type), extraction
# (an unsupported KSeF variant, a file the fake model does not know) and validation hand
# the document to a person with NEEDS_REVIEW; text and export never do.
STAGE_SUCCESS: Final[Mapping[Stage, frozenset[DocumentStatus]]] = MappingProxyType(
    {
        Stage.TEXT: frozenset({DocumentStatus.TEXT_READY}),
        Stage.CLASSIFY: frozenset({DocumentStatus.CLASSIFIED, DocumentStatus.NEEDS_REVIEW}),
        Stage.EXTRACT: frozenset({DocumentStatus.EXTRACTED, DocumentStatus.NEEDS_REVIEW}),
        Stage.VALIDATE: frozenset({DocumentStatus.APPROVED, DocumentStatus.NEEDS_REVIEW}),
        Stage.EXPORT: frozenset({DocumentStatus.EXPORTED}),
    }
)

_S = DocumentStatus

# Every allowed status change (from -> to). Nothing else may be written.
TRANSITIONS: Final[Mapping[DocumentStatus, frozenset[DocumentStatus]]] = MappingProxyType(
    {
        _S.RECEIVED: frozenset({_S.TEXT_READY, _S.FAILED}),
        _S.TEXT_READY: frozenset({_S.CLASSIFIED, _S.NEEDS_REVIEW, _S.FAILED}),
        _S.CLASSIFIED: frozenset({_S.EXTRACTED, _S.NEEDS_REVIEW, _S.FAILED}),
        _S.EXTRACTED: frozenset({_S.APPROVED, _S.NEEDS_REVIEW, _S.FAILED}),
        # A person approves (optionally with corrections), rejects (with a reason) or
        # picks the document type by hand, which resumes processing at extraction.
        _S.NEEDS_REVIEW: frozenset({_S.APPROVED, _S.REJECTED, _S.CLASSIFIED}),
        _S.APPROVED: frozenset({_S.EXPORTED, _S.FAILED}),
        # "Retry" puts the document back into the input status of its failed stage; a
        # person may also reject it (e.g. a corrupt file that no retry can fix).
        _S.FAILED: frozenset({*STAGE_INPUT.values(), _S.REJECTED}),
        _S.REJECTED: frozenset(),
        _S.EXPORTED: frozenset(),
    }
)

# No transition leaves these.
TERMINAL_STATUSES: Final = frozenset(status for status, to in TRANSITIONS.items() if not to)


def can_transition(current: DocumentStatus, new: DocumentStatus) -> bool:
    """Whether a document in `current` may be moved to `new`."""
    return new in TRANSITIONS[current]


def next_stage(status: DocumentStatus, *, has_exporter: bool = False) -> Stage | None:
    """The stage that processes a document in `status`, or None when no stage does.

    APPROVED documents go to `export` only when their type has an exporter (invoices,
    from stage 6); otherwise APPROVED is final and this returns None.
    """
    for stage, expected in STAGE_INPUT.items():
        if expected is status:
            if stage is Stage.EXPORT and not has_exporter:
                return None
            return stage
    return None


def is_stage_success(stage: Stage, status: DocumentStatus) -> bool:
    """Whether `status` is a valid result of a successful run of `stage`."""
    return status in STAGE_SUCCESS[stage]


def retry_status(failed_stage: Stage) -> DocumentStatus:
    """The status a FAILED document returns to when a person retries it."""
    return STAGE_INPUT[failed_stage]


def _check_tables() -> None:
    """Fail at import if the tables above contradict each other."""
    for stage in Stage:
        source = STAGE_INPUT[stage]
        if STAGE_OUTPUT[stage] not in STAGE_SUCCESS[stage]:
            raise AssertionError(f"{stage}: STAGE_OUTPUT is not in STAGE_SUCCESS")
        for target in (*STAGE_SUCCESS[stage], DocumentStatus.FAILED):
            if not can_transition(source, target):
                raise AssertionError(f"{stage}: {source} -> {target} is not in TRANSITIONS")
    if set(TRANSITIONS) != set(DocumentStatus):
        raise AssertionError("TRANSITIONS must list every status")


_check_tables()
