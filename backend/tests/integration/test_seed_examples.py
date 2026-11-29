"""The seed uploads the example documents through intake (idempotently)."""

import hashlib
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Document, OutboxMessage
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.tools import seed
from digital_mailroom.tools.seed import seed_examples
from digital_mailroom.tools.synth.manifest import MANIFEST_NAME, read_manifest

REPOSITORY_EXAMPLES = Path("/datasets/examples")
MAX_BYTES = 10 * 1024 * 1024


@pytest.fixture
async def factory(migrated_database: Settings) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_engine(migrated_database)
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


def _entry(path: str, data: bytes) -> str:
    return json.dumps(
        {
            "path": path,
            "sha256": hashlib.sha256(data).hexdigest(),
            "doc_type": "invoice",
            "form": "pdf",
            "layout": "basic",
            "split": "dev",
            "seed": 1,
            "expected": {"number": path},
        }
    )


def _examples(directory: Path, files: dict[str, bytes], *, unlisted: dict[str, bytes]) -> Path:
    for relative, data in {**files, **unlisted}.items():
        target = directory / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    lines = [_entry(relative, data) for relative, data in files.items()]
    (directory / MANIFEST_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return directory


async def _documents(factory: async_sessionmaker[AsyncSession]) -> list[Document]:
    async with factory() as session:
        return list((await session.scalars(select(Document))).all())


async def _outbox_count(factory: async_sessionmaker[AsyncSession]) -> int:
    async with factory() as session:
        return await session.scalar(select(func.count()).select_from(OutboxMessage)) or 0


async def test_examples_are_uploaded_once(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    pdf_a = b"%PDF-1.4\n" + os.urandom(32)
    pdf_b = b"%PDF-1.4\n" + os.urandom(32)
    examples = _examples(
        tmp_path / "examples",
        {"invoice/pdf/0000.pdf": pdf_a, "invoice/pdf/0001.pdf": pdf_b},
        unlisted={"invoice/pdf/9999.pdf": b"%PDF-1.4\nnot in the manifest"},
    )
    data_dir = tmp_path / "data"

    first = await seed_examples(
        factory, examples_dir=examples, data_dir=data_dir, max_bytes=MAX_BYTES
    )
    second = await seed_examples(
        factory, examples_dir=examples, data_dir=data_dir, max_bytes=MAX_BYTES
    )

    assert (first.created, first.duplicates, first.failed, first.skipped) == (2, 0, 0, False)
    assert (second.created, second.duplicates, second.failed, second.skipped) == (0, 2, 0, False)
    documents = await _documents(factory)
    assert sorted(document.original_filename for document in documents) == [
        "invoice-pdf-0000.pdf",
        "invoice-pdf-0001.pdf",
    ]
    assert {document.status for document in documents} == {DocumentStatus.RECEIVED}
    assert await _outbox_count(factory) == 4
    assert len([path for path in data_dir.rglob("*") if path.is_file()]) == 2


async def test_missing_and_refused_example_files_are_counted_not_fatal(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    examples = _examples(
        tmp_path / "examples",
        {"a.pdf": b"%PDF-1.4\nok", "b.bin": b"MZ\x90\x00 not a document"},
        unlisted={},
    )
    with (examples / MANIFEST_NAME).open("a", encoding="utf-8") as handle:
        handle.write(_entry("gone.pdf", b"%PDF-1.4\nnever written") + "\n")

    summary = await seed_examples(
        factory, examples_dir=examples, data_dir=tmp_path / "data", max_bytes=MAX_BYTES
    )

    assert (summary.created, summary.duplicates, summary.failed) == (1, 0, 2)
    assert len(await _documents(factory)) == 1


async def test_without_the_examples_mount_the_step_is_skipped(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    summary = await seed_examples(
        factory, examples_dir=tmp_path / "absent", data_dir=tmp_path / "data", max_bytes=MAX_BYTES
    )

    assert summary.skipped
    assert await _documents(factory) == []


async def test_run_seeds_users_and_examples(migrated_database: Settings, tmp_path: Path) -> None:
    examples = _examples(tmp_path / "examples", {"x.pdf": b"%PDF-1.4\nrun"}, unlisted={})
    settings = migrated_database.model_copy(
        update={"examples_dir": examples, "data_dir": tmp_path / "data"}
    )

    await seed.run(settings)
    await seed.run(settings)

    engine = create_engine(settings)
    try:
        documents = await _documents(create_session_factory(engine))
    finally:
        await engine.dispose()
    assert [document.original_filename for document in documents] == ["x.pdf"]


@pytest.mark.skipif(
    not (REPOSITORY_EXAMPLES / MANIFEST_NAME).is_file(), reason="datasets/ is not mounted"
)
async def test_repository_examples_are_all_accepted(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    entries = read_manifest(REPOSITORY_EXAMPLES / MANIFEST_NAME)

    summary = await seed_examples(
        factory, examples_dir=REPOSITORY_EXAMPLES, data_dir=tmp_path, max_bytes=MAX_BYTES
    )

    assert (summary.created, summary.failed) == (len(entries), 0)
    documents = await _documents(factory)
    assert {document.sha256 for document in documents} == {entry.sha256 for entry in entries}
    by_form = {entry.sha256: entry.form.value for entry in entries}
    expected_type = {
        "ksef_xml": "application/xml",
        "pdf": "application/pdf",
        "image": "image/jpeg",
        "eml": "message/rfc822",
    }
    for document in documents:
        assert document.content_type == expected_type[by_form[document.sha256]]
