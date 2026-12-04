"""Optional second-pass transcription for image evaluation."""

import asyncio
import uuid
from dataclasses import replace

from openai import APIError, AsyncOpenAI

from digital_mailroom.config import Settings
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.extraction import source_parts
from digital_mailroom.llm.images import page_images
from digital_mailroom.llm.openai_compatible import ProviderConfig, image_part
from digital_mailroom.pipeline.contracts import (
    Advance,
    DocumentLookups,
    DocumentSnapshot,
    StageContext,
)
from digital_mailroom.pipeline.isolation import run_isolated
from digital_mailroom.pipeline.stages.text import clean_text
from digital_mailroom.pipeline.stages.validate import ValidateStage

_TRANSCRIBE = (
    "Transcribe the visible printed and handwritten text on the document in its original "
    "language and order. Preserve all digits, date separators, line breaks and table rows. "
    "Return the transcription only. Leave illegible text unread."
)


async def compare_image_evidence(
    settings: Settings, snapshot: DocumentSnapshot, lookups: DocumentLookups
) -> dict[str, bool]:
    if snapshot.extracted is None:
        return {"Model transcript": False, "Tesseract and transcript": False}
    config = ProviderConfig.from_settings(settings)
    data = await asyncio.to_thread(snapshot.file_path(settings.data_dir).read_bytes)
    rendered = await run_isolated(
        page_images, data, config.max_pages, config.image_max_side, time_limit=60
    )
    if rendered[0] == "unreadable":
        raise RuntimeError(
            f"cannot prepare the image for transcription: {snapshot.original_filename}"
        )
    try:
        async with AsyncOpenAI(
            api_key=config.api_key,
            base_url=config.base_url,
            # The SDK retries 5xx, 408, 429 and dropped connections: one sporadic Ollama 500
            # in the middle of a long answer must not end a whole evaluation run.
            max_retries=2,
            timeout=config.request_timeout,
        ) as client:
            answer = await client.chat.completions.create(
                model=config.vision_model,
                messages=[
                    {"role": "system", "content": _TRANSCRIBE},
                    {"role": "user", "content": [image_part(image) for image in rendered[1]]},
                ],
                max_tokens=config.max_tokens,
                temperature=0,
                seed=config.seed,
            )
    except APIError as error:
        raise RuntimeError(f"model transcription failed ({type(error).__name__})") from None
    if not answer.choices or answer.choices[0].finish_reason == "length":
        raise RuntimeError("model transcription did not finish")
    transcript = (
        source_parts.without_markers(clean_text(answer.choices[0].message.content or "")).strip()
        or None
    )
    # After its own OCR marker when the source text is marked (a partly scanned PDF):
    # never part of a text-layer part, read exactly.
    combined = source_parts.with_ocr_part(snapshot.source_text, transcript)
    stage = ValidateStage()
    context = StageContext(Stage.VALIDATE, 1, uuid.uuid4(), settings, lookups)
    approvals: dict[str, bool] = {}
    for label, evidence in (
        ("Model transcript", transcript),
        ("Tesseract and transcript", combined),
    ):
        result = await stage(
            context, replace(snapshot, source_text=evidence, status=DocumentStatus.EXTRACTED)
        )
        approvals[label] = isinstance(result, Advance) and result.status is DocumentStatus.APPROVED
    return approvals
