"""Final QA, stage 1: consistency rules, lenient Invoice schema and defects (gap tests)."""

import json
import random
import re
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from digital_mailroom.domain.organization import ORGANIZATION_NIP
from digital_mailroom.domain.rules.consistency import (
    ConsistencyCheck,
    Problem,
    ProblemKind,
    consistency_problems,
)
from digital_mailroom.domain.rules.nip import generate_nip
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.tools.synth.records import (
    Defect,
    InvoiceRecord,
    generate_invoice_records,
)

NRB = "61109010140000071219812874"


def _line(position: int, quantity: str, price: str, net: str, rate: str = "23") -> dict[str, Any]:
    return {
        "position": position,
        "name": f"Item {position}",
        "unit": "szt.",
        "quantity": quantity,
        "unit_net_price": price,
        "net_value": net,
        "vat_rate": rate,
    }


def _base(lines: int = 1, price: str = "100.00") -> dict[str, Any]:
    """A hand-built clean invoice: `lines` lines of 1 x `price` at 23 %."""
    net = Decimal(price) * lines
    vat = (net * 23 / 100).quantize(Decimal("0.01"), rounding="ROUND_HALF_UP")
    return {
        "number": "FV/1/11/2026",
        "issue_date": "2026-11-10",
        "sale_date": "2026-11-10",
        "place_of_issue": "Warszawa",
        "seller": {
            "name": "Seller",
            "nip": "5252248481",
            "address_line1": "Prosta 1",
            "address_line2": "00-001 Warszawa",
        },
        "buyer": {
            "name": "Buyer",
            "nip": "5832741092",
            "address_line1": "Dluga 2",
            "address_line2": "80-001 Gdansk",
        },
        "lines": [_line(i + 1, "1", price, price) for i in range(lines)],
        "rate_totals": [{"rate": "23", "net": str(net), "vat": str(vat)}],
        "total_net": str(net),
        "total_vat": str(vat),
        "total_gross": str(net + vat),
        "payment": {"due_date": "2026-11-24", "form": "6", "bank_account": NRB},
    }


def _inv(data: dict[str, Any]) -> Invoice:
    return Invoice.model_validate(data)


def _set_gross(data: dict[str, Any], delta: str) -> None:
    data["total_gross"] = str(Decimal(data["total_gross"]) + Decimal(delta))


# ------------------------------------------------------------- tolerance semantics


def test_hand_built_base_is_clean() -> None:
    assert consistency_problems(_inv(_base()), tolerance=Decimal(0)) == []
    assert consistency_problems(_inv(_base(6, "33.33")), tolerance=Decimal(0)) == []


def test_tolerance_boundary_exactly_one_grosz_and_just_over() -> None:
    data = _base()
    _set_gross(data, "0.01")
    inv = _inv(data)
    assert consistency_problems(inv, tolerance=Decimal("0.01")) == []  # exactly at the limit
    assert consistency_problems(inv, tolerance=Decimal("0.011")) == []
    assert consistency_problems(inv, tolerance=Decimal("0.009"))
    assert consistency_problems(inv, tolerance=Decimal(0))
    _set_gross(data, "0.01")  # now 0.02 off
    assert consistency_problems(_inv(data), tolerance=Decimal("0.011"))
    assert consistency_problems(_inv(data), tolerance=Decimal("0.02")) == []


def test_negative_difference_is_symmetric() -> None:
    data = _base()
    _set_gross(data, "-0.01")
    assert consistency_problems(_inv(data)) == []
    assert [p.code for p in consistency_problems(_inv(data), tolerance=Decimal(0))] == [
        ConsistencyCheck.TOTALS
    ]
    _set_gross(data, "-0.01")
    assert [p.code for p in consistency_problems(_inv(data))] == [ConsistencyCheck.TOTALS]


def test_official_mf_sample_one_gross_one_grosz_off() -> None:
    # 1 x 1667.47 at 23 % -> VAT 383.52, gross 2050.99; the document says 2051.00.
    data = _base(price="1667.47")
    assert data["total_gross"] == "2050.99"
    data["total_gross"] = "2051.00"
    inv = _inv(data)
    assert consistency_problems(inv) == []
    (problem,) = consistency_problems(inv, tolerance=Decimal(0))
    assert problem.code is ConsistencyCheck.TOTALS
    assert (problem.kind, problem.field) == (ProblemKind.GROSS_MISMATCH, "total_gross")
    assert problem.params == {"value": "2051.00", "expected": "2050.99"}


@pytest.mark.parametrize("lines", [1, 2, 3, 6, 40])
def test_rate_vat_tolerance_scales_with_line_count(lines: int) -> None:
    data = _base(lines)
    off = Decimal("0.01") * lines

    def shifted(delta: Decimal) -> Invoice:
        copy = json.loads(json.dumps(data))
        copy["rate_totals"][0]["vat"] = str(Decimal(copy["rate_totals"][0]["vat"]) + delta)
        copy["total_vat"] = str(Decimal(copy["total_vat"]) + delta)
        copy["total_gross"] = str(Decimal(copy["total_gross"]) + delta)
        return _inv(copy)

    assert consistency_problems(shifted(off)) == []
    (problem,) = consistency_problems(shifted(off + Decimal("0.01")))
    assert problem.code is ConsistencyCheck.RATE_TOTALS
    assert (problem.kind, problem.field) == (ProblemKind.VAT_MISMATCH, "rate_totals[0].vat")
    assert problem.params["expected"] == data["rate_totals"][0]["vat"]
    assert consistency_problems(shifted(Decimal("0.01")), tolerance=Decimal(0))


def test_rate_net_tolerance_is_not_scaled_by_lines() -> None:
    data = _base(5)
    data["rate_totals"][0]["net"] = str(Decimal(data["rate_totals"][0]["net"]) + Decimal("0.02"))
    problems = consistency_problems(_inv(data))
    assert any(
        p.code is ConsistencyCheck.RATE_TOTALS and p.kind is ProblemKind.NET_MISMATCH
        for p in problems
    )


# ------------------------------------------------------- codes and params contract


def test_every_problem_has_a_stable_code_and_string_params() -> None:
    data = _base(2)
    data["lines"][0]["position"] = 3
    data["lines"][1]["net_value"] = "90.00"
    data["rate_totals"][0]["net"] = "250.00"
    data["total_net"] = "1.00"
    data["payment"]["due_date"] = "2026-01-01"
    data["payment"]["payment_date"] = "2026-11-12"
    data["seller"]["nip"] = "5252248482"
    data["buyer"]["nip"] = "5832741093"
    data["payment"]["bank_account"] = NRB[:-1] + "3"
    data["exemption_basis"] = "art. 43"
    problems = consistency_problems(_inv(data))
    assert {p.code for p in problems} == set(ConsistencyCheck)
    for problem in problems:
        assert isinstance(problem.code, ConsistencyCheck)
        assert isinstance(problem.kind, ProblemKind)
        assert problem.field
        assert problem.message
        assert all(isinstance(k, str) and isinstance(v, str) for k, v in problem.params.items())
        assert str(problem) == f"{problem.code.value}: {problem.message}"
    by_code: dict[ConsistencyCheck, Problem] = {}
    for problem in problems:
        by_code.setdefault(problem.code, problem)  # the first problem of each code
    assert {code: (p.kind, p.field) for code, p in by_code.items()} == {
        ConsistencyCheck.LINE_POSITIONS: (ProblemKind.NOT_SEQUENTIAL, "lines"),
        ConsistencyCheck.LINE_NET_VALUE: (ProblemKind.MISMATCH, "lines[1].net_value"),
        ConsistencyCheck.RATE_TOTALS: (ProblemKind.NET_MISMATCH, "rate_totals[0].net"),
        ConsistencyCheck.TOTALS: (ProblemKind.NET_MISMATCH, "total_net"),
        ConsistencyCheck.DUE_DATE: (ProblemKind.BEFORE_ISSUE_DATE, "payment.due_date"),
        ConsistencyCheck.PAYMENT: (ProblemKind.DATE_WITHOUT_PAID, "payment.paid"),
        ConsistencyCheck.SELLER_NIP: (ProblemKind.CHECKSUM, "seller.nip"),
        ConsistencyCheck.BUYER_NIP: (ProblemKind.CHECKSUM, "buyer.nip"),
        ConsistencyCheck.BANK_ACCOUNT: (ProblemKind.CHECKSUM, "payment.bank_account"),
        ConsistencyCheck.EXEMPTION_BASIS: (ProblemKind.UNEXPECTED, "exemption_basis"),
    }
    assert by_code[ConsistencyCheck.LINE_POSITIONS].params == {"positions": "3,2"}
    assert by_code[ConsistencyCheck.LINE_NET_VALUE].params == {
        "position": "2",
        "value": "90.00",
        "expected": "100.00",
    }
    assert by_code[ConsistencyCheck.SELLER_NIP].params == {"nip": "5252248482"}
    assert by_code[ConsistencyCheck.BUYER_NIP].params == {"nip": "5832741093"}
    assert by_code[ConsistencyCheck.DUE_DATE].params == {
        "due_date": "2026-01-01",
        "issue_date": "2026-11-10",
    }
    assert by_code[ConsistencyCheck.PAYMENT].params == {"payment_date": "2026-11-12"}
    assert by_code[ConsistencyCheck.EXEMPTION_BASIS].params == {"exemption_basis": "art. 43"}
    assert by_code[ConsistencyCheck.BANK_ACCOUNT].params == {"bank_account": NRB[:-1] + "3"}


def test_problem_order_is_fixed() -> None:
    data = _base(2)
    data["lines"][0]["position"] = 3
    data["total_net"] = "1.00"
    data["seller"]["nip"] = "5252248482"
    first = [p.code for p in consistency_problems(_inv(data))]
    assert first == [p.code for p in consistency_problems(_inv(data))]
    order = list(ConsistencyCheck)
    assert first == sorted(first, key=order.index)


def test_missing_account_on_transfer_has_empty_params() -> None:
    data = _base()
    data["payment"]["bank_account"] = None
    (problem,) = consistency_problems(_inv(data))
    assert problem.code is ConsistencyCheck.BANK_ACCOUNT
    assert (problem.kind, problem.field) == (ProblemKind.MISSING, "payment.bank_account")
    assert dict(problem.params) == {}


def test_exempt_line_without_basis_is_a_missing_basis() -> None:
    data = _base()
    data["lines"][0]["vat_rate"] = "zw"
    data["rate_totals"] = [{"rate": "zw", "net": "100.00", "vat": "0.00"}]
    data["total_vat"] = "0.00"
    data["total_gross"] = "100.00"
    (problem,) = consistency_problems(_inv(data))
    assert problem.code is ConsistencyCheck.EXEMPTION_BASIS
    assert (problem.kind, problem.field) == (ProblemKind.MISSING, "exemption_basis")
    assert dict(problem.params) == {}


# --------------------------------------------------------------- weird valid input


def test_zero_lines_are_not_a_valid_invoice() -> None:
    data = _base()
    data["lines"] = []
    with pytest.raises(ValidationError):
        _inv(data)
    data = _base()
    data["rate_totals"] = []
    with pytest.raises(ValidationError):
        _inv(data)


def test_zero_amounts_do_not_raise() -> None:
    data = _base()
    data["lines"][0]["net_value"] = "0.00"
    data["rate_totals"] = [{"rate": "23", "net": "0.00", "vat": "0.00"}]
    data["total_net"] = data["total_vat"] = data["total_gross"] = "0.00"
    codes = [p.code for p in consistency_problems(_inv(data))]
    assert codes == [ConsistencyCheck.LINE_NET_VALUE]  # 1 x 100.00 != 0.00


def test_negative_amounts_do_not_raise() -> None:
    data = _base()
    data["total_net"] = "-100.00"
    data["total_vat"] = "-23.00"
    data["total_gross"] = "-123.00"
    codes = {p.code for p in consistency_problems(_inv(data))}
    assert codes == {ConsistencyCheck.TOTALS}


def test_very_large_amounts_in_totals_do_not_raise() -> None:
    big = "9999999999999999.99"
    data = _base()
    data["total_net"] = data["total_vat"] = data["total_gross"] = big
    data["rate_totals"] = [{"rate": "23", "net": big, "vat": big}]
    codes = {p.code for p in consistency_problems(_inv(data))}
    assert codes <= {ConsistencyCheck.RATE_TOTALS, ConsistencyCheck.TOTALS}
    assert ConsistencyCheck.RATE_TOTALS in codes  # net 9999999999999999.99 != the line's 100.00


def test_schema_maximum_quantity_times_price_does_not_raise() -> None:
    # The product has 46 significant digits; the default decimal context has 28.
    data = _base()
    data["lines"][0] = _line(1, "9999999999999999.999999", "9999999999999999.99999999", "1.00")
    problems = consistency_problems(_inv(data))
    line = next(p for p in problems if p.code is ConsistencyCheck.LINE_NET_VALUE)
    # 9999999999999999.999999 x 9999999999999999.99999999, exactly, rounded to 0.01
    assert line.params["expected"] == "99999999999999999999989900000000.00"


def test_many_lines_and_all_rates_do_not_raise() -> None:
    data = _base(6)
    rates = ["23", "8", "5", "0 KR", "zw", "23"]
    for line, rate in zip(data["lines"], rates, strict=True):
        line["vat_rate"] = rate
    data["rate_totals"] = [{"rate": "23", "net": "1.00", "vat": "0.00"}]  # wrong on purpose
    problems = consistency_problems(_inv(data))
    assert any(p.code is ConsistencyCheck.RATE_TOTALS for p in problems)


@pytest.mark.parametrize(
    "tolerance", [Decimal(-1), Decimal("-0.01"), Decimal("NaN"), Decimal("Infinity")]
)
def test_bad_tolerance_is_refused_even_for_a_clean_invoice(tolerance: Decimal) -> None:
    with pytest.raises(ValueError, match="tolerance"):
        consistency_problems(_inv(_base()), tolerance=tolerance)


def test_negative_zero_tolerance_is_exact() -> None:
    assert consistency_problems(_inv(_base()), tolerance=Decimal("-0")) == []


# ------------------------------------------------------------ lenient Invoice schema


def _walk(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


@pytest.mark.parametrize("mode", ["validation", "serialization"])
def test_schema_structure_is_usable_for_response_format(mode: str) -> None:
    schema = Invoice.model_json_schema(mode=mode)  # type: ignore[arg-type]
    defs = schema.get("$defs", {})
    assert schema["type"] == "object"
    assert "defects" not in schema["properties"]
    for obj in [schema, *defs.values()]:
        if obj.get("type") == "object":
            assert obj.get("additionalProperties") is False, obj.get("title")
    graph = {
        name: {node["$ref"].rsplit("/", 1)[-1] for node in _walk(definition) if "$ref" in node}
        for name, definition in defs.items()
    }
    for node in _walk(schema["properties"]):
        if "$ref" in node:
            assert node["$ref"].rsplit("/", 1)[-1] in defs
    for targets in graph.values():
        assert targets <= set(defs)

    def reaches(start: str, goal: str, seen: set[str]) -> bool:
        return any(
            nxt == goal or (nxt not in seen and reaches(nxt, goal, seen | {nxt}))
            for nxt in graph[start]
        )

    assert not [name for name in graph if reaches(name, name, {name})]
    assert not [n for n in _walk(schema) if n.get("type") == "number"]


@pytest.mark.parametrize("mode", ["validation", "serialization"])
def test_every_amount_field_is_a_string_with_a_pattern(mode: str) -> None:
    schema = Invoice.model_json_schema(mode=mode)  # type: ignore[arg-type]
    defs = schema["$defs"]
    props = [schema["properties"][n] for n in ("total_net", "total_vat", "total_gross")]
    line_fields = ("quantity", "unit_net_price", "net_value")
    props += [defs["InvoiceLine"]["properties"][n] for n in line_fields]
    props += [defs["RateTotal"]["properties"][n] for n in ("net", "vat")]
    for prop in props:
        if "anyOf" in prop:  # optional (quantity, unit price): the string or null
            prop, null = prop["anyOf"]
            assert null == {"type": "null"}
        assert prop["type"] == "string"
        re.compile(prop["pattern"])
    assert set(schema["required"]) >= {"number", "lines", "total_gross", "payment"}


def test_validate_json_accepts_string_amounts_and_rejects_json_floats() -> None:
    invoice = Invoice.model_validate_json(json.dumps(_base()))
    assert invoice.total_gross == Decimal("123.00")
    for path in (("total_gross",), ("rate_totals", 0, "vat"), ("lines", 0, "quantity")):
        for bad in (1.5, 2.0):
            data = _base()
            target: Any = data
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = bad
            with pytest.raises(ValidationError):
                Invoice.model_validate_json(json.dumps(data))


def test_validate_json_accepts_json_integers_and_normalises_them() -> None:
    # Intended leniency (see the `Invoice` module docstring): the schema asks for strings,
    # a model that sends a JSON integer anyway still gives the exact amount.
    data = _base()
    data["total_gross"] = 123
    data["lines"][0]["quantity"] = 1
    invoice = Invoice.model_validate_json(json.dumps(data))
    assert str(invoice.total_gross) == "123.00"
    assert str(invoice.lines[0].quantity) == "1"
    assert consistency_problems(invoice) == []


def test_validate_json_rejects_defects_field() -> None:
    data = _base()
    data["defects"] = []
    with pytest.raises(ValidationError):
        Invoice.model_validate_json(json.dumps(data))


def test_string_amounts_with_bad_precision_are_rejected() -> None:
    for bad in ("1.234", "NaN", "Infinity", "", "1,00"):
        data = _base()
        data["total_net"] = bad
        with pytest.raises(ValidationError):
            _inv(data)


@pytest.mark.parametrize(
    ("text", "canonical"),
    [
        ("1e2", "100.00"),
        ("+1", "1.00"),
        ("01.00", "1.00"),
        (" 1.00", "1.00"),
        ("-0.000", "0.00"),
        ("1.500", "1.50"),
    ],
)
def test_lenient_spellings_outside_the_schema_pattern_are_normalised(
    text: str, canonical: str
) -> None:
    # Intended leniency: the pattern steers constrained decoding to the canonical
    # spelling; the model accepts the same value written differently and normalises it.
    schema = Invoice.model_json_schema()
    assert not re.fullmatch(schema["properties"]["total_net"]["pattern"], text)
    data = _base()
    data["total_net"] = text
    assert str(_inv(data).total_net) == canonical


# ------------------------------------------------------------------------ defects


def _record_data(**overrides: Any) -> dict[str, Any]:
    data = generate_invoice_records(seed=3, count=1)[0].model_dump(mode="json")
    data.update(overrides)
    return data


@pytest.mark.parametrize("defect", [d for d in Defect if d.value in set(ConsistencyCheck)])
def test_declaring_a_passing_check_is_rejected(defect: Defect) -> None:
    with pytest.raises(ValidationError):
        InvoiceRecord.model_validate(_record_data(defects=[defect.value]))


@pytest.mark.parametrize("name", ["", "Totals", "total", "nonexistent", "foreign-buyer-nip"])
def test_unknown_defect_name_is_rejected(name: str) -> None:
    with pytest.raises(ValidationError):
        InvoiceRecord.model_validate(_record_data(defects=[name]))


def test_foreign_buyer_nip_against_the_organisation_nip() -> None:
    with pytest.raises(ValidationError, match="the buyer is the organisation"):
        InvoiceRecord.model_validate(_record_data(defects=["foreign_buyer_nip"]))
    data = _record_data(defects=["foreign_buyer_nip"])
    foreign = generate_nip(random.Random(1))
    assert foreign != ORGANIZATION_NIP
    data["buyer"]["nip"] = foreign
    assert InvoiceRecord.model_validate(data).defects == (Defect.FOREIGN_BUYER_NIP,)
    data["buyer"]["nip"] = "5832741093"  # broken checksum: needs the buyer_nip defect too
    with pytest.raises(ValidationError):
        InvoiceRecord.model_validate(data)
    data["defects"] = ["foreign_buyer_nip", "buyer_nip"]
    assert InvoiceRecord.model_validate(data).defects == (
        Defect.FOREIGN_BUYER_NIP,
        Defect.BUYER_NIP,
    )


def test_undeclared_problem_is_rejected_when_another_defect_is_declared() -> None:
    data = _record_data(defects=["totals"])
    data["seller"]["nip"] = "5252248482"
    data["total_gross"] = str(Decimal(data["total_gross"]) + 5)
    with pytest.raises(ValidationError, match="seller_nip"):
        InvoiceRecord.model_validate(data)


def test_non_check_defects_need_nothing_to_fail() -> None:
    for name in ("duplicate_number", "future_issue_date"):
        assert InvoiceRecord.model_validate(_record_data(defects=[name])).defects == (Defect(name),)
