"""Rule results for data a person approved, and findings in the API's shape.

Two jobs, shared by REST (`POST /validate`, `POST /approve`) and GraphQL:

- `final_findings`: the validate-stage rules re-run on corrected data, with one field
  state per non-null leaf (`rule_failed` when a failed finding points at it, otherwise
  `confirmed`: a person typed or checked every value). Approving stores exactly these
  rows with target `final`; validating returns them without storing.
- `finding_view`, `field_state_view`, `result_view`: rows (stored `ValidationResult`s
  or unsaved `Finding`s) -> what the API returns (`Finding`, `FieldStateEntry`,
  `ValidationResult` in the contract), with camelCase paths and `params` verbatim.

`field_state_view` is the one place that turns a field-state row into a
`FieldStateEntry`. The grounding evidence of contract 1.2 (`basis`, `start`, `end`,
`rule`) is read from the row's `params`, so the richer field-state rows of the grounding
stage plug in without changes here.
"""

import dataclasses
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any, Final, Protocol

from digital_mailroom.api.schemas import camel_path
from digital_mailroom.domain.document import FieldState
from digital_mailroom.domain.status import Stage
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.pipeline.contracts import FIELD_STATE, Finding
from digital_mailroom.pipeline.stages.validate import leaf_paths, rule_findings

# Keys of a field-state row's `params` that carry its grounding evidence (contract 1.2).
BASIS_PARAM: Final = "basis"
START_PARAM: Final = "start"
END_PARAM: Final = "end"
RULE_PARAM: Final = "rule"
BASIS_RULE: Final = "rule"


class FindingRecord(Protocol):
    """A finding as stored (`db.models.ValidationResult`) or about to be (`Finding`)."""

    @property
    def code(self) -> str: ...
    @property
    def kind(self) -> str | None: ...
    @property
    def field(self) -> str | None: ...
    @property
    def passed(self) -> bool: ...
    @property
    def params(self) -> Mapping[str, Any]: ...
    @property
    def field_state(self) -> FieldState | None: ...


# ------------------------------------------------------------------ final findings


def final_field_states(data: Mapping[str, Any], rules: Sequence[Finding]) -> list[Finding]:
    """One field-state finding per non-null leaf of corrected `data` (snake_case paths)."""
    failed: dict[str, str] = {}
    for finding in rules:
        if not finding.passed and finding.field is not None:
            failed.setdefault(finding.field, finding.code)
    states: list[Finding] = []
    for path in leaf_paths(data):
        rule = failed.get(path)
        if rule is None:
            states.append(
                Finding(code=FIELD_STATE, passed=True, field=path, field_state=FieldState.CONFIRMED)
            )
        else:
            states.append(
                Finding(
                    code=FIELD_STATE,
                    passed=False,
                    field=path,
                    field_state=FieldState.RULE_FAILED,
                    params={BASIS_PARAM: BASIS_RULE, RULE_PARAM: rule},
                )
            )
    return states


def final_findings(
    invoice: Invoice,
    *,
    reference_date: date,
    duplicates: Sequence[uuid.UUID],
    additional_findings: Sequence[Finding] = (),
) -> tuple[list[Finding], list[Finding]]:
    """`(rule findings, field states)` of a corrected invoice, as the validate stage
    writes them: every rule's problems, then one passed finding per rule that held."""
    rules = rule_findings(invoice, reference_date=reference_date, duplicates=duplicates)
    rules.extend(additional_findings)
    return rules, final_field_states(invoice.model_dump(mode="json"), rules)


# ----------------------------------------------------------------------- API shapes


@dataclasses.dataclass(frozen=True, slots=True)
class FindingView:
    """GraphQL `Finding` / REST `RuleFinding`."""

    code: str
    kind: str | None
    field: str | None  # camelCase path
    passed: bool
    params: dict[str, Any]  # verbatim (snake_case keys, string values)
    stage: Stage


@dataclasses.dataclass(frozen=True, slots=True)
class FieldStateView:
    """GraphQL `FieldStateEntry` / REST `RuleFieldState`."""

    path: str  # camelCase
    state: FieldState
    basis: str | None
    start: int | None
    end: int | None
    rule: str | None
    findings: tuple[FindingView, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class ResultView:
    """REST `ValidationResult`; also GraphQL `findings`+`fieldStates` of one target."""

    findings: tuple[FindingView, ...]
    field_states: tuple[FieldStateView, ...]


def finding_view(record: FindingRecord, stage: Stage) -> FindingView:
    return FindingView(
        code=record.code,
        kind=record.kind,
        field=camel_path(record.field) if record.field is not None else None,
        passed=record.passed,
        params=dict(record.params),
        stage=stage,
    )


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def field_state_view(record: FindingRecord, findings: Iterable[FindingView]) -> FieldStateView:
    """A field-state row as a `FieldStateEntry`, with the failed `findings` at its path.

    The grounding evidence comes from the row's `params` (`basis`, `start`, `end`,
    `rule`); a row without them (older rows, `uncertain` fields) has none.
    """
    if record.field is None or record.field_state is None:
        raise ValueError("not a field-state row")
    params = record.params
    basis = params.get(BASIS_PARAM)
    rule = params.get(RULE_PARAM)
    return FieldStateView(
        path=camel_path(record.field),
        state=record.field_state,
        basis=str(basis) if basis is not None else None,
        start=_int_or_none(params.get(START_PARAM)),
        end=_int_or_none(params.get(END_PARAM)),
        rule=str(rule) if rule is not None else None,
        findings=tuple(findings),
    )


def is_field_state(record: FindingRecord) -> bool:
    return record.code == FIELD_STATE


def result_view(records: Iterable[tuple[FindingRecord, Stage]]) -> ResultView:
    """Findings and field states of one target, in the order given (as stored).

    Each field state lists the failed findings whose `field` is its path.
    """
    ordered = list(records)
    findings = [
        finding_view(record, stage) for record, stage in ordered if not is_field_state(record)
    ]
    failed_at: dict[str, list[FindingView]] = {}
    for view in findings:
        if not view.passed and view.field is not None:
            failed_at.setdefault(view.field, []).append(view)
    states = []
    for record, _stage in ordered:
        if is_field_state(record) and record.field is not None and record.field_state is not None:
            path = camel_path(record.field)
            states.append(field_state_view(record, failed_at.get(path, ())))
    return ResultView(findings=tuple(findings), field_states=tuple(states))
