"""Guards the official MF sample invoices against silent changes (line endings, edits)."""

import hashlib
import re
from pathlib import Path

import pytest

OFFICIAL_DIR = Path(__file__).parents[1] / "fixtures/ksef/official"
README = OFFICIAL_DIR / "README.md"
_ROW = re.compile(r"^\| `(?P<name>[^`]+\.xml)` \| `(?P<digest>[0-9a-f]{64})` \|$", re.MULTILINE)


def _documented() -> dict[str, str]:
    return {m["name"]: m["digest"] for m in _ROW.finditer(README.read_text(encoding="utf-8"))}


def test_readme_documents_exactly_the_files_on_disk() -> None:
    on_disk = {path.name for path in OFFICIAL_DIR.glob("*.xml")}
    assert len(on_disk) == 26
    assert set(_documented()) == on_disk


@pytest.mark.parametrize("name", sorted(_documented()))
def test_sample_matches_documented_sha256(name: str) -> None:
    actual = hashlib.sha256((OFFICIAL_DIR / name).read_bytes()).hexdigest()
    assert actual == _documented()[name]


def test_samples_keep_their_original_line_endings() -> None:
    # The archive members are mostly CRLF; a normalising checkout would also break the SHA.
    assert any(b"\r\n" in path.read_bytes() for path in OFFICIAL_DIR.glob("*.xml"))
