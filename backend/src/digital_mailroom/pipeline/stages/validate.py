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
   - anything else is grounded in the source text (`extraction.grounding`: the PDF text
     layer, the e-mail body, the OCR text of an image): found there -> `confirmed`, not
     found -> `uncertain`; a field that is not in a text by nature -> `model_judgement`.
     A rule can still confirm an ungrounded field: an identifier whose checksum passed
     (`RULE_CONFIRMED_FIELDS`), and a short value (a quantity `1`, a rate `23`, `0,00`)
     that a passed arithmetic rule ties to grounded values of the same row or sum
     (`_arithmetic_groups`; a line's value only when the line's name was found, and
     never a `zw` / `0 KR` rate, which the VAT arithmetic cannot tell apart). No rule
     vouches for a `contradicted` value: one printed in another role's place (the
     buyer's NIP read as the seller's, another row's quantity). Without source text
     nothing is grounded: such a document (an image Tesseract could not read) always
     goes to a person. Bank accounts require source evidence. A labeled payment form or
     account missing from the extraction is marked uncertain.

   The `params` of a field-state row say why: `basis` = `xml`, `source_text` (with
   `start` and `end`, the evidence's character offsets in the source text) or `rule`
   (with `rule`, the code that vouched for it).

APPROVED when no finding failed (which includes "no uncertain field"); `final` is then a
copy of `extracted`. Otherwise NEEDS_REVIEW.

Trainee requests and customer e-mails go to `validate_records.validate_record` (their
rules, the registry's field kinds and the same finding shapes).
"""

import asyncio
import re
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
from digital_mailroom.domain.types.invoice import Invoice, VatRate
from digital_mailroom.extraction.grounding import Grounding, ground_fields, leaf_values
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
        InvoiceRule.BUYER_ORGANIZATION.value: ("buyer.nip",),
    }
)
RULE_CODES: Final = (
    *(check.value for check in ConsistencyCheck),
    *(rule.value for rule in InvoiceRule),
)
_LINE_PREFIX: Final = re.compile(r"lines\[\d+\]")


def leaf_paths(value: Any, prefix: str = "") -> Iterator[str]:
    """Paths of the non-null leaves of JSON data: `number`, `seller.nip`, `lines[0].name`."""
    for path, _ in leaf_values(value, prefix):
        yield path


def _computed_rate(code: Any) -> bool:
    """A rate the VAT arithmetic depends on: a percentage above 0. For `zw` and `0 KR`
    the VAT is 0 either way, so the rate-totals rule cannot tell one from the other (an
    exempt invoice read as `0 KR`): such a rate is confirmed only by its own printing."""
    try:
        percent = VatRate(code).percent
    except ValueError:
        return False
    return percent is not None and percent > 0


def _arithmetic_groups(extracted: Mapping[str, Any]) -> Iterator[tuple[str, str | None, list[str]]]:
    """`(rule code, failed field that breaks the group or None, member paths)`: the
    values one passed arithmetic rule ties together. A short member of a group is
    confirmed when every long member is grounded (the rule then fixes its value)."""
    lines = extracted.get("lines") or []
    for index, line in enumerate(lines):
        if line.get("quantity") is not None and line.get("unit_net_price") is not None:
            prefix = f"lines[{index}]"
            yield (
                ConsistencyCheck.LINE_NET_VALUE.value,
                f"{prefix}.net_value",
                [f"{prefix}.quantity", f"{prefix}.unit_net_price", f"{prefix}.net_value"],
            )
    for index, row in enumerate(extracted.get("rate_totals") or []):
        prefix = f"rate_totals[{index}]"
        computed = _computed_rate(row.get("rate"))
        members = [f"{prefix}.rate"] if computed else []
        members += [f"{prefix}.net", f"{prefix}.vat"]
        for number, line in enumerate(lines):
            if line.get("vat_rate") == row.get("rate"):
                if computed:
                    members.append(f"lines[{number}].vat_rate")
                members.append(f"lines[{number}].net_value")
        yield ConsistencyCheck.RATE_TOTALS.value, None, members
    yield ConsistencyCheck.TOTALS.value, None, ["total_net", "total_vat", "total_gross"]
    yield (
        ConsistencyCheck.LINE_POSITIONS.value,
        None,
        [f"lines[{index}].position" for index in range(len(lines))],
    )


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
    extracted: Mapping[str, Any],
    rules: list[Finding],
    *,
    from_xml: bool,
    groundings: Mapping[str, Grounding] | None = None,
) -> list[Finding]:
    """One aggregated `field_state` finding per extracted leaf field (see the module
    documentation). `groundings` (from `extraction.grounding.ground_fields`) decide the
    fields of a non-XML document; a field without one is `uncertain`."""
    states: dict[str, FieldState] = {}
    params: dict[str, dict[str, str]] = {}
    groundings = groundings or {}
    for path in dict.fromkeys((*leaf_paths(extracted), *groundings)):
        grounding = groundings.get(path)
        if from_xml:
            states[path], params[path] = FieldState.CONFIRMED, {"basis": "xml"}
        elif grounding is not None and not grounding.groundable:
            states[path], params[path] = FieldState.MODEL_JUDGEMENT, {}
        elif grounding is not None and grounding.grounded:
            states[path] = FieldState.CONFIRMED
            params[path] = {"basis": "source_text"}
            if grounding.evidence is not None:
                params[path] |= {
                    "start": str(grounding.evidence.start),
                    "end": str(grounding.evidence.end),
                }
        else:
            states[path], params[path] = FieldState.UNCERTAIN, {}

    def vouch(path: str, code: str) -> None:
        grounding = groundings.get(path)
        if grounding is not None and grounding.contradicted:
            return  # printed, but in another role's place: a passed rule does not fix that
        if states.get(path) is FieldState.UNCERTAIN:
            states[path], params[path] = FieldState.CONFIRMED, {"basis": "rule", "rule": code}

    def in_its_row(path: str) -> bool:
        """A line's value is tied to the line only when the line's name was found:
        otherwise the arithmetic may hold for another row's values."""
        row = _LINE_PREFIX.match(path)
        if row is None or path.endswith(".position"):
            return True  # positions: the positions rule checks their sequence alone
        name = groundings.get(f"{row.group()}.name")
        return name is not None and name.grounded

    passed = {finding.code for finding in rules if finding.passed}
    failed_fields = {(f.code, f.field) for f in rules if not f.passed}
    for finding in rules:
        if finding.passed:
            for path in RULE_CONFIRMED_FIELDS.get(finding.code, ()):
                vouch(path, finding.code)
    if not from_xml:
        for code, breaker, members in _arithmetic_groups(extracted):
            if code not in passed and (breaker is None or (code, breaker) in failed_fields):
                continue
            present = [path for path in members if path in states]
            short = [p for p in present if (g := groundings.get(p)) is not None and g.short]
            long = [path for path in present if path not in short]
            if all(states[path] is FieldState.CONFIRMED for path in long) and (
                long or code == ConsistencyCheck.LINE_POSITIONS.value
            ):
                for path in short:
                    if in_its_row(path):
                        vouch(path, code)
    for finding in rules:
        target = finding.field
        if not finding.passed and target is not None and target in states:
            states[target] = FieldState.RULE_FAILED  # the highest precedence
            params[target] = {"basis": "rule", "rule": finding.code}
    # A field a rule vouched for but another rule failed stays failed (precedence above).
    return [
        Finding(
            code=FIELD_STATE,
            passed=state in (FieldState.CONFIRMED, FieldState.MODEL_JUDGEMENT),
            field=path,
            params=params[path],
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
        from_xml = document.content_kind is ContentKind.XML
        groundings = None
        if not from_xml:
            groundings = await asyncio.to_thread(
                ground_fields,
                extracted,
                document.source_text,
                ocr=document.content_kind is ContentKind.IMAGE,
                require_printed_payment=True,
            )
        # `bank_account_changed` (failed) or `new_supplier_account` (passed, informational).
        account = await ctx.lookups.invoice_account_warning(invoice, exclude=document.id)
        if account is not None:
            rules.append(account)
        fields = field_state_findings(extracted, rules, from_xml=from_xml, groundings=groundings)
        findings = (*rules, *fields)
        if all(finding.passed for finding in findings):
            return Advance(
                DocumentStatus.APPROVED,
                updates=DocumentUpdates(final=dict(document.extracted)),
                findings=findings,
            )
        return Advance(DocumentStatus.NEEDS_REVIEW, findings=findings)
