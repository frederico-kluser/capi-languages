"""OpenAI verbatim transcriber (ROADMAP T4.2, §3.4 step 5, plan BYOK §0.3).

``gpt-transcribe`` is the only file-transcription model of the two runtime
providers, and it returns **text only**: no word timings, no disfluency switch and
no parameter to force the literal transcript.  The verbatim therefore becomes
"best effort by prompt" — ``providers.yaml`` carries the verbatim-fidelity prompt
of the OpenAI cookbook (``stt_verbatim.params.prompt``), so the model keeps the
fillers, false starts and self-corrections instead of normalising them away.

Word timings are a separate, *time-boxed* pass:

* until ``stt_verbatim.params.timing_until`` (``2027-02-26``, the documented
  ``whisper-1`` shutdown) a second multipart request asks ``whisper-1`` for
  ``verbose_json`` with ``timestamp_granularities[]=word,segment``;
* after that date — or when the timing pass fails — :class:`TranscriptResult`
  carries ``words=None`` and the metrics compute only what is still measurable
  (WPM from duration and word count, fillers from the text).  MLR and internal
  pauses are reported as **not measured**, never fabricated.

Everything is injectable (``transport``/``client``/``clock``), so the tests assert
the wire contract with ``httpx.MockTransport`` and never open a socket or spend a
cent.  No function here logs the audio or the key.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from typing import Any

import httpx

from app.ext.core import config as ext_config
from app.ext.core.settings import ExtSettings, get_settings
from app.ext.verbatim.assemblyai import VERBATIM_PROFILE, TranscriptResult
from app.ext.verbatim.errors import (
    VerbatimAuthError,
    VerbatimConfigurationError,
    VerbatimProviderError,
    VerbatimRateLimitError,
    VerbatimTimeoutError,
)
from app.ext.verbatim.metrics import Word

logger = logging.getLogger(__name__)

#: Mirrors ``OPENAI_BASE_URL`` in ``app.ext.core.settings`` (§3.9).
DEFAULT_BASE_URL = "https://api.openai.com/v1"

#: ``POST {OPENAI_BASE_URL}/audio/transcriptions`` (multipart/form-data).
TRANSCRIPTIONS_PATH = "audio/transcriptions"

#: Second-pass granularities: words for MLR/pauses, segments for the container.
TIMING_GRANULARITIES: tuple[str, ...] = ("word", "segment")


class OpenAITranscriber:
    """Verbatim pass (``gpt-transcribe``) plus the optional ``whisper-1`` timing pass.

    ``provider``/``model`` are read from ``config/providers.yaml`` (profile
    ``stt_verbatim``) and never hardcoded; the effective OpenAI key is resolved
    through the BYOK module (database row over environment).
    """

    provider = "openai"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        params: Mapping[str, Any] | None = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout_s: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
        today: Callable[[], date] | None = None,
    ) -> None:
        if not api_key:
            raise VerbatimConfigurationError(
                "OPENAI_API_KEY is not configured: the verbatim worker needs it "
                "(save it in the BYOK screen or set the environment fallback)"
            )
        if not model:
            raise VerbatimConfigurationError(
                "config/providers.yaml stt_verbatim has no model id (§3.6)"
            )
        self._api_key = api_key
        self.model = model
        self._params = dict(params or {})
        self._base_url = base_url.rstrip("/")
        self._timeout_s = float(timeout_s)
        self._transport = transport
        self._client = client
        self._today = today or _utc_today
        self._prompt = str(self._params.get("prompt") or "").strip()
        self._timing_model = str(self._params.get("timing_model") or "").strip()
        self._timing_until = _parse_date(self._params.get("timing_until"))
        self._response_format = str(self._params.get("response_format") or "json").strip()

    # -- construction -------------------------------------------------------
    @classmethod
    def from_settings(
        cls,
        settings: ExtSettings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
        today: Callable[[], date] | None = None,
    ) -> OpenAITranscriber:
        """Build the transcriber from the BYOK key and ``config/providers.yaml``."""
        resolved = settings or get_settings()
        spec = profile_config()
        params = spec.get("params")
        return cls(
            api_key=openai_effective_key(resolved),
            model=str(spec.get("model", "")),
            params=params if isinstance(params, Mapping) else {},
            base_url=str(resolved.OPENAI_BASE_URL or DEFAULT_BASE_URL),
            timeout_s=resolved.EP_HTTP_TIMEOUT_S,
            transport=transport,
            client=client,
            today=today,
        )

    # -- configuration ------------------------------------------------------
    def timing_enabled(self) -> bool:
        """Is the ``whisper-1`` timing pass still inside its documented window?"""
        if not self._timing_model:
            return False
        if self._timing_until is None:
            return True
        return self._today() <= self._timing_until

    @property
    def timing_model(self) -> str:
        """Model of the second pass (``""`` when the profile declares none)."""
        return self._timing_model

    @property
    def prompt(self) -> str:
        """Verbatim-fidelity prompt sent on the primary pass."""
        return self._prompt

    def primary_payload(self) -> dict[str, str]:
        """The exact form fields of ``POST /audio/transcriptions`` (tests assert it)."""
        payload: dict[str, str] = {
            "model": self.model,
            "response_format": self._response_format,
        }
        if self._prompt:
            payload["prompt"] = self._prompt
        return payload

    def timing_payload(self) -> dict[str, Any]:
        """Form fields of the optional ``verbose_json`` timing pass."""
        return {
            "model": self._timing_model,
            "response_format": "verbose_json",
            # httpx repeats a list value as one field per element, which is the
            # array form the endpoint documents (§R1: timestamp_granularities[]).
            "timestamp_granularities[]": list(TIMING_GRANULARITIES),
        }

    # -- HTTP plumbing ------------------------------------------------------
    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout_s,
                transport=self._transport,
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
        return self._client

    async def _transcribe_request(
        self,
        audio: bytes,
        *,
        content_type: str,
        data: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        files = {"file": (_filename(content_type), audio, content_type)}
        try:
            response = await self._http().post(TRANSCRIPTIONS_PATH, data=dict(data), files=files)
        except httpx.TimeoutException as error:
            raise VerbatimTimeoutError(
                f"OpenAI /{TRANSCRIPTIONS_PATH} timed out after {self._timeout_s:g}s"
            ) from error
        except httpx.HTTPError as error:
            raise VerbatimProviderError(
                f"OpenAI /{TRANSCRIPTIONS_PATH} failed: {type(error).__name__}"
            ) from error
        if response.status_code in {401, 403}:
            raise VerbatimAuthError(
                "OpenAI rejected the verbatim key", status_code=response.status_code
            )
        if response.status_code == 429:
            raise VerbatimRateLimitError(
                "OpenAI rate-limited the verbatim worker", status_code=429
            )
        if response.status_code >= 400:
            raise VerbatimProviderError(
                f"OpenAI /{TRANSCRIPTIONS_PATH} answered {response.status_code}: "
                f"{_detail(response)}",
                status_code=response.status_code,
            )
        try:
            payload = response.json()
        except ValueError as error:
            raise VerbatimProviderError("OpenAI returned a non-JSON transcript") from error
        if not isinstance(payload, Mapping):
            raise VerbatimProviderError("OpenAI returned a non-object transcript")
        return payload

    # -- provider protocol --------------------------------------------------
    async def transcribe(
        self, audio: bytes, *, content_type: str = "audio/wav"
    ) -> TranscriptResult:
        """Transcribe one turn verbatim; add word timings when the window allows."""
        started = time.monotonic()
        primary = await self._transcribe_request(
            audio, content_type=content_type, data=self.primary_payload()
        )
        text = str(primary.get("text") or "").strip()
        words = await self._timing_words(audio, content_type=content_type)
        duration_ms = words.duration_ms if words is not None else 0.0
        logger.info(
            "verbatim openai %s: %d chars, timings=%s in %.0f ms",
            _digest(audio),
            len(text),
            "measured" if words is not None and words.words else "unavailable",
            (time.monotonic() - started) * 1000.0,
        )
        return TranscriptResult(
            transcript_id=f"openai-{_digest(audio)}",
            text=text,
            words=tuple(words.words) if words is not None and words.words else None,
            audio_duration_ms=duration_ms,
            model=str(primary.get("model") or self.model),
            language_code=words.language_code if words is not None else None,
            confidence=None,
        )

    async def _timing_words(
        self, audio: bytes, *, content_type: str
    ) -> _TimingResult | None:
        """Second pass with ``whisper-1``; ``None`` when it is off or failed.

        A failed timing pass never fails the evidence: the literal transcript of
        the primary pass is the evidence, and the timings are marked *not
        measured* instead of inventing a timeline.
        """
        if not self.timing_enabled():
            return None
        try:
            payload = await self._transcribe_request(
                audio, content_type=content_type, data=self.timing_payload()
            )
        except VerbatimProviderError:
            logger.warning(
                "OpenAI timing pass failed; the turn keeps its verbatim and reports "
                "timings as not measured",
                exc_info=True,
            )
            return None
        duration_s = payload.get("duration")
        try:
            duration_ms = float(duration_s) * 1000.0 if duration_s is not None else 0.0
        except (TypeError, ValueError):
            duration_ms = 0.0
        language = payload.get("language")
        return _TimingResult(
            words=tuple(parse_words(payload)),
            duration_ms=duration_ms,
            language_code=str(language) if language else None,
        )

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


class _TimingResult:
    """The parsed second pass (words plus the duration it measured)."""

    __slots__ = ("duration_ms", "language_code", "words")

    def __init__(
        self,
        *,
        words: tuple[Word, ...],
        duration_ms: float,
        language_code: str | None,
    ) -> None:
        self.words = words
        self.duration_ms = duration_ms
        self.language_code = language_code


# --------------------------------------------------------------------------- #
# Configuration seams
# --------------------------------------------------------------------------- #
def profile_config() -> dict[str, Any]:
    """Read ``stt_verbatim`` from ``config/providers.yaml`` (§3.6, generated)."""
    return dict(ext_config.profile(VERBATIM_PROFILE))


def openai_effective_key(settings: ExtSettings | None = None) -> str:
    """Clear-text OpenAI key: BYOK database row (cache) over the environment."""
    resolved = settings if settings is not None else get_settings()
    try:
        from app.ext.providers.keys import effective_key_sync

        key = str(effective_key_sync("openai") or "").strip()
    except ImportError:
        key = ""
    except Exception:  # noqa: BLE001 - a broken BYOK store must not break the worker
        logger.warning("BYOK: could not resolve the OpenAI key for verbatim", exc_info=True)
        key = ""
    return key or str(resolved.OPENAI_API_KEY or "").strip()


# --------------------------------------------------------------------------- #
# Parsing helpers
# --------------------------------------------------------------------------- #
def parse_words(payload: Mapping[str, Any]) -> list[Word]:
    """``verbose_json`` words -> canonical :class:`Word` timeline (milliseconds)."""
    raw = payload.get("words")
    if not isinstance(raw, (list, tuple)):
        return []
    words: list[Word] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        text = str(item.get("word") or item.get("text") or "").strip()
        start = item.get("start")
        end = item.get("end")
        if not text or start is None or end is None:
            continue
        try:
            words.append(
                Word(text=text, start_ms=float(start) * 1000.0, end_ms=float(end) * 1000.0)
            )
        except (TypeError, ValueError):
            continue
    return words


def _parse_date(raw: Any) -> date | None:
    """Read the ``timing_until`` date of the profile (``YYYY-MM-DD``)."""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as error:
        raise VerbatimConfigurationError(
            f"stt_verbatim.params.timing_until must be YYYY-MM-DD, got {raw!r}"
        ) from error


def _utc_today() -> date:
    return datetime.now(UTC).date()


def _digest(audio: bytes) -> str:
    return hashlib.sha256(audio).hexdigest()[:32]


def _filename(content_type: str) -> str:
    extension = "wav" if "wav" in content_type else content_type.rsplit("/", 1)[-1]
    return f"turn.{extension}"


def _detail(response: httpx.Response) -> str:
    """Best-effort provider message for a log line (never the audio)."""
    try:
        payload = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(payload, Mapping):
        for key in ("error", "detail", "message"):
            value = payload.get(key)
            if value:
                return str(value)[:200]
    return response.text[:200]


__all__ = [
    "DEFAULT_BASE_URL",
    "TIMING_GRANULARITIES",
    "TRANSCRIPTIONS_PATH",
    "OpenAITranscriber",
    "openai_effective_key",
    "parse_words",
    "profile_config",
]
