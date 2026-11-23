"""Polish bank account number (NRB): normalisation, validation, generation.

An NRB has 26 digits: 2 check digits followed by the 24-digit BBAN (8-digit bank sorting
code + 16-digit account number). It is the Polish IBAN without the `PL` country code, so
the check digits follow the IBAN mod-97 rule (ISO 13616): move `PL` and the check digits
to the end, replace the letters with numbers (P = 25, L = 21) and the remainder modulo 97
must be 1. FA(3) (`NrRB`) carries the 26 digits without `PL` and without spaces.
"""

import random
import re
from typing import Final

NRB_LENGTH: Final = 26
_BBAN_LENGTH: Final = NRB_LENGTH - 2
# "PL" as IBAN digits: P = 25, L = 21.
_PL_DIGITS: Final = "2521"
# Whitespace (incl. no-break space), the ASCII hyphen and the Unicode dashes U+2010..U+2015.
_DASHES: Final = "".join(chr(code) for code in range(0x2010, 0x2016))
_SEPARATORS: Final = re.compile(rf"[\s\-{_DASHES}]")
_COUNTRY_PREFIX: Final = "PL"


def normalize_nrb(value: str) -> str:
    """Strip spaces and dashes and an optional `PL` prefix (IBAN form).

    `"PL61 1090 1014 0000 0712 1981 2874"` -> `"61109010140000071219812874"`. The result is
    not validated: pass it to `is_valid_nrb` to check it.
    """
    compact = _SEPARATORS.sub("", value)
    if compact[:2].upper() == _COUNTRY_PREFIX:
        compact = compact[2:]
    return compact


def _mod97(digits: str) -> int:
    return int(digits) % 97


def nrb_check_digits(bban: str) -> str:
    """The two IBAN check digits for a 24-digit BBAN."""
    if len(bban) != _BBAN_LENGTH or not bban.isascii() or not bban.isdigit():
        raise ValueError(f"expected 24 digits, got {bban!r}")
    return f"{98 - _mod97(bban + _PL_DIGITS + '00'):02d}"


def is_valid_nrb(value: str) -> bool:
    """True when `value` (after `normalize_nrb`) is 26 digits passing the mod-97 check."""
    nrb = normalize_nrb(value)
    if len(nrb) != NRB_LENGTH or not nrb.isascii() or not nrb.isdigit():
        return False
    return _mod97(nrb[2:] + _PL_DIGITS + nrb[:2]) == 1


def generate_nrb(rng: random.Random) -> str:
    """A random valid NRB (26 digits, no spaces), fully determined by the state of `rng`."""
    bban = "".join(str(rng.randint(0, 9)) for _ in range(_BBAN_LENGTH))
    return nrb_check_digits(bban) + bban


def format_nrb(nrb: str, separator: str = " ") -> str:
    """Group an NRB the usual way, 2 + 6 x 4: `"61 1090 1014 0000 0712 1981 2874"`."""
    if len(nrb) != NRB_LENGTH or not nrb.isascii() or not nrb.isdigit():
        raise ValueError(f"expected 26 digits, got {nrb!r}")
    groups = [nrb[:2]] + [nrb[i : i + 4] for i in range(2, NRB_LENGTH, 4)]
    return separator.join(groups)
