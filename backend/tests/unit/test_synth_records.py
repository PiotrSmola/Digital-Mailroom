import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from digital_mailroom.tools.synth.manifest import (
    DocForm,
    Split,
    invoice_entry,
    read_manifest,
    write_manifest,
)
from digital_mailroom.tools.synth.records import (
    REFERENCE_DATE,
    ConsistencyCheck,
    InvoiceRecord,
    generate_invoice_records,
    record_to_json,
    with_number,
)


def _serialized(records: list[InvoiceRecord]) -> str:
    return json.dumps([record_to_json(record) for record in records], sort_keys=True)


def test_generation_is_deterministic() -> None:
    first = generate_invoice_records(seed=1, count=20, reference_date=REFERENCE_DATE)
    second = generate_invoice_records(seed=1, count=20, reference_date=REFERENCE_DATE)
    assert _serialized(first) == _serialized(second)
    assert all(record.issue_date <= REFERENCE_DATE for record in first)


def test_record_refuses_inconsistent_totals_unless_declared_as_defect() -> None:
    record = generate_invoice_records(seed=1, count=1)[0]
    data = record_to_json(record) | {"total_gross": "0.01"}
    with pytest.raises(ValidationError, match="totals"):
        InvoiceRecord.model_validate(data)
    defective = InvoiceRecord.model_validate(data | {"defects": [ConsistencyCheck.TOTALS.value]})
    assert defective.defects == ("totals",)


def test_with_number_and_manifest_round_trip(tmp_path: Path) -> None:
    record = with_number(generate_invoice_records(seed=1, count=1)[0], "FV/1/11/2026")
    entry = invoice_entry(
        path="invoices/0001.xml",
        data=b"<Faktura/>",
        record=record,
        form=DocForm.KSEF_XML,
        layout="fa3",
        split=Split.DEV,
        seed=1,
    )
    manifest = tmp_path / "manifest.jsonl"
    write_manifest(manifest, [entry])
    (read_back,) = read_manifest(manifest)
    assert read_back == entry
    assert read_back.expected_invoice() == record
