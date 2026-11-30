"""Export of approved documents: files for people, a webhook for the accounting system.

- `export.data`: approved invoices for a date range, read from the database;
- `export.csv`, `export.xml`: deterministic files of those invoices (the API serves them
  as `GET /api/exports/invoices.csv` and `.xml`);
- `export.webhook`: the signed HTTP delivery of one approved invoice (docs/webhook.md);
- `export.schedule`: queueing a document for the pipeline stage `export` and recording
  its delivery attempts in the `exports` table.

Only document types with an exporter go through the `export` stage (APPROVED ->
EXPORTED); for every other type APPROVED is final.
"""

from typing import Final

from digital_mailroom.domain.document import DocType

# Document types the `export` stage delivers (the webhook carries invoices only).
EXPORTABLE_TYPES: Final = frozenset({DocType.INVOICE})


def has_exporter(doc_type: DocType | None) -> bool:
    """Whether an APPROVED document of `doc_type` goes on to the `export` stage."""
    return doc_type in EXPORTABLE_TYPES


__all__ = ["EXPORTABLE_TYPES", "has_exporter"]
