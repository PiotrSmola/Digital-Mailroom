"""Field states from grounding and rules (`pipeline.stages.validate`): grounded ->
confirmed, not grounded -> uncertain, a passed rule confirms checksummed identifiers and
short values tied to grounded ones, a failed rule wins, XML is always confirmed."""

import copy
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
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
from digital_mailroom.pipeline.stages.validate import (
    ValidateStage,
    field_state_findings,
    rule_findings,
)

REFERENCE = date(2026, 11, 23)

INVOICE: dict[str, Any] = {
    "number": "FV/7/11/2026",
    "issue_date": "2026-11-12",
    "sale_date": "2026-11-12",
    "place_of_issue": "Lublin",
    "currency": "PLN",
    "seller": {
        "name": "Biuro Kosiec sp. z o.o.",
        "nip": "1596970473",
        "address_line1": "ul. Kołłątaja 71/01",
        "address_line2": "52-906 Lublin",
        "country_code": "PL",
    },
    "buyer": {
        "name": "Centrum Szkoleń Zawodowych Wektra",
        "nip": "5832741092",
        "address_line1": "ul. Wektorowa 12",
        "address_line2": "90-361 Łódź",
        "country_code": "PL",
    },
    "lines": [
        {
            "position": 1,
            "name": "Papier ksero A4",
            "unit": "ryza",
            "quantity": "100",
            "unit_net_price": "23.90",
            "net_value": "2390.00",
            "vat_rate": "23",
        },
        {
            "position": 2,
            "name": "Segregator A4 75 mm",
            "unit": "szt.",
            "quantity": "1",
            "unit_net_price": "10.90",
            "net_value": "10.90",
            "vat_rate": "23",
        },
    ],
    "rate_totals": [{"rate": "23", "net": "2400.90", "vat": "552.21"}],
    "total_net": "2400.90",
    "total_vat": "552.21",
    "total_gross": "2953.11",
    "payment": {
        "due_date": "2026-11-26",
        "form": "6",
        "bank_account": "62248980712084818733301700",
        "paid": False,
        "payment_date": None,
    },
    "exemption_basis": None,
}

TEXT = """Faktura VAT
nr FV/7/11/2026
Miejsce wystawienia: Lublin
Data wystawienia: 12.11.2026
Data sprzedaży: 12.11.2026
SPRZEDAWCA
Biuro Kosiec Spółka z ograniczoną odpowiedzialnością
ul. Kołłątaja 71/01
52-906 Lublin
NIP: 159-697-04-73
NABYWCA
Centrum Szkoleń Zawodowych Wektra
ul. Wektorowa 12
90-361 Łódź
NIP: 583-274-10-92
Lp. Nazwa towaru/usługi J.m. Ilość Cena jedn. netto Wartość netto Stawka VAT
1 Papier ksero A4 ryza 100 23,90 2 390,00 23%
2 Segregator A4 75 mm szt. 1 10,90 10,90 23%
Forma płatności: przelew
Termin płatności: 26.11.2026
Numer rachunku: 62 2489 8071 2084 8187 3330 1700
Stawka VAT Netto VAT Brutto
23% 2 400,90 552,21 2 953,11
Razem 2 400,90 552,21 2 953,11
Razem do zapłaty: 2 953,11 PLN
"""


def states(
    text: str | None, data: dict[str, Any] = INVOICE, *, ocr: bool = False
) -> dict[str, FieldState]:
    invoice = Invoice.model_validate(data)
    extracted = invoice.model_dump(mode="json")
    rules = rule_findings(invoice, reference_date=REFERENCE, duplicates=[])
    groundings = ground_fields(extracted, text, ocr=ocr, require_printed_payment=True)
    findings = field_state_findings(extracted, rules, from_xml=False, groundings=groundings)
    return {f.field or "": f.field_state for f in findings if f.field_state is not None}


def test_every_field_grounded_in_the_text_is_confirmed() -> None:
    result = states(TEXT)
    assert set(result.values()) == {FieldState.CONFIRMED}, {
        path: state for path, state in result.items() if state is not FieldState.CONFIRMED
    }


OTHER_NUMBER = TEXT.replace("nr FV/7/11/2026", "nr FV/7/11/2025")


def test_a_value_missing_from_the_text_is_uncertain() -> None:
    result = states(OTHER_NUMBER)
    assert result["number"] is FieldState.UNCERTAIN
    assert result["issue_date"] is FieldState.CONFIRMED


def test_without_source_text_only_rules_confirm() -> None:
    """An image Tesseract could not read: the checksummed identifiers and the buyer rule
    still confirm their fields, everything else is uncertain (a person checks it)."""
    result = states(None, ocr=True)
    confirmed = {path for path, state in result.items() if state is FieldState.CONFIRMED}
    assert confirmed == {"seller.nip", "buyer.nip", *positions()}
    assert result["number"] is FieldState.UNCERTAIN


def test_checksum_cannot_confirm_an_account_absent_from_the_source() -> None:
    data = {
        **INVOICE,
        "payment": {**INVOICE["payment"], "bank_account": "61109010140000071219812874"},
    }
    invoice = Invoice.model_validate(data)
    rules = rule_findings(invoice, reference_date=REFERENCE, duplicates=[])
    assert any(f.code == "bank_account" and f.passed for f in rules)
    assert states(TEXT, data)["payment.bank_account"] is FieldState.UNCERTAIN


def test_labeled_payment_values_missing_from_extraction_are_uncertain() -> None:
    data = {**INVOICE, "payment": {**INVOICE["payment"], "form": None, "bank_account": None}}
    result = states(TEXT, data)
    assert result["payment.form"] is FieldState.UNCERTAIN
    assert result["payment.bank_account"] is FieldState.UNCERTAIN

    text = TEXT.replace("Forma płatności: przelew", "").replace(
        "Numer rachunku: 62 2489 8071 2084 8187 3330 1700", ""
    )
    result = states(text, data)
    assert "payment.form" not in result
    assert "payment.bank_account" not in result


def positions() -> set[str]:
    return {f"lines[{index}].position" for index in range(len(INVOICE["lines"]))}


ROW_0 = "1 Papier ksero A4 ryza 100 23,90 2 390,00 23%"


def test_a_short_value_missing_from_its_row_is_vouched_for_by_arithmetic() -> None:
    # OCR lost the quantity and the rate of row 0: the line and VAT arithmetic ties
    # them to the price and net value grounded in the row of the line's name.
    assert ROW_0 in TEXT
    result = states(TEXT.replace(ROW_0, "1 Papier ksero A4 ryza 23,90 2 390,00"))
    assert result["lines[0].quantity"] is FieldState.CONFIRMED
    assert result["lines[0].vat_rate"] is FieldState.CONFIRMED


def test_no_vouching_for_a_row_whose_name_was_not_found() -> None:
    # Without the line's name the arithmetic may hold for another row's values: the
    # amounts are still printed, but nothing ties them to line 0.
    text = TEXT.replace(ROW_0, "1 Pozycja nieczytelna ryza 23,90 2 390,00")
    result = states(text)
    assert result["lines[0].name"] is FieldState.UNCERTAIN
    assert result["lines[0].quantity"] is FieldState.UNCERTAIN
    assert result["lines[0].vat_rate"] is FieldState.UNCERTAIN
    assert result["lines[0].position"] is FieldState.CONFIRMED  # positions are 1, 2


def test_values_read_apart_from_their_rows_are_not_confirmed() -> None:
    """Columns read apart (OCR of a table as separate blocks): the amounts are printed,
    but not in the row of the line's name, so arithmetic does not vouch for that row
    (it would also hold for rows read in the wrong order). Intentional since the
    row-integrity fix; the column-split text goes to a person."""
    rows = f"{ROW_0}\n2 Segregator A4 75 mm szt. 1 10,90 10,90 23%"
    columns = (
        "Papier ksero A4 ryza\nSegregator A4 75 mm szt.\n\n"
        "100 23,90 2 390,00\n1 10,90 10,90\n\n23%\n23%"
    )
    assert rows in TEXT
    result = states(TEXT.replace(rows, columns))
    for field in ("unit_net_price", "net_value", "quantity", "vat_rate"):
        assert result[f"lines[0].{field}"] is FieldState.UNCERTAIN, field
    assert result["lines[0].position"] is FieldState.CONFIRMED  # positions are 1, 2


def test_another_rows_values_are_not_confirmed() -> None:
    """Names (and units) swapped between two rows: every amount is printed and the
    arithmetic holds, but each row's values lie in the other name's row."""
    data = copy.deepcopy(INVOICE)
    first, second = data["lines"]
    first["name"], second["name"] = second["name"], first["name"]
    first["unit"], second["unit"] = second["unit"], first["unit"]
    result = states(TEXT, data)
    assert result["lines[0].name"] is FieldState.CONFIRMED
    assert result["lines[0].net_value"] is FieldState.UNCERTAIN
    assert result["lines[1].unit_net_price"] is FieldState.UNCERTAIN


def test_a_short_value_is_not_vouched_for_when_its_partners_are_not_grounded() -> None:
    text = TEXT.replace("2 Segregator A4 75 mm szt. 1 10,90 10,90 23%", "2 Segregator")
    result = states(text)
    assert result["lines[1].unit_net_price"] is FieldState.UNCERTAIN
    assert result["lines[1].quantity"] is FieldState.UNCERTAIN


def test_a_failed_rule_wins_over_grounding() -> None:
    data = {**INVOICE, "total_gross": "2954.11"}
    result = states(TEXT.replace("2 953,11", "2 954,11"), data)
    assert result["total_gross"] is FieldState.RULE_FAILED


def test_field_state_params_say_why() -> None:
    invoice = Invoice.model_validate(INVOICE)
    extracted = invoice.model_dump(mode="json")
    rules = rule_findings(invoice, reference_date=REFERENCE, duplicates=[])
    groundings = ground_fields(extracted, OTHER_NUMBER, ocr=False)
    findings = {
        f.field: f
        for f in field_state_findings(extracted, rules, from_xml=False, groundings=groundings)
    }
    place = findings["place_of_issue"]
    assert place.params["basis"] == "source_text"
    start, end = int(place.params["start"]), int(place.params["end"])
    assert OTHER_NUMBER[start:end] == "Lublin"
    assert findings["number"].params == {}
    xml = field_state_findings(extracted, rules, from_xml=True)
    assert {f.params["basis"] for f in xml} == {"xml"}


# ------------------------------------------------------------------- the stage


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


def _snapshot(kind: ContentKind, text: str | None) -> DocumentSnapshot:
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
        extracted=INVOICE,
        final=None,
        reference_date=REFERENCE,
        version=3,
        created_at=datetime(2026, 11, 23, tzinfo=UTC),
    )


@pytest.mark.parametrize(
    ("kind", "text", "status"),
    [
        (ContentKind.TEXT, TEXT, DocumentStatus.APPROVED),
        (ContentKind.IMAGE, TEXT, DocumentStatus.APPROVED),
        (ContentKind.TEXT, OTHER_NUMBER, DocumentStatus.NEEDS_REVIEW),
        (ContentKind.IMAGE, None, DocumentStatus.NEEDS_REVIEW),
        (ContentKind.XML, None, DocumentStatus.APPROVED),
    ],
)
async def test_validate_approves_only_without_uncertain_fields(
    tmp_path: Path, kind: ContentKind, text: str | None, status: DocumentStatus
) -> None:
    settings = Settings(
        postgres_password=SecretStr("x"),
        rabbitmq_password=SecretStr("x"),
        jwt_secret=SecretStr("j" * 32),
        webhook_hmac_secret=SecretStr("w" * 32),
        data_dir=tmp_path,
    )
    ctx = StageContext(Stage.VALIDATE, 1, uuid.uuid4(), settings, NoDuplicates())
    result = await ValidateStage()(ctx, _snapshot(kind, text))
    assert isinstance(result, Advance)
    assert result.status is status
    field_rows: list[Finding] = [f for f in result.findings if f.code == FIELD_STATE]
    if status is DocumentStatus.APPROVED:
        assert result.updates.final == INVOICE
        assert all(f.field_state is FieldState.CONFIRMED for f in field_rows)
    else:
        assert result.updates.final is None
        assert {f.field_state for f in field_rows if not f.passed} == {FieldState.UNCERTAIN}
