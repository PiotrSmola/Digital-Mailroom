from pwdlib import PasswordHash


def test_recommended_hasher_produces_argon2id_hash() -> None:
    hasher = PasswordHash.recommended()

    hashed = hasher.hash("correct horse battery staple")

    assert hashed.startswith("$argon2id$")
    assert "correct horse" not in hashed


def test_hash_verifies_right_password_and_rejects_wrong_one() -> None:
    hasher = PasswordHash.recommended()
    hashed = hasher.hash("right-password-123")

    assert hasher.verify("right-password-123", hashed)
    assert not hasher.verify("wrong-password-123", hashed)


def test_hashes_are_salted() -> None:
    hasher = PasswordHash.recommended()

    assert hasher.hash("same-password-1") != hasher.hash("same-password-1")
