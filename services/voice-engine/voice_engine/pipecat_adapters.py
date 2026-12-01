"""Real provider adapters, imported lazily (ROADMAP T3.3, §2.3).

Every class here imports its SDK **inside** ``__init__`` and raises
:class:`voice_engine.errors.EngineDependencyError` with the install hint when the
wheel is missing, so:

* ``import voice_engine`` and the whole offline test suite work on a machine that
  has neither Pipecat nor LiveKit installed (T3.3 constraint);
* a misconfigured worker fails at start-up, with a message that names the file
  to install, instead of leaking ``ModuleNotFoundError`` into a live room.

The wire contracts implemented here were checked against the published sources
on 01/12/2026 (see ``.work/roadmap/T3.3.md``): Silero VAD and Smart Turn come
from Pipecat, Deepgram Flux and Cartesia Sonic from their HTTP/WebSocket APIs.
They are **not** exercised by the offline suite: the fakes of ``tests/fakes.py``
stand in for them, and a real room is needed to validate them (see the runbook).
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import AsyncIterator, Mapping
from typing import Any

from voice_engine.adapters import AudioChunk, AudioFrame
from voice_engine.config import Settings
from voice_engine.errors import EngineDependencyError

logger = logging.getLogger(__name__)

INSTALL_HINT = (
    "install the worker dependencies: `pip install -r services/voice-engine/requirements.txt` "
    "(pipecat-ai, livekit-agents, livekit-api)"
)

#: Cartesia dialect of the ROADMAP: 16 kHz PCM16 in base64 SSE events.
CARTESIA_SSE_HEADERS = {"Content-Type": "application/json", "Cartesia-Version": "2025-04-16"}

#: Deepgram Flux endpoint (streaming, per §R1 the model id is ``flux-general-en``).
DEEPGRAM_FLUX_URL = "wss://api.deepgram.com/v1/listen"


class SileroVAD:
    """Silero VAD through Pipecat's ONNX analyzer (local, never billed).

    ``SileroVADAnalyzer.voice_confidence(buffer)`` scores a window of
    ``num_frames_required()`` samples, so frames are accumulated until the
    analyzer has a full window; the mean of the accumulated probabilities is
    returned, which is what the gate thresholds on.
    """

    def __init__(self, *, sample_rate: int = 16_000, confidence: float = 0.5) -> None:
        try:
            from pipecat.audio.vad.silero import SileroVADAnalyzer
            from pipecat.audio.vad.vad_analyzer import VADParams
        except ImportError as error:  # pragma: no cover - depends on the image
            raise EngineDependencyError(f"Pipecat is required for Silero VAD; {INSTALL_HINT}") from error
        self._analyzer = SileroVADAnalyzer(
            sample_rate=sample_rate, params=VADParams(confidence=confidence)
        )
        self._window_bytes = int(self._analyzer.num_frames_required()) * 2
        self._buffer = bytearray()
        self._last = 0.0

    async def speech_probability(self, frame: AudioFrame) -> float:  # pragma: no cover - SDK
        self._buffer.extend(frame.data)
        while len(self._buffer) >= self._window_bytes:
            window = bytes(self._buffer[: self._window_bytes])
            del self._buffer[: self._window_bytes]
            self._last = float(self._analyzer.voice_confidence(window))
        return self._last


class DeepgramFluxSTT:
    """Deepgram Flux streaming STT (dialogue only, never evidence — T4.2 owns that).

    The stream is opened per turn (:meth:`start`), fed **only** frames the local
    VAD gate forwarded, and finalized into the best transcript of the turn.  The
    ``audio_ms`` counter is what the T2.3 ledger bills.
    """

    profile = "stt_stream"
    provider = "deepgram"

    def __init__(self, *, api_key: str, model: str, sample_rate: int = 16_000) -> None:
        if not api_key:
            raise EngineDependencyError("DEEPGRAM_API_KEY is required for the streaming STT")
        try:
            import websockets  # noqa: F401 - only to fail early with a clear message
        except ImportError as error:  # pragma: no cover - depends on the image
            raise EngineDependencyError(
                f"`websockets` is required for Deepgram Flux; {INSTALL_HINT}"
            ) from error
        self.model = model
        self._api_key = api_key
        self._sample_rate = sample_rate
        self._socket: Any = None
        self._transcript: list[str] = []
        self._audio_ms = 0.0

    async def start(self) -> None:  # pragma: no cover - network
        import websockets

        query = (
            f"?model={self.model}&encoding=linear16&sample_rate={self._sample_rate}"
            "&channels=1&interim_results=true&endpointing=false"
        )
        self._socket = await websockets.connect(
            f"{DEEPGRAM_FLUX_URL}{query}",
            additional_headers={"Authorization": f"Token {self._api_key}"},
        )
        self._transcript = []
        self._audio_ms = 0.0

    async def push(self, frame: AudioFrame) -> None:  # pragma: no cover - network
        if self._socket is None:
            await self.start()
        await self._socket.send(frame.data)
        self._audio_ms += frame.duration_ms
        async for message in self._drain():
            self._assign(message)

    async def _drain(self) -> AsyncIterator[Mapping[str, Any]]:  # pragma: no cover - network
        import asyncio

        while True:
            try:
                raw = await asyncio.wait_for(self._socket.recv(), timeout=0.001)
            except TimeoutError:
                return
            except Exception:  # noqa: BLE001 - a closed socket ends the drain
                return
            if isinstance(raw, bytes):
                return
            try:
                yield json.loads(raw)
            except ValueError:
                return

    def _assign(self, message: Mapping[str, Any]) -> None:  # pragma: no cover - network
        if message.get("type") not in {"Results", "Transcript"}:
            return
        alternatives = (message.get("channel") or {}).get("alternatives") or []
        if not alternatives:
            return
        text = str(alternatives[0].get("transcript", "")).strip()
        if text and message.get("is_final", True):
            self._transcript.append(text)

    async def finalize(self) -> str:  # pragma: no cover - network
        if self._socket is not None:
            try:
                await self._socket.send(json.dumps({"type": "Finalize"}))
            finally:
                await self._socket.close()
                self._socket = None
        return " ".join(part for part in self._transcript if part).strip()

    @property
    def audio_ms(self) -> float:
        return self._audio_ms

    async def aclose(self) -> None:  # pragma: no cover - network
        await self.finalize()


class CartesiaTTS:
    """Cartesia Sonic streaming TTS (HTTP SSE, base64 PCM16 chunks).

    The ROADMAP bills TTS per character, so :class:`CartesiaTTS` only streams and
    returns audio; ``SpeechOutput`` counts the characters it asked for.
    """

    profile = "tts_reference"
    provider = "cartesia"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        voice: str = "",
        sample_rate: int = 16_000,
        url: str = "https://api.cartesia.ai/tts/sse",
        transport: Any = None,
    ) -> None:
        if not api_key:
            raise EngineDependencyError("CARTESIA_API_KEY is required for the TTS")
        try:
            import httpx
        except ImportError as error:  # pragma: no cover - httpx is a hard dependency
            raise EngineDependencyError("httpx is required for the TTS") from error
        self.model = model
        self._voice = voice
        self._sample_rate = sample_rate
        self._url = url
        self._client = httpx.AsyncClient(
            timeout=30.0, transport=transport, headers={"X-API-Key": api_key}
        )

    async def stream(self, text: str) -> AsyncIterator[AudioChunk]:  # pragma: no cover - network
        payload = {
            "model_id": self.model,
            "transcript": text,
            "voice": {"mode": "id", "id": self._voice},
            "language": "en",
            "output_format": {
                "container": "raw",
                "encoding": "pcm_s16le",
                "sample_rate": self._sample_rate,
            },
        }
        async with self._client.stream(
            "POST", self._url, json=payload, headers=CARTESIA_SSE_HEADERS
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                event = line[len("data:") :].strip()
                if not event or event == "[DONE]":
                    continue
                try:
                    parsed = json.loads(event)
                except ValueError:
                    continue
                audio = parsed.get("data") or parsed.get("audio")
                if audio:
                    yield AudioChunk(
                        data=base64.b64decode(audio), sample_rate=self._sample_rate
                    )

    async def aclose(self) -> None:  # pragma: no cover - network
        await self._client.aclose()


class SmartTurnDetector:
    """Pipecat Smart Turn v3.2 end-of-turn detector (semantic completion).

    ``analyzer.append_audio(buffer, is_speech)`` feeds the model;
    :meth:`turn_complete` asks for the current prediction and reports it as a
    probability.  When the model is unavailable the pipeline degrades to the
    silence policy of :class:`voice_engine.turn.TurnPolicy` (``None``).
    """

    def __init__(self, *, sample_rate: int = 16_000) -> None:
        try:
            from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import (
                LocalSmartTurnAnalyzerV3,
            )
        except ImportError as error:  # pragma: no cover - depends on the image
            raise EngineDependencyError(
                f"Pipecat Smart Turn is required for semantic end-of-turn; {INSTALL_HINT}"
            ) from error
        self._analyzer = LocalSmartTurnAnalyzerV3(sample_rate=sample_rate)

    def push_audio(self, frame: AudioFrame, *, is_speech: bool) -> None:  # pragma: no cover
        self._analyzer.append_audio(frame.data, is_speech)

    async def turn_complete(
        self, *, transcript: str, silence_ms: float
    ) -> float | None:  # pragma: no cover - SDK
        state, metrics = await self._analyzer.analyze_end_of_turn()
        if metrics is not None and getattr(metrics, "is_complete", False):
            return 1.0
        probability = getattr(metrics, "probability", None)
        return float(probability) if probability is not None else None


def build_detector(settings: Settings) -> SmartTurnDetector | None:
    """Build the real end-of-turn detector, or ``None`` to use silence only."""
    try:
        return SmartTurnDetector(sample_rate=settings.sample_rate)
    except EngineDependencyError:
        logger.warning("semantic turn detection unavailable: using the silence policy")
        return None


__all__ = [
    "CARTESIA_SSE_HEADERS",
    "CartesiaTTS",
    "DEEPGRAM_FLUX_URL",
    "DeepgramFluxSTT",
    "INSTALL_HINT",
    "SileroVAD",
    "SmartTurnDetector",
    "build_detector",
]
