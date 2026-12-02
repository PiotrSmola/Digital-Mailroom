"""Synthetic prior reviews for tests that exercise the automatic path."""

import json
import uuid
from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.db.models import Department, Document
from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.status import DocumentStatus


async def seed_reviewed_example_accounts(
    factory: async_sessionmaker[AsyncSession], examples_dir: Path
) -> None:
    """Establish a human-approved account for each synthetic supplier in the corpus."""
    accounts: set[tuple[str, str]] = set()
    async with factory() as session, session.begin():
        for line in (examples_dir / "manifest.jsonl").read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            if entry["doc_type"] != DocType.INVOICE:
                continue
            invoice = entry["expected"]
            account = (invoice.get("payment") or {}).get("bank_account")
            if account is None:
                continue
            key = (invoice["seller"]["nip"], account)
            if key in accounts:
                continue
            accounts.add(key)
            ident = uuid.uuid4().hex
            invoice.pop("defects", None)
            session.add(
                Document(
                    sha256=ident * 2,
                    original_filename="prior-review.xml",
                    stored_path=f"history/{ident}.xml",
                    content_type="application/xml",
                    size_bytes=1,
                    reference_date=date(2026, 9, 1),
                    department=Department.ACCOUNTING,
                    doc_type=DocType.INVOICE,
                    status=DocumentStatus.APPROVED,
                    reviewed_at=datetime(2026, 9, 1, tzinfo=UTC),
                    final={**invoice, "number": f"HISTORY/{ident}"},
                )
            )
