"""What the pipeline asks a language model: the document type, then the document's data.

A provider answers two questions about one document: `classify` (which `DocType`) and
`extract` (the fields of a given type, as JSON-compatible data that the stage validates
with the type's Pydantic model). Stage 2 ships only the `fake` provider (answers from the
committed example manifest, no model); the OpenAI-compatible providers (LM Studio,
Ollama) arrive in stage 3.

Errors: `ProviderUnavailable` is transient (timeout, server down: the stage retries);
`ProviderNotConfigured` is permanent (a provider that cannot work in this build or
configuration: the stage fails at once, so a misconfigured worker is visible).
"""

import dataclasses
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol

from digital_mailroom.domain.document import ContentKind, DocType


@dataclasses.dataclass(frozen=True, slots=True)
class ModelInput:
    """What a provider gets to see of a document."""

    sha256: str
    content_kind: ContentKind | None
    source_text: str | None
    file_path: Path  # the stored file (a vision model renders pages from it)


@dataclasses.dataclass(frozen=True, slots=True)
class Classification:
    doc_type: DocType
    model: str
    # The review code when `doc_type` is UNKNOWN and the provider knows why (e.g.
    # `fake_provider_unknown_file`); None means the model itself chose `unknown`.
    review_code: str | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Extraction:
    # The fields as JSON-compatible data (amounts as strings), not yet validated; None
    # when the provider has no answer for this document (`review_code` says why).
    data: Mapping[str, Any] | None
    model: str
    review_code: str | None = None


class LlmError(Exception):
    """A provider could not answer."""


class ProviderUnavailable(LlmError):
    """Transient: the model server did not answer (retry later)."""


class ProviderNotConfigured(LlmError):
    """Permanent: this provider cannot work here (unknown, not implemented, no data)."""


class LlmProvider(Protocol):
    """A language model, or the `fake` stand-in, as the pipeline stages use it."""

    @property
    def name(self) -> str:
        """Recorded as `stage_runs.model` (`fake`, or the model id)."""
        ...

    async def classify(self, document: ModelInput) -> Classification: ...

    async def extract(self, doc_type: DocType, document: ModelInput) -> Extraction: ...
