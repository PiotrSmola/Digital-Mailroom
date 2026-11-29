"""Language-model providers behind one small interface (`provider.LlmProvider`).

`build_provider(settings)` picks the provider named by `LLM_PROVIDER`: `fake` (answers
from the example manifest, no model), or `lmstudio` / `ollama` (the OpenAI-compatible
servers, `openai_compatible.OpenAICompatibleProvider`, with `LLM_TEXT_MODEL` for text and
`LLM_VISION_MODEL` for page images).

The names below are imported on first use (PEP 562), not with the package: the page
renderer `llm.images` runs in a fresh child process per document
(`pipeline.isolation.run_isolated`), and importing it must not drag in the HTTP client,
the settings and the database models first (that took seconds per call).
"""

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from digital_mailroom.config import Settings
    from digital_mailroom.llm.fake import FAKE_MODEL, FakeProvider
    from digital_mailroom.llm.openai_compatible import OpenAICompatibleProvider, ProviderConfig
    from digital_mailroom.llm.provider import (
        INVALID_MODEL_ANSWER,
        LLM_REQUEST_REJECTED,
        Classification,
        DocumentUnreadable,
        Extraction,
        LlmError,
        LlmProvider,
        ModelInput,
        ProviderNotConfigured,
        ProviderUnavailable,
        RequestRejected,
    )

_EXPORTS = {
    "FAKE_MODEL": "fake",
    "FakeProvider": "fake",
    "OpenAICompatibleProvider": "openai_compatible",
    "ProviderConfig": "openai_compatible",
    "INVALID_MODEL_ANSWER": "provider",
    "LLM_REQUEST_REJECTED": "provider",
    "Classification": "provider",
    "DocumentUnreadable": "provider",
    "Extraction": "provider",
    "LlmError": "provider",
    "LlmProvider": "provider",
    "ModelInput": "provider",
    "ProviderNotConfigured": "provider",
    "ProviderUnavailable": "provider",
    "RequestRejected": "provider",
}


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(f"{__name__}.{module}"), name)


def build_provider(settings: "Settings") -> "LlmProvider":
    """The provider selected by `settings.llm_provider`.

    Raises `ProviderNotConfigured` for a provider name this build does not know.
    """
    from digital_mailroom.llm.fake import FakeProvider
    from digital_mailroom.llm.openai_compatible import OpenAICompatibleProvider
    from digital_mailroom.llm.provider import ProviderNotConfigured

    if settings.llm_provider == "fake":
        return FakeProvider(settings.examples_dir)
    if settings.llm_provider in ("lmstudio", "ollama"):
        return OpenAICompatibleProvider.from_settings(settings)
    raise ProviderNotConfigured(f"unknown LLM_PROVIDER={settings.llm_provider}")


__all__ = [
    "FAKE_MODEL",
    "INVALID_MODEL_ANSWER",
    "LLM_REQUEST_REJECTED",
    "Classification",
    "DocumentUnreadable",
    "Extraction",
    "FakeProvider",
    "LlmError",
    "LlmProvider",
    "ModelInput",
    "OpenAICompatibleProvider",
    "ProviderConfig",
    "ProviderNotConfigured",
    "ProviderUnavailable",
    "RequestRejected",
    "build_provider",
]
