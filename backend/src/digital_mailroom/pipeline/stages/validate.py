"""Stage `validate`: rules and field states decide (EXTRACTED -> APPROVED | NEEDS_REVIEW).

Findings, in this order:

1. one row per rule: the consistency checks (`domain.rules.consistency`, 1-grosz
   tolerance) and the invoice rules (`domain.rules.invoice`: buyer is the organisation,
   issue date not after the reference date, duplicate). A passed rule is
   `Finding(code, passed=True)`; each problem is `Finding(code, passed=False, kind, field,
   params, field_state=rule_failed)`;
2. one `field_state` row per extracted field (leaf path such as `lines[0].net_value`;
   absent optional values have none), aggregated with the precedence
   rule_failed > uncertain > confirmed:
   - a field a failed rule points at: `rule_failed`;
   - KSeF XML: every other field `confirmed` (the XML is the document itself);
   - anything else: `confirmed` only when a passed rule vouches for it (the identifiers
     in `RULE_CONFIRMED_FIELDS`), otherwise `uncertain`. Grounding values in the source
     text is stage 3, so in stage 2 PDFs and images always end in NEEDS_REVIEW.

APPROVED when no finding failed (which includes "no uncertain field"); `final` is then a
copy of `extracted`. Otherwise NEEDS_REVIEW.

Trainee requests and customer e-mails go to `validate_records.validate_record` (their
rules, the registry's field kinds and the same finding shapes).
"""

import uuid
from collections.abc import Iterator, Mapping, Sequence
from datetime import date
from types import MappingProxyType
from typing import Any, Final

import pydantic

from digital_mailroom.domain.document import ContentKind, DocType, FieldState
from digital_mailroom.domain.registry import spec_for
from digital_mailroom.domain.rules.consistency import ConsistencyCheck, consistency_problems
from digital_mailroom.domain.rules.invoice import InvoiceRule, invoice_rule_problems
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.pipeline.contracts import (
    FIELD_STATE,
    Advance,
    DocumentSnapshot,
    DocumentUpdates,
    Fail,
    Finding,
    StageContext,
    StageResult,
)
from digital_mailroom.pipeline.stages.codes import INVALID_STAGE_INPUT
from digital_mailroom.pipeline.stages.extract import no_extractor_for_type
from digital_mailroom.pipeline.stages.validate_records import VALIDATED_TYPES, validate_record

# Fields a passed rule vouches for even without grounding: identifiers whose checksum (or
# exact expected value) a wrong reading would almost never pass.
RULE_CONFIRMED_FIELDS: Final[Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {
        ConsistencyCheck.SELLER_NIP.value: ("seller.nip",),
        ConsistencyCheck.BUYER_NIP.value: ("buyer.nip",),
        ConsistencyCheck.BANK_ACCOUNT.value: ("payment.bank_account",),
        InvoiceRule.BUYER_ORGANIZATION.value: ("buyer.nip",),
    }
)
# Higher wins when several sources speak about one field.
_PRECEDENCE: Final = {
    FieldState.CONFIRMED: 0,
    FieldState.MODEL_JUDGEMENT: 0,
    FieldState.UNCERTAIN: 1,
    FieldState.RULE_FAILED: 2,
}
RULE_CODES: Final = (
    *(check.value for check in ConsistencyCheck),
    *(rule.value for rule in InvoiceRule),
)


def leaf_paths(value: Any, prefix: str = "") -> Iterator[str]:
    """Paths of the non-null leaves of JSON data: `number`, `seller.nip`, `lines[0].name`."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield from leaf_paths(item, f"{prefix}.{key}" if prefix else str(key))
    elif isinstance(value, list | tuple):
        for index, item in enumerate(value):
            yield from leaf_paths(item, f"{prefix}[{index}]")
    elif value is not None:
        yield prefix


def rule_findings(
    invoice: Invoice, *, reference_date: date, duplicates: Sequence[uuid.UUID]
) -> list[Finding]:
    """One finding per rule problem, then one passed finding per rule without problems."""
    failed: list[Finding] = []
    for problem in consistency_problems(invoice):
        failed.append(
            Finding(
                code=problem.code.value,
                passed=False,
                kind=problem.kind.value,
                field=problem.field,
                params=dict(problem.params),
                field_state=FieldState.RULE_FAILED,
            )
        )
    for rule_problem in invoice_rule_problems(
        invoice, reference_date=reference_date, duplicates=duplicates
    ):
        failed.append(
            Finding(
                code=rule_problem.code.value,
                passed=False,
                kind=rule_problem.kind.value,
                field=rule_problem.field,
                params=dict(rule_problem.params),
                field_state=FieldState.RULE_FAILED,
            )
        )
    failed_codes = {finding.code for finding in failed}
    passed = [Finding(code=code, passed=True) for code in RULE_CODES if code not in failed_codes]
    return failed + passed


def field_state_findings(
    extracted: Mapping[str, Any], rules: list[Finding], *, from_xml: bool
) -> list[Finding]:
    """One aggregated `field_state` finding per extracted leaf field."""
    base = FieldState.CONFIRMED if from_xml else FieldState.UNCERTAIN
    states = dict.fromkeys(leaf_paths(extracted), base)

    def raise_to(path: str, state: FieldState) -> None:
        if path in states and _PRECEDENCE[state] > _PRECEDENCE[states[path]]:
            states[path] = state

    for finding in rules:
        if finding.passed:
            for path in RULE_CONFIRMED_FIELDS.get(finding.code, ()):
                if path in states and states[path] is FieldState.UNCERTAIN:
                    states[path] = FieldState.CONFIRMED
    for finding in rules:
        if not finding.passed and finding.field is not None:
            raise_to(finding.field, FieldState.RULE_FAILED)
    # A field a rule vouched for but another rule failed stays failed (precedence above).
    return [
        Finding(
            code=FIELD_STATE,
            passed=state in (FieldState.CONFIRMED, FieldState.MODEL_JUDGEMENT),
            field=path,
            field_state=state,
        )
        for path, state in states.items()
    ]


class ValidateStage:
    async def __call__(self, ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        if document.doc_type in VALIDATED_TYPES:
            spec = spec_for(document.doc_type)
            if spec is not None:
                return await validate_record(ctx, document, spec)
        if document.doc_type is not DocType.INVOICE:
            return no_extractor_for_type(document.doc_type)
        if document.extracted is None:
            return Fail(INVALID_STAGE_INPUT, "validate: the document has no extracted data")
        try:
            invoice = Invoice.model_validate(dict(document.extracted))
        except pydantic.ValidationError as error:
            return Fail(
                INVALID_STAGE_INPUT,
                f"validate: extracted data is not an invoice ({error.error_count()} errors)",
            )
        duplicates = await ctx.lookups.invoice_duplicates(
            seller_nip=invoice.seller.nip, number=invoice.number, exclude=document.id
        )
        rules = rule_findings(
            invoice, reference_date=document.reference_date, duplicates=duplicates
        )
        extracted = invoice.model_dump(mode="json")
        fields = field_state_findings(
            extracted, rules, from_xml=document.content_kind is ContentKind.XML
        )
        findings = (*rules, *fields)
        if all(finding.passed for finding in findings):
            return Advance(
                DocumentStatus.APPROVED,
                updates=DocumentUpdates(final=dict(document.extracted)),
                findings=findings,
            )
        return Advance(DocumentStatus.NEEDS_REVIEW, findings=findings)
