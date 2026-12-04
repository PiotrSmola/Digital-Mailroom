"""Set up what an evaluation database needs besides the documents under test.

- The demo trainee roster (`tools/synth/trainees.py`), which the trainee request rules
  check requests against; without it every request would be withheld.
- An approved account history: earlier invoices of the sellers under test, approved by a
  person. The account check (`review/bank_history.py`) compares an invoice's bank account
  with the accounts of invoices a person approved for its seller, so a returning
  supplier's known account passes and a changed one is caught (`bank_account_changed`).

The history invoices come from the other split (dev, when the test split is evaluated):
their files are stored like an upload, and each is written in the state the review
`approve` action leaves (status APPROVED, `final`, reviewer and review time) together
with its journal entry. They never enter the pipeline, so they are not scored.
"""

import asyncio
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.db.models import Department, Document, User, UserRole
from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.domain.organization import ORGANIZATION_EMAIL_DOMAIN
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.intake.filetypes import SNIFF_BYTES, detect_file_type
from digital_mailroom.pipeline.contracts import (
    intake_reference_date,
    resolve_stored_path,
    stored_path_for,
)
from digital_mailroom.review.codes import ReviewAction
from digital_mailroom.review.journal import record_review_change
from digital_mailroom.tools.seed import seed_trainees
from digital_mailroom.tools.synth.manifest import DocForm, ManifestEntry, sha256_hex
from digital_mailroom.tools.synth.manifest import DocType as ManifestType

# The person who approved the history invoices. The password hash is not a valid hash, so
# nobody can sign in as this user.
EVAL_REVIEWER_EMAIL: Final = f"evaluation-reviewer@{ORGANIZATION_EMAIL_DOMAIN}"
_NO_LOGIN: Final = "!evaluation-history-only"
_CONTENT_KIND: Final = {
    DocForm.KSEF_XML: ContentKind.XML,
    DocForm.PDF: ContentKind.TEXT,
    DocForm.IMAGE: ContentKind.IMAGE,
}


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


async def _reviewer(session: AsyncSession) -> CurrentUser:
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


async def preload_history(
    factory: async_sessionmaker[AsyncSession],
    data_dir: Path,
    entries: Sequence[tuple[ManifestEntry, Path]],
    now: datetime,
) -> int:
    """Store `entries` as invoices a person approved at `now`; the number stored."""
    async with factory() as session, session.begin():
        user = await _reviewer(session)
        for entry, path in entries:
            data = await asyncio.to_thread(path.read_bytes)
            if sha256_hex(data) != entry.sha256:
                raise ValueError(f"file digest differs from manifest: {entry.path}")
            file_type = detect_file_type(data[:SNIFF_BYTES], filename=path.name)
            if file_type is None:
                raise ValueError(f"not an accepted file type: {entry.path}")
            expected = {key: value for key, value in entry.expected.items() if key != "defects"}
            final: dict[str, Any] = Invoice.model_validate(expected).model_dump(mode="json")
            stored_path = stored_path_for(entry.sha256, file_type.extension)
            target = resolve_stored_path(data_dir, stored_path)
            await asyncio.to_thread(_store, target, data)
            document = Document(
                sha256=entry.sha256,
                original_filename=path.name,
                stored_path=stored_path,
                content_type=file_type.content_type,
                size_bytes=len(data),
                content_kind=_CONTENT_KIND[entry.form],
                doc_type=DocType.INVOICE,
                department=Department.ACCOUNTING,
                status=DocumentStatus.APPROVED,
                extracted=final,
                final=final,
                reference_date=intake_reference_date(now),
                reviewer_id=user.id,
                reviewed_at=now,
                version=2,
            )
            session.add(document)
            await session.flush()
            await record_review_change(
                session,
                document,
                user,
                document.version,
                ReviewAction.APPROVE,
                before={"status": DocumentStatus.NEEDS_REVIEW, "invoice": final},
                after={"status": DocumentStatus.APPROVED, "invoice": final},
            )
    return len(entries)


def _store(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.write_bytes(data)
