"""The `fake` provider: answers from the committed example manifest, never calls a model.

With `LLM_PROVIDER=fake` the pipeline runs end to end without a model server: the
answers come from `settings.examples_dir / "manifest.jsonl"` (one JSON object per line
with `path`, `sha256`, `doc_type` and the ground truth `expected`; see
`tools/synth/manifest.py`). The file is read here with the standard library only, because
the workers run in the `runtime` image, which has no `synth` dependency group.

Which entry answers for a document:

1. the printed key: an entry matches when its key occurs in the document's source text
   as a whole token (not inside a longer number or identifier), and exactly one entry
   matches. The key is the entry's `key` (a trainee request's form number) or else its
   `expected.number` (the invoice number). PDF and JPEG bytes depend on library versions
   in the image, the printed key does not;
2. otherwise (no text, as for images before OCR, or no unique match) the file's SHA-256;
3. otherwise nothing: classification answers `unknown` with the review code
   `fake_provider_unknown_file`, and the document goes to a person, never to FAILED.

E-mails have no key: `.eml` bytes come from the standard library alone and do not change
between image builds, so their SHA-256 finds them; images before OCR have no text and
are found the same way.

An answer is the entry's `doc_type` (classification) and its `expected` record without
`defects` (extraction).
"""

import dataclasses
import json
import re
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from digital_mailroom.domain.document import DocType
from digital_mailroom.llm.provider import (
    Classification,
    Extraction,
    ModelInput,
    ProviderNotConfigured,
)
from digital_mailroom.pipeline.contracts import FAKE_PROVIDER_UNKNOWN_FILE

FAKE_MODEL: Final = "fake"
MANIFEST_NAME: Final = "manifest.jsonl"
# Keys of `expected` that are ground-truth bookkeeping, not document fields.
NON_FIELD_KEYS: Final = frozenset({"defects"})
# Characters that continue a document number: a number next to one of them is part of a
# longer token (`FV/013/09/26`, `1013/09/26`, `013/09/26-K`), not the number itself.
_TOKEN_CHARS: Final = r"\w/\-"  # noqa: S105 (a character class, not a secret)


@dataclasses.dataclass(frozen=True, slots=True)
class ManifestAnswer:
    path: str
    sha256: str
    doc_type: DocType
    # The token printed in the document that identifies it (form or invoice number).
    number: str | None
    expected: Mapping[str, Any]

    def fields(self) -> dict[str, Any]:
        """The expected record as extraction data (without `defects`)."""
        return {key: value for key, value in self.expected.items() if key not in NON_FIELD_KEYS}


def number_pattern(number: str) -> re.Pattern[str]:
    """Matches `number` as a whole token; a sentence's full stop after it is fine."""
    return re.compile(
        rf"(?<![{_TOKEN_CHARS}]){re.escape(number)}(?![{_TOKEN_CHARS}]|\.\w)", re.UNICODE
    )


def read_answers(manifest: Path) -> list[ManifestAnswer]:
    """Parse the manifest; raises `ProviderNotConfigured` when it is missing or invalid."""
    try:
        text = manifest.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ProviderNotConfigured(
            f"fake provider: no manifest at {manifest} (is datasets/examples mounted?)"
        ) from None
    answers: list[ManifestAnswer] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
            expected = entry["expected"]
            if not isinstance(expected, dict):
                raise TypeError("expected must be an object")
            key = entry.get("key")
            number = key if isinstance(key, str) and key.strip() else expected.get("number")
            answers.append(
                ManifestAnswer(
                    path=str(entry["path"]),
                    sha256=str(entry["sha256"]).lower(),
                    doc_type=DocType(entry["doc_type"]),
                    number=number if isinstance(number, str) and number.strip() else None,
                    expected=expected,
                )
            )
        except (ValueError, KeyError, TypeError) as error:
            raise ProviderNotConfigured(
                f"fake provider: {manifest} line {line_number} is not a manifest entry "
                f"({type(error).__name__}: {error})"
            ) from None
    return answers


def find_answer(answers: Sequence[ManifestAnswer], document: ModelInput) -> ManifestAnswer | None:
    """The entry answering for `document`: by printed key, else by SHA-256."""
    text = document.source_text or ""
    if text:
        by_number = [
            answer
            for answer in answers
            if answer.number is not None and number_pattern(answer.number).search(text)
        ]
        if len(by_number) == 1:
            return by_number[0]
    by_digest = [answer for answer in answers if answer.sha256 == document.sha256.lower()]
    return by_digest[0] if by_digest else None


class FakeProvider:
    """`LlmProvider` backed by the example manifest (read once, on first use)."""

    def __init__(self, examples_dir: Path) -> None:
        self._manifest = examples_dir / MANIFEST_NAME
        self._answers: list[ManifestAnswer] | None = None
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return FAKE_MODEL

    def answers(self) -> list[ManifestAnswer]:
        with self._lock:
            if self._answers is None:
                self._answers = read_answers(self._manifest)
            return self._answers

    async def classify(self, document: ModelInput) -> Classification:
        answer = find_answer(self.answers(), document)
        if answer is None:
            return Classification(
                DocType.UNKNOWN, FAKE_MODEL, review_code=FAKE_PROVIDER_UNKNOWN_FILE
            )
        return Classification(answer.doc_type, FAKE_MODEL)

    async def extract(self, doc_type: DocType, document: ModelInput) -> Extraction:
        answer = find_answer(self.answers(), document)
        if answer is None or answer.doc_type is not doc_type:
            # Unknown file, or a person chose a type the example is not: no answer.
            return Extraction(None, FAKE_MODEL, review_code=FAKE_PROVIDER_UNKNOWN_FILE)
        return Extraction(answer.fields(), FAKE_MODEL)
