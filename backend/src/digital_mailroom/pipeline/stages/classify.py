"""Stage `classify`: the document type and the department (TEXT_READY -> CLASSIFIED).

KSeF XML is an invoice and an `.eml` a customer e-mail, decided here without a model.
Everything else goes to the language model (`fake` in stage 2). `unknown` goes to a person
(NEEDS_REVIEW) with the reason: `fake_provider_unknown_file` when the fake provider does
not know the file, `unknown_doc_type` when a model chose `unknown`.
"""

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Final

from digital_mailroom.db.models import Department
from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.llm.provider import (
    LlmProvider,
    ModelInput,
    ProviderNotConfigured,
    ProviderUnavailable,
)
from digital_mailroom.pipeline.contracts import (
    UNKNOWN_DOC_TYPE,
    Advance,
    DocumentSnapshot,
    DocumentUpdates,
    Fail,
    Finding,
    Retry,
    StageContext,
    StageResult,
)
from digital_mailroom.pipeline.stages.codes import (
    LLM_PROVIDER_NOT_CONFIGURED,
    LLM_PROVIDER_UNAVAILABLE,
)

DEPARTMENTS: Final[Mapping[DocType, Department]] = MappingProxyType(
    {
        DocType.INVOICE: Department.ACCOUNTING,
        DocType.TRAINEE_REQUEST: Department.TRAINEE_OFFICE,
        DocType.CUSTOMER_EMAIL: Department.CUSTOMER_SERVICE,
    }
)
# Content kinds whose type is known without a model.
DETERMINISTIC_TYPES: Final[Mapping[ContentKind, DocType]] = MappingProxyType(
    {ContentKind.XML: DocType.INVOICE, ContentKind.EMAIL: DocType.CUSTOMER_EMAIL}
)

ProviderFactory = Callable[[], LlmProvider]


def model_input(ctx: StageContext, document: DocumentSnapshot) -> ModelInput:
    return ModelInput(
        sha256=document.sha256,
        content_kind=document.content_kind,
        source_text=document.source_text,
        file_path=document.file_path(ctx.data_dir),
    )


def classified(doc_type: DocType, model: str | None = None) -> Advance:
    return Advance(
        DocumentStatus.CLASSIFIED,
        updates=DocumentUpdates(doc_type=doc_type, department=DEPARTMENTS[doc_type]),
        model=model,
    )


class ClassifyStage:
    def __init__(self, provider: ProviderFactory) -> None:
        self._provider = provider

    async def __call__(self, ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        known = DETERMINISTIC_TYPES.get(document.content_kind) if document.content_kind else None
        if known is not None:
            return classified(known)
        try:
            provider = self._provider()
        except ProviderNotConfigured as error:
            return Fail(LLM_PROVIDER_NOT_CONFIGURED, str(error))
        try:
            result = await provider.classify(model_input(ctx, document))
        except ProviderNotConfigured as error:
            return Fail(LLM_PROVIDER_NOT_CONFIGURED, str(error), model=provider.name)
        except ProviderUnavailable as error:
            return Retry(LLM_PROVIDER_UNAVAILABLE, str(error), model=provider.name)
        if result.doc_type is DocType.UNKNOWN:
            return Advance(
                DocumentStatus.NEEDS_REVIEW,
                updates=DocumentUpdates(doc_type=DocType.UNKNOWN),
                findings=(Finding(code=result.review_code or UNKNOWN_DOC_TYPE, passed=False),),
                model=result.model,
            )
        return classified(result.doc_type, result.model)
