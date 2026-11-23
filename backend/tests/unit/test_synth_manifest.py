"""`manifest.py`: path validation, hashing, JSONL round trip, ground-truth round trip."""

import hashlib
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from digital_mailroom.tools.synth.manifest import (
    DocForm,
    DocType,
    ManifestEntry,
    Split,
    invoice_entry,
    read_manifest,
    sha256_hex,
    write_manifest,
)
from digital_mailroom.tools.synth.records import (
    InvoiceRecord,
    generate_invoice_records,
    record_to_json,
    with_number,
)

_SHA = "a" * 64
# A shape like `degrade.pdf_to_image_with_params` gives: str, float, int and bool values.
_DEGRADATION: dict[str, str | float | int | bool] = {
    "profile": "scan",
    "rotation_deg": -0.7316402137490861,
    "gamma": 1.0,
    "edge_shadow": False,
    "edge_shadow_edge": "none",
    "dust_specks": 3,
    "jpeg_quality": 85,
    "width": 1654,
    "height": 2339,
}


def _entry_args(**overrides: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "path": "invoices/0001.pdf",
        "sha256": _SHA,
        "doc_type": "invoice",
        "form": "pdf",
        "layout": "basic",
        "split": "dev",
        "seed": 1,
        "expected": {"number": "FV/1"},
    }
    return args | overrides


@pytest.mark.parametrize(
    "path",
    ["a.pdf", "invoices/0001.pdf", "a/b/c/d.xml", "faktura ąę.pdf", "x/.hidden", "a..b.pdf"],
)
def test_valid_paths(path: str) -> None:
    assert ManifestEntry(**_entry_args(path=path)).path == path


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/etc/passwd",
        "/invoices/1.pdf",
        "../1.pdf",
        "a/../b.pdf",
        "a/b/..",
        "..",
        "a\\b.pdf",
        "..\\x.pdf",
        "./a.pdf",
        "a//b.pdf",
        "a/b/",
        "a/./b.pdf",
    ],
)
def test_invalid_paths(path: str) -> None:
    with pytest.raises(ValidationError):
        ManifestEntry(**_entry_args(path=path))


@pytest.mark.parametrize("path", [".", "C:/x.pdf", "c:x.pdf", "D:", "a/."])
def test_dot_and_drive_paths_are_rejected(path: str) -> None:
    with pytest.raises(ValidationError):
        ManifestEntry(**_entry_args(path=path))


@pytest.mark.parametrize("sha", ["", "A" * 64, "a" * 63, "a" * 65, "g" * 64, " " + "a" * 63])
def test_invalid_sha256(sha: str) -> None:
    with pytest.raises(ValidationError):
        ManifestEntry(**_entry_args(sha256=sha))


def test_extra_fields_enums_and_frozen() -> None:
    with pytest.raises(ValidationError):
        ManifestEntry(**_entry_args(surprise=1))
    for key, bad in (("doc_type", "receipt"), ("form", "docx"), ("split", "train"), ("layout", "")):
        with pytest.raises(ValidationError):
            ManifestEntry(**_entry_args(**{key: bad}))
    entry = ManifestEntry(**_entry_args())
    with pytest.raises(ValidationError):
        entry.seed = 2  # type: ignore[misc]
    assert entry.profile is None
    assert entry.degradation is None
    assert entry.defects == ()


def _image_args(**overrides: Any) -> dict[str, Any]:
    image = {"path": "a.jpg", "form": "image", "profile": "scan", "degradation": _DEGRADATION}
    return _entry_args(**image) | overrides


def test_image_entry_keeps_degradation_value_types() -> None:
    entry = ManifestEntry(**_image_args())
    assert entry.degradation == _DEGRADATION
    assert entry.degradation is not None
    for key, value in _DEGRADATION.items():
        assert type(entry.degradation[key]) is type(value), key
    back = ManifestEntry.model_validate_json(entry.model_dump_json())
    assert back == entry
    assert back.degradation is not None
    for key, value in _DEGRADATION.items():
        assert type(back.degradation[key]) is type(value), key  # 85 stays int, 1.0 float
    assert back.model_dump_json() == entry.model_dump_json()


@pytest.mark.parametrize(
    "overrides",
    [
        {"degradation": None},  # an image needs its parameters
        {"degradation": {}},
        {"profile": None},  # ... and a profile
        {"profile": "phone"},  # the parameters' profile must match
        {"degradation": {k: v for k, v in _DEGRADATION.items() if k != "profile"}},
        {"degradation": _DEGRADATION | {"corners": [1, 2]}},  # flat values only
        {"degradation": _DEGRADATION | {"nested": {"a": 1}}},
        {"degradation": _DEGRADATION | {"missing": None}},
    ],
)
def test_invalid_image_entries(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ManifestEntry(**_image_args(**overrides))


@pytest.mark.parametrize("form", ["pdf", "ksef_xml"])
@pytest.mark.parametrize(
    "overrides",
    [{"profile": "scan"}, {"degradation": _DEGRADATION}, {"profile": "scan", "degradation": {}}],
)
def test_xml_and_pdf_entries_take_no_profile_or_degradation(
    form: str, overrides: dict[str, Any]
) -> None:
    with pytest.raises(ValidationError, match="has no profile or degradation"):
        ManifestEntry(**_entry_args(form=form, **overrides))


def test_sha256_hex_matches_hashlib() -> None:
    assert sha256_hex(b"abc") == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )
    assert sha256_hex(b"") == hashlib.sha256(b"").hexdigest()
    payload = bytes(range(256)) * 10
    assert sha256_hex(payload) == hashlib.sha256(payload).hexdigest()


def _entries() -> list[ManifestEntry]:
    records = generate_invoice_records(seed=2, count=3)
    entries = []
    for index, record in enumerate(records):
        numbered = with_number(record, f"FV/{index}/ą")
        image = index == 2
        entries.append(
            invoice_entry(
                path=f"invoices/{index:04d}.{'jpg' if image else 'pdf'}",
                data=f"bytes-{index}".encode(),
                record=numbered,
                form=DocForm.IMAGE if image else DocForm.PDF,
                layout="basic",
                split=Split.TEST if index else Split.DEV,
                seed=index,
                profile="scan" if image else None,
                degradation=_DEGRADATION if image else None,
            )
        )
    return entries


def test_invoice_entry_fields() -> None:
    record = generate_invoice_records(seed=2, count=1)[0]
    entry = invoice_entry(
        path="a.xml",
        data=b"<x/>",
        record=record,
        form=DocForm.KSEF_XML,
        layout="fa3",
        split=Split.DEV,
        seed=5,
    )
    assert entry.sha256 == hashlib.sha256(b"<x/>").hexdigest()
    assert entry.doc_type is DocType.INVOICE
    assert entry.expected == record_to_json(record)
    assert entry.defects == record.defects == ()
    assert entry.profile is None
    assert entry.degradation is None


def test_write_and_read_round_trip_bytes_and_encoding(tmp_path: Path) -> None:
    entries = _entries()
    assert entries[2].degradation == _DEGRADATION
    path = tmp_path / "nested" / "dir" / "manifest.jsonl"  # parents are created
    write_manifest(path, entries)
    raw = path.read_bytes()
    text = raw.decode("utf-8")  # strictly UTF-8
    assert b"\r" not in raw
    assert raw.endswith(b"\n")
    assert text.count("\n") == len(entries)
    assert all(line.startswith("{") and line.endswith("}") for line in text.splitlines())
    assert "ą" in text  # Polish characters are written as UTF-8, not escaped
    assert "\\u0105" not in text
    assert read_manifest(path) == entries
    # idempotent and byte-identical
    again = tmp_path / "again.jsonl"
    write_manifest(again, read_manifest(path))
    assert again.read_bytes() == raw


def test_read_skips_blank_lines_and_preserves_order(tmp_path: Path) -> None:
    entries = _entries()
    path = tmp_path / "manifest.jsonl"
    write_manifest(path, entries)
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n\n" + "\n  \n".join(lines) + "\n\n", encoding="utf-8", newline="\n")
    assert read_manifest(path) == entries
    write_manifest(path, reversed(entries))
    assert read_manifest(path) == list(reversed(entries))


def test_empty_manifest(tmp_path: Path) -> None:
    path = tmp_path / "manifest.jsonl"
    write_manifest(path, [])
    assert path.read_bytes() == b""
    assert read_manifest(path) == []


def test_read_rejects_a_corrupt_line(tmp_path: Path) -> None:
    path = tmp_path / "manifest.jsonl"
    path.write_text("{not json}\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        read_manifest(path)


def test_expected_invoice_round_trip(tmp_path: Path) -> None:
    record = with_number(generate_invoice_records(seed=8, count=1)[0], "FV/8/2026")
    entry = invoice_entry(
        path="x.pdf",
        data=b"pdf",
        record=record,
        form=DocForm.PDF,
        layout="basic",
        split=Split.DEV,
        seed=8,
    )
    assert entry.expected_invoice() == record
    path = tmp_path / "manifest.jsonl"
    write_manifest(path, [entry])
    (back,) = read_manifest(path)
    restored = back.expected_invoice()
    assert isinstance(restored, InvoiceRecord)
    assert restored == record


def test_defective_record_keeps_its_defects_in_the_manifest(tmp_path: Path) -> None:
    record = generate_invoice_records(seed=8, count=1)[0]
    data = record_to_json(record) | {"total_gross": "0.01", "defects": ["totals"]}
    defective = InvoiceRecord.model_validate(data)
    entry = invoice_entry(
        path="bad.pdf",
        data=b"pdf",
        record=defective,
        form=DocForm.PDF,
        layout="basic",
        split=Split.TEST,
        seed=1,
    )
    assert entry.defects == ("totals",)
    path = tmp_path / "manifest.jsonl"
    write_manifest(path, [entry])
    (back,) = read_manifest(path)
    assert back.defects == ("totals",)
    assert back.expected_invoice() == defective


def test_entry_is_hashable_free_of_mutation_through_expected() -> None:
    entry = invoice_entry(
        path="x.pdf",
        data=b"1",
        record=generate_invoice_records(seed=1, count=1)[0],
        form=DocForm.IMAGE,
        layout="basic",
        split=Split.DEV,
        seed=1,
        profile="phone",
        degradation=_DEGRADATION | {"profile": "phone"},
    )
    assert entry.form is DocForm.IMAGE
    assert entry.profile == "phone"
    assert entry.degradation == _DEGRADATION | {"profile": "phone"}
