"""Validation of the registered types other than the invoice (trainee requests, e-mails).

`ValidateStage` routes a document here when its type is in `domain.registry` and is not
the invoice. The findings follow the invoice's (`validate.py`):

1. one row per rule: every problem `Finding(code, passed=False, kind, field, params,
   field_state=rule_failed)`, then `Finding(code, passed=True)` for each of the type's
   `rule_codes` without a problem. The rules are pure (`domain.rules.trainee_request`,
   `domain.rules.customer_email`); the trainee lookups come from `ctx.lookups`;
2. one `field_state` row per extracted leaf field, by the registry's field kinds:
   - a field a failed rule points at: `rule_failed`;
   - a `model_judgement` field (a request kind, a category, a summary): `model_judgement`
     (guarded only by its code list and the rules);
   - a groundable field found in the source text (`ground_value`): `confirmed`, with
     `params.basis = source_text`;
   - otherwise `confirmed` when a passed rule vouches for it
     (`DocTypeSpec.rule_confirmed_fields`: a trainee matched against the `trainees`
     table), with `params.basis = rule`, else `uncertain`. Without source text (an image
     before OCR) only the rules can confirm a field.

APPROVED when every finding passed and the type allows auto-approval; `final` is then a
copy of `extracted`. Otherwise NEEDS_REVIEW.

Grounding here is deliberately small (exact text after normalising case, whitespace and
dashes; whole tokens for identifiers and addresses; the usual Polish spellings of a
date). It stands in until the per-kind normalisers of `extraction.grounding` (stage 3)
take the registry's field kinds; values shorter than `SHORT_VALUE_LENGTH` letters and
digits are never grounded, since they would be found by chance.
"""

import asyncio
import re
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from datetime import date
from typing import Any, Final

import pydantic

from digital_mailroom.domain.document import ContentKind, DocType, FieldState
from digital_mailroom.domain.registry import DocTypeSpec, FieldKind, FieldSpec
from digital_mailroom.domain.rules.customer_email import customer_email_problems
from digital_mailroom.domain.rules.problems import RuleProblem
from digital_mailroom.domain.rules.trainee_request import trainee_request_problems
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.domain.types.customer_email import CustomerEmail
from digital_mailroom.domain.types.trainee_request import TraineeRequest
from digital_mailroom.pipeline.contracts import (
    FIELD_STATE,
    Advance,
    DocumentSnapshot,
    DocumentUpdates,
    Fail,
    Finding,
    Retry,
    StageContext,
    StageResult,
)
from digital_mailroom.pipeline.stages.codes import FILE_NOT_FOUND, INVALID_STAGE_INPUT
from digital_mailroom.pipeline.stages.text import email_header_values

SHORT_VALUE_LENGTH: Final = 4

# ------------------------------------------------------------------------ grounding

_DASHES: Final = re.compile("[\u2010-\u2015\u2212]")
_INVISIBLE: Final = re.compile("[\u00ad\u200b-\u200d\u2060\ufeff]")
_INDEX: Final = re.compile(r"\[\d+\]")
_MONTHS_GENITIVE: Final = (
    "stycznia",
    "lutego",
    "marca",
    "kwietnia",
    "maja",
    "czerwca",
    "lipca",
    "sierpnia",
    "września",
    "października",
    "listopada",
    "grudnia",
)


def normalise_text(text: str) -> str:
    """NFC, case folded, dashes as `-`, invisible characters dropped, spaces collapsed."""
    text = unicodedata.normalize("NFC", text)
    text = _INVISIBLE.sub("", _DASHES.sub("-", text))
    return " ".join(text.casefold().split())


def _date_spellings(value: date) -> list[str]:
    day, month, year = value.day, value.month, value.year
    spellings = {
        value.isoformat(),
        f"{day:02d}.{month:02d}.{year}",
        f"{day}.{month:02d}.{year}",
        f"{day}.{month}.{year}",
        f"{day:02d}-{month:02d}-{year}",
        f"{day:02d}/{month:02d}/{year}",
        f"{day} {_MONTHS_GENITIVE[month - 1]} {year}",
        f"{day:02d} {_MONTHS_GENITIVE[month - 1]} {year}",
    }
    return sorted(spellings)


def _token(pattern: str) -> re.Pattern[str]:
    """`pattern` as a whole token: not inside a longer word, number or address."""
    return re.compile(rf"(?<![\w@.+/-]){pattern}(?![\w@/-]|\.\w)")


def ground_value(value: Any, kind: FieldKind, source_text: str | None) -> bool:
    """Is `value` written in `source_text`? (See the module documentation.)"""
    if not source_text or value is None or kind is FieldKind.MODEL_JUDGEMENT:
        return False
    text = normalise_text(source_text)
    if kind is FieldKind.DATE:
        try:
            day = value if isinstance(value, date) else date.fromisoformat(str(value))
        except ValueError:
            return False
        return any(_token(re.escape(spelling)).search(text) for spelling in _date_spellings(day))
    wanted = normalise_text(str(value))
    if sum(char.isalnum() for char in wanted) < SHORT_VALUE_LENGTH:
        return False
    if kind in (FieldKind.IDENTIFIER, FieldKind.EMAIL):
        return _token(re.escape(wanted)).search(text) is not None
    if kind is FieldKind.NAME:
        words = wanted.split()
        return wanted in text or " ".join(reversed(words)) in text
    return wanted in text


# ------------------------------------------------------------------------- findings


def leaf_values(value: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    """`(path, value)` of the non-null leaves of JSON data (`lines[0].name`)."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield from leaf_values(item, f"{prefix}.{key}" if prefix else str(key))
    elif isinstance(value, list | tuple):
        for index, item in enumerate(value):
            yield from leaf_values(item, f"{prefix}[{index}]")
    elif value is not None:
        yield prefix, value


def field_spec(spec: DocTypeSpec, path: str) -> FieldSpec | None:
    return spec.fields.get(_INDEX.sub("[*]", path))


def rule_findings(problems: Sequence[RuleProblem], rule_codes: Sequence[str]) -> list[Finding]:
    """One finding per problem, then one passed finding per rule without problems."""
    failed = [
        Finding(
            code=str(problem.code),
            passed=False,
            kind=str(problem.kind),
            field=problem.field,
            params=dict(problem.params),
            field_state=FieldState.RULE_FAILED,
        )
        for problem in problems
    ]
    failed_codes = {finding.code for finding in failed}
    return failed + [
        Finding(code=code, passed=True) for code in rule_codes if code not in failed_codes
    ]


def field_state_findings(
    extracted: Mapping[str, Any],
    rules: Sequence[Finding],
    spec: DocTypeSpec,
    source_text: str | None,
    *,
    email_headers: Mapping[str, str | None] | None = None,
) -> list[Finding]:
    """One `field_state` finding per extracted leaf field (see the module documentation)."""
    passed = {finding.code for finding in rules if finding.passed}
    vouched = {
        path: code
        for code, paths in spec.rule_confirmed_fields.items()
        if code in passed
        for path in paths
    }
    failed = {
        finding.field: finding.code
        for finding in reversed(rules)
        if not finding.passed and finding.field is not None
    }
    findings: list[Finding] = []
    for path, value in leaf_values(extracted):
        field = field_spec(spec, path)
        params: dict[str, str] = {}
        if path in failed:
            state, params = FieldState.RULE_FAILED, {"basis": "rule", "rule": failed[path]}
        elif field is not None and not field.groundable:
            state = FieldState.MODEL_JUDGEMENT
        elif email_headers is not None and path in ("sender", "subject"):
            header = email_headers.get(path)
            if header is not None and normalise_text(str(value)) == normalise_text(header):
                state, params = FieldState.CONFIRMED, {"basis": "source_text"}
            else:
                state = FieldState.UNCERTAIN
        elif field is not None and ground_value(value, field.kind, source_text):
            state, params = FieldState.CONFIRMED, {"basis": "source_text"}
        elif path in vouched:
            state, params = FieldState.CONFIRMED, {"basis": "rule", "rule": vouched[path]}
        else:
            state = FieldState.UNCERTAIN
        findings.append(
            Finding(
                code=FIELD_STATE,
                passed=state in (FieldState.CONFIRMED, FieldState.MODEL_JUDGEMENT),
                field=path,
                params=params,
                field_state=state,
            )
        )
    subject = email_headers.get("subject", "") if email_headers is not None else ""
    if extracted.get("subject") is None and (subject is None or subject.strip()):
        findings.append(
            Finding(
                code=FIELD_STATE, passed=False, field="subject", field_state=FieldState.UNCERTAIN
            )
        )
    return findings


# --------------------------------------------------------------------------- stage


async def _problems(
    ctx: StageContext, document: DocumentSnapshot, record: pydantic.BaseModel
) -> list[RuleProblem]:
    if isinstance(record, TraineeRequest):
        enrolments = await ctx.lookups.trainee_enrolments(trainee_number=record.trainee_number)
        course_known = await ctx.lookups.course_known(course_code=record.course_code)
        return trainee_request_problems(
            record,
            reference_date=document.reference_date,
            enrolments=enrolments,
            course_known=course_known,
        )
    if isinstance(record, CustomerEmail):
        return customer_email_problems(record, reference_date=document.reference_date)
    raise TypeError(f"no rules for {type(record).__name__}")


VALIDATED_TYPES: Final = frozenset({DocType.TRAINEE_REQUEST, DocType.CUSTOMER_EMAIL})


async def validate_record(
    ctx: StageContext, document: DocumentSnapshot, spec: DocTypeSpec
) -> StageResult:
    """The validate stage for a registered non-invoice type (`VALIDATED_TYPES`)."""
    if document.extracted is None:
        return Fail(INVALID_STAGE_INPUT, "validate: the document has no extracted data")
    try:
        record = spec.model.model_validate(dict(document.extracted))
    except pydantic.ValidationError as error:
        return Fail(
            INVALID_STAGE_INPUT,
            f"validate: extracted data is not a {spec.doc_type.value} "
            f"({error.error_count()} errors)",
        )
    rules = rule_findings(await _problems(ctx, document, record), spec.rule_codes)
    headers = None
    if isinstance(record, CustomerEmail) and document.content_kind is ContentKind.EMAIL:
        try:
            data = await asyncio.to_thread(document.file_path(ctx.data_dir).read_bytes)
        except FileNotFoundError:
            return Retry(FILE_NOT_FOUND, f"stored file not found: {document.stored_path}")
        headers = await asyncio.to_thread(email_header_values, data)
    fields = field_state_findings(
        record.model_dump(mode="json"), rules, spec, document.source_text, email_headers=headers
    )
    findings = (*rules, *fields)
    if spec.auto_approve and all(finding.passed for finding in findings):
        return Advance(
            DocumentStatus.APPROVED,
            updates=DocumentUpdates(final=dict(document.extracted)),
            findings=findings,
        )
    return Advance(DocumentStatus.NEEDS_REVIEW, findings=findings)
