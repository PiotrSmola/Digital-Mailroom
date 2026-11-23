"""Behaviour of `generate_invoice_records`, checked with independent oracles."""

import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

import pytest

from digital_mailroom.domain.rules.bank_account import is_valid_nrb
from digital_mailroom.domain.rules.nip import is_valid_nip
from digital_mailroom.tools.synth.records import (
    DEFAULT_SEED,
    MPP_THRESHOLD,
    REFERENCE_DATE,
    InvoiceRecord,
    PaymentForm,
    VatRate,
    generate_invoice_records,
    organization_party,
    record_to_json,
    sibling_numbers,
    with_number,
)

_SAMPLE = 400


@pytest.fixture(scope="module")
def sample() -> list[InvoiceRecord]:
    return generate_invoice_records(seed=42, count=_SAMPLE)


def _dump(records: list[InvoiceRecord]) -> str:
    return json.dumps([record_to_json(r) for r in records], sort_keys=True, ensure_ascii=False)


def _cents(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def test_same_seed_gives_identical_serialised_bytes() -> None:
    first = _dump(generate_invoice_records(seed=7, count=30))
    second = _dump(generate_invoice_records(seed=7, count=30))
    assert first.encode("utf-8") == second.encode("utf-8")


def test_default_arguments_are_deterministic() -> None:
    assert _dump(generate_invoice_records()) == _dump(
        generate_invoice_records(DEFAULT_SEED, 20, REFERENCE_DATE)
    )
    assert len(generate_invoice_records()) == 20


def test_prefix_stability() -> None:
    small = generate_invoice_records(seed=9, count=12)
    large = generate_invoice_records(seed=9, count=40)
    assert len(small) == 12
    assert len(large) == 40
    assert _dump(small) == _dump(large[:12])
    single = generate_invoice_records(seed=9, count=1)
    assert _dump(single) == _dump(large[:1])


def test_different_seeds_differ() -> None:
    first = generate_invoice_records(seed=1, count=10)
    second = generate_invoice_records(seed=2, count=10)
    assert _dump(first) != _dump(second)
    assert {r.seller.nip for r in first}.isdisjoint({r.seller.nip for r in second})


def test_zero_count_is_empty_and_negative_raises() -> None:
    assert generate_invoice_records(seed=1, count=0) == []
    with pytest.raises(ValueError, match="negative"):
        generate_invoice_records(seed=1, count=-1)


def test_output_does_not_depend_on_hash_randomisation() -> None:
    code = (
        "import hashlib, json;"
        "from digital_mailroom.tools.synth.records import generate_invoice_records as g, "
        "record_to_json as j;"
        "print(hashlib.sha256(json.dumps([j(r) for r in g(seed=4, count=15)], "
        "sort_keys=True).encode()).hexdigest())"
    )
    digests = set()
    for hash_seed in ("1", "12345"):
        env = {**os.environ, "PYTHONHASHSEED": hash_seed}
        result = subprocess.run(  # noqa: S603
            [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True
        )
        digests.add(result.stdout.strip())
    assert len(digests) == 1
    here = hashlib.sha256(
        json.dumps(
            [record_to_json(r) for r in generate_invoice_records(seed=4, count=15)],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    assert digests == {here}


def test_dates_stay_in_the_documented_window(sample: list[InvoiceRecord]) -> None:
    for record in sample:
        assert REFERENCE_DATE - timedelta(days=60) <= record.issue_date <= REFERENCE_DATE
        assert record.sale_date <= record.issue_date
        assert record.issue_date - record.sale_date <= timedelta(days=5)
        assert 7 <= (record.payment.due_date - record.issue_date).days <= 30
    issue_offsets = {(REFERENCE_DATE - r.issue_date).days for r in sample}
    assert min(issue_offsets) <= 2
    assert max(issue_offsets) >= 58  # the window is really used


def test_dates_follow_a_custom_reference_date() -> None:
    reference = date(2024, 2, 29)
    records = generate_invoice_records(seed=3, count=60, reference_date=reference)
    for record in records:
        assert reference - timedelta(days=60) <= record.issue_date <= reference
    assert max(r.issue_date for r in records) > reference - timedelta(days=15)


def test_sale_dates_are_not_always_the_issue_date(sample: list[InvoiceRecord]) -> None:
    assert any(r.sale_date == r.issue_date for r in sample)
    assert any(r.sale_date != r.issue_date for r in sample)


def test_lines_are_one_to_six_and_all_counts_occur(sample: list[InvoiceRecord]) -> None:
    counts = {len(r.lines) for r in sample}
    assert counts <= set(range(1, 7))
    assert counts == set(range(1, 7))
    for record in sample:
        assert [line.position for line in record.lines] == list(range(1, len(record.lines) + 1))
        assert len({line.name for line in record.lines}) == len(record.lines)


def test_buyer_is_the_organisation_and_seller_is_someone_else(
    sample: list[InvoiceRecord],
) -> None:
    buyer = organization_party()
    for record in sample:
        assert record.buyer == buyer
        assert record.seller.nip != buyer.nip
        assert record.seller.name != buyer.name
        assert record.seller.country_code == "PL"
        assert re.fullmatch(r"\d{2}-\d{3} .+", record.seller.address_line2)
        assert record.place_of_issue in record.seller.address_line2


def test_sellers_vary(sample: list[InvoiceRecord]) -> None:
    assert len({r.seller.nip for r in sample}) > _SAMPLE * 0.95
    assert len({r.seller.name for r in sample}) > _SAMPLE * 0.8


def test_identifiers_and_payment(sample: list[InvoiceRecord]) -> None:
    for record in sample:
        assert is_valid_nip(record.seller.nip)
        assert is_valid_nip(record.buyer.nip)
        assert record.payment.form is PaymentForm.TRANSFER
        assert record.payment.bank_account is not None
        assert is_valid_nrb(record.payment.bank_account)
        assert record.currency == "PLN"
        assert record.defects == ()


def test_all_vat_rates_and_exemption_appear(sample: list[InvoiceRecord]) -> None:
    seen = {line.vat_rate for record in sample for line in record.lines}
    # `0 KR` is supported by the model and the renderers but not generated.
    assert seen == set(VatRate) - {VatRate.RATE_0}
    exempt = [r for r in sample if r.has_exempt_lines]
    plain = [r for r in sample if not r.has_exempt_lines]
    assert exempt
    assert plain
    assert all(r.exemption_basis for r in exempt)
    assert all(r.exemption_basis is None for r in plain)
    # invoices mixing several rates exist
    assert any(len(r.rate_totals) > 1 for r in sample)


def test_generated_arithmetic_matches_an_independent_oracle(sample: list[InvoiceRecord]) -> None:
    percent = {"23": 23, "8": 8, "5": 5, "zw": 0}
    for record in sample:
        nets: dict[str, Decimal] = {}
        for line in record.lines:
            assert line.net_value == _cents(line.quantity * line.unit_net_price)
            nets[line.vat_rate.value] = nets.get(line.vat_rate.value, Decimal(0)) + line.net_value
        assert [t.rate.value for t in record.rate_totals] == [
            rate for rate in ("23", "8", "5", "zw") if rate in nets
        ]
        for total in record.rate_totals:
            rate = total.rate.value
            assert total.net == nets[rate]
            assert total.vat == _cents(nets[rate] * percent[rate] / 100)
        assert record.total_net == sum(nets.values(), Decimal(0))
        assert record.total_vat == sum((t.vat for t in record.rate_totals), Decimal(0))
        assert record.total_gross == record.total_net + record.total_vat
        assert record.total_gross > 0


def test_number_formats_vary(sample: list[InvoiceRecord]) -> None:
    shapes = {re.sub(r"\d+", "9", r.number) for r in sample}
    assert len(shapes) >= 4
    assert len({r.number for r in sample}) > _SAMPLE * 0.8
    for record in sample:
        assert any(ch.isdigit() for ch in record.number)
        assert record.number == record.number.strip()


def test_numbers_use_the_issue_year(sample: list[InvoiceRecord]) -> None:
    for record in sample:
        years = re.findall(r"(?<!\d)(\d{4}|\d{2})(?!\d)", record.number)
        assert years  # every style carries some number; year forms must match the issue date
        full = [y for y in years if len(y) == 4 and y.startswith("20")]
        assert all(y == str(record.issue_date.year) for y in full)


def test_text_is_canonical(sample: list[InvoiceRecord]) -> None:
    for record in sample:
        for text in (record.number, record.seller.name, record.seller.address_line1):
            assert text == " ".join(text.split())
        for line in record.lines:
            assert line.quantity == line.quantity.normalize() or line.quantity == int(line.quantity)
            assert str(line.net_value).count(".") == 1
            assert len(str(line.net_value).split(".")[1]) == 2


def test_invoices_with_annex_15_goods_stay_within_the_split_payment_threshold() -> None:
    laptop = "Laptop"
    capped = 0
    for seed in (1, 2, 3, 42, DEFAULT_SEED):
        for record in generate_invoice_records(seed=seed, count=300):
            if any(line.name.startswith(laptop) for line in record.lines):
                capped += 1
                assert record.total_gross <= MPP_THRESHOLD == Decimal("15000.00")
    assert capped > 20  # laptops really occur


def test_sibling_numbers_continue_the_running_number_in_the_same_style() -> None:
    base = generate_invoice_records(seed=1, count=1)[0]
    cases = {
        "FV/12/11/2026": ("FV/12/11/2026", "FV/13/11/2026", "FV/14/11/2026"),
        "2026/11/0099": ("2026/11/0099", "2026/11/0100", "2026/11/0101"),
        "F-00007/2026": ("F-00007/2026", "F-00008/2026", "F-00009/2026"),
        "FV 9/2026": ("FV 9/2026", "FV 10/2026", "FV 11/2026"),
        "999/11/26": ("999/11/26", "1000/11/26", "1001/11/26"),
        "FS/2026/000123": ("FS/2026/000123", "FS/2026/000124", "FS/2026/000125"),
        "ABC 1": ("ABC 1", "ABC 1-2", "ABC 1-3"),  # no catalogue style: suffix
    }
    record = base.model_copy(update={"issue_date": date(2026, 11, 3)})
    for number, expected in cases.items():
        assert sibling_numbers(record.model_copy(update={"number": number}), 3) == expected
    assert sibling_numbers(record, 1) == (record.number,)
    with pytest.raises(ValueError, match="at least 1"):
        sibling_numbers(record, 0)


def test_sibling_numbers_of_generated_records_are_distinct_and_valid() -> None:
    for record in generate_invoice_records(seed=11, count=100):
        numbers = sibling_numbers(record, 3)
        assert numbers[0] == record.number
        assert len(set(numbers)) == 3
        for number in numbers:
            assert with_number(record, number).number == number
        # generated numbers always follow a catalogue style, never the suffix fallback
        assert not numbers[1].startswith(record.number + "-")
