"""The audit_tracker producer end to end, offline (ROADMAP §3.4 step 8, §3.7).

What is exercised here, with no provider, no network and no real waiting:

* the **group seam** — ``audit_tracker`` is registered in the shared worker registry
  and the produced ``session.audit_complete`` matches the canonical contract
  (producer ``audit_tracker``, consumer ``insights_v2``, key ``session_id``,
  payload ``[session_id, status]``) that the v2 synthesizer consumes;
* the **evidence** — only learner turns are audited; the dialogue STT is never
  evidence; the verbatim closes a turn and, when the budget profile pays for the
  primary CAPT pass, the acoustic evidence is required as well;
* the **90 s window** — the tracker waits for the audit workers and closes the
  session with ``complete`` (all turns), ``partial`` (some evidence) or ``timeout``
  (none) when ``EP_SESSION_AUDIT_TIMEOUT_S`` elapses; zero learner turns close
  immediately;
* the **idempotency** — the conditional ``audit_status`` transition is the single
  guard; a redelivery re-announces the persisted status but the bus deduplicates
  the identical payload, and late evidence never reopens a closed session;
* the **transaction discipline** — the status is committed before the event is
  published, and a session that has not ended (``ended_at IS NULL``) is ignored;
* the **full path** — ``session.ended`` → tracker → bus ``session.audit_complete``
  → the real v2 worker (group ``insights_v2``) persisting ``version = 2`` with a
  fake LLM router.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select

REPO_ROOT = Path(__file__).resolve().parents[2]
ROUTER_PACKAGE = REPO_ROOT / "packages" / "llm_router"
if str(ROUTER_PACKAGE) not in sys.path:
    sys.path.insert(0, str(ROUTER_PACKAGE))

from app.ext.audit import tracker  # noqa: E402
from app.ext.core import config as ext_config  # noqa: E402
from app.ext.core.settings import get_settings  # noqa: E402
from app.ext.db.models import SessionInsight, Utterance, VoiceSession  # noqa: E402
from app.ext.db.session import session_factory  # noqa: E402
from app.ext.events import Envelope, EventBus, EventCatalog  # noqa: E402
from app.ext.insights import postprocess  # noqa: E402
from app.ext.insights import worker as insights_worker  # noqa: E402
from app.ext.insights.synthesizer import DIAGNOSTIC_PROFILE  # noqa: E402
from llm_router import FakeRouter, set_router  # noqa: E402

NOW = datetime(2026, 12, 1, 18, 30, tzinfo=UTC)
USER = 7
PAST = NOW - timedelta(seconds=120)
CAPT_EVIDENCE: dict[str, Any] = {
    "engine": "azure",
    "utterance_id": "ignored-by-the-tracker",
    "mode": "spontaneous",
    "reference_text": "we need to ship the build",
    "overall": {"accuracy_score": 88.0},
    "words": [],
    "deviations": [],
}


# --------------------------------------------------------------------------- #
# Fixtures and builders
# --------------------------------------------------------------------------- #
@pytest_asyncio.fixture
async def patched_scope(session: Any, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """Point the tracker at the test session and commit like the worker does."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    monkeypatch.setattr(tracker, "session_scope", scope)
    yield


def fixed_scope(session: Any) -> Any:
    """A transaction context over the test session (no commit of its own)."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        yield session

    return scope


def set_capt(monkeypatch: pytest.MonkeyPatch, *, enabled: bool) -> None:
    """Pin the budget-profile CAPT switch the tracker reads (§2.5)."""
    monkeypatch.setattr(
        ext_config,
        "profile_flags",
        lambda name=None: {"capt_primary": enabled, "capt_cefr": False, "capt_local": False},
    )


async def make_voice_session(
    session: Any,
    *,
    ended_at: datetime | None = NOW,
    audit_status: str = tracker.PENDING,
    user_id: int = USER,
) -> VoiceSession:
    row = VoiceSession(
        user_id=user_id,
        kind="conversation",
        engine="cascade",
        started_at=NOW - timedelta(minutes=10),
        ended_at=ended_at,
        audit_status=audit_status,
    )
    session.add(row)
    await session.flush()
    return row


async def add_turn(
    session: Any,
    voice: VoiceSession,
    index: int,
    *,
    speaker: str = "learner",
    verbatim: str | None = None,
    capt: bool = False,
    stream: str | None = None,
) -> Utterance:
    row = Utterance(
        session_id=voice.id,
        user_id=voice.user_id,
        turn_index=index,
        speaker=speaker,
        transcript_verbatim=verbatim,
        transcript_stream=stream,
        azure_capt_json=dict(CAPT_EVIDENCE) if capt else None,
    )
    session.add(row)
    await session.flush()
    return row


async def reload(session: Any, model: Any, pk: Any) -> Any:
    statement = select(model).where(model.id == pk).execution_options(populate_existing=True)
    return (await session.execute(statement)).scalar_one_or_none()


def envelope(session_id: uuid.UUID) -> Envelope:
    return Envelope(
        id="1-1",
        event="session.ended",
        key=str(session_id),
        payload={"session_id": str(session_id), "kind": "conversation"},
    )


def insight_document(session_id: uuid.UUID) -> dict[str, Any]:
    """A schema-valid ``SessionInsights`` document for the fake diagnostic model."""
    return {
        "session_id": str(session_id),
        "summary_pt": "Sessão auditada: a evidência verbatim fechou todos os turnos.",
        "strengths": [],
        "error_patterns": [],
        "collocations_missed": [],
        "pragmatic_note": None,
        "pronunciation_findings": [],
        "fluency_metrics": {
            "wpm": 110.0,
            "fillers_per_100w": 2.0,
            "mean_length_run": 8.0,
            "long_pauses": 1,
        },
        "cards": [],
        "activities": [],
        "suggested_words": [],
        "next_session_focus": [],
    }


# --------------------------------------------------------------------------- #
# Seam and contract
# --------------------------------------------------------------------------- #
def test_the_worker_group_is_registered_in_the_shared_seam() -> None:
    from app.ext.workers.__main__ import GROUPS

    assert GROUPS["audit_tracker"] == (("session.ended",), "app.ext.audit.tracker:handle")
    assert tracker.GROUP == "audit_tracker"
    assert tracker.EVENTS == ("session.ended",)


def test_the_produced_event_matches_the_canonical_contract() -> None:
    catalog = EventCatalog.load()
    spec = catalog.get(tracker.AUDIT_EVENT)
    assert spec.producers == ("audit_tracker",)
    assert spec.consumers == ("insights_v2",)
    assert spec.key == "session_id"
    assert spec.payload == ("session_id", "status")
    assert tracker.AUDIT_EVENT == "session.audit_complete"
    assert tracker.TERMINAL_STATUSES == {tracker.PARTIAL, tracker.COMPLETE, tracker.TIMEOUT}


def test_the_audit_window_defaults_are_documented(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EP_SESSION_AUDIT_TIMEOUT_S", raising=False)
    monkeypatch.delenv("EP_SESSION_AUDIT_POLL_S", raising=False)
    get_settings.cache_clear()
    assert tracker.audit_timeout_s() == 90.0
    assert tracker.audit_poll_s() == 2.0
    get_settings.cache_clear()


# --------------------------------------------------------------------------- #
# Evidence: complete paths
# --------------------------------------------------------------------------- #
async def test_a_fully_audited_session_publishes_complete(
    session: Any, patched_scope: Any, bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_capt(monkeypatch, enabled=False)
    voice = await make_voice_session(session)
    await add_turn(session, voice, 1, verbatim="We need to ship the build on Friday.")
    await add_turn(session, voice, 2, speaker="tutor")
    await add_turn(session, voice, 3, verbatim="The timeline is tight.")
    queue = bus.subscribe(tracker.AUDIT_EVENT)

    outcome = await tracker.handle(envelope(voice.id))

    assert outcome.published is True and outcome.reason == "audited"
    assert outcome.status == tracker.COMPLETE and outcome.turns == 2 and outcome.missing == 0
    event = queue.get_nowait()
    assert event.event == tracker.AUDIT_EVENT and event.key == str(voice.id)
    assert event.payload == {"session_id": str(voice.id), "status": tracker.COMPLETE}
    stored = await reload(session, VoiceSession, voice.id)
    assert stored.audit_status == tracker.COMPLETE
    assert queue.empty()


async def test_capt_enabled_adds_the_acoustic_evidence_to_the_requirement(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_capt(monkeypatch, enabled=True)
    voice = await make_voice_session(session)
    turns = [
        await add_turn(session, voice, 1, verbatim="We need to ship the build.", capt=True),
        await add_turn(session, voice, 2, verbatim="The timeline is tight.", capt=True),
    ]
    audit = await tracker.load_session_audit(session, voice.id)
    assert audit is not None
    assert audit.capt_expected is True and audit.is_complete is True and audit.missing == 0

    turns[0].azure_capt_json = None
    await session.flush()
    audit = await tracker.load_session_audit(session, voice.id)
    assert audit is not None
    assert audit.missing == 1 and audit.missing_capt == 1 and not audit.is_complete
    assert audit.has_evidence is True


async def test_capt_disabled_closes_a_turn_with_the_verbatim_alone(
    session: Any, patched_scope: Any, bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_capt(monkeypatch, enabled=False)
    voice = await make_voice_session(session)
    await add_turn(session, voice, 1, verbatim="The timeline is tight.")
    assert tracker.capt_is_expected() is False

    outcome = await tracker.handle(envelope(voice.id))

    assert outcome.status == tracker.COMPLETE and outcome.missing == 0
    stored = await reload(session, VoiceSession, voice.id)
    assert stored.audit_status == tracker.COMPLETE


async def test_only_learner_turns_are_audited(
    session: Any, patched_scope: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_capt(monkeypatch, enabled=False)
    voice = await make_voice_session(session)
    await add_turn(session, voice, 1, verbatim="We need to ship the build.")
    await add_turn(session, voice, 2, speaker="tutor", verbatim=None)
    audit = await tracker.load_session_audit(session, voice.id)
    assert audit is not None and audit.total == 1 and audit.is_complete is True

    outcome = await tracker.handle(envelope(voice.id))
    assert outcome.status == tracker.COMPLETE and outcome.turns == 1


async def test_a_session_with_zero_learner_turns_completes_at_once(
    session: Any, patched_scope: Any, bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_capt(monkeypatch, enabled=False)
    voice = await make_voice_session(session)
    await add_turn(session, voice, 1, speaker="tutor")
    queue = bus.subscribe(tracker.AUDIT_EVENT)

    outcome = await tracker.handle(envelope(voice.id))

    assert outcome.status == tracker.COMPLETE and outcome.turns == 0 and outcome.missing == 0
    assert outcome.waited_s < 1.0, "no learner turn must not burn the audit window"
    assert queue.get_nowait().payload["status"] == tracker.COMPLETE
    stored = await reload(session, VoiceSession, voice.id)
    assert stored.audit_status == tracker.COMPLETE


async def test_the_dialogue_transcript_is_not_evidence(
    session: Any, patched_scope: Any, bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_capt(monkeypatch, enabled=False)
    voice = await make_voice_session(session, ended_at=PAST)
    await add_turn(session, voice, 1, stream="we need to ship the build")
    audit = await tracker.load_session_audit(session, voice.id)
    assert audit is not None and audit.is_complete is False and audit.has_evidence is False

    outcome = await tracker.handle(envelope(voice.id))
    assert outcome.status == tracker.TIMEOUT and outcome.missing == 1


async def test_a_blank_verbatim_is_not_evidence(
    session: Any, patched_scope: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_capt(monkeypatch, enabled=False)
    voice = await make_voice_session(session, ended_at=PAST)
    await add_turn(session, voice, 1, verbatim="   ")

    outcome = await tracker.handle(envelope(voice.id))
    assert outcome.status == tracker.TIMEOUT and outcome.missing == 1


# --------------------------------------------------------------------------- #
# Deadline: partial and timeout
# --------------------------------------------------------------------------- #
async def test_the_deadline_marks_partial_when_some_evidence_exists(
    session: Any, patched_scope: Any, bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_capt(monkeypatch, enabled=False)
    voice = await make_voice_session(session, ended_at=PAST)
    await add_turn(session, voice, 1, verbatim="We need to ship the build on Friday.")
    await add_turn(session, voice, 2)
    queue = bus.subscribe(tracker.AUDIT_EVENT)

    outcome = await tracker.handle(envelope(voice.id))

    assert outcome.status == tracker.PARTIAL and outcome.missing == 1
    assert queue.get_nowait().payload == {"session_id": str(voice.id), "status": tracker.PARTIAL}
    stored = await reload(session, VoiceSession, voice.id)
    assert stored.audit_status == tracker.PARTIAL


async def test_the_deadline_marks_timeout_when_there_is_no_evidence(
    session: Any, patched_scope: Any, bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_capt(monkeypatch, enabled=False)
    voice = await make_voice_session(session, ended_at=PAST)
    await add_turn(session, voice, 1)
    await add_turn(session, voice, 2)
    queue = bus.subscribe(tracker.AUDIT_EVENT)

    outcome = await tracker.handle(envelope(voice.id))

    assert outcome.status == tracker.TIMEOUT and outcome.missing == 2
    assert queue.get_nowait().payload["status"] == tracker.TIMEOUT
    stored = await reload(session, VoiceSession, voice.id)
    assert stored.audit_status == tracker.TIMEOUT


async def test_the_tracker_waits_for_late_evidence_inside_the_window(
    session: Any, patched_scope: Any, bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_capt(monkeypatch, enabled=False)
    voice = await make_voice_session(session)
    turn = await add_turn(session, voice, 1)
    queue = bus.subscribe(tracker.AUDIT_EVENT)
    sleeps: list[float] = []

    async def late_evidence(delay: float) -> None:
        sleeps.append(delay)
        turn.transcript_verbatim = "The timeline is tight."
        await session.flush()

    outcome = await tracker.handle(
        envelope(voice.id), clock=lambda: NOW, sleep=late_evidence, timeout_s=90, poll_s=2
    )

    assert outcome.status == tracker.COMPLETE
    assert sleeps, "the tracker must re-read the turns while it waits"
    assert set(sleeps) == {2.0}
    assert queue.get_nowait().payload["status"] == tracker.COMPLETE


async def test_the_tracker_stops_at_the_deadline(
    session: Any, patched_scope: Any, bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_capt(monkeypatch, enabled=False)
    voice = await make_voice_session(session)
    await add_turn(session, voice, 1)
    queue = bus.subscribe(tracker.AUDIT_EVENT)
    instant = [NOW]
    sleeps: list[float] = []

    async def advance(delay: float) -> None:
        sleeps.append(delay)
        instant[0] += timedelta(seconds=60)

    outcome = await tracker.handle(
        envelope(voice.id), clock=lambda: instant[0], sleep=advance, timeout_s=90, poll_s=2
    )

    assert outcome.status == tracker.TIMEOUT
    assert len(sleeps) == 2, "the loop is bounded by the 90 s window"
    assert queue.get_nowait().payload["status"] == tracker.TIMEOUT
    stored = await reload(session, VoiceSession, voice.id)
    assert stored.audit_status == tracker.TIMEOUT


# --------------------------------------------------------------------------- #
# Ignored deliveries
# --------------------------------------------------------------------------- #
async def test_a_session_that_has_not_ended_is_ignored(
    session: Any, patched_scope: Any, bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_capt(monkeypatch, enabled=False)
    voice = await make_voice_session(session, ended_at=None)
    await add_turn(session, voice, 1)
    queue = bus.subscribe(tracker.AUDIT_EVENT)
    sleeps: list[float] = []

    async def no_wait(delay: float) -> None:
        sleeps.append(delay)

    outcome = await tracker.handle(envelope(voice.id), sleep=no_wait)

    assert outcome.reason == "not_finished" and outcome.published is False
    assert sleeps == [2.0], "one grace re-read covers the publish-before-commit race"
    assert queue.empty()
    stored = await reload(session, VoiceSession, voice.id)
    assert stored.audit_status == tracker.PENDING


async def test_a_session_ended_event_that_races_the_commit_is_recovered(
    session: Any, patched_scope: Any, bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_capt(monkeypatch, enabled=False)
    voice = await make_voice_session(session, ended_at=None)
    await add_turn(session, voice, 1, verbatim="The timeline is tight.")
    queue = bus.subscribe(tracker.AUDIT_EVENT)

    async def commit_during_grace(_delay: float) -> None:
        # The backend commits ``ended_at`` a few milliseconds after publishing.
        voice.ended_at = NOW
        await session.flush()

    outcome = await tracker.handle(envelope(voice.id), sleep=commit_during_grace)

    assert outcome.status == tracker.COMPLETE and outcome.published is True
    assert queue.get_nowait().payload["status"] == tracker.COMPLETE
    stored = await reload(session, VoiceSession, voice.id)
    assert stored.audit_status == tracker.COMPLETE


async def test_an_unknown_session_is_ignored(
    session: Any, patched_scope: Any, bus: EventBus
) -> None:
    queue = bus.subscribe(tracker.AUDIT_EVENT)
    outcome = await tracker.handle(envelope(uuid.uuid4()))
    assert outcome.reason == "missing" and outcome.published is False
    assert queue.empty()


async def test_handle_ignores_unexpected_events(bus: EventBus) -> None:
    event = Envelope(id="1-1", event="utterance.verbatim_ready", key="x", payload={})
    outcome = await tracker.handle(event)
    assert outcome.reason == "unexpected_event" and outcome.published is False


async def test_handle_rejects_a_payload_without_a_session_id(bus: EventBus) -> None:
    missing = Envelope(id="1-1", event="session.ended", key="x", payload={})
    malformed = Envelope(
        id="1-2", event="session.ended", key="x", payload={"session_id": "not-a-uuid"}
    )
    assert (await tracker.handle(missing)).reason == "bad_payload"
    assert (await tracker.handle(malformed)).reason == "bad_payload"


# --------------------------------------------------------------------------- #
# Idempotency: one transition, one event
# --------------------------------------------------------------------------- #
async def test_a_redelivery_does_not_publish_a_second_event(
    session: Any, patched_scope: Any, bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_capt(monkeypatch, enabled=False)
    voice = await make_voice_session(session)
    await add_turn(session, voice, 1, verbatim="We need to ship the build.")
    queue = bus.subscribe(tracker.AUDIT_EVENT)

    first = await tracker.handle(envelope(voice.id))
    second = await tracker.handle(envelope(voice.id))

    assert first.published is True and first.reason == "audited"
    assert second.reason == "already_audited" and second.status == tracker.COMPLETE
    assert queue.qsize() == 1, "the bus deduplicates the identical (key, payload)"
    stored = await reload(session, VoiceSession, voice.id)
    assert stored.audit_status == tracker.COMPLETE


async def test_a_closed_session_is_not_reopened_by_late_evidence(
    session: Any, patched_scope: Any, bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_capt(monkeypatch, enabled=False)
    voice = await make_voice_session(session, ended_at=PAST)
    turn = await add_turn(session, voice, 1)
    queue = bus.subscribe(tracker.AUDIT_EVENT)

    first = await tracker.handle(envelope(voice.id))
    assert first.status == tracker.TIMEOUT
    turn.transcript_verbatim = "The timeline is tight."
    await session.flush()
    second = await tracker.handle(envelope(voice.id))

    assert second.status == tracker.TIMEOUT and second.reason == "already_audited"
    assert queue.qsize() == 1
    stored = await reload(session, VoiceSession, voice.id)
    assert stored.audit_status == tracker.TIMEOUT


async def test_only_one_delivery_can_mark_the_terminal_status(
    session: Any, patched_scope: Any
) -> None:
    voice = await make_voice_session(session)

    first = await tracker.mark_audit_status(voice.id, tracker.COMPLETE)
    second = await tracker.mark_audit_status(voice.id, tracker.TIMEOUT)

    assert first == (True, tracker.COMPLETE)
    assert second == (False, tracker.COMPLETE)
    stored = await reload(session, VoiceSession, voice.id)
    assert stored.audit_status == tracker.COMPLETE


async def test_a_lost_event_is_re_announced_after_the_commit(
    session: Any, patched_scope: Any, bus: EventBus
) -> None:
    # The status was committed by an earlier delivery whose publish was lost.
    voice = await make_voice_session(session, audit_status=tracker.COMPLETE)
    await add_turn(session, voice, 1, verbatim="We need to ship the build.")
    queue = bus.subscribe(tracker.AUDIT_EVENT)

    outcome = await tracker.handle(envelope(voice.id))

    assert outcome.reason == "already_audited" and outcome.published is True
    event = queue.get_nowait()
    assert event.payload == {"session_id": str(voice.id), "status": tracker.COMPLETE}


async def test_the_event_is_published_only_after_the_status_is_committed(
    engine: Any, session: Any, patched_scope: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    voice = await make_voice_session(session)
    await add_turn(session, voice, 1, verbatim="We need to ship the build.")
    seen: list[bool] = []

    class CommitSpyBus:
        async def publish(self, event: str, key: str, payload: dict[str, Any]) -> str:
            factory = session_factory(engine)
            async with factory() as fresh:
                persisted = await fresh.get(VoiceSession, uuid.UUID(payload["session_id"]))
            seen.append(persisted is not None and persisted.audit_status == payload["status"])
            return "1-1"

    monkeypatch.setattr(tracker, "get_bus", lambda: CommitSpyBus())
    monkeypatch.setattr(ext_config, "profile_flags", lambda name=None: {"capt_primary": False})

    await tracker.handle(envelope(voice.id))

    assert seen == [True], "the row is committed before the event is published"


# --------------------------------------------------------------------------- #
# Full path: producer → bus → the v2 insights consumer (T6.3)
# --------------------------------------------------------------------------- #
async def test_the_v2_insights_worker_consumes_the_produced_event(
    session: Any, patched_scope: Any, bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_capt(monkeypatch, enabled=False)
    voice = await make_voice_session(session)
    await add_turn(session, voice, 1, verbatim="We need to ship the build on Friday.")
    await add_turn(session, voice, 2, speaker="tutor")
    await add_turn(session, voice, 3, verbatim="The timeline is tight.")

    async def fake_audio(_card: Any) -> dict[str, Any]:
        return {"reference_audio_url": "https://minio.test/cards/x/target_1.0.mp3"}

    monkeypatch.setattr(postprocess, "generate_card_audio", fake_audio)
    monkeypatch.setattr(insights_worker, "session_scope", fixed_scope(session))
    router = FakeRouter()
    router.queue_structured(DIAGNOSTIC_PROFILE, insight_document(voice.id))
    set_router(router)
    try:
        produced = await tracker.handle(envelope(voice.id))
        handled = await bus.consume(
            [tracker.AUDIT_EVENT], "insights_v2", insights_worker.handle_v2, block_ms=0
        )
    finally:
        set_router(None)

    assert produced.published is True and produced.status == tracker.COMPLETE
    assert handled == 1
    rows = (
        (
            await session.execute(
                select(SessionInsight).where(SessionInsight.session_id == voice.id)
            )
        )
        .scalars()
        .all()
    )
    assert [row.version for row in rows] == [insights_worker.VERSION_V2]
    assert rows[0].insights_json["summary_pt"].startswith("Sessão auditada")
