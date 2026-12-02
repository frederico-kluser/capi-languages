"""Envelope encryption of the BYOK provider credentials (plan §2, research Q5).

The credentials are stored in ``ep.provider_credentials.ciphertext`` as
``v1.<base64url(nonce12 || ciphertext || tag16)>``: AES-256-GCM with the
provider id as *additional authenticated data*, so a row copied to another
provider id no longer decrypts.

Master key
----------
* ``EP_BYOK_SECRET`` when the deployment sets it: 32+ characters, either a
  base64url-encoded 32-byte key or a 32+ character UTF-8 passphrase;
* otherwise ``HKDF-SHA256(SECRET_KEY, salt=b"ep-byok-v1",
  info=b"provider-credentials")`` — the upstream JWT secret every instance
  already has, deriving a *different* 32-byte key for this purpose.

The master key never touches the database and is never logged: no exception
message of this module contains the key, the secret or the token.  A missing or
too-short master key is a :class:`CredentialConfigError` (the caller must
surface a safe "not configured" answer, never force encryption with no key).
"""

from __future__ import annotations

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.ext.core.settings import ExtSettings, get_settings
from app.ext.providers.constants import require_provider

#: Envelope format version; a future key rotation writes ``v2`` and keeps ``v1`` readable.
ENVELOPE_VERSION = "v1"
#: AES-GCM nonce: 96 bits, the size recommended by NIST SP 800-38D.
NONCE_BYTES = 12
#: AES-GCM authentication tag length.
TAG_BYTES = 16
#: Envelope secret used to derive the master key from ``SECRET_KEY``.
HKDF_SALT = b"ep-byok-v1"
HKDF_INFO = b"provider-credentials"
DERIVED_KEY_BYTES = 32
#: Minimum length of ``EP_BYOK_SECRET`` (characters, before optional decoding).
MIN_MASTER_KEY_CHARS = 32
#: The last characters kept in clear so the UI can identify a saved key.
LAST4_CHARS = 4


class CredentialError(Exception):
    """Base class of the credential-envelope errors."""


class CredentialConfigError(CredentialError):
    """The master key is missing or too short: nothing can be encrypted/decrypted."""


class CredentialDecodeError(CredentialError):
    """The stored token is malformed, was tampered with or belongs to another provider."""


def _b64url_encode(raw: bytes) -> str:
    """URL-safe base64 without padding."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes | None:
    """Decode URL-safe base64, accepting padded or unpadded input; ``None`` if invalid."""
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (binascii.Error, ValueError):
        return None


def _material_from_env(value: str) -> bytes:
    """Interpret ``EP_BYOK_SECRET``: a base64url 32-byte key or a UTF-8 passphrase."""
    decoded = _b64url_decode(value)
    if decoded is not None and len(decoded) >= MIN_MASTER_KEY_CHARS:
        return decoded
    encoded = value.encode("utf-8")
    if len(encoded) < MIN_MASTER_KEY_CHARS:
        raise CredentialConfigError(
            "EP_BYOK_SECRET is too short: use at least 32 characters "
            "(a base64url 32-byte key or a UTF-8 passphrase)"
        )
    return encoded


def master_key(settings: ExtSettings | None = None) -> bytes:
    """Return the 32-byte AES-256 master key (``EP_BYOK_SECRET`` or HKDF of ``SECRET_KEY``).

    Raises :class:`CredentialConfigError` when neither source is configured.  The
    message never includes the configuration values.
    """
    cfg = settings or get_settings()
    explicit = (cfg.EP_BYOK_SECRET or "").strip()
    if explicit:
        material = _material_from_env(explicit)
        # The explicit env var is already uniform key material: hash it once so a
        # passphrase-derived key is exactly 32 bytes and independent of the input
        # length, without ever reusing the JWT secret.
        return HKDF(
            algorithm=hashes.SHA256(),
            length=DERIVED_KEY_BYTES,
            salt=HKDF_SALT,
            info=HKDF_INFO + b"/explicit",
        ).derive(material)
    secret = (cfg.SECRET_KEY or "").strip()
    if not secret:
        raise CredentialConfigError(
            "no BYOK master key is configured: set EP_BYOK_SECRET (32+ characters) "
            "or SECRET_KEY so provider keys can be encrypted at rest"
        )
    return HKDF(
        algorithm=hashes.SHA256(),
        length=DERIVED_KEY_BYTES,
        salt=HKDF_SALT,
        info=HKDF_INFO,
    ).derive(secret.encode("utf-8"))


def last4(secret: str) -> str:
    """The last four characters of *secret* (empty for keys shorter than 4)."""
    if len(secret) < LAST4_CHARS:
        return ""
    return secret[-LAST4_CHARS:]


def encrypt_secret(provider: str, secret: str, *, settings: ExtSettings | None = None) -> str:
    """Encrypt *secret* for *provider* into the versioned envelope token."""
    provider_id = require_provider(provider)
    if not isinstance(secret, str) or not secret:
        raise ValueError("the provider secret must be a non-empty string")
    key = master_key(settings)
    nonce = os.urandom(NONCE_BYTES)
    ciphertext = AESGCM(key).encrypt(nonce, secret.encode("utf-8"), provider_id.encode("ascii"))
    return f"{ENVELOPE_VERSION}.{_b64url_encode(nonce + ciphertext)}"


def decrypt_secret(provider: str, token: str, *, settings: ExtSettings | None = None) -> str:
    """Decrypt an envelope token, authenticated against *provider*.

    Raises :class:`CredentialDecodeError` for a malformed token, a tampered
    ciphertext/tag or a token encrypted for another provider (the AAD mismatch),
    and :class:`CredentialConfigError` when no master key is configured.
    """
    provider_id = require_provider(provider)
    if not isinstance(token, str) or "." not in token:
        raise CredentialDecodeError("the stored provider credential is malformed")
    version, _, payload = token.partition(".")
    if version != ENVELOPE_VERSION:
        raise CredentialDecodeError(
            f"unsupported credential envelope version {version!r} (expected {ENVELOPE_VERSION})"
        )
    raw = _b64url_decode(payload)
    if raw is None or len(raw) < NONCE_BYTES + TAG_BYTES:
        raise CredentialDecodeError("the stored provider credential is malformed")
    nonce, ciphertext = raw[:NONCE_BYTES], raw[NONCE_BYTES:]
    key = master_key(settings)
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, provider_id.encode("ascii"))
    except InvalidTag as error:
        raise CredentialDecodeError(
            "the stored provider credential could not be decrypted: it was tampered "
            "with, encrypted for another provider or the master key changed"
        ) from error
    try:
        return plaintext.decode("utf-8")
    except UnicodeDecodeError as error:  # pragma: no cover - AES-GCM already authenticates
        raise CredentialDecodeError("the stored provider credential is not valid UTF-8") from error


__all__ = [
    "CredentialConfigError",
    "CredentialDecodeError",
    "CredentialError",
    "DERIVED_KEY_BYTES",
    "HKDF_INFO",
    "HKDF_SALT",
    "LAST4_CHARS",
    "MIN_MASTER_KEY_CHARS",
    "NONCE_BYTES",
    "TAG_BYTES",
    "ENVELOPE_VERSION",
    "decrypt_secret",
    "encrypt_secret",
    "last4",
    "master_key",
]
