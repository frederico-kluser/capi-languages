"""The verbatim track end to end, offline (ROADMAP T4.2 acceptance criteria).

What is exercised here, with no provider, no network and no MinIO:

* the **metrics table** — ``wpm``, ``articulation_rate``, ``mean_length_run``,
  fillers (English *and* the Portuguese ones a code-switching learner inserts),
  fillers/100 words and pauses > 1 s, each with the denominator its definition
  requires (``app.ext.verbatim.metrics``);
* the **upload contract** — ``POST /internal/utterances`` writes the WAV at the
  §3.9 key, creates (or attaches to) exactly one ``ep.utterances`` row and emits
  one ``utterance.recorded``; it is idempotent and order-independent with
  ``POST /internal/sessions/{id}/turns``;
* the **worker** — AssemblyAI is replaced by ``FakeTranscriber``; the same event
  delivered twice updates the row once and bills one call; a turn without audio is
  never transcribed; the dialogue STT (``transcript_stream``) is never promoted to
  evidence;
* the **SSE endpoint** — per-session filtering, heartbeat, clean disconnect,
  ownership;
* the **fork overhead** — the branch adds less than the 20 ms budget of T4.2 to the
  dialogue path and never awaits the upload.
"""

from __future__ import annotations

import asyncio
import io
import json
import sys
import time
import uuid
import wave
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import select

from app.ext.api import INTERNAL_PREFIX, PUBLIC_PREFIX, build_router
from app.ext.api import internal as internal_api
from app.ext.api import stream as stream_api
from app.ext.api.deps import CurrentUser, current_user
from app.ext.core import config as ext_config
from app.ext.db.models import ProviderUsage, Utterance, VoiceSession
from app.ext.events import Envelope, EventBus
from app.ext.tts.cache import MemoryTTSStore
from app.ext.verbatim import worker as worker_module
from app.ext.verbatim.assemblyai import AssemblyAIClient, parse_transcript
from app.ext.verbatim.errors import VerbatimAudioError
from app.ext.verbatim.fakes import FakeTranscriber, transcript_from_text
from app.ext.verbatim.metrics import (
    LONG_PAUSE_MS,
    RUN_BREAK_MS,
    Word,
    compute_metrics,
    filler_counts,
    filler_f1,
    words_payload,
)
from app.ext.verbatim.openai_transcribe import (
    TRANSCRIPTIONS_PATH,
    OpenAITranscriber,
    parse_words,
)
from app.ext.verbatim.storage import (
    UtteranceAudioStore,
    object_key,
    set_audio_store,
    validate_wav,
)
from app.ext.verbatim.uploads import UtteranceUpload, record_utterance
from eval.common import Manifest, Sample

FROZEN = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
USER_ID = 7
OTHER_USER_ID = 9
SERVICE_TOKEN = "dev-service-token"

#: The service package is not installed in the venv; the fork-overhead test needs
#: the same source the worker runs (ROADMAP §6.3: one implementation, one suite).
VOICE_ENGINE = Path(__file__).resolve().parents[2] / "services" / "voice-engine"
if str(VOICE_ENGINE) not in sys.path:
    sys.path.insert(0, str(VOICE_ENGINE))


# --------------------------------------------------------------------------- #
# Fixtures and helpers
# --------------------------------------------------------------------------- #
@pytest_asyncio.fixture
async def patched_scope(session, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """Point every module that opens its own scope at the test session."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    monkeypatch.setattr(internal_api, "session_scope", scope)
    monkeypatch.setattr(stream_api, "session_scope", scope)
    monkeypatch.setattr(worker_module, "session_scope", scope)
    yield


@pytest.fixture
def audio_store() -> MemoryTTSStore:
    """The process-wide store the route writes and the worker reads (in-process)."""
    store = MemoryTTSStore(bucket="ep-test")
    set_audio_store(store)
    yield store
    set_audio_store(None)


def _pcm(ms: float, *, sample_rate: int = 16_000) -> bytes:
    samples = int(sample_rate * ms / 1000)
    return b"\x10\x00" * samples


def _wav(
    ms: float = 600.0,
    *,
    sample_rate: int = 16_000,
    channels: int = 1,
    width_bytes: int = 2,
) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(width_bytes)
        writer.setframerate(sample_rate)
        writer.writeframes(b"\x10\x00" * int(sample_rate * ms / 1000) * channels)
    return buffer.getvalue()


def _wav_params(data: bytes) -> tuple[int, int, int, int]:
    with wave.open(io.BytesIO(data), "rb") as reader:
        return (
            reader.getnchannels(),
            reader.getsampwidth(),
            reader.getframerate(),
            reader.getnframes(),
        )


def _app(user_id: int = USER_ID) -> FastAPI:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("stream",)))
    application.include_router(build_router(INTERNAL_PREFIX, ("internal",)))
    application.dependency_overrides[current_user] = lambda: CurrentUser(id=user_id)
    return application


def _client(application: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://test"
    )


def _service_headers() -> dict[str, str]:
    return {"X-Service-Token": SERVICE_TOKEN}


async def _voice_session(session, *, user_id: int = USER_ID) -> VoiceSession:
    row = VoiceSession(
        user_id=user_id,
        kind="conversation",
        engine="cascade",
        started_at=FROZEN,
    )
    session.add(row)
    await session.commit()
    return row


async def _utterance(session, utterance_id: uuid.UUID) -> Utterance:
    """Re-read one turn from the database, bypassing the session's stale copy.

    The test session is shared with the routers and the worker (that is how the
    offline suite avoids a second engine), so after another transaction wrote the
    row, ``session.get`` would return the cached instance.  ``populate_existing``
    is the ORM's "read what was committed".
    """
    statement = (
        select(Utterance)
        .where(Utterance.id == utterance_id)
        .execution_options(populate_existing=True)
    )
    row = (await session.execute(statement)).scalar_one_or_none()
    assert row is not None, f"utterance {utterance_id} does not exist"
    return row


def _envelope(utterance_id: uuid.UUID, session_id: uuid.UUID) -> Envelope:
    return Envelope(
        id="1-1",
        event="utterance.recorded",
        key=str(utterance_id),
        payload={
            "utterance_id": str(utterance_id),
            "session_id": str(session_id),
            "speaker": "learner",
            "audio_s3_uri": f"utterances/7/{session_id}/{utterance_id}.wav",
        },
        stream="ep:utterance.recorded",
    )


async def _transcribed_turn(
    session,
    store: MemoryTTSStore,
    *,
    wav: bytes | None = None,
    stream_text: str | None = None,
) -> tuple[VoiceSession, Utterance]:
    """Create the session and one learner turn with audio (through the service)."""
    voice_session = await _voice_session(session)
    set_audio_store(store)
    record = await record_utterance(
        session,
        UtteranceUpload(
            session_id=voice_session.id,
            turn_index=0,
            speaker="learner",
            wav=wav if wav is not None else _wav(600),
        ),
    )
    row = await session.get(Utterance, record.utterance_id)
    assert row is not None
    if stream_text is not None:
        row.transcript_stream = stream_text
    await session.commit()
    return voice_session, row


class FakeRequest:
    """Minimal ``Request`` stand-in: only ``is_disconnected`` is used by the SSE."""

    def __init__(self, *, disconnect_after: int | None = None) -> None:
        self._checks = 0
        self._disconnect_after = disconnect_after

    async def is_disconnected(self) -> bool:
        self._checks += 1
        return self._disconnect_after is not None and self._checks > self._disconnect_after


async def _frames(agen: AsyncIterator[str], count: int, *, timeout: float = 2.0) -> list[str]:
    collected: list[str] = []
    for _ in range(count):
        collected.append(await asyncio.wait_for(agen.__anext__(), timeout))
    return collected


# --------------------------------------------------------------------------- #
# Metrics: the table and the denominators
# --------------------------------------------------------------------------- #
def _words(*triples: tuple[str, float, float]) -> list[Word]:
    return [Word(text, start, end) for text, start, end in triples]


def test_wpm_counts_the_whole_turn_and_articulation_rate_only_the_speech() -> None:
    words = _words(
        ("one", 0, 200),
        ("two", 400, 600),
        ("three", 800, 1000),
        ("four", 1200, 1400),
        ("five", 1600, 1800),
    )
    metrics = compute_metrics(words, duration_ms=3000)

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
    metrics = compute_metrics(words)

    assert metrics.long_pause_count == 1
    assert metrics.long_pauses_ms == (pytest.approx(1400.0),)
    assert metrics.mean_length_run == pytest.approx(2.0), "two runs of two words"


def test_a_pause_between_300ms_and_1s_breaks_the_run_but_is_not_long() -> None:
    words = _words(("a", 0, 200), ("b", 200 + RUN_BREAK_MS, 200 + RUN_BREAK_MS + 200))
    metrics = compute_metrics(words)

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
    metrics = compute_metrics(words)

    assert metrics.words == 2
    assert metrics.fillers == 1
    assert metrics.mean_length_run == pytest.approx(1.0), "[laughter] does not join words"


def test_portuguese_fillers_are_counted_and_reported_separately() -> None:
    text = "I was, tipo, thinking about, né, the deadline"
    metrics = compute_metrics(transcript_from_text(text).words, duration_ms=4000)

    assert metrics.words == 8
    assert metrics.fillers == 2, "tipo and né are fillers"
    assert metrics.pb_fillers == 2
    assert metrics.fillers_per_100_words == pytest.approx(25.0)
    assert filler_counts(text) == {"tipo": 1, "né": 1}


def test_multiword_fillers_and_fillers_per_100_words() -> None:
    text = "you know I mean it is fine"
    metrics = compute_metrics(transcript_from_text(text).words, duration_ms=6000)

    assert metrics.words == 7
    assert metrics.fillers == 2
    assert metrics.fillers_per_100_words == pytest.approx(28.57, abs=0.01)


def test_the_t1_2_evaluator_contract_still_holds() -> None:
    assert filler_counts("Um, I was like, uh…") == {"um": 1, "like": 1, "uh": 1}
    assert filler_f1({}, {}) == 0.0
    assert filler_f1({"um": 2}, {"um": 2}) == pytest.approx(1.0)
    assert filler_f1({"um": 1, "like": 1}, {"um": 2}) == pytest.approx(0.5)


def test_an_empty_or_zero_length_turn_has_no_rate() -> None:
    empty = compute_metrics([])
    assert empty.words == 0
    assert empty.wpm is None and empty.articulation_rate is None
    assert empty.mean_length_run is None and empty.fillers_per_100_words == 0.0

    zero = compute_metrics([Word("hi", 0, 0)])
    assert zero.wpm is None and zero.articulation_rate is None
    assert zero.mean_length_run == pytest.approx(1.0)


def test_overlapping_timestamps_are_clamped_into_a_monotonic_timeline() -> None:
    words = _words(("a", 0, 500), ("b", 100, 600), ("c", 200, 700))
    metrics = compute_metrics(words)

    assert metrics.words == 3
    assert all(pause >= 0 for pause in metrics.pauses_ms)
    assert metrics.long_pause_count == 0


def test_negative_timestamps_are_rejected() -> None:
    from app.ext.verbatim.metrics import MetricsError

    with pytest.raises(MetricsError):
        compute_metrics([Word("a", -1, 100)])


def test_words_payload_keeps_the_order_and_the_timings() -> None:
    result = transcript_from_text("um I think so")
    payload = words_payload(result.words, duration_ms=1200, metrics=compute_metrics(result.words, duration_ms=1200))

    assert [word["text"] for word in payload["words"]] == ["um", "i", "think", "so"]
    assert payload["words"][0]["start"] == 0.0
    assert payload["words"][1]["start"] == 200.0
    assert payload["metrics"]["fillers"] == 1
    assert payload["audio_duration_ms"] == 1200.0


def test_the_adr006_format_is_the_only_one_accepted() -> None:
    assert validate_wav(_wav(100)).sample_rate == 16_000
    with pytest.raises(VerbatimAudioError, match="16 kHz mono"):
        validate_wav(_wav(100, sample_rate=8000))
    with pytest.raises(VerbatimAudioError, match="16 kHz mono"):
        validate_wav(_wav(100, channels=2))
    with pytest.raises(VerbatimAudioError):
        validate_wav(b"not a wav")


# --------------------------------------------------------------------------- #
# Upload: POST /internal/utterances
# --------------------------------------------------------------------------- #
async def test_the_upload_creates_the_row_and_emits_utterance_recorded(
    session, patched_scope, audio_store, bus: EventBus
) -> None:
    voice_session = await _voice_session(session)
    queue = bus.subscribe("utterance.recorded")
    wav = _wav(600)

    async with _client(_app()) as client:
        response = await client.post(
            "/internal/utterances",
            files={"file": ("turn-0.wav", wav, "audio/wav")},
            data={
                "session_id": str(voice_session.id),
                "turn_index": "0",
                "speaker": "learner",
            },
            headers=_service_headers(),
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["created"] is True and body["attached"] is True
    assert body["duration_ms"] == 600
    assert body["audio_s3_uri"] == f"utterances/{USER_ID}/{voice_session.id}/{body['utterance_id']}.wav"
    assert audio_store.objects[body["audio_s3_uri"]] == wav

    row = await session.get(Utterance, uuid.UUID(body["utterance_id"]))
    assert row is not None
    assert (row.turn_index, row.speaker, row.user_id) == (0, "learner", USER_ID)
    assert row.transcript_stream is None
    assert row.transcript_verbatim is None
    assert row.words_json is None

    envelope = queue.get_nowait()
    assert envelope.payload["utterance_id"] == body["utterance_id"]
    assert envelope.payload["session_id"] == str(voice_session.id)
    assert envelope.payload["speaker"] == "learner"
    assert envelope.payload["audio_s3_uri"] == body["audio_s3_uri"]


async def test_the_upload_attaches_to_the_dialogue_row_and_is_idempotent(
    session, patched_scope, audio_store, bus: EventBus
) -> None:
    voice_session = await _voice_session(session)
    queue = bus.subscribe("utterance.recorded")
    wav = _wav(600)
    form = {
        "session_id": str(voice_session.id),
        "turn_index": "2",
        "speaker": "learner",
    }

    async with _client(_app()) as client:
        turns = await client.post(
            f"/internal/sessions/{voice_session.id}/turns",
            json={
                "turns": [
                    {"turn_index": 2, "speaker": "learner", "text": "I want to discuss it."},
                    {"turn_index": 2, "speaker": "tutor", "text": "Go on."},
                ]
            },
            headers=_service_headers(),
        )
        assert turns.status_code == 200, turns.text
        first = await client.post(
            "/internal/utterances",
            files={"file": ("turn-2.wav", wav, "audio/wav")},
            data=form,
            headers=_service_headers(),
        )
        second = await client.post(
            "/internal/utterances",
            files={"file": ("turn-2.wav", wav, "audio/wav")},
            data=form,
            headers=_service_headers(),
        )

    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["created"] is False, "the dialogue row already existed"
    assert first.json()["attached"] is True
    assert second.json()["attached"] is False, "the audio is written once"
    assert second.json()["utterance_id"] == first.json()["utterance_id"]

    rows = (
        await session.execute(
            select(Utterance)
            .where(
                Utterance.session_id == voice_session.id,
                Utterance.speaker == "learner",
            )
            .execution_options(populate_existing=True)
        )
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].transcript_stream == "I want to discuss it."
    assert rows[0].audio_s3_uri is not None
    assert rows[0].transcript_verbatim is None

    assert queue.qsize() == 1, "the bus deduplicates the repeated event"
    assert len([key for key in audio_store.puts if key.endswith(".wav")]) == 1


async def test_the_audio_first_order_still_keeps_the_dialogue_text(
    session, patched_scope, audio_store
) -> None:
    voice_session = await _voice_session(session)
    async with _client(_app()) as client:
        uploaded = await client.post(
            "/internal/utterances",
            files={"file": ("turn-1.wav", _wav(400), "audio/wav")},
            data={
                "session_id": str(voice_session.id),
                "turn_index": "1",
                "speaker": "learner",
            },
            headers=_service_headers(),
        )
        turns = await client.post(
            f"/internal/sessions/{voice_session.id}/turns",
            json={"turns": [{"turn_index": 1, "speaker": "learner", "text": "So, the plan."}]},
            headers=_service_headers(),
        )

    assert uploaded.status_code == 200 and turns.status_code == 200
    row = await _utterance(session, uuid.UUID(uploaded.json()["utterance_id"]))
    assert row.transcript_stream == "So, the plan.", "the text is attached later"
    assert row.transcript_verbatim is None
    assert row.audio_s3_uri is not None


@pytest.mark.parametrize(
    "wav",
    [
        pytest.param(_wav(200, sample_rate=8000), id="8kHz"),
        pytest.param(_wav(200, channels=2), id="stereo"),
        pytest.param(b"definitely not a wav file", id="garbage"),
    ],
)
async def test_a_wav_outside_the_audit_format_is_rejected(
    session, patched_scope, audio_store, bus: EventBus, wav: bytes
) -> None:
    voice_session = await _voice_session(session)
    queue = bus.subscribe("utterance.recorded")

    async with _client(_app()) as client:
        response = await client.post(
            "/internal/utterances",
            files={"file": ("turn-0.wav", wav, "audio/wav")},
            data={
                "session_id": str(voice_session.id),
                "turn_index": "0",
                "speaker": "learner",
            },
            headers=_service_headers(),
        )

    assert response.status_code == 422
    assert audio_store.puts == []
    assert queue.empty()
    assert (await session.execute(select(Utterance))).scalars().all() == []


async def test_the_upload_needs_the_service_token_and_a_known_session(
    session, patched_scope, audio_store
) -> None:
    voice_session = await _voice_session(session)
    form = {"session_id": str(voice_session.id), "turn_index": "0", "speaker": "learner"}

    async with _client(_app()) as client:
        unauthorised = await client.post(
            "/internal/utterances",
            files={"file": ("turn-0.wav", _wav(100), "audio/wav")},
            data=form,
        )
        unknown = await client.post(
            "/internal/utterances",
            files={"file": ("turn-0.wav", _wav(100), "audio/wav")},
            data={**form, "session_id": str(uuid.uuid4())},
            headers=_service_headers(),
        )

    assert unauthorised.status_code == 401
    assert unknown.status_code == 404
    assert audio_store.puts == []


async def test_an_upload_bigger_than_the_limit_is_refused(
    session, patched_scope, audio_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.ext.verbatim import storage

    monkeypatch.setattr(storage, "MAX_WAV_BYTES", 2000)
    voice_session = await _voice_session(session)
    async with _client(_app()) as client:
        response = await client.post(
            "/internal/utterances",
            files={"file": ("turn-0.wav", _wav(600), "audio/wav")},
            data={
                "session_id": str(voice_session.id),
                "turn_index": "0",
                "speaker": "learner",
            },
            headers=_service_headers(),
        )

    assert response.status_code == 413
    assert audio_store.puts == []


# --------------------------------------------------------------------------- #
# Worker: utterance.recorded → transcript_verbatim + metrics + verbatim_ready
# --------------------------------------------------------------------------- #
async def test_the_worker_writes_the_verbatim_words_and_metrics(
    session, patched_scope, audio_store, bus: EventBus
) -> None:
    voice_session, row = await _transcribed_turn(session, audio_store, wav=_wav(3000))
    text = "Um, I was like, uh, thinking about the deadline."
    transcriber = FakeTranscriber(transcript_from_text(text, duration_ms=3000))
    queue = bus.subscribe("utterance.verbatim_ready")

    outcome = await worker_module.handle(
        _envelope(row.id, voice_session.id), transcriber=transcriber, store=UtteranceAudioStore(audio_store)
    )

    assert outcome.updated is True and outcome.reason == "transcribed"
    assert transcriber.call_count == 1
    assert transcriber.calls[0] == audio_store.objects[row.audio_s3_uri]

    stored = await _utterance(session, row.id)
    assert stored.transcript_verbatim == text, "the literal transcript, hygiene-free"
    assert stored.transcript_stream is None
    assert stored.filler_count == 3
    assert stored.wpm == pytest.approx(180.0), "9 words in 3 s of turn"

    assert stored.words_json is not None
    assert stored.words_json["words"][0]["text"] == "um"
    assert stored.words_json["metrics"]["pb_fillers"] == 0

    envelope = queue.get_nowait()
    assert envelope.event == "utterance.verbatim_ready"
    assert envelope.payload == {"utterance_id": str(row.id), "session_id": str(voice_session.id)}

    usage = (
        await session.execute(
            select(ProviderUsage).where(ProviderUsage.session_id == voice_session.id)
        )
    ).scalars().all()
    assert len(usage) == 1
    assert usage[0].provider == "assemblyai"
    assert usage[0].model == "assemblyai-stt-3-7"
    assert usage[0].profile == "stt_verbatim"
    assert usage[0].unit == "audio_seconds"
    assert float(usage[0].qty) == pytest.approx(3.0)
    price_per_minute = ext_config.profile("stt_verbatim")["cost_usd_per_min"]
    assert float(usage[0].cost_usd) == pytest.approx(3.0 / 60.0 * price_per_minute, rel=1e-3)


async def test_the_worker_updates_once_for_the_same_utterance(
    session, patched_scope, audio_store, bus: EventBus
) -> None:
    voice_session, row = await _transcribed_turn(session, audio_store)
    first_text = "Um, so, I think."
    second_text = "So I think, cleanly normalised."
    transcriber = FakeTranscriber(
        [
            transcript_from_text(first_text, duration_ms=2000),
            transcript_from_text(second_text, duration_ms=2000),
        ]
    )
    store = UtteranceAudioStore(audio_store)
    queue = bus.subscribe("utterance.verbatim_ready")
    envelope = _envelope(row.id, voice_session.id)

    first = await worker_module.handle(envelope, transcriber=transcriber, store=store)
    second = await worker_module.handle(envelope, transcriber=transcriber, store=store)

    assert first.updated is True
    assert second.updated is False
    assert second.reason == "already_done"
    assert transcriber.call_count == 1, "a second delivery never calls the provider again"

    stored = await _utterance(session, row.id)
    assert stored.transcript_verbatim == first_text, "one update, the first one"

    usage = (
        await session.execute(
            select(ProviderUsage).where(ProviderUsage.session_id == voice_session.id)
        )
    ).scalars().all()
    assert len(usage) == 1, "one transcription, one billing row"
    assert queue.qsize() == 1, "the ready event is deduplicated by the bus"


async def test_the_dialogue_transcript_never_becomes_the_verbatim(
    session, patched_scope, audio_store, bus: EventBus
) -> None:
    """The no-evidence rule: only the AssemblyAI pass is evidence (§3.5, P4)."""
    dialogue_text = "It is very important to align the timeline."
    voice_session, row = await _transcribed_turn(
        session, audio_store, stream_text=dialogue_text
    )
    # The verbatim pass heard nothing usable: the worker must leave the evidence
    # empty instead of falling back to the dialogue STT.
    transcriber = FakeTranscriber(transcript_from_text("", duration_ms=2000))

    outcome = await worker_module.handle(
        _envelope(row.id, voice_session.id),
        transcriber=transcriber,
        store=UtteranceAudioStore(audio_store),
    )

    assert outcome.updated is True
    stored = await _utterance(session, row.id)
    assert stored.transcript_stream == dialogue_text, "display text is untouched"
    assert stored.transcript_verbatim is None, "the dialogue STT is never promoted"
    assert stored.words_json is not None and stored.words_json["words"] == []


async def test_a_turn_without_audio_is_never_sent_to_the_provider(
    session, patched_scope, audio_store, bus: EventBus
) -> None:
    voice_session = await _voice_session(session)
    row = Utterance(
        session_id=voice_session.id,
        user_id=USER_ID,
        turn_index=0,
        speaker="learner",
        transcript_stream="Only the dialogue STT saw this turn.",
    )
    session.add(row)
    await session.commit()
    transcriber = FakeTranscriber(transcript_from_text("anything"))

    outcome = await worker_module.handle(
        _envelope(row.id, voice_session.id),
        transcriber=transcriber,
        store=UtteranceAudioStore(audio_store),
    )

    assert outcome.reason == "no_audio"
    assert outcome.updated is False
    assert transcriber.call_count == 0
    stored = await session.get(Utterance, row.id)
    assert stored is not None and stored.transcript_verbatim is None


async def test_an_event_for_a_missing_utterance_is_not_retried(
    session, patched_scope, audio_store
) -> None:
    voice_session = await _voice_session(session)
    transcriber = FakeTranscriber(transcript_from_text("anything"))

    outcome = await worker_module.handle(
        _envelope(uuid.uuid4(), voice_session.id),
        transcriber=transcriber,
        store=UtteranceAudioStore(audio_store),
    )

    assert outcome.reason == "missing"
    assert transcriber.call_count == 0


async def test_the_ready_event_payload_matches_the_contract(
    session, patched_scope, audio_store, bus: EventBus
) -> None:
    voice_session, row = await _transcribed_turn(session, audio_store)
    queue = bus.subscribe("utterance.verbatim_ready")

    await worker_module.handle(
        _envelope(row.id, voice_session.id),
        transcriber=FakeTranscriber(transcript_from_text("um okay")),
        store=UtteranceAudioStore(audio_store),
    )

    envelope = queue.get_nowait()
    assert set(envelope.payload) == {"utterance_id", "session_id"}
    assert envelope.key == str(row.id)


async def test_the_dialogue_route_never_writes_evidence_columns(
    session, patched_scope, audio_store
) -> None:
    voice_session = await _voice_session(session)
    async with _client(_app()) as client:
        response = await client.post(
            f"/internal/sessions/{voice_session.id}/turns",
            json={"turns": [{"turn_index": 0, "speaker": "learner", "text": "Dialogue only."}]},
            headers=_service_headers(),
        )

    assert response.status_code == 200
    row = await session.get(Utterance, uuid.UUID(response.json()["turns"][0]["utterance_id"]))
    assert row is not None
    assert row.transcript_stream == "Dialogue only."
    assert row.transcript_verbatim is None
    assert row.words_json is None
    assert row.filler_count is None and row.wpm is None
    assert row.audio_s3_uri is None


# --------------------------------------------------------------------------- #
# SSE
# --------------------------------------------------------------------------- #
async def test_the_stream_forwards_only_its_session_and_enriches_the_verbatim(
    session, patched_scope, audio_store, bus: EventBus
) -> None:
    voice_session, row = await _transcribed_turn(session, audio_store)
    other_session = await _voice_session(session, user_id=OTHER_USER_ID)
    # The verbatim is what the worker would have written (its publish is covered
    # above); writing it directly keeps this test about the SSE fan-out.
    row.transcript_verbatim = "um I was like uh"
    row.filler_count = 3
    row.wpm = 120.0
    await session.commit()
    async def loader(utterance_id: str) -> Any:
        return await stream_api.verbatim_detail(utterance_id)

    agen = stream_api.event_stream(
        session_id=voice_session.id,
        request=FakeRequest(),
        bus=bus,
        heartbeat_s=30.0,
        loader=loader,
    )
    try:
        first = await agen.__anext__()
        assert first == stream_api.heartbeat_frame()

        await bus.publish(
            "utterance.verbatim_ready",
            str(uuid.uuid4()),
            {"utterance_id": str(uuid.uuid4()), "session_id": str(other_session.id)},
        )
        await bus.publish("utterance.capt_ready", str(row.id), {
            "utterance_id": str(row.id),
            "session_id": str(voice_session.id),
            "engine": "azure",
        })
        await bus.publish(
            "utterance.verbatim_ready",
            str(row.id),
            {"utterance_id": str(row.id), "session_id": str(voice_session.id)},
        )

        frames = await _frames(agen, 2)
    finally:
        await agen.aclose()

    capt = next(frame for frame in frames if "event: capt_ready" in frame)
    verbatim = next(frame for frame in frames if "event: verbatim_ready" in frame)
    assert "engine" in capt and "azure" in capt
    assert "um I was like uh" in verbatim, "the literal transcript reaches the UI"
    assert '"wpm"' in verbatim
    assert "id: " in verbatim
    assert all(str(other_session.id) not in frame for frame in frames)


async def test_the_stream_keeps_alive_and_closes_cleanly(bus: EventBus) -> None:
    session_id = uuid.uuid4()
    request = FakeRequest(disconnect_after=1)
    agen = stream_api.event_stream(
        session_id=session_id,
        request=request,
        bus=bus,
        heartbeat_s=0.01,
        loader=None,
    )

    first = await agen.__anext__()
    second = await agen.__anext__()
    assert first == ": keep-alive\n\n" and second == ": keep-alive\n\n"

    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(agen.__anext__(), 2.0)
    assert all(not listeners for listeners in bus._listeners.values()), "no leaked listener"  # noqa: SLF001


async def test_the_stream_honours_max_seconds(bus: EventBus) -> None:
    agen = stream_api.event_stream(
        session_id=uuid.uuid4(),
        request=FakeRequest(),
        bus=bus,
        heartbeat_s=0.01,
        loader=None,
        max_seconds=0.02,
    )
    await agen.__anext__()
    with pytest.raises(StopAsyncIteration):
        while True:
            await asyncio.wait_for(agen.__anext__(), 2.0)


async def test_the_stream_route_requires_auth_and_ownership(session, patched_scope) -> None:
    voice_session = await _voice_session(session)
    other = await _voice_session(session, user_id=OTHER_USER_ID)

    async with _client(_app()) as client:
        owned = await client.get(f"/api/ext/sessions/{other.id}/stream")
    async with _client(_app_without_auth()) as anonymous_client:
        anonymous = await anonymous_client.get(f"/api/ext/sessions/{voice_session.id}/stream")

    assert owned.status_code == 404
    assert anonymous.status_code == 401


def _app_without_auth() -> FastAPI:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("stream",)))
    return application


async def test_session_stream_returns_an_event_stream_response(session, patched_scope) -> None:
    voice_session = await _voice_session(session)
    response = await stream_api.session_stream(
        voice_session.id, FakeRequest(disconnect_after=1), CurrentUser(id=USER_ID)
    )
    assert response.media_type == "text/event-stream"
    assert response.headers["cache-control"] == "no-cache, no-transform"
    assert response.headers["x-accel-buffering"] == "no"
    await response.body_iterator.aclose()  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- #
# The fork: < 20 ms on the dialogue path, and never awaited there
# --------------------------------------------------------------------------- #
class _BlockingSink:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.uploads: list[bytes] = []

    async def post_utterance(
        self,
        session_id: str,
        *,
        turn_index: int,
        speaker: str,
        wav: bytes,
        duration_ms: float | None = None,
        content_type: str = "audio/wav",
    ) -> dict[str, Any]:
        self.started.set()
        await self.release.wait()
        self.uploads.append(wav)
        return {"utterance_id": "utt-1", "created": True}


class _FakeClock:
    """Nanoseconds; only the test moves it (the fork must not spend any)."""

    def __init__(self) -> None:
        self.now = 0

    def __call__(self) -> int:
        return self.now


async def test_the_fork_adds_less_than_20ms_and_never_awaits_the_upload() -> None:
    fork_module = pytest.importorskip("voice_engine.pipelines.fork")
    from voice_engine.adapters import AudioFrame

    sink = _BlockingSink()
    clock = _FakeClock()
    fork = fork_module.AudioFork(session_id="s-1", sink=sink, clock=clock)
    frame = AudioFrame(data=_pcm(20.0))

    started = time.perf_counter()
    for _ in range(250):
        fork.push(frame)
    task = fork.cut(turn_index=0)
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    assert task is not None
    assert sink.started.is_set() is False, "the network call is not on the dialogue path"
    assert fork.stats.push_overhead_ms == 0.0, "the fake clock proves push spends nothing"
    assert elapsed_ms < 20.0, f"250 frames took {elapsed_ms:.2f} ms"

    sink.release.set()
    await fork.drain()


def test_the_backend_client_sends_the_route_contract() -> None:
    """The fork's client and the FastAPI route agree on the multipart field names."""
    pytest.importorskip("voice_engine.backend_client")
    from voice_engine.backend_client import BackendClient

    seen: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.content)
        return httpx.Response(200, json={"utterance_id": "u", "created": True})

    async def run() -> dict[str, Any]:
        client = BackendClient(
            base_url="http://backend",
            service_token=SERVICE_TOKEN,
            transport=httpx.MockTransport(handler),
        )
        try:
            return dict(
                await client.post_utterance(
                    "session-1", turn_index=2, speaker="learner", wav=_wav(100)
                )
            )
        finally:
            await client.aclose()

    body = asyncio.run(run())
    assert body["created"] is True
    payload = seen[0]
    assert b'name="session_id"' in payload and b"session-1" in payload
    assert b'name="turn_index"' in payload and b"2" in payload
    assert b'name="speaker"' in payload and b"learner" in payload
    assert b'name="file"; filename="turn-2.wav"' in payload
    assert b"RIFF" in payload, "the WAV itself is the file part"


# --------------------------------------------------------------------------- #
# Provider contract (no network: MockTransport)
# --------------------------------------------------------------------------- #
def test_the_assemblyai_submit_body_pins_disfluencies_and_no_formatting() -> None:
    client = AssemblyAIClient(
        api_key="k",  # noqa: S106 - fake key, never used off the mock transport
        model="assemblyai-stt-3-7",
        params={"disfluencies": True, "format_text": False},
    )
    body = client.submit_payload("https://cdn.example/turn.wav")
    assert body["disfluencies"] is True
    assert body["format_text"] is False
    assert body["speech_models"] == ["assemblyai-stt-3-7"]
    assert body["audio_url"] == "https://cdn.example/turn.wav"
    assert "speech_model" not in body, "the deprecated scalar field is not sent"


def test_the_provider_words_keep_their_timestamps_and_punctuation() -> None:
    parsed = parse_transcript(
        {
            "id": "tr_1",
            "status": "completed",
            "text": "Um, I was like, uh, late.",
            "audio_duration": 2.5,
            "words": [
                {"text": "Um", "start": 0, "end": 120, "confidence": 0.9},
                {"text": "I", "start": 200, "end": 260},
                {"text": "late", "punctuated_word": "late.", "start": 2000, "end": 2200},
                {"text": "no-timing"},
            ],
        },
        model="assemblyai-stt-3-7",
    )
    assert [word.text for word in parsed.words] == ["Um", "I", "late."]
    assert parsed.words[-1].end_ms == 2200.0
    assert parsed.audio_duration_ms == 2500.0
    assert parsed.model == "assemblyai-stt-3-7"


def test_the_real_client_uploads_submits_and_polls_without_a_socket() -> None:
    """The whole provider flow against ``httpx.MockTransport`` (no network)."""
    from app.ext.verbatim.errors import VerbatimAuthError

    requests: list[httpx.Request] = []
    completed = {
        "id": "tr_9",
        "status": "completed",
        "text": "Um, I was like, uh, late.",
        "audio_duration": 2.4,
        "speech_model_used": "assemblyai-stt-3-7",
        "words": [
            {"text": "Um", "start": 0, "end": 120},
            {"text": "late", "start": 2000, "end": 2200},
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/v2/upload":
            assert request.headers["authorization"] == "test-key"
            assert request.content == _wav(100)
            return httpx.Response(200, json={"upload_url": "https://cdn.example/turn.wav"})
        if request.url.path == "/v2/transcript" and request.method == "POST":
            return httpx.Response(200, json={"id": "tr_9", "status": "queued"})
        if request.url.path == "/v2/transcript/tr_9":
            return httpx.Response(200, json=completed)
        return httpx.Response(404, json={"error": "unexpected"})

    async def run() -> tuple[Any, list[httpx.Request]]:
        client = AssemblyAIClient(
            api_key="test-key",
            model="assemblyai-stt-3-7",
            params={"disfluencies": True, "format_text": False},
            base_url="https://api.assemblyai.test/v2",
            transport=httpx.MockTransport(handler),
        )
        try:
            return await client.transcribe(_wav(100)), requests
        finally:
            await client.aclose()

    result, calls = asyncio.run(run())
    assert [call.url.path for call in calls] == [
        "/v2/upload",
        "/v2/transcript",
        "/v2/transcript/tr_9",
    ]
    submit = json.loads(calls[1].content)
    assert submit["disfluencies"] is True
    assert submit["format_text"] is False
    assert submit["speech_models"] == ["assemblyai-stt-3-7"]
    assert result.text == "Um, I was like, uh, late."
    assert [word.text for word in result.words] == ["Um", "late"]
    assert result.audio_duration_ms == 2400.0

    def unauthorised(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "Authentication error"})

    async def fail() -> None:
        client = AssemblyAIClient(
            api_key="wrong",
            model="assemblyai-stt-3-7",
            base_url="https://api.assemblyai.test/v2",
            transport=httpx.MockTransport(unauthorised),
        )
        try:
            await client.transcribe(_wav(50))
        finally:
            await client.aclose()

    with pytest.raises(VerbatimAuthError):
        asyncio.run(fail())


def test_the_live_budget_is_estimated_from_the_wav_duration(tmp_path: Path) -> None:
    from eval import eval_verbatim as evaluator

    audio_root = tmp_path / "golden"
    audio_root.mkdir()
    (audio_root / "g01_free_speech.wav").write_bytes(_wav(3600))
    # The versioned manifest has no recordings yet (H1 is the human blocker), so the
    # budget check is exercised with a recorded sample of the same shape.
    manifest = Manifest(
        version=1,
        audio_root=str(audio_root),
        samples=(
            Sample(
                id="g01",
                kind="baseline",
                status="recorded",
                audio="g01_free_speech.wav",
                intended_text="(free speech)",
                expected_verbatim="(free speech)",
            ),
        ),
    )
    estimated, present = evaluator.estimate_live_cost(manifest, audio_root)
    assert [sample.id for sample in present] == ["g01"]
    # 3.6 s of audio at US$ 0.21/h = US$ 0.00021 (the price comes from providers.yaml).
    assert estimated == pytest.approx(3.6 * 0.21 / 3600.0, rel=1e-3)


def test_the_object_key_helper_accepts_both_uri_forms() -> None:
    assert object_key("utterances/1/s/u.wav") == "utterances/1/s/u.wav"
    assert object_key("s3://bucket/utterances/1/s/u.wav") == "utterances/1/s/u.wav"


# --------------------------------------------------------------------------- #
# OpenAI verbatim (gpt-transcribe + the time-boxed whisper-1 timing pass)
# --------------------------------------------------------------------------- #
def _openai_transcriber(handler: Any, *, today: Any = None) -> OpenAITranscriber:
    """The canonical ``stt_verbatim`` profile over an offline transport."""
    spec = ext_config.profile("stt_verbatim")
    return OpenAITranscriber(
        api_key="sk-openai-verbatim-test",
        model=str(spec["model"]),
        params=dict(spec["params"]),
        base_url="https://openai.test/v1",
        transport=httpx.MockTransport(handler),
        today=today,
    )


async def test_the_openai_primary_pass_sends_the_verbatim_prompt() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"text": "Um, I was like, uh, late."})

    transcriber = _openai_transcriber(handler, today=lambda: date(2027, 3, 1))
    try:
        result = await transcriber.transcribe(_wav(1000))
    finally:
        await transcriber.aclose()

    spec = ext_config.profile("stt_verbatim")
    assert len(requests) == 1, "after the whisper-1 shutdown there is one pass only"
    request = requests[0]
    body = request.content
    assert request.url.path == f"/v1/{TRANSCRIPTIONS_PATH}"
    assert request.headers["authorization"] == "Bearer sk-openai-verbatim-test"
    assert request.headers["content-type"].startswith("multipart/form-data")
    assert b'name="model"' in body and spec["model"].encode() in body
    assert b'name="response_format"' in body and b"json" in body
    assert b'name="prompt"' in body
    assert spec["params"]["prompt"].split(".")[0].encode() in body
    assert b'name="file"; filename="turn.wav"' in body
    assert b"RIFF" in body, "the WAV itself is the file part"

    assert result.text == "Um, I was like, uh, late."
    assert result.words is None, "gpt-transcribe has no word timings"
    assert result.model == spec["model"]
    assert transcriber.provider == "openai"


async def test_the_timing_window_adds_the_whisper_pass_with_word_timestamps() -> None:
    requests: list[httpx.Request] = []
    timing_payload = {
        "text": "Um, I was like, uh, late.",
        "duration": 2.4,
        "language": "en",
        "words": [
            {"word": "Um", "start": 0.0, "end": 0.12},
            {"word": "late", "start": 2.0, "end": 2.2},
        ],
        "segments": [{"id": 0, "start": 0.0, "end": 2.2, "text": "Um, late."}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if b'name="timestamp_granularities[]"' in request.content:
            return httpx.Response(200, json=timing_payload)
        return httpx.Response(200, json={"text": "Um, I was like, uh, late."})

    transcriber = _openai_transcriber(handler, today=lambda: date(2026, 12, 2))
    try:
        result = await transcriber.transcribe(_wav(2400))
    finally:
        await transcriber.aclose()

    spec = ext_config.profile("stt_verbatim")
    assert len(requests) == 2
    timing = requests[1].content
    assert b'name="model"' in timing and spec["params"]["timing_model"].encode() in timing
    assert b"verbose_json" in timing
    assert timing.count(b'name="timestamp_granularities[]"') == 2
    assert b"word" in timing and b"segment" in timing

    assert result.words is not None
    assert [word.text for word in result.words] == ["Um", "late"]
    assert result.words[1].start_ms == pytest.approx(2000.0)
    assert result.words[1].end_ms == pytest.approx(2200.0)
    assert result.audio_duration_ms == pytest.approx(2400.0)
    assert result.language_code == "en"
    # With the timeline the full metric set is measurable again.
    metrics = compute_metrics(result.words, duration_ms=result.audio_duration_ms)
    assert metrics.timings_measured is True
    assert metrics.mean_length_run is not None
    assert metrics.long_pause_count == 1


async def test_after_the_timing_deadline_the_timings_are_not_measured() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"text": "Um, I think so."})

    transcriber = _openai_transcriber(handler, today=lambda: date(2027, 3, 1))
    try:
        result = await transcriber.transcribe(_wav(3000))
    finally:
        await transcriber.aclose()

    assert transcriber.timing_enabled() is False
    assert len(requests) == 1
    assert result.words is None
    metrics = compute_metrics(None, duration_ms=3000, text=result.text)
    assert metrics.words == 4
    assert metrics.wpm == pytest.approx(80.0)
    assert metrics.articulation_rate is None
    assert metrics.mean_length_run is None
    assert metrics.long_pause_count is None
    assert metrics.timings_measured is False


async def test_a_failed_timing_pass_keeps_the_verbatim_evidence() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if b'name="timestamp_granularities[]"' in request.content:
            return httpx.Response(503, json={"error": "busy"})
        return httpx.Response(200, json={"text": "Um, I think so."})

    transcriber = _openai_transcriber(handler, today=lambda: date(2026, 12, 2))
    try:
        result = await transcriber.transcribe(_wav(3000))
    finally:
        await transcriber.aclose()

    assert result.text == "Um, I think so."
    assert result.words is None, "a failed timing pass never fabricates a timeline"


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, "VerbatimAuthError"),
        (403, "VerbatimAuthError"),
        (429, "VerbatimRateLimitError"),
        (500, "VerbatimProviderError"),
    ],
)
async def test_the_openai_transcription_errors_are_typed(
    status: int, error: str
) -> None:
    from app.ext.verbatim import errors as verbatim_errors

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": "rejected"})

    transcriber = _openai_transcriber(handler, today=lambda: date(2027, 3, 1))
    expected = getattr(verbatim_errors, error)
    try:
        with pytest.raises(expected):
            await transcriber.transcribe(_wav(100))
    finally:
        await transcriber.aclose()


async def test_an_openai_timeout_is_a_typed_error() -> None:
    from app.ext.verbatim.errors import VerbatimTimeoutError

    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    transcriber = _openai_transcriber(handler, today=lambda: date(2027, 3, 1))
    try:
        with pytest.raises(VerbatimTimeoutError):
            await transcriber.transcribe(_wav(100))
    finally:
        await transcriber.aclose()


def test_parse_words_keeps_seconds_as_milliseconds() -> None:
    words = parse_words(
        {
            "words": [
                {"word": "Um", "start": 0.0, "end": 0.12},
                {"word": "late", "start": 2.0, "end": 2.2},
                {"word": "no-timing"},
            ]
        }
    )
    assert [(word.text, word.start_ms, word.end_ms) for word in words] == [
        ("Um", 0.0, 120.0),
        ("late", 2000.0, 2200.0),
    ]


def test_the_worker_selects_the_transcriber_by_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.ext.verbatim import openai_transcribe as openai_module
    from app.ext.verbatim.errors import VerbatimConfigurationError

    spec = ext_config.profile("stt_verbatim")
    monkeypatch.setattr(openai_module, "openai_effective_key", lambda settings=None: "sk-test")
    transcriber = worker_module.build_transcriber()
    assert isinstance(transcriber, OpenAITranscriber)
    assert transcriber.model == spec["model"]

    fork_spec = {"provider": "assemblyai", "model": "assemblyai-stt-3-7", "params": {}}
    monkeypatch.setattr(ext_config, "profile", lambda name: dict(fork_spec))
    from app.ext.core.settings import get_settings

    monkeypatch.setenv("ASSEMBLYAI_API_KEY", "fork-key")
    get_settings.cache_clear()
    try:
        fork = worker_module.build_transcriber()
    finally:
        get_settings.cache_clear()
    assert isinstance(fork, AssemblyAIClient)

    monkeypatch.setattr(ext_config, "profile", lambda name: {"provider": "none"})
    with pytest.raises(VerbatimConfigurationError, match="provider"):
        worker_module.build_transcriber()


def test_without_word_timings_only_the_text_metrics_are_measured() -> None:
    """Plan BYOK §0.3: WPM and fillers survive; MLR and pauses are not measured."""
    text = "Um, I was like, uh, thinking about the deadline."
    metrics = compute_metrics(None, duration_ms=6000, text=text)

    assert metrics.words == 9
    assert metrics.fillers == 3
    assert metrics.fillers_per_100_words == pytest.approx(33.33, abs=0.01)
    assert metrics.wpm == pytest.approx(90.0)
    assert metrics.articulation_rate is None
    assert metrics.mean_length_run is None
    assert metrics.long_pause_count is None
    assert metrics.timings_measured is False
    # An empty timeline is a different fact from an unmeasured one.
    assert compute_metrics([]).timings_measured is True

    payload = words_payload(None, duration_ms=6000, metrics=metrics)
    assert payload["words"] == []
    assert payload["timings_measured"] is False
    assert payload["metrics"]["mean_length_run"] is None


async def test_a_turn_without_timings_writes_the_partial_metrics(
    session, patched_scope, audio_store, bus: EventBus
) -> None:
    voice_session, row = await _transcribed_turn(session, audio_store, wav=_wav(3000))
    text = "Um, I was like, uh, thinking about the deadline."
    transcriber = FakeTranscriber(
        transcript_from_text(
            text, duration_ms=3000, with_words=False, model="gpt-transcribe"
        ),
        provider="openai",
        model="gpt-transcribe",
    )

    outcome = await worker_module.handle(
        _envelope(row.id, voice_session.id),
        transcriber=transcriber,
        store=UtteranceAudioStore(audio_store),
    )

    assert outcome.updated is True
    stored = await _utterance(session, row.id)
    assert stored.transcript_verbatim == text
    assert stored.filler_count == 3
    assert stored.wpm == pytest.approx(180.0), "9 words in 3 s of turn"
    assert stored.articulation_rate is None, "not measured, never invented"
    assert stored.mean_length_run is None
    assert stored.long_pause_count is None
    assert stored.words_json is not None
    assert stored.words_json["words"] == []
    assert stored.words_json["timings_measured"] is False
    assert stored.words_json["metrics"]["long_pause_count"] is None

    usage = (
        await session.execute(
            select(ProviderUsage).where(ProviderUsage.session_id == voice_session.id)
        )
    ).scalars().all()
    assert len(usage) == 1
    assert usage[0].provider == "openai"
    assert usage[0].model == "gpt-transcribe"
