"""Language-model providers behind one small interface (`provider.LlmProvider`).

`build_provider(settings)` picks the provider named by `LLM_PROVIDER`. Stage 2 has only
`fake` (answers from the example manifest); `lmstudio` and `ollama` raise
`ProviderNotConfigured` until stage 3 adds them, so a worker configured for them fails its
model stages visibly (FAILED, not endless retries) instead of guessing.
"""

from digital_mailroom.config import Settings
from digital_mailroom.llm.fake import FAKE_MODEL, FakeProvider
from digital_mailroom.llm.provider import (
    Classification,
    Extraction,
    LlmError,
    LlmProvider,
    ModelInput,
    ProviderNotConfigured,
    ProviderUnavailable,
)


def build_provider(settings: Settings) -> LlmProvider:
    """The provider selected by `settings.llm_provider`.

    Raises `ProviderNotConfigured` for a provider this build does not implement yet.
    """
    if settings.llm_provider == "fake":
        return FakeProvider(settings.examples_dir)
    raise ProviderNotConfigured(
        f"LLM_PROVIDER={settings.llm_provider} is not implemented until stage 3; "
        "use LLM_PROVIDER=fake"
    )


__all__ = [
    "FAKE_MODEL",
    "Classification",
    "Extraction",
    "FakeProvider",
    "LlmError",
    "LlmProvider",
    "ModelInput",
    "ProviderNotConfigured",
    "ProviderUnavailable",
    "build_provider",
]
