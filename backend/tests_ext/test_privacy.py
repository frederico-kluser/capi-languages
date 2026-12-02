"""Audio retention and "erase my audios" (ROADMAP §7 T9.2), offline.

What this suite proves, with SQLite + the in-memory object store and no Docker:

* the **policy** resolves ``EP_AUDIO_RETENTION_DAYS`` (explicit env) → the
  canonical ``config/flags.yaml`` key → the ADR-006 90-day default, with the
  kill switch and the preserved families exposed to the screen;
* the **daily sweep** deletes only raw learner audio older than the window —
  ``utterances/`` through the ``ep`` rows (age = row age) and the audio files of
  ``takes/`` through the store listing — while clearing ``audio_s3_uri`` and
  keeping the evidence (verbatim, metrics) and every preserved family;
* the sweep and the erase call are **idempotent** (a replay reports zeros) and
  the erase call never crosses the learner boundary;
* the **HTTP contract** of ``/api/ext/privacy/audio``: policy + stored bytes,
  ``DELETE`` counts, replay, the auth seam and the 503 on a store failure;
* the **worker group** ``audio_retention`` is wired to ``daily.tick`` and the
  kill switch turns the event into a no-op.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.ext.api import PUBLIC_MODULES, PUBLIC_PREFIX, build_router
from app.ext.api import privacy as privacy_api
from app.ext.api.deps import CurrentUser, current_user
from app.ext.core import config as ext_config
from app.ext.core.settings import ExtSettings
from app.ext.db.models import (
    SpokenCard,
    Utterance,
    VoiceSession,
    Word,
    WordGameAnswer,
    WordGameSession,
)
from app.ext.privacy import retention
from app.ext.privacy import worker as privacy_worker
from app.ext.privacy.errors import PrivacyConfigurationError
from app.ext.privacy.retention import (
    PRESERVED_PREFIXES,
    RetentionPolicy,
    apply_retention_plan,
    build_retention_plan,
    erase_user_audio,
    is_drill_take,
    is_preserved,
    is_raw,
    run_retention,
    summarize_user_audio,
    user_audio_objects,
)
from app.ext.tts.cache import MemoryTTSStore, TTSStorageError
from app.ext.verbatim.storage import set_audio_store

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
USER = 7
OTHER_USER = 8
OLD = NOW - timedelta(days=120)
RECENT = NOW - timedelta(days=10)
CARD = uuid.UUID("11111111-1111-4111-8111-111111111111")
OTHER_CARD = uuid.UUID("22222222-2222-4222-8222-222222222222")
DRILL_DIGEST = "0123456789abcdef"


# --------------------------------------------------------------------------- #
# Fixtures and helpers
# --------------------------------------------------------------------------- #
class AgedMemoryTTSStore(MemoryTTSStore):
    """In-memory store that reports ages (the production backends report them)."""

    def __init__(self) -> None:
        super().__init__(bucket="ep-privacy")
        self.ages: dict[str, datetime] = {}

    async def put(self, key: str, data: bytes, **kwargs: Any) -> None:
        await super().put(key, data, **kwargs)
        self.ages.setdefault(key, NOW)

    async def list_objects(self, prefix: str = "") -> list[Any]:
        refs = await super().list_objects(prefix)
        return [replace(ref, last_modified=self.ages.get(ref.key)) for ref in refs]


@pytest.fixture
def store() -> Iterator[AgedMemoryTTSStore]:
    memory = AgedMemoryTTSStore()
    set_audio_store(memory)
    yield memory
    set_audio_store(None)


@pytest.fixture(autouse=True)
def clean_policy_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("EP_AUDIO_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("EP_AUDIO_RETENTION_ENABLED", raising=False)
    from app.ext.core.settings import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def make_voice(session: Any, *, user_id: int = USER) -> VoiceSession:
    row = VoiceSession(
        user_id=user_id,
        kind="conversation",
        engine="cascade",
        started_at=OLD,
        audit_status="complete",
    )
    session.add(row)
    await session.flush()
    return row


async def add_turn(
    session: Any,
    voice: VoiceSession,
    *,
    turn_index: int,
    user_id: int = USER,
    audio_s3_uri: str | None = None,
    created_at: datetime = OLD,
    verbatim: str = "I have went to the meeting",
) -> Utterance:
    row = Utterance(
        session_id=voice.id,
        user_id=user_id,
        turn_index=turn_index,
        speaker="learner",
        audio_s3_uri=audio_s3_uri,
        transcript_verbatim=verbatim,
        duration_ms=12_000,
        created_at=created_at,
    )
    session.add(row)
    await session.flush()
    return row


async def add_answer_audio(session: Any, *, user_id: int = USER, answered_at: datetime = OLD) -> Any:
    word = Word(
        user_id=user_id,
        term="ship",
        term_norm="ship",
        translations_accepted=[],
        homophones=[],
        status="ready",
        source="manual",
        created_at=answered_at,
    )
    session.add(word)
    await session.flush()
    game = WordGameSession(user_id=user_id, mode="endless", started_at=answered_at)
    session.add(game)
    await session.flush()
    key = f"utterances/{user_id}/{game.id}/{uuid.uuid4().hex}.wav"
    answer = WordGameAnswer(
        session_id=game.id,
        word_id=word.id,
        step="pronounce",
        options_json={"audio_sha256": "abc"},
        is_correct=True,
        rt_ms=800,
        replays=0,
        audio_s3_uri=key,
        answered_at=answered_at,
    )
    session.add(answer)
    await session.flush()
    return answer, key


async def add_card(session: Any, *, card_id: Any = CARD, user_id: int = USER) -> SpokenCard:
    row = SpokenCard(
        id=card_id,
        user_id=user_id,
        source="manual",
        status="active",
        prompt_cue="Peça o prazo revisado",
        target_sentence="I have been working here for two years.",
        register_casual="I've worked here for two years.",
        created_at=OLD,
    )
    session.add(row)
    await session.flush()
    return row


async def put_audio(store: AgedMemoryTTSStore, key: str, *, age: datetime = OLD) -> None:
    await store.put(
        key,
        b"RIFF" + key.encode()[:24],
        cache_key=uuid.uuid4().hex,
        content_type="audio/wav",
    )
    store.ages[key] = age


# --------------------------------------------------------------------------- #
# Policy
# --------------------------------------------------------------------------- #
def test_policy_reads_the_canonical_flags_when_the_env_is_unset() -> None:
    canonical = ext_config.flags().get("audio_retention_days")
    policy = RetentionPolicy.load(ExtSettings())
    assert policy.retention_days == int(canonical) == 90
    assert policy.enabled is True


def test_explicit_env_wins_over_the_canonical_flags() -> None:
    policy = RetentionPolicy.load(ExtSettings(EP_AUDIO_RETENTION_DAYS=14))
    assert policy.retention_days == 14


def test_the_kill_switch_comes_from_the_settings() -> None:
    policy = RetentionPolicy.load(ExtSettings(EP_AUDIO_RETENTION_ENABLED=False))
    assert policy.enabled is False


def test_a_non_positive_canonical_window_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(ext_config, "flags", lambda: {"audio_retention_days": 0})
        with pytest.raises(PrivacyConfigurationError):
            RetentionPolicy.load(ExtSettings())


def test_the_cutoff_is_now_minus_the_window() -> None:
    policy = RetentionPolicy(retention_days=30)
    assert policy.cutoff(NOW) == NOW - timedelta(days=30)


def test_raw_and_preserved_families_are_explicit() -> None:
    for prefix in ("cards/", "words/", "scripts/", "episodes/", "dossiers/", "human/"):
        assert prefix in PRESERVED_PREFIXES
        assert is_preserved(f"{prefix}x.json") is True
        assert is_raw(f"{prefix}x.json") is False
    for prefix in ("utterances/", "takes/"):
        assert is_raw(f"{prefix}x.wav") is True
        assert is_preserved(f"{prefix}x.wav") is False
    assert policy_dict_has_preserved_reasons() is True


def policy_dict_has_preserved_reasons() -> bool:
    families = RetentionPolicy(retention_days=90).as_dict()["preserved_families"]
    return all(isinstance(entry["reason"], str) and entry["reason"] for entry in families)


# --------------------------------------------------------------------------- #
# The sweep
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_plan_selects_only_the_old_raw_audio(
    session: Any, store: AgedMemoryTTSStore
) -> None:
    voice = await make_voice(session)
    old = await add_turn(session, voice, turn_index=0, audio_s3_uri="utterances/7/s1/old.wav")
    recent = await add_turn(
        session,
        voice,
        turn_index=1,
        audio_s3_uri="utterances/7/s1/new.wav",
        created_at=RECENT,
    )
    other_voice = await make_voice(session, user_id=OTHER_USER)
    other = await add_turn(
        session,
        other_voice,
        turn_index=0,
        user_id=OTHER_USER,
        audio_s3_uri="utterances/8/s2/other.wav",
    )
    plan = await build_retention_plan(session, store, policy=RetentionPolicy(90), now=NOW)
    # Retention is installation-wide (every learner's raw audio ages out); the
    # erase call is the learner-scoped one.
    assert set(plan.object_keys) == {"utterances/7/s1/old.wav", "utterances/8/s2/other.wav"}
    assert {target.utterance_id for target in plan.targets} == {old.id, other.id}
    assert recent.id not in {target.utterance_id for target in plan.targets}


@pytest.mark.asyncio
async def test_plan_covers_the_word_game_answers(
    session: Any, store: AgedMemoryTTSStore
) -> None:
    answer, key = await add_answer_audio(session)
    plan = await build_retention_plan(session, store, policy=RetentionPolicy(90), now=NOW)
    assert answer.id in {target.answer_id for target in plan.targets}
    assert key in plan.object_keys


@pytest.mark.asyncio
async def test_apply_deletes_the_bytes_and_clears_the_column_keeping_the_evidence(
    session: Any, store: AgedMemoryTTSStore
) -> None:
    await put_audio(store, "utterances/7/s1/old.wav")
    await put_audio(store, "cards/card-audio.mp3")
    voice = await make_voice(session)
    turn = await add_turn(session, voice, turn_index=0, audio_s3_uri="utterances/7/s1/old.wav")
    plan = await build_retention_plan(session, store, policy=RetentionPolicy(90), now=NOW)
    result = await apply_retention_plan(session, store, plan)
    assert result.deleted_objects == 1
    assert result.nulled_audio_uris == 1
    assert "utterances/7/s1/old.wav" not in store.objects
    assert "cards/card-audio.mp3" in store.objects  # preserved family untouched
    await session.refresh(turn)
    assert turn.audio_s3_uri is None
    assert turn.transcript_verbatim == "I have went to the meeting"


@pytest.mark.asyncio
async def test_apply_is_idempotent(session: Any, store: AgedMemoryTTSStore) -> None:
    await put_audio(store, "utterances/7/s1/old.wav")
    voice = await make_voice(session)
    await add_turn(session, voice, turn_index=0, audio_s3_uri="utterances/7/s1/old.wav")
    policy = RetentionPolicy(90)
    first = await apply_retention_plan(
        session, store, await build_retention_plan(session, store, policy=policy, now=NOW)
    )
    second = await apply_retention_plan(
        session, store, await build_retention_plan(session, store, policy=policy, now=NOW)
    )
    assert (first.deleted_objects, first.nulled_audio_uris) == (1, 1)
    assert (second.deleted_objects, second.nulled_audio_uris) == (0, 0)
    assert second.idempotent is True


@pytest.mark.asyncio
async def test_the_kill_switch_sweeps_nothing(session: Any, store: AgedMemoryTTSStore) -> None:
    await put_audio(store, "utterances/7/s1/old.wav")
    voice = await make_voice(session)
    turn = await add_turn(session, voice, turn_index=0, audio_s3_uri="utterances/7/s1/old.wav")
    disabled = RetentionPolicy(retention_days=90, enabled=False)
    plan = await build_retention_plan(session, store, policy=disabled, now=NOW)
    assert plan.enabled is False
    assert plan.object_keys == ()
    result = await apply_retention_plan(session, store, plan)
    assert result.idempotent is True
    assert "utterances/7/s1/old.wav" in store.objects
    await session.refresh(turn)
    assert turn.audio_s3_uri == "utterances/7/s1/old.wav"


@pytest.mark.asyncio
async def test_takes_age_out_but_their_json_sidecars_stay(
    session: Any, store: AgedMemoryTTSStore
) -> None:
    old_take = f"takes/{CARD}/old-take.wav"
    recent_take = f"takes/{CARD}/new-take.wav"
    sidecar = f"takes/{CARD}/index.json"
    await put_audio(store, old_take)
    await put_audio(store, recent_take, age=RECENT)
    await store.put(sidecar, b"{}", cache_key="sidecar", content_type="application/json")
    store.ages[sidecar] = OLD
    plan = await build_retention_plan(session, store, policy=RetentionPolicy(90), now=NOW)
    assert plan.object_keys == (old_take,)
    assert plan.preserved == 1  # the JSON sidecar is metadata, not audio
    await apply_retention_plan(session, store, plan)
    assert old_take not in store.objects
    assert recent_take in store.objects
    assert sidecar in store.objects


@pytest.mark.asyncio
async def test_an_object_of_unknown_age_is_never_deleted(session: Any) -> None:
    memory = MemoryTTSStore(bucket="ep-privacy")
    await memory.put(
        f"takes/{CARD}/old.wav", b"RIFF", cache_key="x", content_type="audio/wav"
    )
    plan = await build_retention_plan(session, memory, policy=RetentionPolicy(90), now=NOW)
    assert plan.object_keys == ()


@pytest.mark.asyncio
async def test_a_row_whose_object_is_already_gone_is_cleared_without_error(
    session: Any, store: AgedMemoryTTSStore
) -> None:
    voice = await make_voice(session)
    turn = await add_turn(session, voice, turn_index=0, audio_s3_uri="utterances/7/s1/gone.wav")
    plan = await build_retention_plan(session, store, policy=RetentionPolicy(90), now=NOW)
    result = await apply_retention_plan(session, store, plan)
    assert result.deleted_objects == 0
    assert result.nulled_audio_uris == 1
    await session.refresh(turn)
    assert turn.audio_s3_uri is None


@pytest.mark.asyncio
async def test_a_uri_outside_the_raw_families_is_never_deleted(
    session: Any, store: AgedMemoryTTSStore
) -> None:
    await put_audio(store, "cards/reference.mp3")
    voice = await make_voice(session)
    await add_turn(session, voice, turn_index=0, audio_s3_uri="cards/reference.mp3")
    plan = await build_retention_plan(session, store, policy=RetentionPolicy(90), now=NOW)
    assert plan.object_keys == ()


# --------------------------------------------------------------------------- #
# Erase my audios
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_erase_deletes_every_raw_object_of_the_learner(
    session: Any, store: AgedMemoryTTSStore
) -> None:
    await add_card(session)
    own = [
        "utterances/7/s1/a.wav",
        "utterances/7/s1/b.wav",
        f"takes/{CARD}/take-1.wav",
        f"takes/{CARD}/index.json",
        f"takes/drill-shadowing-{DRILL_DIGEST}-u7/take.wav",
    ]
    for key in own:
        await put_audio(store, key)
    foreign = [
        "utterances/8/s9/other.wav",
        f"takes/{OTHER_CARD}/take.wav",
        f"takes/drill-shadowing-{DRILL_DIGEST}-u8/take.wav",
        "cards/paid.mp3",
    ]
    for key in foreign:
        await put_audio(store, key)
    result = await erase_user_audio(session, store, USER, now=NOW)
    assert result.deleted_objects == len(own)
    for key in own:
        assert key not in store.objects
    for key in foreign:
        assert key in store.objects
    assert result.purged_at == NOW


@pytest.mark.asyncio
async def test_erase_clears_the_rows_of_the_learner_only(
    session: Any, store: AgedMemoryTTSStore
) -> None:
    voice = await make_voice(session)
    own = await add_turn(session, voice, turn_index=0, audio_s3_uri="utterances/7/s1/a.wav")
    other_voice = await make_voice(session, user_id=OTHER_USER)
    other = await add_turn(
        session,
        other_voice,
        turn_index=0,
        user_id=OTHER_USER,
        audio_s3_uri="utterances/8/s2/b.wav",
    )
    await put_audio(store, "utterances/7/s1/a.wav")
    await put_audio(store, "utterances/8/s2/b.wav")
    result = await erase_user_audio(session, store, USER, now=NOW)
    assert result.nulled_audio_uris == 1
    await session.refresh(own)
    await session.refresh(other)
    assert own.audio_s3_uri is None
    assert other.audio_s3_uri == "utterances/8/s2/b.wav"


@pytest.mark.asyncio
async def test_erase_is_idempotent(session: Any, store: AgedMemoryTTSStore) -> None:
    await put_audio(store, "utterances/7/s1/a.wav")
    first = await erase_user_audio(session, store, USER, now=NOW)
    second = await erase_user_audio(session, store, USER, now=NOW)
    assert first.deleted_objects == 1
    assert second.already_empty is True
    assert (second.deleted_objects, second.nulled_audio_uris) == (0, 0)


@pytest.mark.asyncio
async def test_erase_clears_the_word_game_answer_audio(
    session: Any, store: AgedMemoryTTSStore
) -> None:
    answer, key = await add_answer_audio(session)
    await put_audio(store, key)
    result = await erase_user_audio(session, store, USER, now=NOW)
    assert result.deleted_objects == 1
    assert result.nulled_audio_uris == 1
    await session.refresh(answer)
    assert answer.audio_s3_uri is None


@pytest.mark.asyncio
async def test_erase_keeps_the_consent_manifest_and_the_dossier(
    session: Any, store: AgedMemoryTTSStore
) -> None:
    preserved = {
        "human/7/abc/manifest.json": b'{"consent": true}',
        "dossiers/7/2026-W49.json": b"{}",
        "cards/card-1/reference.mp3": b"RIFF",
    }
    for key, data in preserved.items():
        await store.put(key, data, cache_key="k", content_type="application/json")
    await erase_user_audio(session, store, USER, now=NOW)
    assert set(preserved).issubset(store.objects)


@pytest.mark.asyncio
async def test_owned_takes_come_from_the_learners_cards(
    session: Any, store: AgedMemoryTTSStore
) -> None:
    await add_card(session)
    await put_audio(store, f"takes/{CARD}/take.wav")
    await put_audio(store, f"takes/{OTHER_CARD}/take.wav")
    refs = await user_audio_objects(session, store, USER)
    assert [ref.key for ref in refs] == [f"takes/{CARD}/take.wav"]


@pytest.mark.asyncio
async def test_summarize_counts_objects_and_bytes(
    session: Any, store: AgedMemoryTTSStore
) -> None:
    await put_audio(store, "utterances/7/s1/a.wav")
    await put_audio(store, "utterances/7/s1/b.wav")
    summary = await summarize_user_audio(session, store, USER)
    assert summary.objects == 2
    assert summary.bytes > 0


@pytest.mark.asyncio
async def test_run_retention_uses_the_session_scope(
    session: Any, store: AgedMemoryTTSStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    await put_audio(store, f"takes/{CARD}/old.wav")

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        yield session

    monkeypatch.setattr(retention, "session_scope", scope)
    result = await run_retention(store=store, now=NOW)
    assert result.deleted_objects == 1
    assert f"takes/{CARD}/old.wav" not in store.objects


def test_a_drill_take_is_attributed_to_its_learner() -> None:
    assert is_drill_take(f"takes/drill-shadowing-{DRILL_DIGEST}-u7/take.wav", 7) is True
    assert is_drill_take(f"takes/drill-shadowing-{DRILL_DIGEST}-u8/take.wav", 7) is False
    assert is_drill_take(f"takes/{CARD}/take.wav", 7) is False


def test_the_drills_route_scopes_its_take_keys_to_the_learner() -> None:
    """The T6.4 drill take joins the §3.9 layout with the owner (T9.2 seam)."""
    from app.ext.api.drills import all_excerpts, shadowing_segment, shadowing_take_segment

    excerpt = all_excerpts()[0]
    key = f"takes/{shadowing_take_segment(excerpt, USER)}/take.wav"
    assert key.startswith(f"takes/{shadowing_segment(excerpt)}-u{USER}/")
    assert is_drill_take(key, USER) is True
    assert is_drill_take(key, OTHER_USER) is False


# --------------------------------------------------------------------------- #
# Worker group
# --------------------------------------------------------------------------- #
def test_the_worker_group_is_registered() -> None:
    from app.ext.workers.__main__ import GROUPS

    assert GROUPS["audio_retention"] == (
        ("daily.tick",),
        "app.ext.privacy.worker:handle",
    )
    assert privacy_worker.GROUP == "audio_retention"


@pytest.mark.asyncio
async def test_the_worker_runs_the_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[RetentionPolicy] = []

    async def fake_run(**kwargs: Any) -> Any:
        calls.append(kwargs["policy"])
        return retention.RetentionResult(
            cutoff=NOW,
            retention_days=90,
            deleted_objects=2,
            nulled_audio_uris=2,
        )

    monkeypatch.setattr(privacy_worker, "run_retention", fake_run)
    await privacy_worker.handle(_envelope())
    assert calls and calls[0].enabled is True


@pytest.mark.asyncio
async def test_the_worker_respects_the_kill_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    async def explode(**kwargs: Any) -> Any:  # pragma: no cover - must not run
        raise AssertionError("the sweep ran with the flag off")

    monkeypatch.setattr(privacy_worker, "run_retention", explode)
    monkeypatch.setattr(
        privacy_worker,
        "RetentionPolicy",
        type("Disabled", (), {"load": staticmethod(lambda: RetentionPolicy(90, enabled=False))}),
    )
    await privacy_worker.handle(_envelope())


def _envelope() -> Any:
    from app.ext.events.bus import Envelope

    return Envelope(
        id=uuid.uuid4().hex,
        event="daily.tick",
        key="2026-12-02",
        payload={"date": "2026-12-02"},
    )


# --------------------------------------------------------------------------- #
# HTTP contract
# --------------------------------------------------------------------------- #
def _app(*, override_user: bool = True) -> FastAPI:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("privacy",)))
    if override_user:
        application.dependency_overrides[current_user] = lambda: CurrentUser(id=USER)
    return application


def _client(*, override_user: bool = True) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=_app(override_user=override_user))
    return httpx.AsyncClient(transport=transport, base_url="http://test")


@pytest.fixture
def patched_scope(session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    monkeypatch.setattr(privacy_api, "session_scope", scope)


def test_the_router_is_mounted_in_the_extension() -> None:
    assert "privacy" in PUBLIC_MODULES


@pytest.mark.asyncio
async def test_the_route_shows_the_policy_and_the_stored_audio(
    session: Any, store: AgedMemoryTTSStore, patched_scope: None
) -> None:
    await put_audio(store, "utterances/7/s1/a.wav")
    async with _client() as client:
        response = await client.get("/api/ext/privacy/audio")
    assert response.status_code == 200
    body = response.json()
    assert body["enabled"] is True
    assert body["retention_days"] == 90
    assert body["stored_objects"] == 1
    assert body["stored_bytes"] > 0
    assert body["raw_prefixes"] == ["utterances/", "takes/"]
    reasons = {entry["prefix"]: entry["reason"] for entry in body["preserved_families"]}
    assert set(reasons) == set(PRESERVED_PREFIXES)
    assert all(reasons.values())
    assert "90" in body["note_pt"]


@pytest.mark.asyncio
async def test_the_route_erases_and_reports_the_counts(
    session: Any, store: AgedMemoryTTSStore, patched_scope: None
) -> None:
    await put_audio(store, "utterances/7/s1/a.wav")
    voice = await make_voice(session)
    turn = await add_turn(session, voice, turn_index=0, audio_s3_uri="utterances/7/s1/a.wav")
    async with _client() as client:
        response = await client.delete("/api/ext/privacy/audio")
    assert response.status_code == 200
    body = response.json()
    assert body["user_id"] == USER
    assert body["deleted_objects"] == 1
    assert body["nulled_audio_uris"] == 1
    assert body["already_empty"] is False
    assert "utterances/7/s1/a.wav" not in store.objects
    await session.refresh(turn)
    assert turn.audio_s3_uri is None


@pytest.mark.asyncio
async def test_the_route_is_idempotent_on_replay(
    session: Any, store: AgedMemoryTTSStore, patched_scope: None
) -> None:
    async with _client() as client:
        first = await client.delete("/api/ext/privacy/audio")
        second = await client.delete("/api/ext/privacy/audio")
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["already_empty"] is True
    assert second.json()["deleted_objects"] == 0


@pytest.mark.asyncio
async def test_the_route_keeps_the_kill_switch_from_blocking_the_erase(
    session: Any, store: AgedMemoryTTSStore, patched_scope: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    await put_audio(store, "utterances/7/s1/a.wav")
    monkeypatch.setenv("EP_AUDIO_RETENTION_ENABLED", "false")
    from app.ext.core.settings import get_settings

    get_settings.cache_clear()
    async with _client() as client:
        response = await client.delete("/api/ext/privacy/audio")
    assert response.status_code == 200
    assert response.json()["deleted_objects"] == 1


@pytest.mark.asyncio
async def test_the_route_requires_authentication() -> None:
    async with _client(override_user=False) as client:
        response = await client.get("/api/ext/privacy/audio")
    assert response.status_code in (401, 501)


@pytest.mark.asyncio
async def test_a_store_failure_is_a_503(patched_scope: None) -> None:
    class FailingStore(MemoryTTSStore):
        async def list_objects(self, prefix: str = "") -> list[Any]:
            raise TTSStorageError("store down")

    set_audio_store(FailingStore(bucket="ep-privacy"))
    try:
        async with _client() as client:
            response = await client.delete("/api/ext/privacy/audio")
    finally:
        set_audio_store(None)
    assert response.status_code == 503
    assert "armazenamento de áudio" in response.json()["detail"]


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def test_the_cli_prints_the_policy(capsys: pytest.CaptureFixture[str]) -> None:
    from app.ext.privacy.__main__ import main

    assert main(["status"]) == 0
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["retention_days"] == 90
    assert payload["enabled"] is True
    assert payload["raw_prefixes"] == ["utterances/", "takes/"]


def test_the_cli_rejects_an_unknown_command() -> None:
    from app.ext.privacy.__main__ import main

    with pytest.raises(SystemExit):
        main(["nope"])


@pytest.mark.asyncio
async def test_a_retention_plan_never_points_at_a_preserved_path(
    session: Any, store: AgedMemoryTTSStore
) -> None:
    await put_audio(store, "cards/audio.mp3")
    voice = await make_voice(session)
    await add_turn(session, voice, turn_index=0, audio_s3_uri="s3://bucket/cards/audio.mp3")
    plan = await build_retention_plan(session, store, policy=RetentionPolicy(90), now=NOW)
    assert all(not is_preserved(key) for key in plan.object_keys)


def test_no_retention_result_claims_a_path_it_did_not_check() -> None:
    # The result is a plain value object: a replay of a finished sweep is honest.
    result = retention.RetentionResult(
        cutoff=NOW, retention_days=90, deleted_objects=0, nulled_audio_uris=0
    )
    assert result.idempotent is True
    assert result.as_dict()["cutoff"] == NOW.isoformat()


# Keep the module import of ``Path`` meaningful for path-based assertions below.
def test_the_preserved_families_are_relative_object_prefixes() -> None:
    assert all(not Path(prefix).is_absolute() for prefix in PRESERVED_PREFIXES)
    assert all(prefix.endswith("/") for prefix in PRESERVED_PREFIXES)


def test_the_plan_summary_is_serialisable() -> None:
    plan = retention.RetentionPlan(
        cutoff=NOW,
        retention_days=90,
        enabled=True,
        targets=(retention.AudioTarget(key="utterances/7/s1/a.wav"),),
    )
    payload = plan.as_dict()
    assert payload["targets"] == 1
    assert payload["keys"] == ["utterances/7/s1/a.wav"]
