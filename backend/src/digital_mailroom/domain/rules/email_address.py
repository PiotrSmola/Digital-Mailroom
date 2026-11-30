"""Is a string a usable e-mail address? A practical subset of RFC 5321/5322.

Accepted: `local@domain` with a dot-atom local part (letters, digits and
``!#$%&'*+/=?^_`{|}~-``, dots between atoms, at most 64 characters) and a domain of at
least two DNS labels (letters, digits and inner hyphens, each at most 63 characters, the
last one alphabetic with at least two letters), at most 254 characters in all. Quoted
local parts, IP-literal domains and comments are refused: a customer's address never
needs them, and a reading with them is far more likely an error. Internationalised
(Unicode) domains and local parts are accepted as letters.
"""

import re
from typing import Final

MAX_ADDRESS_LENGTH: Final = 254
MAX_LOCAL_LENGTH: Final = 64
MAX_LABEL_LENGTH: Final = 63

_ATOM: Final = r"[\w!#$%&'*+/=?^`{|}~-]+"
_LOCAL: Final = re.compile(rf"{_ATOM}(\.{_ATOM})*")
_LABEL: Final = re.compile(r"[^\W_](?:(?:[^\W_]|-)*[^\W_])?")
_TOP_LEVEL: Final = re.compile(r"[^\W\d_]{2,}")


def is_valid_email_address(value: str) -> bool:
    """True when `value` (surrounding whitespace ignored) is a usable e-mail address."""
    address = value.strip()
    if not address or len(address) > MAX_ADDRESS_LENGTH or address.count("@") != 1:
        return False
    local, domain = address.split("@")
    if not local or len(local) > MAX_LOCAL_LENGTH or not _LOCAL.fullmatch(local):
        return False
    labels = domain.split(".")
    if len(labels) < 2:
        return False
    if any(len(label) > MAX_LABEL_LENGTH or not _LABEL.fullmatch(label) for label in labels):
        return False
    return _TOP_LEVEL.fullmatch(labels[-1]) is not None
