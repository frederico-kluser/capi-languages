"""The internal turn-verbatim route the 4/3/2 protocol reads back (T5.3, §3.7).

``GET /internal/sessions/{id}/utterances/{turn_index}`` is the read side of the
T4.2 verbatim track: the voice engine records one delivery per round through the
audio fork, and needs the literal transcript of that turn back in order to compute
the round metrics and the self-repair prompts.  The suite here asserts:

* the wire answer of a transcribed turn — literal transcript, word timestamps and
  the metrics recomputed with the canonical T4.2 functions;
* the *pending* answer (200, no evidence) while the verbatim worker has not run,
  which is what keeps the caller from inventing numbers;
* the 404 of a turn that does not exist;
* that the route never returns the dialogue STT (principle P4) and that the
  metrics are recomputed from the timeline, not copied from the stored payload.

Everything is offline: SQLite with the ``ep`` schema, the in-memory event bus and
``httpx.ASGITransport``.  No provider, no key and no object store is touched.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import select

from app.ext.api import INTERNAL_PREFIX, build_router
from app.ext.api import internal as internal_api
from app.ext.db.models import Utterance, VoiceSession
from app.ext.verbatim.metrics import Word, compute_metrics, words_payload

FROZEN = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
USER_ID = 7
SERVICE_TOKEN = "dev-service-token"  # noqa: S105 - fake secret of the suite
PROVIDER = "assemblyai"
MODEL = "universal-3"


# --------------------------------------------------------------------------- #
# Fixtures and helpers
# --------------------------------------------------------------------------- #
@pytest_asyncio.fixture
async def patched_scope(session, monkeypatch) -> AsyncIterator[None]:
    """Point the internal router at the test session (no global engine)."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    monkeypatch.setattr(internal_api, "session_scope", scope)
    yield


def _app() -> FastAPI:
    application = FastAPI()
    application.include_router(build_router(INTERNAL_PREFIX, ("internal",)))
    return application


def _client(application: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://test"
    )


def _service_headers() -> dict[str, str]:
    return {"X-Service-Token": SERVICE_TOKEN}


async def _voice_session(session, *, kind: str = "four_three_two") -> VoiceSession:
    row = VoiceSession(user_id=USER_ID, kind=kind, engine="cascade", started_at=FROZEN)
    session.add(row)
    await session.commit()
    return row


async def _turn(
    session,
    voice_session: VoiceSession,
    *,
    turn_index: int = 0,
    speaker: str = "learner",
    transcript_stream: str | None = None,
    transcript_verbatim: str | None = None,
    words: list[Word] | None = None,
    words_json: dict[str, Any] | None = None,
    duration_ms: int | None = None,
) -> Utterance:
    if words_json is None and words is not None:
        words_json = words_payload(
            words,
            duration_ms=float(duration_ms or 0) or None,
            provider=PROVIDER,
            model=MODEL,
        )
    row = Utterance(
        session_id=voice_session.id,
        user_id=USER_ID,
        turn_index=turn_index,
        speaker=speaker,
        transcript_stream=transcript_stream,
        transcript_verbatim=transcript_verbatim,
        words_json=words_json,
        duration_ms=duration_ms,
    )
    session.add(row)
    await session.commit()
    return row


#: A round with one filler, one multi-word filler and a pause above 1 s, so every
#: metric of the table has a non-trivial value.  The timestamps are whole/half
#: milliseconds so the 1-decimal ``words_payload`` rounding is the identity.
WORDS = [
    Word("um", 100.0, 300.0),
    Word("I", 350.0, 450.0),
    Word("was", 500.0, 700.0),
    Word("thinking", 750.0, 1_100.0),
    Word("you", 2_400.0, 2_550.0),
    Word("know", 2_600.0, 2_800.0),
    Word("the", 2_850.0, 2_950.0),
    Word("scope", 3_000.0, 3_400.0),
]
TRANSCRIPT = "um I was thinking you know the scope"
DURATION_MS = 238_000


# --------------------------------------------------------------------------- #
# The transcribed turn: transcript + timestamps + canonical metrics
# --------------------------------------------------------------------------- #
async def test_the_route_returns_the_verbatim_and_its_canonical_metrics(
    patched_scope: None, session
) -> None:
    voice = await _voice_session(session)
    row = await _turn(
        session,
        voice,
        transcript_stream="I was thinking about the scope",  # the dialogue STT
        transcript_verbatim=TRANSCRIPT,
        words=WORDS,
        duration_ms=DURATION_MS,
    )

    async with _client(_app()) as client:
        response = await client.get(
            f"/internal/sessions/{voice.id}/utterances/0", headers=_service_headers()
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["utterance_id"] == str(row.id)
    assert payload["turn_index"] == 0
    assert payload["transcript_verbatim"] == TRANSCRIPT
    assert payload["duration_ms"] == DURATION_MS
    assert payload["verbatim_pending"] is False

    # The dialogue STT is display only: it is never the evidence (principle P4).
    serialized = response.text
    assert "I was thinking about the scope" not in serialized

    # The words come back in the ``words_json`` unit: milliseconds (T4.2 payload).
    assert len(payload["words"]) == len(WORDS)
    assert payload["words"][0] == {
        "text": "um",
        "start": 100.0,
        "end": 300.0,
        "confidence": None,
    }
    assert [word["text"] for word in payload["words"]] == [word.text for word in WORDS]

    expected = compute_metrics(WORDS, duration_ms=DURATION_MS)
    assert payload["metrics"] == {
        "words": expected.words,
        "fillers": expected.fillers,
        "pb_fillers": expected.pb_fillers,
        "fillers_per_100_words": expected.fillers_per_100_words,
        "wpm": expected.wpm,
        "articulation_rate": expected.articulation_rate,
        "mean_length_run": expected.mean_length_run,
        "long_pause_count": expected.long_pause_count,
    }
    # The canonical definitions are visible in the numbers of this table.
    assert expected.words == 8
    assert expected.fillers == 2, "um + 'you know'"
    assert expected.long_pause_count == 1, "the 1300 ms gap between thinking and you"
    assert payload["metrics"]["wpm"] == expected.wpm


async def test_the_metrics_are_recomputed_not_copied_from_the_stored_payload(
    patched_scope: None, session
) -> None:
    """A stale ``words_json.metrics`` must never leak through the read route."""
    voice = await _voice_session(session)
    stored = words_payload(WORDS, duration_ms=DURATION_MS, provider=PROVIDER, model=MODEL)
    stored["metrics"]["wpm"] = 999.0
    stored["metrics"]["fillers_per_100_words"] = 999.0
    row = await _turn(
        session,
        voice,
        transcript_verbatim=TRANSCRIPT,
        words_json=stored,
        duration_ms=DURATION_MS,
    )

    async with _client(_app()) as client:
        response = await client.get(
            f"/internal/sessions/{voice.id}/utterances/0", headers=_service_headers()
        )

    assert response.status_code == 200, response.text
    expected = compute_metrics(WORDS, duration_ms=DURATION_MS)
    metrics = response.json()["metrics"]
    assert metrics["wpm"] == expected.wpm != 999.0
    assert metrics["fillers_per_100_words"] == expected.fillers_per_100_words != 999.0
    assert row.transcript_verbatim == TRANSCRIPT


async def test_the_metrics_use_the_word_duration_when_the_audio_has_no_duration(
    patched_scope: None, session
) -> None:
    voice = await _voice_session(session)
    stored = words_payload(WORDS, duration_ms=DURATION_MS, provider=PROVIDER, model=MODEL)
    await _turn(
        session,
        voice,
        transcript_verbatim=TRANSCRIPT,
        words_json=stored,
        duration_ms=None,
    )

    async with _client(_app()) as client:
        response = await client.get(
            f"/internal/sessions/{voice.id}/utterances/0", headers=_service_headers()
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["duration_ms"] == DURATION_MS, "the payload's audio_duration_ms"
    assert payload["metrics"]["wpm"] == compute_metrics(WORDS, duration_ms=DURATION_MS).wpm


# --------------------------------------------------------------------------- #
# Pending: the row exists, the T4.2 worker has not run yet
# --------------------------------------------------------------------------- #
async def test_a_turn_without_a_verbatim_is_reported_as_pending(
    patched_scope: None, session
) -> None:
    """The audio side of the fork can land before the transcription: no invention."""
    voice = await _voice_session(session)
    row = await _turn(
        session,
        voice,
        transcript_stream="I was thinking about the scope",
        duration_ms=238_000,
    )

    async with _client(_app()) as client:
        response = await client.get(
            f"/internal/sessions/{voice.id}/utterances/0", headers=_service_headers()
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["utterance_id"] == str(row.id)
    assert payload["turn_index"] == 0
    assert payload["transcript_verbatim"] is None
    assert payload["words"] == []
    assert payload["metrics"] is None
    assert payload["verbatim_pending"] is True
    assert payload["duration_ms"] == 238_000


async def test_a_verbatim_without_a_usable_timeline_reports_no_metrics(
    patched_scope: None, session
) -> None:
    """Text-only evidence is still evidence; half a timeline is not a metric."""
    voice = await _voice_session(session)
    await _turn(
        session,
        voice,
        transcript_verbatim="um I was thinking",
        words_json={"words": [{"text": "um", "start": "not-a-number", "end": 300.0}]},
        duration_ms=600,
    )

    async with _client(_app()) as client:
        response = await client.get(
            f"/internal/sessions/{voice.id}/utterances/0", headers=_service_headers()
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["verbatim_pending"] is False
    assert payload["transcript_verbatim"] == "um I was thinking"
    assert payload["words"] == []
    assert payload["metrics"] is None, "never compute metrics from a truncated timeline"


# --------------------------------------------------------------------------- #
# Missing turn: 404 (the fork cut is asynchronous, so this is normal)
# --------------------------------------------------------------------------- #
async def test_an_unknown_turn_or_session_is_404(patched_scope: None, session) -> None:
    voice = await _voice_session(session)
    async with _client(_app()) as client:
        unknown_turn = await client.get(
            f"/internal/sessions/{voice.id}/utterances/7", headers=_service_headers()
        )
        unknown_session = await client.get(
            f"/internal/sessions/{uuid.uuid4()}/utterances/0", headers=_service_headers()
        )
    assert unknown_turn.status_code == 404
    assert unknown_session.status_code == 404
    assert "does not exist" in unknown_turn.json()["detail"]


async def test_the_tutor_row_of_the_same_turn_is_not_the_learner_evidence(
    patched_scope: None, session
) -> None:
    """The unique key is ``(session, turn_index, speaker)``: the route defaults to learner."""
    voice = await _voice_session(session)
    await _turn(
        session,
        voice,
        turn_index=0,
        speaker="tutor",
        transcript_verbatim="Which part matters most?",
        words=[Word("Which", 0.0, 200.0)],
        duration_ms=1_500,
    )
    learner = await _turn(
        session,
        voice,
        turn_index=1,
        transcript_verbatim="the scope is too big",
        words=[Word("the", 0.0, 100.0), Word("scope", 150.0, 550.0)],
        duration_ms=2_000,
    )
    voice_id, learner_id = voice.id, learner.id

    async with _client(_app()) as client:
        learner_row = await client.get(
            f"/internal/sessions/{voice_id}/utterances/1", headers=_service_headers()
        )
        tutor_row = await client.get(
            f"/internal/sessions/{voice_id}/utterances/0?speaker=tutor",
            headers=_service_headers(),
        )
        wrong_turn = await client.get(
            f"/internal/sessions/{voice_id}/utterances/0", headers=_service_headers()
        )

    assert learner_row.status_code == 200
    assert learner_row.json()["utterance_id"] == str(learner_id)
    assert tutor_row.status_code == 200
    assert tutor_row.json()["transcript_verbatim"] == "Which part matters most?"
    assert wrong_turn.status_code == 404, "the default speaker is the learner"


# --------------------------------------------------------------------------- #
# Service token: the guard of every /internal route (§3.7)
# --------------------------------------------------------------------------- #
async def test_the_route_requires_the_service_token(
    patched_scope: None, session
) -> None:
    voice = await _voice_session(session)
    await _turn(session, voice, transcript_verbatim="hello", words=[Word("hello", 0.0, 200.0)])
    path = f"/internal/sessions/{voice.id}/utterances/0"
    async with _client(_app()) as client:
        unauthenticated = await client.get(path)
        wrong = await client.get(path, headers={"X-Service-Token": "nope"})
        authorised = await client.get(path, headers=_service_headers())
    assert unauthenticated.status_code == 401
    assert wrong.status_code == 401
    assert authorised.status_code == 200


# --------------------------------------------------------------------------- #
# The route is read-only: it never touches the evidence columns
# --------------------------------------------------------------------------- #
async def test_reading_the_verbatim_never_changes_the_row(patched_scope: None, session) -> None:
    voice = await _voice_session(session)
    row = await _turn(
        session,
        voice,
        transcript_stream="the dialogue text",
        transcript_verbatim=TRANSCRIPT,
        words=WORDS,
        duration_ms=DURATION_MS,
    )
    row_id = row.id
    async with _client(_app()) as client:
        await client.get(
            f"/internal/sessions/{voice.id}/utterances/0", headers=_service_headers()
        )
    stored = (
        await session.execute(
            select(Utterance)
            .where(Utterance.id == row_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert stored.transcript_stream == "the dialogue text"
    assert stored.transcript_verbatim == TRANSCRIPT
    assert stored.words_json is not None
    assert stored.duration_ms == DURATION_MS
