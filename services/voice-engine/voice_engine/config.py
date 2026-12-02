"""Environment contract of the voice-engine worker (ROADMAP T3.3, §3.9).

The worker runs as a LiveKit Agent in ``us-east`` (§2.4) and is configured
exclusively from the environment: the same image must serve a laptop pointing at
LiveKit Cloud and the deployed agent.  Nothing here hardcodes a model id or a
price — model ids travel in the ``GET /internal/sessions/{id}/context`` answer
(they are generated from ``config/providers.yaml``), and the keys are only read
to build the provider adapters.

The tuning knobs (``EP_VAD_*``, ``EP_*_ENDPOINT_MS``, …) are the numbers the
T3.3 acceptance criteria measure.  They live here, with the defaults the
`ROADMAP` implies, and are proposed for ``config/flags.yaml`` in
``.work/roadmap/T3.3.md``.

The BYOK release adds two seams: ``EP_VOICE_ENGINE`` (``auto``/``live``/
``realtime``/``cascade``, §4 of ``.work/byok-implementation-plan.md``) chooses
which full-duplex engine ``select_engine`` prefers, and an empty
``OPENAI_API_KEY``/``OPENROUTER_API_KEY`` lets the worker resolve the keys from
the backend BYOK store (``GET /internal/providers/keys``) instead of requiring
them in this environment; neither value is ever logged.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

#: Audio contract of ADR-006: WAV PCM16, 16 kHz, mono.
DEFAULT_SAMPLE_RATE = 16_000
DEFAULT_NUM_CHANNELS = 1

#: ``GOAL`` is rendered in the tail; the backend owns that value (T3.3 context).
_PROVIDERS_RELATIVE = Path("config") / "providers.yaml"


def _text(env: Mapping[str, str], name: str, default: str) -> str:
    return str(env.get(name, "")).strip() or default


def _number(
    env: Mapping[str, str],
    name: str,
    default: float,
    *,
    minimum: float = 0.0,
    integer: bool = False,
) -> float | int:
    raw = str(env.get(name, "")).strip()
    if not raw:
        return int(default) if integer else float(default)
    try:
        value = float(raw)
    except ValueError:
        return int(default) if integer else float(default)
    value = max(value, minimum)
    return int(value) if integer else value


def repo_root() -> Path | None:
    """Repository root of this checkout, or ``None`` in a bare container image."""
    current = Path(__file__).resolve()
    for parent in current.parents:
        if (parent / "ROADMAP.md").is_file():
            return parent
    return None


@dataclass(frozen=True)
class Settings:
    """Everything the worker needs to run one session."""

    # -- backend (/internal) -------------------------------------------------
    backend_url: str = "http://backend:8000"
    service_token: str = "dev-service-token"  # noqa: S105 - local dev default
    http_timeout_s: float = 10.0

    # -- LiveKit -------------------------------------------------------------
    livekit_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: str = ""
    livekit_agent_name: str = "ep-voice-engine"

    # -- providers -----------------------------------------------------------
    deepgram_api_key: str = ""
    cartesia_api_key: str = ""
    openrouter_api_key: str = ""
    openai_api_key: str = ""
    openrouter_base_url: str = ""
    openai_base_url: str = ""
    providers_config: str = ""

    # -- audio ---------------------------------------------------------------
    sample_rate: int = DEFAULT_SAMPLE_RATE
    num_channels: int = DEFAULT_NUM_CHANNELS

    # -- local VAD gate (never send silence to the paid STT) -----------------
    vad_threshold: float = 0.5
    vad_preroll_frames: int = 4
    vad_min_speech_frames: int = 3

    # -- end of turn (hesitation pauses do not end the turn) ------------------
    endpoint_min_silence_ms: float = 350.0
    hesitation_ms: float = 2000.0
    hard_endpoint_ms: float = 3500.0
    semantic_turn_threshold: float = 0.5
    max_turn_ms: float = 120_000.0

    # -- speech output -------------------------------------------------------
    tts_sentence_max_chars: int = 240
    tts_buffer_chunks: int = 32

    # -- mode B (Realtime, T4.1) ---------------------------------------------
    #: WebSocket handshake budget of `{OPENAI_BASE_URL}/realtime`.
    realtime_connect_timeout_s: float = 8.0
    #: Optional voice of the `realtime` output (`providers.yaml` wins when empty).
    realtime_voice: str = ""
    #: Optional input-audio transcription model; without it Mode B has no display
    #: text for the learner's side (the evidence is T4.2's verbatim pass anyway).
    realtime_transcription_model: str = ""
    #: Appendix A.1b override (`content/prompts/realtime_variant.txt` by default).
    realtime_prompt: str = ""
    #: End a Mode B session whose room is gone and whose conversation is idle.
    #: 0 disables the watchdog (the LiveKit job lifecycle ends the session).
    realtime_idle_timeout_s: float = 0.0

    # -- engine selection (BYOK plan §4) -------------------------------------
    #: `auto` follows the `realtime.api` field of providers.yaml; `live`,
    #: `realtime` and `cascade` force one engine (operator escape hatch).
    voice_engine: str = "auto"

    # -- run -----------------------------------------------------------------
    max_turns: int = 0
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """Build the settings from ``env`` (defaults to ``os.environ``)."""
        source: Mapping[str, str] = os.environ if env is None else env
        config = _text(source, "EP_PROVIDERS_CONFIG", "")
        if not config:
            root = repo_root()
            if root is not None and (root / _PROVIDERS_RELATIVE).is_file():
                config = str(root / _PROVIDERS_RELATIVE)
        return cls(
            backend_url=_text(source, "EP_BACKEND_INTERNAL_URL", cls.backend_url),
            service_token=_text(source, "EP_SERVICE_TOKEN", cls.service_token),
            http_timeout_s=float(_number(source, "EP_HTTP_TIMEOUT_S", 10.0, minimum=0.1)),
            livekit_url=_text(source, "LIVEKIT_URL", ""),
            livekit_api_key=_text(source, "LIVEKIT_API_KEY", ""),
            livekit_api_secret=_text(source, "LIVEKIT_API_SECRET", ""),
            livekit_agent_name=_text(source, "LIVEKIT_AGENT_NAME", cls.livekit_agent_name),
            deepgram_api_key=_text(source, "DEEPGRAM_API_KEY", ""),
            cartesia_api_key=_text(source, "CARTESIA_API_KEY", ""),
            openrouter_api_key=_text(source, "OPENROUTER_API_KEY", ""),
            openai_api_key=_text(source, "OPENAI_API_KEY", ""),
            openrouter_base_url=_text(source, "OPENROUTER_BASE_URL", ""),
            openai_base_url=_text(source, "OPENAI_BASE_URL", ""),
            providers_config=config,
            sample_rate=int(_number(source, "EP_AUDIO_SAMPLE_RATE", DEFAULT_SAMPLE_RATE, minimum=8000)),
            num_channels=int(_number(source, "EP_AUDIO_CHANNELS", DEFAULT_NUM_CHANNELS, minimum=1)),
            vad_threshold=float(_number(source, "EP_VAD_THRESHOLD", 0.5, minimum=0.0)),
            vad_preroll_frames=int(_number(source, "EP_VAD_PREROLL_FRAMES", 4, minimum=0, integer=True)),
            vad_min_speech_frames=int(
                _number(source, "EP_VAD_MIN_SPEECH_FRAMES", 3, minimum=1, integer=True)
            ),
            endpoint_min_silence_ms=float(
                _number(source, "EP_ENDPOINT_MIN_SILENCE_MS", 350.0, minimum=50.0)
            ),
            hesitation_ms=float(_number(source, "EP_HESITATION_MS", 2000.0, minimum=0.0)),
            hard_endpoint_ms=float(
                _number(source, "EP_HARD_ENDPOINT_MS", 3500.0, minimum=500.0)
            ),
            semantic_turn_threshold=float(
                _number(source, "EP_SEMANTIC_TURN_THRESHOLD", 0.5, minimum=0.0)
            ),
            max_turn_ms=float(_number(source, "EP_MAX_TURN_MS", 120_000.0, minimum=1000.0)),
            tts_sentence_max_chars=int(
                _number(source, "EP_TTS_SENTENCE_MAX_CHARS", 240, minimum=40, integer=True)
            ),
            tts_buffer_chunks=int(
                _number(source, "EP_TTS_BUFFER_CHUNKS", 32, minimum=1, integer=True)
            ),
            realtime_connect_timeout_s=float(
                _number(source, "EP_REALTIME_CONNECT_TIMEOUT_S", 8.0, minimum=1.0)
            ),
            realtime_voice=_text(source, "EP_REALTIME_VOICE", ""),
            realtime_transcription_model=_text(source, "EP_REALTIME_TRANSCRIPTION_MODEL", ""),
            realtime_prompt=_text(source, "EP_REALTIME_PROMPT", ""),
            realtime_idle_timeout_s=float(
                _number(source, "EP_REALTIME_IDLE_TIMEOUT_S", 0.0, minimum=0.0)
            ),
            voice_engine=_text(source, "EP_VOICE_ENGINE", cls.voice_engine).lower(),
            max_turns=int(_number(source, "EP_MAX_TURNS", 0, minimum=0, integer=True)),
            log_level=_text(source, "EP_LOG_LEVEL", "INFO").upper(),
        )

    # -- derived -------------------------------------------------------------
    @property
    def has_backend(self) -> bool:
        return bool(self.backend_url and self.service_token)

    @property
    def has_livekit(self) -> bool:
        return bool(self.livekit_url and self.livekit_api_key and self.livekit_api_secret)

    @property
    def has_llm(self) -> bool:
        return bool(self.openrouter_api_key or self.openai_api_key)

    @property
    def has_realtime(self) -> bool:
        """Mode B needs the direct OpenAI key (ADR-009: it never leaves the worker)."""
        return bool(self.openai_api_key)

    def providers_path(self) -> Path | None:
        """Path of ``config/providers.yaml``, when this image carries it."""
        if not self.providers_config:
            return None
        path = Path(self.providers_config)
        return path if path.is_file() else None

    def validate(self) -> None:
        """Fail fast on an invalid tuning combination (called by the entrypoint)."""
        if self.hard_endpoint_ms <= self.endpoint_min_silence_ms:
            raise ValueError(
                "EP_HARD_ENDPOINT_MS must be greater than EP_ENDPOINT_MIN_SILENCE_MS"
            )
        if self.hard_endpoint_ms <= self.hesitation_ms:
            raise ValueError(
                "EP_HARD_ENDPOINT_MS must be greater than EP_HESITATION_MS, otherwise a "
                "hesitation pause would end the turn (T3.3 acceptance)"
            )


__all__ = ["DEFAULT_NUM_CHANNELS", "DEFAULT_SAMPLE_RATE", "Settings", "repo_root"]
