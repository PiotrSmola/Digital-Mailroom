"""What the pipeline asks a language model: the document type, then the document's data.

A provider answers two questions about one document: `classify` (which `DocType`) and
`extract` (the fields of a given type, as JSON-compatible data that the stage validates
with the type's Pydantic model). Providers: `fake` (answers from the committed example
manifest, no model) and the OpenAI-compatible servers LM Studio and Ollama
(`llm.openai_compatible`).

Errors (each may carry the `model` it concerns, recorded on the stage run):

- `ProviderUnavailable` is transient (timeout, server down or overloaded): the stage
  retries;
- `ProviderNotConfigured` is permanent for this configuration (unknown provider, wrong
  base URL, a model the server does not have, no manifest): the stage fails at once, so
  a misconfigured worker is visible;
- `RequestRejected`: the server refused this one request (HTTP 4xx other than the
  above, e.g. a document too long for the context): the stage fails, a person decides;
- `DocumentUnreadable`: the stored file cannot be turned into model input (a broken
  image): the stage fails like the text stage does for a corrupt file.
"""

import dataclasses
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final, Protocol

from digital_mailroom.domain.document import ContentKind, DocType

# ------------------------------------------------------------------------------ codes
# Stable snake_case codes (stored in the database, translated by the panel).

# Review reason: the model's answer stayed unusable (not JSON, not one of the allowed
# values) after the correction requests. Data that is JSON but does not fit the type's
# schema is `invalid_extraction` (kind `model`) instead, with the validation messages.
INVALID_MODEL_ANSWER: Final = "invalid_model_answer"
# Error (Fail): the model server refused the request itself (HTTP 4xx).
LLM_REQUEST_REJECTED: Final = "llm_request_rejected"


@dataclasses.dataclass(frozen=True, slots=True)
class ModelInput:
    """What a provider gets to see of a document."""

    sha256: str
    content_kind: ContentKind | None
    source_text: str | None  # PDF text layer, e-mail body, or OCR text of an image
    file_path: Path  # the stored file (a vision model renders pages from it)
    # `loop.time()` by which the answer must be there (the stage timeout minus a margin);
    # None = no limit beyond the provider's own request timeout. A provider does not start
    # a correction request it cannot finish in time.
    deadline: float | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Classification:
    doc_type: DocType
    model: str
    # The review code when `doc_type` is UNKNOWN and the provider knows why (e.g.
    # `fake_provider_unknown_file`, `invalid_model_answer`); None means the model itself
    # chose `unknown`.
    review_code: str | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Extraction:
    # The fields as JSON-compatible data (amounts as strings), not yet validated by the
    # stage; None when the provider has no usable answer (`review_code` says why).
    data: Mapping[str, Any] | None
    model: str
    review_code: str | None = None
    # Human-readable reasons when `data` is None (e.g. why the answer was not JSON).
    problems: tuple[str, ...] = ()


class LlmError(Exception):
    """A provider could not answer."""

    def __init__(self, message: str, *, model: str | None = None) -> None:
        super().__init__(message)
        self.model = model  # the model the request was for, when there was one


class ProviderUnavailable(LlmError):
    """Transient: the model server did not answer (retry later)."""


class ProviderNotConfigured(LlmError):
    """Permanent: this provider cannot work here (unknown, misconfigured, no model)."""


class RequestRejected(LlmError):
    """Permanent for this document: the server refused the request (HTTP 4xx)."""


class DocumentUnreadable(LlmError):
    """Permanent: the stored file cannot be turned into model input."""


class LlmProvider(Protocol):
    """A language model, or the `fake` stand-in, as the pipeline stages use it."""

    @property
    def name(self) -> str:
        """Recorded as `stage_runs.model` when a call fails before naming its model."""
        ...

    async def classify(self, document: ModelInput) -> Classification: ...

    async def extract(self, doc_type: DocType, document: ModelInput) -> Extraction: ...
