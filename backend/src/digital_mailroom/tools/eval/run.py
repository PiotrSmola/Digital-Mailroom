"""Submit a corpus through the relay and workers of a fresh local Compose project."""

import argparse
import asyncio
import sys
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, time
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.config import Settings, get_settings
from digital_mailroom.db.models import Document, StageRun, ValidationResult
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.status import DocumentStatus, Stage, StageOutcome
from digital_mailroom.intake.service import ingest
from digital_mailroom.pipeline.contracts import FIELD_STATE, DocumentSnapshot
from digital_mailroom.pipeline.runner import DatabaseLookups
from digital_mailroom.tools.eval.metrics import Observation, markdown
from digital_mailroom.tools.eval.vision import compare_image_evidence
from digital_mailroom.tools.synth.manifest import (
    DocForm,
    ManifestEntry,
    Split,
    read_manifest,
    sha256_hex,
)
from digital_mailroom.tools.synth.records import REFERENCE_DATE

_TERMINAL = frozenset(
    {
        DocumentStatus.APPROVED,
        DocumentStatus.NEEDS_REVIEW,
        DocumentStatus.FAILED,
        DocumentStatus.EXPORTED,
        DocumentStatus.REJECTED,
    }
)


def _load(
    manifest: Path, split: Split, form: DocForm, max_bytes: int
) -> list[tuple[ManifestEntry, Path]]:
    base = manifest.resolve().parent
    corpus: list[tuple[ManifestEntry, Path]] = []
    hashes: set[str] = set()
    for entry in read_manifest(manifest):
        if entry.split != split or entry.form != form:
            continue
        path = (base / entry.path).resolve(strict=True)
        if not path.is_relative_to(base) or not path.is_file():
            raise ValueError(f"manifest entry is not a file inside the dataset: {entry.path}")
        if path.stat().st_size > max_bytes:
            raise ValueError(f"file exceeds the configured upload limit: {entry.path}")
        if entry.sha256 in hashes:
            raise ValueError(f"repeated file digest in the evaluation split: {entry.path}")
        hashes.add(entry.sha256)
        corpus.append((entry, path))
    if not corpus:
        raise ValueError(f"no entries for {split}/{form} in the manifest")
    return corpus


async def _observation(
    factory: async_sessionmaker[AsyncSession],
    document_id: uuid.UUID,
    entry: ManifestEntry,
    document_timeout: float,
) -> Observation:
    try:
        async with asyncio.timeout(document_timeout):
            while True:
                async with factory() as session:
                    document = await session.get(Document, document_id)
                    if document is None:
                        raise RuntimeError(f"document disappeared after intake: {entry.path}")
                    if document.status in _TERMINAL:
                        return await _read_result(session, document, entry)
                await asyncio.sleep(0.5)
    except TimeoutError as error:
        raise RuntimeError(
            f"pipeline did not finish {entry.path} within {document_timeout:g}s"
        ) from error


async def _read_result(
    session: AsyncSession, document: Document, entry: ManifestEntry
) -> Observation:
    findings = (
        await session.scalars(
            select(ValidationResult).where(
                ValidationResult.document_id == document.id,
                ValidationResult.stage == Stage.VALIDATE,
                ValidationResult.code != FIELD_STATE,
            )
        )
    ).all()
    runs = (
        await session.scalars(
            select(StageRun).where(
                StageRun.document_id == document.id,
                StageRun.outcome != StageOutcome.SKIPPED,
                StageRun.stage != Stage.EXPORT,
            )
        )
    ).all()
    durations: dict[Stage, float] = defaultdict(float)
    for run in runs:
        durations[run.stage] += (run.finished_at - run.started_at).total_seconds()
    return Observation(
        manifest=entry,
        doc_type=document.doc_type.value if document.doc_type is not None else None,
        status=DocumentStatus.APPROVED if document.final is not None else document.status,
        extracted=document.extracted,
        approved=document.final is not None,
        rules_passed=bool(findings) and all(finding.passed for finding in findings),
        seconds=durations,
    )


async def _evaluate(
    settings: Settings,
    manifest: Path,
    split: Split,
    form: DocForm,
    reference_date: date,
    document_timeout: float,
    *,
    compare_ocr: bool = False,
) -> list[Observation]:
    corpus = _load(manifest, split, form, settings.max_upload_bytes)
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    try:
        async with engine.connect() as lock:
            if not await lock.scalar(text("SELECT pg_try_advisory_lock(819230411)")):
                raise RuntimeError("another evaluation is already running in this database")
            try:
                return await _run_corpus(
                    settings, factory, corpus, reference_date, document_timeout, compare_ocr
                )
            finally:
                await lock.execute(text("SELECT pg_advisory_unlock(819230411)"))
    finally:
        await engine.dispose()


async def _run_corpus(
    settings: Settings,
    factory: async_sessionmaker[AsyncSession],
    corpus: Sequence[tuple[ManifestEntry, Path]],
    reference_date: date,
    document_timeout: float,
    compare_ocr: bool,
) -> list[Observation]:
    async with factory() as session:
        if await session.scalar(select(Document.id).limit(1)) is not None:
            raise RuntimeError("evaluation needs an empty database in a fresh Compose project")
    now = datetime.combine(reference_date, time(12), tzinfo=UTC)
    observations: list[Observation] = []
    for entry, path in corpus:
        data = await asyncio.to_thread(path.read_bytes)
        if sha256_hex(data) != entry.sha256:
            raise ValueError(f"file digest differs from manifest: {entry.path}")
        async with factory() as session:
            upload = await ingest(
                session,
                data_dir=settings.data_dir,
                filename=path.name,
                content=data,
                content_type=None,
                now=now,
                max_bytes=settings.max_upload_bytes,
            )
        if upload.duplicate:
            raise RuntimeError(f"unexpected duplicate in evaluation database: {entry.path}")
        row = await _observation(factory, upload.document_id, entry, document_timeout)
        if compare_ocr:
            async with factory() as session:
                stored = await session.get_one(Document, upload.document_id)
                snapshot = DocumentSnapshot.from_model(stored)
            approvals = await compare_image_evidence(settings, snapshot, DatabaseLookups(factory))
            row = replace(row, variant_approvals=approvals)
        observations.append(row)
        print(f"{entry.path} {row.status}", file=sys.stderr)
    return observations


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--form", type=DocForm, choices=list(DocForm), required=True)
    parser.add_argument("--split", type=Split, choices=list(Split), default=Split.TEST)
    parser.add_argument("--reference-date", type=date.fromisoformat, default=REFERENCE_DATE)
    parser.add_argument("--timeout", type=float, default=1_200)
    parser.add_argument(
        "--compare-ocr",
        action="store_true",
        help="transcribe images once more and compare the evidence used for validation",
    )
    args = parser.parse_args(argv)
    if not 0 < args.timeout <= 86_400:
        parser.error("--timeout must be positive and at most 86400 seconds")
    try:
        settings = get_settings()
        if args.compare_ocr and (args.form is not DocForm.IMAGE or settings.llm_provider == "fake"):
            parser.error("--compare-ocr needs --form image and a real language model")
        rows = asyncio.run(
            _evaluate(
                settings,
                args.manifest,
                args.split,
                args.form,
                args.reference_date,
                args.timeout,
                compare_ocr=args.compare_ocr,
            )
        )
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"evaluation: {error}\n")
    print(markdown(rows, provider=settings.llm_provider), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
