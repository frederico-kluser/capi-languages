"""Per-turn fluency metrics over an AssemblyAI verbatim transcript (ROADMAP T4.2).

The metrics are *pure functions* of the word timestamps: no database, no clock, no
provider.  That is what makes the table tests in
``backend/tests_ext/test_verbatim.py`` meaningful and what lets
``eval/eval_verbatim.py`` import exactly the same implementation instead of a
second copy (T4.2, deliverable 5).

Definitions used here (they are the ones the golden set annotations assume):

* **words** — tokens that were actually spoken.  Non-speech tags such as
  ``[laughter]`` or ``(noise)`` occupy time but are not words.
* **wpm** — *speech rate*: words / total turn duration, pauses included.  The
  duration is the WAV length when the caller knows it (the worker does), so the
  leading and trailing silence of the turn count as speaking time.
* **articulation_rate** — words / articulation time, where articulation time is
  the turn duration minus every silence of at least :data:`RUN_BREAK_MS`
  (leading, trailing and mid-utterance).  This is the classic definition: it
  measures how fast the learner speaks *while* speaking.
* **mean_length_run** — mean number of words per phonetic run, a run being a
  stretch of speech not interrupted by a silence of :data:`RUN_BREAK_MS` or more
  (mean length of run, the fluency measure of K2 §2.3).
* **filler_count** — occurrences of the filler lexicon below, English *and*
  Brazilian Portuguese: a learner who code-switches ("tipo", "né") is *more*
  disfluent than the English-only count suggests, so both are counted and the
  Portuguese share is reported separately (``pb_filler_count``).
* **fillers/100 words** — ``filler_count / words * 100``; the metric of §4.
* **long pauses** — silences strictly longer than :data:`LONG_PAUSE_MS` between
  two spoken tokens (the ROADMAP's "pausas > 1 s").

The five columns of ``ep.utterances`` (``filler_count``, ``wpm``,
``articulation_rate``, ``mean_length_run``, ``long_pause_count``) come from
:meth:`FluencyMetrics.as_columns`; the rest travels in ``words_json``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

#: A silence strictly longer than this is a *long pause* (ROADMAP T4.2).
LONG_PAUSE_MS = 1_000.0

#: A silence at least this long ends a phonetic run (articulation rate and MLR).
#: 300 ms is the threshold used by the fluency literature the ROADMAP cites.
RUN_BREAK_MS = 300.0

#: Guard for the articulation denominator: never divide by a zero-length span.
MIN_ARTICULATION_MS = 1.0

#: Non-speech tags of the ASR: ``[laughter]``, ``(noise)``, ``<unk>``, ``music``.
_NON_SPEECH = re.compile(
    r"^(?:[\[(<][^\[\]()<>]*[\])>]|(?:laughter|noise|music|silence|inaudible|"
    r"unintelligible|applause|breath|cough))$",
    re.IGNORECASE,
)

#: A word: unicode letters/digits with an optional inner apostrophe (``I'll``).
_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)?", re.UNICODE)

#: Punctuation stripped from a token before the lexicon lookup (accents kept).
_STRIP = "\"'`´“”‘’.,;:!?…—–-()[]{}/\\|"

#: English fillers.  ``like`` is counted unconditionally: the golden-set
#: annotation (``eval/golden/manifest.yaml``) and the T1.2 evaluator count it the
#: same way, so precision and recall stay comparable.  ``you know`` and ``i mean``
#: are matched as token sequences.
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
#: Deliberately conservative: an English content word spelled the same way does
#: not enter this list (``AI`` is not ``aí``; hence the accent).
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

#: (tokens, language) pairs of the filler lexicon.  A language tag is ``en`` or ``pt``.
FILLER_LEXICON: tuple[tuple[tuple[str, ...], str], ...] = tuple(
    [(item, "en") for item in _EN_FILLERS] + [(item, "pt") for item in _PT_FILLERS]
)

#: Pre-computed key: surface form ("you know") -> language.
_LEXICON: dict[str, str] = {" ".join(tokens): language for tokens, language in FILLER_LEXICON}

#: Longest multi-word filler, for the greedy sequence scan.
_MAX_FILLER_TOKENS = max(len(tokens) for tokens, _ in FILLER_LEXICON)


class MetricsError(ValueError):
    """The words cannot be read as a timeline (negative or reversed timestamps)."""


@dataclass(frozen=True, slots=True)
class Word:
    """One transcribed word with its timestamps, in milliseconds."""

    text: str
    start_ms: float
    end_ms: float
    confidence: float | None = None

    @property
    def duration_ms(self) -> float:
        return max(self.end_ms - self.start_ms, 0.0)


@dataclass(frozen=True, slots=True)
class FillerHit:
    """One occurrence of a filler in the token stream."""

    surface: str
    language: str
    index: int


@dataclass(frozen=True, slots=True)
class FluencyMetrics:
    """The metrics of one learner turn (the shape of ``ep.utterances``)."""

    words: int
    fillers: int
    pb_fillers: int
    fillers_per_100_words: float
    wpm: float | None
    articulation_rate: float | None
    mean_length_run: float | None
    #: ``None`` when the word timeline could not be measured (no timings): the
    #: count is *not measured*, which is not the same as "zero long pauses".
    long_pause_count: int | None
    duration_ms: float
    speech_span_ms: float
    articulation_ms: float
    #: False when only the text + duration were available (no word timings).
    timings_measured: bool = True
    long_pauses_ms: tuple[float, ...] = ()
    pauses_ms: tuple[float, ...] = ()

    def as_columns(self) -> dict[str, float | int | None]:
        """The five ``ep.utterances`` columns (``Numeric(6, 2)`` safe)."""
        return {
            "filler_count": self.fillers,
            "wpm": _column(self.wpm),
            "articulation_rate": _column(self.articulation_rate),
            "mean_length_run": _column(self.mean_length_run),
            "long_pause_count": self.long_pause_count,
        }

    def as_dict(self) -> dict[str, Any]:
        """JSON-ready metrics for ``words_json``, SSE and the eval report."""
        return {
            "words": self.words,
            "fillers": self.fillers,
            "pb_fillers": self.pb_fillers,
            "fillers_per_100_words": self.fillers_per_100_words,
            "wpm": self.wpm,
            "articulation_rate": self.articulation_rate,
            "mean_length_run": self.mean_length_run,
            "long_pause_count": self.long_pause_count,
            "timings_measured": self.timings_measured,
            "long_pauses_ms": list(self.long_pauses_ms),
            "duration_ms": round(self.duration_ms, 1),
            "speech_span_ms": round(self.speech_span_ms, 1),
            "articulation_ms": round(self.articulation_ms, 1),
        }


def _column(value: float | None) -> float | None:
    """Round to the two decimals of ``Numeric(6, 2)`` without overflow."""
    if value is None:
        return None
    return max(-9999.99, min(9999.99, round(float(value), 2)))


def normalise_token(text: str) -> str:
    """Lowercase a token and strip the punctuation the ASR attaches to it."""
    return str(text or "").strip().strip(_STRIP).strip().lower()


def is_non_speech(text: str) -> bool:
    """True for ``[laughter]``-style tags, which occupy time but are not words."""
    return bool(_NON_SPEECH.match(str(text or "").strip()))


def tokenize(text: str) -> list[str]:
    """Split a transcript into normalised tokens (``Um, I was like, uh…``)."""
    return [token for token in (normalise_token(match) for match in _WORD.findall(text)) if token]


def filler_hits(tokens: Sequence[str]) -> list[FillerHit]:
    """Every filler occurrence in ``tokens``, longest surface form first."""
    normalised = [normalise_token(token) for token in tokens]
    hits: list[FillerHit] = []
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
        surface = " ".join(matched)
        hits.append(FillerHit(surface=surface, language=_LEXICON[surface], index=index))
        index += len(matched)
    return hits


def filler_counts(text_or_tokens: str | Sequence[str]) -> dict[str, int]:
    """Count filler occurrences by surface form (``{"um": 1, "like": 1}``).

    Accepts a transcript (what the T1.2 evaluator passes) or an already
    tokenised sequence (what the worker passes).
    """
    tokens = tokenize(text_or_tokens) if isinstance(text_or_tokens, str) else list(text_or_tokens)
    counts: dict[str, int] = {}
    for hit in filler_hits(tokens):
        counts[hit.surface] = counts.get(hit.surface, 0) + 1
    return counts


def filler_f1(predicted: Mapping[str, int], truth: Mapping[str, int]) -> float:
    """Harmonic mean of precision and recall over the filler counts.

    Multiset F1: a predicted count above the annotated one is a false positive,
    a predicted count below it is a false negative.  No hits at all is ``0.0``,
    which is what the golden-set gate of T4.2 compares with 0.7.
    """
    true_positives = sum(min(count, truth.get(surface, 0)) for surface, count in predicted.items())
    positives = sum(predicted.values())
    annotated = sum(truth.values())
    false_positives = positives - true_positives
    false_negatives = annotated - true_positives
    if true_positives <= 0:
        return 0.0
    precision = true_positives / (true_positives + false_positives)
    recall = true_positives / (true_positives + false_negatives)
    if precision + recall <= 0:
        return 0.0
    return 2 * precision * recall / (precision + recall)


@dataclass(frozen=True, slots=True)
class _TimedWord:
    text: str
    start_ms: float
    end_ms: float
    spoken: bool


def _timeline(words: Iterable[Word]) -> list[_TimedWord]:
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
    """Lengths (in words) of the phonetic runs of the turn."""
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


def compute_metrics(
    words: Sequence[Word] | None,
    *,
    duration_ms: float | None = None,
    text: str | None = None,
) -> FluencyMetrics:
    """Compute every metric of one turn from its word timestamps (pure).

    ``duration_ms`` is the turn's audio duration (the worker knows it from the
    WAV).  When it is omitted the first-word-to-last-word span is used, which is
    what the offline evaluator has.

    ``words=None`` is the *unmeasured timeline* path: the caller (a ``gpt-transcribe``
    turn without a ``whisper-1`` timing pass) still knows the transcript and the
    audio duration, so WPM and the filler counts are measured, while articulation
    rate, mean length of run and long pauses are reported as ``None`` — never
    invented.  An empty sequence keeps its original meaning ("timed transcript
    with zero words").
    """
    if words is None:
        return _unmeasured_timeline_metrics(duration_ms=duration_ms, text=text)
    timeline = _timeline(words)
    spoken = [word for word in timeline if word.spoken]
    word_count = len(spoken)
    if not timeline:
        return FluencyMetrics(
            words=0,
            fillers=0,
            pb_fillers=0,
            fillers_per_100_words=0.0,
            wpm=None,
            articulation_rate=None,
            mean_length_run=None,
        long_pause_count=0,
        duration_ms=max(float(duration_ms or 0.0), 0.0),
        speech_span_ms=0.0,
        articulation_ms=0.0,
        )
    span_ms = max(timeline[-1].end_ms - timeline[0].start_ms, 0.0)
    total_ms = float(duration_ms) if duration_ms and duration_ms > 0 else span_ms
    # A "pause" is the silence *between* two tokens: the leading and trailing
    # silence of the turn are silence for the articulation rate, but a learner who
    # starts late is not making a long pause inside the utterance.
    pauses = _mid_pauses(timeline)
    long_pauses = tuple(gap for gap in pauses if gap > LONG_PAUSE_MS)
    leading = timeline[0].start_ms
    trailing = max(total_ms - timeline[-1].end_ms, 0.0)
    articulation_ms = max(
        total_ms - leading - trailing - sum(gap for gap in pauses if gap >= RUN_BREAK_MS),
        MIN_ARTICULATION_MS,
    )

    hits = filler_hits([word.text for word in spoken])
    fillers = len(hits)
    pb_fillers = sum(1 for hit in hits if hit.language == "pt")

    wpm = word_count / (total_ms / 60_000.0) if word_count and total_ms > 0 else None
    articulation_rate = (
        word_count / (articulation_ms / 60_000.0)
        if word_count and total_ms > 0 and articulation_ms > MIN_ARTICULATION_MS
        else None
    )
    runs = _runs(timeline)
    mean_length_run = sum(runs) / len(runs) if runs else None

    return FluencyMetrics(
        words=word_count,
        fillers=fillers,
        pb_fillers=pb_fillers,
        fillers_per_100_words=round(fillers * 100.0 / word_count, 2) if word_count else 0.0,
        wpm=round(wpm, 2) if wpm is not None else None,
        articulation_rate=round(articulation_rate, 2) if articulation_rate is not None else None,
        mean_length_run=round(mean_length_run, 2) if mean_length_run is not None else None,
        long_pause_count=len(long_pauses),
        duration_ms=total_ms,
        speech_span_ms=span_ms,
        articulation_ms=articulation_ms,
        long_pauses_ms=long_pauses,
        pauses_ms=tuple(pauses),
    )


def _unmeasured_timeline_metrics(
    *, duration_ms: float | None, text: str | None
) -> FluencyMetrics:
    """Metrics that survive without word timings: WPM and fillers only."""
    tokens = [
        token for token in tokenize(str(text or "")) if not is_non_speech(token)
    ]
    word_count = len(tokens)
    total_ms = max(float(duration_ms or 0.0), 0.0)
    hits = filler_hits(tokens)
    fillers = len(hits)
    pb_fillers = sum(1 for hit in hits if hit.language == "pt")
    wpm = word_count / (total_ms / 60_000.0) if word_count and total_ms > 0 else None
    return FluencyMetrics(
        words=word_count,
        fillers=fillers,
        pb_fillers=pb_fillers,
        fillers_per_100_words=round(fillers * 100.0 / word_count, 2) if word_count else 0.0,
        wpm=round(wpm, 2) if wpm is not None else None,
        articulation_rate=None,
        mean_length_run=None,
        long_pause_count=None,
        duration_ms=total_ms,
        speech_span_ms=0.0,
        articulation_ms=0.0,
        timings_measured=False,
    )


def words_payload(
    words: Sequence[Word] | None,
    *,
    duration_ms: float | None = None,
    metrics: FluencyMetrics | None = None,
    provider: str = "",
    model: str = "",
) -> dict[str, Any]:
    """Shape ``ep.utterances.words_json``: the timestamps plus the derived metrics.

    The column is documented as "timestamps per word"; the metrics travel with
    them because they are computed from the same timings and the canonical schema
    has no separate JSON column for them (the five scalar columns are filled from
    :meth:`FluencyMetrics.as_columns`).
    """
    computed = metrics or compute_metrics(
        words, duration_ms=duration_ms, text=None if words is not None else ""
    )
    return {
        "provider": provider,
        "model": model,
        "audio_duration_ms": round(float(duration_ms or computed.duration_ms), 1),
        "timings_measured": computed.timings_measured,
        "metrics": computed.as_dict(),
        "words": [
            {
                "text": word.text,
                "start": round(float(word.start_ms), 1),
                "end": round(float(word.end_ms), 1),
                **({"confidence": round(float(word.confidence), 4)} if word.confidence is not None else {}),
            }
            for word in (words or ())
        ],
    }


__all__ = [
    "FILLER_LEXICON",
    "LONG_PAUSE_MS",
    "MIN_ARTICULATION_MS",
    "RUN_BREAK_MS",
    "FillerHit",
    "FluencyMetrics",
    "MetricsError",
    "Word",
    "compute_metrics",
    "filler_counts",
    "filler_f1",
    "filler_hits",
    "is_non_speech",
    "normalise_token",
    "tokenize",
    "words_payload",
]
