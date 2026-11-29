"""TOTP (RFC 6238) and the box that encrypts the stored key."""

import base64

import pytest

from app.core import totp
from app.core.secretbox import SecretBoxError, open_secret, seal

RFC_KEY = base64.b32encode(b"12345678901234567890").decode()


@pytest.mark.parametrize("at,code", [  # RFC 6238 appendix B, SHA-1, last six digits
    (59, "287082"), (1111111109, "081804"), (1111111111, "050471"),
    (1234567890, "005924"), (2000000000, "279037"), (20000000000, "353130"),
])
def test_rfc_vectors(at, code):
    assert totp.code_at(RFC_KEY, totp.counter_at(at)) == code


def test_matching_allows_one_step_of_clock_drift_only():
    now = 1_700_000_000.0
    step = totp.counter_at(now)
    for drift in (-1, 0, 1):
        assert totp.matching_counter(RFC_KEY, totp.code_at(RFC_KEY, step + drift), now) == step + drift
    assert totp.matching_counter(RFC_KEY, totp.code_at(RFC_KEY, step + 2), now) is None
    for junk in ("", "12345", "abcdef", "1234567", "١٢٣٤٥٦"):
        assert totp.matching_counter(RFC_KEY, junk, now) is None


def test_new_keys_are_random_160_bit():
    a, b = totp.new_secret(), totp.new_secret()
    assert a != b and len(base64.b32decode(a)) == 20


def test_uri_escapes_the_account_name():
    uri = totp.provisioning_uri(RFC_KEY, "a+b@example.com")
    assert uri == f"otpauth://totp/KT5:a%2Bb%40example.com?secret={RFC_KEY}&issuer=KT5&digits=6&period=30"


def test_sealed_text_opens_only_with_the_same_key():
    sealed = seal("SECRET", "k" * 40)
    assert "SECRET" not in sealed and open_secret(sealed, "k" * 40) == "SECRET" and len(seal(RFC_KEY, "k" * 40)) <= 255
    with pytest.raises(SecretBoxError):
        open_secret(sealed, "z" * 40)
