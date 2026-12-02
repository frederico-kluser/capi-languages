"""Read the T4.2 verbatim of one delivery back into the 4/3/2 (ROADMAP T5.3).

This is the production implementation of
:class:`voice_engine.flows.runtime.RoundVerbatim`, the last seam of the 4/3/2
protocol: the audio fork records each delivery as one WAV, the backend's verbatim
worker transcribes it with AssemblyAI (disfluencies kept) and computes the
canonical metrics, and this module maps that answer back into a
:class:`~voice_engine.flows.runtime.RoundTranscript` (literal text + word
timestamps) which the flow turns into its per-round table.

The route is ``GET /internal/sessions/{id}/utterances/{turn_index}`` (T4.2,
§3.7).  Two states are **not** evidence and therefore never become numbers here:

* the turn does not exist yet — the fork cut is asynchronous and a 404 is normal
  while the upload lands;
* the turn exists but the verbatim worker has not written the transcript yet —
  the answer carries ``verbatim_pending: true`` and no words.

In both cases :meth:`BackendRoundVerbatim.fetch` returns ``None``: the runtime
marks the round as "aguardando verbatim" and the screen shows dashes instead of a
fabricated rate.  The asynchronous update of a finished round is the
``utterance.verbatim_ready`` bridge documented in ``.work/roadmap/T5.3.md`` (a
deployment item, not a second code path).

The backend client is injected as a narrow protocol so the suite exercises the
mapping with a fake and never opens a socket.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from voice_engine.errors import SessionNotFound
from voice_engine.flows.fluency_metrics import TimedWord
from voice_engine.flows.runtime import RoundTranscript

#: Speaker whose verbatim is the evidence of a delivery (``ep.utterances``).
LEARNER = "learner"


@runtime_checkable
class VerbatimBackend(Protocol):
    """The one backend call this adapter needs (real: ``BackendClient``)."""

    async def get_utterance_verbatim(
        self, session_id: str, turn_index: int, *, speaker: str = LEARNER
    ) -> Mapping[str, Any]: ...


def transcript_from_payload(payload: Mapping[str, Any]) -> RoundTranscript | None:
    """Map the internal route answer to a :class:`RoundTranscript`.

    ``None`` means "the verbatim is not available": the round stays pending.
    The word timestamps of the payload are milliseconds (the ``words_json`` unit
    of T4.2), which is exactly what
    :func:`voice_engine.flows.fluency_metrics.compute_round_metrics` expects.
    """
    if not isinstance(payload, Mapping):
        return None
    words: list[TimedWord] = []
    raw_words = payload.get("words")
    if isinstance(raw_words, list):
        for item in raw_words:
            if not isinstance(item, Mapping):
                continue
            text = str(item.get("text", ""))
            if not text:
                continue
            try:
                start_ms = float(item.get("start", 0.0))
                end_ms = float(item.get("end", 0.0))
            except (TypeError, ValueError):
                continue
            confidence = item.get("confidence")
            words.append(
                TimedWord(
                    text=text,
                    start_ms=start_ms,
                    end_ms=end_ms,
                    confidence=float(confidence) if confidence is not None else None,
                )
            )
    text = str(payload.get("transcript_verbatim") or "")
    if payload.get("verbatim_pending") or (not words and not text.strip()):
        return None
    return RoundTranscript(words=tuple(words), text=text)


@dataclass(frozen=True, slots=True)
class BackendRoundVerbatim:
    """Fetch the verbatim of the turn the fork just cut (T5.3 production adapter)."""

    client: VerbatimBackend
    speaker: str = LEARNER

    async def fetch(self, *, turn_index: int, session_id: str) -> RoundTranscript | None:
        """Return the evidence of the delivery, or ``None`` while it is pending."""
        try:
            payload = await self.client.get_utterance_verbatim(
                session_id, turn_index, speaker=self.speaker
            )
        except SessionNotFound:
            # The fork cut schedules the upload: the row may not be there yet.
            return None
        return transcript_from_payload(payload)


__all__ = ["LEARNER", "BackendRoundVerbatim", "VerbatimBackend", "transcript_from_payload"]
