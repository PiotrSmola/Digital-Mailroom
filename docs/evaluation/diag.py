"""Per-document detail of an evaluation database (run in the tools container, read-only).

Prints, for every evaluated document whose extraction differs from the manifest or whose
outcome is not what the manifest expects: status, mismatching fields (expected vs
extracted), failed findings and uncertain fields. Uses the evaluator's own comparison.
"""

import asyncio
import sys
from pathlib import Path

from sqlalchemy import select

from digital_mailroom.config import get_settings
from digital_mailroom.db.models import Document, ValidationResult
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.status import Stage
from digital_mailroom.tools.eval.metrics import _leaves, _same
from digital_mailroom.tools.synth.manifest import read_manifest

MANIFEST = Path(sys.argv[1])
SPLIT, FORM = sys.argv[2], sys.argv[3]


async def main() -> None:
    entries = {e.sha256: e for e in read_manifest(MANIFEST) if e.split == SPLIT and e.form == FORM}
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    print(f"# Per-document detail ({SPLIT}, {FORM})\n")
    async with factory() as session:
        documents = (await session.scalars(select(Document).order_by(Document.created_at))).all()
        for doc in documents:
            entry = entries.get(doc.sha256)
            if entry is None:
                continue  # supplier history
            expected = dict(_leaves({k: v for k, v in entry.expected.items() if k != "defects"}))
            actual = dict(_leaves(doc.extracted)) if doc.extracted is not None else {}
            wrong = [
                (p, expected.get(p), actual.get(p))
                for p in sorted(expected.keys() | actual.keys())
                if p not in expected or p not in actual or not _same(p, expected[p], actual[p])
            ]
            rows = (
                await session.scalars(
                    select(ValidationResult).where(
                        ValidationResult.document_id == doc.id, ValidationResult.stage == Stage.VALIDATE
                    )
                )
            ).all()
            failed = sorted({f"{r.code}/{r.kind}" for r in rows if not r.passed and r.code != "field_state"})
            uncertain = sorted(
                r.field for r in rows if r.code == "field_state" and str(r.field_state) == "uncertain"
            )
            approved = doc.final is not None
            if not wrong and not entry.defects and approved:
                continue
            print(f"## {entry.path} (layout {entry.layout}, defects {list(entry.defects) or '-'})")
            print(f"- status {doc.status}, approved {approved}")
            for path, exp, act in wrong:
                print(f"- field `{path}`: expected `{exp}`, extracted `{act}`")
            if failed:
                print(f"- failed findings: {', '.join(failed)}")
            if uncertain:
                print(f"- uncertain fields: {', '.join(uncertain)}")
            print()
    await engine.dispose()


asyncio.run(main())
