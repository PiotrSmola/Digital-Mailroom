"""Run the evaluator through normal intake, the outbox and the workers."""

from pathlib import Path

from test_s2q_acceptance import Stack, amqp, empty_stack

from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.tools.eval.run import _evaluate
from digital_mailroom.tools.synth.manifest import DocForm, read_manifest, write_manifest
from digital_mailroom.tools.synth.records import REFERENCE_DATE

__all__ = ["amqp", "empty_stack"]


async def test_evaluation_scores_an_invoice_received_by_the_pipeline(
    empty_stack: Stack, tmp_path: Path
) -> None:
    await empty_stack.start_workers()
    await empty_stack.start_relays(1)
    source = empty_stack.settings.examples_dir
    original = next(
        item for item in read_manifest(source / "manifest.jsonl") if item.form is DocForm.KSEF_XML
    )
    corpus = tmp_path / "evaluation"
    copy = corpus / original.path
    copy.parent.mkdir(parents=True)
    copy.write_bytes((source / original.path).read_bytes())
    manifest = corpus / "manifest.jsonl"
    write_manifest(manifest, [original])

    (result,) = await _evaluate(
        empty_stack.settings, manifest, original.split, DocForm.KSEF_XML, REFERENCE_DATE, 60.0
    )

    assert result.status is DocumentStatus.NEEDS_REVIEW
    assert result.correct
    assert not result.approved and not result.rules_passed
    assert {Stage.TEXT, Stage.CLASSIFY, Stage.EXTRACT, Stage.VALIDATE} <= result.seconds.keys()
