"""Offline fixtures of the closed-loop E2E (ROADMAP §7 T9.1).

Everything here is deterministic and network-free:

* :func:`wav_bytes` — a valid ADR-006 WAV (PCM16 · 16 kHz · mono) for the turn
  audio; the same bytes pass ``app.ext.verbatim.storage.validate_wav``, so the
  real store/worker path is exercised;
* :func:`golden_session` — the v2 session fixture of the synthesizer golden set
  (``eval/golden/synthesizer/sessions/phonetic_standup.json``, T6.3), the known
  error the loop must repair;
* :func:`azure_payload` — the raw short-audio payload Azure returns, with the
  measured pronunciation deviations of one turn;
* :class:`ScriptedAzureClient` — the real ``AzureSpeechClient`` planning/transport
  contract with the HTTP request replaced by the scripted payload (no respx, no
  socket);
* :func:`review_capt_evidence` — the canonical ``acoustic_evidence`` of one take,
  fed to the T6.2 rubric to turn the oral review into an objective FSRS rating.

The optional golden audio is *not* here: ``--live`` resolves the recordings of
``eval/golden/manifest.yaml`` from ``--audio-root`` and refuses cleanly when they
are missing (the H1 human blocker).
"""

from __future__ import annotations

import copy
import io
import json
import wave
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.ext.capt.azure import (
    AzureSpeechClient,
    CaptConfig,
    PlannedRequest,
    check_recognition,
)

ROOT = Path(__file__).resolve().parents[2]

#: Golden-set v2 session of T6.3: the conversation with the measured PB→EN errors.
GOLDEN_SESSION = ROOT / "eval" / "golden" / "synthesizer" / "sessions" / "phonetic_standup.json"

#: ``eval/golden/manifest.yaml``: the audio golden set (recordings are the H1 blocker).
GOLDEN_MANIFEST = ROOT / "eval" / "golden" / "manifest.yaml"

USER_ID = 7

#: Frozen instant of the whole scenario (UTC, §4.3/ADR-006).
NOW = datetime(2026, 12, 2, 15, 0, tzinfo=UTC)

LEARNER = "learner"
TUTOR = "tutor"

#: Word offsets of the scripted Azure payload (one word every 400 ms).
WORD_STEP_MS = 400
WORD_DURATION_MS = 360

#: The Azure CAPT engine is kept for forks; the canonical profile is
#: ``provider: none`` (plan BYOK §0.5).  The offline E2E exercises the CAPT path of
#: the roadmap, so it installs the fork profile explicitly (a no-op for prod code:
#: the canonical catalogue stays disabled).
FORK_CAPT_PROFILE: dict[str, Any] = {
    "provider": "azure-speech",
    "region": "brazilsouth",
    "params": {
        "granularity": "phoneme",
        "phoneme_alphabet": "IPA",
        "prosody": True,
        "miscue": True,
        "nbest_phonemes": 5,
        "prosody_locale": "en-US",
    },
    "cost_usd_per_hour": {"base": 1.0, "prosody": 0.3},
    "free_hours_per_month": 5,
}


def install_fork_capt_profile() -> None:
    """Teach ``ext_config`` the fork CAPT profile for the offline E2E run.

    The E2E script drives the real CAPT worker and take path, which a single-tenant
    deployment no longer enables; the fork profile is what those steps exercise.
    """
    from app.ext.core import config as ext_config

    canonical = copy.deepcopy(ext_config.providers())
    canonical["profiles"]["capt_primary"] = copy.deepcopy(FORK_CAPT_PROFILE)
    real_read_yaml = ext_config.read_yaml
    real_profile_flags = ext_config.profile_flags

    def read_yaml(relative_path: str) -> dict[str, Any]:
        if relative_path == "config/providers.yaml":
            return copy.deepcopy(canonical)
        return real_read_yaml(relative_path)

    def profile_flags(name: str | None = None) -> dict[str, Any]:
        data = dict(real_profile_flags(name))
        data.update({"capt_primary": True, "capt_cefr": False, "capt_local": False})
        data.setdefault("azure_tier", "S0")
        return data

    ext_config.read_yaml = read_yaml
    ext_config.profile_flags = profile_flags
    ext_config.clear_config_cache()


# --------------------------------------------------------------------------- #
# Golden session
# --------------------------------------------------------------------------- #
def golden_session(path: Path | None = None) -> dict[str, Any]:
    """The v2 golden session document (session, utterances, annotated deviations)."""
    source = path or GOLDEN_SESSION
    if not source.is_file():
        raise FileNotFoundError(f"missing golden session fixture {source} (T6.3)")
    return json.loads(source.read_text(encoding="utf-8"))


def learner_turns(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The learner utterances of the golden session, in turn order."""
    return [turn for turn in document["utterances"] if turn["speaker"] == LEARNER]


def deviations_of(document: Mapping[str, Any], utterance_id: str) -> list[dict[str, Any]]:
    """The annotated acoustic deviations of one golden utterance (T5.1 shape)."""
    for entry in document.get("acoustic_evidence", []):
        if str(entry.get("utterance_id")) == str(utterance_id):
            return list(entry.get("deviations") or [])
    return []


# --------------------------------------------------------------------------- #
# Audio
# --------------------------------------------------------------------------- #
def wav_bytes(duration_ms: int = 3000, *, sample_rate: int = 16_000) -> bytes:
    """A valid WAV (PCM16 · 16 kHz · mono) of ``duration_ms`` milliseconds."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(sample_rate)
        writer.writeframes(b"\x10\x00" * int(sample_rate * duration_ms / 1000))
    return buffer.getvalue()


# --------------------------------------------------------------------------- #
# Scripted Azure CAPT payload (raw REST shape, no HTTP)
# --------------------------------------------------------------------------- #
def azure_payload(
    reference_text: str,
    deviations: list[dict[str, Any]] | None = None,
    *,
    accuracy: float = 88.0,
) -> dict[str, Any]:
    """One raw Azure assessment payload carrying the given measured deviations.

    Each deviation is ``{"taxonomy", "word", "expected_ipa", "heard_ipa", "score",
    "rule"}`` as the golden session annotates it.  The payload reproduces the REST
    flattened shape (``NBest[0].Words[]`` with phonemes/n-best) so the real
    normaliser and the taxonomy mapper classify it exactly as they classify Azure's.
    """
    measured = {str(item["word"]).casefold(): item for item in (deviations or [])}
    words = [token for token in reference_text.replace(",", " ").replace(".", " ").split() if token]
    nbest_words: list[dict[str, Any]] = []
    for index, word in enumerate(words):
        key = word.casefold().strip(".,;:!?\"'")
        entry: dict[str, Any] = {
            "Word": word,
            "Offset": index * WORD_STEP_MS * 10_000,
            "Duration": WORD_DURATION_MS * 10_000,
            "AccuracyScore": 95.0,
            "ErrorType": "None",
        }
        deviation = measured.get(key)
        if deviation is not None:
            expected = str(deviation.get("expected_ipa") or "")
            heard = str(deviation.get("heard_ipa") or "")
            score = float(deviation.get("score") or 45.0)
            entry["AccuracyScore"] = min(55.0, score)
            entry["ErrorType"] = "Mispronunciation"
            entry["Phonemes"] = [
                {
                    "Phoneme": expected,
                    "AccuracyScore": score,
                    "NBestPhonemes": [
                        {"Phoneme": heard, "Score": 100.0 - score},
                        {"Phoneme": expected, "Score": score},
                    ],
                }
            ]
        nbest_words.append(entry)
    return {
        "RecognitionStatus": "Success",
        "Offset": 0,
        "Duration": len(words) * WORD_STEP_MS * 10_000,
        "DisplayText": reference_text,
        "NBest": [
            {
                "Confidence": 0.93,
                "Lexical": reference_text.casefold().rstrip("."),
                "Display": reference_text,
                "AccuracyScore": accuracy,
                "FluencyScore": 88.0,
                "ProsodyScore": 81.0,
                "CompletenessScore": 100.0,
                "PronScore": 80.0,
                "Words": nbest_words,
            }
        ],
    }


class ScriptedAzureClient(AzureSpeechClient):
    """The real CAPT client with the HTTP request replaced by a scripted payload.

    The whole planning pipeline (locale passes of ADR-019, segmentation, miscue,
    prosody, normalisation) runs unchanged; only ``_request`` is answered from
    ``payloads``, keyed by the reference text of the turn.  No socket is opened.
    """

    def __init__(self, payloads: Mapping[str, Mapping[str, Any]]) -> None:
        super().__init__(
            api_key="test-key",
            config=CaptConfig.from_settings(),
            clock=lambda: 0.0,
        )
        self.payloads = {str(key): dict(value) for key, value in payloads.items()}
        self.requests_seen: list[PlannedRequest] = []
        self.closed = 0

    async def _request(self, request: PlannedRequest) -> Mapping[str, Any]:
        self.requests_seen.append(request)
        payload = self.payloads.get(request.reference_text)
        if payload is None:
            raise AssertionError(
                f"the E2E scripted no CAPT payload for reference {request.reference_text!r}"
            )
        return check_recognition(payload)

    async def aclose(self) -> None:
        self.closed += 1


# --------------------------------------------------------------------------- #
# Review take evidence (T6.2 rubric input)
# --------------------------------------------------------------------------- #
def review_capt_evidence(
    reference_text: str,
    *,
    accuracy: float = 95.0,
    prosody: float = 90.0,
    deviation: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The canonical ``acoustic_evidence`` of one take (scripted, no provider)."""
    words: list[dict[str, Any]] = []
    for index, word in enumerate(reference_text.split()):
        words.append(
            {
                "word": word.strip(".,;:!?"),
                "accuracy_score": accuracy,
                "error_type": "none",
                "offset_ms": index * WORD_STEP_MS,
                "duration_ms": WORD_DURATION_MS,
                "phonemes": [],
            }
        )
    return {
        "engine": "azure",
        "utterance_id": "00000000-0000-4000-8000-000000000000",
        "mode": "scripted",
        "reference_text": reference_text,
        "audio_duration_ms": len(words) * WORD_STEP_MS,
        "overall": {
            "accuracy_score": accuracy,
            "prosody_score": prosody,
            "pron_score": accuracy,
            "fluency_score": 88.0,
        },
        "prosody": {"unexpected_break": False, "missing_break": False, "monotone": False},
        "words": words,
        "deviations": [dict(deviation)] if deviation else [],
    }


__all__ = [
    "GOLDEN_MANIFEST",
    "GOLDEN_SESSION",
    "LEARNER",
    "NOW",
    "ROOT",
    "TUTOR",
    "USER_ID",
    "ScriptedAzureClient",
    "azure_payload",
    "deviations_of",
    "golden_session",
    "learner_turns",
    "review_capt_evidence",
    "wav_bytes",
]
