import hashlib
import hmac
import pickle

import pytest
from pydantic import SecretStr

from image_inspector.security.pseudonym import DOMAIN_PREFIX, Pseudonymizer

KEY = b"k" * 16 + b"0123456789abcdef"  # 32 bytes, fake test key
OTHER_KEY = b"z" * 16 + b"fedcba9876543210"

# Known-answer vector, fixed so the v1 derivation can never change silently
# (a change would orphan every stored pseudonymous row).
KAT_KEY = b"image-inspector-known-answer-key-v1!!"
KAT_USER_ID = 123456789
# Computed once with Python's hmac module (HMAC-SHA256 over the v1 domain-separated input).
KAT_EXPECTED = "8ea5d7d0456e1b5a6b2e5b1c8c8be2f04bee6b613b39e3e9c5ac764ab5a2658a"


def test_same_input_and_key_is_deterministic() -> None:
    p = Pseudonymizer(KEY)
    assert p.user_key(42) == p.user_key(42)
    assert Pseudonymizer(KEY).user_key(42) == p.user_key(42)


def test_output_format_is_64_lowercase_hex() -> None:
    out = Pseudonymizer(KEY).user_key(42)
    assert len(out) == 64
    assert all(c in "0123456789abcdef" for c in out)


def test_different_ids_give_different_keys() -> None:
    p = Pseudonymizer(KEY)
    ids = [1, 2, 3, 42, 99, 100, 123456789, 987654321, 2**31 - 1, 2**52]
    keys = {p.user_key(i) for i in ids}
    assert len(keys) == len(ids)


def test_different_keys_give_different_results() -> None:
    assert Pseudonymizer(KEY).user_key(42) != Pseudonymizer(OTHER_KEY).user_key(42)


def test_matches_hmac_sha256_with_domain_separation() -> None:
    expected = hmac.new(KEY, DOMAIN_PREFIX + b"42", hashlib.sha256).hexdigest()
    assert Pseudonymizer(KEY).user_key(42) == expected


def test_known_answer_vector_is_stable() -> None:
    assert Pseudonymizer(KAT_KEY).user_key(KAT_USER_ID) == KAT_EXPECTED


def test_raw_long_ids_are_not_substrings() -> None:
    # Short IDs (1-2 digits) can appear in any hex string by chance; long IDs must not.
    p = Pseudonymizer(KEY)
    for user_id in (123456789, 987654321, 5512345678):
        assert str(user_id) not in p.user_key(user_id)


def test_accepts_secretstr() -> None:
    secret = SecretStr(KEY.decode())
    assert Pseudonymizer(secret).user_key(7) == Pseudonymizer(KEY).user_key(7)


def test_rejects_short_key() -> None:
    with pytest.raises(ValueError, match="at least 32 bytes"):
        Pseudonymizer(b"short")


def test_rejects_wrong_key_type() -> None:
    with pytest.raises(TypeError):
        Pseudonymizer("plain-string-key-that-is-long-enough-123")  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [0, -1, -123456789])
def test_rejects_non_positive_ids(bad: int) -> None:
    with pytest.raises(ValueError, match="positive"):
        Pseudonymizer(KEY).user_key(bad)


@pytest.mark.parametrize("bad", [True, False, "42", 42.0, None, b"42"])
def test_rejects_non_int_ids(bad: object) -> None:
    with pytest.raises(TypeError):
        Pseudonymizer(KEY).user_key(bad)  # type: ignore[arg-type]


def test_repr_and_str_do_not_expose_key() -> None:
    p = Pseudonymizer(KEY)
    for text in (repr(p), str(p)):
        assert KEY.decode() not in text
        assert "**********" in text


def test_cannot_be_pickled() -> None:
    with pytest.raises(TypeError):
        pickle.dumps(Pseudonymizer(KEY))


def test_error_messages_do_not_contain_raw_id() -> None:
    with pytest.raises(ValueError, match="positive") as info:
        Pseudonymizer(KEY).user_key(-987654321)
    assert "987654321" not in str(info.value)
