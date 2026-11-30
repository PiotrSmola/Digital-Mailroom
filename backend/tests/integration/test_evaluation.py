"""Run the evaluator through normal intake, the outbox and the workers."""

from pathlib import Path

from test_s2q_acceptance import Stack, amqp, running, stack

from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.tools.eval.run import _evaluate
from digital_mailroom.tools.synth.manifest import DocForm, read_manifest, write_manifest
from digital_mailroom.tools.synth.records import REFERENCE_DATE

__all__ = ["amqp", "running", "stack"]


async def test_evaluation_scores_an_invoice_received_by_the_pipeline(
    running: Stack, tmp_path: Path
) -> None:
    source = running.settings.examples_dir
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
        running.settings, manifest, original.split, DocForm.KSEF_XML, REFERENCE_DATE, 60.0
    )

    assert result.status is DocumentStatus.APPROVED
    assert result.approved and result.rules_passed and result.correct
    assert {Stage.TEXT, Stage.CLASSIFY, Stage.EXTRACT, Stage.VALIDATE} <= result.seconds.keys()
