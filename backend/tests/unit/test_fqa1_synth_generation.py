"""Final QA, stage 1: split-payment cap and sibling numbers over many seeds."""

import re
from collections import Counter
from decimal import Decimal

import pytest

from digital_mailroom.domain.rules.consistency import consistency_problems
from digital_mailroom.tools.synth import records as records_module
from digital_mailroom.tools.synth.catalogue import NUMBER_STYLES, SELLER_KINDS
from digital_mailroom.tools.synth.records import (
    MPP_THRESHOLD,
    InvoiceRecord,
    generate_invoice_records,
    sibling_numbers,
    with_number,
)

ANNEX_NAMES = {item.name for kind in SELLER_KINDS for item in kind.items if item.annex_15}
SEEDS = range(1, 9)
PER_SEED = 60


def _shape(number: str) -> str:
    return re.sub(r"\d+", "#", number)


def _has_annex(record: InvoiceRecord) -> bool:
    return any(line.name in ANNEX_NAMES for line in record.lines)


@pytest.fixture(scope="module")
def dataset() -> list[InvoiceRecord]:
    return [r for seed in SEEDS for r in generate_invoice_records(seed, PER_SEED)]


def test_no_annex_15_invoice_exceeds_the_split_payment_threshold(
    dataset: list[InvoiceRecord],
) -> None:
    assert ANNEX_NAMES
    annex = [r for r in dataset if _has_annex(r)]
    assert len(annex) >= 5  # the check must actually be exercised
    for record in annex:
        assert record.total_gross <= MPP_THRESHOLD, record.number
    assert Decimal("15000.00") == MPP_THRESHOLD


def test_all_records_are_consistent_with_zero_tolerance(dataset: list[InvoiceRecord]) -> None:
    for record in dataset:
        assert consistency_problems(record, tolerance=Decimal(0)) == []


def test_records_without_annex_15_lines_equal_the_uncapped_baseline(
    dataset: list[InvoiceRecord], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(records_module, "_cap_annex_15", lambda specs: None)
    baseline = [r for seed in SEEDS for r in generate_invoice_records(seed, PER_SEED)]
    monkeypatch.undo()
    assert len(baseline) == len(dataset)
    changed = 0
    for capped, raw in zip(dataset, baseline, strict=True):
        if not _has_annex(raw) or raw.total_gross <= MPP_THRESHOLD:
            assert capped == raw
        else:
            changed += 1
            assert capped.total_gross <= MPP_THRESHOLD
            assert capped.number == raw.number
            assert capped.seller == raw.seller
            assert capped.payment == raw.payment
            assert [(x.name, x.unit_net_price) for x in capped.lines] == [
                (x.name, x.unit_net_price) for x in raw.lines
            ]
    assert changed >= 1  # the baseline really violates the threshold somewhere


# ------------------------------------------------------------------ sibling numbers


def test_three_forms_get_three_distinct_numbers_in_the_sellers_style(
    dataset: list[InvoiceRecord],
) -> None:
    for record in dataset:
        numbers = sibling_numbers(record, 3)
        assert numbers[0] == record.number
        assert len(set(numbers)) == 3
        assert len({_shape(n) for n in numbers}) == 1, numbers
        with_number(record, numbers[2])  # still a valid record


def test_every_catalogue_style_occurs_and_continues_the_running_number(
    dataset: list[InvoiceRecord],
) -> None:
    shapes = {_shape(style.format(seq=1, mm="01", yyyy="2026", yy="26")) for style in NUMBER_STYLES}
    assert {_shape(r.number) for r in dataset} == shapes
    for record in dataset[:100]:
        first, second, third = (
            [int(x) for x in re.findall(r"\d+", n)] for n in sibling_numbers(record, 3)
        )
        assert [b - a for a, b in zip(first, second, strict=True)].count(1) == 1
        assert [c - b for b, c in zip(second, third, strict=True)].count(1) == 1


def test_unknown_style_gets_a_suffix_and_counts_are_checked(dataset: list[InvoiceRecord]) -> None:
    record = with_number(dataset[0], "X/1")
    assert sibling_numbers(record, 3) == ("X/1", "X/1-2", "X/1-3")
    assert sibling_numbers(record, 1) == ("X/1",)
    for bad in (0, -1):
        with pytest.raises(ValueError):
            sibling_numbers(record, bad)


def test_no_collisions_across_200_records() -> None:
    records = generate_invoice_records(20261115, 200)
    seen = Counter(
        (record.seller.nip, number) for record in records for number in sibling_numbers(record, 3)
    )
    assert len(seen) == 600
    assert max(seen.values()) == 1
