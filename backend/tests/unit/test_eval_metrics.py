from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.tools.eval.metrics import Observation, markdown
from digital_mailroom.tools.synth.manifest import DocForm, DocType, ManifestEntry, Split


def test_metrics_include_false_approval_and_unnecessary_review() -> None:
    manifest = ManifestEntry(
        path="0001.xml",
        sha256="0" * 64,
        doc_type=DocType.INVOICE,
        form=DocForm.KSEF_XML,
        layout="fa3",
        split=Split.TEST,
        seed=1,
        expected={"seller": {"nip": "5832741092"}, "total_net": "12.00", "number": "INV/1"},
    )
    correct = Observation(
        manifest=manifest,
        doc_type="invoice",
        status=DocumentStatus.NEEDS_REVIEW,
        extracted={"seller": {"nip": "PL 583-274-10-92"}, "total_net": "12.0", "number": "INV/1"},
        approved=False,
        rules_passed=True,
        seconds={Stage.VALIDATE: 0.5},
    )
    wrong = Observation(
        manifest=manifest,
        doc_type="invoice",
        status=DocumentStatus.APPROVED,
        extracted={"seller": {"nip": "5832741092"}, "total_net": "12.00", "number": "INV/2"},
        approved=True,
        rules_passed=True,
        seconds={Stage.VALIDATE: 1.5},
    )
    assert correct.fields == (3, 3)
    assert wrong.fields == (2, 3)
    report = markdown([correct, wrong], provider="fake")
    assert "| invoice | ksef_xml | 5/6 (83.3%) | 0 |" in report
    assert "| Full pipeline | 0/1 (0.0%) | 0/1 (0.0%) | 1/1 (100.0%) |" in report
    assert "| validate | 2 | 1.000 |" in report
