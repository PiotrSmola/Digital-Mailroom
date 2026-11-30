"""The stage handlers (agent C): `build_handlers(settings)` gives the runner one per stage.

Each handler is a coroutine `handle(ctx, document) -> StageResult` (see
`pipeline/contracts.py` and `pipeline/README.md`). The runner consumes only the stages in
this mapping. `export` delivers approved invoices to the accounting system (the webhook
in `export.webhook`); for types without an exporter APPROVED is final.

The language-model provider is built on first use, not here: when it cannot work (an
unknown `LLM_PROVIDER`, the `fake` provider without its manifest, a wrong base URL or a
model the server does not have) the workers still start, KSeF XML still flows, and only
documents that need a model fail visibly with `llm_provider_not_configured`. A model
server that is down or busy is retried instead (`llm_provider_unavailable`).
"""

from collections.abc import Mapping
from functools import cache
from types import MappingProxyType

from digital_mailroom.config import Settings
from digital_mailroom.domain.status import Stage
from digital_mailroom.llm import LlmProvider, build_provider
from digital_mailroom.pipeline.contracts import StageHandler
from digital_mailroom.pipeline.stages.classify import ClassifyStage
from digital_mailroom.pipeline.stages.export import ExportStage
from digital_mailroom.pipeline.stages.extract import ExtractStage
from digital_mailroom.pipeline.stages.text import TextStage
from digital_mailroom.pipeline.stages.validate import ValidateStage


def build_handlers(settings: Settings) -> Mapping[Stage, StageHandler]:
    """The handlers of every stage: text, classify, extract, validate and export."""

    @cache
    def provider() -> LlmProvider:
        # A raised ProviderNotConfigured is not cached: every call reports it again.
        return build_provider(settings)

    return MappingProxyType(
        {
            Stage.TEXT: TextStage.from_settings(settings),
            Stage.CLASSIFY: ClassifyStage(provider),
            Stage.EXTRACT: ExtractStage(provider),
            Stage.VALIDATE: ValidateStage(),
            Stage.EXPORT: ExportStage.from_settings(settings),
        }
    )


__all__ = ["build_handlers"]
