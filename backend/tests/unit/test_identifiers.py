import random

from digital_mailroom.domain.rules.bank_account import format_nrb, generate_nrb, is_valid_nrb
from digital_mailroom.domain.rules.nip import format_nip, generate_nip, is_valid_nip, normalize_nip


def test_nip_validation_accepts_known_values_and_written_forms() -> None:
    assert is_valid_nip("5252248481")
    assert is_valid_nip("PL 525-224-84-81")
    assert normalize_nip("pl525 224 84 81") == "5252248481"
    assert not is_valid_nip("5252248482")
    assert not is_valid_nip("0252248481")


def test_generated_nips_and_nrbs_are_valid_and_reproducible() -> None:
    nips = [generate_nip(random.Random(seed)) for seed in range(200)]
    nrbs = [generate_nrb(random.Random(seed)) for seed in range(200)]
    assert all(is_valid_nip(nip) for nip in nips)
    assert all(is_valid_nrb(nrb) for nrb in nrbs)
    assert generate_nip(random.Random(7)) == generate_nip(random.Random(7))
    assert format_nip(nips[0]).count("-") == 3


def test_nrb_validation_follows_iban_mod97() -> None:
    nrb = generate_nrb(random.Random(1))
    assert is_valid_nrb("PL" + format_nrb(nrb))
    broken = nrb[:-1] + str((int(nrb[-1]) + 1) % 10)
    assert not is_valid_nrb(broken)
