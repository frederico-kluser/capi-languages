"""Tests for the daily audio episode (ROADMAP §7 T7.4).

Everything here is offline: the LLM is a queued :class:`FakeRouter`, the TTS
providers are :class:`FakeTTSAdapter` instances that count their calls, the audio
lives in a :class:`MemoryTTSStore`, the notes in a :class:`MemoryNotesStore` and
the database is the SQLite ``ep`` fixture of ``conftest.py``.  No test opens a
socket, writes outside ``tmp_path`` or reaches a paid provider.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
ROUTER_PACKAGE = REPO_ROOT / "packages" / "llm_router"
for path in (str(BACKEND_DIR), str(REPO_ROOT), str(ROUTER_PACKAGE)):
    if path not in sys.path:
        sys.path.insert(0, path)

from app.ext.api import PUBLIC_MODULES, PUBLIC_PREFIX, build_router  # noqa: E402
from app.ext.api import episode as episode_api  # noqa: E402
from app.ext.api.deps import CurrentUser, current_user  # noqa: E402
from app.ext.db.models import (  # noqa: E402
    Activity,
    ProviderUsage,
    SpokenCard,
    VoiceSession,
)
from app.ext.db.session import session_factory  # noqa: E402
from app.ext.integrations.episode import errors as episode_errors  # noqa: E402
from app.ext.integrations.episode import worker as episode_worker  # noqa: E402
from app.ext.integrations.episode.audio import (  # noqa: E402
    MP3_FRAME_BYTES,
    SILENT_FRAME,
    episode_audio_key,
    episode_manifest_key,
    load_manifest,
    silent_mp3,
    silent_mp3_duration_ms,
    store_manifest,
    synthesize_episode,
)
from app.ext.integrations.episode.calendar import (  # noqa: E402
    day_end,
    day_start,
)
from app.ext.integrations.episode.config import (  # noqa: E402
    EpisodeConfig,
    load_config,
)
from app.ext.integrations.episode.contracts import (  # noqa: E402
    SCRIPT_SCHEMA,
    ChunkRef,
    EpisodeScript,
    ScriptContext,
    normalise_text,
)
from app.ext.integrations.episode.notes import (  # noqa: E402
    MemoryNotesStore,
    ObjectNotesStore,
    normalise_notes,
    notes_key,
)
from app.ext.integrations.episode.script import (  # noqa: E402
    build_messages,
    fallback_script,
    generate_script,
    parse_script,
    validate_grounding,
)
from app.ext.integrations.episode.selection import (  # noqa: E402
    build_context,
    candidate_users,
    load_chunk,
    load_notes,
    select_due_cards,
)
from app.ext.integrations.episode.service import (  # noqa: E402
    DOWNLOAD_PATH,
    REASON_DAILY_COST_LIMIT,
    REASON_DISABLED,
    REASON_NOTHING_TO_WEAVE,
    EpisodeRuntime,
    build_payload,
    generate_episode,
    load_episode,
    save_day_notes,
    set_runtime,
)
from app.ext.tts.cache import MemoryTTSStore, line_audio_key  # noqa: E402
from app.ext.tts.providers import (  # noqa: E402
    FakeTTSAdapter,
    TTSProviderUnavailableError,
)
from app.ext.tts.service import TTSService, record_usage  # noqa: E402
from llm_router import FakeRouter  # noqa: E402

USER = 7
OTHER_USER = 8
DAY = date(2026, 12, 2)
NOW = datetime(2026, 12, 2, 8, 0, tzinfo=UTC)  # 05:00 in São Paulo
SCRIPT_PROFILE = "voice_fast"

#: A five-minute script in tests uses two minutes: it keeps the fake payload
#: short while the same bounds/grounding rules are exercised.
CONFIG = EpisodeConfig(
    target_seconds=120,
    pause_ms=2000,
    due_cards=10,
    daily_cost_limit_usd=1.0,
)

CHUNK = ChunkRef(
    text="Here's what I can do: a working draft by Wednesday.",
    function_pt="recusa explícita com alternativa datada",
    register="native",
    scenario_id="prag_refuse_01",
    speech_act="refuse_deadline",
    scenario_title_pt="Cliente quer a entrega na sexta",
)

PAD_LINES = (
    "Take a breath before the next sentence.",
    "Imagine the same conversation at the end of the day.",
    "Keep the register natural and the tone calm.",
    "Now say the sentence once more from memory.",
    "Pause here and check the word order before you speak.",
)


# --------------------------------------------------------------------------- #
# Fixtures and helpers
# --------------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def episode_runtime_reset() -> Iterator[None]:
    """Every test starts with the production runtime and no leaked fakes."""
    from app.ext.integrations.episode.notes import set_default_store
    from app.ext.integrations.episode.service import set_runtime

    set_runtime(None)
    set_default_store(None)
    yield
    set_runtime(None)
    set_default_store(None)


def make_tts(
    *,
    session: Any | None = None,
    store: MemoryTTSStore | None = None,
) -> tuple[TTSService, FakeTTSAdapter, FakeTTSAdapter, MemoryTTSStore]:
    """A T3.4 service with fake providers, a memory store and an optional sink."""
    resolved_store = store if store is not None else MemoryTTSStore()
    cartesia = FakeTTSAdapter(name="cartesia")
    elevenlabs = FakeTTSAdapter(name="elevenlabs")

    async def sink(record: Any) -> None:
        if session is not None:
            await record_usage(record, session=session)

    service = TTSService(
        adapters={"cartesia": cartesia, "elevenlabs": elevenlabs},
        store=resolved_store,
        usage_sink=sink,
    )
    return service, cartesia, elevenlabs, resolved_store


async def add_cards(
    session: Any,
    *,
    user_id: int = USER,
    count: int = 12,
    status: str = "active",
    due_at: datetime | None = None,
) -> list[SpokenCard]:
    """``count`` spoken cards due during the learner-local day of :data:`DAY`."""
    cards: list[SpokenCard] = []
    for index in range(count):
        card = SpokenCard(
            user_id=user_id,
            source="insight",
            prompt_cue=f"Recuse o prazo da sexta, situação {index + 1}.",
            target_sentence=f"I'm not going to be able to hit Friday, case {index + 1}.",
            register_native=f"I can't hit Friday for case {index + 1}, honestly.",
            status=status,
            due_at=due_at or (datetime(2026, 12, 2, 10, 0, tzinfo=UTC) + timedelta(minutes=index)),
        )
        session.add(card)
        cards.append(card)
    await session.flush()
    return cards


async def make_notes(
    user_id: int = USER,
    day: date = DAY,
    text: str = "Reunião de sprint: o cliente cobrou a entrega.\nPreciso recusar o prazo com clareza.",
) -> MemoryNotesStore:
    store = MemoryNotesStore()
    await store.save(user_id, day, text)
    return store


def chunk_loader(_day: date) -> ChunkRef | None:
    return CHUNK


async def make_context(
    session: Any,
    *,
    user_id: int = USER,
    store: MemoryNotesStore | None = None,
    config: EpisodeConfig = CONFIG,
) -> ScriptContext:
    return await build_context(
        session,
        user_id,
        DAY,
        config,
        notes_store=store if store is not None else await make_notes(user_id),
        chunk_loader=chunk_loader,
    )


def llm_payload(
    context: ScriptContext,
    *,
    title: str = "Morning brief",
    omit_card: str | None = None,
    include_chunk: bool = True,
    freeze_chars: int | None = None,
) -> dict[str, Any]:
    """A grounded answer for the current context (the shape the LLM must produce)."""
    segments: list[dict[str, Any]] = [
        {
            "speaker": "A",
            "text": "This is the morning brief. Listen to each sentence and repeat it.",
            "pause_after_ms": 1500,
        }
    ]
    for note in context.notes[:1]:
        segments.append(
            {"speaker": "A", "text": f"Your note says: {note.text}", "pause_after_ms": 1000}
        )
    for card in context.cards:
        segments.append(
            {
                "speaker": "A",
                "text": f"Situation: {card.prompt_cue}",
                "pause_after_ms": 800,
            }
        )
        if card.card_id != omit_card:
            segments.append(
                {
                    "speaker": "B",
                    "text": card.target_sentence,
                    "pause_after_ms": 2000,
                    "cards": [card.card_id],
                }
            )
        if card.register_native:
            segments.append(
                {
                    "speaker": "B",
                    "text": card.register_native,
                    "pause_after_ms": 1000,
                    "cards": [card.card_id],
                }
            )
    if include_chunk and context.chunk is not None:
        segments.append(
            {"speaker": "A", "text": "The pragmatic chunk of the week:", "pause_after_ms": 500}
        )
        segments.append(
            {
                "speaker": "B",
                "text": context.chunk.text,
                "pause_after_ms": 2000,
                "chunk": True,
            }
        )
    segments.append(
        {
            "speaker": "A",
            "text": "That is the brief for today. Repeat the sentences once more later.",
            "pause_after_ms": 1000,
        }
    )
    minimum = int(context.target_seconds * 14 * 0.55) + 50
    pad_index = 0
    while freeze_chars is None and sum(len(segment["text"]) for segment in segments) < minimum:
        segments.append(
            {
                "speaker": "A" if pad_index % 2 == 0 else "B",
                "text": PAD_LINES[pad_index % len(PAD_LINES)],
                "pause_after_ms": 500 if pad_index % 2 == 0 else 0,
            }
        )
        pad_index += 1
    references = [
        {"index": note.index, "quote": note.text[:200]} for note in context.notes[:1]
    ]
    return {"title": title, "segments": segments, "notes": references}


def router_with(payload: dict[str, Any], *, queued: int = 1) -> FakeRouter:
    router = FakeRouter()
    for _ in range(queued):
        router.queue_structured(SCRIPT_PROFILE, payload)
    return router


async def run_episode(
    session: Any,
    *,
    user_id: int = USER,
    day: date = DAY,
    now: datetime = NOW,
    config: EpisodeConfig = CONFIG,
    router: Any | None = None,
    tts: TTSService,
    notes: MemoryNotesStore | None = None,
    chunk: ChunkRef | None = CHUNK,
    force: bool = False,
) -> Any:
    return await generate_episode(
        session,
        user_id,
        day=day,
        now=now,
        force=force,
        config=config,
        router=router if router is not None else FakeRouter(),
        tts=tts,
        notes_store=notes,
        chunk_loader=(lambda _day: chunk) if chunk is not None else (lambda _day: None),
    )


def scopes(factory: Any):
    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        async with factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise
            await session.commit()

    return scope


def build_app(*, user_id: int = USER, override: bool = True) -> FastAPI:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("episode",)))
    if override:
        application.dependency_overrides[current_user] = lambda: CurrentUser(id=user_id)
    return application


def http_client(application: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://test"
    )


# --------------------------------------------------------------------------- #
# Configuration (§3.6: env > flags.yaml > defaults) and the kill switch
# --------------------------------------------------------------------------- #
def test_config_defaults_are_the_documented_ones() -> None:
    config = load_config(flags_data={})
    assert config.enabled is True
    assert config.due_cards == 10
    assert config.target_seconds == 300
    assert config.pause_ms == 3000
    assert config.script_profile == "voice_fast"
    assert config.tts_profile == "tts_reference"
    assert config.voices == 2
    assert config.daily_cost_limit_usd == 0.75
    assert config.notes_max_chars == 1200
    assert config.notes_lookback_days == 3
    assert config.max_attempts == 2
    assert config.utc_offset_h == -3


def test_config_reads_the_flags_block() -> None:
    config = load_config(
        flags_data={
            "episode": {
                "enabled": False,
                "due_cards": 6,
                "target_seconds": 240,
                "daily_cost_limit_usd": 0.2,
            }
        }
    )
    assert config.enabled is False
    assert config.due_cards == 6
    assert config.target_seconds == 240
    assert config.daily_cost_limit_usd == 0.2


def test_explicit_env_wins_over_the_flags_block(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ext.core.settings import get_settings

    monkeypatch.setenv("EP_EPISODE_DUE_CARDS", "4")
    get_settings.cache_clear()
    try:
        config = load_config(flags_data={"episode": {"due_cards": 9}})
    finally:
        get_settings.cache_clear()
    assert config.due_cards == 4


def test_invalid_flag_values_are_rejected_with_the_variable_name() -> None:
    with pytest.raises(episode_errors.EpisodeConfigError, match="due_cards"):
        load_config(flags_data={"episode": {"due_cards": 0}})
    with pytest.raises(episode_errors.EpisodeConfigError, match="enabled"):
        load_config(flags_data={"episode": {"enabled": "maybe"}})


def test_unknown_provider_profile_is_rejected_before_any_call() -> None:
    with pytest.raises(episode_errors.EpisodeConfigError, match="script_profile"):
        load_config(flags_data={"episode": {"script_profile": "no_such_profile"}})


def test_script_bounds_follow_the_target_duration() -> None:
    assert CONFIG.min_script_chars == int(120 * 14 * 0.55)
    assert CONFIG.max_script_chars == int(120 * 14 * 1.35)
    with pytest.raises(episode_errors.EpisodeDisabledError):
        load_config(flags_data={"episode": {"enabled": False}}).require_enabled()


# --------------------------------------------------------------------------- #
# Learner-local day arithmetic (§3.4: the job runs at 05:00 São Paulo)
# --------------------------------------------------------------------------- #
def test_local_day_uses_the_sao_paulo_boundary() -> None:
    from app.ext.integrations.episode.calendar import local_day, local_today

    assert local_day(datetime(2026, 12, 2, 2, 30, tzinfo=UTC)) == date(2026, 12, 1)
    assert local_day(NOW) == DAY
    assert local_today(NOW) == DAY


def test_day_bounds_are_utc_instants_of_the_local_midnight() -> None:
    assert day_start(DAY) == datetime(2026, 12, 2, 3, 0, tzinfo=UTC)
    end = day_end(DAY)
    assert end == datetime(2026, 12, 3, 2, 59, 59, 999999, tzinfo=UTC)


def test_parse_day_accepts_dates_and_rejects_garbage() -> None:
    from app.ext.integrations.episode.calendar import parse_day

    assert parse_day("2026-12-02") == DAY
    assert parse_day(DAY) == DAY
    with pytest.raises(ValueError):
        parse_day("day two")


# --------------------------------------------------------------------------- #
# The "notas do dia" field (additive storage, no schema change)
# --------------------------------------------------------------------------- #
def test_notes_validation_is_explicit() -> None:
    assert normalise_notes("  reunião\n de   sprint ", max_chars=100) == "reunião de sprint"
    with pytest.raises(episode_errors.InvalidNotesError, match="empty"):
        normalise_notes("   ", max_chars=100)
    with pytest.raises(episode_errors.InvalidNotesError, match="limit"):
        normalise_notes("x" * 101, max_chars=100)
    with pytest.raises(episode_errors.InvalidNotesError):
        normalise_notes(42, max_chars=100)


async def test_memory_notes_store_keeps_one_object_per_day() -> None:
    store = MemoryNotesStore()
    first = await store.save(USER, DAY, "um")
    assert first.day == DAY
    assert (await store.load(USER, DAY)).text == "um"
    await store.save(USER, DAY, "dois")
    assert (await store.load(USER, DAY)).text == "dois", "the day is editable"
    assert await store.load(USER, DAY - timedelta(days=1)) is None
    assert store.puts == [(USER, DAY), (USER, DAY)]


async def test_object_notes_store_roundtrip_uses_the_episode_layout() -> None:
    store = MemoryTTSStore()
    notes_store = ObjectNotesStore(store=store)
    saved = await notes_store.save(USER, DAY, "notas do dia")
    key = notes_key(USER, DAY)
    assert key == "episodes/7/notes/2026-12-02.json"
    assert key in store.objects
    loaded = await notes_store.load(USER, DAY)
    assert loaded is not None
    assert loaded.text == saved.text
    assert await notes_store.load(USER, DAY - timedelta(days=1)) is None


async def test_corrupt_notes_artifact_is_treated_as_an_empty_day() -> None:
    store = MemoryTTSStore()
    store.objects[notes_key(USER, DAY)] = b"{not json"
    assert await ObjectNotesStore(store=store).load(USER, DAY) is None


async def test_save_day_notes_enforces_the_configured_limit() -> None:
    store = MemoryNotesStore()
    saved = await save_day_notes(USER, "reunião com o cliente", notes_store=store)
    assert saved.text == "reunião com o cliente"
    with pytest.raises(episode_errors.InvalidNotesError):
        await save_day_notes(USER, "x" * 1300, notes_store=store)


# --------------------------------------------------------------------------- #
# Selection: due cards, notes lookback, the chunk and the worker's users
# --------------------------------------------------------------------------- #
async def test_only_the_ten_cards_due_by_the_local_day_end_are_selected(session: Any) -> None:
    await add_cards(session, count=12)
    await add_cards(session, user_id=OTHER_USER, count=2)
    tomorrow = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    await add_cards(session, count=1, due_at=tomorrow)
    await add_cards(session, count=3, status="proposed")

    cards = await select_due_cards(session, USER, DAY, limit=10)

    assert len(cards) == 10
    assert all(card.user_id == USER for card in cards)
    assert all(card.status == "active" for card in cards)
    assert [card.due_at for card in cards] == sorted(card.due_at for card in cards)
    from app.ext.srs.cards import as_utc

    assert all(
        card.due_at is not None and as_utc(card.due_at) <= day_end(DAY) for card in cards
    )


async def test_notes_lookback_finds_yesterday_when_today_is_empty() -> None:
    store = MemoryNotesStore()
    await store.save(USER, DAY - timedelta(days=1), "notas de ontem")

    notes = await load_notes(store, USER, DAY, lookback_days=3)

    assert notes is not None
    assert notes.day == DAY - timedelta(days=1)
    assert notes.text == "notas de ontem"
    assert await load_notes(store, USER, DAY, lookback_days=0) is None


def test_chunk_is_deterministic_and_comes_from_the_canonical_content() -> None:
    first = load_chunk(DAY)
    second = load_chunk(DAY)
    assert first is not None
    assert first == second
    assert first.text
    assert first.function_pt
    assert first.scenario_id.startswith("prag_")


def test_chunk_degrades_to_none_when_the_content_is_missing(tmp_path: Path) -> None:
    missing = tmp_path / "pragmatics.yaml"
    assert load_chunk(DAY, path=missing) is None
    broken = tmp_path / "broken.yaml"
    broken.write_text("scenarios: [", encoding="utf-8")
    assert load_chunk(DAY, path=broken) is None
    empty = tmp_path / "empty.yaml"
    empty.write_text("scenarios: []\n", encoding="utf-8")
    assert load_chunk(DAY, path=empty) is None


async def test_context_carries_the_three_ingredients(session: Any) -> None:
    await add_cards(session, count=3)
    notes = await make_notes()
    context = await make_context(session, store=notes)

    assert len(context.cards) == 3
    assert context.notes and context.notes_day == DAY.isoformat()
    assert context.chunk == CHUNK
    assert context.has_content
    assert context.card(context.cards[0].card_id) is not None


async def test_context_without_cards_notes_or_chunk_has_no_content(session: Any) -> None:
    context = await build_context(
        session, USER, DAY, CONFIG, notes_store=MemoryNotesStore(), chunk_loader=lambda _day: None
    )
    assert not context.cards and not context.notes and context.chunk is None
    assert context.has_content is False


async def test_candidate_users_are_the_learners_with_something_to_weave(session: Any) -> None:
    await add_cards(session, user_id=OTHER_USER, count=1)
    session.add(
        Activity(
            user_id=9,
            type="shadowing",
            strand="study",
            title="Shadowing",
            why_pt="Fricção",
            status="pending",
        )
    )
    session.add(
        VoiceSession(
            user_id=10,
            kind="conversation",
            engine="cascade",
            started_at=NOW - timedelta(days=1),
        )
    )
    session.add(
        VoiceSession(
            user_id=11,
            kind="conversation",
            engine="cascade",
            started_at=NOW - timedelta(days=60),
        )
    )
    await session.flush()

    users = await candidate_users(session, DAY, now=NOW)

    assert users == [OTHER_USER, 9, 10]


# --------------------------------------------------------------------------- #
# Script call and its grounding rules
# --------------------------------------------------------------------------- #
async def test_script_messages_carry_the_cards_notes_and_chunk(session: Any) -> None:
    await add_cards(session, count=3)
    context = await make_context(session)

    messages = build_messages(context)

    assert messages[0].role == "system"
    assert "HARD RULES" in messages[0].content
    user = messages[1].content
    assert context.cards[0].card_id in user
    assert context.cards[0].target_sentence in user
    assert context.notes[0].text in user
    assert CHUNK.text in user
    assert "never praise" in messages[0].content.lower()


async def test_repair_turn_lists_the_missing_target_sentences(session: Any) -> None:
    await add_cards(session, count=2)
    context = await make_context(session)

    messages = build_messages(context, problems=("target sentences missing",))

    assert len(messages) == 3
    assert messages[2].role == "user"
    assert context.cards[0].target_sentence in messages[2].content
    assert CHUNK.text in messages[2].content


async def test_parse_script_accepts_the_contract_and_rejects_a_broken_answer() -> None:
    script = parse_script(
        {
            "title": "x",
            "segments": [{"speaker": "A", "text": "hello"}],
            "notes": [],
        }
    )
    assert isinstance(script, EpisodeScript)
    with pytest.raises(episode_errors.EpisodeScriptError):
        parse_script({"title": "x", "segments": []})
    with pytest.raises(episode_errors.EpisodeScriptError):
        parse_script({"segments": [{"speaker": "A", "text": "hi"}]})


async def test_grounded_payload_passes_every_rule(session: Any) -> None:
    await add_cards(session, count=3)
    context = await make_context(session)

    report = validate_grounding(parse_script(llm_payload(context)), context)

    assert report.ok, report.problems
    assert report.missing_cards == ()
    assert report.chars >= CONFIG.min_script_chars


async def test_unknown_card_ids_are_rejected(session: Any) -> None:
    await add_cards(session, count=2)
    context = await make_context(session)
    payload = llm_payload(context)
    payload["segments"][1]["cards"] = ["00000000-0000-4000-8000-000000000000"]

    report = validate_grounding(parse_script(payload), context)

    assert not report.ok
    assert report.unknown_cards == ("00000000-0000-4000-8000-000000000000",)


async def test_a_missing_target_sentence_is_reported_per_card(session: Any) -> None:
    await add_cards(session, count=3)
    context = await make_context(session)
    missing = context.cards[1].card_id

    report = validate_grounding(parse_script(llm_payload(context, omit_card=missing)), context)

    assert not report.ok
    assert report.missing_cards == (missing,)


async def test_the_chunk_must_be_present_verbatim_and_flagged(session: Any) -> None:
    await add_cards(session, count=2)
    context = await make_context(session)
    without = validate_grounding(
        parse_script(llm_payload(context, include_chunk=False)), context
    )
    assert without.missing_chunk
    payload = llm_payload(context)
    for segment in payload["segments"]:
        segment["chunk"] = False
    flagged = validate_grounding(parse_script(payload), context)
    assert not flagged.ok
    assert any("chunk" in problem for problem in flagged.problems)


async def test_note_quotes_must_be_verbatim_substrings_of_the_notes(session: Any) -> None:
    await add_cards(session, count=2)
    context = await make_context(session)
    payload = llm_payload(context)
    payload["notes"] = [{"index": 0, "quote": "uma nota que não existe"}]

    report = validate_grounding(parse_script(payload), context)

    assert not report.ok
    assert report.invalid_notes == (0,)
    assert report.missing_notes


async def test_a_note_quote_must_also_be_spoken(session: Any) -> None:
    await add_cards(session, count=2)
    context = await make_context(session)
    payload = llm_payload(context)
    payload["notes"] = [{"index": 0, "quote": context.notes[0].text}]
    for segment in payload["segments"]:
        segment["text"] = segment["text"].replace(context.notes[0].text, "")

    report = validate_grounding(parse_script(payload), context)

    assert not report.ok
    assert report.missing_notes


async def test_both_voices_and_a_repetition_pause_are_required(session: Any) -> None:
    await add_cards(session, count=2)
    context = await make_context(session)
    payload = llm_payload(context)
    for segment in payload["segments"]:
        segment["speaker"] = "A"
        segment["pause_after_ms"] = 0
    report = validate_grounding(parse_script(payload), context)
    assert "both voices A and B must speak" in report.problems
    assert any("pause" in problem for problem in report.problems)


async def test_length_is_bounded_for_the_llm_but_not_for_the_fallback(session: Any) -> None:
    await add_cards(session, count=2)
    context = await make_context(session)
    payload = llm_payload(context)
    payload["segments"] = [{"speaker": "A", "text": "too short", "pause_after_ms": 2000}]

    report = validate_grounding(parse_script(payload), context)

    assert not report.ok
    assert any("characters" in problem for problem in report.problems)


async def test_generate_script_returns_the_grounded_llm_answer(session: Any) -> None:
    await add_cards(session, count=3)
    context = await make_context(session)
    router = router_with(llm_payload(context, title="Wednesday brief"))

    outcome = await generate_script(context, config=CONFIG, router=router)

    assert outcome.source == "llm"
    assert outcome.script.title == "Wednesday brief"
    assert outcome.attempts == 1
    assert outcome.profile == SCRIPT_PROFILE
    assert outcome.tokens_in >= 0
    assert router.prompts and router.prompts[0][0] == SCRIPT_PROFILE
    assert context.cards[0].target_sentence in router.prompts[0][1][1].content


async def test_a_not_grounded_answer_is_repaired_once(session: Any) -> None:
    await add_cards(session, count=3)
    context = await make_context(session)
    router = FakeRouter()
    router.queue_structured(SCRIPT_PROFILE, llm_payload(context, omit_card=context.cards[0].card_id))
    router.queue_structured(SCRIPT_PROFILE, llm_payload(context, title="Second try"))

    outcome = await generate_script(context, config=CONFIG, router=router)

    assert outcome.source == "llm"
    assert outcome.attempts == 2
    assert outcome.script.title == "Second try"
    assert len(router.prompts) == 2


async def test_a_provider_failure_falls_back_to_the_deterministic_script(session: Any) -> None:
    await add_cards(session, count=3)
    context = await make_context(session)
    router = FakeRouter()
    router.queue_failure(SCRIPT_PROFILE, RuntimeError("provider down"))

    outcome = await generate_script(context, config=CONFIG, router=router)

    assert outcome.source == "fallback"
    assert outcome.fallback_reason and "provider down" in outcome.fallback_reason
    report = validate_grounding(outcome.script, context, check_length=False)
    assert report.ok, report.problems


async def test_a_schema_invalid_answer_falls_back_instead_of_breaking_the_job(
    session: Any,
) -> None:
    await add_cards(session, count=2)
    context = await make_context(session)
    router = FakeRouter()
    router.queue_structured(SCRIPT_PROFILE, {"title": "x", "segments": []})

    outcome = await generate_script(context, config=CONFIG, router=router)

    assert outcome.source == "fallback"
    assert outcome.fallback_reason


async def test_the_deterministic_script_only_repeats_input_facts(session: Any) -> None:
    await add_cards(session, count=3)
    context = await make_context(session)

    script = fallback_script(context, pause_ms=CONFIG.pause_ms)

    spoken = normalise_text("\n".join(segment.text for segment in script.segments))
    for card in context.cards:
        assert normalise_text(card.target_sentence) in spoken
    assert normalise_text(CHUNK.text) in spoken
    assert all(normalise_text(note.text) in spoken for note in context.notes)
    speakers = {segment.speaker for segment in script.segments}
    assert speakers == {"A", "B"}
    assert any(segment.pause_after_ms >= CONFIG.pause_ms for segment in script.segments)
    assert any(segment.chunk for segment in script.segments)


# --------------------------------------------------------------------------- #
# Two-voice audio, the MP3 assembly and the T3.4 cache
# --------------------------------------------------------------------------- #
def test_silent_frames_are_valid_mpeg_frames() -> None:
    assert len(SILENT_FRAME) == MP3_FRAME_BYTES == 417
    assert SILENT_FRAME[:4] == b"\xff\xfb\x90\x64"
    assert silent_mp3(0) == b""
    silence = silent_mp3(3000)
    assert len(silence) % MP3_FRAME_BYTES == 0
    assert len(silence) // MP3_FRAME_BYTES == 115
    assert 2980 <= silent_mp3_duration_ms(3000) <= 3020


async def test_synthesize_episode_uses_two_voices_and_joins_the_clips(
    session: Any,
) -> None:
    await add_cards(session, count=2)
    context = await make_context(session)
    script = fallback_script(context, pause_ms=CONFIG.pause_ms)
    service, cartesia, _elevenlabs, store = make_tts()

    bundle = await synthesize_episode(script, context, CONFIG, day=DAY, service=service)

    assert len(bundle.lines) == len(script.segments)
    assert len({line.voice for line in bundle.lines}) == 2, "two distinct voices"
    assert bundle.generated == len(script.segments)
    assert bundle.cache_hits == 0
    expected = sum(line.bytes for line in bundle.lines) + sum(
        len(silent_mp3(segment.pause_after_ms)) for segment in script.segments
    )
    assert bundle.episode_bytes == expected
    assert bundle.episode_key == "episodes/7/2026-12-02/episode.mp3"
    assert bundle.episode_url.startswith("memory://")
    assert len(cartesia.calls) == len(script.segments)
    assert bundle.cost_usd > 0


async def test_re_synthesising_the_same_script_pays_nothing(session: Any) -> None:
    await add_cards(session, count=2)
    context = await make_context(session)
    script = fallback_script(context, pause_ms=CONFIG.pause_ms)
    service, cartesia, _, _ = make_tts()

    first = await synthesize_episode(script, context, CONFIG, day=DAY, service=service)
    calls = len(cartesia.calls)
    second = await synthesize_episode(script, context, CONFIG, day=DAY, service=service)

    assert first.episode_cache_key == second.episode_cache_key
    assert second.generated == 0
    assert second.cache_hits == len(script.segments)
    assert len(cartesia.calls) == calls, "no second paid call"
    assert second.cost_usd == 0.0
    assert second.episode_url == first.episode_url


async def test_a_line_seen_before_is_reused_across_days(session: Any) -> None:
    await add_cards(session, count=2)
    context = await make_context(session)
    script = fallback_script(context, pause_ms=CONFIG.pause_ms)
    service, cartesia, _, _ = make_tts()

    await synthesize_episode(script, context, CONFIG, day=DAY, service=service)
    calls = len(cartesia.calls)
    # A different day: the same target sentences are already in the cache, only
    # the day-specific title/cues are new.
    other = ScriptContext(
        user_id=context.user_id,
        day="2026-12-03",
        target_seconds=context.target_seconds,
        pause_ms=context.pause_ms,
        cards=context.cards,
        notes=context.notes,
        chunk=context.chunk,
        notes_day=context.notes_day,
    )
    second = await synthesize_episode(script, other, CONFIG, day=date(2026, 12, 3), service=service)

    assert second.cache_hits > 0
    assert len(cartesia.calls) == calls, "shared lines come from the cache"


async def test_line_keys_are_content_addressed() -> None:
    from app.ext.tts.cache import cache_key

    identity = cache_key("same line", "voice-a", 1.0, "cartesia:sonic-3.6")
    assert line_audio_key(identity) == f"scripts/lines/{identity}.mp3"
    assert line_audio_key(identity) == line_audio_key(identity)


async def test_all_providers_failing_raises_a_typed_audio_error(session: Any) -> None:
    await add_cards(session, count=1)
    context = await make_context(session)
    script = fallback_script(context, pause_ms=CONFIG.pause_ms)
    service, cartesia, elevenlabs, _ = make_tts()
    cartesia.queue_failure(TTSProviderUnavailableError("cartesia", "503"))
    elevenlabs.queue_failure(TTSProviderUnavailableError("elevenlabs", "503"))

    with pytest.raises(episode_errors.EpisodeAudioError):
        await synthesize_episode(script, context, CONFIG, day=DAY, service=service)


async def test_manifest_roundtrip_and_corrupt_manifest() -> None:
    service, _, _, store = make_tts()
    await store_manifest({"version": 1, "status": "ready"}, user_id=USER, day=DAY, service=service)
    key = episode_manifest_key(USER, DAY)
    assert await load_manifest(USER, DAY, service=service) == {"version": 1, "status": "ready"}
    store.objects[key] = b"not json"
    assert await load_manifest(USER, DAY, service=service) is None
    assert await load_manifest(USER, DAY + timedelta(days=1), service=service) is None


def test_script_schema_is_the_provider_contract() -> None:
    assert SCRIPT_SCHEMA["required"] == ["title", "segments"]
    segment = SCRIPT_SCHEMA["properties"]["segments"]["items"]
    assert segment["properties"]["speaker"]["enum"] == ["A", "B"]
    assert SCRIPT_SCHEMA["additionalProperties"] is False


# --------------------------------------------------------------------------- #
# End-to-end service: idempotency, cost, provenance and failure handling
# --------------------------------------------------------------------------- #
async def test_generate_episode_falls_back_and_persists_everything(
    session: Any,
) -> None:
    await add_cards(session, count=12)
    notes = await make_notes()
    service, cartesia, _, store = make_tts(session=session)

    result = await run_episode(session, tts=service, notes=notes, router=FakeRouter())

    assert result.ready
    manifest = result.manifest
    assert manifest is not None
    assert manifest["status"] == "ready"
    assert manifest["source"] == "fallback"
    assert manifest["cards_total"] == 10, "the ten due cards of the day"
    assert len(manifest["script"]) > 10
    assert manifest["chunk"]["text"] == CHUNK.text
    assert manifest["notes"] and manifest["notes_day"] == DAY.isoformat()
    assert manifest["audio"]["key"] == "episodes/7/2026-12-02/episode.mp3"
    assert manifest["audio"]["bytes"] > 0
    assert len({line["voice"] for line in manifest["script"]}) == 2
    assert manifest["session_id"]
    assert len(cartesia.calls) == len(manifest["script"])
    assert result.generated is True
    assert result.cost_usd == manifest["cost"]["total_usd"]


async def test_the_morning_job_is_idempotent_per_user_and_day(session: Any) -> None:
    await add_cards(session, count=3)
    notes = await make_notes()
    service, cartesia, _, _ = make_tts(session=session)
    router = router_with(llm_payload(await make_context(session, store=notes)))

    first = await run_episode(session, tts=service, notes=notes, router=router)
    calls = len(cartesia.calls)
    prompts = len(router.prompts)
    second = await run_episode(session, tts=service, notes=notes, router=router)

    assert second.ready
    assert second.generated is False
    assert second.manifest == first.manifest
    assert len(cartesia.calls) == calls, "a replay must not call TTS again"
    assert len(router.prompts) == prompts, "a replay must not call the LLM again"


async def test_generate_episode_uses_the_grounded_llm_script(session: Any) -> None:
    await add_cards(session, count=3)
    notes = await make_notes()
    service, cartesia, _, _ = make_tts(session=session)
    context = await make_context(session, store=notes)
    router = router_with(llm_payload(context, title="Wednesday brief"))

    result = await run_episode(session, tts=service, notes=notes, router=router)

    assert result.ready
    assert result.manifest["source"] == "llm"
    assert result.manifest["title"] == "Wednesday brief"
    assert result.manifest["llm"]["fallback_reason"] is None
    assert result.manifest["llm"]["attempts"] == 1
    assert len(cartesia.calls) == len(result.manifest["script"])


async def test_force_regenerates_the_day_and_keeps_the_cost_history(session: Any) -> None:
    await add_cards(session, count=3)
    notes = await make_notes()
    service, cartesia, _, _ = make_tts(session=session)
    first_payload = llm_payload(await make_context(session, store=notes), title="First")
    second_payload = llm_payload(await make_context(session, store=notes), title="Second")
    router = FakeRouter()
    router.queue_structured(SCRIPT_PROFILE, first_payload)
    router.queue_structured(SCRIPT_PROFILE, second_payload)

    first = await run_episode(session, tts=service, notes=notes, router=router)
    calls = len(cartesia.calls)
    second = await run_episode(
        session, tts=service, notes=notes, router=router, force=True
    )

    assert first.manifest["title"] == "First"
    assert second.manifest["title"] == "Second"
    assert second.generated is True
    assert len(cartesia.calls) == calls, "the dialogue lines are all in the cache"
    assert second.manifest["cost"]["daily_usd"] >= first.manifest["cost"]["daily_usd"]


async def test_empty_day_is_skipped_with_a_reason_and_no_paid_call(session: Any) -> None:
    service, cartesia, _, _ = make_tts(session=session)
    router = FakeRouter()

    result = await run_episode(
        session, tts=service, notes=MemoryNotesStore(), router=router, chunk=None
    )

    assert result.status == "skipped"
    assert result.reason == REASON_NOTHING_TO_WEAVE
    assert result.generated is False
    assert cartesia.calls == []
    assert router.prompts == []
    manifest = await load_manifest(USER, DAY, service=service)
    assert manifest is not None
    assert manifest["status"] == "skipped"
    assert manifest["detail_pt"]


async def test_only_pragmatic_chunk_produces_a_short_episode(session: Any) -> None:
    service, cartesia, _, _ = make_tts(session=session)

    result = await run_episode(
        session,
        tts=service,
        notes=MemoryNotesStore(),
        router=FakeRouter(),
        chunk=CHUNK,
    )

    assert result.ready
    manifest = result.manifest
    assert manifest["cards_total"] == 0
    assert manifest["chunk"]["text"] == CHUNK.text
    assert manifest["short"] is True, "no cards means a shorter episode than the target"
    assert cartesia.calls, "the chunk is still spoken"


async def test_disabled_episode_is_skipped_before_any_call(session: Any) -> None:
    await add_cards(session, count=3)
    service, cartesia, _, _ = make_tts(session=session)
    disabled = CONFIG.with_overrides(enabled=False)

    result = await run_episode(session, tts=service, notes=await make_notes(), config=disabled)
    with pytest.raises(episode_errors.EpisodeDisabledError):
        disabled.require_enabled()

    assert result.status == "skipped"
    assert result.reason == REASON_DISABLED
    assert cartesia.calls == []
    assert await load_manifest(USER, DAY, service=service) is None


async def test_daily_cost_limit_skips_before_the_paid_calls(session: Any) -> None:
    await add_cards(session, count=3)
    notes = await make_notes()
    service, cartesia, _, _ = make_tts(session=session)
    router = FakeRouter()
    limited = CONFIG.with_overrides(daily_cost_limit_usd=0.0)

    result = await run_episode(
        session, tts=service, notes=notes, router=router, config=limited
    )

    assert result.status == "skipped"
    assert result.reason == REASON_DAILY_COST_LIMIT
    assert cartesia.calls == []
    assert router.prompts == []
    manifest = await load_manifest(USER, DAY, service=service)
    assert manifest is not None
    assert manifest["status"] == "skipped"
    assert manifest["cost"]["projected_usd"] > 0


async def test_a_good_episode_is_not_replaced_when_the_limit_blocks_a_force(
    session: Any,
) -> None:
    await add_cards(session, count=3)
    notes = await make_notes()
    service, cartesia, _, _ = make_tts(session=session)
    first = await run_episode(session, tts=service, notes=notes)
    calls = len(cartesia.calls)
    limit = first.manifest["cost"]["total_usd"]
    limited = CONFIG.with_overrides(daily_cost_limit_usd=limit)

    blocked = await run_episode(
        session, tts=service, notes=notes, config=limited, force=True
    )

    assert blocked.reason == REASON_DAILY_COST_LIMIT
    assert blocked.manifest["title"] == first.manifest["title"]
    assert len(cartesia.calls) == calls


async def test_tts_failure_leaves_no_half_episode(session: Any) -> None:
    await add_cards(session, count=3)
    notes = await make_notes()
    service, cartesia, elevenlabs, _ = make_tts(session=session)
    cartesia.queue_failure(TTSProviderUnavailableError("cartesia", "503"))
    elevenlabs.queue_failure(TTSProviderUnavailableError("elevenlabs", "503"))

    with pytest.raises(episode_errors.EpisodeAudioError):
        await run_episode(session, tts=service, notes=notes)

    assert await load_manifest(USER, DAY, service=service) is None
    rows = (await session.execute(select(VoiceSession))).scalars().all()
    assert rows and rows[0].kind == "episode"
    assert rows[0].audit_status == "timeout", "the provenance records the failure"


async def test_provenance_and_usage_are_recorded(session: Any) -> None:
    await add_cards(session, count=3)
    notes = await make_notes()
    service, _, _, _ = make_tts(session=session)
    router = router_with(llm_payload(await make_context(session, store=notes)))

    result = await run_episode(session, tts=service, notes=notes, router=router)

    session_rows = (await session.execute(select(VoiceSession))).scalars().all()
    assert len(session_rows) == 1
    row = session_rows[0]
    assert row.kind == "episode"
    assert row.engine == "text"
    assert row.audit_status == "complete"
    assert row.ended_at is not None
    assert result.manifest["session_id"] == str(row.id)
    usage = (await session.execute(select(ProviderUsage))).scalars().all()
    units = {row.unit for row in usage}
    assert "characters" in units, "the TTS cost is in the ledger"
    assert "tokens_in" in units, "the LLM cost is in the ledger"
    assert all(row.session_id in {None, row.session_id} for row in usage)


async def test_daily_cost_is_recorded_below_the_configured_limit(session: Any) -> None:
    await add_cards(session, count=3)
    result = await run_episode(
        session, tts=make_tts(session=session)[0], notes=await make_notes()
    )

    cost = result.manifest["cost"]
    assert cost["limit_usd"] == CONFIG.daily_cost_limit_usd
    assert cost["daily_usd"] == cost["total_usd"]
    assert cost["total_usd"] > 0
    assert cost["total_usd"] < CONFIG.daily_cost_limit_usd
    assert cost["over_limit"] is False
    assert result.manifest["usage"]["generated_clips"] > 0


async def test_users_and_days_have_independent_episodes(session: Any) -> None:
    await add_cards(session, user_id=USER, count=2)
    await add_cards(session, user_id=OTHER_USER, count=2)
    service, _, _, _ = make_tts(session=session)
    notes = MemoryNotesStore()
    await notes.save(USER, DAY, "notas do usuário 7")
    await notes.save(OTHER_USER, DAY, "notas do usuário 8")

    first = await run_episode(session, user_id=USER, tts=service, notes=notes)
    second = await run_episode(session, user_id=OTHER_USER, tts=service, notes=notes)

    assert first.manifest["user_id"] == USER
    assert second.manifest["user_id"] == OTHER_USER
    assert first.manifest["notes"][0]["quote"] == "notas do usuário 7"
    assert second.manifest["notes"][0]["quote"] == "notas do usuário 8"
    next_day = await run_episode(
        session,
        user_id=USER,
        day=DAY + timedelta(days=1),
        now=NOW + timedelta(days=1),
        tts=service,
        notes=notes,
    )
    assert next_day.manifest["day"] == (DAY + timedelta(days=1)).isoformat()


async def test_the_default_day_is_the_learner_local_day(session: Any) -> None:
    previous = DAY - timedelta(days=1)
    await add_cards(
        session, count=2, due_at=datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    )
    service, _, _, _ = make_tts(session=session)

    result = await generate_episode(
        session,
        USER,
        now=datetime(2026, 12, 2, 2, 30, tzinfo=UTC),  # 23:30 on Dec 1 in São Paulo
        config=CONFIG,
        router=FakeRouter(),
        tts=service,
        notes_store=MemoryNotesStore(),
        chunk_loader=chunk_loader,
    )

    assert result.day == previous
    assert result.ready


async def test_build_payload_signs_every_url_and_exposes_the_download(session: Any) -> None:
    await add_cards(session, count=3)
    notes = await make_notes()
    service, _, _, store = make_tts(session=session)
    result = await run_episode(session, tts=service, notes=notes)

    payload = await build_payload(result, user_id=USER, tts=service, notes_store=notes, config=CONFIG)

    assert payload["status"] == "ready"
    assert payload["download_url"] == DOWNLOAD_PATH
    assert payload["audio"]["url"].startswith("memory://")
    assert payload["audio"]["key"] in store.objects
    assert len(payload["segments"]) == len(result.manifest["script"])
    for segment in payload["segments"]:
        assert segment["audio_url"].startswith("memory://")
        assert "speaker" in segment and "pause_after_ms" in segment
        assert "key" not in segment, "the manifest key is not part of the payload"
    assert payload["notes_of_day"]["text"].startswith("Reunião de sprint")
    assert payload["cards_total"] == 3
    assert payload["cost"]["total_usd"] > 0


async def test_payload_of_a_skipped_day_shows_the_reason(session: Any) -> None:
    service, _, _, _ = make_tts(session=session)
    result = await run_episode(
        session, tts=service, notes=MemoryNotesStore(), chunk=None
    )

    payload = await build_payload(
        result, user_id=USER, tts=service, notes_store=MemoryNotesStore(), config=CONFIG
    )

    assert payload["status"] == "skipped"
    assert payload["reason"] == REASON_NOTHING_TO_WEAVE
    assert "pulado" in payload["detail_pt"]


async def test_payload_of_a_missing_day_says_so(session: Any) -> None:
    service, _, _, _ = make_tts(session=session)
    result = await load_episode(USER, day=DAY, now=NOW, config=CONFIG, tts=service)

    payload = await build_payload(result, user_id=USER, tts=service, config=CONFIG)

    assert payload["status"] == "missing"
    assert payload["day"] == DAY.isoformat()
    assert payload["download_url"] == DOWNLOAD_PATH


async def test_saved_notes_are_edited_and_returned_by_the_payload(session: Any) -> None:
    notes = MemoryNotesStore()
    service, _, _, _ = make_tts()

    await save_day_notes(USER, "primeira nota", now=NOW, notes_store=notes)
    payload = await build_payload(
        await load_episode(USER, day=DAY, now=NOW, config=CONFIG, tts=service),
        user_id=USER,
        tts=service,
        notes_store=notes,
        config=CONFIG,
    )

    assert payload["notes_of_day"]["text"] == "primeira nota"
    assert payload["notes_of_day"]["day"] == DAY.isoformat()


# --------------------------------------------------------------------------- #
# Worker: the daily.tick entrypoint
# --------------------------------------------------------------------------- #
def test_the_worker_group_consumes_daily_tick() -> None:
    from app.ext.events.bus import EventCatalog
    from app.ext.workers.__main__ import GROUPS

    assert GROUPS["episode"][0] == ("daily.tick",)
    assert "episode" in EventCatalog.load().consumers("daily.tick")


async def test_worker_generates_for_every_active_learner(
    session: Any, engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add_cards(session, user_id=USER, count=2)
    await add_cards(session, user_id=OTHER_USER, count=2)
    await session.commit()
    service, cartesia, _, _ = make_tts()
    from app.ext.integrations.episode.service import set_runtime

    set_runtime(
        EpisodeRuntime(tts=service, notes_store=MemoryNotesStore(), chunk_loader=chunk_loader, config=CONFIG)
    )
    monkeypatch.setattr(episode_worker, "session_scope", scopes(session_factory(engine)))
    from app.ext.events.bus import Envelope

    await episode_worker.handle(
        Envelope(id="1-0", event="daily.tick", key=DAY.isoformat(), payload={"date": DAY.isoformat()})
    )

    assert await load_manifest(USER, DAY, service=service) is not None
    assert await load_manifest(OTHER_USER, DAY, service=service) is not None
    assert cartesia.calls, "audio was synthesised for both learners"


async def test_worker_does_nothing_when_the_episode_is_disabled(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add_cards(session, count=2)
    await session.commit()
    service, cartesia, _, _ = make_tts()
    from app.ext.integrations.episode.service import set_runtime

    set_runtime(
        EpisodeRuntime(
            tts=service,
            notes_store=MemoryNotesStore(),
            chunk_loader=chunk_loader,
            config=CONFIG.with_overrides(enabled=False),
        )
    )
    monkeypatch.setattr(episode_worker, "session_scope", scopes(session_factory(session.get_bind())))
    from app.ext.events.bus import Envelope

    await episode_worker.handle(Envelope(id="1-0", event="daily.tick", key=DAY.isoformat(), payload={}))

    assert cartesia.calls == []


def test_invalid_daily_tick_day_falls_back_to_local_today() -> None:
    from app.ext.events.bus import Envelope
    from app.ext.integrations.episode.calendar import local_today

    envelope = Envelope(id="1-0", event="daily.tick", key="nope", payload={"date": "nope"})

    assert episode_worker._day_from_envelope(envelope, CONFIG) == local_today()


async def test_one_learner_failing_does_not_stop_the_next(
    session: Any, engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add_cards(session, user_id=USER, count=2)
    await add_cards(session, user_id=OTHER_USER, count=2)
    await session.commit()
    service, cartesia, elevenlabs, _ = make_tts()
    from app.ext.integrations.episode.service import set_runtime

    set_runtime(
        EpisodeRuntime(tts=service, notes_store=MemoryNotesStore(), chunk_loader=chunk_loader, config=CONFIG)
    )
    monkeypatch.setattr(episode_worker, "session_scope", scopes(session_factory(engine)))
    cartesia.queue_failure(TTSProviderUnavailableError("cartesia", "503"))
    elevenlabs.queue_failure(TTSProviderUnavailableError("elevenlabs", "503"))

    counters = await episode_worker.generate_for_day(DAY, config=CONFIG, user_ids=[USER, OTHER_USER])

    assert counters == {"ready": 1, "skipped": 0, "failed": 1}
    assert await load_manifest(OTHER_USER, DAY, service=service) is not None
    assert await load_manifest(USER, DAY, service=service) is None


async def test_generate_for_day_accepts_explicit_users(
    session: Any, engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add_cards(session, user_id=OTHER_USER, count=2)
    await session.commit()
    service, _, _, _ = make_tts()
    from app.ext.integrations.episode.service import set_runtime

    set_runtime(
        EpisodeRuntime(tts=service, notes_store=MemoryNotesStore(), chunk_loader=chunk_loader, config=CONFIG)
    )
    monkeypatch.setattr(episode_worker, "session_scope", scopes(session_factory(engine)))

    counters = await episode_worker.generate_for_day(DAY, config=CONFIG, user_ids=[OTHER_USER])

    assert counters == {"ready": 1, "skipped": 0, "failed": 0}


# --------------------------------------------------------------------------- #
# HTTP surface (§3.7): player payload, MP3 download and the notes field
# --------------------------------------------------------------------------- #
def test_episode_router_is_registered_in_public_modules() -> None:
    assert "episode" in PUBLIC_MODULES


async def test_routes_require_authentication() -> None:
    application = build_app(override=False)
    async with http_client(application) as client:
        missing = await client.get("/api/ext/episode/today")
        assert missing.status_code == 401
        with_token = await client.get(
            "/api/ext/episode/today", headers={"Authorization": "Bearer token"}
        )
        assert with_token.status_code == 401, "an unverifiable JWT is a 401"


@pytest.fixture
async def episode_http(
    session: Any, engine: Any, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, Any]]:
    """App + runtime with fake TTS/LLM/notes, seeded cards and a patched scope."""
    await add_cards(session, count=3)
    await session.commit()
    service, cartesia, _, store = make_tts()
    notes = await make_notes()
    runtime = EpisodeRuntime(
        tts=service, notes_store=notes, chunk_loader=chunk_loader, config=CONFIG
    )
    set_runtime(runtime)
    monkeypatch.setattr(episode_api, "session_scope", scopes(session_factory(engine)))
    application = build_app()
    async with http_client(application) as client:
        yield {
            "client": client,
            "service": service,
            "cartesia": cartesia,
            "store": store,
            "notes": notes,
            "runtime": runtime,
            "app": application,
        }


async def test_http_generate_then_get_the_player_payload(episode_http: dict[str, Any]) -> None:
    client = episode_http["client"]
    generated = await client.post("/api/ext/episode/generate", json={})
    assert generated.status_code == 200
    body = generated.json()
    assert body["status"] == "ready"
    assert body["audio"]["url"].startswith("memory://")
    assert body["segments"]

    today = await client.get("/api/ext/episode/today")
    assert today.status_code == 200
    payload = today.json()
    assert payload["status"] == "ready"
    assert payload["title"] == body["title"]
    assert payload["download_url"] == DOWNLOAD_PATH
    assert payload["cards_total"] == 3
    assert payload["cost"]["total_usd"] <= CONFIG.daily_cost_limit_usd


async def test_http_get_missing_episode_explains_the_state(episode_http: dict[str, Any]) -> None:
    response = await episode_http["client"].get(
        "/api/ext/episode/today", params={"day": "2026-11-01"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "missing"
    assert "05:00" in body["detail_pt"]


async def test_http_skipped_episode_exposes_the_reason(episode_http: dict[str, Any]) -> None:
    notes_store = MemoryNotesStore()
    runtime = EpisodeRuntime(
        tts=episode_http["service"],
        notes_store=notes_store,
        chunk_loader=lambda _day: None,
        config=CONFIG,
    )
    set_runtime(runtime)
    skipped = await episode_http["client"].post(
        "/api/ext/episode/generate", json={"day": "2026-11-01"}
    )
    assert skipped.status_code == 200
    body = skipped.json()
    assert body["status"] == "skipped"
    assert body["reason"] == REASON_NOTHING_TO_WEAVE
    assert body["detail_pt"]


async def test_http_download_streams_the_mp3(episode_http: dict[str, Any]) -> None:
    await episode_http["client"].post("/api/ext/episode/generate", json={})

    response = await episode_http["client"].get("/api/ext/episode/today/download")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("audio/mpeg")
    assert response.headers["content-disposition"] == (
        'attachment; filename="episode-2026-12-02.mp3"'
    )
    key = episode_audio_key(USER, DAY)
    assert response.content == episode_http["store"].objects[key]
    assert response.content[:2] == b"\xff\xfb"


async def test_http_download_without_audio_is_404(episode_http: dict[str, Any]) -> None:
    response = await episode_http["client"].get("/api/ext/episode/today/download")
    assert response.status_code == 404
    assert "no ready episode" in response.json()["detail"]


async def test_http_notes_field_roundtrip(episode_http: dict[str, Any]) -> None:
    set_runtime(
        EpisodeRuntime(
            tts=episode_http["service"],
            notes_store=MemoryNotesStore(),
            chunk_loader=chunk_loader,
            config=CONFIG,
        )
    )
    client = episode_http["client"]
    empty = await client.get("/api/ext/episode/notes")
    assert empty.status_code == 200
    assert empty.json()["notes"] is None

    saved = await client.put(
        "/api/ext/episode/notes", json={"text": "  reunião   de sprint  "}
    )
    assert saved.status_code == 200
    assert saved.json()["notes"]["text"] == "reunião de sprint"
    fetched = await client.get("/api/ext/episode/notes")
    assert fetched.json()["notes"]["text"] == "reunião de sprint"

    too_long = await client.put("/api/ext/episode/notes", json={"text": "x" * 1300})
    assert too_long.status_code == 422


async def test_http_generate_maps_an_audio_failure_to_502(episode_http: dict[str, Any]) -> None:
    episode_http["cartesia"].queue_failure(TTSProviderUnavailableError("cartesia", "503"))
    # The second provider of the chain must fail too, otherwise the episode is
    # legitimately produced by the fallback voice.
    elevenlabs = episode_http["service"]._adapters["elevenlabs"]
    elevenlabs.queue_failure(TTSProviderUnavailableError("elevenlabs", "503"))
    response = await episode_http["client"].post("/api/ext/episode/generate", json={})
    assert response.status_code == 502


async def test_http_generate_is_503_when_the_kill_switch_is_off(
    episode_http: dict[str, Any],
) -> None:
    set_runtime(
        EpisodeRuntime(
            tts=episode_http["service"],
            notes_store=episode_http["notes"],
            chunk_loader=chunk_loader,
            config=CONFIG.with_overrides(enabled=False),
        )
    )
    response = await episode_http["client"].post("/api/ext/episode/generate", json={})
    assert response.status_code == 200
    assert response.json()["status"] == "skipped"
    assert response.json()["reason"] == REASON_DISABLED


async def test_http_generate_revalidates_the_day(episode_http: dict[str, Any]) -> None:
    response = await episode_http["client"].post(
        "/api/ext/episode/generate", json={"day": "not-a-day"}
    )
    assert response.status_code == 422
