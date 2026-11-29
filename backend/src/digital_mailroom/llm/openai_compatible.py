"""LM Studio and Ollama through their OpenAI-compatible API (`AsyncOpenAI`).

Both servers speak the OpenAI chat-completions protocol at a base URL ending in `/v1`, so
one provider serves both; `kind` only adjusts a few request details.

What a request looks like:

- `temperature=0` and a fixed `seed`: the same document gives the same answer;
- `response_format={"type": "json_schema", ...}` with the schema of `llm.schema`
  (classification: `{"doc_type": <enum>}`; extraction: the type's Pydantic model), which
  the server enforces token by token. A server that refuses the schema (HTTP 400 or 422
  naming the schema or the grammar) is asked again with the schema written into the prompt
  instead, for that model from then on (logged as `llm_structured_output_unsupported`);
  an answer that is not plain JSON is still read (`answers.parse_answer`, logged as
  `llm_answer_not_plain_json`);
- `max_tokens` = `LLM_MAX_TOKENS` plus the reasoning budget of `LLM_REASONING_EFFORT`
  (a thinking model's hidden tokens count against it too); `reasoning_effort` is sent in
  the body to both servers, "none" included: it switches thinking off. Ollama (since
  0.13) maps "none" to `think: false`, which every model accepts, while a thinking model
  that gets no `reasoning_effort` thinks by default. A server that refuses the parameter
  with a known message (`_REASONING_REFUSED`: an older Ollama, or an effort other than
  "none" for a model that cannot think) is asked again without it, for that model for
  the next `NO_REASONING_SECONDS` (logged as `llm_reasoning_effort_unsupported` with the
  effort). A message that matches both the schema and the reasoning refusal counts
  as a schema refusal.
- Context length: Ollama's `/v1/chat/completions` has no field for `num_ctx` (it builds
  the model options from the OpenAI fields only and ignores unknown ones), so the
  context is set on the Ollama server (`OLLAMA_CONTEXT_LENGTH`, or `num_ctx` in a
  Modelfile). Ollama cuts a longer prompt silently, so with `OLLAMA_NUM_CTX` set a
  request whose prompt leaves no room for the answer is logged as
  `llm_context_nearly_full`.

Input: a document with usable text (a PDF's text layer, an e-mail) goes to the text
model as text. An image, or a PDF without text, goes to the vision model as page images
(`llm.images`, rendered in a child process) together with its OCR text, marked as
possibly wrong. Long text is cut at `LLM_MAX_TEXT_CHARS`.

Answers are validated here (the extraction with the type's Pydantic model). An answer that
is not JSON, or not valid for the schema, is sent back with the problems, up to
`LLM_CORRECTION_ATTEMPTS` times; no correction starts when the deadline would not leave
time for it. What is still invalid then goes to the stage, which sends the document to a
person: `invalid_extraction` with the validation messages, or `invalid_model_answer`.

Failures map to the provider errors (`llm.provider`): no connection, a timeout, HTTP 5xx,
408, 409 or 429 -> `ProviderUnavailable` (retried); HTTP 401/403, 404 or a model the
server does not have -> `ProviderNotConfigured`; any other refusal -> `RequestRejected`.
The SDK's own retries are off: the pipeline's retry queue does that, with its delays.
Messages never carry credentials: the base URL is shown without `user:password@`, the
API key is masked in server texts, and a 401/403 text is left out entirely.
"""

import asyncio
import base64
import dataclasses
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final, Literal

import openai
import pydantic
from openai import AsyncOpenAI
from openai.types.chat import (
    ChatCompletionContentPartImageParam,
    ChatCompletionContentPartParam,
    ChatCompletionMessageParam,
)
from openai.types.shared_params import ResponseFormatJSONSchema

from digital_mailroom.config import Settings
from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.llm import prompts
from digital_mailroom.llm.answers import AnswerNotJson, parse_answer, to_json_data
from digital_mailroom.llm.images import page_images
from digital_mailroom.llm.provider import (
    INVALID_MODEL_ANSWER,
    Classification,
    DocumentUnreadable,
    Extraction,
    LlmError,
    ModelInput,
    ProviderNotConfigured,
    ProviderUnavailable,
    RequestRejected,
)
from digital_mailroom.llm.schema import (
    CLASSIFICATION_KEY,
    classification_schema,
    response_schema,
)
from digital_mailroom.log import get_logger
from digital_mailroom.pipeline.isolation import run_isolated

logger = get_logger(__name__)

ServerKind = Literal["lmstudio", "ollama"]

# Hidden reasoning tokens a thinking model may use per effort level (as in LLM_FAQ).
REASONING_BUDGET: Final[Mapping[str, int]] = {"none": 0, "low": 2048, "medium": 4096, "high": 8192}
# Classification needs a few tokens of answer, a page and the start of the text.
CLASSIFY_MAX_TOKENS: Final = 64
CLASSIFY_MAX_PAGES: Final = 1
CLASSIFY_MAX_TEXT_CHARS: Final = 6_000
# Longest rendering of the page images may take (in its child process).
RENDER_TIMEOUT_SECONDS: Final = 60.0
# At most this many problems go back to the model (and into a finding).
MAX_PROBLEMS: Final = 10
MAX_DETAIL_LENGTH: Final = 300
MAX_INPUT_PREVIEW: Final = 60

# The Pydantic model the extraction of each type must satisfy.
EXTRACTION_MODELS: Final[Mapping[DocType, type[pydantic.BaseModel]]] = {DocType.INVOICE: Invoice}

# A refusal that is about the model, not the request: a missing or unloaded model.
_MISSING_MODEL: Final = re.compile(
    r"model\b.*\b(not found|does not exist|not loaded|no such|unknown)"
    r"|no models? (are |is )?loaded|failed to load model",
    re.IGNORECASE,
)
# A refusal of the structured-output request itself.
_SCHEMA_REFUSED: Final = re.compile(r"response_format|json_schema|schema|grammar", re.IGNORECASE)
# A refusal of `reasoning_effort`, only the known messages (Ollama: `"<model>" does not
# support thinking`, `invalid reasoning value: ...`, older versions `invalid think
# value`; other servers name the parameter). A message that also matches
# `_SCHEMA_REFUSED` counts as a schema refusal.
_REASONING_PARAMETER: Final = r"""['"`]?\breasoning_effort\b['"`]?"""
_REASONING_REFUSED: Final = re.compile(
    r"\b(?:does not support thinking|invalid (?:reasoning|think) value)\b"
    rf"|\b(?:unknown|unsupported|unrecognized|unexpected)"
    rf" (?:parameter|field|argument|key)\s*:?\s*{_REASONING_PARAMETER}"
    rf"|{_REASONING_PARAMETER}\s+(?:is not supported|is unsupported|is not allowed)\b",
    re.IGNORECASE,
)
# How long a model is asked without `reasoning_effort` after its server refused it: a
# server updated or a model swapped under the same name gets it again later.
NO_REASONING_SECONDS: Final = 6 * 3600.0
# `scheme://user:password@host`: the credentials are cut from messages.
_USERINFO: Final = re.compile(r"(?<=://)[^/@\s]+@")


@dataclasses.dataclass(frozen=True, slots=True)
class ProviderConfig:
    kind: ServerKind
    base_url: str
    api_key: str = dataclasses.field(repr=False)  # never in a log line or a traceback
    text_model: str
    vision_model: str
    request_timeout: float = 240.0
    max_tokens: int = 4096
    reasoning_effort: str = "none"
    seed: int = 0
    correction_attempts: int = 2
    max_pages: int = 3
    image_max_side: int = 1600
    max_text_chars: int = 40_000
    pdf_page_images: bool = True
    # The context length the server was started with, when known (Ollama:
    # `OLLAMA_NUM_CTX`, which must match the server's `OLLAMA_CONTEXT_LENGTH`). It is not
    # sent (see the module documentation); it only warns about a full context.
    context_length: int | None = None

    @property
    def shown_url(self) -> str:
        """`base_url` for messages: without credentials in it."""
        return _USERINFO.sub("", self.base_url)

    def __repr__(self) -> str:
        # The dataclass keeps a class's own `__repr__`: no API key, no URL credentials.
        values = {
            field.name: getattr(self, field.name)
            for field in dataclasses.fields(self)
            if field.repr
        }
        values["base_url"] = self.shown_url
        shown = ", ".join(f"{name}={value!r}" for name, value in values.items())
        return f"{type(self).__name__}({shown})"

    @classmethod
    def from_settings(cls, settings: Settings) -> "ProviderConfig":
        context_length: int | None = None
        if settings.llm_provider == "lmstudio":
            kind: ServerKind = "lmstudio"
            base_url = settings.lmstudio_base_url
        elif settings.llm_provider == "ollama":
            kind = "ollama"
            base_url = settings.ollama_base_url
            context_length = settings.ollama_num_ctx
        else:
            raise ProviderNotConfigured(
                f"LLM_PROVIDER={settings.llm_provider} is not an OpenAI-compatible server"
            )
        return cls(
            kind=kind,
            base_url=base_url.rstrip("/"),
            api_key=settings.llm_api_key.get_secret_value(),
            text_model=settings.llm_text_model,
            vision_model=settings.llm_vision_model,
            request_timeout=settings.llm_request_timeout_seconds,
            max_tokens=settings.llm_max_tokens,
            reasoning_effort=settings.llm_reasoning_effort,
            seed=settings.llm_seed,
            correction_attempts=settings.llm_correction_attempts,
            max_pages=settings.llm_max_pages,
            image_max_side=settings.llm_image_max_side,
            max_text_chars=settings.llm_max_text_chars,
            pdf_page_images=settings.llm_pdf_page_images,
            context_length=context_length,
        )


@dataclasses.dataclass(frozen=True, slots=True)
class _Answer:
    text: str
    finish_reason: str | None
    seconds: float
    reasoning_chars: int = 0


def validation_problems(error: pydantic.ValidationError) -> list[str]:
    """Readable validation messages: `path: message (got <input>)`."""
    problems: list[str] = []
    for item in error.errors()[:MAX_PROBLEMS]:
        path = ".".join(map(str, item["loc"])) or "(root)"
        message = f"{path}: {item['msg']}"
        if item["type"] != "missing":
            shown = repr(item.get("input"))
            if len(shown) > MAX_INPUT_PREVIEW:
                shown = shown[:MAX_INPUT_PREVIEW] + "..."
            message += f" (got {shown})"
        problems.append(message)
    return problems


class OpenAICompatibleProvider:
    """`LlmProvider` for LM Studio and Ollama (see the module documentation)."""

    def __init__(self, config: ProviderConfig, client: AsyncOpenAI | None = None) -> None:
        self._config = config
        self._client = client or AsyncOpenAI(
            base_url=config.base_url,
            api_key=config.api_key,
            timeout=config.request_timeout,
            max_retries=0,
        )
        # Models whose server refused `response_format: json_schema`.
        self._schemaless: set[str] = set()
        # Expiry of a model's `reasoning_effort` refusal on the event loop's clock.
        self._no_reasoning: dict[str, float] = {}

    @classmethod
    def from_settings(cls, settings: Settings) -> "OpenAICompatibleProvider":
        return cls(ProviderConfig.from_settings(settings))

    @property
    def name(self) -> str:
        return self._config.text_model

    @property
    def config(self) -> ProviderConfig:
        return self._config

    async def aclose(self) -> None:
        await self._client.close()

    # ------------------------------------------------------------------ the questions

    async def classify(self, document: ModelInput) -> Classification:
        model, content = await self._content(
            document, max_pages=CLASSIFY_MAX_PAGES, max_chars=CLASSIFY_MAX_TEXT_CHARS
        )
        allowed = [doc_type.value for doc_type in DocType]
        conversation = _Conversation(prompts.CLASSIFY_SYSTEM, content)
        for attempt in range(self._config.correction_attempts + 1):
            if attempt and not self._time_for(conversation.last_seconds, document.deadline):
                break
            answer = await self._ask(
                model,
                conversation,
                schema=classification_schema(),
                schema_name="classification",
                max_tokens=CLASSIFY_MAX_TOKENS,
                deadline=document.deadline,
                purpose="classify",
                attempt=attempt + 1,
            )
            value = _classification_value(answer.text)
            if value in allowed:
                return Classification(DocType(value), model)
            problem = f"{CLASSIFICATION_KEY} must be one of {', '.join(allowed)}; got {value!r}"
            conversation.correct(answer.text, [problem])
        logger.warning("llm_invalid_answer", model=model, purpose="classify")
        return Classification(DocType.UNKNOWN, model, review_code=INVALID_MODEL_ANSWER)

    async def extract(self, doc_type: DocType, document: ModelInput) -> Extraction:
        target = EXTRACTION_MODELS.get(doc_type)
        if target is None:
            raise ProviderNotConfigured(f"no extraction schema for document type {doc_type}")
        model, content = await self._content(
            document,
            max_pages=self._config.max_pages,
            max_chars=self._config.max_text_chars,
            pdf_images=self._config.pdf_page_images,
        )
        conversation = _Conversation(prompts.extract_system(doc_type), content)
        schema = response_schema(target)
        last_data: dict[str, Any] | None = None
        problems: list[str] = []
        for attempt in range(self._config.correction_attempts + 1):
            if attempt and not self._time_for(conversation.last_seconds, document.deadline):
                logger.info("llm_correction_skipped", model=model, reason="deadline")
                break
            answer = await self._ask(
                model,
                conversation,
                schema=schema,
                schema_name=doc_type.value,
                max_tokens=self._config.max_tokens,
                deadline=document.deadline,
                purpose="extract",
                attempt=attempt + 1,
            )
            data, problems = self._read_extraction(answer, target, model)
            if data is not None and not problems:
                return Extraction(data, model)
            if data is not None:
                last_data = data
            conversation.correct(answer.text, problems)
        logger.warning("llm_invalid_answer", model=model, purpose="extract", problems=len(problems))
        if last_data is not None:
            # JSON, but not valid for the schema: the stage reports the messages.
            return Extraction(last_data, model)
        return Extraction(None, model, review_code=INVALID_MODEL_ANSWER, problems=tuple(problems))

    def _read_extraction(
        self, answer: _Answer, target: type[pydantic.BaseModel], model: str
    ) -> tuple[dict[str, Any] | None, list[str]]:
        """(validated data, []) or (data or None, problems)."""
        try:
            parsed = parse_answer(answer.text)
        except AnswerNotJson as error:
            problems = [str(error)]
            if not answer.text.strip() and answer.reasoning_chars:
                problems.append(
                    "the answer was empty: only reasoning came back (keep "
                    "LLM_REASONING_EFFORT=none, or raise LLM_MAX_TOKENS)"
                )
            elif answer.finish_reason == "length":
                problems.append(
                    "the answer was cut off at the token limit (raise LLM_MAX_TOKENS, or "
                    "lower LLM_REASONING_EFFORT)"
                )
            return None, problems
        if not parsed.clean:
            logger.warning("llm_answer_not_plain_json", model=model)
        if not isinstance(parsed.value, dict):
            return None, [f"the answer must be one JSON object, not {type(parsed.value).__name__}"]
        data: dict[str, Any] = to_json_data(parsed.value)
        try:
            validated = target.model_validate(data)
        except pydantic.ValidationError as error:
            return data, validation_problems(error)
        return validated.model_dump(mode="json"), []

    # ------------------------------------------------------------------------ input

    async def _content(
        self,
        document: ModelInput,
        *,
        max_pages: int,
        max_chars: int,
        pdf_images: bool = False,
    ) -> tuple[str, list[ChatCompletionContentPartParam]]:
        """The model to ask and the user message: text; page images plus OCR text; or,
        with `pdf_images`, a PDF's page images (the source to read) plus its text layer
        (only a hint: it need not match what is printed)."""
        text = (document.source_text or "").strip()
        if text and document.content_kind is not ContentKind.IMAGE:
            if pdf_images and document.content_kind is ContentKind.TEXT:
                images = await self._images(document.file_path, max_pages, document.deadline)
                return self._config.vision_model, [
                    {"type": "text", "text": prompts.PDF_IMAGES_INTRO.format(count=len(images))},
                    *(image_part(image) for image in images),
                    {
                        "type": "text",
                        "text": f"{prompts.TEXT_LAYER_INTRO}\n\n"
                        f"{prompts.truncate(text, max_chars)}",
                    },
                ]
            body = f"{prompts.TEXT_INTRO}\n\n{prompts.truncate(text, max_chars)}"
            return self._config.text_model, [{"type": "text", "text": body}]
        images = await self._images(document.file_path, max_pages, document.deadline)
        parts: list[ChatCompletionContentPartParam] = [
            {"type": "text", "text": prompts.IMAGES_INTRO.format(count=len(images))},
            *(image_part(image) for image in images),
        ]
        if text:
            body = f"{prompts.OCR_INTRO}\n\n{prompts.truncate(text, max_chars)}"
            parts.append({"type": "text", "text": body})
        return self._config.vision_model, parts

    async def _images(self, path: Path, max_pages: int, deadline: float | None) -> list[bytes]:
        data = await asyncio.to_thread(path.read_bytes)  # FileNotFoundError: the stage retries
        time_limit = RENDER_TIMEOUT_SECONDS
        if deadline is not None:
            time_limit = max(1.0, min(time_limit, deadline - asyncio.get_running_loop().time()))
        outcome = await run_isolated(
            page_images, data, max_pages, self._config.image_max_side, time_limit=time_limit
        )
        if outcome[0] == "unreadable":
            raise DocumentUnreadable(outcome[1], model=self._config.vision_model)
        return outcome[1]

    # ---------------------------------------------------------------------- request

    def _time_for(self, last_seconds: float, deadline: float | None) -> bool:
        """Whether another request as long as the last one ends before the deadline."""
        if deadline is None:
            return True
        return deadline - asyncio.get_running_loop().time() > last_seconds

    def _timeout(self, deadline: float | None, model: str) -> float:
        if deadline is None:
            return self._config.request_timeout
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise ProviderUnavailable("no time left for the model request", model=model)
        return min(self._config.request_timeout, remaining)

    async def _ask(
        self,
        model: str,
        conversation: "_Conversation",
        *,
        schema: dict[str, Any],
        schema_name: str,
        max_tokens: int,
        deadline: float | None,
        purpose: str,
        attempt: int,
    ) -> _Answer:
        # Each refusal switches one request detail off for this model, so this asks at
        # most three times.
        loop = asyncio.get_running_loop()
        while True:
            try:
                return await self._request(
                    model,
                    conversation,
                    schema,
                    schema_name,
                    max_tokens,
                    deadline,
                    structured=model not in self._schemaless,
                    reasoning=self._no_reasoning.get(model, 0.0) <= loop.time(),
                )
            except _SchemaRefused as refused:
                self._schemaless.add(model)
                logger.warning(
                    "llm_structured_output_unsupported",
                    model=model,
                    detail=str(refused),
                    purpose=purpose,
                    attempt=attempt,
                )
            except _ReasoningRefused as refused:
                self._no_reasoning[model] = loop.time() + NO_REASONING_SECONDS
                logger.warning(
                    "llm_reasoning_effort_unsupported",
                    model=model,
                    effort=self._config.reasoning_effort,
                    detail=str(refused),
                    purpose=purpose,
                    attempt=attempt,
                    retry_after_hours=NO_REASONING_SECONDS / 3600,
                )

    async def _request(
        self,
        model: str,
        conversation: "_Conversation",
        schema: dict[str, Any],
        schema_name: str,
        max_tokens: int,
        deadline: float | None,
        *,
        structured: bool,
        reasoning: bool,
    ) -> _Answer:
        config = self._config
        response_format: ResponseFormatJSONSchema | openai.Omit = openai.omit
        if structured:
            response_format = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "schema": schema, "strict": True},
            }
        extra_body: dict[str, object] = {}
        if reasoning:
            extra_body["reasoning_effort"] = config.reasoning_effort
        requested_tokens = max_tokens + REASONING_BUDGET.get(config.reasoning_effort, 0)
        timeout = self._timeout(deadline, model)
        loop = asyncio.get_running_loop()
        started = loop.time()  # a duration, not a date: the event loop's monotonic clock
        try:
            completion = await self._client.chat.completions.create(
                model=model,
                messages=conversation.messages(None if structured else schema),
                temperature=0,
                seed=config.seed,
                max_tokens=requested_tokens,
                response_format=response_format,
                extra_body=extra_body or None,
                timeout=timeout,
            )
        except openai.APITimeoutError:
            raise ProviderUnavailable(
                f"{config.kind}: no answer from {config.shown_url} within {timeout:g} s",
                model=model,
            ) from None
        except openai.APIConnectionError as error:
            cause = error.__cause__ or error
            raise ProviderUnavailable(
                f"{config.kind}: cannot reach {config.shown_url} ({type(cause).__name__}: "
                f"{self._scrub(str(cause))}); is the server running?",
                model=model,
            ) from None
        except openai.APIStatusError as error:
            raise self._status_error(error, model, structured, reasoning) from None
        except openai.OpenAIError as error:
            raise ProviderUnavailable(
                f"{config.kind}: {type(error).__name__}: {self._scrub(str(error))}", model=model
            ) from None
        seconds = loop.time() - started
        choice = completion.choices[0] if completion.choices else None
        text = (choice.message.content or "") if choice else ""
        finish_reason = choice.finish_reason if choice else None
        # Thinking models return their reasoning beside the answer (LM Studio, Ollama:
        # `reasoning_content` / `reasoning`); only its length is logged.
        extra = (choice.message.model_extra or {}) if choice else {}
        thoughts = extra.get("reasoning_content") or extra.get("reasoning") or ""
        reasoning_chars = len(thoughts) if isinstance(thoughts, str) else 0
        usage = completion.usage
        logger.info(
            "llm_request",
            model=model,
            structured=structured,
            seconds=round(seconds, 2),
            prompt_tokens=usage.prompt_tokens if usage else None,
            completion_tokens=usage.completion_tokens if usage else None,
            reasoning_chars=reasoning_chars,
            finish_reason=finish_reason,
        )
        context = config.context_length
        if context and usage and usage.prompt_tokens + requested_tokens > context:
            # Ollama drops what does not fit without an error: earlier messages, the
            # start of the prompt, or the end of the answer.
            logger.warning(
                "llm_context_nearly_full",
                model=model,
                prompt_tokens=usage.prompt_tokens,
                max_tokens=requested_tokens,
                context_length=context,
            )
        conversation.last_seconds = seconds
        return _Answer(text, finish_reason, seconds, reasoning_chars)

    def _status_error(
        self, error: openai.APIStatusError, model: str, structured: bool, reasoning: bool
    ) -> Exception:
        config = self._config
        status = error.status_code
        where = f"{config.kind} at {config.shown_url}"
        if status in (401, 403):
            # The server's text may quote the key (or part of it): it is not shown.
            return ProviderNotConfigured(
                f"{where} refused the request (HTTP {status}); check LLM_API_KEY",
                model=model,
            )
        detail = " ".join(self._scrub(str(error.message)).split())[:MAX_DETAIL_LENGTH]
        if status == 404 or _MISSING_MODEL.search(detail):
            return ProviderNotConfigured(
                f"{where} has no model {model!r} (HTTP {status}: {detail}); load or pull it, "
                "or set LLM_TEXT_MODEL / LLM_VISION_MODEL",
                model=model,
            )
        if status in (408, 409, 425, 429) or status >= 500:
            return ProviderUnavailable(f"{where}: HTTP {status}: {detail}", model=model)
        if status in (400, 422):
            if structured and _SCHEMA_REFUSED.search(detail):
                return _SchemaRefused(f"HTTP {status}: {detail}", model=model)
            if reasoning and _REASONING_REFUSED.search(detail):
                return _ReasoningRefused(f"HTTP {status}: {detail}", model=model)
        return RequestRejected(
            f"{where} refused the request (HTTP {status}: {detail})", model=model
        )

    def _scrub(self, text: str) -> str:
        """`text` without URL credentials and without the API key."""
        text = _USERINFO.sub("", text)
        key = self._config.api_key
        if len(key) >= 8:  # a short key would blank out ordinary words
            text = text.replace(key, "***")
        return text


def image_part(jpeg: bytes) -> ChatCompletionContentPartImageParam:
    """A chat content part holding the JPEG as a data URL (as `image_part` in LLM_FAQ)."""
    encoded = base64.b64encode(jpeg).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}}


class _SchemaRefused(LlmError):
    """The server refused `response_format: json_schema` (handled inside the provider)."""


class _ReasoningRefused(LlmError):
    """The server refused `reasoning_effort` (handled inside the provider)."""


class _Conversation:
    """The messages of one question: system prompt, document, then corrections."""

    def __init__(self, system: str, content: Sequence[ChatCompletionContentPartParam]) -> None:
        self._system = system
        self._content = list(content)
        self._turns: list[ChatCompletionMessageParam] = []
        self.last_seconds = 0.0

    def messages(self, schema_in_prompt: dict[str, Any] | None) -> list[ChatCompletionMessageParam]:
        system = self._system
        if schema_in_prompt is not None:
            system = prompts.with_schema(system, schema_in_prompt)
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": self._content},
            *self._turns,
        ]

    def correct(self, answer: str, problems: Sequence[str]) -> None:
        self._turns.append({"role": "assistant", "content": answer})
        self._turns.append({"role": "user", "content": prompts.correction(list(problems))})


def _classification_value(text: str) -> str | None:
    """The `doc_type` the answer names: `{"doc_type": "..."}`, a JSON string, or a bare
    word (a server that ignored the schema)."""
    try:
        value = parse_answer(text).value
    except AnswerNotJson:
        value = text.strip().strip("\"'.").lower()
    if isinstance(value, dict):
        value = value.get(CLASSIFICATION_KEY)
    return value.strip().lower() if isinstance(value, str) else None
