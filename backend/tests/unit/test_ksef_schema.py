"""Black-box tests of `validate_fa3` on variants of an official MF sample."""

import socket
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, NoReturn

import pytest

from digital_mailroom.extraction.ksef import FA3_NAMESPACE, validate_fa3

OFFICIAL_DIR = Path(__file__).parents[1] / "fixtures/ksef/official"
VALID = (OFFICIAL_DIR / "FA_3_Przyklad_1.xml").read_bytes()


def _replace_once(xml: bytes, old: bytes, new: bytes) -> bytes:
    assert xml.count(old) == 1, old
    return xml.replace(old, new)


def _drop_line_containing(xml: bytes, needle: bytes) -> bytes:
    lines = xml.splitlines(keepends=True)
    kept = [line for line in lines if needle not in line]
    assert len(kept) == len(lines) - 1, needle
    return b"".join(kept)


def _swap_lines(xml: bytes, first: bytes, second: bytes) -> bytes:
    lines = xml.splitlines(keepends=True)
    i = next(n for n, line in enumerate(lines) if first in line)
    j = next(n for n, line in enumerate(lines) if second in line)
    lines[i], lines[j] = lines[j], lines[i]
    return b"".join(lines)


def _wrong_namespace(xml: bytes) -> bytes:
    return _replace_once(xml, FA3_NAMESPACE.encode(), b"http://crd.gov.pl/wzor/2023/06/29/12648/")


def _missing_jst(xml: bytes) -> bytes:
    return _drop_line_containing(xml, b"<JST>")


def _p15_comma(xml: bytes) -> bytes:
    return _replace_once(xml, b"<P_15>2051</P_15>", b"<P_15>2051,00</P_15>")


def _p15_text(xml: bytes) -> bytes:
    return _replace_once(xml, b"<P_15>2051</P_15>", b"<P_15>abc</P_15>")


def _p15_three_places(xml: bytes) -> bytes:
    return _replace_once(xml, b"<P_15>2051</P_15>", b"<P_15>2051.001</P_15>")


def _order_swapped(xml: bytes) -> bytes:
    return _swap_lines(xml, b"<P_1>", b"<P_2>")


def _unknown_element(xml: bytes) -> bytes:
    return _replace_once(xml, b"</Fa>", b"<NieznanyElement>1</NieznanyElement></Fa>")


def _bad_nip(xml: bytes) -> bytes:
    return _replace_once(xml, b"<NIP>9999999999</NIP>", b"<NIP>99999</NIP>")


INVALID_VARIANTS: dict[str, tuple[Callable[[bytes], bytes], str]] = {
    "wrong_namespace": (_wrong_namespace, "No matching global declaration"),
    "missing_jst": (_missing_jst, "JST"),
    "p15_comma": (_p15_comma, "P_15"),
    "p15_text": (_p15_text, "P_15"),
    "p15_three_places": (_p15_three_places, "P_15"),
    "fa_order_swapped": (_order_swapped, "P_"),
    "unknown_element": (_unknown_element, "NieznanyElement"),
    "bad_nip": (_bad_nip, "NIP"),
}


def test_baseline_is_valid() -> None:
    assert validate_fa3(VALID) == []


@pytest.mark.parametrize("name", sorted(INVALID_VARIANTS))
def test_schema_invalid_variant_reports_readable_errors(name: str) -> None:
    mutate, expected = INVALID_VARIANTS[name]
    errors = validate_fa3(mutate(VALID))
    assert errors, name
    for error in errors:
        prefix, _, message = error.partition(": ")
        assert prefix.startswith("line ")
        assert prefix.removeprefix("line ").isdigit()
        assert message
    assert any(expected in error for error in errors), errors
    # Qualified names are shown bare.
    assert not any("{" + FA3_NAMESPACE + "}" in error for error in errors)


def test_error_line_points_at_the_offending_element() -> None:
    xml = _p15_text(VALID)
    expected_line = xml[: xml.index(b"<P_15>")].count(b"\n") + 1
    (error,) = validate_fa3(xml)
    assert error.startswith(f"line {expected_line}: ")


def test_enumeration_violation_is_reported() -> None:
    xml = VALID.replace(b"<P_12>23</P_12>", b"<P_12>99</P_12>", 1)
    assert xml != VALID
    assert any("P_12" in error for error in validate_fa3(xml))


def test_two_independent_problems_give_at_least_two_errors() -> None:
    errors = validate_fa3(_p15_text(_bad_nip(VALID)))
    assert len(errors) >= 2
    assert any("NIP" in e for e in errors)
    assert any("P_15" in e for e in errors)


# ------------------------------------------------------------ malformed input


@pytest.mark.parametrize(
    "xml",
    [
        b"",
        b"   \n",
        b"not xml at all",
        b"<Faktura>",
        b"<a><b></a>",
        b"\x00\x01\x02\xff\xfe",
        b"<?xml version='1.0'?>",
        VALID[: len(VALID) // 2],
        VALID + b"<extra/>",
    ],
)
def test_malformed_input_is_reported_not_raised(xml: bytes) -> None:
    errors = validate_fa3(xml)
    assert errors
    assert all(error.startswith("line ") for error in errors)


def test_non_utf8_bytes_under_utf8_declaration_are_reported() -> None:
    latin2 = VALID.replace(b"Warszawa", "Łódź".encode("iso-8859-2"), 1)
    assert latin2 != VALID
    errors = validate_fa3(latin2)
    assert errors
    assert all(error.startswith("line ") for error in errors)


def test_declared_legacy_encoding_is_honoured() -> None:
    text = VALID.decode("utf-8").replace("Warszawa", "Łódź", 1)
    text = text.replace('encoding="UTF-8"', 'encoding="windows-1250"', 1)
    assert validate_fa3(text.encode("windows-1250")) == []


def test_utf8_bom_is_accepted() -> None:
    assert validate_fa3(b"\xef\xbb\xbf" + VALID) == []


def test_utf16_with_bom_does_not_raise() -> None:
    text = VALID.decode("utf-8").replace('encoding="UTF-8"', 'encoding="UTF-16"', 1)
    assert isinstance(validate_fa3(b"\xff\xfe" + text.encode("utf-16-le")), list)


def test_whitespace_before_the_declaration_is_reported() -> None:
    assert validate_fa3(b"\n" + VALID)


# --------------------------------------------------------------- hostile input

_XXE = b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x SYSTEM "file:///etc/passwd">]><a>&x;</a>'


def _refuse(*_: Any, **__: Any) -> NoReturn:
    raise AssertionError("network access attempted")


def test_external_entity_is_refused() -> None:
    errors = validate_fa3(_XXE)
    assert errors
    assert any("DOCTYPE" in e for e in errors)


def test_xxe_inside_an_otherwise_valid_invoice_does_not_leak_file_content() -> None:
    doctype = b'<!DOCTYPE Faktura [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>\n'
    xml = VALID.replace(b"<Faktura", doctype + b"<Faktura", 1)
    xml = xml.replace(b"<SystemInfo>SamploFaktur", b"<SystemInfo>&xxe;", 1)
    errors = validate_fa3(xml)
    assert errors
    assert not any("root:" in e for e in errors)


def test_internal_entity_expansion_is_refused() -> None:
    bomb = (
        b'<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaaaaaaaa">'
        b'<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
        b'<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]><l>&c;</l>'
    )
    assert validate_fa3(bomb)


def test_remote_dtd_is_refused_without_a_network_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket.socket, "connect", _refuse)
    monkeypatch.setattr(socket, "getaddrinfo", _refuse)
    xml = VALID.replace(
        b"<Faktura", b'<!DOCTYPE Faktura SYSTEM "http://example.invalid/x.dtd">\n<Faktura', 1
    )
    assert validate_fa3(xml)


def test_remote_xsi_schema_location_is_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket.socket, "connect", _refuse)
    monkeypatch.setattr(socket, "getaddrinfo", _refuse)
    ns = FA3_NAMESPACE.encode()
    xml = VALID.replace(
        b'xmlns="' + ns + b'"',
        b'xmlns="' + ns + b'" xsi:schemaLocation="' + ns + b' http://example.invalid/s.xsd"',
        1,
    )
    assert validate_fa3(xml) == []


def test_validation_opens_no_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts: list[object] = []

    def record(*args: Any, **_: Any) -> NoReturn:
        attempts.append(args)
        raise OSError("network disabled in test")

    monkeypatch.setattr(socket.socket, "connect", record)
    monkeypatch.setattr(socket.socket, "connect_ex", record)
    monkeypatch.setattr(socket, "getaddrinfo", record)
    monkeypatch.setattr(socket, "create_connection", record)
    for path in sorted(OFFICIAL_DIR.glob("*.xml")):
        assert validate_fa3(path.read_bytes()) == []
    assert validate_fa3(_p15_text(VALID))
    assert attempts == []


# ------------------------------------------------------------- state / threads


def test_errors_do_not_leak_between_calls() -> None:
    first = validate_fa3(_p15_text(VALID))
    assert first
    assert validate_fa3(VALID) == []
    second = validate_fa3(_bad_nip(VALID))
    assert second
    assert not any("P_15" in e for e in second)
    assert validate_fa3(_p15_text(VALID)) == first


def test_malformed_errors_do_not_leak_between_calls() -> None:
    first = validate_fa3(b"<a><b></a>")
    other = validate_fa3(b"<x>")
    assert first != other
    assert not any("mismatch" in e for e in other)
    assert validate_fa3(VALID) == []


def test_repeated_identical_calls_are_stable() -> None:
    bad = _missing_jst(VALID)
    expected = validate_fa3(bad)
    assert expected
    assert all(validate_fa3(bad) == expected for _ in range(20))


def test_concurrent_validation_gives_unmixed_results() -> None:
    docs = {
        "valid": VALID,
        "p15": _p15_text(VALID),
        "jst": _missing_jst(VALID),
        "nip": _bad_nip(VALID),
        "broken": b"<a><b></a>",
    }
    expected = {name: validate_fa3(xml) for name, xml in docs.items()}
    assert expected["valid"] == []
    assert all(expected[name] for name in docs if name != "valid")
    start = threading.Barrier(8)
    names = sorted(docs)

    def worker(offset: int) -> list[tuple[str, list[str]]]:
        start.wait()
        return [
            (names[(n + offset) % len(names)], validate_fa3(docs[names[(n + offset) % len(names)]]))
            for n in range(60)
        ]

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = [item for batch in pool.map(worker, range(8)) for item in batch]
    assert len(results) == 8 * 60
    assert [name for name, errors in results if errors != expected[name]] == []
