"""Unit tests of the BYOK envelope (plan §2, research Q5).

Everything is offline: the master key comes from a fake ``EP_BYOK_SECRET`` (or
the ``SECRET_KEY`` fallback), the ciphertext never leaves the test and the file
asserts the three properties the API relies on — roundtrip, authentication of
the ciphertext (tamper) and binding to the provider (AAD).
"""

from __future__ import annotations

import base64
import json
import re

import pytest

from app.ext.core.settings import get_settings
from app.ext.providers import crypto

#: Fake secrets: the suite never carries a real provider key.
MASTER_SECRET = "ep-byok-test-master-key-0123456789"  # noqa: S105 - fake test key
FALLBACK_SECRET_KEY = "x" * 48  # noqa: S105 - fake test key
PROVIDER_SECRET = "sk-test-0123456789abcdef"  # noqa: S105 - fake test key
OTHER_PROVIDER_SECRET = "sk-or-v1-test-0123456789abcdef"


@pytest.fixture
def byok_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A configured master key (``EP_BYOK_SECRET``), cache cleared around the test."""
    monkeypatch.setenv("EP_BYOK_SECRET", MASTER_SECRET)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64url(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


# --------------------------------------------------------------------------- #
# Roundtrip and token shape
# --------------------------------------------------------------------------- #
def test_roundtrip_returns_the_secret_and_the_token_never_contains_it(byok_env: None) -> None:
    token = crypto.encrypt_secret("openai", PROVIDER_SECRET)

    assert token.startswith(f"{crypto.ENVELOPE_VERSION}.")
    assert PROVIDER_SECRET not in token
    assert crypto.decrypt_secret("openai", token) == PROVIDER_SECRET


def test_every_encryption_uses_a_fresh_nonce(byok_env: None) -> None:
    first = crypto.encrypt_secret("openai", PROVIDER_SECRET)
    second = crypto.encrypt_secret("openai", PROVIDER_SECRET)

    assert first != second, "a fixed nonce would repeat the keystream"
    assert crypto.decrypt_secret("openai", first) == PROVIDER_SECRET
    assert crypto.decrypt_secret("openai", second) == PROVIDER_SECRET


def test_token_is_base64url_of_nonce_plus_ciphertext(byok_env: None) -> None:
    token = crypto.encrypt_secret("openai", PROVIDER_SECRET)
    version, _, payload = token.partition(".")
    raw = _unb64url(payload)

    assert version == "v1"
    assert len(raw) == crypto.NONCE_BYTES + len(PROVIDER_SECRET) + crypto.TAG_BYTES
    assert re.fullmatch(r"[A-Za-z0-9_-]+", payload), "URL-safe base64 without padding"


# --------------------------------------------------------------------------- #
# Authenticated encryption: tamper and AAD mismatches are rejected
# --------------------------------------------------------------------------- #
def test_a_tampered_ciphertext_is_rejected(byok_env: None) -> None:
    version, _, payload = crypto.encrypt_secret("openai", PROVIDER_SECRET).partition(".")
    raw = bytearray(_unb64url(payload))
    raw[-1] ^= 0x01
    tampered = f"{version}.{_b64url(bytes(raw))}"

    with pytest.raises(crypto.CredentialDecodeError):
        crypto.decrypt_secret("openai", tampered)


def test_a_tampered_nonce_is_rejected(byok_env: None) -> None:
    version, _, payload = crypto.encrypt_secret("openai", PROVIDER_SECRET).partition(".")
    raw = bytearray(_unb64url(payload))
    raw[0] ^= 0x01
    tampered = f"{version}.{_b64url(bytes(raw))}"

    with pytest.raises(crypto.CredentialDecodeError):
        crypto.decrypt_secret("openai", tampered)


def test_a_token_of_another_provider_does_not_decrypt(byok_env: None) -> None:
    """The provider is the AAD: a row cannot be moved to another provider id."""
    token = crypto.encrypt_secret("openai", PROVIDER_SECRET)

    with pytest.raises(crypto.CredentialDecodeError):
        crypto.decrypt_secret("openrouter", token)


def test_a_token_of_another_master_key_does_not_decrypt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EP_BYOK_SECRET", "A" * 40)
    get_settings.cache_clear()
    token = crypto.encrypt_secret("openai", PROVIDER_SECRET)

    monkeypatch.setenv("EP_BYOK_SECRET", "B" * 40)
    get_settings.cache_clear()
    try:
        with pytest.raises(crypto.CredentialDecodeError):
            crypto.decrypt_secret("openai", token)
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize(
    "token",
    [
        "",
        "not-a-token",
        "v1.",
        "v1.!!!not-base64!!!",
        "v2.AAAA",
        "v1.AAAA",  # shorter than nonce + tag
    ],
)
def test_malformed_tokens_are_rejected(byok_env: None, token: str) -> None:
    with pytest.raises(crypto.CredentialDecodeError):
        crypto.decrypt_secret("openai", token)


def test_unknown_provider_and_empty_secret_are_rejected(byok_env: None) -> None:
    with pytest.raises(Exception, match="unknown provider"):
        crypto.encrypt_secret("anthropic", PROVIDER_SECRET)
    with pytest.raises(ValueError, match="non-empty"):
        crypto.encrypt_secret("openai", "")
    with pytest.raises(Exception, match="unknown provider"):
        crypto.decrypt_secret("anthropic", "v1.AAAA")


# --------------------------------------------------------------------------- #
# Master key configuration
# --------------------------------------------------------------------------- #
def test_missing_master_key_is_a_configuration_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EP_BYOK_SECRET", "C" * 40)
    get_settings.cache_clear()
    token = crypto.encrypt_secret("openai", PROVIDER_SECRET)

    monkeypatch.delenv("EP_BYOK_SECRET", raising=False)
    monkeypatch.delenv("SECRET_KEY", raising=False)
    get_settings.cache_clear()
    try:
        with pytest.raises(crypto.CredentialConfigError, match="master key"):
            crypto.encrypt_secret("openai", PROVIDER_SECRET)
        with pytest.raises(crypto.CredentialConfigError):
            crypto.decrypt_secret("openai", token)
    finally:
        get_settings.cache_clear()


def test_short_ep_byok_secret_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EP_BYOK_SECRET", "too-short")
    get_settings.cache_clear()
    try:
        with pytest.raises(crypto.CredentialConfigError, match="too short"):
            crypto.encrypt_secret("openai", PROVIDER_SECRET)
    finally:
        get_settings.cache_clear()


def test_secret_key_fallback_derives_a_stable_32_byte_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("EP_BYOK_SECRET", raising=False)
    monkeypatch.setenv("SECRET_KEY", FALLBACK_SECRET_KEY)
    get_settings.cache_clear()
    try:
        first = crypto.master_key()
        second = crypto.master_key()
        token = crypto.encrypt_secret("openai", PROVIDER_SECRET)
    finally:
        get_settings.cache_clear()

    assert len(first) == crypto.DERIVED_KEY_BYTES == 32
    assert first == second, "HKDF of the same SECRET_KEY must be stable between calls"
    assert token.startswith("v1.")
    assert crypto.decrypt_secret("openai", token) == PROVIDER_SECRET


def test_explicit_master_secret_accepts_base64url_and_utf8(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    monkeypatch.setenv("EP_BYOK_SECRET", _b64url(os.urandom(32)))
    get_settings.cache_clear()
    try:
        token = crypto.encrypt_secret("openrouter", OTHER_PROVIDER_SECRET)
        assert crypto.decrypt_secret("openrouter", token) == OTHER_PROVIDER_SECRET
    finally:
        get_settings.cache_clear()


# --------------------------------------------------------------------------- #
# Helpers and leak-freedom
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("secret", "expected"),
    [
        ("sk-test-0123456789", "6789"),
        ("abcd", "abcd"),
        ("abc", ""),
        ("", ""),
    ],
)
def test_last4(secret: str, expected: str) -> None:
    assert crypto.last4(secret) == expected


def test_errors_never_leak_the_secret_or_the_key(byok_env: None) -> None:
    version, _, payload = crypto.encrypt_secret("openai", PROVIDER_SECRET).partition(".")
    raw = bytearray(_unb64url(payload))
    raw[-1] ^= 0x01
    tampered = f"{version}.{_b64url(bytes(raw))}"

    with pytest.raises(crypto.CredentialDecodeError) as error:
        crypto.decrypt_secret("openai", tampered)
    rendered = repr(error.value) + str(error.value) + json.dumps(str(error.value))
    assert PROVIDER_SECRET not in rendered
    assert MASTER_SECRET not in rendered
    assert payload not in rendered
