from collections.abc import Mapping
from typing import Any

import pytest
from pydantic import JsonValue

from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.tools.eval.metrics import (
    EXTRACTION_AND_RULES,
    EXTRACTION_ONLY,
    FULL_PIPELINE,
    OTHER_DEFECT_RULES,
    HistoryCounts,
    Observation,
    defect_rule,
    markdown,
    percentile,
)
from digital_mailroom.tools.synth.emails import EmailDefect
from digital_mailroom.tools.synth.manifest import DocForm, DocType, ManifestEntry, Split
from digital_mailroom.tools.synth.records import DEFECT_RULES, Defect
from digital_mailroom.tools.synth.trainee_requests import TraineeDefect

EXPECTED: dict[str, JsonValue] = {
    "seller": {"nip": "5832741092"},
    "total_net": "12.00",
    "number": "INV/1",
}


def _manifest(*, defects: tuple[str, ...] = (), path: str = "0001.xml") -> ManifestEntry:
    return ManifestEntry(
        path=path,
        sha256="0" * 64,
        doc_type=DocType.INVOICE,
        form=DocForm.KSEF_XML,
        layout="fa3",
        split=Split.TEST,
        seed=1,
        expected=dict(EXPECTED),
        defects=defects,
    )


def _row(
    *,
    approved: bool,
    extracted: Mapping[str, Any] | None = None,
    doc_type: str | None = "invoice",
    defects: tuple[str, ...] = (),
    seconds: Mapping[Stage, float] | None = None,
    rules_passed: bool = True,
    failed_rules: frozenset[str] = frozenset(),
    variants: Mapping[str, bool] | None = None,
) -> Observation:
    return Observation(
        manifest=_manifest(defects=defects),
        doc_type=doc_type,
        status=DocumentStatus.APPROVED if approved else DocumentStatus.NEEDS_REVIEW,
        extracted=dict(EXPECTED) if extracted is None else extracted,
        approved=approved,
        rules_passed=rules_passed,
        seconds={Stage.VALIDATE: 1.0} if seconds is None else seconds,
        failed_rules=failed_rules,
        variant_approvals=variants or {},
    )


def test_metrics_include_false_approval_and_unnecessary_review() -> None:
    correct = _row(
        approved=False,
        extracted={"seller": {"nip": "PL 583-274-10-92"}, "total_net": "12.0", "number": "INV/1"},
        seconds={Stage.VALIDATE: 0.5},
    )
    wrong = _row(
        approved=True,
        extracted={"seller": {"nip": "5832741092"}, "total_net": "12.00", "number": "INV/2"},
        seconds={Stage.VALIDATE: 1.5},
    )
    assert correct.fields == (3, 3)
    assert wrong.fields == (2, 3)
    report = markdown([correct, wrong], provider="fake")
    assert "| invoice | ksef_xml | 5/6 (83.3%) | 0 |" in report
    assert f"| {FULL_PIPELINE} | 0/1 (0.0%) | 0/1 (0.0%) | 1/1 (100.0%) |" in report
    assert "| validate | 2 | 1.000 |" in report


def test_the_policy_rows_follow_the_plan_names() -> None:
    report = markdown([_row(approved=True)], provider="fake")
    assert f"| {EXTRACTION_ONLY} |" in report
    assert f"| {EXTRACTION_AND_RULES} |" in report
    assert "+ grounding" in FULL_PIPELINE


def test_a_misclassified_document_scores_zero_over_the_union_of_fields() -> None:
    row = _row(
        approved=False,
        doc_type="trainee_request",
        extracted={"trainee_number": "K123456", "number": "INV/1"},
    )
    # Three expected leaves plus one extra extracted leaf; `number` matches but counts 0.
    assert row.fields == (0, 4)
    assert not row.correct
    report = markdown([row], provider="fake")
    assert "| invoice | ksef_xml | 0/4 (0.0%) | 0 |" in report


def test_a_defective_document_needs_attention_even_with_perfect_fields() -> None:
    defective = _row(approved=False, defects=("totals",), failed_rules=frozenset({"totals"}))
    assert defective.fields == (3, 3)
    assert not defective.correct
    report = markdown([defective], provider="fake")
    # Withheld: the one document needing attention; no correct document exists.
    assert f"| {FULL_PIPELINE} | 0/0 (—) | 1/1 (100.0%) | 0/0 (—) |" in report


def test_an_approved_defect_is_an_inaccurate_approval() -> None:
    missed = _row(approved=True, defects=("bank_account_changed",))
    report = markdown([missed], provider="fake")
    assert f"| {FULL_PIPELINE} | 0/1 (0.0%) | 0/1 (0.0%) | 0/0 (—) |" in report
    assert (
        "| bank_account_changed | `bank_account_changed` | 1 | 0/1 (0.0%) | 0/1 (0.0%) |" in report
    )


def test_defect_rows_report_withheld_and_the_rule_that_fired() -> None:
    caught = _row(
        approved=False,
        defects=("bank_account_changed",),
        failed_rules=frozenset({"bank_account_changed"}),
    )
    other_rule = _row(
        approved=False, defects=("foreign_buyer_nip",), failed_rules=frozenset({"totals"})
    )
    report = markdown([caught, other_rule], provider="fake")
    assert (
        "| bank_account_changed | `bank_account_changed` | 1 | 1/1 (100.0%) | 1/1 (100.0%) |"
        in report
    )
    assert "| foreign_buyer_nip | `buyer_organization` | 1 | 1/1 (100.0%) | 0/1 (0.0%) |" in report


def test_variant_rows_follow_the_pipeline_rows() -> None:
    rows = [
        _row(approved=True, variants={"Model transcript": False, "Tesseract and transcript": True}),
        _row(
            approved=False,
            defects=("totals",),
            variants={"Model transcript": False, "Tesseract and transcript": True},
        ),
    ]
    report = markdown(rows, provider="ollama", models=("gemma4:12b-it-qat",))
    lines = report.splitlines()
    full = lines.index(f"| {FULL_PIPELINE} | 1/1 (100.0%) | 1/1 (100.0%) | 0/1 (0.0%) |")
    assert lines[full + 1] == "| Model transcript | 0/0 (—) | 1/1 (100.0%) | 1/1 (100.0%) |"
    assert lines[full + 2] == "| Tesseract and transcript | 1/2 (50.0%) | 0/1 (0.0%) | 0/1 (0.0%) |"
    assert "models `gemma4:12b-it-qat`" in report


def test_document_time_mean_and_percentiles() -> None:
    rows = [
        _row(approved=True, seconds={Stage.TEXT: 1.0, Stage.VALIDATE: float(n)}) for n in range(20)
    ]
    report = markdown(rows, provider="fake")
    # Totals 1..20: mean 10.5, nearest-rank p50 = 10, p95 = 19.
    assert "| 20 documents | 10.500 | 10.000 | 19.000 | 20.000 |" in report
    assert rows[3].total_seconds == 4.0


def test_percentile_uses_the_nearest_rank() -> None:
    assert percentile([5.0], 0.95) == 5.0
    assert percentile([3.0, 1.0, 2.0, 4.0], 0.5) == 2.0
    assert percentile([3.0, 1.0, 2.0, 4.0], 0.95) == 4.0
    with pytest.raises(ValueError):
        percentile([], 0.5)


def test_the_history_count_is_reported() -> None:
    counts = HistoryCounts(automatic=3, reviewed=1, missing=1, lost=1)
    assert counts.total == 5
    report = markdown([_row(approved=True)], provider="fake", history=counts)
    assert (
        "Supplier account history: 5 earlier (dev) invoices of the evaluated sellers went "
        "through the pipeline before the run, not scored: 3 approved automatically, 1 approved "
        "by a reviewer after review, 1 not approved, 1 no longer approved at the end." in report
    )
    for history in (None, HistoryCounts()):
        assert "account history" not in markdown(
            [_row(approved=True)], provider="fake", history=history
        )


def test_every_manifest_defect_names_a_rule() -> None:
    for defect in Defect:
        assert defect_rule(defect.value) == DEFECT_RULES[defect]
    for name in (*TraineeDefect, *EmailDefect):
        assert defect_rule(name.value) == OTHER_DEFECT_RULES[name]
    with pytest.raises(ValueError):
        defect_rule("not_a_defect")
