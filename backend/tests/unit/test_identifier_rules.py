# ruff: noqa: RUF001
"""NIP and NRB rules, checked against independently written oracles."""

import random

import pytest

from digital_mailroom.domain.rules.bank_account import (
    format_nrb,
    generate_nrb,
    is_valid_nrb,
    normalize_nrb,
    nrb_check_digits,
)
from digital_mailroom.domain.rules.nip import (
    format_nip,
    generate_nip,
    is_valid_nip,
    nip_control_digit,
    normalize_nip,
)

_WEIGHTS = [6, 5, 7, 2, 3, 4, 5, 6, 7]


def _oracle_nip_sum(first_nine: str) -> int:
    return sum(w * int(d) for w, d in zip(_WEIGHTS, first_nine, strict=True)) % 11


def _oracle_iban_ok(nrb: str) -> bool:
    """ISO 13616 on 'PL' + nrb, letters mapped with base 36 (P=25, L=21)."""
    iban = "PL" + nrb
    rearranged = iban[4:] + iban[:4]
    return int("".join(str(int(ch, 36)) for ch in rearranged)) % 97 == 1


def _oracle_check_digits(bban: str) -> str:
    for candidate in range(2, 99):  # ISO 7064 check digits are 02..98
        nrb = f"{candidate:02d}{bban}"
        if _oracle_iban_ok(nrb):
            return f"{candidate:02d}"
    raise AssertionError("no check digits")


# ------------------------------------------------------------------------------ NIP


@pytest.mark.parametrize("nip", ["5252248481", "5832741092", "1234563218", "7740001454"])
def test_known_valid_nips(nip: str) -> None:
    assert _oracle_nip_sum(nip[:9]) == int(nip[9])  # the oracle agrees these are valid
    assert is_valid_nip(nip)


@pytest.mark.parametrize(
    "written",
    [
        "525-224-84-81",
        "525 224 84 81",
        "525-22-48-481",
        "PL5252248481",
        "pl5252248481",
        "PL 525-224-84-81",
        "PL525 224 84 81",
        "  5252248481  ",
        "525–224–84–81",  # en dash
        "525‐224‐84‐81",  # Unicode hyphen
        "525.224.84.81",
        "525 224 84 81",  # no-break space
    ],
)
def test_nip_written_forms_normalise_and_validate(written: str) -> None:
    assert normalize_nip(written) == "5252248481"
    assert is_valid_nip(written)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "5252248480",  # wrong control digit
        "5252248482",
        "525224848",  # too short
        "52522484811",  # too long
        "525224848a",
        "PL",
        "DE5252248481",
        "0252248481",  # leading zero is not a TNrNIP
        "١٢٣٤٥٦٧٨٩٠",  # Arabic-Indic digits are not ASCII digits
    ],
)
def test_invalid_nips(value: str) -> None:
    assert not is_valid_nip(value)


def test_every_wrong_control_digit_is_rejected() -> None:
    for wrong in range(10):
        candidate = "525224848" + str(wrong)
        assert is_valid_nip(candidate) == (wrong == 1)


def test_nip_with_control_digit_ten_is_never_valid() -> None:
    # Find a first-nine prefix whose checksum is 10 (independent search).
    prefix = next(
        f"{n:09d}" for n in range(100_000_000, 200_000_000) if _oracle_nip_sum(f"{n:09d}") == 10
    )
    assert nip_control_digit(prefix) is None
    for digit in range(10):
        assert not is_valid_nip(prefix + str(digit))


def test_nip_control_digit_matches_oracle() -> None:
    rng = random.Random(5)
    for _ in range(500):
        nine = str(rng.randint(1, 9)) + "".join(str(rng.randint(0, 9)) for _ in range(8))
        expected = _oracle_nip_sum(nine)
        assert nip_control_digit(nine) == (None if expected == 10 else expected)


@pytest.mark.parametrize("bad", ["12345678", "1234567890", "12345678a", ""])
def test_nip_control_digit_rejects_non_nine_digits(bad: str) -> None:
    with pytest.raises(ValueError, match="9 digits"):
        nip_control_digit(bad)


def test_generated_nips_are_valid_over_many_seeds() -> None:
    for seed in range(3000):
        nip = generate_nip(random.Random(seed))
        assert len(nip) == 10
        assert nip.isascii()
        assert nip.isdigit()
        assert nip[0] != "0"
        assert nip[1:3] != "00"
        assert _oracle_nip_sum(nip[:9]) == int(nip[9])
        assert is_valid_nip(nip)


def test_generated_nips_vary_and_are_reproducible() -> None:
    nips = {generate_nip(random.Random(seed)) for seed in range(200)}
    assert len(nips) > 150
    assert generate_nip(random.Random(11)) == generate_nip(random.Random(11))


def test_format_nip() -> None:
    assert format_nip("5832741092") == "583-274-10-92"
    assert format_nip("5832741092", " ") == "583 274 10 92"
    assert normalize_nip(format_nip("5832741092")) == "5832741092"
    for bad in ("583274109", "58327410921", "583274109a", ""):
        with pytest.raises(ValueError, match="10 digits"):
            format_nip(bad)


# ------------------------------------------------------------------------------ NRB

_REAL_FORMAT = [
    "61109010140000071219812874",  # the widely quoted PL61 1090 1014 ... example
    "27114020040000300201355387",  # PL27 1140 2004 ... example
]


@pytest.mark.parametrize("nrb", _REAL_FORMAT)
def test_known_valid_nrbs(nrb: str) -> None:
    assert _oracle_iban_ok(nrb)
    assert is_valid_nrb(nrb)
    assert is_valid_nrb("PL" + nrb)
    assert is_valid_nrb(format_nrb(nrb))
    assert is_valid_nrb("PL" + format_nrb(nrb))
    assert is_valid_nrb(format_nrb(nrb, "-"))


def test_nrb_validity_matches_oracle_on_mutations() -> None:
    base = _REAL_FORMAT[0]
    for position in range(26):
        for digit in "0123456789":
            candidate = base[:position] + digit + base[position + 1 :]
            assert is_valid_nrb(candidate) == _oracle_iban_ok(candidate)
            if digit != base[position]:
                # a single-digit error is always caught by mod 97
                assert not is_valid_nrb(candidate)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "6110901014000007121981287",
        "611090101400000712198128744",
        "6110901014000007121981287x",
        "DE61109010140000071219812874",
        "XX",
    ],
)
def test_invalid_nrb_shapes(value: str) -> None:
    assert not is_valid_nrb(value)


def test_normalize_nrb() -> None:
    assert normalize_nrb("PL61 1090 1014 0000 0712 1981 2874") == _REAL_FORMAT[0]
    assert normalize_nrb("pl61-1090-1014-0000-0712-1981-2874") == _REAL_FORMAT[0]
    assert normalize_nrb(_REAL_FORMAT[0]) == _REAL_FORMAT[0]
    assert normalize_nrb("61 1090 1014") == "6110901014"


def test_nrb_check_digits_match_oracle() -> None:
    rng = random.Random(3)
    for _ in range(300):
        bban = "".join(str(rng.randint(0, 9)) for _ in range(24))
        assert nrb_check_digits(bban) == _oracle_check_digits(bban)
    assert nrb_check_digits(_REAL_FORMAT[0][2:]) == "61"
    for bad in ("1" * 23, "1" * 25, "1" * 23 + "x"):
        with pytest.raises(ValueError, match="24 digits"):
            nrb_check_digits(bad)


def test_generated_nrbs_are_valid_over_many_seeds() -> None:
    for seed in range(2000):
        nrb = generate_nrb(random.Random(seed))
        assert len(nrb) == 26
        assert nrb.isascii()
        assert nrb.isdigit()
        assert _oracle_iban_ok(nrb)
        assert is_valid_nrb(nrb)
    assert generate_nrb(random.Random(9)) == generate_nrb(random.Random(9))
    assert len({generate_nrb(random.Random(s)) for s in range(100)}) == 100


def test_format_nrb() -> None:
    assert format_nrb(_REAL_FORMAT[0]) == "61 1090 1014 0000 0712 1981 2874"
    assert format_nrb(_REAL_FORMAT[0], "") == _REAL_FORMAT[0]
    for bad in ("1" * 25, "1" * 27, "1" * 25 + "x", ""):
        with pytest.raises(ValueError, match="26 digits"):
            format_nrb(bad)
