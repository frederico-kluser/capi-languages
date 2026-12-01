"""Fast synchronous CAPT re-evaluation of one take (ROADMAP T5.1, T6.1/T6.2).

The review/take flow of §3.4 calls CAPT **inline** — ``POST /api/ext/takes`` must
answer in under 2 s p50 — while the audit trail of a session goes through the
event bus (:mod:`app.ext.capt.worker`).  Both paths share the exact same client,
segmentation, normalisation and taxonomy mapping; this module is the synchronous
one.

``evaluate_take`` is the entry point T6.1 (Estúdio de Takes) and T6.2 (CAPT→FSRS
rubric) call::

    take = await evaluate_take(wav, reference_text=card.target_sentence)
    take.evidence   # acoustic_evidence, validated against content/schemas

The function is *synchronous* in the sense that matters: no event is published, no
worker is involved, and the only waits are the provider round-trips (all requests
of an utterance are dispatched concurrently, including the en-US prosody pass of
ADR-019).  The budget gate runs **before** the paid call, and every request is
written to ``ep.provider_usage`` after it, exactly like the worker path — the
caller cannot forget to bill.  Tests inject an ``httpx`` transport (``respx``) and
never touch the network.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.capt import normalize
from app.ext.capt.azure import (
    MODE_SCRIPTED,
    MODE_SPONTANEOUS,
    AzureAssessment,
    AzureSpeechClient,
    CaptBudget,
    ReferenceWord,
    build_client,
    ensure_capt_budget,
    record_capt_usage,
    segment_wav,
)

logger = logging.getLogger(__name__)


def planned_seconds(
    audio: bytes,
    *,
    client: AzureSpeechClient,
    language: str | None = None,
    enable_prosody: bool | None = None,
) -> float:
    """Audio seconds this take will bill (the budget gate of T5.1)."""
    segments = segment_wav(audio)
    passes = len(client.pass_specs(language, enable_prosody=enable_prosody))
    total_ms = sum(segment.end_ms - segment.start_ms for segment in segments)
    return total_ms / 1000.0 * passes


@dataclass(frozen=True, slots=True)
class TakeAssessment:
    """One re-evaluated take: canonical evidence plus its cost/latency record."""

    evidence: dict[str, Any]
    assessment: AzureAssessment
    latency_ms: int
    requests: int
    usage_ids: tuple[int, ...] = ()
    budget: CaptBudget | None = None

    @property
    def utterance_id(self) -> str:
        return str(self.evidence.get("utterance_id", ""))

    @property
    def provider_latency_ms(self) -> int:
        return self.assessment.latency_ms


class TakeAssessor:
    """Assess a take end to end with one injected client (no database, no bus)."""

    def __init__(
        self,
        client: AzureSpeechClient,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._clock = clock

    @property
    def client(self) -> AzureSpeechClient:
        return self._client

    async def assess(
        self,
        audio: bytes,
        *,
        reference_text: str,
        mode: str = MODE_SCRIPTED,
        utterance_id: uuid.UUID | str | None = None,
        language: str | None = None,
        reference_words: Sequence[ReferenceWord] = (),
    ) -> TakeAssessment:
        """Assess ``audio`` against ``reference_text`` and return the evidence.

        ``mode`` is ``scripted`` for a card take (the reference is the card's target
        sentence) and ``spontaneous`` when the caller already has the validated
        verbatim (never the dialogue STT — principle P4).
        """
        resolved_id = utterance_id or uuid.uuid4()
        started = self._clock()
        assessment = await self._client.assess(
            audio,
            reference_text=reference_text,
            mode=mode,
            language=language,
            reference_words=reference_words,
        )
        evidence = normalize.normalize_assessment(
            assessment,
            utterance_id=resolved_id,
            mode=mode,
            reference_text=reference_text,
        )
        latency_ms = int((self._clock() - started) * 1000.0)
        return TakeAssessment(
            evidence=evidence,
            assessment=assessment,
            latency_ms=latency_ms,
            requests=assessment.requests,
        )


async def evaluate_take(
    audio: bytes,
    *,
    reference_text: str,
    mode: str = MODE_SCRIPTED,
    utterance_id: uuid.UUID | str | None = None,
    language: str | None = None,
    reference_words: Sequence[ReferenceWord] = (),
    client: AzureSpeechClient | None = None,
    session: AsyncSession | None = None,
    record: bool = True,
    clock: Callable[[], float] = time.monotonic,
) -> TakeAssessment:
    """Re-evaluate one take synchronously (< 2 s p50) and record its usage.

    ``client`` and ``session`` are injectable for tests; ``record=False`` skips the
    ledger (a pure latency/evidence probe).  When ``record`` is true the monthly
    budget is checked *before* the provider call — an F0 profile over its free
    hours raises :class:`~app.ext.capt.azure.CaptBudgetError` without spending.
    """
    provider = client or build_client()
    owns_client = client is None
    try:
        budget: CaptBudget | None = None
        if record:
            needed = planned_seconds(audio, client=provider, language=language)
            budget = await ensure_capt_budget(needed, session=session)
        take = await TakeAssessor(provider, clock=clock).assess(
            audio,
            reference_text=reference_text,
            mode=mode,
            utterance_id=utterance_id,
            language=language,
            reference_words=reference_words,
        )
        if record and budget is not None:
            usage_ids = await record_capt_usage(
                take.assessment, budget=budget, session=session
            )
            take = replace(take, usage_ids=usage_ids, budget=budget)
        return take
    finally:
        if owns_client:
            await provider.aclose()


__all__ = [
    "MODE_SCRIPTED",
    "MODE_SPONTANEOUS",
    "TakeAssessment",
    "TakeAssessor",
    "evaluate_take",
    "planned_seconds",
]
