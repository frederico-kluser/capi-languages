"""Content-addressed audio cache on MinIO/S3 (ROADMAP T3.4, §3.9, ADR-006).

Two things are deliberately separate:

* the **cache identity** — ``sha256(text, voice, speed, model)`` — decides
  whether the bytes already paid for are the bytes this request needs;
* the **object key** — the layout of §3.9 (``cards/{card}/{variant}_{speed}.mp3``,
  ``takes/{card}/{take}.wav``, ``utterances/{user}/{session}/{utterance}.wav``) —
  which is what a human, an Anki export or the T6.1 take browser reads.

The identity travels as object metadata (``ep-cache-key``), so a hit means "same
text, same voice, same speed, same model" and not merely "same file name": a
card whose sentence was edited never reuses the old clip, and a clip generated
by a fallback provider is never mistaken for the primary one.  Because the key
is deterministic, the service never calls a paid provider for a clip that
already exists.

Signed URLs come from ``EP_SIGNED_URL_TTL_S`` (§3.9).  ``EP_TTS_STORE`` selects
the backend: ``minio`` (default, boto3), ``local`` (filesystem, development) or
``memory`` (in-process, tests).  All three implement :class:`TTSStore`, which is
also the injection point used by the suite — no test touches the network.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from app.ext.core.settings import ExtSettings, get_settings
from app.ext.tts.formats import extension
from app.ext.tts.providers import TTSError

#: Metadata entry that carries the content identity of the stored object.
CACHE_KEY_METADATA = "ep-cache-key"

_ALLOWED_MODES = {"", "minio", "s3", "local", "memory"}


class TTSStorageError(TTSError):
    """The object store rejected a read, a write or a signing request."""


@dataclass(frozen=True, slots=True)
class StoredObject:
    """What ``head`` learnt about an object: its size and its content identity."""

    key: str
    size: int
    cache_key: str | None


@dataclass(frozen=True, slots=True)
class StoredRef:
    """One object returned by ``list_objects``: its key, size and age.

    ``last_modified`` is ``None`` when the backend cannot tell the age of an
    object (the in-memory store), which the retention policy of T9.2 treats as
    "age unknown, never expire automatically".
    """

    key: str
    size_bytes: int
    last_modified: datetime | None = None


@runtime_checkable
class TTSStore(Protocol):
    """Object store contract used by the service (MinIO, filesystem or memory)."""

    async def head(self, key: str) -> StoredObject | None: ...

    async def put(
        self,
        key: str,
        data: bytes,
        *,
        cache_key: str,
        content_type: str,
        metadata: Mapping[str, str] | None = None,
    ) -> None: ...

    async def get(self, key: str) -> bytes: ...

    async def signed_url(self, key: str, *, ttl_s: int | None = None) -> str: ...

    async def list_objects(self, prefix: str = "") -> list[StoredRef]: ...

    async def delete(self, key: str) -> bool: ...

    async def aclose(self) -> None: ...


def cache_key(text: str, voice: str, speed: float, model: str, *, provider: str = "") -> str:
    """``sha256(text, voice, speed, model, provider)`` as required by T3.4.

    The fields are hashed as one canonical JSON object (sorted keys, no
    whitespace) so no delimiter can be forged into a collision, and the speed is
    normalised to four decimals so ``1`` and ``1.0`` are the same tempo.  The
    provider belongs to the identity because two providers may share a voice id
    and a model name: a clip synthesised by a fallback provider must never be
    served as the primary one (and the plan BYOK §3 lists provider in the key).
    """
    payload = json.dumps(
        {
            "model": model,
            "provider": provider,
            "speed": f"{float(speed):.4f}",
            "text": text,
            "voice": voice,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def speed_label(speed: float) -> str:
    """Stable file-name form of a speed: ``0.75``, ``1``, ``1.15``."""
    return f"{float(speed):g}"


def card_audio_key(card_id: str, variant: str, speed: float, fmt: str = "mp3") -> str:
    """§3.9 layout: ``cards/{card}/{variant}_{speed}.mp3`` (``.wav`` for PCM16)."""
    return f"cards/{_segment(card_id)}/{_segment(variant)}_{speed_label(speed)}.{extension(fmt)}"


def word_audio_key(word_id: str, voice: str, speed: float, fmt: str = "mp3") -> str:
    """Word bank layout: ``words/{word}/{voice}_{speed}.mp3`` (§3.9 extension)."""
    return f"words/{_segment(word_id)}/{_segment(voice)}_{speed_label(speed)}.{extension(fmt)}"


def take_key(card_id: str, take_id: str) -> str:
    """§3.9 layout for the learner's own recording: ``takes/{card}/{take}.wav``."""
    return f"takes/{_segment(card_id)}/{_segment(take_id)}.wav"


def line_audio_key(identity: str) -> str:
    """Content-addressed script line: ``scripts/lines/{identity}.mp3`` (T7.4).

    The daily episode (ROADMAP T7.4) synthesises arbitrary dialogue lines that do
    not belong to a card or a word.  The object key *is* the content identity
    (``sha256(text, voice, speed, model)``), so a line that appears again — the
    same due card sentence, the same episode rebuilt after a failure — reuses the
    bytes already paid for without trusting the file name alone.
    """
    return f"scripts/lines/{_segment(identity)}.mp3"


def utterance_key(user_id: int, session_id: str, utterance_id: str) -> str:
    """§3.9 layout for dialogue audio: ``utterances/{user}/{session}/{utt}.wav``."""
    return (
        f"utterances/{_segment(str(user_id))}/{_segment(session_id)}/"
        f"{_segment(utterance_id)}.wav"
    )


def draft_id(text: str) -> str:
    """Deterministic id for a card/word that has not been persisted yet."""
    return f"draft-{hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]}"


def cache_hit(stored: StoredObject | None, cache_key: str) -> bool:
    """A hit requires the object to carry *this* content identity."""
    return stored is not None and stored.cache_key == cache_key


class MemoryTTSStore:
    """In-process store: deterministic, no disk, no network (tests, ``memory``)."""

    def __init__(self, *, bucket: str = "ep-memory", default_ttl_s: int | None = None) -> None:
        self.bucket = bucket
        self.default_ttl_s = default_ttl_s
        self.objects: dict[str, bytes] = {}
        self.metadata: dict[str, dict[str, str]] = {}
        self.puts: list[str] = []
        self.signed: list[tuple[str, int]] = []

    async def head(self, key: str) -> StoredObject | None:
        if key not in self.objects:
            return None
        metadata = self.metadata.get(key, {})
        return StoredObject(
            key=key,
            size=len(self.objects[key]),
            cache_key=metadata.get(CACHE_KEY_METADATA),
        )

    async def put(
        self,
        key: str,
        data: bytes,
        *,
        cache_key: str,
        content_type: str,
        metadata: Mapping[str, str] | None = None,
    ) -> None:
        merged = {CACHE_KEY_METADATA: cache_key, "content-type": content_type}
        merged.update({str(name): str(value) for name, value in (metadata or {}).items()})
        self.objects[key] = data
        self.metadata[key] = merged
        self.puts.append(key)

    async def get(self, key: str) -> bytes:
        try:
            return self.objects[key]
        except KeyError as error:
            raise TTSStorageError(f"object {key!r} does not exist") from error

    async def signed_url(self, key: str, *, ttl_s: int | None = None) -> str:
        ttl = self._ttl(ttl_s)
        self.signed.append((key, ttl))
        return f"memory://{self.bucket}/{key}?expires={ttl}"

    async def list_objects(self, prefix: str = "") -> list[StoredRef]:
        return [
            StoredRef(key=key, size_bytes=len(data))
            for key, data in sorted(self.objects.items())
            if key.startswith(prefix)
        ]

    async def delete(self, key: str) -> bool:
        existed = self.objects.pop(key, None) is not None
        self.metadata.pop(key, None)
        return existed

    async def aclose(self) -> None:
        return None

    def _ttl(self, ttl_s: int | None) -> int:
        if ttl_s is not None:
            return int(ttl_s)
        if self.default_ttl_s is not None:
            return int(self.default_ttl_s)
        return int(get_settings().EP_SIGNED_URL_TTL_S)


class LocalTTSStore:
    """Filesystem store for development and tests (``EP_TTS_STORE=local``).

    Objects live under ``root/<object key>`` and the content identity in a sidecar
    under ``root/.meta``.  Signed URLs are ``file://`` URIs: local files do not
    expire, so the TTL is recorded (``self.signed``) but not enforced.
    """

    def __init__(self, root: Path | str, *, default_ttl_s: int | None = None) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.default_ttl_s = default_ttl_s
        self.puts: list[str] = []
        self.signed: list[tuple[str, int]] = []

    def _path(self, key: str) -> Path:
        root = self.root.resolve()
        candidate = (root / key).resolve()
        if candidate != root and root not in candidate.parents:
            raise TTSStorageError(f"object key {key!r} escapes the store root")
        return candidate

    def _meta_path(self, key: str) -> Path:
        return self.root / ".meta" / f"{key}.json"

    async def head(self, key: str) -> StoredObject | None:
        path = self._path(key)
        if not path.is_file():
            return None
        identity: str | None = None
        meta_path = self._meta_path(key)
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                meta = None
            if isinstance(meta, Mapping):
                raw = meta.get(CACHE_KEY_METADATA)
                identity = str(raw) if raw is not None else None
        return StoredObject(key=key, size=path.stat().st_size, cache_key=identity)

    async def put(
        self,
        key: str,
        data: bytes,
        *,
        cache_key: str,
        content_type: str,
        metadata: Mapping[str, str] | None = None,
    ) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
        temporary.write_bytes(data)
        temporary.replace(path)
        meta_path = self._meta_path(key)
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {CACHE_KEY_METADATA: cache_key, "content-type": content_type}
        payload.update({str(name): str(value) for name, value in (metadata or {}).items()})
        meta_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        self.puts.append(key)

    async def get(self, key: str) -> bytes:
        path = self._path(key)
        try:
            return path.read_bytes()
        except OSError as error:
            raise TTSStorageError(f"object {key!r} cannot be read: {error}") from error

    async def signed_url(self, key: str, *, ttl_s: int | None = None) -> str:
        ttl = ttl_s if ttl_s is not None else (self.default_ttl_s or 0)
        self.signed.append((key, int(ttl)))
        return self._path(key).as_uri()

    async def list_objects(self, prefix: str = "") -> list[StoredRef]:
        root = self.root.resolve()
        refs: list[StoredRef] = []
        if not root.is_dir():
            return refs
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            if relative.startswith(".meta/"):
                continue
            if not relative.startswith(prefix):
                continue
            stat = path.stat()
            refs.append(
                StoredRef(
                    key=relative,
                    size_bytes=stat.st_size,
                    last_modified=datetime.fromtimestamp(stat.st_mtime, UTC),
                )
            )
        return refs

    async def delete(self, key: str) -> bool:
        path = self._path(key)
        existed = path.is_file()
        if existed:
            path.unlink()
        meta_path = self._meta_path(key)
        if meta_path.is_file():
            meta_path.unlink()
        return existed

    async def aclose(self) -> None:
        return None


class S3TTSStore:
    """MinIO/S3 store used in production: boto3 + presigned GET URLs."""

    def __init__(
        self,
        *,
        bucket: str,
        endpoint: str = "",
        access_key: str = "",
        secret_key: str = "",
        secure: bool = False,
        prefix: str = "",
        client: Any | None = None,
        default_ttl_s: int | None = None,
    ) -> None:
        if not bucket:
            raise TTSStorageError("MINIO_BUCKET is empty")
        self.bucket = bucket
        self.endpoint = endpoint
        self.access_key = access_key
        self.secret_key = secret_key
        self.secure = secure
        self.prefix = prefix
        self.default_ttl_s = default_ttl_s
        self._client = client

    def _s3(self) -> Any:
        if self._client is None:
            import boto3
            from botocore.config import Config

            scheme = "https" if self.secure else "http"
            self._client = boto3.client(
                "s3",
                endpoint_url=f"{scheme}://{self.endpoint}" if self.endpoint else None,
                aws_access_key_id=self.access_key or None,
                aws_secret_access_key=self.secret_key or None,
                region_name="us-east-1",
                config=Config(
                    signature_version="s3v4",
                    s3={"addressing_style": "path"},
                    connect_timeout=5,
                    read_timeout=15,
                    retries={"max_attempts": 2, "mode": "standard"},
                ),
            )
        return self._client

    def _full_key(self, key: str) -> str:
        prefix = self.prefix.strip("/")
        return f"{prefix}/{key}" if prefix else key

    async def head(self, key: str) -> StoredObject | None:
        client = self._s3()
        try:
            head = await asyncio.to_thread(
                client.head_object, Bucket=self.bucket, Key=self._full_key(key)
            )
        except Exception as error:  # botocore is imported lazily, so duck-type it
            if _is_missing_object(error):
                return None
            raise TTSStorageError(f"head_object failed for {key!r}: {error}") from error
        metadata = head.get("Metadata") or {}
        raw = metadata.get(CACHE_KEY_METADATA)
        return StoredObject(
            key=key,
            size=int(head.get("ContentLength") or 0),
            cache_key=str(raw) if raw is not None else None,
        )

    async def put(
        self,
        key: str,
        data: bytes,
        *,
        cache_key: str,
        content_type: str,
        metadata: Mapping[str, str] | None = None,
    ) -> None:
        client = self._s3()
        extra = {str(name): str(value) for name, value in (metadata or {}).items()}
        extra[CACHE_KEY_METADATA] = cache_key
        try:
            await asyncio.to_thread(
                client.put_object,
                Bucket=self.bucket,
                Key=self._full_key(key),
                Body=data,
                ContentType=content_type,
                Metadata=extra,
            )
        except Exception as error:
            raise TTSStorageError(f"put_object failed for {key!r}: {error}") from error

    async def get(self, key: str) -> bytes:
        client = self._s3()
        try:
            response = await asyncio.to_thread(
                client.get_object, Bucket=self.bucket, Key=self._full_key(key)
            )
        except Exception as error:
            raise TTSStorageError(f"get_object failed for {key!r}: {error}") from error
        body = response["Body"]
        try:
            return await asyncio.to_thread(body.read)
        finally:
            body.close()

    async def signed_url(self, key: str, *, ttl_s: int | None = None) -> str:
        ttl = self._ttl(ttl_s)
        client = self._s3()
        try:
            return await asyncio.to_thread(
                client.generate_presigned_url,
                "get_object",
                Params={"Bucket": self.bucket, "Key": self._full_key(key)},
                ExpiresIn=ttl,
            )
        except Exception as error:
            raise TTSStorageError(f"presign failed for {key!r}: {error}") from error

    async def list_objects(self, prefix: str = "") -> list[StoredRef]:
        try:
            return await asyncio.to_thread(self._list_sync, prefix)
        except TTSStorageError:
            raise
        except Exception as error:  # botocore is imported lazily, so duck-type it
            raise TTSStorageError(f"list_objects failed for {prefix!r}: {error}") from error

    def _list_sync(self, prefix: str) -> list[StoredRef]:
        client = self._s3()
        paginator = client.get_paginator("list_objects_v2")
        refs: list[StoredRef] = []
        for page in paginator.paginate(Bucket=self.bucket, Prefix=self._full_prefix(prefix)):
            for item in page.get("Contents") or ():
                full = str(item.get("Key") or "")
                key = self._strip_prefix(full)
                if key is None:
                    continue
                refs.append(
                    StoredRef(
                        key=key,
                        size_bytes=int(item.get("Size") or 0),
                        last_modified=item.get("LastModified"),
                    )
                )
        return refs

    async def delete(self, key: str) -> bool:
        client = self._s3()
        try:
            await asyncio.to_thread(
                client.delete_object, Bucket=self.bucket, Key=self._full_key(key)
            )
        except Exception as error:
            raise TTSStorageError(f"delete_object failed for {key!r}: {error}") from error
        # S3's delete is idempotent and does not report whether the key existed;
        # the retention job only counts what it actually removed through the
        # list before the delete (``head`` would double the calls of a purge).
        return True

    async def aclose(self) -> None:
        self._client = None

    def _ttl(self, ttl_s: int | None) -> int:
        if ttl_s is not None:
            return int(ttl_s)
        if self.default_ttl_s is not None:
            return int(self.default_ttl_s)
        return int(get_settings().EP_SIGNED_URL_TTL_S)

    def _full_prefix(self, prefix: str) -> str:
        """Full S3 prefix of an object-key prefix (honours the store prefix)."""
        stripped = self.prefix.strip("/")
        if not prefix:
            return f"{stripped}/" if stripped else ""
        return self._full_key(prefix)

    def _strip_prefix(self, full_key: str) -> str | None:
        """Object key of a listed S3 key; ``None`` when it escapes the store prefix."""
        stripped = self.prefix.strip("/")
        if not stripped:
            return full_key
        if full_key == stripped:
            return None
        marker = f"{stripped}/"
        if not full_key.startswith(marker):
            return None
        return full_key[len(marker) :]


def store_mode(settings: ExtSettings | None = None) -> str:
    """Resolve the store backend (``EP_TTS_STORE``, env first for the test seam)."""
    override = os.environ.get("EP_TTS_STORE", "").strip().lower()
    if not override:
        configured = getattr(settings or get_settings(), "EP_TTS_STORE", "")
        override = str(configured or "").strip().lower()
    if override not in _ALLOWED_MODES:
        raise TTSStorageError(
            f"unknown EP_TTS_STORE {override!r}; expected one of minio, local, memory"
        )
    return override


def build_store(settings: ExtSettings | None = None) -> TTSStore:
    """Build the configured store.

    ``minio`` (or unset outside test mode) talks to MinIO/S3 through boto3;
    ``local`` writes to ``<repo>/.local/tts`` (git-ignored); ``memory`` is
    in-process.  ``EP_TEST_MODE`` defaults to the in-memory store so no test can
    reach MinIO by accident.
    """
    resolved = settings or get_settings()
    mode = store_mode(resolved)
    ttl = resolved.EP_SIGNED_URL_TTL_S
    if mode == "memory" or (not mode and resolved.EP_TEST_MODE):
        return MemoryTTSStore(bucket=resolved.MINIO_BUCKET, default_ttl_s=ttl)
    if mode == "local":
        return LocalTTSStore(Path(resolved.repo_root) / ".local" / "tts", default_ttl_s=ttl)
    return S3TTSStore(
        bucket=resolved.MINIO_BUCKET,
        endpoint=resolved.MINIO_ENDPOINT,
        access_key=resolved.MINIO_ACCESS_KEY,
        secret_key=resolved.MINIO_SECRET_KEY,
        secure=resolved.MINIO_SECURE,
        default_ttl_s=ttl,
    )


def _is_missing_object(error: BaseException) -> bool:
    """Recognise botocore's "no such key" without importing botocore eagerly."""
    response = getattr(error, "response", None)
    if not isinstance(response, Mapping):
        return False
    code = str((response.get("Error") or {}).get("Code") or "")
    return code in {"404", "NoSuchKey", "NotFound"}


def _segment(value: str) -> str:
    """Sanitise one path segment: no separator, no traversal, no empty segment."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value)).strip("-.")
    if not cleaned:
        raise TTSStorageError(f"invalid empty object key segment {value!r}")
    return cleaned


__all__ = [
    "CACHE_KEY_METADATA",
    "LocalTTSStore",
    "MemoryTTSStore",
    "S3TTSStore",
    "StoredRef",
    "StoredObject",
    "TTSStorageError",
    "TTSStore",
    "build_store",
    "cache_hit",
    "cache_key",
    "card_audio_key",
    "draft_id",
    "line_audio_key",
    "speed_label",
    "store_mode",
    "take_key",
    "utterance_key",
    "word_audio_key",
]
