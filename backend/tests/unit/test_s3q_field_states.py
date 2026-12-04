"""Property-style QA of field states (`pipeline.stages.validate.field_state_findings`).

Rules under test: precedence rule_failed > uncertain > confirmed; `params.basis` says why
(`xml`, `source_text` with offsets, `rule` with the rule code); a rule vouches only for
checksummed identifiers and for short values tied by a passed arithmetic rule to grounded
long values; XML is always confirmed; without source text only rule-vouched fields are
confirmed. Data: generated invoices rendered to PDF, their text layer as the source.
"""

import copy
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from digital_mailroom.config import Settings
from digital_mailroom.domain.document import ContentKind, DocType, FieldState
from digital_mailroom.domain.rules.trainee_request import TraineeEnrolment
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.extraction.grounding import ground_fields
from digital_mailroom.pipeline.contracts import (
    FIELD_STATE,
    Advance,
    DocumentSnapshot,
    Finding,
    StageContext,
)
from digital_mailroom.pipeline.stages.text import clean_text, pdf_text
from digital_mailroom.pipeline.stages.validate import (
    RULE_CODES,
    ValidateStage,
    field_state_findings,
    leaf_paths,
    rule_findings,
)
from digital_mailroom.tools.synth.records import (
    REFERENCE_DATE,
    generate_invoice_records,
    record_to_json,
)
from digital_mailroom.tools.synth.render_pdf import render_invoice_pdf

Doc = tuple[dict[str, Any], str]  # extracted data, PDF text layer


@pytest.fixture(scope="module")
def corpus() -> list[Doc]:
    docs: list[Doc] = []
    for seed in (20261101, 99):
        for record in generate_invoice_records(seed=seed, count=8):
            kind, text = pdf_text(render_invoice_pdf(record))
            assert kind == "text"
            data = record_to_json(record)
            data.pop("defects")
            docs.append((Invoice.model_validate(data).model_dump(mode="json"), clean_text(text)))
    return docs


def evaluate(
    extracted: dict[str, Any], text: str | None, *, from_xml: bool = False, ocr: bool = False
) -> dict[str, Finding]:
    invoice = Invoice.model_validate(extracted)
    dumped = invoice.model_dump(mode="json")
    rules = rule_findings(invoice, reference_date=REFERENCE_DATE, duplicates=[])
    groundings = None if from_xml else ground_fields(dumped, text, ocr=ocr)
    rows = field_state_findings(dumped, rules, from_xml=from_xml, groundings=groundings)
    assert [row.code for row in rows] == [FIELD_STATE] * len(rows)
    return {row.field or "": row for row in rows}


def failed_rules(extracted: dict[str, Any]) -> set[tuple[str, str | None]]:
    invoice = Invoice.model_validate(extracted)
    findings = rule_findings(invoice, reference_date=REFERENCE_DATE, duplicates=[])
    return {(f.code, f.field) for f in findings if not f.passed}


def mutated(data: dict[str, Any], **changes: Any) -> dict[str, Any]:
    result = copy.deepcopy(data)
    result.update(changes)
    return result


# -------------------------------------------------------------- the clean baseline


def test_a_clean_pdf_has_only_confirmed_fields_with_a_reason(corpus: list[Doc]) -> None:
    for data, text in corpus:
        assert failed_rules(data) == set()
        rows = evaluate(data, text)
        assert set(rows) == set(leaf_paths(data))
        for path, row in rows.items():
            assert row.field_state is FieldState.CONFIRMED, (path, data["number"])
            assert row.passed
            basis = row.params["basis"]
            assert basis in ("source_text", "rule")
            if basis == "source_text":
                start, end = int(row.params["start"]), int(row.params["end"])
                assert 0 <= start < end <= len(text)
            else:
                assert row.params["rule"] in RULE_CODES


def test_a_rule_vouches_only_for_identifiers_and_short_values(corpus: list[Doc]) -> None:
    identifiers = {"seller.nip", "buyer.nip", "payment.bank_account"}
    for data, text in corpus:
        groundings = ground_fields(data, text, ocr=False)
        # Take the text away piece by piece: every field that stays confirmed without
        # being grounded must be a checksummed identifier or a short value.
        for blanked in (None, "", "   \n ", text.split("\n")[0]):
            rows = evaluate(data, blanked)
            for path, row in rows.items():
                if row.params.get("basis") == "rule":
                    assert path in identifiers or groundings[path].short, (path, blanked)
                if row.params.get("basis") == "source_text":
                    assert blanked  # something to be found in


def test_without_source_text_only_rule_vouched_fields_are_confirmed(corpus: list[Doc]) -> None:
    for data, _ in corpus:
        for blank in (None, "", " \n\t "):
            rows = evaluate(data, blank)
            confirmed = {p for p, r in rows.items() if r.field_state is FieldState.CONFIRMED}
            assert {rows[p].params["basis"] for p in confirmed} <= {"rule"}
            assert {"seller.nip", "buyer.nip"} <= confirmed
            others = confirmed - {"seller.nip", "buyer.nip"}
            assert all(re.fullmatch(r"lines\[\d+\]\.position", p) for p in others), others
            unconfirmed = set(rows) - confirmed
            assert {rows[p].field_state for p in unconfirmed} == {FieldState.UNCERTAIN}
            assert {
                "number",
                "issue_date",
                "total_gross",
                "seller.name",
                "payment.bank_account",
            } <= unconfirmed


# ------------------------------------------------------------------------ precedence


def test_a_failed_rule_beats_grounding_and_vouching(corpus: list[Doc]) -> None:
    for data, text in corpus:
        # total_gross becomes another amount that is printed in the document: grounded,
        # but the totals rule fails on it.
        wrong = data["total_net"] if data["total_net"] != data["total_gross"] else None
        if wrong is None:
            continue
        broken = mutated(data, total_gross=wrong)
        assert ("totals", "total_gross") in failed_rules(broken)
        assert ground_fields(broken, text, ocr=False)["total_gross"].grounded
        rows = evaluate(broken, text)
        assert rows["total_gross"].field_state is FieldState.RULE_FAILED
        assert not rows["total_gross"].passed
        assert rows["total_gross"].params == {"basis": "rule", "rule": "totals"}
        failing = {p for p, r in rows.items() if r.field_state is FieldState.RULE_FAILED}
        assert failing == {field for _, field in failed_rules(broken) if field in rows}
        for path, row in rows.items():
            if path not in failing:
                assert row.field_state is FieldState.CONFIRMED, path


def test_a_rule_failed_identifier_is_not_vouched_for_by_another_rule(corpus: list[Doc]) -> None:
    data, text = corpus[0]
    other = "5260250274"  # a valid NIP that is not the organisation's
    buyer = {**data["buyer"], "nip": other}
    broken = mutated(data, buyer=buyer)
    problems = failed_rules(broken)
    assert ("buyer_organization", "buyer.nip") in problems
    assert ("buyer_nip", "buyer.nip") not in problems  # the checksum passes: it vouches
    row = evaluate(broken, text)["buyer.nip"]
    assert row.field_state is FieldState.RULE_FAILED
    assert row.params == {"basis": "rule", "rule": "buyer_organization"}


def test_an_ungrounded_value_with_no_rule_is_uncertain_and_nothing_else_changes(
    corpus: list[Doc],
) -> None:
    for data, text in corpus:
        broken = mutated(data, seller={**data["seller"], "address_line1": "ul. Zmyślona 99qq"})
        assert failed_rules(broken) == set()
        rows = evaluate(broken, text)
        assert rows["seller.address_line1"].field_state is FieldState.UNCERTAIN
        assert not rows["seller.address_line1"].passed
        assert rows["seller.address_line1"].params == {}
        assert {r.field_state for p, r in rows.items() if p != "seller.address_line1"} == {
            FieldState.CONFIRMED
        }


def test_precedence_order_with_all_three_states_at_once(corpus: list[Doc]) -> None:
    data, text = corpus[1]
    broken = mutated(
        data,
        total_gross=data["total_net"],
        place_of_issue="Zmyślonowo",
    )
    rows = evaluate(broken, text)
    states = {p: r.field_state for p, r in rows.items()}
    assert states["total_gross"] is FieldState.RULE_FAILED
    assert states["place_of_issue"] is FieldState.UNCERTAIN
    assert states["number"] is FieldState.CONFIRMED


def test_a_failed_arithmetic_rule_does_not_vouch_for_short_values(corpus: list[Doc]) -> None:
    """A short quantity that is not in its row is vouched for only while the line's
    arithmetic rule passes; with a net value that does not fit, it stays uncertain."""
    for data, text in corpus:
        index = next(
            (
                i
                for i, line in enumerate(data["lines"])
                if len(re.sub(r"\D", "", str(line["quantity"]))) < 4
            ),
            None,
        )
        if index is None:
            continue
        # Hide the quantity and the unit from the row: the text keeps no row for it.
        line = data["lines"][index]
        hidden = text.replace(line["name"], "ZZZ nieobecna pozycja")
        good = evaluate(data, hidden)[f"lines[{index}].quantity"]
        assert good.field_state in (FieldState.CONFIRMED, FieldState.UNCERTAIN)
        broken_lines = copy.deepcopy(data["lines"])
        broken_lines[index]["net_value"] = format_amount_plain(line["net_value"], 7)
        broken = mutated(data, lines=broken_lines)
        assert ("line_net_value", f"lines[{index}].net_value") in failed_rules(broken)
        rows = evaluate(broken, hidden)
        assert rows[f"lines[{index}].net_value"].field_state is FieldState.RULE_FAILED
        if good.params.get("basis") == "rule":
            assert rows[f"lines[{index}].quantity"].field_state is FieldState.UNCERTAIN
        return
    pytest.fail("no document has a short line quantity")


def format_amount_plain(value: str, add: int) -> str:
    from decimal import Decimal

    return str(Decimal(value) + add)


# ------------------------------------------------------------------------------- XML


def test_xml_is_always_confirmed_except_where_a_rule_failed(corpus: list[Doc]) -> None:
    for data, _ in corpus:
        rows = evaluate(data, None, from_xml=True)
        assert {r.field_state for r in rows.values()} == {FieldState.CONFIRMED}
        assert {r.params["basis"] for r in rows.values()} == {"xml"}
        broken = mutated(data, total_gross=format_amount_plain(data["total_gross"], 5))
        rows = evaluate(broken, "irrelevant text", from_xml=True)
        assert rows["total_gross"].field_state is FieldState.RULE_FAILED
        others = {p: r.field_state for p, r in rows.items() if p != "total_gross"}
        assert set(others.values()) == {FieldState.CONFIRMED}


# ------------------------------------------------------------------------ the stage


class NoDuplicates:
    async def invoice_supplier_findings(self, invoice: object, *, exclude: uuid.UUID) -> tuple[()]:
        return ()

    async def invoice_duplicates(
        self, *, seller_nip: str, number: str, exclude: uuid.UUID
    ) -> Sequence[uuid.UUID]:
        return []

    async def trainee_enrolments(self, *, trainee_number: str) -> Sequence[TraineeEnrolment]:
        return ()

    async def course_known(self, *, course_code: str) -> bool:
        return False


def snapshot(kind: ContentKind, text: str | None, extracted: dict[str, Any]) -> DocumentSnapshot:
    return DocumentSnapshot(
        id=uuid.uuid4(),
        sha256="0" * 64,
        original_filename="f",
        stored_path="documents/00/x",
        content_type="application/pdf",
        size_bytes=1,
        content_kind=kind,
        doc_type=DocType.INVOICE,
        department=None,
        status=DocumentStatus.EXTRACTED,
        source_text=text,
        extracted=extracted,
        final=None,
        reference_date=REFERENCE_DATE,
        version=3,
        created_at=datetime(2026, 11, 15, tzinfo=UTC),
    )


async def run_validate(
    tmp_path: Path, kind: ContentKind, text: str | None, extracted: dict[str, Any]
) -> Advance:
    settings = Settings(
        postgres_password=SecretStr("x"),
        rabbitmq_password=SecretStr("x"),
        jwt_secret=SecretStr("j" * 32),
        webhook_hmac_secret=SecretStr("w" * 32),
        data_dir=tmp_path,
    )
    ctx = StageContext(Stage.VALIDATE, 1, uuid.uuid4(), settings, NoDuplicates())
    result = await ValidateStage()(ctx, snapshot(kind, text, extracted))
    assert isinstance(result, Advance)
    return result


async def test_every_generated_pdf_is_approved_by_the_stage(
    corpus: list[Doc], tmp_path: Path
) -> None:
    for data, text in corpus:
        result = await run_validate(tmp_path, ContentKind.TEXT, text, data)
        assert result.status is DocumentStatus.APPROVED, data["number"]
        assert result.updates.final == data


async def test_a_pdf_with_a_wrong_text_goes_to_review_with_uncertain_fields(
    corpus: list[Doc], tmp_path: Path
) -> None:
    (data, _), (_, other_text) = corpus[0], corpus[1]
    result = await run_validate(tmp_path, ContentKind.TEXT, other_text, data)
    assert result.status is DocumentStatus.NEEDS_REVIEW
    assert result.updates.final is None
    uncertain = {f.field for f in result.findings if f.field_state is FieldState.UNCERTAIN}
    assert {"number", "seller.name", "total_gross"} <= uncertain
    assert all(f.passed for f in result.findings if f.code in RULE_CODES)


async def test_an_image_without_text_is_never_approved(corpus: list[Doc], tmp_path: Path) -> None:
    for data, _ in corpus[:4]:
        result = await run_validate(tmp_path, ContentKind.IMAGE, None, data)
        assert result.status is DocumentStatus.NEEDS_REVIEW
        rows = [f for f in result.findings if f.code == FIELD_STATE]
        confirmed = {f.field for f in rows if f.field_state is FieldState.CONFIRMED}
        assert all(f.params["basis"] == "rule" for f in rows if f.field in confirmed)
