"""Stage 2 foundation, QA: the document status machine, checked exhaustively.

The expected tables below are written out independently of `domain.status` (from the
module docstring and the plan), so a silent edit of the production table fails here.
"""

import itertools

import pytest

from digital_mailroom.domain.status import (
    STAGE_INPUT,
    STAGE_OUTPUT,
    STAGE_SUCCESS,
    TERMINAL_STATUSES,
    TRANSITIONS,
    DocumentStatus,
    Stage,
    can_transition,
    is_stage_success,
    next_stage,
    retry_status,
)

S = DocumentStatus

EXPECTED_ALLOWED: dict[DocumentStatus, set[DocumentStatus]] = {
    S.RECEIVED: {S.TEXT_READY, S.FAILED},
    S.TEXT_READY: {S.CLASSIFIED, S.NEEDS_REVIEW, S.FAILED},
    S.CLASSIFIED: {S.EXTRACTED, S.NEEDS_REVIEW, S.FAILED},
    S.EXTRACTED: {S.APPROVED, S.NEEDS_REVIEW, S.FAILED},
    S.NEEDS_REVIEW: {S.APPROVED, S.REJECTED, S.CLASSIFIED},
    S.APPROVED: {S.EXPORTED, S.FAILED},
    # "retry" resumes at the input status of the failed stage
    # Retry into a stage input, or a person rejects it (stage 4, e.g. a corrupt file).
    S.FAILED: {S.RECEIVED, S.TEXT_READY, S.CLASSIFIED, S.EXTRACTED, S.APPROVED, S.REJECTED},
    S.REJECTED: set(),
    S.EXPORTED: set(),
}

EXPECTED_INPUT: dict[Stage, DocumentStatus] = {
    Stage.TEXT: S.RECEIVED,
    Stage.CLASSIFY: S.TEXT_READY,
    Stage.EXTRACT: S.CLASSIFIED,
    Stage.VALIDATE: S.EXTRACTED,
    Stage.EXPORT: S.APPROVED,
}

EXPECTED_SUCCESS: dict[Stage, set[DocumentStatus]] = {
    Stage.TEXT: {S.TEXT_READY},
    Stage.CLASSIFY: {S.CLASSIFIED, S.NEEDS_REVIEW},
    Stage.EXTRACT: {S.EXTRACTED, S.NEEDS_REVIEW},
    Stage.VALIDATE: {S.APPROVED, S.NEEDS_REVIEW},
    Stage.EXPORT: {S.EXPORTED},
}


def test_the_enums_have_exactly_the_documented_members() -> None:
    assert {s.value for s in DocumentStatus} == {
        "RECEIVED",
        "TEXT_READY",
        "CLASSIFIED",
        "EXTRACTED",
        "NEEDS_REVIEW",
        "APPROVED",
        "REJECTED",
        "EXPORTED",
        "FAILED",
    }
    assert [s.value for s in Stage] == ["text", "classify", "extract", "validate", "export"]


@pytest.mark.parametrize(
    ("current", "new"),
    list(itertools.product(DocumentStatus, DocumentStatus)),
    ids=lambda s: s.value,
)
def test_every_pair_of_statuses_is_allowed_exactly_when_the_table_says(
    current: DocumentStatus, new: DocumentStatus
) -> None:
    assert can_transition(current, new) is (new in EXPECTED_ALLOWED[current])


def test_no_status_may_transition_to_itself() -> None:
    assert not any(can_transition(s, s) for s in DocumentStatus)


def test_the_production_table_equals_the_documented_one() -> None:
    assert {k: set(v) for k, v in TRANSITIONS.items()} == EXPECTED_ALLOWED
    assert set(TRANSITIONS) == set(DocumentStatus)
    assert sum(len(v) for v in EXPECTED_ALLOWED.values()) == 22


def test_the_stage_tables_equal_the_documented_ones() -> None:
    assert dict(STAGE_INPUT) == EXPECTED_INPUT
    assert {k: set(v) for k, v in STAGE_SUCCESS.items()} == EXPECTED_SUCCESS
    assert STAGE_OUTPUT == {
        Stage.TEXT: S.TEXT_READY,
        Stage.CLASSIFY: S.CLASSIFIED,
        Stage.EXTRACT: S.EXTRACTED,
        Stage.VALIDATE: S.APPROVED,
        Stage.EXPORT: S.EXPORTED,
    }


def test_the_tables_are_read_only() -> None:
    with pytest.raises(TypeError):
        TRANSITIONS[S.RECEIVED] = frozenset()  # type: ignore[index]
    with pytest.raises(TypeError):
        STAGE_INPUT[Stage.TEXT] = S.FAILED  # type: ignore[index]
    with pytest.raises(AttributeError):
        TRANSITIONS[S.RECEIVED].add(S.EXPORTED)  # type: ignore[attr-defined]


@pytest.mark.parametrize("status", list(DocumentStatus), ids=lambda s: s.value)
def test_terminal_statuses_are_exactly_those_without_exits(status: DocumentStatus) -> None:
    assert (status in TERMINAL_STATUSES) is (status in {S.REJECTED, S.EXPORTED})
    assert (status in TERMINAL_STATUSES) is (not EXPECTED_ALLOWED[status])


@pytest.mark.parametrize("has_exporter", [False, True])
@pytest.mark.parametrize("status", list(DocumentStatus), ids=lambda s: s.value)
def test_next_stage_for_every_status(status: DocumentStatus, has_exporter: bool) -> None:
    by_status = {v: k for k, v in EXPECTED_INPUT.items()}
    expected = by_status.get(status)
    if expected is Stage.EXPORT and not has_exporter:
        expected = None
    assert next_stage(status, has_exporter=has_exporter) is expected


def test_next_stage_defaults_to_no_exporter() -> None:
    assert next_stage(S.APPROVED) is None
    assert next_stage(S.APPROVED, has_exporter=True) is Stage.EXPORT


@pytest.mark.parametrize("stage", list(Stage), ids=lambda s: s.value)
def test_retry_status_is_the_input_of_the_stage_and_is_a_legal_exit_from_failed(
    stage: Stage,
) -> None:
    assert retry_status(stage) is EXPECTED_INPUT[stage]
    assert can_transition(S.FAILED, retry_status(stage))
    # and the stage that the document then goes to is the one that failed
    assert next_stage(retry_status(stage), has_exporter=True) is stage


@pytest.mark.parametrize(
    ("stage", "status"),
    list(itertools.product(Stage, DocumentStatus)),
    ids=lambda s: s.value,
)
def test_is_stage_success_over_the_whole_product(stage: Stage, status: DocumentStatus) -> None:
    assert is_stage_success(stage, status) is (status in EXPECTED_SUCCESS[stage])


@pytest.mark.parametrize("stage", list(Stage), ids=lambda s: s.value)
def test_every_stage_success_and_failure_is_a_legal_transition_from_its_input(
    stage: Stage,
) -> None:
    source = STAGE_INPUT[stage]
    assert can_transition(source, S.FAILED)
    for target in STAGE_SUCCESS[stage]:
        assert can_transition(source, target)


def test_every_non_terminal_status_can_make_progress() -> None:
    # No dead ends except the two terminal statuses.
    for status in DocumentStatus:
        if status not in TERMINAL_STATUSES:
            assert TRANSITIONS[status]


def test_a_document_leaves_failed_only_through_a_stage_input_or_a_rejection() -> None:
    # FAILED goes back through a stage input (retry) or is rejected by a person; never
    # straight to review, approval by a stage, or export.
    for target in (S.NEEDS_REVIEW, S.EXPORTED, S.FAILED):
        assert not can_transition(S.FAILED, target)
    assert can_transition(S.FAILED, S.REJECTED)
