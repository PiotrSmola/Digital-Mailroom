"""`InvoiceRecord` self-checks, canonical forms and helpers, with hand-computed oracles."""

import json
from collections.abc import Callable
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from digital_mailroom.tools.synth.records import (
    ConsistencyCheck,
    InvoiceRecord,
    VatRate,
    generate_invoice_records,
    organization_party,
    record_from_json,
    record_to_json,
    with_number,
)

Data = dict[str, Any]

SELLER_NIP = "5252248481"
BUYER_NIP = "5832741092"
GOOD_NRB = "61109010140000071219812874"
BAD_NRB = GOOD_NRB[:-1] + "3"
_ORDER = ["23", "8", "5", "zw"]
_PERCENT = {"23": Decimal(23), "8": Decimal(8), "5": Decimal(5), "zw": Decimal(0)}


def _half_up(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _line(position: int, quantity: str, price: str, rate: str) -> Data:
    return {
        "position": position,
        "name": f"Usluga {position}",
        "unit": "szt.",
        "quantity": quantity,
        "unit_net_price": price,
        "net_value": str(_half_up(Decimal(quantity) * Decimal(price))),
        "vat_rate": rate,
    }


def sync_totals(data: Data) -> None:
    net = sum((Decimal(t["net"]) for t in data["rate_totals"]), Decimal("0.00"))
    vat = sum((Decimal(t["vat"]) for t in data["rate_totals"]), Decimal("0.00"))
    data["total_net"], data["total_vat"], data["total_gross"] = str(net), str(vat), str(net + vat)


def recompute(data: Data) -> Data:
    """Fill rate totals and totals from the lines' net values (independent oracle)."""
    nets: dict[str, Decimal] = {}
    for line in data["lines"]:
        rate = line["vat_rate"]
        nets[rate] = nets.get(rate, Decimal("0.00")) + Decimal(line["net_value"])
    totals = []
    for rate in _ORDER:
        if rate in nets:
            vat = Decimal("0.00") if rate == "zw" else _half_up(nets[rate] * _PERCENT[rate] / 100)
            totals.append({"rate": rate, "net": str(nets[rate]), "vat": str(vat)})
    data["rate_totals"] = totals
    sync_totals(data)
    return data


def base_data(*, exempt: bool = False) -> Data:
    lines = [
        _line(1, "2", "10.00", "23"),
        _line(2, "1.5", "10.03", "23"),  # 15.045 -> 15.05 half up (half-even: 15.04)
        _line(3, "1", "0.10", "5"),  # rate 5: 0.10 * 5% = 0.005 -> 0.01 half up
    ]
    if exempt:
        lines.append(_line(4, "1", "100.00", "zw"))
    data: Data = {
        "number": "FV/1/2026",
        "issue_date": "2026-11-01",
        "sale_date": "2026-10-30",
        "place_of_issue": "Lodz",
        "currency": "PLN",
        "seller": {
            "name": "Firma Test",
            "nip": SELLER_NIP,
            "address_line1": "ul. Prosta 1",
            "address_line2": "00-001 Warszawa",
            "country_code": "PL",
        },
        "buyer": organization_party().model_dump(mode="json"),
        "lines": lines,
        "payment": {"due_date": "2026-11-15", "form": "6", "bank_account": GOOD_NRB},
        "exemption_basis": "art. 43 ust. 1 pkt 37 ustawy o VAT" if exempt else None,
        "defects": [],
    }
    return recompute(data)


def build(data: Data) -> InvoiceRecord:
    return InvoiceRecord.model_validate(data)


def test_base_records_are_valid_and_oracle_values_hold() -> None:
    record = build(base_data())
    # 23%: net 35.05, vat 8.0615 -> 8.06; 5%: net 0.10, vat 0.005 -> 0.01
    assert [(t.rate.value, str(t.net), str(t.vat)) for t in record.rate_totals] == [
        ("23", "35.05", "8.06"),
        ("5", "0.10", "0.01"),
    ]
    assert (str(record.total_net), str(record.total_vat), str(record.total_gross)) == (
        "35.15",
        "8.07",
        "43.22",
    )
    assert [str(line.net_value) for line in record.lines] == ["20.00", "15.05", "0.10"]
    exempt = build(base_data(exempt=True))
    assert [t.rate for t in exempt.rate_totals] == [VatRate.RATE_23, VatRate.RATE_5, VatRate.EXEMPT]
    assert str(exempt.rate_totals[-1].vat) == "0.00"
    assert str(exempt.total_gross) == "143.22"


# ------------------------------------------------- each check rejects / is waivable


def _m_positions(d: Data) -> None:
    d["lines"][1]["position"] = 5


def _m_positions_dup(d: Data) -> None:
    d["lines"][1]["position"] = 1


def _m_line_net(d: Data) -> None:
    d["lines"][0]["net_value"] = "20.01"
    recompute(d)  # keep every other check satisfied


def _m_line_net_banker(d: Data) -> None:
    # round-half-even would give 15.04; the contract is half up
    d["lines"][1]["net_value"] = "15.04"
    recompute(d)


def _m_rate_totals(d: Data) -> None:
    d["rate_totals"][0]["vat"] = "8.07"
    sync_totals(d)


def _m_rate_totals_missing(d: Data) -> None:
    d["rate_totals"] = d["rate_totals"][:1]
    sync_totals(d)


def _m_rate_totals_duplicate(d: Data) -> None:
    d["rate_totals"].append(d["rate_totals"][-1])
    sync_totals(d)


def _m_rate_totals_extra(d: Data) -> None:
    d["rate_totals"].append({"rate": "8", "net": "1.00", "vat": "0.08"})
    sync_totals(d)


def _m_totals_gross(d: Data) -> None:
    d["total_gross"] = "43.23"


def _m_totals_net(d: Data) -> None:
    d["total_net"] = "35.16"


def _m_totals_vat(d: Data) -> None:
    d["total_vat"] = "8.08"


def _m_due(d: Data) -> None:
    d["payment"]["due_date"] = "2026-10-31"


def _m_seller_nip(d: Data) -> None:
    d["seller"]["nip"] = "5252248482"


def _m_buyer_nip(d: Data) -> None:
    d["buyer"]["nip"] = "5832741093"


def _m_nrb_bad(d: Data) -> None:
    d["payment"]["bank_account"] = BAD_NRB


def _m_nrb_missing(d: Data) -> None:
    d["payment"]["bank_account"] = None


def _m_basis_missing(d: Data) -> None:
    d["exemption_basis"] = None


def _m_basis_extra(d: Data) -> None:
    d["exemption_basis"] = "art. 43 ust. 1 pkt 37 ustawy o VAT"


# (check, mutator, start from the record with a zw line)
_CASES: list[tuple[ConsistencyCheck, Callable[[Data], None], bool]] = [
    (ConsistencyCheck.LINE_POSITIONS, _m_positions, False),
    (ConsistencyCheck.LINE_POSITIONS, _m_positions_dup, False),
    (ConsistencyCheck.LINE_NET_VALUE, _m_line_net, False),
    (ConsistencyCheck.LINE_NET_VALUE, _m_line_net_banker, False),
    (ConsistencyCheck.RATE_TOTALS, _m_rate_totals, False),
    (ConsistencyCheck.RATE_TOTALS, _m_rate_totals_missing, False),
    (ConsistencyCheck.RATE_TOTALS, _m_rate_totals_duplicate, False),
    (ConsistencyCheck.RATE_TOTALS, _m_rate_totals_extra, False),
    (ConsistencyCheck.TOTALS, _m_totals_gross, False),
    (ConsistencyCheck.TOTALS, _m_totals_net, False),
    (ConsistencyCheck.TOTALS, _m_totals_vat, False),
    (ConsistencyCheck.DUE_DATE, _m_due, False),
    (ConsistencyCheck.SELLER_NIP, _m_seller_nip, False),
    (ConsistencyCheck.BUYER_NIP, _m_buyer_nip, False),
    (ConsistencyCheck.BANK_ACCOUNT, _m_nrb_bad, False),
    (ConsistencyCheck.BANK_ACCOUNT, _m_nrb_missing, False),
    (ConsistencyCheck.EXEMPTION_BASIS, _m_basis_missing, True),
    (ConsistencyCheck.EXEMPTION_BASIS, _m_basis_extra, False),
]


@pytest.mark.parametrize(("check", "mutate", "exempt"), _CASES)
def test_each_inconsistency_is_rejected_and_only_that_check_can_waive_it(
    check: ConsistencyCheck, mutate: Callable[[Data], None], exempt: bool
) -> None:
    data = base_data(exempt=exempt)
    mutate(data)
    with pytest.raises(ValidationError) as error:
        build(data)
    assert check.value in str(error.value)
    waived = build(data | {"defects": [check.value]})
    assert waived.defects == (check.value,)
    for other in ConsistencyCheck:
        if other is not check:
            with pytest.raises(ValidationError):
                build(data | {"defects": [other.value]})


def test_every_consistency_check_is_covered_by_a_case() -> None:
    # `payment` (paid vs payment date) has no case: a record is never paid and has no
    # payment date, so it cannot fail that check (see the next test).
    assert {case[0] for case in _CASES} == set(ConsistencyCheck) - {ConsistencyCheck.PAYMENT}


@pytest.mark.parametrize("payment", [{"paid": True}, {"payment_date": "2026-11-12"}])
def test_a_record_cannot_hold_or_declare_a_payment_inconsistency(payment: Data) -> None:
    data = base_data()
    data["payment"] = data["payment"] | payment
    for defects in ([], [ConsistencyCheck.PAYMENT.value]):
        with pytest.raises(ValidationError):
            build(data | {"defects": defects})
    with pytest.raises(ValidationError, match="defects declare checks the record passes: payment"):
        build(base_data() | {"defects": [ConsistencyCheck.PAYMENT.value]})


def test_waiving_one_check_keeps_the_others_active() -> None:
    data = base_data()
    _m_totals_gross(data)
    _m_seller_nip(data)
    with pytest.raises(ValidationError, match="seller_nip"):
        build(data | {"defects": ["totals"]})
    assert build(data | {"defects": ["totals", "seller_nip"]}).defects == ("totals", "seller_nip")


def test_defects_outside_the_checks_waive_nothing() -> None:
    data = base_data()
    assert build(data | {"defects": ["duplicate_number"]}).defects == ("duplicate_number",)
    _m_totals_gross(data)
    with pytest.raises(ValidationError):
        build(data | {"defects": ["duplicate_number"]})


def test_unknown_defect_names_are_rejected() -> None:
    with pytest.raises(ValidationError):
        build(base_data() | {"defects": ["typo_totals"]})


def test_declared_check_defects_must_really_fail() -> None:
    with pytest.raises(ValidationError, match="passes: totals"):
        build(base_data() | {"defects": ["totals"]})
    data = base_data()
    _m_totals_gross(data)
    with pytest.raises(ValidationError, match="passes: seller_nip"):
        build(data | {"defects": ["totals", "seller_nip"]})


def test_foreign_buyer_defect_needs_a_buyer_other_than_the_organisation() -> None:
    with pytest.raises(ValidationError, match="foreign_buyer_nip"):
        build(base_data() | {"defects": ["foreign_buyer_nip"]})
    data = base_data()
    data["buyer"] = data["seller"] | {"nip": "1132853869", "name": "Inna Firma"}
    assert build(data | {"defects": ["foreign_buyer_nip"]}).defects == ("foreign_buyer_nip",)


def test_repeated_defects_are_rejected() -> None:
    with pytest.raises(ValidationError, match="repeat"):
        build(base_data() | {"defects": ["totals", "totals"]})


def test_vat_is_computed_on_the_per_rate_sum_not_per_line() -> None:
    # Two 23% lines of 0.10 and 0.15: per-rate VAT 0.25 * 23% = 0.0575 -> 0.06,
    # while summing per-line VATs (0.02 + 0.03) would give 0.05.
    data = base_data()
    data["lines"] = [_line(1, "1", "0.10", "23"), _line(2, "1", "0.15", "23")]
    recompute(data)
    assert data["rate_totals"] == [{"rate": "23", "net": "0.25", "vat": "0.06"}]
    assert str(build(data).total_vat) == "0.06"
    data["rate_totals"][0]["vat"] = "0.05"
    sync_totals(data)
    with pytest.raises(ValidationError, match="rate_totals"):
        build(data)


def test_rounding_is_half_up_for_vat_and_lines() -> None:
    data = base_data()
    data["lines"] = [_line(1, "1", "0.10", "5"), _line(2, "0.5", "0.01", "8")]
    recompute(data)
    # 0.10 * 5% = 0.005 -> 0.01; 0.5 * 0.01 = 0.005 -> 0.01 (half-even would give 0.00)
    assert data["lines"][1]["net_value"] == "0.01"
    assert [t["vat"] for t in data["rate_totals"]] == ["0.00", "0.01"]
    assert str(build(data).total_vat) == "0.01"


def test_due_date_equal_to_issue_date_is_accepted() -> None:
    data = base_data()
    data["payment"]["due_date"] = data["issue_date"]
    assert build(data).payment.due_date == date(2026, 11, 1)


def test_non_transfer_payment_may_omit_the_account_but_a_given_one_is_checked() -> None:
    data = base_data()
    data["payment"] = {"due_date": "2026-11-15", "form": "1", "bank_account": None}
    assert build(data).payment.bank_account is None
    data["payment"]["bank_account"] = BAD_NRB
    with pytest.raises(ValidationError, match="bank_account"):
        build(data)


def test_empty_lines_and_rate_totals_are_rejected() -> None:
    for key in ("lines", "rate_totals"):
        data = base_data()
        data[key] = []
        with pytest.raises(ValidationError):
            build(data)


# --------------------------------------------------------- types and canonical forms


def _set(path: list[str | int], value: Any) -> Callable[[Data], None]:
    def mutate(data: Data) -> None:
        target: Any = data
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return mutate


@pytest.mark.parametrize(
    "mutate",
    [
        _set(["lines", 0, "quantity"], 2.0),
        _set(["lines", 0, "unit_net_price"], 10.0),
        _set(["lines", 0, "net_value"], 20.0),
        _set(["total_net"], 35.15),
        _set(["rate_totals", 0, "vat"], 8.06),
    ],
)
def test_floats_are_rejected(mutate: Callable[[Data], None]) -> None:
    data = base_data()
    mutate(data)
    with pytest.raises(ValidationError, match="not float"):
        build(data)


def test_ints_and_decimals_are_accepted_as_amounts() -> None:
    data = base_data()
    data["lines"][0]["quantity"] = 2
    data["lines"][0]["unit_net_price"] = Decimal("10")
    assert str(build(data).lines[0].unit_net_price) == "10.00"


def test_amounts_have_at_most_two_places_and_are_canonicalised() -> None:
    data = base_data()
    data["total_net"] = "35.151"
    with pytest.raises(ValidationError, match="decimal places"):
        build(data)
    data = base_data()
    data["total_net"] = "35.150"  # trailing zeros are not decimal places
    assert str(build(data).total_net) == "35.15"
    data = base_data()
    data["lines"][0]["net_value"] = "20"
    assert str(build(data).lines[0].net_value) == "20.00"
    for bad in ("NaN", "Infinity"):
        with pytest.raises(ValidationError):
            build(base_data() | {"total_net": bad})


@pytest.mark.parametrize(
    ("given", "canonical"),
    [
        ("3.00", "3"),
        ("1.50", "1.5"),
        ("2", "2"),
        ("0.5", "0.5"),
        ("100", "100"),
        ("1E+2", "100"),
        ("0.250000", "0.25"),
        ("12.0", "12"),
    ],
)
def test_quantities_have_no_trailing_zeros(given: str, canonical: str) -> None:
    data = base_data()
    data["lines"][0]["quantity"] = given
    data["lines"][0]["net_value"] = str(_half_up(Decimal(given) * Decimal("10.00")))
    recompute(data)
    assert str(build(data).lines[0].quantity) == canonical


@pytest.mark.parametrize("bad", ["0", "-1", "0.0000001", "1.1234567"])
def test_bad_quantities_are_rejected(bad: str) -> None:
    data = base_data()
    data["lines"][0]["quantity"] = bad
    with pytest.raises(ValidationError):
        build(data)


@pytest.mark.parametrize(
    ("given", "canonical"),
    [
        ("150", "150.00"),
        ("0.1", "0.10"),
        ("0.125", "0.125"),
        ("10.5000", "10.50"),  # superfluous trailing zeros are dropped
        ("0.12500", "0.125"),
        ("1.12345678", "1.12345678"),
    ],
)
def test_unit_prices_have_at_least_two_places(given: str, canonical: str) -> None:
    data = base_data()
    data["lines"][0]["quantity"] = "1"
    data["lines"][0]["unit_net_price"] = given
    data["lines"][0]["net_value"] = str(_half_up(Decimal(given)))
    recompute(data)
    assert str(build(data).lines[0].unit_net_price) == canonical


@pytest.mark.parametrize("bad", ["0", "-5.00", "1.123456789"])
def test_bad_unit_prices_are_rejected(bad: str) -> None:
    data = base_data()
    data["lines"][0]["unit_net_price"] = bad
    with pytest.raises(ValidationError):
        build(data)


def test_text_is_whitespace_collapsed_and_blank_is_rejected() -> None:
    data = base_data()
    data["number"] = "  FV/1   /2026\t"
    data["seller"]["name"] = "Firma\n  Test"
    record = build(data)
    assert record.number == "FV/1 /2026"
    assert record.seller.name == "Firma Test"
    for blank in ("", "   ", "\n\t"):
        with pytest.raises(ValidationError):
            build(base_data() | {"number": blank})


@pytest.mark.parametrize(
    "mutate",
    [
        _set(["seller", "nip"], "525-224-84-81"),
        _set(["seller", "nip"], "52522484811"),
        _set(["seller", "nip"], "0252248481"),  # TNrNIP: first digit not 0
        _set(["seller", "nip"], "5002248481"),  # TNrNIP: digits 2-3 not both 0
        _set(["seller", "country_code"], "pl"),
        _set(["payment", "bank_account"], "PL" + GOOD_NRB),
        _set(["payment", "bank_account"], "61 1090 1014 0000 0712 1981 2874"),
        _set(["currency"], "EUR"),
        _set(["unexpected"], 1),
        _set(["lines", 0, "position"], 0),
        _set(["lines", 0, "vat_rate"], "0"),
        _set(["payment", "form"], "9"),
    ],
)
def test_shape_violations_are_rejected(mutate: Callable[[Data], None]) -> None:
    data = base_data()
    mutate(data)
    with pytest.raises(ValidationError):
        build(data)


# ---------------------------------------------------------------- frozen, helpers


def test_models_are_frozen() -> None:
    record = build(base_data())
    with pytest.raises(ValidationError):
        record.number = "X"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        record.seller.name = "X"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        record.lines[0].quantity = Decimal(5)  # type: ignore[misc]
    with pytest.raises(ValidationError):
        record.payment.due_date = date(2030, 1, 1)  # type: ignore[misc]
    assert isinstance(record.lines, tuple)
    assert isinstance(record.defects, tuple)


def test_with_number_changes_only_the_number() -> None:
    record = generate_invoice_records(seed=3, count=1)[0]
    renamed = with_number(record, "  KOR/ 9 / 2026 ")
    assert renamed.number == "KOR/ 9 / 2026"
    assert record.number != renamed.number  # original untouched
    before = record.model_dump()
    after = renamed.model_dump()
    assert before.pop("number") != after.pop("number")
    assert before == after


def test_with_number_revalidates() -> None:
    record = generate_invoice_records(seed=3, count=1)[0]
    with pytest.raises(ValidationError):
        with_number(record, "   ")
    with pytest.raises(ValidationError):
        with_number(record, "x" * 257)


def test_with_number_keeps_defects_and_waived_inconsistency() -> None:
    data = base_data()
    _m_totals_gross(data)
    record = build(data | {"defects": ["totals"]})
    renamed = with_number(record, "FV/2/2026")
    assert renamed.defects == ("totals",)
    assert renamed.total_gross == record.total_gross


def test_json_round_trip_is_exact() -> None:
    records = [build(base_data()), build(base_data(exempt=True))]
    records += generate_invoice_records(seed=5, count=25)
    for record in records:
        as_json = record_to_json(record)
        text = json.dumps(as_json, sort_keys=True)
        assert record_from_json(json.loads(text)) == record
        assert record_from_json(as_json) == record
        assert record_to_json(record_from_json(json.loads(text))) == as_json


def test_json_form_is_json_safe_with_canonical_strings() -> None:
    as_json = record_to_json(build(base_data()))
    json.dumps(as_json)  # must not raise
    assert as_json["total_gross"] == "43.22"
    assert as_json["lines"][1]["quantity"] == "1.5"
    assert as_json["lines"][0]["quantity"] == "2"
    assert as_json["lines"][0]["unit_net_price"] == "10.00"
    assert as_json["issue_date"] == "2026-11-01"
    assert as_json["payment"]["form"] == "6"
    assert as_json["lines"][0]["vat_rate"] == "23"


def test_organization_party_is_the_buyer() -> None:
    buyer = organization_party()
    assert buyer.nip == BUYER_NIP
    assert buyer.country_code == "PL"
