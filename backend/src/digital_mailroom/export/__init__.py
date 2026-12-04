"""Export of approved documents: files for people, a webhook for the accounting system.

- `export.data`: approved invoices for a date range, read from the database;
- `export.csv`, `export.xml`: deterministic files of those invoices (the API serves them
  as `GET /api/exports/invoices.csv` and `.xml`);
- `export.webhook`: the signed HTTP delivery of one approved invoice (docs/webhook.md);
- `export.schedule`: queueing a document for the pipeline stage `export` and recording
  its delivery attempts in the `exports` table.

Which types are exported is a property of the type in the registry
(`domain.registry.DocTypeSpec.exporter`; today only the invoice, through the webhook).
Only those go through the `export` stage (APPROVED -> EXPORTED); for every other type
APPROVED is final.
"""

from typing import Final

from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.registry import REGISTRY, spec_for

# Document types the `export` stage delivers, derived from the registry.
EXPORTABLE_TYPES: Final = frozenset(
    doc_type for doc_type, spec in REGISTRY.items() if spec.exporter is not None
)


def has_exporter(doc_type: DocType | None) -> bool:
    """Whether an APPROVED document of `doc_type` goes on to the `export` stage."""
    spec = spec_for(doc_type)
    return spec is not None and spec.exporter is not None


__all__ = ["EXPORTABLE_TYPES", "has_exporter"]
