"""Polish tax identification number (NIP): normalisation, validation, generation.

A NIP has 10 digits. Digits 1-9 are weighted with 6, 5, 7, 2, 3, 4, 5, 6, 7; the sum
modulo 11 is the 10th (control) digit. A sum giving 10 is never issued, so no NIP with
that prefix exists. On top of the checksum a valid NIP must match the FA(3) schema type
`etd:TNrNIP` (`[1-9]((\\d[1-9])|([1-9]\\d))\\d{7}`): the first digit is not 0 and digits
2-3 are not both 0. Real NIPs always satisfy that pattern.
"""

import random
import re
from typing import Final

NIP_LENGTH: Final = 10
NIP_WEIGHTS: Final = (6, 5, 7, 2, 3, 4, 5, 6, 7)

# `etd:TNrNIP` from ElementarneTypyDanych_v10-0E.xsd (FA(3)).
_NIP_PATTERN: Final = re.compile(r"[1-9]((\d[1-9])|([1-9]\d))\d{7}")
# Separators people write between digit groups: whitespace (incl. no-break space), the
# ASCII hyphen, the Unicode dashes U+2010..U+2015 and dots.
_DASHES: Final = "".join(chr(code) for code in range(0x2010, 0x2016))
_SEPARATORS: Final = re.compile(rf"[\s\-{_DASHES}.]")
_COUNTRY_PREFIX: Final = "PL"


def normalize_nip(value: str) -> str:
    """Strip separators (spaces, dashes, dots) and an optional `PL` prefix.

    `"PL 583-274-10-92"` -> `"5832741092"`. The result is not validated: pass it to
    `is_valid_nip` to check it.
    """
    compact = _SEPARATORS.sub("", value)
    if compact[:2].upper() == _COUNTRY_PREFIX:
        compact = compact[2:]
    return compact


def nip_control_digit(first_nine: str) -> int | None:
    """Control digit for the first nine digits, or None when the checksum would be 10."""
    if len(first_nine) != NIP_LENGTH - 1 or not first_nine.isascii() or not first_nine.isdigit():
        raise ValueError(f"expected 9 digits, got {first_nine!r}")
    total = sum(weight * int(digit) for weight, digit in zip(NIP_WEIGHTS, first_nine, strict=True))
    control = total % 11
    return None if control == 10 else control


def is_valid_nip(value: str) -> bool:
    """True when `value` (after `normalize_nip`) is a well-formed NIP with a valid checksum."""
    nip = normalize_nip(value)
    if not nip.isascii() or not _NIP_PATTERN.fullmatch(nip):
        return False
    return nip_control_digit(nip[:9]) == int(nip[9])


def generate_nip(rng: random.Random) -> str:
    """A random valid NIP, fully determined by the state of `rng`."""
    while True:
        first = str(rng.randint(1, 9))
        middle = f"{rng.randint(0, 99):02d}"
        if middle == "00":
            continue
        rest = "".join(str(rng.randint(0, 9)) for _ in range(6))
        first_nine = first + middle + rest
        control = nip_control_digit(first_nine)
        if control is not None:
            return f"{first_nine}{control}"


def format_nip(nip: str, separator: str = "-") -> str:
    """Group a 10-digit NIP the usual way, 3-3-2-2: `"583-274-10-92"`."""
    if len(nip) != NIP_LENGTH or not nip.isascii() or not nip.isdigit():
        raise ValueError(f"expected 10 digits, got {nip!r}")
    return separator.join((nip[:3], nip[3:6], nip[6:8], nip[8:]))
