"""Offline diarisation provider of the human-conversation path (ROADMAP T7.5).

The suite never calls AssemblyAI: every test injects :class:`FakeDiarizer`, which
records the bytes it was given and replays a scripted
:class:`~app.ext.integrations.human.diarization.DiarizationResult`.  The fake lives in
the production package for the same reason as
:mod:`app.ext.verbatim.fakes`: it is the only provider the tests use, and it must
implement the same protocol as the real client.
"""

from __future__ import annotations

from collections.abc import Sequence

from app.ext.integrations.human.diarization import DiarizationResult, DiarizedSegment
from app.ext.verbatim.metrics import Word, tokenize

#: Timing grid of :func:`words_for` (matches the T4.2 fake for easy assertions).
WORD_STEP_MS = 200.0

#: Spoken length of each generated word.
WORD_SPOKEN_MS = 150.0


def words_for(text: str, *, start_ms: float = 0.0) -> tuple[Word, ...]:
    """A deterministic word timeline inside one segment (200 ms grid)."""
    return tuple(
        Word(
            text=token,
            start_ms=start_ms + index * WORD_STEP_MS,
            end_ms=start_ms + index * WORD_STEP_MS + WORD_SPOKEN_MS,
            confidence=0.95,
        )
        for index, token in enumerate(tokenize(text))
    )


def diarized(
    segments: Sequence[tuple[str, str, float, float]],
    *,
    model: str = "assemblyai-stt-3-7",
    audio_duration_ms: float | None = None,
    with_words: bool = True,
) -> DiarizationResult:
    """Build a diarisation from ``(speaker, text, start_ms, end_ms)`` tuples."""
    built = tuple(
        DiarizedSegment(
            speaker=speaker,
            text=text,
            start_ms=float(start_ms),
            end_ms=float(end_ms),
            words=words_for(text, start_ms=float(start_ms)) if with_words else (),
        )
        for speaker, text, start_ms, end_ms in segments
    )
    end = max((segment.end_ms for segment in built), default=0.0)
    return DiarizationResult(
        segments=built,
        model=model,
        audio_duration_ms=float(audio_duration_ms if audio_duration_ms is not None else end),
        transcript_id="tr_diarized",
    )


class FakeDiarizer:
    """Scripted :class:`~app.ext.integrations.human.diarization.Diarizer`."""

    provider = "assemblyai"

    def __init__(
        self,
        results: Sequence[DiarizationResult] | DiarizationResult | None = None,
        *,
        model: str = "assemblyai-stt-3-7",
        error: Exception | None = None,
    ) -> None:
        if results is None:
            self._results: list[DiarizationResult] = []
        elif isinstance(results, DiarizationResult):
            self._results = [results]
        else:
            self._results = list(results)
        self.model = model
        self.error = error
        self.calls: list[bytes] = []
        self.closed = 0

    @property
    def call_count(self) -> int:
        return len(self.calls)

    async def diarize(self, audio: bytes, *, content_type: str = "audio/wav") -> DiarizationResult:
        self.calls.append(audio)
        if self.error is not None:
            raise self.error
        if self._results:
            return self._results.pop(0)
        return diarized(())

    async def aclose(self) -> None:
        self.closed += 1


__all__ = ["FakeDiarizer", "WORD_SPOKEN_MS", "WORD_STEP_MS", "diarized", "words_for"]
