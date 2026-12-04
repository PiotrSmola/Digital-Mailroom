"""`--invoice-defects`: every labelled defect breaks its own rule, and only that one.

The evaluation database is simulated per form as the evaluator builds it: for the test
split, the dev split's clean invoices of the evaluated sellers run first and are approved
(`tools.eval.history.history_entries`); every earlier evaluated invoice is in the
database too (the duplicate rule sees it), and the clean ones are approved (the supplier
checks trust them). Clean records must trip no supplier check either: no seller name
shared by two NIPs, no account shared by two sellers.
"""

import uuid
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

import pytest

from digital_mailroom.domain.rules.nip import is_valid_nip
from digital_mailroom.pipeline.contracts import (
    BANK_ACCOUNT_CHANGED,
    BANK_ACCOUNT_OTHER_SELLER,
    SELLER_NAME_OTHER_NIP,
)
from digital_mailroom.pipeline.stages.validate import rule_findings
from digital_mailroom.review.bank_history import seller_name_key
from digital_mailroom.tools.eval.history import history_entries
from digital_mailroom.tools.synth.cli import (
    DEFECT_EVERY,
    DEV_DEFECTS,
    TEST_DEFECTS,
    InvoicePlan,
    Options,
    generate_dataset,
    invoice_plan,
)
from digital_mailroom.tools.synth.manifest import DocForm, ManifestEntry, Split
from digital_mailroom.tools.synth.records import (
    DEFECT_RULES,
    HISTORY_DEFECTS,
    REFERENCE_DATE,
    Defect,
    generate_invoice_records,
    with_defect,
)

COUNT = 80


@pytest.fixture(scope="module")
def entries(tmp_path_factory: pytest.TempPathFactory) -> list[ManifestEntry]:
    out = tmp_path_factory.mktemp("defects")
    options = Options(out=out, seed=7, count=COUNT, forms=(DocForm.KSEF_XML,), invoice_defects=True)
    return generate_dataset(options)


def _failed_rules(
    entry: ManifestEntry, history: Sequence[ManifestEntry], earlier: Sequence[ManifestEntry]
) -> set[str]:
    invoice = entry.expected_invoice()
    others = [
        other
        for other in (*history, *earlier)
        if other.expected_invoice().seller.nip == invoice.seller.nip
        and other.expected_invoice().number == invoice.number
    ]
    findings = rule_findings(
        invoice, reference_date=REFERENCE_DATE, duplicates=[uuid.uuid4() for _ in others]
    )
    failed = {finding.code for finding in findings if not finding.passed}
    # `review.bank_history.invoice_supplier_findings`, trust on first use: every invoice
    # approved before (the history, and the earlier evaluated invoices without a defect).
    approved = [other.expected_invoice() for other in (*history, *earlier) if not other.defects]
    if not is_valid_nip(invoice.seller.nip):
        return failed
    account = invoice.payment.bank_account
    accounts = {
        other.payment.bank_account for other in approved if other.seller.nip == invoice.seller.nip
    }
    if accounts and account not in accounts:
        failed.add(BANK_ACCOUNT_CHANGED)
    if any(
        other.payment.bank_account == account and other.seller.nip != invoice.seller.nip
        for other in approved
    ):
        failed.add(BANK_ACCOUNT_OTHER_SELLER)
    key = seller_name_key(invoice.seller.name)
    if any(
        seller_name_key(other.seller.name) == key and other.seller.nip != invoice.seller.nip
        for other in approved
    ):
        failed.add(SELLER_NAME_OTHER_NIP)
    return failed


def test_every_labelled_defect_fires_its_own_rule(entries: list[ManifestEntry]) -> None:
    for split in Split:
        evaluated = [entry for entry in entries if entry.split is split]
        history: list[ManifestEntry] = []
        if split is Split.TEST:
            dev = [(entry, Path(entry.path)) for entry in entries if entry.split is Split.DEV]
            history = [entry for entry, _ in history_entries(dev, evaluated)]
        for position, entry in enumerate(evaluated):
            expected = {DEFECT_RULES[Defect(name)] for name in entry.defects}
            assert _failed_rules(entry, history, evaluated[:position]) == expected, entry.path


def test_defects_cover_every_kind_at_about_a_fifth(entries: list[ManifestEntry]) -> None:
    labelled = Counter(name for entry in entries for name in entry.defects)
    assert set(labelled) == {defect.value for defect in (*TEST_DEFECTS, *DEV_DEFECTS)}
    assert 0.15 <= sum(labelled.values()) / len(entries) <= 0.25
    test_labels = {name for entry in entries if entry.split is Split.TEST for name in entry.defects}
    assert {defect.value for defect in HISTORY_DEFECTS} <= test_labels
    dev_labels = {name for entry in entries if entry.split is Split.DEV for name in entry.defects}
    assert not dev_labels & {defect.value for defect in HISTORY_DEFECTS}


def test_returning_sellers_keep_their_approved_account(entries: list[ManifestEntry]) -> None:
    dev = [(entry, Path(entry.path)) for entry in entries if entry.split is Split.DEV]
    test = [entry for entry in entries if entry.split is Split.TEST]
    accounts = {
        entry.expected_invoice().seller.nip: entry.expected_invoice().payment.bank_account
        for entry, _ in history_entries(dev, test)
    }
    returning = [
        entry
        for entry in test
        if not entry.defects and entry.expected_invoice().seller.nip in accounts
    ]
    assert returning
    for entry in returning:
        invoice = entry.expected_invoice()
        assert invoice.payment.bank_account == accounts[invoice.seller.nip]


def test_a_record_does_not_depend_on_the_count(
    entries: list[ManifestEntry], tmp_path: Path
) -> None:
    shorter = generate_dataset(
        Options(out=tmp_path, seed=7, count=30, forms=(DocForm.KSEF_XML,), invoice_defects=True)
    )
    assert shorter == entries[:30]


def test_the_plan_falls_back_without_an_anchor() -> None:
    first_defect = 7 % DEFECT_EVERY
    assert invoice_plan(7, Split.TEST, first_defect, has_anchor=True) == InvoicePlan(
        defect=TEST_DEFECTS[0]
    )
    assert invoice_plan(7, Split.TEST, first_defect, has_anchor=False) == InvoicePlan(
        defect=Defect.TOTALS
    )
    returning = (7 + 2) % DEFECT_EVERY
    assert invoice_plan(7, Split.TEST, returning, has_anchor=True).returning
    assert invoice_plan(7, Split.TEST, returning, has_anchor=False) == InvoicePlan()
    assert invoice_plan(7, Split.DEV, returning, has_anchor=True) == InvoicePlan()


def test_history_defects_need_an_anchor() -> None:
    record, anchor = generate_invoice_records(3, 2)
    for defect in HISTORY_DEFECTS:
        with pytest.raises(ValueError, match="needs anchor"):
            with_defect(record, defect, seed=3, index=1, reference_date=REFERENCE_DATE)
    with pytest.raises(ValueError, match="takes no anchor"):
        with_defect(
            record, Defect.TOTALS, seed=3, index=1, reference_date=REFERENCE_DATE, anchor=anchor
        )
    with pytest.raises(ValueError, match="not generated"):
        with_defect(record, Defect.LINE_POSITIONS, seed=3, index=1, reference_date=REFERENCE_DATE)


def test_the_account_defect_names_the_pipeline_finding() -> None:
    assert DEFECT_RULES[Defect.BANK_ACCOUNT_CHANGED] == BANK_ACCOUNT_CHANGED
