"""Per-round metrics of the 4/3/2 (ROADMAP T5.3, canonical T4.2 definitions).

The voice-engine copy is exercised with the *same* table cases as
``backend/tests_ext/test_verbatim.py``: if the two implementations drift, one of
the two suites fails.  The constants are asserted against the canonical values too.
"""

from __future__ import annotations

import pytest

from voice_engine.flows.fluency_metrics import (
    FILLER_LEXICON,
    LONG_PAUSE_MS,
    MIN_ARTICULATION_MS,
    RUN_BREAK_MS,
    MetricsError,
    TimedWord,
    compute_round_metrics,
    filler_hits,
    is_non_speech,
    normalise_token,
    tokenize,
)


def _words(*triples: tuple[str, float, float]) -> list[TimedWord]:
    return [TimedWord(text, start, end) for text, start, end in triples]


def test_the_constants_are_the_canonical_ones() -> None:
    # backend/app/ext/verbatim/metrics.py: LONG_PAUSE_MS = 1000, RUN_BREAK_MS = 300.
    assert LONG_PAUSE_MS == pytest.approx(1000.0)
    assert RUN_BREAK_MS == pytest.approx(300.0)
    assert MIN_ARTICULATION_MS == pytest.approx(1.0)
    surfaces = {" ".join(tokens) for tokens, _ in FILLER_LEXICON}
    assert {"um", "uh", "like", "you know", "i mean", "tipo", "né"} <= surfaces


def test_wpm_counts_the_whole_round_and_articulation_rate_only_the_speech() -> None:
    words = _words(
        ("one", 0, 200),
        ("two", 400, 600),
        ("three", 800, 1000),
        ("four", 1200, 1400),
        ("five", 1600, 1800),
    )
    metrics = compute_round_metrics(words, duration_ms=3000)

    assert metrics.words == 5
    assert metrics.wpm == pytest.approx(100.0)  # 5 words in 3 s
    # 3000 ms - 1200 ms of trailing silence; the 200 ms gaps are not pauses.
    assert metrics.articulation_ms == pytest.approx(1800.0)
    assert metrics.articulation_rate == pytest.approx(166.67, abs=0.01)
    assert metrics.mean_length_run == pytest.approx(5.0)
    assert metrics.long_pause_count == 0


def test_a_pause_over_one_second_is_a_long_pause_and_breaks_the_run() -> None:
    words = _words(
        ("so", 0, 200),
        ("yeah", 400, 600),
        ("tomorrow", 2000, 2200),
        ("morning", 2400, 2600),
    )
    metrics = compute_round_metrics(words)

    assert metrics.long_pause_count == 1
    assert metrics.long_pauses_ms == (pytest.approx(1400.0),)
    assert metrics.mean_length_run == pytest.approx(2.0), "two runs of two words"


def test_a_pause_between_300ms_and_1s_breaks_the_run_but_is_not_long() -> None:
    words = _words(("a", 0, 200), ("b", 200 + RUN_BREAK_MS, 200 + RUN_BREAK_MS + 200))
    metrics = compute_round_metrics(words)

    assert 200 + RUN_BREAK_MS < LONG_PAUSE_MS
    assert metrics.long_pause_count == 0
    assert metrics.mean_length_run == pytest.approx(1.0)
    assert metrics.articulation_ms == pytest.approx(400.0), "the 300 ms gap is excluded"


def test_non_speech_tokens_occupy_time_but_are_not_words() -> None:
    words = _words(
        ("um", 0, 150),
        ("[laughter]", 150, 650),
        ("so", 650, 800),
    )
    metrics = compute_round_metrics(words)

    assert metrics.words == 2
    assert metrics.fillers == 1
    assert metrics.mean_length_run == pytest.approx(1.0), "[laughter] does not join words"


def test_portuguese_fillers_are_counted_and_reported_separately() -> None:
    words = _words(
        ("i", 0, 100),
        ("was", 100, 300),
        ("tipo", 300, 500),
        ("thinking", 500, 800),
        ("about", 800, 1000),
        ("né", 1000, 1200),
        ("the", 1200, 1300),
        ("deadline", 1300, 1600),
    )
    metrics = compute_round_metrics(words, duration_ms=4000)

    assert metrics.words == 8
    assert metrics.fillers == 2, "tipo and né are fillers"
    assert metrics.pb_fillers == 2
    assert metrics.fillers_per_100_words == pytest.approx(25.0)
    assert filler_hits(["i", "was", "tipo", "né"]) == ["pt", "pt"]


def test_multiword_fillers_and_fillers_per_100_words() -> None:
    text = "you know I mean it is fine"
    words = [
        TimedWord(token, index * 200.0, index * 200.0 + 180.0)
        for index, token in enumerate(tokenize(text))
    ]
    metrics = compute_round_metrics(words, duration_ms=6000)

    assert metrics.words == 7
    assert metrics.fillers == 2
    assert metrics.fillers_per_100_words == pytest.approx(28.57, abs=0.01)


def test_the_protocol_round_length_is_the_wpm_denominator() -> None:
    # A 4-minute delivery of 400 words is 100 wpm; the same content in the 2-minute
    # round 3 is 200 wpm — which is exactly the comparison the screen shows.
    words = [
        TimedWord("word", index * 200.0, index * 200.0 + 180.0)
        for index in range(400)
    ]
    round_one = compute_round_metrics(words, duration_ms=240_000)
    round_three = compute_round_metrics(words, duration_ms=120_000)

    assert round_one.wpm == pytest.approx(100.0)
    assert round_three.wpm == pytest.approx(200.0)


def test_an_empty_or_zero_length_round_has_no_rate() -> None:
    empty = compute_round_metrics([])
    assert empty.words == 0
    assert empty.wpm is None and empty.articulation_rate is None
    assert empty.mean_length_run is None and empty.fillers_per_100_words == 0.0

    zero = compute_round_metrics([TimedWord("hi", 0, 0)])
    assert zero.wpm is None and zero.articulation_rate is None
    assert zero.mean_length_run == pytest.approx(1.0)


def test_overlapping_timestamps_are_clamped_into_a_monotonic_timeline() -> None:
    words = _words(("a", 0, 500), ("b", 100, 600), ("c", 200, 700))
    metrics = compute_round_metrics(words)

    assert metrics.words == 3
    assert metrics.long_pause_count == 0


def test_negative_timestamps_are_rejected() -> None:
    with pytest.raises(MetricsError):
        compute_round_metrics([TimedWord("a", -1, 100)])


def test_token_helpers_match_the_canonical_contract() -> None:
    assert normalise_token('"Um,"') == "um"
    assert is_non_speech("[laughter]") is True
    assert is_non_speech("deadline") is False
    assert tokenize("Um, I was like, uh…") == ["um", "i", "was", "like", "uh"]


def test_the_payload_is_json_ready_and_keeps_the_table_columns() -> None:
    metrics = compute_round_metrics(_words(("one", 0, 200)), duration_ms=1000)
    payload = metrics.as_payload()

    assert payload["words"] == 1
    assert payload["wpm"] == pytest.approx(60.0)
    assert set(payload) == {
        "words",
        "fillers",
        "pb_fillers",
        "fillers_per_100_words",
        "wpm",
        "articulation_rate",
        "mean_length_run",
        "long_pause_count",
        "duration_ms",
    }
