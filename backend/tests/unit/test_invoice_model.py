"""The lenient domain `Invoice`: formats are checked, consistency is not."""

import json
import re
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from digital_mailroom.domain.types.invoice import MAX_LINES, Invoice, Payment, PaymentForm, VatRate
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
    assert line["net_value"]["type"] == "string"
    for name in ("quantity", "unit_net_price"):  # optional: the string or null
        assert [branch["type"] for branch in line[name]["anyOf"]] == ["string", "null"], name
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


# ------------------------------------------------------------ optional fields


def test_what_an_invoice_may_omit_is_optional() -> None:
    data = _data()
    del data["place_of_issue"]
    data["seller"]["address_line2"] = None
    for name in ("unit", "quantity", "unit_net_price"):
        data["lines"][0][name] = None
    data["payment"] = {}
    invoice = Invoice.model_validate(data)
    assert invoice.place_of_issue is None
    assert invoice.payment == Payment()
    assert (invoice.payment.paid, invoice.payment.payment_date) == (False, None)
    # The generator's records keep every one of them required.
    for path in (
        ("place_of_issue",),
        ("seller", "address_line2"),
        ("lines", 0, "unit"),
        ("lines", 0, "quantity"),
        ("lines", 0, "unit_net_price"),
        ("payment", "due_date"),
        ("payment", "form"),
    ):
        record = _data() | {"defects": []}
        target: Any = record
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = None
        with pytest.raises(ValidationError):
            InvoiceRecord.model_validate(record)


def test_a_record_is_never_paid() -> None:
    record = _data() | {"defects": []}
    record["payment"] |= {"paid": True, "payment_date": record["issue_date"]}
    with pytest.raises(ValidationError):
        InvoiceRecord.model_validate(record)
    assert Invoice.model_validate(_data() | {"payment": record["payment"]}).payment.paid


def test_generated_records_fill_every_optional_field() -> None:
    for record in generate_invoice_records(seed=21, count=20):
        assert record.place_of_issue
        assert record.seller.address_line2
        assert record.buyer.address_line2
        assert all(line.unit and line.quantity and line.unit_net_price for line in record.lines)
        assert record.payment.due_date >= record.issue_date
        assert record.payment.form is PaymentForm.TRANSFER
        assert record.payment.bank_account
        assert not record.payment.paid


# ------------------------------------------------- Python and schema agree on values


def _pattern(*path: str) -> re.Pattern[str]:
    node: Any = Invoice.model_json_schema()
    for key in path:
        node = node[key]
    if "anyOf" in node:
        node = node["anyOf"][0]
    return re.compile(node["pattern"])


def _accepts(data: dict[str, Any]) -> bool:
    try:
        Invoice.model_validate(data)
    except ValidationError:
        return False
    return True


def _set_total(data: dict[str, Any], value: str) -> None:
    data["total_gross"] = value


def _set_quantity(data: dict[str, Any], value: str) -> None:
    data["lines"][0]["quantity"] = value


def _set_price(data: dict[str, Any], value: str) -> None:
    data["lines"][0]["unit_net_price"] = value


_LINE = ("$defs", "InvoiceLine", "properties")
_CANDIDATES = (
    "0", "0.00", "-0", "1", "1.5", "0.000001", "0.0000001", "0.10", "0.25", "12.345678",
    "12.3456789", "-1", "-0.01", "9999999999999999", "9999999999999999.99",
    "10000000000000000", "1" * 30, "1e30", "01", "1.", ".5", "1,00", "", " ", "1.000",
    "12.500000000", "0.0000010",
)  # fmt: skip


@pytest.mark.parametrize(
    ("path", "setter"),
    [
        (("properties", "total_gross"), _set_total),
        ((*_LINE, "quantity"), _set_quantity),
        ((*_LINE, "unit_net_price"), _set_price),
    ],
)
def test_every_value_the_schema_allows_the_model_accepts_and_vice_versa(
    path: tuple[str, ...], setter: Callable[[dict[str, Any], str], None]
) -> None:
    pattern = _pattern(*path)
    for text in _CANDIDATES:
        data = _data()
        setter(data, text)
        if pattern.fullmatch(text):
            assert _accepts(data), (path[-1], text)
        try:
            value = Decimal(text)
        except ArithmeticError:
            continue
        # The same value in its plain spelling (no exponent, no trailing zeros): the schema
        # and the model agree on it.
        plain = format(abs(value) if value == 0 else value.normalize(), "f")
        data = _data()
        setter(data, plain)
        assert bool(pattern.fullmatch(plain)) == _accepts(data), (path[-1], text, plain)


def test_zero_unit_price_is_allowed_and_zero_quantity_is_not() -> None:
    data = _data()
    data["lines"][0] |= {"unit_net_price": "0", "net_value": "0.00"}
    assert str(Invoice.model_validate(data).lines[0].unit_net_price) == "0.00"
    data["lines"][0]["quantity"] = "0"
    with pytest.raises(ValidationError, match="greater than zero"):
        Invoice.model_validate(data)
    assert not _pattern(*_LINE, "quantity").fullmatch("0.000000")


def test_an_invoice_has_at_most_the_receivers_number_of_lines() -> None:
    # The accounting receiver refuses more (docs/webhook.md: `invoice.lines`, 1 to 1000).
    assert MAX_LINES == 1000
    data = _data()
    line = data["lines"][0]
    data["lines"] = [{**line, "position": index} for index in range(1, MAX_LINES + 1)]
    assert len(Invoice.model_validate(data).lines) == MAX_LINES
    data["lines"].append({**line, "position": MAX_LINES + 1})
    with pytest.raises(ValidationError, match=f"at most {MAX_LINES} lines"):
        Invoice.model_validate(data)


def test_the_line_limit_stays_out_of_the_json_schema() -> None:
    # As `maxItems` it would become a thousand grammar rules in constrained decoding.
    assert "maxItems" not in json.dumps(Invoice.model_json_schema())


@pytest.mark.parametrize("value", ["1" * 30, "1e30", "-" + "9" * 17, 10**30])
@pytest.mark.parametrize("field", ["total_net", "quantity", "unit_net_price"])
def test_huge_values_are_a_validation_error(field: str, value: str | int) -> None:
    data = _data()
    target = data["lines"][0] if field in ("quantity", "unit_net_price") else data
    target[field] = value
    with pytest.raises(ValidationError, match=r"16 digits before the decimal point|zero|negative"):
        Invoice.model_validate(data)
    with pytest.raises(ValidationError):
        Invoice.model_validate_json(json.dumps(data))


@pytest.mark.parametrize("text", ["", " ", "\t\n", chr(0xA0) + " "])
def test_blank_text_is_refused_by_both(text: str) -> None:
    data = _data()
    data["seller"]["name"] = text
    with pytest.raises(ValidationError):
        Invoice.model_validate(data)
    assert not _pattern("$defs", "Party", "properties", "name").fullmatch(text)


def test_text_is_collapsed_before_its_length_is_checked() -> None:
    data = _data()
    data["number"] = "  FV/1/2026  "
    data["seller"]["name"] = "Jan" + " " * 600 + "Kowalski"
    invoice = Invoice.model_validate(data)
    assert (invoice.number, invoice.seller.name) == ("FV/1/2026", "Jan Kowalski")
    assert _pattern("properties", "number").fullmatch("FV/1/2026")
    data["seller"]["name"] = "x" * 513
    with pytest.raises(ValidationError, match="at most 512 characters"):
        Invoice.model_validate(data)


# -------------------------------------------------- a schema a language model can use


def _walk(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


@pytest.mark.parametrize("mode", ["validation", "serialization"])
def test_schema_is_llm_friendly(mode: str) -> None:
    schema = Invoice.model_json_schema(mode=mode)  # type: ignore[arg-type]
    defs = schema["$defs"]
    nodes = list(_walk(schema))
    assert not [n for n in nodes if "allOf" in n or "oneOf" in n]
    for node in nodes:
        if "$ref" in node:
            assert node["$ref"].startswith("#/$defs/")
            assert node["$ref"].removeprefix("#/$defs/") in defs
        if "anyOf" in node:
            value, null = node["anyOf"]
            assert null == {"type": "null"}
            assert "$ref" not in value
            assert value["type"] in ("string", "integer", "boolean")
        if node.get("type") == "string" and "const" not in node:
            assert "pattern" in node or "enum" in node, node
    for name, definition in defs.items():
        if "enum" in definition:  # enums: a local $ref with a description of the codes
            assert definition["type"] == "string"
            assert definition["description"], name


def test_codes_are_described_for_the_language_model() -> None:
    schema = Invoice.model_json_schema()
    rate = schema["$defs"]["VatRate"]["description"]
    for word in ('"0 KR"', '"0%"', '"zw"', "exempt"):
        assert word in rate
    form = schema["$defs"]["Payment"]["properties"]["form"]["anyOf"][0]
    assert form["enum"] == [code.value for code in PaymentForm]
    for code, word in zip(
        PaymentForm,
        ("gotówka", "karta", "bon", "czek", "kredyt", "przelew", "mobilna"),
        strict=True,
    ):
        assert f'"{code.value}" {word}' in form["description"]
    party = schema["$defs"]["Party"]["properties"]
    assert "10 digits" in party["nip"]["description"]
    assert "ISO 3166" in party["country_code"]["description"]
    payment = schema["$defs"]["Payment"]["properties"]
    assert "26 digits" in payment["bank_account"]["description"]
    issue_date = schema["properties"]["issue_date"]
    assert (issue_date["format"], issue_date["pattern"]) == (
        "date",
        r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
    )
