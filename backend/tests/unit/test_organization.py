from digital_mailroom.domain.organization import (
    ORGANIZATION_EMAIL_DOMAIN,
    ORGANIZATION_NAME,
    ORGANIZATION_NIP,
)

# Official NIP checksum weights (positions 1-9); the 10th digit is the control digit.
NIP_WEIGHTS = (6, 5, 7, 2, 3, 4, 5, 6, 7)


def nip_checksum_is_valid(nip: str) -> bool:
    """Independent implementation of the Polish NIP control-digit rule."""
    if len(nip) != 10 or not nip.isdigit():
        return False
    digits = [int(char) for char in nip]
    total = sum(weight * digit for weight, digit in zip(NIP_WEIGHTS, digits[:9], strict=True))
    control = total % 11
    return control != 10 and control == digits[9]


def test_checksum_helper_accepts_known_valid_and_rejects_invalid_nips() -> None:
    # Guards the helper itself: 5252248481 is a well-known valid NIP.
    assert nip_checksum_is_valid("5252248481")
    assert not nip_checksum_is_valid("5252248482")
    assert not nip_checksum_is_valid("525224848")
    assert not nip_checksum_is_valid("52522484AB")


def test_organization_nip_passes_the_polish_checksum() -> None:
    assert nip_checksum_is_valid(ORGANIZATION_NIP)


def test_organization_nip_has_ten_digits_and_is_not_a_trivial_value() -> None:
    assert len(ORGANIZATION_NIP) == 10
    assert ORGANIZATION_NIP.isdigit()
    assert len(set(ORGANIZATION_NIP)) > 1


def test_organization_constants_are_consistent() -> None:
    assert ORGANIZATION_NAME == "Centrum Szkoleń Zawodowych Wektra"
    assert ORGANIZATION_EMAIL_DOMAIN.endswith(".example")
