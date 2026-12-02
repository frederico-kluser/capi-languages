"""AssemblyAI verbatim client (ROADMAP T4.2, §3.4 step 5, §R1).

The asset of Track 2 is a transcript that keeps the disfluencies: the ROADMAP pins
``disfluencies: true`` and ``format_text: false`` (both confirmed in §R1) and the
``stt_verbatim`` profile of ``config/providers.yaml`` owns the model id
(``assemblyai-stt-3-7``) and those two parameters — nothing is hardcoded here
(preâmbulo, rule 5).

Flow of one turn (``POST /v2/upload`` → ``POST /v2/transcript`` →
``GET /v2/transcript/{id}``):

* the WAV is uploaded **to AssemblyAI** rather than exposed through a public MinIO
  URL: the object store stays private and the request works on a laptop with
  MinIO on localhost;
* the submit body is exactly ``speech_models: [model]`` + the profile parameters;
  ``speech_model`` is deprecated in the API and is not sent;
* polling is bounded by ``poll_timeout_s``; the worker runs off the dialogue path,
  so a slow transcript delays only the audit.

Everything is injectable (``transport``/``sleep``/``clock``), so the tests assert
the wire contract with ``httpx.MockTransport`` and never open a socket.  The fake
provider lives in :mod:`app.ext.verbatim.fakes` and is the only one the suite uses.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from app.ext.core import config as ext_config
from app.ext.core.settings import ExtSettings, get_settings
from app.ext.verbatim.errors import (
    VerbatimAuthError,
    VerbatimConfigurationError,
    VerbatimProviderError,
    VerbatimRateLimitError,
    VerbatimTimeoutError,
)
from app.ext.verbatim.metrics import Word

logger = logging.getLogger(__name__)

#: Production endpoint (the EU variant is ``api.eu.assemblyai.com``).
ASSEMBLYAI_BASE_URL = "https://api.assemblyai.com/v2"

#: ``config/providers.yaml`` profile of the verbatim pass (§3.6).
VERBATIM_PROFILE = "stt_verbatim"

#: Terminal statuses of ``GET /v2/transcript/{id}``.
TRANSCRIPT_COMPLETED = "completed"
TRANSCRIPT_ERROR = "error"

#: Poll back-off: 250 ms doubling to 2 s, capped by the timeout budget.
INITIAL_POLL_INTERVAL_S = 0.25
MAX_POLL_INTERVAL_S = 2.0


class VerbatimTranscriber(Protocol):
    """What the worker needs from a provider (the fake implements this too)."""

    model: str
    provider: str

    async def transcribe(
        self, audio: bytes, *, content_type: str = "audio/wav"
    ) -> TranscriptResult: ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True, slots=True)
class TranscriptResult:
    """One finished verbatim transcript, normalised to our units.

    ``words`` is ``None`` when the provider returned no word timings (the OpenAI
    ``gpt-transcribe`` path after the ``whisper-1`` window closes, or a failed
    timing pass).  The worker then computes only the metrics the text and the
    duration still support and marks MLR/internal pauses as *not measured* —
    an empty tuple would mean "timed, zero words", which is a different fact.
    """

    transcript_id: str
    text: str
    words: tuple[Word, ...] | None
    audio_duration_ms: float
    model: str
    language_code: str | None = None
    confidence: float | None = None

    def duration_ms(self, fallback: float | None = None) -> float:
        """The transcript's audio duration, or the caller's ``fallback``."""
        return self.audio_duration_ms if self.audio_duration_ms > 0 else float(fallback or 0.0)


def profile_config() -> dict[str, Any]:
    """Read ``stt_verbatim`` from ``config/providers.yaml`` (§3.6, generated)."""
    return dict(ext_config.profile(VERBATIM_PROFILE))


class AssemblyAIClient:
    """Async AssemblyAI v2 client: upload → submit → poll → parse."""

    provider = "assemblyai"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        params: Mapping[str, Any] | None = None,
        base_url: str = ASSEMBLYAI_BASE_URL,
        timeout_s: float = 60.0,
        poll_timeout_s: float = 120.0,
        initial_poll_interval_s: float = INITIAL_POLL_INTERVAL_S,
        max_poll_interval_s: float = MAX_POLL_INTERVAL_S,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not api_key:
            raise VerbatimConfigurationError(
                "ASSEMBLYAI_API_KEY is not configured: the verbatim worker needs it"
            )
        if not model:
            raise VerbatimConfigurationError(
                "config/providers.yaml stt_verbatim has no model id (§3.6)"
            )
        self._api_key = api_key
        self.model = model
        self._params = dict(params or {})
        self._base_url = base_url.rstrip("/")
        self._timeout_s = timeout_s
        self._poll_timeout_s = poll_timeout_s
        self._initial_interval_s = max(initial_poll_interval_s, 0.0)
        self._max_interval_s = max(max_poll_interval_s, self._initial_interval_s)
        self._transport = transport
        self._client = client
        self._sleep = sleep or asyncio.sleep
        self._clock = clock

    # -- construction --------------------------------------------------------
    @classmethod
    def from_settings(
        cls,
        settings: ExtSettings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> AssemblyAIClient:
        """Build the client from the environment and ``config/providers.yaml``."""
        resolved = settings or get_settings()
        spec = profile_config()
        return cls(
            api_key=resolved.ASSEMBLYAI_API_KEY,
            model=str(spec.get("model", "")),
            params=spec.get("params") or {},
            timeout_s=resolved.EP_HTTP_TIMEOUT_S,
            transport=transport,
            sleep=sleep,
        )

    # -- HTTP plumbing -------------------------------------------------------
    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout_s,
                transport=self._transport,
                headers={"Authorization": self._api_key},
            )
        return self._client

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: Mapping[str, Any] | None = None,
        content: bytes | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Mapping[str, Any]:
        try:
            response = await self._http().request(
                method, path, json=json, content=content, headers=dict(headers or {})
            )
        except httpx.HTTPError as error:
            raise VerbatimProviderError(f"{method} {path} failed: {error}") from error
        if response.status_code in {401, 403}:
            raise VerbatimAuthError(
                "AssemblyAI rejected ASSEMBLYAI_API_KEY", status_code=response.status_code
            )
        if response.status_code == 429:
            raise VerbatimRateLimitError(
                "AssemblyAI rate-limited the verbatim worker", status_code=429
            )
        if response.status_code >= 400:
            raise VerbatimProviderError(
                f"{method} {path} answered {response.status_code}: {_detail(response)}",
                status_code=response.status_code,
            )
        if not response.content:
            return {}
        payload = response.json()
        if not isinstance(payload, Mapping):
            raise VerbatimProviderError(f"{method} {path} did not return a JSON object")
        return payload

    # -- v2 endpoints --------------------------------------------------------
    def submit_payload(self, audio_url: str) -> dict[str, Any]:
        """The exact body of ``POST /v2/transcript`` (public: tests assert it).

        ``disfluencies`` and ``format_text`` come from the canonical profile; the
        model travels as ``speech_models`` (the list form — ``speech_model`` is
        deprecated, §R1).  ``punctuate`` stays on so the verbatim is readable; it
        is punctuation, not text normalisation.
        """
        params = dict(self._params)
        return {
            "audio_url": audio_url,
            "speech_models": [self.model],
            "disfluencies": bool(params.get("disfluencies", True)),
            "format_text": bool(params.get("format_text", False)),
            "punctuate": True,
        }

    async def upload(self, audio: bytes, *, content_type: str = "audio/wav") -> str:
        """Upload the WAV to the provider and return its ``upload_url``."""
        if not audio:
            raise VerbatimProviderError("refusing to upload an empty turn")
        payload = await self._request(
            "POST", "/upload", content=audio, headers={"Content-Type": content_type}
        )
        url = str(payload.get("upload_url", "")).strip()
        if not url:
            raise VerbatimProviderError("AssemblyAI /upload returned no upload_url")
        return url

    async def submit(self, audio_url: str) -> str:
        """Queue a transcript and return its id."""
        payload = await self._request("POST", "/transcript", json=self.submit_payload(audio_url))
        transcript_id = str(payload.get("id", "")).strip()
        if not transcript_id:
            raise VerbatimProviderError("AssemblyAI /transcript returned no id")
        return transcript_id

    async def poll(self, transcript_id: str) -> Mapping[str, Any]:
        """Poll until the transcript completes; bounded by ``poll_timeout_s``."""
        deadline = self._clock() + self._poll_timeout_s
        interval = self._initial_interval_s
        while True:
            payload = await self._request("GET", f"/transcript/{transcript_id}")
            status = str(payload.get("status", "")).lower()
            if status == TRANSCRIPT_COMPLETED:
                return payload
            if status == TRANSCRIPT_ERROR:
                raise VerbatimProviderError(
                    f"AssemblyAI could not transcribe {transcript_id}: "
                    f"{payload.get('error') or 'unknown error'}"
                )
            if self._clock() >= deadline:
                raise VerbatimTimeoutError(
                    f"transcript {transcript_id} not ready after {self._poll_timeout_s:.0f}s "
                    f"(status {status or 'unknown'})"
                )
            await self._sleep(interval)
            interval = min(max(interval * 2, self._initial_interval_s), self._max_interval_s)

    async def transcribe(
        self, audio: bytes, *, content_type: str = "audio/wav"
    ) -> TranscriptResult:
        """Upload, submit, poll and parse one turn (the worker's only entrypoint)."""
        audio_url = await self.upload(audio, content_type=content_type)
        transcript_id = await self.submit(audio_url)
        payload = await self.poll(transcript_id)
        return parse_transcript(payload, model=self.model)

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


def _detail(response: httpx.Response) -> str:
    """Best-effort provider message for a log line (never the audio)."""
    try:
        payload = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(payload, Mapping):
        for key in ("error", "detail"):
            if key in payload:
                return str(payload[key])[:200]
    return response.text[:200]


def parse_transcript(payload: Mapping[str, Any], *, model: str) -> TranscriptResult:
    """Normalise an AssemblyAI transcript object into :class:`TranscriptResult`.

    Words without timestamps are dropped (they cannot contribute to any metric);
    the rest keep the order the provider returned, with ``punctuated_word``
    preferred when present so the displayed verbatim reads naturally.
    """
    raw_words = payload.get("words") or []
    words: list[Word] = []
    for raw in raw_words:
        if not isinstance(raw, Mapping):
            continue
        start = raw.get("start")
        end = raw.get("end")
        text = str(raw.get("punctuated_word") or raw.get("text") or "").strip()
        if start is None or end is None or not text:
            continue
        confidence = raw.get("confidence")
        words.append(
            Word(
                text=text,
                start_ms=float(start),
                end_ms=float(end),
                confidence=float(confidence) if confidence is not None else None,
            )
        )
    audio_duration_s = payload.get("audio_duration")
    confidence = payload.get("confidence")
    return TranscriptResult(
        transcript_id=str(payload.get("id", "")),
        text=str(payload.get("text") or "").strip(),
        words=tuple(words),
        audio_duration_ms=float(audio_duration_s) * 1000.0 if audio_duration_s else 0.0,
        model=str(payload.get("speech_model_used") or model),
        language_code=(str(payload["language_code"]) if payload.get("language_code") else None),
        confidence=float(confidence) if confidence is not None else None,
    )


__all__ = [
    "ASSEMBLYAI_BASE_URL",
    "INITIAL_POLL_INTERVAL_S",
    "MAX_POLL_INTERVAL_S",
    "TRANSCRIPT_COMPLETED",
    "TRANSCRIPT_ERROR",
    "VERBATIM_PROFILE",
    "AssemblyAIClient",
    "TranscriptResult",
    "VerbatimTranscriber",
    "parse_transcript",
    "profile_config",
]
