"""Tests for the Anki + asbplayer bridge (ROADMAP §7 T7.3).

Every test is offline: ``respx`` answers the AnkiConnect calls with the in-memory
:class:`FakeAnki` below, the SQLite ``ep`` schema comes from the suite's
``session`` fixture, and the reference clips come from a :class:`MemoryTTSStore`.
The suite never opens port 8765 and never calls a real Anki — the manual
verification with a live Anki is documented in ``.work/roadmap/T7.3.md`` and
ROADMAP §R6.

What is pinned here, criterion by criterion of §7 T7.3:

* the AnkiConnect client (request envelope, version handshake, retries, error
  mapping, media, notes, reviews);
* the mirror note type and field/tag mapping (cue in PT, sentence, three
  registers, IPA, PB tip, MP3, card id);
* idempotent export keyed on ``ep.spoken_cards.anki_note_id``, active-only;
* mining import from the asbplayer/Yomitan decks and from the portable JSON/TSV
  payload, with deduplication, into cards (``source = mining``) and the T3.6
  word bank (``source = mining``);
* review import (``getReviewsOfCards``) as append-only ``anki_mobile`` logs,
  UTC, chronological, with the no-double-counting guards of ADR-005;
* the HTTP routes (auth seam, status, export, import, sync, error mapping);
* the ``card.created`` worker.
"""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio
import respx
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.api import PUBLIC_PREFIX, build_router
from app.ext.api import anki as anki_api
from app.ext.api.deps import CurrentUser, current_user
from app.ext.core.settings import ExtSettings, get_settings
from app.ext.db.models import ErrorNode, SpokenCard, SpokenReviewLog, Word
from app.ext.events.bus import Envelope, EventBus
from app.ext.integrations.anki import asbplayer, notes, service, worker
from app.ext.integrations.anki.client import AnkiConnectClient, AnkiNoteInfo
from app.ext.integrations.anki.config import AnkiConfig, load_config
from app.ext.integrations.anki.errors import (
    AnkiActionError,
    AnkiCardNotExportableError,
    AnkiCardNotFoundError,
    AnkiConfigError,
    AnkiConnectionError,
    AnkiDisabledError,
    AnkiProtocolError,
    MiningPayloadError,
)
from app.ext.srs.cards import as_utc
from app.ext.tts.cache import MemoryTTSStore, card_audio_key

USER = 11
OTHER_USER = 12
NOW = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
BASE_URL = "http://anki.test:8765"
AUDIO = b"ID3\x04\x00\x00fake-mp3-bytes"
CUE = "Discordar do prazo com educação."
TARGET = "I'd push back on that deadline."


# --------------------------------------------------------------------------- #
# Fake AnkiConnect (respx side effect)
# --------------------------------------------------------------------------- #
def epoch_ms(instant: datetime) -> int:
    """Anki review ids are epoch milliseconds (UTC)."""
    return int(instant.timestamp() * 1000)


class FakeAnki:
    """Minimal in-memory AnkiConnect: just enough of the actions the bridge uses."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.decks: list[str] = ["English::Spoken"]
        self.models: list[str] = ["EP Spoken Card"]
        self.notes: dict[int, dict[str, Any]] = {}
        self.finds: dict[str, list[int]] = {}
        self.reviews: dict[str, list[dict[str, Any]]] = {}
        self.media: dict[str, str] = {}
        self.action_errors: dict[str, str] = {}
        self.queues: dict[str, list[Any]] = {}
        self.raises: dict[str, list[BaseException]] = {}
        self.responses: dict[str, list[httpx.Response]] = {}
        self.version = 6
        self.next_note_id = 1000

    # -- inspection --------------------------------------------------------
    def payloads(self, action: str) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["action"] == action]

    def count(self, action: str) -> int:
        return len(self.payloads(action))

    def actions(self) -> list[str]:
        return [call["action"] for call in self.calls]

    def last(self, action: str) -> dict[str, Any]:
        return self.payloads(action)[-1]

    # -- scripting ---------------------------------------------------------
    def enqueue(self, action: str, *values: Any) -> None:
        self.queues.setdefault(action, []).extend(values)

    def raise_on(self, action: str, *errors: BaseException) -> None:
        self.raises.setdefault(action, []).extend(errors)

    def respond(self, action: str, *responses: httpx.Response) -> None:
        self.responses.setdefault(action, []).extend(responses)

    def add_note(
        self,
        fields: dict[str, str],
        *,
        tags: tuple[str, ...] | list[str] = (),
        model: str = "Basic",
        card_ids: list[int] | None = None,
        note_id: int | None = None,
    ) -> int:
        """Register a note in the fake collection; returns its id."""
        resolved = self.next_note_id if note_id is None else int(note_id)
        if resolved == self.next_note_id:
            self.next_note_id += 1
        cards = list(card_ids) if card_ids is not None else [resolved * 10 + 1]
        self.notes[resolved] = {
            "noteId": resolved,
            "modelName": model,
            "tags": list(tags),
            "fields": {
                name: {"value": value, "order": index}
                for index, (name, value) in enumerate(fields.items())
            },
            "cards": cards,
        }
        for card_id in cards:
            self.reviews.setdefault(str(card_id), [])
        return resolved

    def add_review(self, anki_card_id: int, record: dict[str, Any]) -> None:
        self.reviews.setdefault(str(anki_card_id), []).append(record)

    # -- HTTP --------------------------------------------------------------
    def handler(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        action = str(payload.get("action"))
        params = payload.get("params") or {}
        self.calls.append(payload)
        failed = self.raises.get(action)
        if failed:
            raise failed.pop(0)
        queued = self.responses.get(action)
        if queued:
            return queued.pop(0)
        if action in self.action_errors:
            return httpx.Response(
                200, json={"result": None, "error": self.action_errors[action]}
            )
        return httpx.Response(200, json={"result": self._dispatch(action, params), "error": None})

    def _dispatch(self, action: str, params: dict[str, Any]) -> Any:
        if action == "version":
            return self.version
        if action == "deckNames":
            return list(self.decks)
        if action == "modelNames":
            return list(self.models)
        if action == "modelFieldNames":
            return list(notes.NOTE_TYPE_FIELDS)
        if action == "createDeck":
            self.decks.append(str(params["deck"]))
            return len(self.decks)
        if action == "createModel":
            self.models.append(str(params["modelName"]))
            return {"id": len(self.models)}
        if action == "findNotes":
            queued = self.queues.get("findNotes")
            if queued:
                return list(queued.pop(0))
            return list(self.finds.get(str(params.get("query")), []))
        if action == "notesInfo":
            return [
                self.notes[note_id]
                for note_id in params.get("notes", [])
                if note_id in self.notes
            ]
        if action == "addNote":
            note = params["note"]
            queued_note = self.queues.get("addNote")
            if queued_note:
                value = queued_note.pop(0)
                if value is None:
                    return None
                self.add_note(
                    note.get("fields", {}),
                    tags=note.get("tags", ()),
                    model=note.get("modelName", "Basic"),
                    note_id=int(value),
                )
                return int(value)
            return self.add_note(
                note.get("fields", {}),
                tags=note.get("tags", ()),
                model=note.get("modelName", "Basic"),
            )
        if action == "storeMediaFile":
            filename = str(params["filename"])
            self.media[filename] = str(params["data"])
            return filename
        if action == "getReviewsOfCards":
            return {
                str(card_id): list(self.reviews.get(str(card_id), []))
                for card_id in params.get("cards", [])
            }
        return None


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def anki() -> Iterator[FakeAnki]:
    """Ankiconnect intercepted by respx (no socket is ever opened)."""
    fake = FakeAnki()
    with respx.mock(assert_all_called=False) as mock:
        mock.post(BASE_URL).mock(side_effect=fake.handler)
        yield fake


@pytest.fixture
def settings_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Enable the bridge and point it at the fake endpoint."""
    monkeypatch.setenv("EP_ANKI_ENABLED", "true")
    monkeypatch.setenv("EP_ANKI_BASE_URL", BASE_URL)
    monkeypatch.setenv("EP_ANKI_MAX_RETRIES", "2")
    monkeypatch.setenv("EP_ANKI_TIMEOUT_S", "5")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def config(settings_env: None) -> AnkiConfig:
    """The resolved configuration of the enabled bridge."""
    return load_config()


@pytest_asyncio.fixture
async def client(
    config: AnkiConfig, anki: FakeAnki
) -> AsyncIterator[AnkiConnectClient]:
    """AnkiConnect client wired to the fake and installed as the service default."""
    sleeps: list[float] = []

    async def no_sleep(delay: float) -> None:
        sleeps.append(delay)

    instance = AnkiConnectClient(config, sleep=no_sleep)
    service.set_client(instance)
    yield instance
    await instance.aclose()
    service.set_client(None)


@pytest.fixture(autouse=True)
def audio_store() -> Iterator[MemoryTTSStore]:
    """Deterministic T3.4 store: no MinIO, no signed URL that could expire."""
    store = MemoryTTSStore(bucket="ep-test")
    service.set_audio_store(store)
    yield store
    service.set_audio_store(None)


async def put_audio(store: MemoryTTSStore, card: SpokenCard, data: bytes = AUDIO) -> str:
    """Store the 1.0x reference clip of a card under the §3.9 key."""
    key = card_audio_key(str(card.id), "target", 1.0)
    await store.put(key, data, cache_key="test", content_type="audio/mpeg")
    return key


async def make_card(
    session: AsyncSession,
    *,
    user_id: int = USER,
    status: str = "active",
    note_id: int | None = None,
    source: str = "insight",
    prompt_cue: str = CUE,
    target_sentence: str = TARGET,
    tags: list[str] | None = None,
    error_node_id: uuid.UUID | None = None,
    reference_audio_url: str | None = None,
) -> SpokenCard:
    """Insert one ``ep.spoken_cards`` row (the card API itself is T4.4's)."""
    card = SpokenCard(
        user_id=user_id,
        source=source,
        prompt_cue=prompt_cue,
        target_sentence=target_sentence,
        register_casual="I'd push back on that deadline.",
        register_native="I'd push back on the deadline, honestly.",
        register_formal="I would respectfully push back on that deadline.",
        target_ipa="aɪ wʊd pʊʃ bæk",
        pb_trap_tip="'push back on' — não 'push back in'.",
        reference_audio_url=reference_audio_url,
        tags=list(tags or []),
        status=status,
        desired_retention=0.90,
        anki_note_id=note_id,
        error_node_id=error_node_id,
    )
    session.add(card)
    await session.flush()
    return card


async def make_error_node(
    session: AsyncSession,
    *,
    user_id: int = USER,
    taxonomy: str = "pro_drop_syntax",
    pattern_key: str = "missing_dummy_it",
) -> ErrorNode:
    node = ErrorNode(
        user_id=user_id,
        taxonomy=taxonomy,
        pattern_key=pattern_key,
        description="Falta o expletivo it.",
    )
    session.add(node)
    await session.flush()
    return node


async def review_rows(session: AsyncSession) -> list[SpokenReviewLog]:
    result = await session.execute(select(SpokenReviewLog).order_by(SpokenReviewLog.id))
    return list(result.scalars().all())


def build_app(*, user_id: int = USER, override: bool = True) -> FastAPI:
    """The anki router mounted like ``app.ext.api.mount_ext`` does."""
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("anki",)))
    if override:
        application.dependency_overrides[current_user] = lambda: CurrentUser(id=user_id)
    return application


def http_client(application: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://test"
    )


@pytest.fixture
def patched_scope(session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the router at the test session (no global engine, no file)."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    monkeypatch.setattr(anki_api, "session_scope", scope)


# --------------------------------------------------------------------------- #
# Configuration (env > flags.yaml > defaults; the bridge is opt-in)
# --------------------------------------------------------------------------- #
def test_bridge_is_disabled_by_default() -> None:
    resolved = load_config(ExtSettings(_env_file=None), flags_data={})
    assert resolved.enabled is False
    assert resolved.base_url == "http://127.0.0.1:8765"
    assert resolved.note_type == "EP Spoken Card"
    assert resolved.deck == "English::Spoken"
    assert resolved.mining_deck == "English::Mining"
    assert resolved.vocab_deck == "English::Vocabulary"
    with pytest.raises(AnkiDisabledError, match="EP_ANKI_ENABLED"):
        resolved.require_enabled()


def test_flags_block_overrides_the_code_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    # Guard against an EP_ANKI_* variable leaking from the developer's machine.
    for name in ("EP_ANKI_ENABLED", "EP_ANKI_DECK", "EP_ANKI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    resolved = load_config(
        ExtSettings(_env_file=None),
        flags_data={"anki": {"enabled": True, "deck": "Mined::Deck", "base_url": BASE_URL}},
    )
    assert resolved.enabled is True
    assert resolved.deck == "Mined::Deck"
    assert resolved.base_url == BASE_URL


def test_explicit_env_wins_over_the_flags_block(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EP_ANKI_DECK", "Env::Deck")
    get_settings.cache_clear()
    resolved = load_config(flags_data={"anki": {"deck": "Flags::Deck"}})
    assert resolved.deck == "Env::Deck"
    get_settings.cache_clear()


def test_invalid_base_url_names_the_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EP_ANKI_BASE_URL", "anki:8765")
    get_settings.cache_clear()
    with pytest.raises(AnkiConfigError, match="EP_ANKI_BASE_URL"):
        load_config()
    get_settings.cache_clear()


def test_invalid_enabled_flag_raises_a_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    resolved = ExtSettings(_env_file=None)
    with pytest.raises(AnkiConfigError, match="enabled"):
        load_config(resolved, flags_data={"anki": {"enabled": "sometimes"}})


def test_headless_url_is_kept_verbatim(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EP_ANKI_BASE_URL", "http://127.0.0.1:8766/api")
    get_settings.cache_clear()
    try:
        assert load_config().base_url.endswith(":8766/api")
    finally:
        get_settings.cache_clear()


# --------------------------------------------------------------------------- #
# AnkiConnect client
# --------------------------------------------------------------------------- #
async def test_call_posts_the_ankiconnect_envelope(
    client: AnkiConnectClient, anki: FakeAnki
) -> None:
    anki.decks = ["Default"]
    assert await client.deck_names() == ["Default"]
    call = anki.last("deckNames")
    assert call["action"] == "deckNames"
    assert call["version"] == 6
    assert "params" not in call


async def test_api_key_is_sent_when_configured(anki: FakeAnki, config: AnkiConfig) -> None:
    resolved = config.with_overrides(api_key="s3cret")
    async with AnkiConnectClient(resolved) as client:
        await client.deck_names()
    assert anki.last("deckNames")["key"] == "s3cret"


async def test_version_is_cached_after_the_handshake(
    client: AnkiConnectClient, anki: FakeAnki
) -> None:
    assert await client.version() == 6
    assert await client.version() == 6
    assert await client.ensure_supported() == 6
    assert anki.count("version") == 1


async def test_an_old_addon_fails_with_an_actionable_error(
    anki: FakeAnki, config: AnkiConfig
) -> None:
    anki.version = 5
    async with AnkiConnectClient(config) as client:
        with pytest.raises(AnkiProtocolError, match="needs v6"):
            await client.ensure_supported()


async def test_transport_errors_are_retried_then_reported(
    anki: FakeAnki, config: AnkiConfig
) -> None:
    sleeps: list[float] = []

    async def no_sleep(delay: float) -> None:
        sleeps.append(delay)

    anki.raise_on("version", httpx.ConnectError("no route"))
    anki.raise_on("version", httpx.ConnectError("still no route"))
    anki.raise_on("version", httpx.ConnectError("never"))
    client = AnkiConnectClient(config, sleep=no_sleep)
    try:
        with pytest.raises(AnkiConnectionError, match="Anki is not reachable"):
            await client.version()
    finally:
        await client.aclose()
    assert anki.count("version") == 3  # 1 attempt + 2 retries
    assert sleeps == [0.5, 1.5]


async def test_http_5xx_is_retried_and_a_later_success_wins(
    anki: FakeAnki, config: AnkiConfig
) -> None:
    anki.respond("version", httpx.Response(503, text="busy"))
    walks: list[float] = []

    async def no_sleep(delay: float) -> None:
        walks.append(delay)

    client = AnkiConnectClient(config, sleep=no_sleep)
    try:
        assert await client.version() == 6
    finally:
        await client.aclose()
    assert anki.count("version") == 2
    assert walks == [0.5]


async def test_http_4xx_is_not_retried(anki: FakeAnki, client: AnkiConnectClient) -> None:
    anki.action_errors["deckNames"] = "unsupported action"
    with pytest.raises(AnkiActionError, match="unsupported action"):
        await client.deck_names()
    assert anki.count("deckNames") == 1


async def test_invalid_json_is_a_protocol_error(
    anki: FakeAnki, client: AnkiConnectClient
) -> None:
    anki.respond("deckNames", httpx.Response(200, text="<html>not json</html>"))
    with pytest.raises(AnkiProtocolError, match="not JSON"):
        await client.deck_names()


async def test_missing_result_is_a_protocol_error(
    anki: FakeAnki, client: AnkiConnectClient
) -> None:
    anki.respond("deckNames", httpx.Response(200, json={"error": None}))
    with pytest.raises(AnkiProtocolError, match="no 'result'"):
        await client.deck_names()


async def test_http_error_status_is_a_protocol_error(
    anki: FakeAnki, client: AnkiConnectClient
) -> None:
    anki.respond("deckNames", httpx.Response(404, text="nope"))
    with pytest.raises(AnkiProtocolError, match="HTTP 404"):
        await client.deck_names()


async def test_store_media_file_sends_base64(anki: FakeAnki, client: AnkiConnectClient) -> None:
    filename = await client.store_media_file("ep_spoken_abc.mp3", AUDIO)
    assert filename == "ep_spoken_abc.mp3"
    sent = anki.last("storeMediaFile")["params"]
    assert base64.b64decode(sent["data"]) == AUDIO


async def test_notes_info_flattens_fields_and_card_ids(
    anki: FakeAnki, client: AnkiConnectClient
) -> None:
    anki.add_note(
        {"Sentence": "I'd push back.", "Translation": "Eu recusaria."},
        tags=("asbplayer",),
        card_ids=[900, 901],
    )
    infos = await client.notes_info([1000])
    assert len(infos) == 1
    info = infos[0]
    assert info.note_id == 1000
    assert info.tags == ("asbplayer",)
    assert info.fields["Sentence"] == "I'd push back."
    assert info.card_ids == (900, 901)


async def test_notes_info_accepts_plain_string_fields(
    anki: FakeAnki, config: AnkiConfig
) -> None:
    anki.notes[42] = {
        "noteId": 42,
        "modelName": "Basic",
        "tags": [],
        "fields": {"Front": "plain value"},
    }
    async with AnkiConnectClient(config) as client:
        infos = await client.notes_info([42])
    assert infos[0].fields == {"Front": "plain value"}
    assert infos[0].card_ids == ()


async def test_get_reviews_of_cards_parses_the_revlog(
    anki: FakeAnki, client: AnkiConnectClient
) -> None:
    anki.add_review(
        900,
        {
            "id": epoch_ms(NOW),
            "usn": 1,
            "ease": 3,
            "ivl": 2,
            "lastIvl": 1,
            "factor": 2500,
            "time": 1200,
            "type": 1,
        },
    )
    reviews = await client.get_reviews_of_cards([900])
    record = reviews["900"][0]
    assert record.ease == 3
    assert record.instant == NOW
    assert record.is_importable is True


async def test_get_reviews_of_cards_filters_a_cram_review(
    anki: FakeAnki, client: AnkiConnectClient
) -> None:
    anki.add_review(
        900,
        {"id": epoch_ms(NOW), "ease": 3, "ivl": 0, "lastIvl": 0, "factor": 0, "time": 9, "type": 3},
    )
    reviews = await client.get_reviews_of_cards([900])
    assert reviews["900"][0].is_importable is False


async def test_add_note_returns_none_when_ankiconnect_refuses(
    anki: FakeAnki, client: AnkiConnectClient
) -> None:
    anki.enqueue("addNote", None)
    note = {"deckName": "English::Spoken", "modelName": "EP Spoken Card", "fields": {}}
    assert await client.add_note(note) is None


async def test_create_model_sends_the_declared_fields_and_template(
    anki: FakeAnki, client: AnkiConnectClient
) -> None:
    await client.create_model(
        model_name="EP Spoken Card",
        in_order_fields=notes.NOTE_TYPE_FIELDS,
        css=".card {}",
        card_templates=notes.NOTE_TYPE_TEMPLATES,
    )
    sent = anki.last("createModel")["params"]
    assert sent["modelName"] == "EP Spoken Card"
    assert sent["inOrderFields"] == list(notes.NOTE_TYPE_FIELDS)
    assert sent["isCloze"] is False
    assert "{{PromptCue}}" in sent["cardTemplates"][0]["Front"]
    assert "{{Audio}}" in sent["cardTemplates"][0]["Back"]


# --------------------------------------------------------------------------- #
# Note type and field/tag mapping
# --------------------------------------------------------------------------- #
async def test_note_fields_carry_the_whole_card(session: AsyncSession) -> None:
    card = await make_card(session, tags=["prazo"])
    fields = notes.note_fields(card, audio_filename="ep_spoken_x.mp3")
    assert fields[notes.FIELD_PROMPT_CUE] == CUE
    assert fields[notes.FIELD_TARGET_SENTENCE] == TARGET
    assert "casual" in fields[notes.FIELD_REGISTERS]
    assert "formal" in fields[notes.FIELD_REGISTERS]
    assert fields[notes.FIELD_IPA] == "aɪ wʊd pʊʃ bæk"
    assert fields[notes.FIELD_PB_TRAP_TIP] == "'push back on' — não 'push back in'."
    assert fields[notes.FIELD_AUDIO] == "[sound:ep_spoken_x.mp3]"
    assert fields[notes.FIELD_CARD_ID] == str(card.id)


async def test_note_fields_without_audio_do_not_fake_a_sound(session: AsyncSession) -> None:
    card = await make_card(session)
    assert notes.note_fields(card)[notes.FIELD_AUDIO] == ""


async def test_tags_carry_the_mirror_card_source_and_error_node(
    session: AsyncSession,
) -> None:
    node = await make_error_node(session)
    card = await make_card(session, tags=["prazo final"], error_node_id=node.id)
    tags = notes.tags_for_card(card, taxonomy=node.taxonomy, pattern_key=node.pattern_key)
    assert notes.MIRROR_TAG in tags
    assert notes.card_tag(card.id) in tags
    assert "ep::source::insight" in tags
    assert "ep::taxonomy::pro_drop_syntax" in tags
    assert "ep::pattern::missing_dummy_it" in tags
    assert "prazo-final" in tags


def test_tags_are_sanitised_for_anki_queries() -> None:
    assert notes.sanitise_tag("  push back on ") == "push-back-on"
    assert notes.sanitise_tag('bad"tag*') == "bad-tag"
    assert notes.sanitise_tag("a" * 100) == "a" * 64


def test_card_id_roundtrips_through_the_hidden_field() -> None:
    card_id = uuid.uuid4()
    fields = {notes.FIELD_CARD_ID: str(card_id)}
    assert notes.card_uuid_from_note(fields) == card_id
    assert notes.card_uuid_from_note({notes.FIELD_CARD_ID: "not-a-uuid"}) is None
    assert notes.card_uuid_from_note({}) is None


def test_is_mirror_note_reads_the_tag_or_the_card_id_field() -> None:
    card_id = uuid.uuid4()
    assert notes.is_mirror_note([notes.MIRROR_TAG]) is True
    assert notes.is_mirror_note([], {notes.FIELD_CARD_ID: str(card_id)}) is True
    assert notes.is_mirror_note(["asbplayer"], {"Sentence": "I'd push back."}) is False


def test_deck_query_quotes_the_configured_deck() -> None:
    assert notes.deck_query("English::Spoken") == 'deck:"English::Spoken"'


# --------------------------------------------------------------------------- #
# asbplayer / Yomitan adapter
# --------------------------------------------------------------------------- #
def test_plain_text_strips_html_and_media_markers() -> None:
    value = "I'd <b>push back</b> on that.<br>[sound:asbplayer-1.mp3]"
    assert asbplayer.plain_text(value) == "I'd push back on that."


def test_sentence_from_note_uses_the_field_aliases() -> None:
    note = AnkiNoteInfo(
        note_id=7,
        model_name="Basic",
        tags=("asbplayer",),
        fields={
            "Sentence": "I'd <i>push back</i> on that deadline.",
            "Translation": "Eu recusaria aquele prazo.",
            "Source": "YouTube",
            "Timestamp": "01:23",
        },
    )
    mined = asbplayer.sentence_from_note(note)
    assert mined is not None
    assert mined.sentence == "I'd push back on that deadline."
    assert mined.translation == "Eu recusaria aquele prazo."
    assert mined.source == "YouTube"
    assert mined.timestamp == "01:23"
    assert mined.tags == ("asbplayer",)


def test_sentence_from_note_prefers_sentence_over_the_front_field() -> None:
    note = AnkiNoteInfo(
        note_id=1,
        model_name="Basic",
        tags=(),
        fields={"Front": "Front <b>sentence</b>", "Sentence": "The real sentence."},
    )
    mined = asbplayer.sentence_from_note(note)
    assert mined is not None
    assert mined.sentence == "The real sentence."


def test_a_note_without_a_sentence_is_skipped() -> None:
    note = AnkiNoteInfo(note_id=1, model_name="Basic", tags=(), fields={"Translation": "x"})
    assert asbplayer.sentence_from_note(note) is None


def test_word_from_note_reads_the_word_field() -> None:
    note = AnkiNoteInfo(
        note_id=2,
        model_name="Basic",
        tags=("yomitan",),
        fields={"Word": "deadline", "Translation": "prazo", "Part of Speech": "noun"},
    )
    word = asbplayer.word_from_note(note)
    assert word is not None
    assert word.term == "deadline"
    assert word.translation == "prazo"
    assert word.pos == "noun"


def test_parse_mining_json_accepts_a_list_and_an_object() -> None:
    as_list = asbplayer.parse_mining_json(
        json.dumps([{"sentence": "I'd push back.", "translation": "Eu recusaria."}])
    )
    as_object = asbplayer.parse_mining_json(
        json.dumps({"sentences": [{"text": "I'd push back.", "word": "push back"}]})
    )
    assert as_list[0].sentence == "I'd push back."
    assert as_list[0].translation == "Eu recusaria."
    assert as_object[0].word == "push back"


def test_parse_mining_json_rejects_an_unusable_payload() -> None:
    with pytest.raises(MiningPayloadError, match="not valid JSON"):
        asbplayer.parse_mining_json("{not json")
    with pytest.raises(MiningPayloadError, match="no usable entry"):
        asbplayer.parse_mining_json(json.dumps([{"translation": "sem frase"}]))


def test_parse_mining_tsv_with_and_without_a_header() -> None:
    with_header = asbplayer.parse_mining_tsv(
        "sentence\ttranslation\tword\nI'd push back.\tEu recusaria.\tpush back\n"
    )
    positional = asbplayer.parse_mining_tsv(
        "I'd push back.\tEu recusaria.\tpush back\n"
    )
    assert with_header[0].sentence == "I'd push back."
    assert with_header[0].word == "push back"
    assert positional[0].translation == "Eu recusaria."
    assert positional[0].word == "push back"


def test_parse_payload_detects_json_and_tsv() -> None:
    assert asbplayer.parse_mining_payload('[{"sentence": "Hi."}]')[0].sentence == "Hi."
    assert asbplayer.parse_mining_payload("Hi.\tOi.\n")[0].translation == "Oi."
    with pytest.raises(MiningPayloadError, match="unknown payload format"):
        asbplayer.parse_mining_payload("Hi.", fmt="yaml")


def test_export_json_and_tsv_roundtrip() -> None:
    original = asbplayer.MiningSentence(
        sentence="I'd push back.", translation="Eu recusaria.", tags=("mining",)
    )
    from_json = asbplayer.parse_mining_json(asbplayer.export_json([original]))
    from_tsv = asbplayer.parse_mining_tsv(asbplayer.export_tsv([original]))
    assert from_json[0].sentence == original.sentence
    assert from_json[0].tags == ("mining",)
    assert from_tsv[0].sentence == original.sentence


def test_asbplayer_field_templates_render_the_sentence() -> None:
    sentence = asbplayer.MiningSentence(
        sentence="I'd push back.",
        translation="Eu recusaria.",
        word="push back",
        source="YouTube",
    )
    fields = asbplayer.to_anki_fields(
        sentence, {"Sentence": "{sentence}", "Word": "{word}", "Missing": "{unknown}"}
    )
    assert fields["Sentence"] == "I'd push back."
    assert fields["Word"] == "push back"
    assert fields["Missing"] == ""


def test_note_from_sentence_builds_the_add_note_payload() -> None:
    sentence = asbplayer.MiningSentence(
        sentence="I'd push back.",
        translation="Eu recusaria.",
        tags=("mining",),
    )
    note = asbplayer.note_from_sentence(
        sentence,
        deck="English::Mining",
        model_name="Basic",
        field_map={"Sentence": "{sentence}", "Translation": "{translation}"},
        tags=("asbplayer",),
    )
    assert note["deckName"] == "English::Mining"
    assert note["modelName"] == "Basic"
    assert note["fields"] == {"Sentence": "I'd push back.", "Translation": "Eu recusaria."}
    assert note["tags"] == ["mining", "asbplayer"]


# --------------------------------------------------------------------------- #
# Export (idempotent, active-only, audio via storeMediaFile)
# --------------------------------------------------------------------------- #
async def test_export_pending_mirrors_cards_and_persists_the_note_ids(
    session: AsyncSession,
    client: AnkiConnectClient,
    anki: FakeAnki,
    config: AnkiConfig,
    audio_store: MemoryTTSStore,
) -> None:
    first = await make_card(session)
    second = await make_card(session, target_sentence="Let's align the timeline.")
    await put_audio(audio_store, first)
    await put_audio(audio_store, second)

    report = await service.export_pending(session, client, config, USER)

    assert report.exported == 2
    assert report.failed == ()
    assert {item.card_id for item in report.items} == {first.id, second.id}
    assert all(item.audio for item in report.items)
    assert first.anki_note_id is not None
    assert second.anki_note_id is not None
    assert anki.count("storeMediaFile") == 2
    assert anki.count("addNote") == 2
    payload = next(
        call["params"]["note"]
        for call in anki.payloads("addNote")
        if call["params"]["note"]["fields"][notes.FIELD_CARD_ID] == str(first.id)
    )
    assert payload["deckName"] == config.deck
    assert payload["modelName"] == config.note_type
    assert payload["fields"][notes.FIELD_AUDIO] == (
        f"[sound:ep_spoken_{first.id.hex}.mp3]"
    )
    assert report.pending_remaining == 0


async def test_export_is_idempotent_on_the_note_id(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    card = await make_card(session)
    first = await service.export_pending(session, client, config, USER)
    note_id = first.items[0].note_id

    second = await service.export_pending(session, client, config, USER)
    single = await service.export_card(session, client, config, USER, card.id)

    assert second.exported == 0
    assert single.note_id == note_id
    assert single.created is False
    assert anki.count("addNote") == 1


async def test_export_only_mirrors_active_cards(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    for status in ("proposed", "suspended", "archived"):
        await make_card(session, status=status)
    active = await make_card(session)

    report = await service.export_pending(session, client, config, USER)

    assert report.exported == 1
    assert report.items[0].card_id == active.id
    assert anki.count("addNote") == 1


async def test_export_recreates_a_note_deleted_in_anki(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    card = await make_card(session, note_id=500)
    anki.enqueue("addNote", 501)

    item = await service.export_card(session, client, config, USER, card.id)

    assert item.note_id == 501
    assert card.anki_note_id == 501
    assert anki.count("notesInfo") == 1
    assert anki.count("addNote") == 1


async def test_export_adopts_the_duplicate_ankiconnect_refused(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    card = await make_card(session)
    anki.enqueue("addNote", None)
    anki.finds[f'tag:"{notes.card_tag(card.id)}"'] = [777]

    item = await service.export_card(session, client, config, USER, card.id)

    assert item.note_id == 777
    assert item.created is False
    assert card.anki_note_id == 777
    assert anki.count("findNotes") == 1


async def test_export_without_audio_still_creates_the_note(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    card = await make_card(session)

    item = await service.export_card(session, client, config, USER, card.id)

    assert item.audio is False
    assert anki.count("storeMediaFile") == 0
    fields = anki.last("addNote")["params"]["note"]["fields"]
    assert fields[notes.FIELD_AUDIO] == ""


async def test_export_creates_the_missing_deck_and_note_type(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    anki.decks = []
    anki.models = []
    await make_card(session)

    await service.export_pending(session, client, config, USER)

    assert anki.count("createDeck") == 1
    assert anki.count("createModel") == 1
    assert config.deck in anki.decks
    assert config.note_type in anki.models


async def test_export_skips_the_setup_when_everything_exists(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    await make_card(session)

    await service.export_pending(session, client, config, USER)

    assert anki.count("createDeck") == 0
    assert anki.count("createModel") == 0


async def test_export_rejects_an_inactive_single_card(
    session: AsyncSession, client: AnkiConnectClient, config: AnkiConfig
) -> None:
    card = await make_card(session, status="proposed")
    with pytest.raises(AnkiCardNotExportableError, match="only an active card"):
        await service.export_card(session, client, config, USER, card.id)


async def test_export_rejects_another_learners_card(
    session: AsyncSession, client: AnkiConnectClient, config: AnkiConfig
) -> None:
    card = await make_card(session, user_id=OTHER_USER)
    with pytest.raises(AnkiCardNotFoundError):
        await service.export_card(session, client, config, USER, card.id)


async def test_export_keeps_going_after_one_action_failure(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    first = await make_card(session)
    second = await make_card(session, target_sentence="Let's align the timeline.")
    anki.action_errors["addNote"] = "model was not found"

    report = await service.export_pending(session, client, config, USER)

    assert report.exported == 0
    assert len(report.failed) == 2
    assert first.anki_note_id is None
    assert second.anki_note_id is None
    assert "model was not found" in report.failed[0].error


async def test_a_connection_failure_aborts_the_batch(
    session: AsyncSession, config: AnkiConfig
) -> None:
    class DownAnki(FakeAnki):
        def handler(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")

    fake = DownAnki()
    with respx.mock(assert_all_called=False) as mock:
        mock.post(BASE_URL).mock(side_effect=fake.handler)
        async with AnkiConnectClient(config) as client:
            with pytest.raises(AnkiConnectionError):
                await service.export_pending(session, client, config, USER)


async def test_disabled_bridge_never_calls_anki(
    session: AsyncSession, anki: FakeAnki, config: AnkiConfig
) -> None:
    disabled = config.with_overrides(enabled=False)
    async with AnkiConnectClient(disabled) as client:
        with pytest.raises(AnkiDisabledError):
            await service.export_pending(session, client, disabled, USER)
        with pytest.raises(AnkiDisabledError):
            await service.import_mining(session, client, disabled, USER)
        with pytest.raises(AnkiDisabledError):
            await service.import_reviews(session, client, disabled, USER)
    assert anki.calls == []


# --------------------------------------------------------------------------- #
# Mining import (asbplayer decks + portable payload)
# --------------------------------------------------------------------------- #
async def test_import_mining_creates_proposed_cards(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    anki.finds[notes.deck_query(config.mining_deck)] = [5]
    anki.add_note(
        {
            "Sentence": "I'd <b>push back</b> on that deadline.",
            "Translation": "Eu recusaria aquele prazo.",
            "Word": "push back",
        },
        tags=("asbplayer", "work"),
        note_id=5,
    )

    report = await service.import_mining(session, client, config, USER, words=False)

    assert report.cards_created == 1
    assert report.cards_skipped == 0
    card = (await session.execute(select(SpokenCard))).scalar_one()
    assert card.source == "mining"
    assert card.status == "proposed"
    assert card.target_sentence == "I'd push back on that deadline."
    assert card.prompt_cue == "Mineração: como se diz “Eu recusaria aquele prazo.” em inglês?"
    assert card.anki_note_id == 5
    assert "mining" in card.tags
    assert float(card.desired_retention) == pytest.approx(0.90)


async def test_import_mining_is_idempotent(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    anki.finds[notes.deck_query(config.mining_deck)] = [5]
    anki.add_note({"Sentence": "I'd push back."}, note_id=5)
    first = await service.import_mining(session, client, config, USER, words=False)
    second = await service.import_mining(session, client, config, USER, words=False)

    assert first.cards_created == 1
    assert second.cards_created == 0
    assert second.cards_skipped == 1
    rows = (await session.execute(select(SpokenCard))).scalars().all()
    assert len(rows) == 1


async def test_import_mining_dedupes_by_normalised_sentence(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    existing = await make_card(
        session, source="mining", target_sentence="I'd   push back.", status="proposed"
    )
    anki.finds[notes.deck_query(config.mining_deck)] = [5]
    anki.add_note({"Sentence": "i'd push back."}, note_id=5)

    report = await service.import_mining(session, client, config, USER, words=False)

    assert report.cards_created == 0
    assert report.cards_skipped == 1
    rows = (await session.execute(select(SpokenCard))).scalars().all()
    assert {row.id for row in rows} == {existing.id}


async def test_import_mining_skips_mirror_notes_and_empty_sentences(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    anki.finds[notes.deck_query(config.mining_deck)] = [5, 6]
    anki.add_note(
        {"Sentence": "I'd push back."},
        tags=(notes.MIRROR_TAG,),
        note_id=5,
    )
    anki.add_note({"Translation": "sem frase"}, note_id=6)

    report = await service.import_mining(session, client, config, USER, words=False)

    assert report.cards_created == 0
    assert report.cards_skipped == 2


async def test_import_mining_adds_word_notes_to_the_bank(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    anki.finds[notes.deck_query(config.vocab_deck)] = [10, 11, 12]
    anki.add_note({"Word": "deadline", "Translation": "prazo"}, note_id=10)
    anki.add_note({"Word": "Deadline,"}, note_id=11)  # same term_norm: deduplicated
    anki.add_note({"Translation": "sem palavra"}, note_id=12)

    report = await service.import_mining(session, client, config, USER, sentences=False)

    assert report.words_created == 1
    assert report.words_skipped == 2
    word = (await session.execute(select(Word))).scalar_one()
    assert word.term == "deadline"
    assert word.source == "mining"
    assert word.source_ref == "anki:10"


async def test_import_mining_reads_both_configured_decks(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    anki.finds[notes.deck_query(config.mining_deck)] = [5]
    anki.finds[notes.deck_query(config.vocab_deck)] = [10]
    anki.add_note({"Sentence": "I'd push back."}, note_id=5)
    anki.add_note({"Word": "deadline"}, note_id=10)

    report = await service.import_mining(session, client, config, USER)

    assert report.cards_created == 1
    assert report.words_created == 1
    assert report.notes_scanned == 2


async def test_import_payload_creates_cards_and_words(
    session: AsyncSession, config: AnkiConfig
) -> None:
    payload = json.dumps(
        [
            {
                "sentence": "I'd push back on that deadline.",
                "translation": "Eu recusaria aquele prazo.",
                "word": "push back",
            },
            {"sentence": "Let's align the timeline."},
        ]
    )

    report = await service.import_payload(session, config, USER, payload)

    assert report.cards_created == 2
    assert report.words_created == 1
    rows = (await session.execute(select(SpokenCard))).scalars().all()
    assert {row.status for row in rows} == {"proposed"}
    assert {row.source for row in rows} == {"mining"}


async def test_import_payload_is_idempotent_and_accepts_tsv(
    session: AsyncSession, config: AnkiConfig
) -> None:
    tsv = "sentence\ttranslation\nI'd push back.\tEu recusaria.\n"
    first = await service.import_payload(session, config, USER, tsv)
    second = await service.import_payload(session, config, USER, tsv)

    assert first.cards_created == 1
    assert second.cards_created == 0
    assert second.cards_skipped == 1


async def test_import_payload_with_a_bad_format_is_a_typed_error(
    session: AsyncSession, config: AnkiConfig
) -> None:
    with pytest.raises(MiningPayloadError):
        await service.import_payload(session, config, USER, "{broken json")


async def test_publish_mining_emits_word_and_card_events(
    session: AsyncSession,
    client: AnkiConnectClient,
    anki: FakeAnki,
    config: AnkiConfig,
    bus: EventBus,
) -> None:
    word_events = bus.subscribe("word.created")
    card_events = bus.subscribe("card.created")
    anki.finds[notes.deck_query(config.vocab_deck)] = [10]
    anki.add_note({"Word": "deadline"}, note_id=10)

    report = await service.import_mining(session, client, config, USER, sentences=False)
    await session.commit()
    await service.publish_mining(report)

    assert word_events.qsize() == 1
    assert report.created_words[0].id == uuid.UUID(
        word_events.get_nowait().payload["word_id"]
    )
    assert card_events.empty()


# --------------------------------------------------------------------------- #
# Review import (getReviewsOfCards → anki_mobile logs, ADR-005)
# --------------------------------------------------------------------------- #
def review_payload(
    instant: datetime, *, ease: int = 3, review_type: int = 1, ivl: int = 2
) -> dict[str, Any]:
    return {
        "id": epoch_ms(instant),
        "usn": 1,
        "ease": ease,
        "ivl": ivl,
        "lastIvl": 1,
        "factor": 2500,
        "time": 1200,
        "type": review_type,
    }


async def test_import_reviews_appends_anki_mobile_logs(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    card = await make_card(session)
    card_id = card.id
    note_id = anki.add_note({"Sentence": TARGET})
    card.anki_note_id = note_id
    anki_card_id = anki.notes[note_id]["cards"][0]
    instant = NOW + timedelta(hours=1)
    anki.add_review(anki_card_id, review_payload(instant))

    report = await service.import_reviews(session, client, config, USER)

    assert report.logs_imported == 1
    assert report.cards_scanned == 1
    log = (await review_rows(session))[0]
    assert log.card_id == card.id
    assert log.mode == "anki_mobile"
    assert log.rating == 3
    assert as_utc(log.review_datetime_utc) == instant
    assert log.is_override is False
    assert log.semantic_json is not None
    assert log.semantic_json["source"] == "anki"
    assert log.semantic_json["anki_review_id"] == epoch_ms(instant)
    assert log.semantic_json["anki_card_id"] == anki_card_id
    refreshed = await session.get(SpokenCard, card_id)
    assert refreshed is not None
    assert refreshed.due_at is not None
    assert as_utc(refreshed.due_at) > instant


async def test_import_reviews_is_idempotent(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    card = await make_card(session)
    note_id = anki.add_note({"Sentence": TARGET})
    card.anki_note_id = note_id
    anki.add_review(anki.notes[note_id]["cards"][0], review_payload(NOW + timedelta(hours=1)))

    first = await service.import_reviews(session, client, config, USER)
    second = await service.import_reviews(session, client, config, USER)

    assert first.logs_imported == 1
    assert second.logs_imported == 0
    assert second.skipped_old == 1
    assert len(await review_rows(session)) == 1


async def test_a_review_older_than_the_last_log_is_not_replayed(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    card = await make_card(session)
    session.add(
        SpokenReviewLog(
            card_id=card.id,
            user_id=USER,
            rating=3,
            mode="active_drill",
            review_datetime_utc=NOW,
        )
    )
    note_id = anki.add_note({"Sentence": TARGET})
    card.anki_note_id = note_id
    anki.add_review(
        anki.notes[note_id]["cards"][0], review_payload(NOW - timedelta(hours=2), ease=1)
    )

    report = await service.import_reviews(session, client, config, USER)

    assert report.logs_imported == 0
    assert report.skipped_old == 1
    rows = await review_rows(session)
    assert [row.mode for row in rows] == ["active_drill"]


async def test_reviews_are_replayed_in_chronological_order(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    card = await make_card(session)
    note_id = anki.add_note({"Sentence": TARGET})
    card.anki_note_id = note_id
    anki_card_id = anki.notes[note_id]["cards"][0]
    later = NOW + timedelta(hours=3)
    earlier = NOW + timedelta(hours=1)
    anki.add_review(anki_card_id, review_payload(later, ease=4, ivl=10))
    anki.add_review(anki_card_id, review_payload(earlier, ease=3))

    report = await service.import_reviews(session, client, config, USER)

    assert report.logs_imported == 2
    rows = await review_rows(session)
    instants = [as_utc(row.review_datetime_utc) for row in rows]
    assert instants == [earlier, later]
    assert [row.rating for row in rows] == [3, 4]


async def test_cram_and_manual_reviews_are_skipped(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    card = await make_card(session)
    note_id = anki.add_note({"Sentence": TARGET})
    card.anki_note_id = note_id
    anki_card_id = anki.notes[note_id]["cards"][0]
    anki.add_review(anki_card_id, review_payload(NOW + timedelta(hours=1), review_type=3))
    anki.add_review(
        anki_card_id, review_payload(NOW + timedelta(hours=2), ease=5, review_type=1)
    )

    report = await service.import_reviews(session, client, config, USER)

    assert report.logs_imported == 0
    assert report.skipped_unsupported == 2
    assert await review_rows(session) == []


async def test_a_frozen_card_keeps_its_schedule(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    card = await make_card(session, status="suspended")
    note_id = anki.add_note({"Sentence": TARGET})
    card.anki_note_id = note_id
    anki.add_review(anki.notes[note_id]["cards"][0], review_payload(NOW + timedelta(hours=1)))

    report = await service.import_reviews(session, client, config, USER)

    assert report.logs_imported == 0
    assert report.skipped_frozen == 1
    assert await review_rows(session) == []


async def test_mined_cards_do_not_replay_their_anki_schedule(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    mined = await make_card(
        session, source="mining", status="proposed", target_sentence="I'd push back."
    )
    note_id = anki.add_note({"Sentence": "I'd push back."})
    mined.anki_note_id = note_id
    anki.add_review(anki.notes[note_id]["cards"][0], review_payload(NOW + timedelta(hours=1)))

    report = await service.import_reviews(session, client, config, USER)

    assert report.logs_imported == 0
    assert report.cards_scanned == 0


async def test_review_import_can_be_disabled(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    disabled = config.with_overrides(import_reviews=False)
    card = await make_card(session)
    card.anki_note_id = 1234

    report = await service.import_reviews(session, client, disabled, USER)

    assert report.logs_imported == 0
    assert anki.calls == []


async def test_publish_reviews_emits_one_event_per_log(
    session: AsyncSession,
    client: AnkiConnectClient,
    anki: FakeAnki,
    config: AnkiConfig,
    bus: EventBus,
) -> None:
    queue = bus.subscribe("review.logged")
    card = await make_card(session)
    note_id = anki.add_note({"Sentence": TARGET})
    card.anki_note_id = note_id
    anki.add_review(anki.notes[note_id]["cards"][0], review_payload(NOW + timedelta(hours=1)))

    report = await service.import_reviews(session, client, config, USER)
    await session.commit()
    await service.publish_reviews(report)

    assert queue.qsize() == 1
    envelope = queue.get_nowait()
    assert envelope.payload["mode"] == "anki_mobile"
    assert envelope.payload["card_id"] == str(card.id)


# --------------------------------------------------------------------------- #
# Status and sync
# --------------------------------------------------------------------------- #
async def test_status_reports_the_mirror_state(
    session: AsyncSession, client: AnkiConnectClient, config: AnkiConfig
) -> None:
    await make_card(session, status="active")
    await make_card(session, status="active", note_id=900)

    report = await service.status(session, client, config, USER)

    assert report.enabled is True
    assert report.reachable is True
    assert report.api_version == 6
    assert report.deck_ready is True
    assert report.model_ready is True
    assert report.pending_export == 1
    assert report.exported == 1
    assert report.error is None


async def test_status_reports_an_unreachable_anki(
    session: AsyncSession, config: AnkiConfig
) -> None:
    class DownAnki(FakeAnki):
        def handler(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")

    fake = DownAnki()
    with respx.mock(assert_all_called=False) as mock:
        mock.post(BASE_URL).mock(side_effect=fake.handler)
        async with AnkiConnectClient(config) as client:
            report = await service.status(session, client, config, USER)
    assert report.reachable is False
    assert report.api_version is None
    assert report.error is not None
    assert "not reachable" in report.error


async def test_status_warns_about_an_outdated_addon(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    anki.version = 5
    report = await service.status(session, client, config, USER)
    assert report.reachable is True
    assert report.api_version == 5
    assert report.error is not None and "older than v6" in report.error


async def test_status_reports_a_disabled_bridge_without_calling_anki(
    session: AsyncSession, anki: FakeAnki, config: AnkiConfig
) -> None:
    disabled = config.with_overrides(enabled=False)
    async with AnkiConnectClient(disabled) as client:
        report = await service.status(session, client, disabled, USER)
    assert report.enabled is False
    assert report.reachable is False
    assert report.error is not None and "disabled" in report.error
    assert anki.calls == []


async def test_sync_runs_the_three_legs_in_one_transaction(
    session: AsyncSession, client: AnkiConnectClient, anki: FakeAnki, config: AnkiConfig
) -> None:
    pending = await make_card(session)
    mirrored = await make_card(session, target_sentence="Let's align the timeline.")
    anki.finds[notes.deck_query(config.mining_deck)] = [5]
    anki.add_note({"Sentence": "I'd push back."}, note_id=5)
    note_id = anki.add_note({"Sentence": "Let's align the timeline."})
    mirrored.anki_note_id = note_id
    anki.add_review(anki.notes[note_id]["cards"][0], review_payload(NOW + timedelta(hours=1)))

    report = await service.sync(session, client, config, USER)

    assert report.export.exported == 1
    assert report.export.items[0].card_id == pending.id
    assert report.mining.cards_created == 1
    assert report.reviews.logs_imported == 1
    assert len(await review_rows(session)) == 1
    assert pending.anki_note_id is not None


# --------------------------------------------------------------------------- #
# HTTP routes
# --------------------------------------------------------------------------- #
async def test_routes_require_authentication() -> None:
    application = build_app(override=False)
    async with http_client(application) as http:
        missing = await http.get("/api/ext/anki/status")
        invalid = await http.get(
            "/api/ext/anki/status", headers={"Authorization": "Bearer token"}
        )
    assert missing.status_code == 401
    assert invalid.status_code == 401  # real JWT validation (T3.3/issue #16)


async def test_http_status_roundtrip(
    session: AsyncSession,
    client: AnkiConnectClient,
    monkeypatch: pytest.MonkeyPatch,
    patched_scope: None,
) -> None:
    await make_card(session)
    application = build_app()
    async with http_client(application) as http:
        response = await http.get("/api/ext/anki/status")
    assert response.status_code == 200
    payload = response.json()
    assert payload["reachable"] is True
    assert payload["pending_export"] == 1
    assert payload["deck"] == "English::Spoken"


async def test_http_export_roundtrip(
    session: AsyncSession,
    client: AnkiConnectClient,
    monkeypatch: pytest.MonkeyPatch,
    patched_scope: None,
    settings_env: None,
) -> None:
    card = await make_card(session)
    application = build_app()
    async with http_client(application) as http:
        response = await http.post("/api/ext/anki/export", json={"limit": 10})
    assert response.status_code == 200
    payload = response.json()
    assert payload["exported"] == 1
    assert payload["items"][0]["card_id"] == str(card.id)
    assert payload["items"][0]["note_id"] > 0
    assert payload["pending_remaining"] == 0


async def test_http_export_one_and_sync(
    session: AsyncSession,
    client: AnkiConnectClient,
    monkeypatch: pytest.MonkeyPatch,
    patched_scope: None,
    settings_env: None,
) -> None:
    card = await make_card(session)
    application = build_app()
    async with http_client(application) as http:
        one = await http.post(f"/api/ext/anki/export/{card.id}")
        sync = await http.post("/api/ext/anki/sync", json={"reviews": False})
    assert one.status_code == 200
    assert one.json()["created"] is True
    assert sync.status_code == 200
    assert sync.json()["export"]["exported"] == 0
    assert sync.json()["mining"]["cards_created"] == 0


async def test_http_import_mining_payload(
    session: AsyncSession,
    client: AnkiConnectClient,
    monkeypatch: pytest.MonkeyPatch,
    patched_scope: None,
    settings_env: None,
) -> None:
    application = build_app()
    payload = json.dumps([{"sentence": "I'd push back.", "word": "push back"}])
    async with http_client(application) as http:
        response = await http.post(
            "/api/ext/anki/import/mining", json={"payload": payload, "format": "json"}
        )
        bad = await http.post(
            "/api/ext/anki/import/mining", json={"payload": "{broken", "format": "json"}
        )
    assert response.status_code == 200
    assert response.json()["cards_created"] == 1
    assert bad.status_code == 422


async def test_http_error_mapping(
    session: AsyncSession,
    client: AnkiConnectClient,
    monkeypatch: pytest.MonkeyPatch,
    patched_scope: None,
    settings_env: None,
) -> None:
    proposed = await make_card(session, status="proposed")
    proposed_id = proposed.id
    await session.commit()  # the 404 request rolls back; the row must survive it
    application = build_app()
    async with http_client(application) as http:
        not_found = await http.post(
            "/api/ext/anki/export/00000000-0000-0000-0000-000000000000"
        )
        conflict = await http.post(f"/api/ext/anki/export/{proposed_id}")
    assert not_found.status_code == 404
    assert conflict.status_code == 409, conflict.text


async def test_http_disabled_bridge_is_503(
    session: AsyncSession,
    client: AnkiConnectClient,
    monkeypatch: pytest.MonkeyPatch,
    patched_scope: None,
) -> None:
    monkeypatch.setenv("EP_ANKI_ENABLED", "false")
    get_settings.cache_clear()
    application = build_app()
    async with http_client(application) as http:
        status_response = await http.get("/api/ext/anki/status")
        export = await http.post("/api/ext/anki/export", json={})
    assert status_response.status_code == 200
    assert status_response.json()["enabled"] is False
    assert export.status_code == 503
    assert "disabled" in export.json()["detail"]


async def test_http_invalid_configuration_is_500(
    session: AsyncSession,
    client: AnkiConnectClient,
    monkeypatch: pytest.MonkeyPatch,
    patched_scope: None,
) -> None:
    monkeypatch.setenv("EP_ANKI_ENABLED", "true")
    monkeypatch.setenv("EP_ANKI_BASE_URL", "not-a-url")
    get_settings.cache_clear()
    application = build_app()
    async with http_client(application) as http:
        response = await http.get("/api/ext/anki/status")
    assert response.status_code == 500
    assert "EP_ANKI_BASE_URL" in response.json()["detail"]


# --------------------------------------------------------------------------- #
# card.created worker (the ``anki_export`` consumer of §3.7)
# --------------------------------------------------------------------------- #
async def test_worker_skips_when_the_bridge_is_disabled(
    session: AsyncSession, anki: FakeAnki, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EP_ANKI_ENABLED", "false")
    get_settings.cache_clear()
    card = await make_card(session)

    envelope = Envelope(id="1-0", event="card.created", key=str(card.id), payload={})
    await worker.handle(envelope)
    assert anki.calls == []


async def test_worker_mirrors_an_active_card(
    session: AsyncSession,
    client: AnkiConnectClient,
    anki: FakeAnki,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    card = await make_card(session)

    @asynccontextmanager
    async def scope() -> AsyncIterator[AsyncSession]:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    monkeypatch.setattr(worker, "session_scope", scope)
    envelope = Envelope(
        id="1-0", event="card.created", key=str(card.id), payload={"card_id": str(card.id)}
    )
    await worker.handle(envelope)

    assert anki.count("addNote") == 1
    assert card.anki_note_id is not None


async def test_worker_waits_for_the_t44_decision(
    session: AsyncSession,
    client: AnkiConnectClient,
    anki: FakeAnki,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    card = await make_card(session, status="proposed")

    @asynccontextmanager
    async def scope() -> AsyncIterator[AsyncSession]:
        yield session

    monkeypatch.setattr(worker, "session_scope", scope)
    envelope = Envelope(id="1-0", event="card.created", key=str(card.id), payload={})
    await worker.handle(envelope)
    assert anki.calls == []


async def test_worker_never_crashes_the_bus_on_an_anki_error(
    session: AsyncSession,
    client: AnkiConnectClient,
    anki: FakeAnki,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    card = await make_card(session)
    anki.action_errors["addNote"] = "deck was not found"

    @asynccontextmanager
    async def scope() -> AsyncIterator[AsyncSession]:
        yield session

    monkeypatch.setattr(worker, "session_scope", scope)
    envelope = Envelope(id="1-0", event="card.created", key=str(card.id), payload={})
    await worker.handle(envelope)  # no exception: the card stays pending
    assert card.anki_note_id is None


async def test_worker_honours_the_export_on_create_flag(
    session: AsyncSession,
    client: AnkiConnectClient,
    anki: FakeAnki,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    card = await make_card(session)
    monkeypatch.setenv("EP_ANKI_EXPORT_ON_CREATE", "false")
    get_settings.cache_clear()
    envelope = Envelope(id="1-0", event="card.created", key=str(card.id), payload={})
    await worker.handle(envelope)
    assert anki.calls == []


# --------------------------------------------------------------------------- #
# The router is part of PUBLIC_MODULES (§6.3 seam) and the wire contract
# --------------------------------------------------------------------------- #
def test_anki_router_is_registered_in_public_modules() -> None:
    from app.ext.api import PUBLIC_MODULES

    assert "anki" in PUBLIC_MODULES
    application = build_app()
    paths = set(application.openapi()["paths"])
    assert "/api/ext/anki/status" in paths
    assert "/api/ext/anki/export" in paths
    assert "/api/ext/anki/import/reviews" in paths
    assert "/api/ext/anki/sync" in paths
