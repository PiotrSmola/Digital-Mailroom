"""The lenient domain `Invoice`: formats are checked, consistency is not."""

import json
import re
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from digital_mailroom.domain.types.invoice import Invoice, VatRate
from digital_mailroom.tools.synth.records import InvoiceRecord, generate_invoice_records


def _data() -> dict[str, Any]:
    record = generate_invoice_records(seed=21, count=1)[0]
    data = record.model_dump(mode="json")
    del data["defects"]
    return data


def test_invoice_holds_what_a_defective_document_says() -> None:
    data = _data()
    data["total_gross"] = str(Decimal(data["total_gross"]) + Decimal("0.01"))
    data["lines"][0]["net_value"] = "0.01"
    data["seller"]["nip"] = "5252248482"  # checksum fails, format is fine
    data["payment"]["due_date"] = "2020-01-01"
    invoice = Invoice.model_validate(data)
    assert str(invoice.total_gross) == data["total_gross"]
    with pytest.raises(ValidationError):
        InvoiceRecord.model_validate(data)


def test_invoice_has_no_defects_field() -> None:
    with pytest.raises(ValidationError):
        Invoice.model_validate(_data() | {"defects": []})


def test_python_callers_pass_decimals_and_floats_are_refused() -> None:
    data = _data()
    invoice = Invoice.model_validate(data)
    assert isinstance(invoice.total_gross, Decimal)
    data["total_net"] = 12.5
    with pytest.raises(ValidationError, match="not float"):
        Invoice.model_validate(data)
    as_json = json.dumps(_data() | {"total_vat": 1.25})
    with pytest.raises(ValidationError, match="not float"):
        Invoice.model_validate_json(as_json)


def test_json_dump_keeps_canonical_strings() -> None:
    invoice = Invoice.model_validate(_data())
    dumped = invoice.model_dump(mode="json")
    assert isinstance(dumped["total_gross"], str)
    assert dumped["total_gross"].count(".") == 1
    assert len(dumped["total_gross"].split(".")[1]) == 2
    assert Invoice.model_validate_json(invoice.model_dump_json()) == invoice


def _resolve(schema: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    ref = node.get("$ref")
    if ref is None:
        return node
    resolved: dict[str, Any] = schema["$defs"][ref.rsplit("/", 1)[-1]]
    return resolved


@pytest.mark.parametrize("mode", ["validation", "serialization"])
def test_json_schema_gives_amounts_as_patterned_strings(mode: str) -> None:
    schema = Invoice.model_json_schema(mode=mode)  # type: ignore[arg-type]
    props = schema["properties"]
    for name in ("total_net", "total_vat", "total_gross"):
        assert props[name]["type"] == "string"
        assert "pattern" in props[name]
    line = _resolve(schema, props["lines"]["items"])["properties"]
    for name in ("quantity", "unit_net_price", "net_value"):
        assert line[name]["type"] == "string", name
    total = _resolve(schema, props["rate_totals"]["items"])["properties"]
    assert total["net"]["type"] == total["vat"]["type"] == "string"
    assert "defects" not in props
    rates = _resolve(schema, line["vat_rate"])
    assert rates["enum"] == [rate.value for rate in VatRate]
    nip = _resolve(schema, props["seller"])["properties"]["nip"]
    assert nip["pattern"] == r"^[1-9]((\d[1-9])|([1-9]\d))\d{7}$"


def test_amount_pattern_follows_fa3_tkwotowy() -> None:
    pattern = re.compile(Invoice.model_json_schema()["properties"]["total_gross"]["pattern"])
    for good in ("0", "0.5", "1234.50", "-12.00"):
        assert pattern.fullmatch(good), good
    for bad in ("01.00", ".5", "1.", "1e3", "1,00", "1.234"):
        assert not pattern.fullmatch(bad), bad


@pytest.mark.parametrize("nip", ["0252248481", "5002248481", "525224848", "52522484811"])
def test_nip_format_follows_tnrnip(nip: str) -> None:
    data = _data()
    data["seller"]["nip"] = nip
    with pytest.raises(ValidationError):
        Invoice.model_validate(data)


def test_rate_zero_kr_maps_to_its_own_summary_field() -> None:
    assert VatRate("0 KR") is VatRate.RATE_0
    assert VatRate.RATE_0.percent == Decimal(0)
    assert VatRate.RATE_0.net_field == "P_13_6_1"
    assert VatRate.RATE_0.vat_field is None
    order = [rate.net_field for rate in VatRate]
    assert order == ["P_13_1", "P_13_2", "P_13_3", "P_13_6_1", "P_13_7"]
