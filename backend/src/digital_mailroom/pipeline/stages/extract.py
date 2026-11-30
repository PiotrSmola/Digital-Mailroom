"""Stage `extract`: the document's fields (CLASSIFIED -> EXTRACTED).

Strategy by (type, content kind):

- invoice, KSeF XML -> `KsefXmlExtractor`: deterministic, no model. A variant `Invoice`
  cannot hold goes to a person with `unsupported_variant` (kind = the reason), a
  schema-invalid document with `ksef_schema_invalid`;
- invoice, anything else -> the language model (`LLM_PROVIDER`), its answer validated as
  `Invoice`. The provider already sent invalid answers back for correction
  (`llm.openai_compatible`); what is still wrong goes to a person: data `Invoice`
  refuses -> `invalid_extraction` (kind `model`, the messages in the params), an answer
  that is not JSON at all -> `invalid_model_answer`, a file the fake provider does not
  know -> `fake_provider_unknown_file`. Provider failures map as in the classify stage
  (`classify.ask_model`);
- trainee request, customer e-mail (any content kind but XML) -> the language model,
  its answer validated as the type's model from `domain.registry` (`TraineeRequest`,
  `CustomerEmail`), with the same review codes as an invoice;
- any other type (`unknown`) -> `no_extractor_for_type`.

`extracted` is the model's `model_dump(mode="json")`: amounts and dates as strings.
"""

import asyncio
from typing import Final

import pydantic

from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.domain.registry import spec_for
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.extraction.ksef import (
    Extracted,
    KsefXmlExtractor,
    NotKsef,
    SchemaInvalid,
    Unmappable,
    Unsupported,
)
from digital_mailroom.pipeline.contracts import (
    FAKE_PROVIDER_UNKNOWN_FILE,
    NO_EXTRACTOR_FOR_TYPE,
    UNSUPPORTED_VARIANT,
    Advance,
    DocumentSnapshot,
    DocumentUpdates,
    Fail,
    Finding,
    Retry,
    StageContext,
    StageResult,
)
from digital_mailroom.pipeline.stages.classify import ProviderFactory, ask_model
from digital_mailroom.pipeline.stages.codes import (
    CORRUPT_FILE,
    FILE_NOT_FOUND,
    INVALID_EXTRACTION,
    KSEF_SCHEMA_INVALID,
)

# `Finding.kind` of `invalid_extraction`: where the refused data came from.
SOURCE_KSEF_XML: Final = "ksef_xml"
SOURCE_MODEL: Final = "model"
# At most this many validation messages travel into a finding.
MAX_REPORTED_ERRORS: Final = 5


def review(finding: Finding, model: str | None = None) -> Advance:
    return Advance(DocumentStatus.NEEDS_REVIEW, findings=(finding,), model=model)


def extracted(record: pydantic.BaseModel, model: str | None = None) -> Advance:
    return Advance(
        DocumentStatus.EXTRACTED,
        updates=DocumentUpdates(extracted=record.model_dump(mode="json")),
        model=model,
    )


def problems_params(problems: tuple[str, ...] | list[str]) -> dict[str, str]:
    return {"count": str(len(problems)), "problems": "\n".join(problems)}


def no_extractor_for_type(doc_type: DocType | None) -> Advance:
    return review(
        Finding(
            code=NO_EXTRACTOR_FOR_TYPE,
            passed=False,
            params={"doc_type": doc_type.value if doc_type else ""},
        )
    )


def _validation_messages(error: pydantic.ValidationError) -> list[str]:
    return [
        f"{'.'.join(map(str, item['loc']))}: {item['msg']}"
        for item in error.errors()[:MAX_REPORTED_ERRORS]
    ]


class ExtractStage:
    def __init__(self, provider: ProviderFactory) -> None:
        self._provider = provider
        self._ksef = KsefXmlExtractor()

    async def __call__(self, ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        if document.doc_type is not DocType.INVOICE:
            spec = spec_for(document.doc_type)
            if spec is None or document.content_kind is ContentKind.XML:
                return no_extractor_for_type(document.doc_type)
            return await self._from_model(ctx, document, spec.doc_type, spec.model)
        if document.content_kind is ContentKind.XML:
            return await self._from_xml(ctx, document)
        return await self._from_model(ctx, document, DocType.INVOICE, Invoice)

    async def _from_xml(self, ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        try:
            data = await asyncio.to_thread(document.file_path(ctx.data_dir).read_bytes)
        except FileNotFoundError:
            return Retry(FILE_NOT_FOUND, f"stored file not found: {document.stored_path}")
        result = await asyncio.to_thread(self._ksef.extract, data)
        match result:
            case Extracted(invoice):
                return extracted(invoice)
            case Unsupported(variant):
                return review(
                    Finding(
                        code=UNSUPPORTED_VARIANT,
                        passed=False,
                        kind=variant.reason.value,
                        params=variant.params(),
                    )
                )
            case SchemaInvalid(problems):
                return review(
                    Finding(
                        code=KSEF_SCHEMA_INVALID, passed=False, params=problems_params(problems)
                    )
                )
            case Unmappable(problems):
                return review(
                    Finding(
                        code=INVALID_EXTRACTION,
                        passed=False,
                        kind=SOURCE_KSEF_XML,
                        params=problems_params(problems),
                    )
                )
            case NotKsef(problems):
                # The text stage saw a KSeF invoice here; the bytes no longer are one.
                return Fail(CORRUPT_FILE, "not a KSeF invoice: " + "; ".join(problems))

    async def _from_model(
        self,
        ctx: StageContext,
        document: DocumentSnapshot,
        doc_type: DocType,
        model: type[pydantic.BaseModel],
    ) -> StageResult:
        answer = await ask_model(
            ctx,
            document,
            self._provider,
            lambda provider, given: provider.extract(doc_type, given),
        )
        if isinstance(answer, Retry | Fail):
            return answer
        if answer.data is None:
            code = answer.review_code or FAKE_PROVIDER_UNKNOWN_FILE
            params = problems_params(answer.problems) if answer.problems else {}
            return review(Finding(code=code, passed=False, params=params), answer.model)
        try:
            record = model.model_validate(answer.data)
        except pydantic.ValidationError as error:
            return review(
                Finding(
                    code=INVALID_EXTRACTION,
                    passed=False,
                    kind=SOURCE_MODEL,
                    params=problems_params(_validation_messages(error)),
                ),
                answer.model,
            )
        return extracted(record, answer.model)
