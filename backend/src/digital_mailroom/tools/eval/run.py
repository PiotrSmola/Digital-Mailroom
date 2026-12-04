"""Submit a corpus through the relay and workers of a fresh local Compose project."""

import argparse
import asyncio
import logging
import sys
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import get_args

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.config import LlmProvider, Settings, get_settings
from digital_mailroom.db.models import Document, StageRun, ValidationResult
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.status import DocumentStatus, Stage, StageOutcome
from digital_mailroom.intake.service import ingest
from digital_mailroom.log import configure_logging
from digital_mailroom.pipeline.contracts import FIELD_STATE, DocumentSnapshot
from digital_mailroom.pipeline.runner import DatabaseLookups
from digital_mailroom.tools.eval.history import (
    history_entries,
    history_lost,
    load_roster,
    submit_history,
)
from digital_mailroom.tools.eval.metrics import HistoryCounts, Observation, markdown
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
_MODEL_PROVIDERS = tuple(name for name in get_args(LlmProvider) if name != "fake")


@dataclass(frozen=True)
class Evaluation:
    observations: list[Observation]
    # Models the classify and extract stages reported, in first-seen order.
    models: tuple[str, ...] = ()
    # Dev invoices of the evaluated sellers run before the evaluated ones (not scored).
    history: HistoryCounts = field(default_factory=HistoryCounts)


def _select(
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
            raise ValueError(f"repeated file digest in the {split} split: {entry.path}")
        hashes.add(entry.sha256)
        corpus.append((entry, path))
    return corpus


def _load(
    manifest: Path, split: Split, form: DocForm, max_bytes: int
) -> list[tuple[ManifestEntry, Path]]:
    corpus = _select(manifest, split, form, max_bytes)
    if not corpus:
        raise ValueError(f"no entries for {split}/{form} in the manifest")
    return corpus


async def _observation(
    factory: async_sessionmaker[AsyncSession],
    document_id: uuid.UUID,
    entry: ManifestEntry,
    document_timeout: float,
) -> tuple[Observation, list[str]]:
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
) -> tuple[Observation, list[str]]:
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
            select(StageRun)
            .where(
                StageRun.document_id == document.id,
                StageRun.outcome != StageOutcome.SKIPPED,
                StageRun.stage != Stage.EXPORT,
            )
            .order_by(StageRun.id)
        )
    ).all()
    durations: dict[Stage, float] = defaultdict(float)
    for run in runs:
        durations[run.stage] += (run.finished_at - run.started_at).total_seconds()
    observation = Observation(
        manifest=entry,
        doc_type=document.doc_type.value if document.doc_type is not None else None,
        status=DocumentStatus.APPROVED if document.final is not None else document.status,
        extracted=document.extracted,
        approved=document.final is not None,
        rules_passed=bool(findings) and all(finding.passed for finding in findings),
        seconds=durations,
        failed_rules=frozenset(finding.code for finding in findings if not finding.passed),
    )
    return observation, [run.model for run in runs if run.model]


async def _evaluate(
    settings: Settings,
    manifest: Path,
    split: Split,
    form: DocForm,
    reference_date: date,
    document_timeout: float,
    *,
    compare_ocr: bool = False,
    transcription: Settings | None = None,
) -> Evaluation:
    corpus = _load(manifest, split, form, settings.max_upload_bytes)
    history: list[tuple[ManifestEntry, Path]] = []
    if split is Split.TEST:
        candidates = _select(manifest, Split.DEV, form, settings.max_upload_bytes)
        history = history_entries(candidates, [entry for entry, _ in corpus])
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    try:
        async with engine.connect() as lock:
            if not await lock.scalar(text("SELECT pg_try_advisory_lock(819230411)")):
                raise RuntimeError("another evaluation is already running in this database")
            try:
                return await _run_corpus(
                    settings,
                    factory,
                    corpus,
                    history,
                    reference_date,
                    document_timeout,
                    (transcription or settings) if compare_ocr else None,
                )
            finally:
                await lock.execute(text("SELECT pg_advisory_unlock(819230411)"))
    finally:
        await engine.dispose()


async def _run_corpus(
    settings: Settings,
    factory: async_sessionmaker[AsyncSession],
    corpus: Sequence[tuple[ManifestEntry, Path]],
    history: Sequence[tuple[ManifestEntry, Path]],
    reference_date: date,
    document_timeout: float,
    transcription: Settings | None,
) -> Evaluation:
    # Only documents make a database unfit: the roster below is loaded idempotently.
    async with factory() as session:
        if await session.scalar(select(Document.id).limit(1)) is not None:
            raise RuntimeError("evaluation needs an empty database in a fresh Compose project")
    now = datetime.combine(reference_date, time(12), tzinfo=UTC)
    await load_roster(factory)
    counts, history_ids = await submit_history(
        factory,
        settings.data_dir,
        history,
        now=now,
        max_bytes=settings.max_upload_bytes,
        document_timeout=document_timeout,
    )
    observations: list[Observation] = []
    models: dict[str, None] = {}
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
        row, used = await _observation(factory, upload.document_id, entry, document_timeout)
        models.update(dict.fromkeys(used))
        if transcription is not None and entry.form is DocForm.IMAGE:
            async with factory() as session:
                stored = await session.get_one(Document, upload.document_id)
                snapshot = DocumentSnapshot.from_model(stored)
            approvals = await compare_image_evidence(
                transcription, snapshot, DatabaseLookups(factory)
            )
            row = replace(row, variant_approvals=approvals)
        observations.append(row)
        print(f"{entry.path} {row.status}", file=sys.stderr)
    counts = replace(counts, lost=await history_lost(factory, history_ids))
    return Evaluation(observations, tuple(models), counts)


def _logs_to_stderr(settings: Settings) -> None:
    """Application logs (intake, the database) go to stderr; stdout holds the report."""
    configure_logging(settings.log_level)
    for handler in logging.getLogger().handlers:
        if isinstance(handler, logging.StreamHandler):
            handler.setStream(sys.stderr)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--form", type=DocForm, choices=list(DocForm), required=True)
    parser.add_argument("--split", type=Split, choices=list(Split), default=Split.TEST)
    parser.add_argument("--reference-date", type=date.fromisoformat, default=REFERENCE_DATE)
    parser.add_argument("--timeout", type=float, default=1_200)
    parser.add_argument(
        "--output",
        type=Path,
        help="write the Markdown report to this file instead of standard output",
    )
    parser.add_argument(
        "--compare-ocr",
        action="store_true",
        help="transcribe images once more and compare the evidence used for validation",
    )
    parser.add_argument(
        "--transcription-provider",
        choices=_MODEL_PROVIDERS,
        help="model server for --compare-ocr (default: LLM_PROVIDER); with a fake pipeline "
        "the extraction stays at the manifest values and only the evidence varies",
    )
    args = parser.parse_args(argv)
    if not 0 < args.timeout <= 86_400:
        parser.error("--timeout must be positive and at most 86400 seconds")
    if args.transcription_provider and not args.compare_ocr:
        parser.error("--transcription-provider needs --compare-ocr")
    try:
        settings = get_settings()
        _logs_to_stderr(settings)
        transcription = None
        if args.compare_ocr:
            provider = args.transcription_provider or settings.llm_provider
            if args.form is not DocForm.IMAGE or provider == "fake":
                parser.error(
                    "--compare-ocr needs --form image and a model server "
                    "(LLM_PROVIDER or --transcription-provider lmstudio/ollama)"
                )
            transcription = settings.model_copy(update={"llm_provider": provider})
        result = asyncio.run(
            _evaluate(
                settings,
                args.manifest,
                args.split,
                args.form,
                args.reference_date,
                args.timeout,
                compare_ocr=args.compare_ocr,
                transcription=transcription,
            )
        )
        report = markdown(
            result.observations,
            provider=settings.llm_provider,
            models=result.models,
            history=result.history,
        )
        if args.output is not None:
            args.output.write_text(report, encoding="utf-8", newline="\n")
            print(f"report written to {args.output}", file=sys.stderr)
        else:
            print(report, end="")
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"evaluation: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
