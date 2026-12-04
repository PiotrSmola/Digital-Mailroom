"""Set up what an evaluation database needs besides the documents under test.

- The demo trainee roster (`tools/synth/trainees.py`), which the trainee request rules
  check requests against; without it every request would be withheld.
- A supplier account history: earlier invoices of the sellers under test. The account
  check (`review/bank_history.py`) compares an invoice's bank account with the accounts of
  the seller's approved invoices, so a returning supplier's known account passes and a
  changed one is caught (`bank_account_changed`).

The history invoices come from the dev split (when the test split is evaluated) and go
through the real pipeline first, as they would have arrived earlier in production: an
invoice the pipeline approves counts as it is; one it sends to review is approved by an
evaluation reviewer through the review `approve` action with the manifest's values, as a
careful person would after checking it. They are not scored.
"""

import asyncio
import uuid
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.api.schemas import camel_keys
from digital_mailroom.db.models import Department, Document, User, UserRole
from digital_mailroom.domain.organization import ORGANIZATION_EMAIL_DOMAIN
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.intake.service import ingest
from digital_mailroom.review.actions import approve
from digital_mailroom.tools.eval.metrics import HistoryCounts
from digital_mailroom.tools.seed import seed_trainees
from digital_mailroom.tools.synth.manifest import DocType as ManifestType
from digital_mailroom.tools.synth.manifest import ManifestEntry, sha256_hex

# The person who approves history invoices sent to review. The password hash is not a
# valid hash, so nobody can sign in as this user.
EVAL_REVIEWER_EMAIL: Final = f"evaluation-reviewer@{ORGANIZATION_EMAIL_DOMAIN}"
_NO_LOGIN: Final = "!evaluation-history-only"
# Where a history invoice stops: approved (exported or about to be) or with a person.
_SETTLED: Final = frozenset(
    {
        DocumentStatus.APPROVED,
        DocumentStatus.EXPORTED,
        DocumentStatus.NEEDS_REVIEW,
        DocumentStatus.FAILED,
        DocumentStatus.REJECTED,
    }
)
APPROVED_STATUSES: Final = frozenset({DocumentStatus.APPROVED, DocumentStatus.EXPORTED})


def seller_nip(entry: ManifestEntry) -> str | None:
    seller = entry.expected.get("seller")
    nip = seller.get("nip") if isinstance(seller, dict) else None
    return nip if isinstance(nip, str) else None


def history_entries(
    candidates: Sequence[tuple[ManifestEntry, Path]], evaluated: Sequence[ManifestEntry]
) -> list[tuple[ManifestEntry, Path]]:
    """The clean invoices among `candidates` whose seller has an invoice in `evaluated`."""
    sellers = {
        nip
        for entry in evaluated
        if entry.doc_type is ManifestType.INVOICE and (nip := seller_nip(entry)) is not None
    }
    return [
        (entry, path)
        for entry, path in candidates
        if entry.doc_type is ManifestType.INVOICE
        and not entry.defects
        and seller_nip(entry) in sellers
    ]


async def load_roster(factory: async_sessionmaker[AsyncSession]) -> int:
    """Load the demo trainee roster (idempotent); the number of rows it added."""
    async with factory() as session, session.begin():
        return (await seed_trainees(session)).created


async def _reviewer(factory: async_sessionmaker[AsyncSession]) -> CurrentUser:
    async with factory() as session, session.begin():
        await session.execute(
            insert(User)
            .values(
                email=EVAL_REVIEWER_EMAIL,
                password_hash=_NO_LOGIN,
                role=UserRole.REVIEWER,
                department=Department.ACCOUNTING,
                display_name="Evaluation reviewer",
            )
            .on_conflict_do_nothing(index_elements=[User.email])
        )
        user = await session.scalar(select(User).where(User.email == EVAL_REVIEWER_EMAIL))
        if user is None:  # pragma: no cover (inserted above)
            raise RuntimeError("cannot create the evaluation reviewer")
        return CurrentUser.from_row(user)


async def _settled(
    factory: async_sessionmaker[AsyncSession], document_id: uuid.UUID, seconds: float, path: str
) -> DocumentStatus:
    try:
        async with asyncio.timeout(seconds):
            while True:
                async with factory() as session:
                    status = await session.scalar(
                        select(Document.status).where(Document.id == document_id)
                    )
                if status is None:
                    raise RuntimeError(f"history document disappeared after intake: {path}")
                if status in _SETTLED:
                    return status
                await asyncio.sleep(0.5)
    except TimeoutError as error:
        raise RuntimeError(
            f"pipeline did not finish history file {path} within {seconds:g}s"
        ) from error


async def submit_history(
    factory: async_sessionmaker[AsyncSession],
    data_dir: Path,
    entries: Sequence[tuple[ManifestEntry, Path]],
    *,
    now: datetime,
    max_bytes: int,
    document_timeout: float,
) -> tuple[HistoryCounts, list[uuid.UUID]]:
    """Run `entries` through the pipeline (and review) before the evaluated documents.

    Returns the counts for the report and the ids of the approved history documents.
    """
    reviewer: CurrentUser | None = None
    automatic = reviewed = missing = 0
    ids: list[uuid.UUID] = []
    for entry, path in entries:
        data = await asyncio.to_thread(path.read_bytes)
        if sha256_hex(data) != entry.sha256:
            raise ValueError(f"file digest differs from manifest: {entry.path}")
        async with factory() as session:
            upload = await ingest(
                session,
                data_dir=data_dir,
                filename=path.name,
                content=data,
                content_type=None,
                now=now,
                max_bytes=max_bytes,
            )
        if upload.duplicate:
            raise RuntimeError(f"unexpected duplicate in evaluation database: {entry.path}")
        status = await _settled(factory, upload.document_id, document_timeout, entry.path)
        if status in APPROVED_STATUSES:
            automatic += 1
            ids.append(upload.document_id)
        elif status is DocumentStatus.NEEDS_REVIEW:
            reviewer = reviewer or await _reviewer(factory)
            expected: dict[str, Any] = {
                key: value for key, value in entry.expected.items() if key != "defects"
            }
            async with factory() as session, session.begin():
                await approve(session, reviewer, upload.document_id, data=_api_data(expected))
            reviewed += 1
            ids.append(upload.document_id)
        else:
            missing += 1
    return HistoryCounts(automatic=automatic, reviewed=reviewed, missing=missing), ids


async def history_lost(factory: async_sessionmaker[AsyncSession], ids: Sequence[uuid.UUID]) -> int:
    """How many approved history documents are no longer approved (an export that failed
    during the run takes its invoice out of the seller's history)."""
    if not ids:
        return 0
    async with factory() as session:
        statuses = (
            await session.scalars(select(Document.status).where(Document.id.in_(ids)))
        ).all()
    return sum(status not in APPROVED_STATUSES for status in statuses)


def _api_data(expected: dict[str, Any]) -> dict[str, Any]:
    """The manifest's invoice in the API's spelling (camelCase), as a reviewer sends it."""
    converted = camel_keys(expected)
    if not isinstance(converted, dict):  # pragma: no cover (a dict stays a dict)
        raise TypeError("invoice data must be an object")
    return converted
