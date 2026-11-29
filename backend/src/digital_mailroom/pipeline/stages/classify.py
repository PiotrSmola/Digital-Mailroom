"""Stage `classify`: the document type and the department (TEXT_READY -> CLASSIFIED).

KSeF XML is an invoice and an `.eml` a customer e-mail, decided here without a model.
Everything else goes to the language model (`LLM_PROVIDER`: `fake`, `lmstudio`,
`ollama`), whose answer is constrained to the `DocType` values. `unknown` goes to a
person (NEEDS_REVIEW) with the reason: `fake_provider_unknown_file` when the fake
provider does not know the file, `invalid_model_answer` when the model kept answering
something else than a type, `unknown_doc_type` when the model chose `unknown`.

`ask_model` (shared with the extract stage) calls the provider within the stage timeout
and turns its failures into results:

- no provider, an unknown model, a wrong URL or key (`ProviderNotConfigured`): Fail
  `llm_provider_not_configured`;
- no connection, a timeout, HTTP 5xx/429 (`ProviderUnavailable`), no answer in time:
  Retry `llm_provider_unavailable`;
- the server refused the request, e.g. too long (`RequestRejected`): Fail
  `llm_request_rejected`;
- no page images can be made from the file (`DocumentUnreadable`): Fail `corrupt_file`;
- the stored file is missing: Retry `file_not_found`;
- page rendering timed out or crashed in its child process: Retry `stage_timeout` or
  `unexpected_error`.

The provider gets a deadline (`ModelInput.deadline`): the stage timeout minus
`TIMEOUT_MARGIN_SECONDS`, so it gives up and the handler reports why before the runner
cancels it.
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from types import MappingProxyType
from typing import Final

from digital_mailroom.db.models import Department
from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.llm.provider import (
    LLM_REQUEST_REJECTED,
    DocumentUnreadable,
    LlmProvider,
    ModelInput,
    ProviderNotConfigured,
    ProviderUnavailable,
    RequestRejected,
)
from digital_mailroom.pipeline.contracts import (
    STAGE_TIMEOUT,
    UNEXPECTED_ERROR,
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
from digital_mailroom.pipeline.isolation import IsolatedCrash, IsolatedTimeout
from digital_mailroom.pipeline.stages.codes import (
    CORRUPT_FILE,
    FILE_NOT_FOUND,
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
# Kept back from the stage timeout for the handler to return its own result.
TIMEOUT_MARGIN_SECONDS: Final = 10.0
MIN_MODEL_SECONDS: Final = 1.0
# Error messages are cut to this length (they come from servers and libraries).
MAX_MESSAGE_LENGTH: Final = 1000

ProviderFactory = Callable[[], LlmProvider]


def model_input(
    ctx: StageContext, document: DocumentSnapshot, deadline: float | None = None
) -> ModelInput:
    return ModelInput(
        sha256=document.sha256,
        content_kind=document.content_kind,
        source_text=document.source_text,
        file_path=document.file_path(ctx.data_dir),
        deadline=deadline,
    )


def model_seconds(ctx: StageContext) -> float:
    """Time the provider gets: the stage timeout minus the margin."""
    stage_timeout = float(getattr(ctx.settings, f"stage_timeout_{ctx.stage.value}"))
    return max(MIN_MODEL_SECONDS, stage_timeout - TIMEOUT_MARGIN_SECONDS)


def _message(error: BaseException) -> str:
    """Error text a result can hold: no NUL, valid UTF-8, bounded length."""
    text = str(error).replace("\x00", "")
    text = text.encode("utf-8", errors="replace").decode("utf-8")
    return text[:MAX_MESSAGE_LENGTH] or type(error).__name__


async def ask_model[T](
    ctx: StageContext,
    document: DocumentSnapshot,
    factory: ProviderFactory,
    question: Callable[[LlmProvider, ModelInput], Awaitable[T]],
) -> T | Retry | Fail:
    """`question(provider, input)` within the stage's time, failures as results."""
    try:
        provider = factory()
    except ProviderNotConfigured as error:
        return Fail(LLM_PROVIDER_NOT_CONFIGURED, _message(error))
    seconds = model_seconds(ctx)
    deadline = asyncio.get_running_loop().time() + seconds
    try:
        async with asyncio.timeout_at(deadline):
            return await question(provider, model_input(ctx, document, deadline))
    except ProviderNotConfigured as error:
        return Fail(LLM_PROVIDER_NOT_CONFIGURED, _message(error), error.model or provider.name)
    except ProviderUnavailable as error:
        return Retry(LLM_PROVIDER_UNAVAILABLE, _message(error), error.model or provider.name)
    except RequestRejected as error:
        return Fail(LLM_REQUEST_REJECTED, _message(error), error.model or provider.name)
    except DocumentUnreadable as error:
        return Fail(CORRUPT_FILE, _message(error), error.model or provider.name)
    except FileNotFoundError:
        return Retry(FILE_NOT_FOUND, f"stored file not found: {document.stored_path}")
    except IsolatedTimeout as error:
        return Retry(STAGE_TIMEOUT, f"rendering the pages: {_message(error)}")
    except IsolatedCrash as error:
        return Retry(UNEXPECTED_ERROR, f"rendering the pages: {_message(error)}")
    except TimeoutError:
        return Retry(
            LLM_PROVIDER_UNAVAILABLE,
            f"no answer from the model within {seconds:g} s",
            provider.name,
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
        result = await ask_model(
            ctx, document, self._provider, lambda provider, given: provider.classify(given)
        )
        if isinstance(result, Retry | Fail):
            return result
        if result.doc_type is DocType.UNKNOWN:
            return Advance(
                DocumentStatus.NEEDS_REVIEW,
                updates=DocumentUpdates(doc_type=DocType.UNKNOWN),
                findings=(Finding(code=result.review_code or UNKNOWN_DOC_TYPE, passed=False),),
                model=result.model,
            )
        return classified(result.doc_type, result.model)
