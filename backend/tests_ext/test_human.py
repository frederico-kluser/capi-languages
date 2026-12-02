"""Tests of the human-conversation loop (ROADMAP §7 T7.5).

Offline only: no provider is called.  The suite covers the three entry paths
(post-session form, pasted transcript, uploaded recording), the asynchronous
``human_ingest`` worker (diarisation + per-turn WAV slicing), the CAPT/audit chain
with fakes, and the card provenance rule: a synthesis of a ``human_upload`` session
creates ``ep.spoken_cards.source = 'human_session'`` while a normal voice session
keeps ``'insight'``.
"""

from __future__ import annotations

import io
import json
import sys
import uuid
import wave
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

REPO_ROOT = Path(__file__).resolve().parents[2]
ROUTER_PACKAGE = REPO_ROOT / "packages" / "llm_router"
if str(ROUTER_PACKAGE) not in sys.path:
    sys.path.insert(0, str(ROUTER_PACKAGE))

from app.ext.api import PUBLIC_PREFIX, build_router  # noqa: E402
from app.ext.api import human as human_api  # noqa: E402
from app.ext.api.deps import CurrentUser, current_user  # noqa: E402
from app.ext.audit import tracker  # noqa: E402
from app.ext.db.models import (  # noqa: E402
    Activity,
    SessionInsight,
    SpokenCard,
    Utterance,
    VoiceSession,
)
from app.ext.events import Envelope  # noqa: E402
from app.ext.insights import worker as insights_worker  # noqa: E402
from app.ext.insights.synthesizer import DIAGNOSTIC_PROFILE  # noqa: E402
from app.ext.integrations.human import (  # noqa: E402
    KIND_HUMAN_UPLOAD,
    STATUS_FAILED,
    STATUS_INGESTED,
    STATUS_INGESTING,
    STATUS_PENDING,
    HumanConsentError,
    HumanManifest,
    HumanManifestStore,
    HumanProviderError,
    create_audio_session,
    create_form_session,
    create_transcript_session,
    get_manifest_store,
    load_status,
    parse_diarization,
    parse_form_notes,
    parse_transcript,
    select_learner_speaker,
    set_manifest_store,
    wav_slice,
)
from app.ext.integrations.human import worker as human_worker  # noqa: E402
from app.ext.integrations.human.diarization import (  # noqa: E402
    AssemblyAIDiarizer,
)
from app.ext.integrations.human.fakes import FakeDiarizer, diarized, words_for  # noqa: E402
from app.ext.integrations.human.manifest import manifest_key  # noqa: E402
from app.ext.integrations.human.schemas import HumanSessionOut  # noqa: E402
from app.ext.integrations.human.status import derive_status  # noqa: E402
from app.ext.integrations.human.transcript import SPEAKER_LEARNER  # noqa: E402
from app.ext.tts.cache import MemoryTTSStore  # noqa: E402
from app.ext.verbatim.storage import set_audio_store  # noqa: E402
from llm_router import FakeRouter, set_router  # noqa: E402

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
USER = 21
OTHER_USER = 22
RATE = 16_000
CONVERSATION_SECONDS = 8.0

FORM_NOTES = {
    "blocked": "Não consegui recusar o prazo sem parecer evasivo.",
    "corrections": "O professor disse que 'I'd push back on that deadline' soa melhor.",
    "context": "Reunião semanal com o cliente.",
}

TRANSCRIPT_TURNS = [
    {"speaker": "learner", "text": "is very important to align the scope before Monday"},
    {"speaker": "partner", "text": "Sure, let us align it.", "start_ms": 2600, "end_ms": 4200},
    {"speaker": "me", "text": "I will push back on the deadline, honestly."},
]

SEGMENTS: list[tuple[str, str, float, float]] = [
    (
        "A",
        "The team said the timeline is tight, but is very important to align the scope.",
        0.0,
        2600.0,
    ),
    ("B", "Right, let us align it before Monday.", 2700.0, 4000.0),
    ("A", "I will push back on the deadline and ship the build on Friday.", 4100.0, 7600.0),
]


# --------------------------------------------------------------------------- #
# Environment and fixtures
# --------------------------------------------------------------------------- #
def wav_bytes(seconds: float = CONVERSATION_SECONDS, *, frequency: int = 220) -> bytes:
    """A deterministic PCM16 16 kHz mono WAV (the ADR-006 audit format)."""
    frames = int(seconds * RATE)
    del frequency  # silence keeps the file small and has no audible artefact
    payload = b"\x00\x00" * frames
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(RATE)
        target.writeframes(payload)
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def human_environment() -> AsyncIterator[None]:
    from app.ext.core.settings import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def stores() -> AsyncIterator[MemoryTTSStore]:
    """One in-memory object store for the audio, the manifests and the dossier."""
    store = MemoryTTSStore(bucket="ep-test")
    set_audio_store(store)
    set_manifest_store(store)
    yield store
    set_audio_store(None)
    set_manifest_store(None)


@pytest.fixture(autouse=True)
def no_router_leak() -> AsyncIterator[None]:
    yield
    set_router(None)


@pytest.fixture
def manifests() -> HumanManifestStore:
    return HumanManifestStore(MemoryTTSStore())


def build_app(*, user_id: int = USER) -> FastAPI:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("human",)))
    application.dependency_overrides[current_user] = lambda: CurrentUser(id=user_id)
    return application


def client(application: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://test")


@pytest.fixture
def patched_scope(session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        yield session

    monkeypatch.setattr(human_api, "session_scope", scope)


def _fixed_scope(session: Any) -> Any:
    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        yield session

    return scope


async def _human_session(session: Any, session_id: uuid.UUID) -> VoiceSession:
    row = await session.get(VoiceSession, session_id)
    assert row is not None
    return row


async def _utterances(session: Any, session_id: uuid.UUID) -> list[Utterance]:
    statement = (
        select(Utterance)
        .where(Utterance.session_id == session_id)
        .order_by(Utterance.turn_index.asc())
    )
    return list((await session.execute(statement)).scalars().all())


# --------------------------------------------------------------------------- #
# Payload validation
# --------------------------------------------------------------------------- #
def test_parse_transcript_maps_speaker_aliases() -> None:
    turns = parse_transcript(
        json.dumps(
            [
                {"speaker": "me", "text": "I said hello."},
                {"speaker": "partner", "text": "They replied.", "start_ms": 1000, "end_ms": 2500},
            ]
        )
    )
    assert [turn.speaker for turn in turns] == [SPEAKER_LEARNER, "other"]
    assert turns[1].duration_ms == 1_500


def test_parse_transcript_accepts_an_object_with_turns() -> None:
    turns = parse_transcript({"turns": [{"speaker": "learner", "text": "Hello."}]})
    assert len(turns) == 1 and turns[0].text == "Hello."


@pytest.mark.parametrize(
    "payload",
    [
        "[]",
        "not json",
        json.dumps([{"speaker": "partner", "text": "no learner here"}]),
        json.dumps([{"speaker": "ghost", "text": "who am I"}]),
        json.dumps([{"speaker": "learner", "text": "   "}]),
        json.dumps({"turns": "not a list"}),
    ],
)
def test_parse_transcript_rejects_malformed_payloads(payload: str) -> None:
    with pytest.raises(Exception):  # noqa: B017 - one typed error per branch
        parse_transcript(payload)


def test_parse_form_notes_composes_the_learner_turn() -> None:
    notes = parse_form_notes(json.dumps(FORM_NOTES))
    text = notes.as_text()
    assert text.startswith("[Notas da sessão humana")
    assert "O que travou: Não consegui recusar" in text
    assert "Correções recebidas: O professor disse" in text
    assert "Contexto: Reunião semanal" in text


@pytest.mark.parametrize(
    "payload",
    [
        "{}",
        "not json",
        json.dumps({"corrections": "only corrections"}),
        json.dumps({"blocked": "x" * 3_000}),
    ],
)
def test_parse_form_notes_rejects_malformed_payloads(payload: str) -> None:
    with pytest.raises(Exception):  # noqa: B017 - one typed error per branch
        parse_form_notes(payload)


# --------------------------------------------------------------------------- #
# Manifest sidecar
# --------------------------------------------------------------------------- #
async def test_manifest_roundtrip_and_corruption(manifests: HumanManifestStore) -> None:
    manifest = HumanManifest(
        session_id="s-1",
        user_id=USER,
        mode="audio",
        consent=True,
        consent_at="2026-12-02T12:00:00Z",
        learner_speaker="A",
        status=STATUS_PENDING,
        source="italki",
        counts={"segments": 3},
        created_at="2026-12-02T12:00:00Z",
        updated_at="2026-12-02T12:00:00Z",
    )
    await manifests.save(manifest)
    loaded = await manifests.load(USER, "s-1")
    assert loaded == manifest
    assert manifest_key(USER, "s-1") in manifests.store.objects

    key = manifest_key(USER, "s-1")
    manifests.store.objects[key] = b"[]"
    assert await manifests.load(USER, "s-1") is None
    assert await manifests.load(USER, "missing") is None


# --------------------------------------------------------------------------- #
# Diarisation
# --------------------------------------------------------------------------- #
def test_parse_diarization_normalises_segments() -> None:
    payload = {
        "id": "tr_1",
        "audio_duration": 8.0,
        "speech_model_used": "assemblyai-stt-3-7",
        "utterances": [
            {
                "speaker": "B",
                "text": "Right.",
                "start": 3000,
                "end": 4200,
                "words": [{"text": "Right", "start": 3000, "end": 3500, "confidence": 0.9}],
            },
            {
                "speaker": "A",
                "text": "We need to ship.",
                "start": 0,
                "end": 2500,
                "words": [{"text": "We", "start": 0, "end": 200}],
            },
        ],
    }
    result = parse_diarization(payload, model="assemblyai-stt-3-7")
    assert [segment.speaker for segment in result.segments] == ["A", "B"]
    assert result.segments[0].duration_ms == 2_500
    assert result.segments[0].words[0].text == "We"
    assert result.speakers() == ("A", "B")
    assert result.totals_ms() == {"A": 2_500, "B": 1_200}


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"utterances": "no"},
        {"utterances": [{"speaker": "A", "text": "", "start": 0, "end": 1}]},
        {"utterances": [{"speaker": "A", "text": "x", "start": 5, "end": 5}]},
        {"utterances": [{"speaker": "A", "text": "x", "start": None, "end": 1}]},
    ],
)
def test_parse_diarization_rejects_malformed_payloads(payload: dict[str, Any]) -> None:
    with pytest.raises(HumanProviderError):
        parse_diarization(payload, model="m")


def test_select_learner_speaker_prefers_the_declared_label() -> None:
    result = diarized(SEGMENTS)
    assert select_learner_speaker(result, "B") == "B"
    assert select_learner_speaker(result) == "A", "the dominant voice is the learner"
    with pytest.raises(HumanProviderError):
        select_learner_speaker(result, "Z")


def test_wav_slice_is_an_exact_excerpt() -> None:
    audio = wav_bytes(4.0)
    excerpt = wav_slice(audio, 1_000, 2_500)
    with wave.open(io.BytesIO(excerpt), "rb") as reader:
        assert reader.getframerate() == RATE
        assert reader.getnchannels() == 1
        assert reader.getsampwidth() == 2
        assert reader.getnframes() == int(1.5 * RATE)
    clamped = wav_slice(audio, 3_500, 99_000)
    with wave.open(io.BytesIO(clamped), "rb") as reader:
        assert reader.getnframes() == int(0.5 * RATE)
    with pytest.raises(HumanProviderError):
        wav_slice(audio, 5_000, 6_000)


def test_assemblyai_diarizer_requests_speaker_labels() -> None:
    client = AssemblyAIDiarizer(api_key="key", model="assemblyai-stt-3-7")
    payload = client.submit_payload("https://upload.test/a.wav")
    assert payload["speaker_labels"] is True
    assert payload["speech_models"] == ["assemblyai-stt-3-7"]
    assert payload["disfluencies"] is True


async def test_assemblyai_diarizer_refuses_single_speaker_transcription() -> None:
    client = AssemblyAIDiarizer(api_key="key", model="assemblyai-stt-3-7")
    with pytest.raises(HumanProviderError):
        await client.transcribe(b"wav")


def test_fake_diarizer_protocol() -> None:
    fake = FakeDiarizer(diarized(SEGMENTS))
    assert fake.provider == "assemblyai"
    assert words_for("one two", start_ms=1000)[0].start_ms == 1_000


# --------------------------------------------------------------------------- #
# Synchronous creation paths
# --------------------------------------------------------------------------- #
async def test_form_session_turns_the_report_into_one_learner_turn(
    session: Any, manifests: HumanManifestStore
) -> None:
    record = await create_form_session(
        session,
        user_id=USER,
        notes=parse_form_notes(json.dumps(FORM_NOTES)),
        source="italki",
        context="weekly client call",
        manifest_store=manifests,
        now=NOW,
    )
    row = await _human_session(session, record.session_id)
    assert row.kind == KIND_HUMAN_UPLOAD
    assert row.engine == "none"
    assert row.audit_status == "complete"
    assert row.ended_at is not None
    turns = await _utterances(session, record.session_id)
    assert len(turns) == 1
    assert turns[0].speaker == "learner"
    assert "O que travou" in (turns[0].transcript_verbatim or "")
    manifest = await manifests.load(USER, str(record.session_id))
    assert manifest is not None
    assert manifest.mode == "form"
    assert manifest.consent is True
    assert manifest.source == "italki"
    assert record.event == "session.audit_complete"
    assert record.payload == {"session_id": str(record.session_id), "status": "complete"}


async def test_transcript_session_keeps_both_speakers(
    session: Any, manifests: HumanManifestStore
) -> None:
    turns = parse_transcript(json.dumps(TRANSCRIPT_TURNS))
    record = await create_transcript_session(
        session,
        user_id=USER,
        turns=turns,
        manifest_store=manifests,
        now=NOW,
    )
    rows = await _utterances(session, record.session_id)
    assert [row.speaker for row in rows] == ["learner", "other", "learner"]
    assert rows[1].duration_ms == 1_600
    assert rows[2].transcript_verbatim == "I will push back on the deadline, honestly."
    assert record.event == "session.audit_complete"


async def test_audio_session_stores_the_sentinel_turn(
    session: Any, manifests: HumanManifestStore
) -> None:
    from app.ext.verbatim.storage import get_audio_store

    record = await create_audio_session(
        session,
        user_id=USER,
        wav=wav_bytes(),
        original_filename="call.wav",
        learner_speaker="A",
        source="Toastmasters",
        manifest_store=manifests,
        audio_store=get_audio_store(),
        now=NOW,
    )
    row = await _human_session(session, record.session_id)
    assert row.audit_status == "pending"
    turns = await _utterances(session, record.session_id)
    assert len(turns) == 1
    assert turns[0].speaker == "learner"
    assert turns[0].audio_s3_uri
    assert turns[0].duration_ms and turns[0].duration_ms > 7_000
    manifest = await manifests.load(USER, str(record.session_id))
    assert manifest is not None
    assert manifest.mode == "audio"
    assert manifest.audio_utterance_id == str(turns[0].id)
    assert manifest.learner_speaker == "A"
    assert record.event == "session.ended"
    assert record.payload["kind"] == KIND_HUMAN_UPLOAD


# --------------------------------------------------------------------------- #
# Asynchronous ingest worker
# --------------------------------------------------------------------------- #
async def test_ingest_ignores_a_regular_voice_session(
    session: Any, manifests: HumanManifestStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    voice = VoiceSession(user_id=USER, kind="conversation", engine="cascade", started_at=NOW)
    session.add(voice)
    await session.flush()
    diarizer = FakeDiarizer(diarized(SEGMENTS))
    monkeypatch.setattr(human_worker, "session_scope", _fixed_scope(session))
    outcome = await human_worker.ingest(voice.id, diarizer=diarizer, manifest_store=manifests)
    assert outcome.reason == "not_human"
    assert diarizer.call_count == 0


async def test_ingest_of_a_form_session_is_a_noop(
    session: Any, manifests: HumanManifestStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = await create_form_session(
        session,
        user_id=USER,
        notes=parse_form_notes(json.dumps(FORM_NOTES)),
        manifest_store=manifests,
        now=NOW,
    )
    monkeypatch.setattr(human_worker, "session_scope", _fixed_scope(session))
    outcome = await human_worker.ingest(
        record.session_id, diarizer=FakeDiarizer(diarized(SEGMENTS)), manifest_store=manifests
    )
    assert outcome.reason == "not_audio"


async def test_a_session_without_manifest_is_reported(
    session: Any, manifests: HumanManifestStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.ext.verbatim.storage import get_audio_store

    record = await create_audio_session(
        session,
        user_id=USER,
        wav=wav_bytes(),
        original_filename=None,
        learner_speaker=None,
        manifest_store=HumanManifestStore(MemoryTTSStore()),
        audio_store=get_audio_store(),
        now=NOW,
    )
    monkeypatch.setattr(human_worker, "session_scope", _fixed_scope(session))
    outcome = await human_worker.ingest(record.session_id, manifest_store=manifests)
    assert outcome.reason == "no_manifest"


async def test_ingest_writes_only_the_learners_audio_turns(
    session: Any,
    manifests: HumanManifestStore,
    bus: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.ext.verbatim.storage import get_audio_store

    record = await create_audio_session(
        session,
        user_id=USER,
        wav=wav_bytes(),
        original_filename="italki.wav",
        learner_speaker=None,
        manifest_store=manifests,
        audio_store=get_audio_store(),
        now=NOW,
    )
    sentinel_id = (await _utterances(session, record.session_id))[0].id
    events = bus.subscribe("utterance.recorded")
    diarizer = FakeDiarizer(diarized(SEGMENTS))
    monkeypatch.setattr(human_worker, "session_scope", _fixed_scope(session))

    outcome = await human_worker.ingest(
        record.session_id, diarizer=diarizer, manifest_store=manifests
    )

    assert outcome.status == "ingested"
    assert outcome.learner_speaker == "A"
    assert (outcome.segments, outcome.learner_turns, outcome.other_turns) == (3, 2, 1)
    turns = await _utterances(session, record.session_id)
    assert sentinel_id not in {turn.id for turn in turns}, "the sentinel turn is replaced"
    learner = [turn for turn in turns if turn.speaker == "learner"]
    other = [turn for turn in turns if turn.speaker == "other"]
    assert len(learner) == 2 and len(other) == 1
    assert [turn.turn_index for turn in turns] == [0, 1, 2]
    for turn in learner:
        assert turn.transcript_verbatim
        assert turn.audio_s3_uri, "each learner segment is stored as its own WAV"
        assert turn.words_json and turn.filler_count is not None
        assert turn.wpm is not None, "the measured timeline produces fluency metrics"
    assert other[0].audio_s3_uri is None, "the partner's voice is never stored as the learner's"
    assert other[0].transcript_verbatim == "Right, let us align it before Monday."

    published = [events.get_nowait() for _ in range(outcome.published)]
    assert len(published) == 2
    assert {event.payload["utterance_id"] for event in published} == {
        str(turn.id) for turn in learner
    }
    assert all(event.payload["audio_s3_uri"] for event in published)

    manifest = await manifests.load(USER, str(record.session_id))
    assert manifest is not None
    assert manifest.status == STATUS_INGESTED
    assert manifest.learner_speaker == "A"
    assert manifest.counts == {"segments": 3, "learner_turns": 2, "other_turns": 1}

    reuse = await human_worker.ingest(
        record.session_id, diarizer=diarizer, manifest_store=manifests
    )
    assert reuse.reason == "already_ingested"
    assert diarizer.call_count == 1, "a second delivery never pays for a second diarisation"


async def test_ingest_records_the_provider_failure(
    session: Any, manifests: HumanManifestStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.ext.verbatim.storage import get_audio_store

    record = await create_audio_session(
        session,
        user_id=USER,
        wav=wav_bytes(),
        original_filename=None,
        learner_speaker=None,
        manifest_store=manifests,
        audio_store=get_audio_store(),
        now=NOW,
    )
    diarizer = FakeDiarizer(error=HumanProviderError("assemblyai is down"))
    monkeypatch.setattr(human_worker, "session_scope", _fixed_scope(session))
    with pytest.raises(HumanProviderError):
        await human_worker.ingest(record.session_id, diarizer=diarizer, manifest_store=manifests)
    manifest = await manifests.load(USER, str(record.session_id))
    assert manifest is not None
    assert manifest.status == STATUS_FAILED
    assert "assemblyai is down" in (manifest.error or "")


async def test_ingest_refuses_a_manifest_without_consent(
    session: Any, manifests: HumanManifestStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.ext.verbatim.storage import get_audio_store

    record = await create_audio_session(
        session,
        user_id=USER,
        wav=wav_bytes(),
        original_filename=None,
        learner_speaker=None,
        manifest_store=manifests,
        audio_store=get_audio_store(),
        now=NOW,
    )
    manifest = await manifests.load(USER, str(record.session_id))
    assert manifest is not None
    await manifests.save(
        HumanManifest(
            session_id=manifest.session_id,
            user_id=manifest.user_id,
            mode=manifest.mode,
            consent=False,
            consent_at=None,
            learner_speaker=manifest.learner_speaker,
            audio_utterance_id=manifest.audio_utterance_id,
            status=manifest.status,
            created_at=manifest.created_at,
            updated_at=manifest.updated_at,
        )
    )
    monkeypatch.setattr(human_worker, "session_scope", _fixed_scope(session))
    with pytest.raises(HumanConsentError):
        await human_worker.ingest(record.session_id, manifest_store=manifests)


async def test_worker_handle_ignores_other_events(
    session: Any, manifests: HumanManifestStore
) -> None:
    outcome = await human_worker.handle(
        Envelope(id="1", event="insights.ready", key="x", payload={}),
        manifest_store=manifests,
    )
    assert outcome.reason == "unexpected_event"


# --------------------------------------------------------------------------- #
# Status derivation
# --------------------------------------------------------------------------- #
def test_derive_status_matrix() -> None:
    manifest = HumanManifest(
        session_id="s",
        user_id=USER,
        mode="audio",
        consent=True,
        consent_at=None,
        status=STATUS_PENDING,
    )
    assert (
        derive_status(
            mode="audio",
            manifest=manifest,
            learner_total=0,
            learner_transcribed=0,
            insights_ready=False,
        )
        == "queued"
    )
    ingesting = HumanManifest(
        session_id="s",
        user_id=USER,
        mode="audio",
        consent=True,
        consent_at=None,
        status=STATUS_INGESTING,
    )
    assert (
        derive_status(
            mode="audio",
            manifest=ingesting,
            learner_total=0,
            learner_transcribed=0,
            insights_ready=False,
        )
        == "processing"
    )
    ingested = HumanManifest(
        session_id="s",
        user_id=USER,
        mode="audio",
        consent=True,
        consent_at=None,
        status=STATUS_INGESTED,
    )
    assert (
        derive_status(
            mode="audio",
            manifest=ingested,
            learner_total=3,
            learner_transcribed=1,
            insights_ready=False,
        )
        == "transcribing"
    )
    assert (
        derive_status(
            mode="audio",
            manifest=ingested,
            learner_total=3,
            learner_transcribed=3,
            insights_ready=False,
        )
        == "analyzing"
    )
    assert (
        derive_status(
            mode="audio",
            manifest=ingested,
            learner_total=3,
            learner_transcribed=3,
            insights_ready=True,
        )
        == "ready"
    )
    failed = HumanManifest(
        session_id="s",
        user_id=USER,
        mode="audio",
        consent=True,
        consent_at=None,
        status=STATUS_FAILED,
    )
    assert (
        derive_status(
            mode="audio",
            manifest=failed,
            learner_total=0,
            learner_transcribed=0,
            insights_ready=False,
        )
        == "failed"
    )
    assert (
        derive_status(
            mode="form",
            manifest=None,
            learner_total=1,
            learner_transcribed=1,
            insights_ready=False,
        )
        == "analyzing"
    )


# --------------------------------------------------------------------------- #
# HTTP surface
# --------------------------------------------------------------------------- #
async def test_http_form_upload_creates_the_session_and_announces_it(
    session: Any, patched_scope: None, bus: Any
) -> None:
    queue = bus.subscribe("session.audit_complete")
    application = build_app()
    async with client(application) as http:
        response = await http.post(
            "/api/ext/human-sessions",
            data={
                "mode": "form",
                "consent": "true",
                "notes": json.dumps(FORM_NOTES),
                "source": "italki",
                "context": "weekly client call",
            },
        )
    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["mode"] == "form"
    assert payload["status"] == "analyzing"
    assert payload["consent"] is True
    assert payload["status_url"] == f"/api/ext/human-sessions/{payload['session_id']}"
    event = queue.get_nowait()
    assert event.event == "session.audit_complete"
    assert event.payload["status"] == "complete"
    row = await _human_session(session, uuid.UUID(payload["session_id"]))
    assert row.user_id == USER and row.kind == KIND_HUMAN_UPLOAD


async def test_http_upload_requires_consent(session: Any, patched_scope: None) -> None:
    application = build_app()
    async with client(application) as http:
        response = await http.post(
            "/api/ext/human-sessions",
            data={"mode": "form", "consent": "false", "notes": json.dumps(FORM_NOTES)},
        )
    assert response.status_code == 422
    assert "consent" in response.json()["detail"].lower()
    assert (await session.scalar(select(VoiceSession).where(VoiceSession.user_id == USER))) is None


async def test_http_form_requires_the_notes(session: Any, patched_scope: None) -> None:
    async with client(build_app()) as http:
        response = await http.post(
            "/api/ext/human-sessions", data={"mode": "form", "consent": "true"}
        )
    assert response.status_code == 422
    assert "notes" in response.json()["detail"]


async def test_http_transcript_upload(patched_scope: None) -> None:
    async with client(build_app()) as http:
        response = await http.post(
            "/api/ext/human-sessions",
            data={
                "mode": "transcript",
                "consent": "true",
                "turns": json.dumps(TRANSCRIPT_TURNS),
            },
        )
    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["mode"] == "transcript"
    async with client(build_app()) as http:
        status = await http.get(payload["status_url"])
    assert status.status_code == 200
    body = status.json()
    assert body["mode"] == "transcript"
    assert body["status"] in {"analyzing", "ready"}
    assert body["progress"]["learner_turns"] == 2
    assert body["progress"]["transcribed_turns"] == 2


async def test_http_transcript_rejects_a_bad_payload(patched_scope: None) -> None:
    async with client(build_app()) as http:
        response = await http.post(
            "/api/ext/human-sessions",
            data={"mode": "transcript", "consent": "true", "turns": json.dumps([])},
        )
    assert response.status_code == 422


async def test_http_audio_upload_stores_the_recording(patched_scope: None, bus: Any) -> None:
    queue = bus.subscribe("session.ended")
    async with client(build_app()) as http:
        response = await http.post(
            "/api/ext/human-sessions",
            data={"mode": "audio", "consent": "true", "source": "italki", "learner_speaker": "A"},
            files={"file": ("call.wav", wav_bytes(), "audio/wav")},
        )
    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["mode"] == "audio"
    assert payload["status"] == "queued"
    event = queue.get_nowait()
    assert event.event == "session.ended"
    assert event.payload["kind"] == KIND_HUMAN_UPLOAD
    manifest = await get_manifest_store().load(USER, payload["session_id"])
    assert manifest is not None and manifest.mode == "audio" and manifest.learner_speaker == "A"


async def test_http_audio_upload_rejects_a_non_wav_file(patched_scope: None) -> None:
    async with client(build_app()) as http:
        response = await http.post(
            "/api/ext/human-sessions",
            data={"mode": "audio", "consent": "true"},
            files={"file": ("call.mp3", b"ID3 not a wav", "audio/mpeg")},
        )
    assert response.status_code == 422
    assert "WAV" in response.json()["detail"]


async def test_http_audio_upload_requires_the_file(patched_scope: None) -> None:
    async with client(build_app()) as http:
        response = await http.post(
            "/api/ext/human-sessions", data={"mode": "audio", "consent": "true"}
        )
    assert response.status_code == 422


async def test_http_status_is_scoped_to_the_learner(session: Any, patched_scope: None) -> None:
    async with client(build_app()) as http:
        created = await http.post(
            "/api/ext/human-sessions",
            data={"mode": "form", "consent": "true", "notes": json.dumps(FORM_NOTES)},
        )
    session_id = created.json()["session_id"]
    async with client(build_app(user_id=OTHER_USER)) as http:
        response = await http.get(f"/api/ext/human-sessions/{session_id}")
    assert response.status_code == 404
    async with client(build_app()) as http:
        unknown = await http.get(f"/api/ext/human-sessions/{uuid.uuid4()}")
    assert unknown.status_code == 404


async def test_http_routes_require_authentication() -> None:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("human",)))
    async with client(application) as http:
        response = await http.post(
            "/api/ext/human-sessions", data={"mode": "form", "consent": "true"}
        )
    assert response.status_code == 401


# --------------------------------------------------------------------------- #
# Insights consumption and card provenance
# --------------------------------------------------------------------------- #
def insight_doc(session_id: str, utterance_id: str) -> dict[str, Any]:
    """A schema-valid ``SessionInsights`` document quoting the learner turn."""
    return {
        "session_id": session_id,
        "summary_pt": "Sessão humana com um padrão sintático recorrente.",
        "strengths": [],
        "error_patterns": [
            {
                "taxonomy": "pro_drop_syntax",
                "pattern_key": "missing_dummy_it",
                "evidence": [{"utterance_id": utterance_id, "quote": "is very important to align"}],
                "correction": "It is very important to align the scope.",
                "explanation_pt": "O expletivo 'it' foi omitido.",
                "severity": 2,
                "is_recurring": True,
                "matched_error_node_id": None,
            }
        ],
        "collocations_missed": [],
        "pragmatic_note": None,
        "pronunciation_findings": [],
        "fluency_metrics": {
            "wpm": 110.0,
            "fillers_per_100w": 2.0,
            "mean_length_run": 8.0,
            "long_pauses": 1,
        },
        "cards": [
            {
                "error_pattern_ref": 0,
                "prompt_cue_pt": "Diga ao time que alinhar o escopo importa.",
                "target_sentence": "It is very important to align the scope.",
                "registers": {
                    "casual": "It really matters to align the scope.",
                    "native": "It is very important to align the scope.",
                    "formal": "It is essential that we align the scope.",
                },
                "target_ipa": "ɪt ɪz ˈveri ɪmˈpɔːtənt",
                "pb_trap_tip_pt": "Não omita o 'it' expletivo.",
                "tags": ["work"],
            }
        ],
        "activities": [
            {
                "type": "self_repair_drill",
                "title": "Autorreparo do expletivo it",
                "why_pt": "O padrão apareceu na conversa humana.",
                "error_pattern_ref": 0,
                "payload": {"items": ["is important", "it is important"]},
                "estimated_minutes": 5,
            }
        ],
        "suggested_words": [],
        "next_session_focus": [],
    }


def _fake_audio() -> Any:
    async def generate(payload: Any) -> dict[str, Any]:
        return {"reference_audio_url": "https://minio.test/cards/x/target_1.0.mp3"}

    return generate


async def _synthesize_with_fake_router(
    session: Any,
    monkeypatch: pytest.MonkeyPatch,
    session_id: uuid.UUID,
    *,
    quote_utterance_id: uuid.UUID,
) -> None:
    router = FakeRouter()
    router.queue_structured(
        DIAGNOSTIC_PROFILE, insight_doc(str(session_id), str(quote_utterance_id))
    )
    set_router(router)
    monkeypatch.setattr(insights_worker, "session_scope", _fixed_scope(session))
    monkeypatch.setattr("app.ext.insights.postprocess.generate_card_audio", _fake_audio())
    await insights_worker.handle_v2(
        Envelope(
            id="2-2",
            event="session.audit_complete",
            key=str(session_id),
            payload={"session_id": str(session_id), "status": "complete"},
        )
    )


async def test_a_human_transcript_synthesis_tags_the_cards_as_human_session(
    session: Any,
    manifests: HumanManifestStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = await create_transcript_session(
        session,
        user_id=USER,
        turns=parse_transcript(json.dumps(TRANSCRIPT_TURNS)),
        manifest_store=manifests,
        now=NOW,
    )
    learner = [
        row for row in await _utterances(session, record.session_id) if row.speaker == "learner"
    ]
    await _synthesize_with_fake_router(
        session, monkeypatch, record.session_id, quote_utterance_id=learner[0].id
    )
    insight = await session.scalar(
        select(SessionInsight).where(SessionInsight.session_id == record.session_id)
    )
    assert insight is not None and insight.version == 2
    cards = list(
        (
            await session.execute(
                select(SpokenCard).where(SpokenCard.source_session_id == record.session_id)
            )
        )
        .scalars()
        .all()
    )
    assert cards, "the human session must produce cards through the same pipeline"
    assert {card.source for card in cards} == {"human_session"}
    status = await load_status(
        session, session_id=record.session_id, user_id=USER, manifest_store=manifests
    )
    assert status.status == "ready"
    assert status.progress.insights_ready is True


async def test_a_voice_session_keeps_the_insight_card_source(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    voice = VoiceSession(user_id=USER, kind="conversation", engine="cascade", started_at=NOW)
    session.add(voice)
    await session.flush()
    utterance = Utterance(
        session_id=voice.id,
        user_id=USER,
        turn_index=1,
        speaker="learner",
        transcript_verbatim="The team said the timeline is tight, but is very important to align.",
    )
    session.add(utterance)
    await session.flush()
    await _synthesize_with_fake_router(
        session, monkeypatch, voice.id, quote_utterance_id=utterance.id
    )
    cards = list(
        (await session.execute(select(SpokenCard).where(SpokenCard.source_session_id == voice.id)))
        .scalars()
        .all()
    )
    assert cards and {card.source for card in cards} == {"insight"}


async def test_the_audio_path_closes_the_audit_and_synthesizes(
    session: Any,
    manifests: HumanManifestStore,
    bus: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Route-like creation → human_ingest → verbatim re-announce → audit → v2 cards."""
    from app.ext.verbatim.storage import get_audio_store
    from app.ext.verbatim.worker import handle as verbatim_handle

    record = await create_audio_session(
        session,
        user_id=USER,
        wav=wav_bytes(),
        original_filename="italki.wav",
        learner_speaker=None,
        manifest_store=manifests,
        audio_store=get_audio_store(),
        now=NOW,
    )
    monkeypatch.setattr(human_worker, "session_scope", _fixed_scope(session))
    diarizer = FakeDiarizer(diarized(SEGMENTS))
    ingest = await human_worker.ingest(
        record.session_id, diarizer=diarizer, manifest_store=manifests
    )
    assert ingest.learner_turns == 2
    learner = [
        row for row in await _utterances(session, record.session_id) if row.speaker == "learner"
    ]
    first = learner[0]

    # The existing T4.2 worker re-announces the verbatim that the diarisation already
    # persisted: no second provider call is paid for a turn that already has evidence.
    monkeypatch.setattr(
        "app.ext.verbatim.worker.session_scope", _fixed_scope(session), raising=False
    )
    ready_queue = bus.subscribe("utterance.verbatim_ready")
    verbatim = await verbatim_handle(
        Envelope(
            id="3-3",
            event="utterance.recorded",
            key=str(first.id),
            payload={"utterance_id": str(first.id), "session_id": str(record.session_id)},
        )
    )
    assert verbatim.updated is False and verbatim.reason == "already_done"
    assert ready_queue.get_nowait().event == "utterance.verbatim_ready"

    # CAPT is T5.1's job (covered by its own suite): here the measured evidence is
    # simulated on the rows so the audit closes exactly as it does in production.
    for turn in learner:
        turn.azure_capt_json = {
            "engine": "azure",
            "utterance_id": str(turn.id),
            "mode": "spontaneous",
            "reference_text": turn.transcript_verbatim,
            "overall": {"accuracy_score": 85.0},
            "words": [],
            "deviations": [],
        }
    await session.flush()

    monkeypatch.setattr(tracker, "session_scope", _fixed_scope(session))
    audit_queue = bus.subscribe(tracker.AUDIT_EVENT)
    audit = await tracker.track_session(
        record.session_id, timeout_s=5.0, poll_s=0.0, sleep=_no_sleep
    )
    assert audit.status == tracker.COMPLETE
    assert audit_queue.get_nowait().payload["status"] == tracker.COMPLETE

    await _synthesize_with_fake_router(
        session, monkeypatch, record.session_id, quote_utterance_id=first.id
    )
    cards = list(
        (
            await session.execute(
                select(SpokenCard).where(SpokenCard.source_session_id == record.session_id)
            )
        )
        .scalars()
        .all()
    )
    assert cards and {card.source for card in cards} == {"human_session"}
    status = await load_status(
        session, session_id=record.session_id, user_id=USER, manifest_store=manifests
    )
    assert status.status == "ready"
    assert status.progress.measured_turns == 2


async def _no_sleep(_seconds: float) -> None:
    return None


async def test_transcript_status_progress_is_committed_state(session: Any) -> None:
    """`load_status` counts the rows; it never guesses a percentage."""
    from app.ext.integrations.human.ingest import KIND_HUMAN_UPLOAD as KIND
    from app.ext.integrations.human.ingest import learner_turns

    voice = VoiceSession(user_id=USER, kind=KIND, engine="none", started_at=NOW)
    session.add(voice)
    await session.flush()
    for index in (1, 2):
        session.add(
            Utterance(
                session_id=voice.id,
                user_id=USER,
                turn_index=index,
                speaker="learner",
                transcript_verbatim="text" if index == 1 else None,
            )
        )
    await session.flush()
    rows = await learner_turns(session, voice.id)
    assert len(rows) == 2
    status = await load_status(
        session,
        session_id=voice.id,
        user_id=USER,
        manifest_store=HumanManifestStore(MemoryTTSStore()),
    )
    assert isinstance(status, HumanSessionOut)
    assert status.progress.learner_turns == 2
    assert status.progress.transcribed_turns == 1


def test_the_worker_group_is_registered_in_the_shared_seam() -> None:
    from app.ext.workers.__main__ import GROUPS

    assert GROUPS["human_ingest"] == (
        ("session.ended",),
        "app.ext.integrations.human.worker:handle",
    )
    assert human_worker.GROUP == "human_ingest"
    assert human_worker.EVENTS == ("session.ended",)


async def test_the_v1_pipeline_never_synthesizes_a_human_session(
    session: Any, manifests: HumanManifestStore
) -> None:
    """The v1 text-only worker runs on ``session.ended``: a human upload must be left
    to the v2 pipeline, which waits for the asynchronous ingest/audit evidence."""
    record = await create_transcript_session(
        session,
        user_id=USER,
        turns=parse_transcript(json.dumps(TRANSCRIPT_TURNS)),
        manifest_store=manifests,
        now=NOW,
    )
    outcome = await insights_worker.process_session(session, record.session_id)
    assert outcome is None
    assert (
        await session.scalar(
            select(SessionInsight).where(SessionInsight.session_id == record.session_id)
        )
    ) is None


async def test_a_human_form_produces_cards_and_activities_through_the_v2_pipeline(
    session: Any,
    manifests: HumanManifestStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notes = parse_form_notes(
        json.dumps(
            {
                "blocked": "is very important to align the scope before Monday",
                "corrections": "Use 'It is very important to align the scope'.",
            }
        )
    )
    record = await create_form_session(
        session,
        user_id=USER,
        notes=notes,
        manifest_store=manifests,
        now=NOW,
    )
    learner = [
        row for row in await _utterances(session, record.session_id) if row.speaker == "learner"
    ]
    await _synthesize_with_fake_router(
        session, monkeypatch, record.session_id, quote_utterance_id=learner[0].id
    )
    cards = list(
        (
            await session.execute(
                select(SpokenCard).where(SpokenCard.source_session_id == record.session_id)
            )
        )
        .scalars()
        .all()
    )
    assert cards and {card.source for card in cards} == {"human_session"}
    activities = list(
        (
            await session.execute(
                select(Activity).where(Activity.source_session_id == record.session_id)
            )
        )
        .scalars()
        .all()
    )
    assert activities and activities[0].type == "self_repair_drill"
