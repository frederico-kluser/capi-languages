"""Diarisation of an uploaded human conversation (ROADMAP §7 T7.5, §3.4 step 5).

A human conversation recording contains two or more voices.  The task requires
**"diarização + verbatim + CAPT só da sua voz"**: the provider splits the recording by
speaker, only the learner's segments are turned into citable turns and only those are
assessed by the CAPT track.  The other speaker's turns are kept as plain context.

The provider is AssemblyAI with ``speaker_labels: true`` — the same provider and
model profile as the T4.2 verbatim track, so the transcript the dossier quotes has the
same disfluency contract.  The client subclasses the canonical T4.2 client: the
upload/submit/poll/parse plumbing is reused verbatim, only the submit payload and the
segment parser differ.

The module also slices the conversation WAV by segment (standard library ``wave``),
so every learner turn is stored exactly like a voice turn:
``utterances/{user}/{session}/{utterance}.wav`` (§3.9).  Nothing here invents a
measurement: a segment without word timestamps gets its verbatim but no acoustic
metric.
"""

from __future__ import annotations

import io
import logging
import wave
from dataclasses import dataclass
from typing import Any, Protocol, cast

from app.ext.core.settings import ExtSettings
from app.ext.integrations.human.errors import HumanProviderError
from app.ext.verbatim.assemblyai import (
    AssemblyAIClient,
    TranscriptResult,
)
from app.ext.verbatim.metrics import Word

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DiarizedSegment:
    """One speaker segment of a human conversation (provider units normalised)."""

    speaker: str
    text: str
    start_ms: float
    end_ms: float
    words: tuple[Word, ...] = ()
    confidence: float | None = None

    @property
    def duration_ms(self) -> int:
        return max(0, int(round(self.end_ms - self.start_ms)))


@dataclass(frozen=True, slots=True)
class DiarizationResult:
    """The full diarisation of one recording."""

    segments: tuple[DiarizedSegment, ...]
    model: str
    audio_duration_ms: float = 0.0
    transcript_id: str = ""

    def speakers(self) -> tuple[str, ...]:
        return tuple(sorted({segment.speaker for segment in self.segments}))

    def totals_ms(self) -> dict[str, int]:
        """Speaking time per speaker label (used to guess the learner when not told)."""
        totals: dict[str, int] = {}
        for segment in self.segments:
            totals[segment.speaker] = totals.get(segment.speaker, 0) + segment.duration_ms
        return totals


class Diarizer(Protocol):
    """What the ingest worker needs from the provider (the fake implements it too)."""

    model: str
    provider: str

    async def diarize(
        self, audio: bytes, *, content_type: str = "audio/wav"
    ) -> DiarizationResult: ...

    async def aclose(self) -> None: ...


def parse_diarization(payload: dict[str, Any], *, model: str) -> DiarizationResult:
    """Normalise an AssemblyAI diarised transcript into ordered segments.

    The provider answers ``utterances`` (one per speaker segment) when
    ``speaker_labels`` is on; each entry carries its own word timestamps relative to
    the whole recording.  Entries without a usable span are dropped — they cannot be
    sliced nor quoted with a turn index.
    """
    raw_segments = payload.get("utterances")
    if not isinstance(raw_segments, list) or not raw_segments:
        raise HumanProviderError(
            "the provider returned no diarised utterances; the recording needs a "
            "speaker-labels transcript (T7.5)"
        )
    segments: list[DiarizedSegment] = []
    for index, raw in enumerate(raw_segments):
        if not isinstance(raw, dict):
            raise HumanProviderError(f"diarised utterance {index} is not an object")
        speaker = str(raw.get("speaker") or "").strip() or "A"
        text = str(raw.get("text") or "").strip()
        start = raw.get("start")
        end = raw.get("end")
        if not text or not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
            raise HumanProviderError(f"diarised utterance {index} has no text or no span")
        if float(end) <= float(start):
            raise HumanProviderError(f"diarised utterance {index} has an empty span")
        words: list[Word] = []
        for raw_word in raw.get("words") or ():
            if not isinstance(raw_word, dict):
                continue
            token = str(raw_word.get("punctuated_word") or raw_word.get("text") or "").strip()
            word_start = raw_word.get("start")
            word_end = raw_word.get("end")
            if (
                not token
                or not isinstance(word_start, (int, float))
                or not isinstance(word_end, (int, float))
            ):
                continue
            confidence = raw_word.get("confidence")
            words.append(
                Word(
                    text=token,
                    start_ms=float(word_start),
                    end_ms=float(word_end),
                    confidence=float(confidence) if isinstance(confidence, (int, float)) else None,
                )
            )
        confidence = raw.get("confidence")
        segments.append(
            DiarizedSegment(
                speaker=speaker,
                text=text,
                start_ms=float(start),
                end_ms=float(end),
                words=tuple(words),
                confidence=float(confidence) if isinstance(confidence, (int, float)) else None,
            )
        )
    segments.sort(key=lambda item: (item.start_ms, item.end_ms))
    audio_duration_s = payload.get("audio_duration")
    return DiarizationResult(
        segments=tuple(segments),
        model=str(payload.get("speech_model_used") or model),
        audio_duration_ms=float(audio_duration_s) * 1000.0
        if isinstance(audio_duration_s, (int, float))
        else 0.0,
        transcript_id=str(payload.get("id") or ""),
    )


class AssemblyAIDiarizer(AssemblyAIClient):
    """The T4.2 client with ``speaker_labels`` enabled (same profile, same contract)."""

    provider = "assemblyai"

    def submit_payload(self, audio_url: str) -> dict[str, Any]:
        payload = super().submit_payload(audio_url)
        payload["speaker_labels"] = True
        return payload

    async def diarize(self, audio: bytes, *, content_type: str = "audio/wav") -> DiarizationResult:
        """Upload, submit, poll and parse one diarised conversation."""
        audio_url = await self.upload(audio, content_type=content_type)
        transcript_id = await self.submit(audio_url)
        payload = dict(await self.poll(transcript_id))
        try:
            return parse_diarization(payload, model=self.model)
        except HumanProviderError:
            raise
        except Exception as error:  # noqa: BLE001 - any parser failure is a provider error
            raise HumanProviderError(f"could not read the diarised transcript: {error}") from error

    async def transcribe(  # noqa: D401 - inherited contract with a different payload
        self, audio: bytes, *, content_type: str = "audio/wav"
    ) -> TranscriptResult:
        """Unsupported: this client always diarises (use :meth:`diarize`)."""
        raise HumanProviderError(
            "AssemblyAIDiarizer cannot produce a single-speaker transcript; call diarize()"
        )


def build_diarizer(settings: ExtSettings | None = None, **kwargs: Any) -> Diarizer:
    """Build the real provider from the environment and ``providers.yaml``."""
    return cast(Diarizer, AssemblyAIDiarizer.from_settings(settings, **kwargs))


_diarizer: Diarizer | None = None


def get_diarizer() -> Diarizer:
    """Process-wide provider (the worker entrypoint uses it; tests override it)."""
    global _diarizer
    if _diarizer is None:
        _diarizer = build_diarizer()
    return _diarizer


def set_diarizer(diarizer: Diarizer | None) -> None:
    """Override the process-wide provider (tests and the worker entrypoint)."""
    global _diarizer
    _diarizer = diarizer


def speaker_durations(result: DiarizationResult) -> dict[str, int]:
    """Speaking time per speaker label, descending (the dominant speaker first)."""
    totals = result.totals_ms()
    return dict(sorted(totals.items(), key=lambda item: (-item[1], item[0])))


def select_learner_speaker(result: DiarizationResult, preferred: str | None = None) -> str:
    """The learner's diarisation label: the declared one, else the dominant voice.

    Diarisation labels are anonymous (A, B, …): the upload form may name the learner's
    label; when it does not, the speaker with the longest total speaking time is
    assumed to be the learner because it is a personal practice conversation.  The
    manifest records the guess so the learner can correct it on a re-upload.
    """
    labels = result.speakers()
    if not labels:
        raise HumanProviderError("the diarisation produced no speaker")
    wanted = str(preferred or "").strip()
    if wanted:
        if wanted not in labels:
            raise HumanProviderError(
                f"learner_speaker {wanted!r} is not one of the diarised speakers {list(labels)}"
            )
        return wanted
    totals = speaker_durations(result)
    return next(iter(totals)) if totals else labels[0]


def wav_slice(data: bytes, start_ms: float, end_ms: float) -> bytes:
    """Cut one PCM16 WAV segment without re-encoding (standard library only).

    The stored conversation is the ADR-006 audit format (16 kHz, mono, PCM16), so a
    byte-range slice is an exact excerpt: no resampling, no quality loss and no
    timing shift.  The span is clamped to the recording and frame-aligned.
    """
    if not data:
        raise HumanProviderError("cannot slice an empty recording")
    try:
        with wave.open(io.BytesIO(data), "rb") as source:
            frames = source.getnframes()
            rate = source.getframerate()
            params = (
                source.getnchannels(),
                source.getsampwidth(),
                rate,
            )
            if rate <= 0:
                raise HumanProviderError("the recording has no sample rate")
            start_frame = max(0, int(round(float(start_ms) * rate / 1000.0)))
            end_frame = min(frames, int(round(float(end_ms) * rate / 1000.0)))
            if end_frame <= start_frame:
                raise HumanProviderError(
                    f"segment {start_ms:.0f}–{end_ms:.0f} ms is outside the recording"
                )
            source.setpos(start_frame)
            excerpt = source.readframes(end_frame - start_frame)
    except wave.Error as error:
        raise HumanProviderError(f"the recording is not a readable WAV: {error}") from error
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as target:
        target.setnchannels(params[0])
        target.setsampwidth(params[1])
        target.setframerate(params[2])
        target.writeframes(excerpt)
    return buffer.getvalue()


__all__ = [
    "AssemblyAIDiarizer",
    "DiarizationResult",
    "DiarizedSegment",
    "Diarizer",
    "build_diarizer",
    "get_diarizer",
    "parse_diarization",
    "select_learner_speaker",
    "set_diarizer",
    "speaker_durations",
    "wav_slice",
]
