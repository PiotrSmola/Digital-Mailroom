import itertools

import pytest

from digital_mailroom.domain.status import (
    STAGE_INPUT,
    TERMINAL_STATUSES,
    DocumentStatus,
    Stage,
    can_transition,
    is_stage_success,
    next_stage,
    retry_status,
)

S = DocumentStatus


def test_the_happy_path_is_allowed_step_by_step() -> None:
    path = [S.RECEIVED, S.TEXT_READY, S.CLASSIFIED, S.EXTRACTED, S.APPROVED, S.EXPORTED]
    for current, new in itertools.pairwise(path):
        assert can_transition(current, new), (current, new)


def test_skipping_a_stage_or_going_back_is_not_allowed() -> None:
    assert not can_transition(S.RECEIVED, S.CLASSIFIED)
    assert not can_transition(S.EXTRACTED, S.TEXT_READY)
    assert not can_transition(S.APPROVED, S.NEEDS_REVIEW)


def test_terminal_statuses() -> None:
    assert frozenset({S.REJECTED, S.EXPORTED}) == TERMINAL_STATUSES


@pytest.mark.parametrize("stage", list(Stage))
def test_failed_resumes_at_the_input_of_the_failed_stage(stage: Stage) -> None:
    assert retry_status(stage) is STAGE_INPUT[stage]
    assert can_transition(S.FAILED, retry_status(stage))


def test_next_stage_follows_the_input_table_and_export_needs_an_exporter() -> None:
    assert next_stage(S.RECEIVED) is Stage.TEXT
    assert next_stage(S.EXTRACTED) is Stage.VALIDATE
    assert next_stage(S.APPROVED) is None
    assert next_stage(S.APPROVED, has_exporter=True) is Stage.EXPORT
    assert next_stage(S.NEEDS_REVIEW) is None
    assert next_stage(S.FAILED) is None


def test_stage_success_statuses() -> None:
    assert is_stage_success(Stage.VALIDATE, S.NEEDS_REVIEW)
    assert is_stage_success(Stage.CLASSIFY, S.NEEDS_REVIEW)
    assert not is_stage_success(Stage.TEXT, S.NEEDS_REVIEW)
    assert not is_stage_success(Stage.TEXT, S.CLASSIFIED)
