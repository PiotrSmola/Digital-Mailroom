"""Stage `export`: deliver an approved invoice to the accounting system (APPROVED -> EXPORTED).

One attempt per run, by the exporter the registry gives the type
(`domain.registry.DocTypeSpec.exporter`; the invoice: `Exporter.WEBHOOK`): the signed
webhook of `export.webhook` (contract docs/webhook.md) with the invoice as approved
(`final`, else `extracted`). The answer decides:

- 2xx with a known `status` (`accepted`, `duplicate_delivery`, `duplicate_document`):
  `Advance(EXPORTED)`;
- a timeout, a connection error, 408/425/429 or 5xx: `Retry` (the runner re-queues it to
  `retry.5s`, `retry.30s`, `retry.120s`; a `Retry-After` on 429/503 can lengthen the
  wait); after the fourth failed attempt the document is FAILED with `failed_stage=export`;
- any other 4xx (and 1xx/3xx, and a 2xx without a known `status`): `Fail` at once, with
  the HTTP status and the receiver's error code in the message. "Retry" in the panel
  sends the same delivery again.

Every result carries the HTTP status (`http_status`, None without an answer); the runner
records each attempt in `exports` in the same transaction as the stage run. The delivery
id is `export.schedule.delivery_id_for(document id)`: the same for every attempt.

The only database access is the read-only `ctx.lookups.approval` (`ApprovalLookups`:
when and by whom the document was approved), which the body carries.
"""

from typing import Final

from digital_mailroom.config import Settings
from digital_mailroom.domain.registry import Exporter, spec_for
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.export.data import InvalidInvoiceData, approved_data
from digital_mailroom.export.schedule import delivery_id_for
from digital_mailroom.export.webhook import (
    WEBHOOK_UNEXPECTED_STATUS,
    DeliveryOutcome,
    WebhookDelivery,
    WebhookSender,
)
from digital_mailroom.pipeline.contracts import (
    Advance,
    ApprovalLookups,
    DocumentSnapshot,
    Fail,
    Retry,
    StageContext,
    StageResult,
)

# Fail: the approved data is not a valid invoice (a bug or a hand-edited row).
EXPORT_INVALID_DATA: Final = "export_invalid_data"
# Fail: a document of a type without an exporter this stage knows reached it (a bug).
NO_EXPORTER_FOR_TYPE: Final = "no_exporter_for_type"


class ExportStage:
    def __init__(self, sender: WebhookSender) -> None:
        self._sender = sender

    @classmethod
    def from_settings(cls, settings: Settings) -> "ExportStage":
        return cls(WebhookSender.from_settings(settings))

    async def __call__(self, ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        spec = spec_for(document.doc_type)
        if spec is None or spec.exporter is not Exporter.WEBHOOK:
            shown = document.doc_type.value if document.doc_type else "none"
            return Fail(NO_EXPORTER_FOR_TYPE, f"no exporter for document type {shown}")
        try:
            invoice = approved_data(document.final, document.extracted)
        except InvalidInvoiceData as exc:
            return Fail(EXPORT_INVALID_DATA, str(exc))
        lookups = ctx.lookups
        if not isinstance(lookups, ApprovalLookups):
            raise TypeError("the export stage needs lookups that implement ApprovalLookups")
        approval = await lookups.approval(document.id)
        delivery = WebhookDelivery(
            document_id=document.id,
            delivery_id=delivery_id_for(document.id),
            received_at=document.created_at,
            approved_at=approval.approved_at,
            approved_by=approval.approved_by,
            invoice=invoice,
        )
        result = await self._sender.send(delivery)
        match result.outcome:
            case DeliveryOutcome.DELIVERED:
                return Advance(DocumentStatus.EXPORTED, http_status=result.http_status)
            case DeliveryOutcome.RETRY:
                return Retry(
                    result.error_code or WEBHOOK_UNEXPECTED_STATUS,
                    result.message,
                    http_status=result.http_status,
                    retry_after=result.retry_after,
                )
            case DeliveryOutcome.REJECTED:
                return Fail(
                    result.error_code or WEBHOOK_UNEXPECTED_STATUS,
                    result.message,
                    http_status=result.http_status,
                )
