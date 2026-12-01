"""Per-round fluency metrics of the modified 4/3/2 (ROADMAP T5.3).

The canonical implementation is ``backend/app/ext/verbatim/metrics.py`` (T4.2):
the *T4.2 fork* records each learning round as one WAV and the backend computes
the five ``ep.utterances`` columns from its word timestamps.  The voice engine
cannot import that module — it is a different image, the backend package is not a
dependency of this service, and the ROADMAP keeps the audit off the voice path
(§3.1 principle 3) — so the definitions are **copied** here with the same
constants and the same arithmetic.  ``tests/test_flows_metrics.py`` replays the
table cases of ``backend/tests_ext/test_verbatim.py`` so the two copies cannot
drift silently; a change must land in both files.

Definitions (identical to the canonical module):

* **words** — tokens actually spoken; ``[laughter]``-style tags occupy time but
  are not words; fillers **are** words (the ROADMAP counts ``um/uh`` as words in
  WPM and separately as fillers).
* **wpm** — words / total round duration, pauses included.  For a 4/3/2 round the
  denominator is the protocol's round length (4/3/2 or 3/2/1 minutes), so the
  comparison across rounds measures how much content fits the *same* task under
  decreasing time.
* **articulation_rate** — words / (duration − every silence ≥ 300 ms).
* **mean_length_run (MLR)** — mean words per phonetic run, a run being a stretch
  of speech not interrupted by a silence of 300 ms or more.
* **fillers/100 words** — filler_count / words * 100, English **and** Brazilian
  Portuguese fillers (``tipo``, ``né``…), because code-switching is disfluency.
* **long pauses** — silences strictly longer than 1000 ms between two words.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

#: A silence strictly longer than this is a long pause (canonical: 1000 ms).
LONG_PAUSE_MS = 1_000.0

#: A silence at least this long ends a phonetic run (canonical: 300 ms).
RUN_BREAK_MS = 300.0

#: Guard for the articulation denominator (never divide by zero).
MIN_ARTICULATION_MS = 1.0

#: Non-speech tags of the ASR (``[laughter]``, ``(noise)``, ``<unk>``, ``music``).
_NON_SPEECH = re.compile(
    r"^(?:[\[(<][^\[\]()<>]*[\])>]|(?:laughter|noise|music|silence|inaudible|"
    r"unintelligible|applause|breath|cough))$",
    re.IGNORECASE,
)

#: A word: unicode letters/digits with an optional inner apostrophe (``I'll``).
_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)?", re.UNICODE)

#: Punctuation stripped from a token before the lexicon lookup (accents kept).
_STRIP = "\"'`´“”‘’.,;:!?…—–-()[]{}/\\|"

#: English fillers; ``you know`` and ``i mean`` are matched as token sequences.
_EN_FILLERS: tuple[tuple[str, ...], ...] = (
    ("um",),
    ("uh",),
    ("er",),
    ("erm",),
    ("ah",),
    ("hmm",),
    ("mm",),
    ("mhm",),
    ("like",),
    ("you", "know"),
    ("i", "mean"),
)

#: Brazilian Portuguese fillers that show up when the learner code-switches.
_PT_FILLERS: tuple[tuple[str, ...], ...] = (
    ("né",),
    ("ne",),
    ("tipo",),
    ("aí",),
    ("então",),
    ("entao",),
    ("hum",),
    ("hã",),
    ("ahn",),
    ("eh",),
)

#: ``(tokens, language)`` pairs of the filler lexicon (``en`` or ``pt``).
FILLER_LEXICON: tuple[tuple[tuple[str, ...], str], ...] = tuple(
    [(item, "en") for item in _EN_FILLERS] + [(item, "pt") for item in _PT_FILLERS]
)

_LEXICON: dict[str, str] = {" ".join(tokens): language for tokens, language in FILLER_LEXICON}
_MAX_FILLER_TOKENS = max(len(tokens) for tokens, _ in FILLER_LEXICON)


class MetricsError(ValueError):
    """The words cannot be read as a timeline (negative timestamps)."""


@dataclass(frozen=True, slots=True)
class TimedWord:
    """One transcribed word with its timestamps, in milliseconds."""

    text: str
    start_ms: float
    end_ms: float
    confidence: float | None = None

    @property
    def duration_ms(self) -> float:
        return max(self.end_ms - self.start_ms, 0.0)


@dataclass(frozen=True, slots=True)
class RoundMetrics:
    """The fluency metrics of one 4/3/2 round (the table the screen shows)."""

    words: int
    fillers: int
    pb_fillers: int
    fillers_per_100_words: float
    wpm: float | None
    articulation_rate: float | None
    mean_length_run: float | None
    long_pause_count: int
    long_pauses_ms: tuple[float, ...]
    duration_ms: float
    speech_span_ms: float
    articulation_ms: float

    def as_payload(self) -> dict[str, Any]:
        """JSON-ready metrics for the room data message and the summary."""
        return {
            "words": self.words,
            "fillers": self.fillers,
            "pb_fillers": self.pb_fillers,
            "fillers_per_100_words": self.fillers_per_100_words,
            "wpm": self.wpm,
            "articulation_rate": self.articulation_rate,
            "mean_length_run": self.mean_length_run,
            "long_pause_count": self.long_pause_count,
            "duration_ms": round(self.duration_ms, 1),
        }


@dataclass(frozen=True, slots=True)
class _TimedWord:
    text: str
    start_ms: float
    end_ms: float
    spoken: bool


def normalise_token(text: str) -> str:
    """Lowercase a token and strip the punctuation the ASR attaches to it."""
    return str(text or "").strip().strip(_STRIP).strip().lower()


def is_non_speech(text: str) -> bool:
    """True for ``[laughter]``-style tags, which occupy time but are not words."""
    return bool(_NON_SPEECH.match(str(text or "").strip()))


def tokenize(text: str) -> list[str]:
    """Split a transcript into normalised tokens (``Um, I was like, uh…``)."""
    return [token for token in (normalise_token(match) for match in _WORD.findall(text)) if token]


def filler_hits(tokens: Sequence[str]) -> list[str]:
    """Every filler occurrence in ``tokens``, longest surface form first."""
    normalised = [normalise_token(token) for token in tokens]
    hits: list[str] = []
    index = 0
    while index < len(normalised):
        matched: tuple[str, ...] | None = None
        for size in range(min(_MAX_FILLER_TOKENS, len(normalised) - index), 0, -1):
            candidate = tuple(normalised[index : index + size])
            if " ".join(candidate) in _LEXICON:
                matched = candidate
                break
        if matched is None:
            index += 1
            continue
        hits.append(_LEXICON[" ".join(matched)])
        index += len(matched)
    return hits


def _timeline(words: Iterable[TimedWord]) -> list[_TimedWord]:
    """Clamp the words into a monotonic timeline (the ASR may overlap them)."""
    timeline: list[_TimedWord] = []
    previous_end = 0.0
    for word in words:
        start = float(word.start_ms)
        end = float(word.end_ms)
        if start < 0 or end < 0:
            raise MetricsError(f"negative timestamp on {word.text!r}: {start}..{end}")
        start = max(start, previous_end)
        end = max(end, start)
        timeline.append(
            _TimedWord(
                text=word.text,
                start_ms=start,
                end_ms=end,
                spoken=not is_non_speech(word.text),
            )
        )
        previous_end = end
    return timeline


def _mid_pauses(timeline: Sequence[_TimedWord]) -> list[float]:
    """Silences between two consecutive tokens, in milliseconds."""
    pauses: list[float] = []
    for previous, current in zip(timeline, timeline[1:], strict=False):
        gap = current.start_ms - previous.end_ms
        if gap > 0:
            pauses.append(gap)
    return pauses


def _runs(timeline: Sequence[_TimedWord]) -> list[int]:
    """Lengths (in words) of the phonetic runs of the round."""
    runs: list[int] = []
    last_end: float | None = None
    for word in timeline:
        if not word.spoken:
            continue
        if last_end is not None and word.start_ms - last_end >= RUN_BREAK_MS:
            runs.append(0)
        if not runs:
            runs.append(0)
        runs[-1] += 1
        last_end = word.end_ms
    return runs


def compute_round_metrics(
    words: Sequence[TimedWord], *, duration_ms: float | None = None
) -> RoundMetrics:
    """Compute every metric of one round from its word timestamps (pure).

    ``duration_ms`` is the round length (the protocol's 4/3/2 or 3/2/1 minutes by
    default, as the driver passes it).  When omitted the first-to-last-word span
    is used, which is what the offline tests and the summary fallback have.
    """
    timeline = _timeline(words)
    spoken = [word for word in timeline if word.spoken]
    word_count = len(spoken)
    if not timeline:
        return RoundMetrics(
            words=0,
            fillers=0,
            pb_fillers=0,
            fillers_per_100_words=0.0,
            wpm=None,
            articulation_rate=None,
            mean_length_run=None,
            long_pause_count=0,
            long_pauses_ms=(),
            duration_ms=max(float(duration_ms or 0.0), 0.0),
            speech_span_ms=0.0,
            articulation_ms=0.0,
        )
    span_ms = max(timeline[-1].end_ms - timeline[0].start_ms, 0.0)
    total_ms = float(duration_ms) if duration_ms and duration_ms > 0 else span_ms
    pauses = _mid_pauses(timeline)
    long_pauses = tuple(gap for gap in pauses if gap > LONG_PAUSE_MS)
    leading = timeline[0].start_ms
    trailing = max(total_ms - timeline[-1].end_ms, 0.0)
    articulation_ms = max(
        total_ms - leading - trailing - sum(gap for gap in pauses if gap >= RUN_BREAK_MS),
        MIN_ARTICULATION_MS,
    )

    hit_languages = filler_hits([word.text for word in spoken])
    fillers = len(hit_languages)
    pb_fillers = sum(1 for language in hit_languages if language == "pt")

    wpm = word_count / (total_ms / 60_000.0) if word_count and total_ms > 0 else None
    articulation_rate = (
        word_count / (articulation_ms / 60_000.0)
        if word_count and total_ms > 0 and articulation_ms > MIN_ARTICULATION_MS
        else None
    )
    runs = _runs(timeline)
    mean_length_run = sum(runs) / len(runs) if runs else None

    return RoundMetrics(
        words=word_count,
        fillers=fillers,
        pb_fillers=pb_fillers,
        fillers_per_100_words=round(fillers * 100.0 / word_count, 2) if word_count else 0.0,
        wpm=round(wpm, 2) if wpm is not None else None,
        articulation_rate=round(articulation_rate, 2) if articulation_rate is not None else None,
        mean_length_run=round(mean_length_run, 2) if mean_length_run is not None else None,
        long_pause_count=len(long_pauses),
        long_pauses_ms=long_pauses,
        duration_ms=total_ms,
        speech_span_ms=span_ms,
        articulation_ms=articulation_ms,
    )


__all__ = [
    "FILLER_LEXICON",
    "LONG_PAUSE_MS",
    "MIN_ARTICULATION_MS",
    "RUN_BREAK_MS",
    "MetricsError",
    "RoundMetrics",
    "TimedWord",
    "compute_round_metrics",
    "filler_hits",
    "is_non_speech",
    "normalise_token",
    "tokenize",
]
