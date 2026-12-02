"""Offline provider of the verbatim track (ROADMAP T4.2; the suite's only one).

``backend/tests_ext`` never reaches AssemblyAI: every test injects
:class:`FakeTranscriber`, which records the bytes it was given and replays a
scripted :class:`~app.ext.verbatim.assemblyai.TranscriptResult`.  The words are
derived from a plain sentence by :func:`transcript_from_text`, so a test can write

    FakeTranscriber(transcript_from_text("Um, I was like, uh, thinking."))

and then assert the metrics the worker persisted (fillers, WPM, runs) against
numbers it can compute by hand from the fixed timing grid below.
"""

from __future__ import annotations

from collections.abc import Sequence

from app.ext.verbatim.assemblyai import TranscriptResult
from app.ext.verbatim.metrics import Word, tokenize

#: Timing grid of :func:`transcript_from_text`: one word every ``WORD_STEP_MS``.
WORD_STEP_MS = 200.0

#: Spoken length of each generated word (the rest of the step is the gap).
WORD_SPOKEN_MS = 150.0


def transcript_from_text(
    text: str,
    *,
    duration_ms: float | None = None,
    model: str = "assemblyai-stt-3-7",
    transcript_id: str = "tr_fake",
    language_code: str | None = "en",
    confidence: float | None = 0.95,
    with_words: bool = True,
) -> TranscriptResult:
    """Build a transcript whose words sit on a deterministic 200 ms grid.

    ``with_words=False`` scripts the OpenAI path after the ``whisper-1`` window
    (or a failed timing pass): the text is unchanged and ``words`` is ``None``,
    so the metrics exercise the *not measured* timeline branch.
    """
    tokens = tokenize(text)
    words: tuple[Word, ...] | None = (
        tuple(
            Word(
                text=token,
                start_ms=index * WORD_STEP_MS,
                end_ms=index * WORD_STEP_MS + WORD_SPOKEN_MS,
                confidence=confidence,
            )
            for index, token in enumerate(tokens)
        )
        if with_words
        else None
    )
    span = words[-1].end_ms if words else 0.0
    return TranscriptResult(
        transcript_id=transcript_id,
        text=text,
        words=words,
        audio_duration_ms=float(duration_ms if duration_ms is not None else span),
        model=model,
        language_code=language_code,
        confidence=confidence,
    )


class FakeTranscriber:
    """Scripted :class:`~app.ext.verbatim.assemblyai.VerbatimTranscriber`."""

    provider = "assemblyai"

    def __init__(
        self,
        results: Sequence[TranscriptResult] | TranscriptResult | None = None,
        *,
        model: str = "assemblyai-stt-3-7",
        provider: str = "assemblyai",
    ) -> None:
        if results is None:
            self._results: list[TranscriptResult] = []
        elif isinstance(results, TranscriptResult):
            self._results = [results]
        else:
            self._results = list(results)
        self.model = model
        self.provider = provider
        self.calls: list[bytes] = []
        self.closed = 0

    @property
    def call_count(self) -> int:
        return len(self.calls)

    async def transcribe(self, audio: bytes, *, content_type: str = "audio/wav") -> TranscriptResult:
        self.calls.append(audio)
        if self._results:
            return self._results.pop(0)
        return transcript_from_text("", model=self.model, transcript_id="tr_empty")

    async def aclose(self) -> None:
        self.closed += 1


__all__ = ["WORD_SPOKEN_MS", "WORD_STEP_MS", "FakeTranscriber", "transcript_from_text"]
