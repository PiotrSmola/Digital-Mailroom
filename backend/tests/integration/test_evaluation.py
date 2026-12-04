"""Run the evaluator through normal intake, the outbox and the workers."""

import random
from datetime import UTC, datetime, time
from pathlib import Path

from sqlalchemy import func, select
from test_s2q_acceptance import Stack, amqp, empty_stack

from digital_mailroom.db.models import Document, ReviewChange
from digital_mailroom.db.trainees import Trainee
from digital_mailroom.domain.rules.bank_account import generate_nrb
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.pipeline.contracts import BANK_ACCOUNT_CHANGED
from digital_mailroom.tools.eval.history import APPROVED_STATUSES, history_lost, submit_history
from digital_mailroom.tools.eval.metrics import HistoryCounts
from digital_mailroom.tools.eval.run import _evaluate
from digital_mailroom.tools.synth.ksef_xml import render_ksef_xml
from digital_mailroom.tools.synth.manifest import (
    DocForm,
    ManifestEntry,
    Split,
    invoice_entry,
    read_manifest,
    write_manifest,
)
from digital_mailroom.tools.synth.records import (
    REFERENCE_DATE,
    Defect,
    InvoiceRecord,
    with_number,
)

__all__ = ["amqp", "empty_stack"]


def _example_xml(stack: Stack) -> tuple[ManifestEntry, bytes]:
    source = stack.settings.examples_dir
    entry = next(
        item for item in read_manifest(source / "manifest.jsonl") if item.form is DocForm.KSEF_XML
    )
    return entry, (source / entry.path).read_bytes()


def _xml_entry(corpus: Path, name: str, record: InvoiceRecord, split: Split) -> ManifestEntry:
    data = render_ksef_xml(record)
    path = f"invoice/ksef_xml/{name}.xml"
    (corpus / path).parent.mkdir(parents=True, exist_ok=True)
    (corpus / path).write_bytes(data)
    return invoice_entry(
        path=path,
        data=data,
        record=record,
        form=DocForm.KSEF_XML,
        layout="fa3",
        split=split,
        seed=1,
    )


async def test_evaluation_scores_an_invoice_received_by_the_pipeline(
    empty_stack: Stack, tmp_path: Path
) -> None:
    await empty_stack.start_workers()
    await empty_stack.start_relays(1)
    original, data = _example_xml(empty_stack)
    corpus = tmp_path / "evaluation"
    copy = corpus / original.path
    copy.parent.mkdir(parents=True)
    copy.write_bytes(data)
    manifest = corpus / "manifest.jsonl"
    write_manifest(manifest, [original])

    run = await _evaluate(
        empty_stack.settings, manifest, original.split, DocForm.KSEF_XML, REFERENCE_DATE, 60.0
    )

    (result,) = run.observations
    # A first invoice of a new supplier is approved (`new_supplier_account` only informs).
    assert result.status is DocumentStatus.APPROVED
    assert result.correct
    assert result.approved and result.rules_passed
    assert not result.failed_rules
    assert {Stage.TEXT, Stage.CLASSIFY, Stage.EXTRACT, Stage.VALIDATE} <= result.seconds.keys()
    async with empty_stack.factory() as session:
        # The evaluator loads the trainee roster itself.
        assert await session.scalar(select(func.count()).select_from(Trainee))


async def test_evaluation_preloads_the_approved_account_history(
    empty_stack: Stack, tmp_path: Path
) -> None:
    await empty_stack.start_workers()
    await empty_stack.start_relays(1)
    original, _ = _example_xml(empty_stack)
    approved = original.expected_invoice()
    corpus = tmp_path / "evaluation"
    returning = with_number(approved, approved.number + "-R")
    data = returning.model_dump()
    data["number"] = approved.number + "-C"
    account = generate_nrb(random.Random(5))
    assert account != approved.payment.bank_account
    data["payment"]["bank_account"] = account
    data["defects"] = (Defect.BANK_ACCOUNT_CHANGED,)
    changed = InvoiceRecord.model_validate(data)
    entries = [
        _xml_entry(corpus, "0000", approved, Split.DEV),
        _xml_entry(corpus, "0001", returning, Split.TEST),
        _xml_entry(corpus, "0002", changed, Split.TEST),
    ]
    manifest = corpus / "manifest.jsonl"
    write_manifest(manifest, entries)

    run = await _evaluate(
        empty_stack.settings, manifest, Split.TEST, DocForm.KSEF_XML, REFERENCE_DATE, 60.0
    )

    # The dev invoice went through the pipeline first and was approved automatically.
    assert run.history == HistoryCounts(automatic=1)
    known, fraud = run.observations
    assert known.approved and known.correct and not known.failed_rules
    assert not fraud.approved and fraud.failed_rules == {BANK_ACCOUNT_CHANGED}
    async with empty_stack.factory() as session:
        anchor = await session.scalar(
            select(Document).where(Document.original_filename == "0000.xml")
        )
        assert anchor is not None and anchor.status in APPROVED_STATUSES
        assert anchor.reviewer_id is None and anchor.reviewed_at is None
        assert anchor.final is not None and anchor.final["number"] == approved.number


async def test_a_history_invoice_sent_to_review_is_approved_by_the_reviewer(
    empty_stack: Stack, tmp_path: Path
) -> None:
    await empty_stack.start_workers()
    await empty_stack.start_relays(1)
    original, _ = _example_xml(empty_stack)
    clean = original.expected_invoice()
    data = clean.model_dump()
    data["total_gross"] = clean.total_gross + 1
    data["defects"] = (Defect.TOTALS,)
    # The file has a wrong gross; the manifest holds what a careful reviewer would approve.
    rendered = render_ksef_xml(InvoiceRecord.model_validate(data))
    path = tmp_path / "0000.xml"
    path.write_bytes(rendered)
    entry = invoice_entry(
        path="0000.xml",
        data=rendered,
        record=clean,
        form=DocForm.KSEF_XML,
        layout="fa3",
        split=Split.DEV,
        seed=1,
    )
    engine_factory = empty_stack.factory
    now = datetime.combine(REFERENCE_DATE, time(12), tzinfo=UTC)

    counts, ids = await submit_history(
        engine_factory,
        empty_stack.settings.data_dir,
        [(entry, path)],
        now=now,
        max_bytes=empty_stack.settings.max_upload_bytes,
        document_timeout=60.0,
    )

    assert counts == HistoryCounts(reviewed=1)
    async with engine_factory() as session:
        (document,) = (await session.scalars(select(Document).where(Document.id.in_(ids)))).all()
        assert document.status in APPROVED_STATUSES
        assert document.final is not None
        assert document.final["total_gross"] == str(clean.total_gross)
        assert document.reviewer_id is not None and document.reviewed_at is not None
        # Real review times: never before the document was received.
        assert document.reviewed_at >= document.created_at
        journal = await session.scalar(
            select(ReviewChange).where(ReviewChange.document_id == document.id)
        )
        assert journal is not None and journal.action == "approve"
    assert await history_lost(engine_factory, ids) == 0
