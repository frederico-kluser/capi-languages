"""The production ``RoundVerbatim`` of the 4/3/2 (ROADMAP T5.3, seam §3.7).

The runtime asks for the verbatim of the turn the fork just cut; the production
adapter reads it from ``GET /internal/sessions/{id}/utterances/{turn_index}``
through the backend client.  Two rules are asserted here and in the backend
suite:

* a transcribed turn maps to a :class:`RoundTranscript` with the literal text and
  the word timestamps — the evidence of the round metrics;
* a missing row (404 while the asynchronous cut/upload lands) or a row the T4.2
  worker has not transcribed yet (``verbatim_pending``) maps to ``None``: the
  round is shown as pending, never with invented numbers.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

import pytest

from voice_engine.errors import BackendError, SessionNotFound
from voice_engine.flows.verbatim import (
    BackendRoundVerbatim,
    transcript_from_payload,
)

SESSION = "8d1c0a2e-4f3b-4a5c-9d6e-7f8091a2b3c4"


class FakeVerbatimBackend:
    """The one backend call the adapter needs, recorded instead of sent."""

    def __init__(
        self,
        payload: Mapping[str, Any] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.payload = dict(payload or {})
        self.error = error
        self.calls: list[tuple[str, int, str]] = []

    async def get_utterance_verbatim(
        self, session_id: str, turn_index: int, *, speaker: str = "learner"
    ) -> Mapping[str, Any]:
        self.calls.append((session_id, int(turn_index), speaker))
        if self.error is not None:
            raise self.error
        return dict(self.payload)


def _transcribed(answer: Mapping[str, Any]) -> Mapping[str, Any]:
    return {"verbatim_pending": False, **answer}


# --------------------------------------------------------------------------- #
# Transcribed turns: the evidence reaches the flow
# --------------------------------------------------------------------------- #
def test_a_transcribed_turn_maps_to_the_words_and_the_literal_text() -> None:
    client = FakeVerbatimBackend(
        _transcribed(
            {
                "utterance_id": "aaaaaaaa-0000-0000-0000-000000000001",
                "turn_index": 2,
                "transcript_verbatim": "um I was thinking you know",
                "duration_ms": 238_000,
                "words": [
                    {"text": "um", "start": 120.0, "end": 260.0, "confidence": 0.92},
                    {"text": "I", "start": 300.0, "end": 380.0, "confidence": None},
                ],
                "metrics": {"wpm": 101.2, "long_pause_count": 3},
            }
        )
    )
    transcript = asyncio.run(
        BackendRoundVerbatim(client=client).fetch(turn_index=2, session_id=SESSION)
    )

    assert transcript is not None
    assert transcript.text == "um I was thinking you know"
    assert [word.text for word in transcript.words] == ["um", "I"]
    assert transcript.words[0].start_ms == 120.0
    assert transcript.words[0].end_ms == 260.0
    assert transcript.words[0].confidence == 0.92
    assert transcript.words[1].confidence is None
    assert transcript.empty is False
    assert client.calls == [(SESSION, 2, "learner")]


def test_the_adapter_asks_for_the_learner_side_only() -> None:
    client = FakeVerbatimBackend(_transcribed({"transcript_verbatim": "hi"}))
    asyncio.run(BackendRoundVerbatim(client=client).fetch(turn_index=0, session_id=SESSION))
    assert client.calls == [(SESSION, 0, "learner")]


def test_text_only_evidence_is_still_evidence() -> None:
    """A verbatim without timestamps makes the metrics pending, not invented."""
    payload = _transcribed({"transcript_verbatim": "um I was thinking", "words": []})
    transcript = transcript_from_payload(payload)
    assert transcript is not None
    assert transcript.words == ()
    assert transcript.text == "um I was thinking"


# --------------------------------------------------------------------------- #
# Pending: no row yet, or a row without the verbatim
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"verbatim_pending": True, "transcript_verbatim": None, "words": []},
        {"verbatim_pending": True, "metrics": None},
        {"transcript_verbatim": "   ", "words": []},
        {"words": []},
    ],
)
def test_a_pending_verbatim_is_none(payload: Mapping[str, Any]) -> None:
    assert transcript_from_payload(payload) is None


def test_a_turn_the_backend_does_not_know_is_pending_not_an_error() -> None:
    client = FakeVerbatimBackend(error=SessionNotFound("utterance 4 is pending"))
    transcript = asyncio.run(
        BackendRoundVerbatim(client=client).fetch(turn_index=4, session_id=SESSION)
    )
    assert transcript is None
    assert client.calls == [(SESSION, 4, "learner")]


def test_other_backend_failures_propagate_to_the_runtime() -> None:
    """The runtime logs them and moves on; the adapter does not swallow a 500."""
    client = FakeVerbatimBackend(error=BackendError("backend down", status_code=500))
    with pytest.raises(BackendError, match="backend down"):
        asyncio.run(
            BackendRoundVerbatim(client=client).fetch(turn_index=0, session_id=SESSION)
        )
