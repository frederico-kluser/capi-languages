"""T4.4 — session report and the card decision (ROADMAP §4.1, §3.7, §7 T4.4).

The HTTP layer of ``app/ext/api/reviews.py`` is covered at the service level plus a
thin HTTP round trip: every rule of the card state machine (accept → ``active``,
edit without scheduling, discard → ``archived``, terminal ``archived``, idempotent
repeats, 404 for someone else's card, 422 for an invalid field) is asserted on
:func:`app.ext.api.reviews.apply_card_patch`, and the report is asserted on
:func:`app.ext.api.reviews.load_session_report`.

The bucket is the in-memory T3.4 store, so no test reaches MinIO and the signed URL
of a cited turn is deterministic (``memory://…``).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.api import PUBLIC_PREFIX, build_router
from app.ext.api import reviews as reviews_api
from app.ext.api.deps import CurrentUser, current_user
from app.ext.core.clock import frozen_time
from app.ext.db.models import Activity, SessionInsight, SpokenCard, Utterance, VoiceSession
from app.ext.srs import service as srs_service
from app.ext.srs.queue import QueueKind, due_cards
from app.ext.tts.cache import MemoryTTSStore

USER = 7
OTHER_USER = 8
NOW = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
SESSION_ID = uuid.UUID("8f14e45f-ceea-467f-a1c1-2b3d4e5f6a70")
UTT_A = uuid.UUID("aaaaaaaa-0000-4000-8000-00000000000a")
UTT_B = uuid.UUID("bbbbbbbb-0000-4000-8000-00000000000b")

DOCUMENT: dict[str, Any] = {
    "session_id": str(SESSION_ID),
    "summary_pt": "Você defendeu o escopo; a recusa ao prazo ficou evasiva.",
    "strengths": [{"text": "Você manteve o escopo.", "evidence": [str(UTT_A)]}],
    "error_patterns": [
        {
            "taxonomy": "pro_drop_syntax",
            "pattern_key": "missing_dummy_it",
            "evidence": [
                {"utterance_id": str(UTT_B), "quote": "is very important to align the scope"}
            ],
            "correction": "It's very important to align the scope.",
            "explanation_pt": "O inglês exige o expletivo it.",
            "severity": 2,
            "is_recurring": True,
            "matched_error_node_id": None,
        }
    ],
    "collocations_missed": [
        {
            "user_said": "make a fast decision",
            "better": {"casual": "make a quick call", "native": "make a quick decision", "formal": "reach a decision promptly"},
            "evidence": [str(UTT_A)],
        }
    ],
    "pragmatic_note": {
        "situation": "O cliente pediu a entrega na sexta.",
        "issue": "A recusa soou evasiva.",
        "suggestion": "Ofereça uma data concreta.",
        "evidence": [str(UTT_B)],
    },
    "pronunciation_findings": [],
    "fluency_metrics": {
        "wpm": 104.5,
        "fillers_per_100w": 3.2,
        "mean_length_run": 7.5,
        "long_pauses": 4,
    },
    "cards": [],
    "activities": [],
    "suggested_words": [
        {"term": "deadline", "reason_pt": "Você disse prazo em português.", "evidence": [str(UTT_A)]}
    ],
    "next_session_focus": ["missing_dummy_it"],
}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
@pytest.fixture
def audio_store() -> Iterator[MemoryTTSStore]:
    """Deterministic T3.4 store: no MinIO, no network, no expiry drift."""
    store = MemoryTTSStore(bucket="ep-test")
    reviews_api.set_audio_store(store)
    yield store
    reviews_api.set_audio_store(None)


async def make_session_row(
    session: AsyncSession, *, user_id: int = USER, session_id: uuid.UUID = SESSION_ID
) -> VoiceSession:
    row = VoiceSession(id=session_id, user_id=user_id, kind="conversation", engine="cascade")
    session.add(row)
    await session.flush()
    return row


async def make_utterance(
    session: AsyncSession,
    utterance_id: uuid.UUID,
    *,
    turn_index: int,
    verbatim: str,
    audio_s3_uri: str | None,
    user_id: int = USER,
) -> Utterance:
    row = Utterance(
        id=utterance_id,
        session_id=SESSION_ID,
        user_id=user_id,
        turn_index=turn_index,
        speaker="learner",
        transcript_verbatim=verbatim,
        audio_s3_uri=audio_s3_uri,
        duration_ms=2400,
    )
    session.add(row)
    await session.flush()
    return row


async def make_card(
    session: AsyncSession,
    *,
    status: str = "proposed",
    user_id: int = USER,
    due_at: datetime | None = None,
    target_ipa: str | None = "aɪ kænt kəˈmɪt",
    reference_audio_url: str | None = None,
) -> SpokenCard:
    row = SpokenCard(
        user_id=user_id,
        source="insight",
        source_session_id=SESSION_ID,
        prompt_cue="Recuse o prazo da sexta sem prometer o impossível.",
        target_sentence="I can't commit to Friday, but I can deliver by Wednesday.",
        register_casual="Friday's too tight — Wednesday works.",
        register_native="I can't commit to Friday, but Wednesday is realistic.",
        register_formal="We cannot commit to Friday; Wednesday is achievable.",
        target_ipa=target_ipa,
        pb_trap_tip='É "commit to" e não "commit with".',
        tags=["negociação", "prazo"],
        status=status,
        due_at=due_at,
        reference_audio_url=reference_audio_url,
    )
    session.add(row)
    await session.flush()
    return row


async def make_insight(
    session: AsyncSession,
    document: dict[str, Any],
    *,
    version: int = 1,
    model: str = "anthropic/claude-sonnet-4.5",
) -> SessionInsight:
    row = SessionInsight(
        session_id=SESSION_ID, version=version, model=model, insights_json=document
    )
    session.add(row)
    await session.flush()
    return row


async def make_activity(session: AsyncSession, *, status: str = "pending") -> Activity:
    row = Activity(
        user_id=USER,
        type="self_repair_drill",
        strand="study",
        title="Autorreparo do expletivo it",
        why_pt="O erro apareceu duas vezes na sessão.",
        source_session_id=SESSION_ID,
        estimated_minutes=5,
        status=status,
    )
    session.add(row)
    await session.flush()
    return row


# --------------------------------------------------------------------------- #
# The card state machine
# --------------------------------------------------------------------------- #
async def test_accept_moves_a_proposed_card_into_the_review_queue(
    session: AsyncSession, audio_store: MemoryTTSStore
) -> None:
    await make_session_row(session)
    card = await make_card(session)

    # While it is only proposed the card is not *due*: acceptance is the gate that
    # schedules it (T4.4 acceptance: nothing enters FSRS before the decision).
    assert await due_cards(session, USER, now=NOW) == []

    with frozen_time(NOW):
        result = await reviews_api.apply_card_patch(
            session, card.id, user_id=USER, changes={"status": "active"}
        )

    assert result.status == "active"
    assert result.updated is True
    assert result.due_at == NOW
    assert result.prompt_cue.startswith("Recuse o prazo")
    assert [row.id for row in await due_cards(session, USER, now=NOW)] == [card.id]
    queue = await srs_service.get_due(session, USER, now=NOW)
    assert [(item.card.id, item.kind) for item in queue] == [(card.id, QueueKind.REVIEW)]


async def test_discard_archives_the_card_and_never_schedules_it(
    session: AsyncSession, audio_store: MemoryTTSStore
) -> None:
    card = await make_card(session)

    result = await reviews_api.apply_card_patch(
        session, card.id, user_id=USER, changes={"status": "archived"}
    )

    assert result.status == "archived"
    assert result.due_at is None
    assert await srs_service.get_due(session, USER, now=NOW) == []


async def test_accepting_twice_is_an_idempotent_no_op(
    session: AsyncSession, audio_store: MemoryTTSStore
) -> None:
    card = await make_card(session)

    first = await reviews_api.apply_card_patch(
        session, card.id, user_id=USER, changes={"status": "active"}
    )
    second = await reviews_api.apply_card_patch(
        session, card.id, user_id=USER, changes={"status": "active"}
    )

    assert first.updated is True
    assert second.status == "active"
    assert second.updated is False
    assert second.due_at == first.due_at


async def test_archived_is_terminal(
    session: AsyncSession, audio_store: MemoryTTSStore
) -> None:
    card = await make_card(session, status="archived")

    with pytest.raises(reviews_api.InvalidCardTransition) as error:
        await reviews_api.apply_card_patch(
            session, card.id, user_id=USER, changes={"status": "active"}
        )

    assert "allowed: []" in str(error.value)


async def test_proposed_cannot_be_suspended(
    session: AsyncSession, audio_store: MemoryTTSStore
) -> None:
    card = await make_card(session)

    with pytest.raises(reviews_api.InvalidCardTransition) as error:
        await reviews_api.apply_card_patch(
            session, card.id, user_id=USER, changes={"status": "suspended"}
        )

    assert "cannot move a proposed" in str(error.value)


async def test_suspended_can_come_back(
    session: AsyncSession, audio_store: MemoryTTSStore
) -> None:
    card = await make_card(session)

    await reviews_api.apply_card_patch(
        session, card.id, user_id=USER, changes={"status": "active"}
    )
    suspended = await reviews_api.apply_card_patch(
        session, card.id, user_id=USER, changes={"status": "suspended"}
    )
    back = await reviews_api.apply_card_patch(
        session, card.id, user_id=USER, changes={"status": "active"}
    )

    assert suspended.status == "suspended"
    assert back.status == "active"


async def test_editing_a_card_keeps_it_out_of_fsrs(
    session: AsyncSession, audio_store: MemoryTTSStore
) -> None:
    card = await make_card(session)

    result = await reviews_api.apply_card_patch(
        session,
        card.id,
        user_id=USER,
        changes={
            "prompt_cue": "  Recuse o prazo com uma data concreta. ",
            "target_sentence": "Wednesday is the earliest we can do.",
            "registers": {
                "casual": "Wednesday is the earliest.",
                "native": "Wednesday is the earliest we can do.",
                "formal": "Wednesday is the earliest date we can commit to.",
            },
            "target_ipa": "ˈwenzdeɪ ɪz ði ˈɜːliɪst",
            "pb_trap_tip": 'Não diga "Wednesday is possible to do".',
            "tags": ["negociação", "prazo", "negociação"],
        },
    )

    assert result.status == "proposed"
    assert result.updated is True
    assert result.due_at is None
    assert result.prompt_cue == "Recuse o prazo com uma data concreta."
    assert result.target_sentence == "Wednesday is the earliest we can do."
    assert result.registers.casual == "Wednesday is the earliest."
    assert result.registers.native == "Wednesday is the earliest we can do."
    assert result.registers.formal == "Wednesday is the earliest date we can commit to."
    assert result.register_casual == "Wednesday is the earliest."
    assert result.target_ipa == "ˈwenzdeɪ ɪz ði ˈɜːliɪst"
    assert result.pb_trap_tip == 'Não diga "Wednesday is possible to do".'
    assert result.tags == ["negociação", "prazo"]
    assert await due_cards(session, USER, now=NOW) == []


async def test_an_optional_field_can_be_cleared(
    session: AsyncSession, audio_store: MemoryTTSStore
) -> None:
    card = await make_card(session, target_ipa="aɪ kænt kəˈmɪt")

    cleared = await reviews_api.apply_card_patch(
        session, card.id, user_id=USER, changes={"target_ipa": "   "}
    )

    assert cleared.target_ipa is None
    assert cleared.updated is True


async def test_a_patch_that_changes_nothing_reports_updated_false(
    session: AsyncSession, audio_store: MemoryTTSStore
) -> None:
    card = await make_card(session)

    result = await reviews_api.apply_card_patch(
        session, card.id, user_id=USER, changes={"prompt_cue": card.prompt_cue}
    )

    assert result.updated is False
    assert result.status == "proposed"


async def test_unknown_and_foreign_cards_are_not_found(
    session: AsyncSession, audio_store: MemoryTTSStore
) -> None:
    foreign = await make_card(session, user_id=OTHER_USER)

    with pytest.raises(reviews_api.SpokenCardNotFound):
        await reviews_api.apply_card_patch(
            session, uuid.uuid4(), user_id=USER, changes={"status": "active"}
        )
    with pytest.raises(reviews_api.SpokenCardNotFound):
        await reviews_api.apply_card_patch(
            session, foreign.id, user_id=USER, changes={"status": "active"}
        )


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"prompt_cue": ""}, "prompt_cue cannot be empty"),
        ({"prompt_cue": "   "}, "prompt_cue cannot be empty"),
        ({"target_sentence": None}, "target_sentence cannot be null"),
        ({"prompt_cue": 5}, "prompt_cue must be a string"),
        ({"prompt_cue": "x" * 301}, "prompt_cue must be at most 300 characters"),
        ({"target_ipa": "x" * 301}, "target_ipa must be at most 300 characters"),
        ({"pb_trap_tip": "x" * 301}, "pb_trap_tip must be at most 300 characters"),
        ({"registers": {"casual": "x" * 301}}, "registers.casual must be at most 300"),
        ({"registers": "casual"}, "registers must be an object"),
        ({"tags": None}, "tags cannot be null"),
        ({"tags": ["ok"] * 9}, "tags must have at most 8 items"),
        ({"tags": ["x" * 33]}, "tags[] must be at most 32 characters"),
        ({"tags": [""]}, "tags[] cannot be empty"),
        ({"status": "proposed"}, "status must be one of"),
        ({"status": "done"}, "status must be one of"),
        ({"nonsense": 1}, "unknown card fields"),
    ],
)
async def test_invalid_patches_are_rejected(
    session: AsyncSession,
    audio_store: MemoryTTSStore,
    changes: dict[str, Any],
    expected: str,
) -> None:
    card = await make_card(session)

    with pytest.raises(reviews_api.InvalidCardField) as error:
        await reviews_api.apply_card_patch(session, card.id, user_id=USER, changes=changes)

    assert expected in str(error.value)


def test_editable_field_limits_come_from_the_contract() -> None:
    """No limit is copied into code: they are read from §4.1's JSON Schema."""
    limits = reviews_api.card_field_limits()

    assert limits == {
        "prompt_cue": 300,
        "target_sentence": 300,
        "target_ipa": 300,
        "pb_trap_tip": 300,
        "register": 300,
        "tag": 32,
        "tags": 8,
    }


def test_next_card_status_is_the_state_machine_of_the_contract() -> None:
    assert reviews_api.next_card_status("proposed", "active") == "active"
    assert reviews_api.next_card_status("proposed", "archived") == "archived"
    assert reviews_api.next_card_status("active", "active") == "active"
    assert reviews_api.next_card_status("proposed", None) == "proposed"
    with pytest.raises(reviews_api.InvalidCardTransition):
        reviews_api.next_card_status("archived", "suspended")
    with pytest.raises(reviews_api.InvalidCardTransition):
        reviews_api.next_card_status("weird", "active")


# --------------------------------------------------------------------------- #
# The report
# --------------------------------------------------------------------------- #
async def test_report_pairs_the_document_with_the_cited_turns(
    session: AsyncSession, audio_store: MemoryTTSStore
) -> None:
    await make_session_row(session)
    await make_utterance(
        session,
        UTT_A,
        turn_index=0,
        verbatim="I think we can make a fast decision here",
        audio_s3_uri=f"s3://english-project/utterances/7/{SESSION_ID}/{UTT_A}.wav",
    )
    await make_utterance(
        session,
        UTT_B,
        turn_index=1,
        verbatim="is very important to align the scope",
        audio_s3_uri=f"utterances/7/{SESSION_ID}/{UTT_B}.wav",
    )
    await make_insight(session, DOCUMENT)
    card = await make_card(session)
    activity = await make_activity(session)

    report = await reviews_api.load_session_report(
        session, SESSION_ID, user_id=USER, store=audio_store
    )

    assert report.session_id == SESSION_ID
    assert report.version == 1
    assert report.model == "anthropic/claude-sonnet-4.5"
    assert report.insights["summary_pt"] == DOCUMENT["summary_pt"]
    assert report.insights["error_patterns"][0]["evidence"][0]["quote"] == (
        "is very important to align the scope"
    )

    assert set(report.evidence) == {str(UTT_A), str(UTT_B)}
    first = report.evidence[str(UTT_A)]
    assert first.transcript_verbatim == "I think we can make a fast decision here"
    assert first.turn_index == 0
    assert first.duration_ms == 2400
    assert first.audio_url is not None
    assert first.audio_url.startswith("memory://ep-test/utterances/7/")
    assert first.audio_url.endswith(f"{UTT_A}.wav?expires=900")
    second = report.evidence[str(UTT_B)]
    assert second.transcript_verbatim == "is very important to align the scope"
    assert second.audio_url is not None
    assert second.audio_url.startswith("memory://ep-test/utterances/7/")

    assert [item.card_id for item in report.cards] == [card.id]
    assert report.cards[0].status == "proposed"
    assert report.cards[0].registers.casual == "Friday's too tight — Wednesday works."
    assert report.cards[0].register_formal == "We cannot commit to Friday; Wednesday is achievable."
    assert report.cards[0].tags == ["negociação", "prazo"]
    assert report.cards[0].reference_audio_url is None

    assert [item.activity_id for item in report.activities] == [activity.id]
    assert report.activities[0].why_pt == "O erro apareceu duas vezes na sessão."
    assert report.activities[0].strand == "study"
    assert report.activities[0].estimated_minutes == 5


async def test_report_serves_the_latest_version(
    session: AsyncSession, audio_store: MemoryTTSStore
) -> None:
    await make_session_row(session)
    await make_insight(session, DOCUMENT, version=1)
    await make_insight(session, {**DOCUMENT, "summary_pt": "versão 2"}, version=2)

    report = await reviews_api.load_session_report(
        session, SESSION_ID, user_id=USER, store=audio_store
    )

    assert report.version == 2
    assert report.insights["summary_pt"] == "versão 2"


async def test_report_keeps_a_citation_it_cannot_resolve(
    session: AsyncSession, audio_store: MemoryTTSStore
) -> None:
    await make_session_row(session)
    document = {
        **DOCUMENT,
        "strengths": [{"text": "Você manteve o escopo.", "evidence": ["utt_12"]}],
    }
    await make_insight(session, document)

    report = await reviews_api.load_session_report(
        session, SESSION_ID, user_id=USER, store=audio_store
    )

    assert report.evidence["utt_12"].audio_url is None
    assert report.evidence["utt_12"].transcript_verbatim is None


async def test_report_requires_the_owner(
    session: AsyncSession, audio_store: MemoryTTSStore
) -> None:
    await make_session_row(session, user_id=OTHER_USER)

    with pytest.raises(reviews_api.SessionNotFound):
        await reviews_api.load_session_report(
            session, SESSION_ID, user_id=USER, store=audio_store
        )
    with pytest.raises(reviews_api.SessionNotFound):
        await reviews_api.load_session_report(
            session, uuid.uuid4(), user_id=USER, store=audio_store
        )


async def test_report_is_not_ready_before_the_synthesis(
    session: AsyncSession, audio_store: MemoryTTSStore
) -> None:
    await make_session_row(session)

    with pytest.raises(reviews_api.InsightsNotReady):
        await reviews_api.load_session_report(
            session, SESSION_ID, user_id=USER, store=audio_store
        )


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("s3://english-project/utterances/7/s/u.wav", "utterances/7/s/u.wav"),
        ("utterances/7/s/u.wav", "utterances/7/s/u.wav"),
        ("  utterances/7/s/u.wav  ", "utterances/7/s/u.wav"),
        ("s3://english-project", None),
        ("", None),
        (None, None),
    ],
)
def test_object_key_accepts_bucket_uris_and_bare_keys(uri: str | None, expected: str | None) -> None:
    assert reviews_api.object_key(uri) == expected


def test_referenced_utterance_ids_covers_every_section() -> None:
    ids = reviews_api.referenced_utterance_ids(DOCUMENT)

    assert ids[0] == str(UTT_B)  # error patterns come first, in document order
    assert set(ids) == {str(UTT_A), str(UTT_B)}
    assert len(ids) == 2


# --------------------------------------------------------------------------- #
# HTTP surface
# --------------------------------------------------------------------------- #
def _app(*, override_user: bool = True) -> FastAPI:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("reviews",)))
    if override_user:
        application.dependency_overrides[current_user] = lambda: CurrentUser(id=USER)
    return application


async def test_routes_keep_the_jwt_dependency_as_is() -> None:
    """T3.3 owns the JWT: without it the routes answer 401/501, never user data."""
    transport = httpx.ASGITransport(app=_app(override_user=False))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        missing = await client.patch(
            f"/api/ext/cards/{uuid.uuid4()}", json={"status": "active"}
        )
        unverified = await client.get(
            f"/api/ext/sessions/{SESSION_ID}/insights",
            headers={"Authorization": "Bearer header.claims.signature"},
        )

    assert missing.status_code == 401
    assert unverified.status_code == 501


async def test_http_card_decisions(
    session: AsyncSession, audio_store: MemoryTTSStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    @asynccontextmanager
    async def scope() -> AsyncIterator[AsyncSession]:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    monkeypatch.setattr(reviews_api, "session_scope", scope)
    card = await make_card(session)
    # Read the id before the requests: the commit of the scope expires the row.
    card_id = card.id
    transport = httpx.ASGITransport(app=_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        accepted = await client.patch(f"/api/ext/cards/{card_id}", json={"status": "active"})
        again = await client.patch(f"/api/ext/cards/{card_id}", json={"status": "active"})
        rejected = await client.patch(f"/api/ext/cards/{card_id}", json={"status": "archived"})
        blocked = await client.patch(f"/api/ext/cards/{card_id}", json={"status": "active"})
        refreshed = await client.patch(
            f"/api/ext/cards/{card_id}", json={"prompt_cue": "Nova pista em português."}
        )
        empty = await client.patch(f"/api/ext/cards/{card_id}", json={"prompt_cue": ""})
        missing = await client.patch(f"/api/ext/cards/{uuid.uuid4()}", json={"status": "active"})

    assert accepted.status_code == 200
    assert accepted.json()["status"] == "active"
    assert accepted.json()["updated"] is True
    assert accepted.json()["due_at"] is not None
    assert accepted.json()["card_id"] == str(card_id)

    assert again.status_code == 200
    assert again.json()["updated"] is False

    assert rejected.status_code == 200
    assert rejected.json()["status"] == "archived"

    assert blocked.status_code == 409
    assert "cannot move a archived spoken card" in blocked.json()["detail"]
    assert refreshed.status_code == 200
    assert refreshed.json()["prompt_cue"] == "Nova pista em português."

    assert empty.status_code == 422
    assert "prompt_cue cannot be empty" in empty.json()["detail"]
    assert missing.status_code == 404


async def test_http_report(
    session: AsyncSession, audio_store: MemoryTTSStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    @asynccontextmanager
    async def scope() -> AsyncIterator[AsyncSession]:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    monkeypatch.setattr(reviews_api, "session_scope", scope)
    await make_session_row(session)
    await make_utterance(
        session,
        UTT_A,
        turn_index=0,
        verbatim="I think we can make a fast decision here",
        audio_s3_uri=f"utterances/7/{SESSION_ID}/{UTT_A}.wav",
    )
    await make_insight(session, DOCUMENT)
    transport = httpx.ASGITransport(app=_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        report = await client.get(f"/api/ext/sessions/{SESSION_ID}/insights")
        unknown = await client.get(f"/api/ext/sessions/{uuid.uuid4()}/insights")

    assert report.status_code == 200
    body = report.json()
    assert body["session_id"] == str(SESSION_ID)
    assert body["version"] == 1
    assert body["insights"]["error_patterns"][0]["pattern_key"] == "missing_dummy_it"
    assert body["evidence"][str(UTT_A)]["transcript_verbatim"].startswith("I think we can")
    assert body["evidence"][str(UTT_A)]["audio_url"].startswith("memory://ep-test/")
    assert body["cards"] == []
    assert body["activities"] == []
    assert unknown.status_code == 404
