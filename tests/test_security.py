import base64
import json
import time

import pytest
from jose import jwt

from app.core.config import settings
from app.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)


# --- password hashing ---------------------------------------------------

def test_hash_is_not_the_plain_password():
    assert hash_password("secret123") != "secret123"


def test_correct_password_verifies():
    hashed = hash_password("secret123")
    assert verify_password("secret123", hashed) is True


def test_wrong_password_fails():
    hashed = hash_password("secret123")
    assert verify_password("wrong", hashed) is False


def test_hashing_is_salted():
    first = hash_password("secret123")
    second = hash_password("secret123")

    assert first != second
    assert verify_password("secret123", first)
    assert verify_password("secret123", second)


# --- access tokens ------------------------------------------------------

def test_token_round_trip_preserves_subject():
    token = create_access_token({"sub": "abc"})
    payload = decode_access_token(token)

    assert payload is not None
    assert payload["sub"] == "abc"


def test_token_has_an_expiry_in_the_future():
    token = create_access_token({"sub": "abc"})
    payload = decode_access_token(token)

    assert "exp" in payload
    assert payload["exp"] > time.time()


def test_expired_token_is_rejected(monkeypatch):
    monkeypatch.setattr(settings, "ACCESS_TOKEN_EXPIRE_MINUTES", -1)
    token = create_access_token({"sub": "abc"})

    assert decode_access_token(token) is None


def test_token_signed_with_wrong_secret_is_rejected():
    claims = {"sub": "abc", "exp": int(time.time()) + 3600}
    genuine = jwt.encode(claims, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    forged = jwt.encode(claims, "some-other-secret", algorithm=settings.ALGORITHM)

    assert decode_access_token(genuine) is not None   # control: same claims, real key
    assert decode_access_token(forged) is None


def _tamper(token: str) -> str:
    """Change a character in the MIDDLE of the signature. The last base64
    character only partly carries signature bits, so changing it can leave
    the signature identical and the token still valid."""
    header, payload, signature = token.split(".")
    mid = len(signature) // 2
    replacement = "A" if signature[mid] != "A" else "B"
    tampered = signature[:mid] + replacement + signature[mid + 1:]
    return ".".join([header, payload, tampered])


@pytest.mark.parametrize("make_bad_token", [
    lambda: "not.a.token",
    lambda: "",
    lambda: _tamper(create_access_token({"sub": "abc"})),
], ids=["garbage", "empty-string", "tampered-signature"])
def test_bad_tokens_are_rejected(make_bad_token):
    assert decode_access_token(make_bad_token()) is None


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def test_unsigned_token_with_alg_none_is_rejected():
    # Classic attack: claim "no signature needed". Safe because decode() takes the
    # allowed algorithm from our settings, never from the token's own header.
    token = (
        _b64({"alg": "none", "typ": "JWT"}) + "."
        + _b64({"sub": "abc", "exp": int(time.time()) + 3600}) + "."
    )

    assert decode_access_token(token) is None