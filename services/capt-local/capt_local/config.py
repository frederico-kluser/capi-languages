"""Environment contract of the offline CAPT service (ROADMAP §3.9, T6.4).

The service is optional and disabled by default in the backend (``capt_local``
flag).  Everything it needs travels in the environment, like the voice-engine:
the same image must run on a laptop and in a container.

No threshold, price or model id is "tuning" of the product: the model id is the
donor's published default, and the mispronunciation floor mirrors the documented
Azure rule (``MISPRONUNCIATION_THRESHOLD = 60`` of T5.1) proposed for
``config/flags.yaml`` in ``.work/roadmap/T6.4.md``.  Every one of them can be
overridden from the environment.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

#: Audio contract of ADR-006: WAV PCM16, 16 kHz, mono.
DEFAULT_SAMPLE_RATE = 16_000

#: The donor's published phoneme model (SpeaKoach ``config.py``, MIT).  The model
#: card licenses the weights under Apache-2.0; they are never versioned here.
DEFAULT_MODEL_ID = "facebook/wav2vec2-lv-60-espeak-cv-ft"

#: Default ceiling for one upload: 90 s of PCM16/16 kHz/mono is ~2.9 MB.
DEFAULT_MAX_AUDIO_BYTES = 10 * 1024 * 1024

#: One sentence of expected text (the scripted take); guards the request body.
MAX_EXPECTED_TEXT_CHARS = 6_000

#: A phoneme below this mean GOP score (0–100) is reported as a mispronunciation,
#: the same documented floor the Azure path uses (T5.1 proposal to flags.yaml).
DEFAULT_MISPRONUNCIATION_BELOW = 60.0


def _text(env: Mapping[str, str], name: str, default: str) -> str:
    return str(env.get(name, "")).strip() or default


def _number(env: Mapping[str, str], name: str, default: float) -> float:
    raw = str(env.get(name, "")).strip()
    if not raw:
        return float(default)
    try:
        return float(raw)
    except ValueError:
        return float(default)


@dataclass(frozen=True, slots=True)
class Settings:
    """Everything the service reads from the environment."""

    #: HF id of the CTC phoneme model (weights downloaded on first real request).
    model_id: str = DEFAULT_MODEL_ID
    #: ``cpu`` is the documented path (no GPU required, ROADMAP §7 T6.4).
    device: str = "cpu"
    #: espeak-ng language for the expected G2P (the model label space is espeak IPA).
    language: str = "en-us"
    #: Optional shared token: when set, ``/assess`` requires ``X-Service-Token``.
    service_token: str = ""
    #: ADR-006 sample rate; a recording at another rate is rejected, not resampled.
    sample_rate: int = DEFAULT_SAMPLE_RATE
    max_audio_bytes: int = DEFAULT_MAX_AUDIO_BYTES
    #: HF cache directory for the weights (empty = the HuggingFace default).
    model_cache_dir: str = ""
    #: Documented floor of the mispronunciation flag (T5.1 proposal to flags.yaml).
    mispronunciation_below: float = DEFAULT_MISPRONUNCIATION_BELOW
    #: Host/port of the standalone server (``capt-local`` entrypoint).
    host: str = "127.0.0.1"
    port: int = 8100

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        source = os.environ if env is None else env
        return cls(
            model_id=_text(source, "EP_CAPT_LOCAL_MODEL", DEFAULT_MODEL_ID),
            device=_text(source, "EP_CAPT_LOCAL_DEVICE", "cpu"),
            language=_text(source, "EP_CAPT_LOCAL_LANGUAGE", "en-us"),
            service_token=_text(source, "EP_CAPT_LOCAL_SERVICE_TOKEN", ""),
            sample_rate=int(_number(source, "EP_CAPT_LOCAL_SAMPLE_RATE", DEFAULT_SAMPLE_RATE)),
            max_audio_bytes=int(
                _number(source, "EP_CAPT_LOCAL_MAX_AUDIO_BYTES", DEFAULT_MAX_AUDIO_BYTES)
            ),
            model_cache_dir=_text(source, "EP_CAPT_LOCAL_MODEL_CACHE_DIR", ""),
            mispronunciation_below=_number(
                source, "EP_CAPT_LOCAL_MISPRONUNCIATION_BELOW", DEFAULT_MISPRONUNCIATION_BELOW
            ),
            host=_text(source, "EP_CAPT_LOCAL_HOST", "127.0.0.1"),
            port=int(_number(source, "EP_CAPT_LOCAL_PORT", 8100)),
        )


@dataclass(frozen=True, slots=True)
class Weight:
    """One artifact the real-audio path needs, its license and its cost."""

    name: str
    license: str
    size: str
    required: bool
    note: str


#: What real audio needs (T0.3 §4.3): the answer the service gives an operator.
WEIGHTS: tuple[Weight, ...] = (
    Weight(
        name=DEFAULT_MODEL_ID,
        license="Apache-2.0",
        size="~1.2 GB",
        required=True,
        note="CTC phoneme model (espeak IPA label space); downloaded on the first request",
    ),
    Weight(
        name="espeak-ng",
        license="GPL-3.0-or-later",
        size="~10 MB (system package)",
        required=True,
        note="G2P whose IPA label space matches the model; never bundled as a wheel",
    ),
    Weight(
        name="phonemizer",
        license="GPL-3.0-or-later",
        size="~0.2 MB",
        required=True,
        note="Python wrapper around espeak-ng (installed by requirements.txt)",
    ),
    Weight(
        name="torch + transformers",
        license="BSD-3-Clause / Apache-2.0",
        size="~1.5 GB (CPU wheels)",
        required=True,
        note="inference only; CPU is enough (ROADMAP §7 T6.4)",
    ),
)


def weights_summary() -> list[dict[str, object]]:
    """JSON form of :data:`WEIGHTS` (the ``/health`` contract)."""
    return [
        {
            "name": weight.name,
            "license": weight.license,
            "size": weight.size,
            "required": weight.required,
            "note": weight.note,
        }
        for weight in WEIGHTS
    ]


__all__ = [
    "DEFAULT_MAX_AUDIO_BYTES",
    "DEFAULT_MISPRONUNCIATION_BELOW",
    "DEFAULT_MODEL_ID",
    "DEFAULT_SAMPLE_RATE",
    "MAX_EXPECTED_TEXT_CHARS",
    "Settings",
    "WEIGHTS",
    "Weight",
    "weights_summary",
]
