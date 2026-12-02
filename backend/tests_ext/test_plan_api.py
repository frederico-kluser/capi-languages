"""Integration tests of the daily planner: persistence, adherence and routes.

The suite runs on the SQLite ``ep`` schema of ``conftest.py`` and freezes the clock
wherever a day boundary matters. Nothing here talks to a provider: the Appendix
A.5 call uses ``llm_router.FakeRouter`` and the deterministic plan is the fallback
of every failed answer (which is exactly the production behaviour without keys).
"""

from __future__ import annotations

import sys
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
ROUTER_PACKAGE = REPO_ROOT / "packages" / "llm_router"
if str(ROUTER_PACKAGE) not in sys.path:
    sys.path.insert(0, str(ROUTER_PACKAGE))

from app.ext.api import PUBLIC_PREFIX, build_router  # noqa: E402
from app.ext.api import plan as plan_api  # noqa: E402
from app.ext.api.deps import CurrentUser, current_user  # noqa: E402
from app.ext.core.clock import frozen_time  # noqa: E402
from app.ext.db.models import (  # noqa: E402
    Activity,
    DailyPlan,
    ErrorNode,
    ProviderUsage,
    SpokenCard,
    VoiceSession,
    Word,
    WordGameSession,
)  # noqa: E402
from app.ext.planner import adherence as planner_adherence  # noqa: E402
from app.ext.planner import service as planner_service  # noqa: E402
from app.ext.planner.contracts import PlanDocument  # noqa: E402
from llm_router import FakeRouter  # noqa: E402

USER = 7
OTHER_USER = 8
NOW = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)  # Wednesday (AI role-play day)
DAY = NOW.date()


# --------------------------------------------------------------------------- #
# Row builders
# --------------------------------------------------------------------------- #
async def make_node(
    session: AsyncSession,
    *,
    taxonomy: str = "vowel_collapse",
    pattern_key: str = "ship_sheep",
    mastery: float = 0.2,
    recurrence: int = 3,
    user: int = USER,
) -> ErrorNode:
    row = ErrorNode(
        user_id=user,
        taxonomy=taxonomy,
        pattern_key=pattern_key,
        description=f"padrão {pattern_key}",
        ewma_mastery=mastery,
        recurrence_count=recurrence,
    )
    session.add(row)
    await session.flush()
    return row


async def make_activity(
    session: AsyncSession,
    *,
    type: str = "self_repair_drill",
    strand: str = "study",
    status: str = "pending",
    estimated_minutes: int = 5,
    title: str = "Autorreparo do expletivo it",
    why_pt: str = "O erro de sujeito expletivo apareceu duas vezes ontem.",
    completed_at: datetime | None = None,
    due_on: date | None = None,
    result_json: dict[str, Any] | None = None,
    payload_json: dict[str, Any] | None = None,
    error_node_id: uuid.UUID | None = None,
    user: int = USER,
) -> Activity:
    row = Activity(
        user_id=user,
        type=type,
        strand=strand,
        title=title,
        why_pt=why_pt,
        payload_json=payload_json or {},
        error_node_id=error_node_id,
        estimated_minutes=estimated_minutes,
        status=status,
        due_on=due_on,
        completed_at=completed_at,
        result_json=result_json,
    )
    session.add(row)
    await session.flush()
    return row


async def make_voice_session(
    session: AsyncSession,
    *,
    kind: str = "four_three_two",
    started_at: datetime,
    minutes: float = 10.0,
    user: int = USER,
) -> VoiceSession:
    row = VoiceSession(
        user_id=user,
        kind=kind,
        engine="none",
        started_at=started_at,
        ended_at=started_at + timedelta(minutes=minutes),
        audit_status="complete",
    )
    session.add(row)
    await session.flush()
    return row


async def make_word(
    session: AsyncSession, *, term: str = "deadline", due_at: datetime | None = None
) -> Word:
    row = Word(
        user_id=USER,
        term=term,
        term_norm=term.lower(),
        status="ready",
        due_at=due_at,
    )
    session.add(row)
    await session.flush()
    return row


async def count_activities(session: AsyncSession) -> int:
    statement = select(func.count()).select_from(Activity).where(Activity.user_id == USER)
    return int((await session.execute(statement)).scalar_one())


# --------------------------------------------------------------------------- #
# Persistence and inputs
# --------------------------------------------------------------------------- #
async def test_the_plan_is_persisted_once_with_one_activity_per_item(
    session: AsyncSession,
) -> None:
    with frozen_time(NOW):
        bundle = await planner_service.load_today(session, USER, use_llm=False)
    day = bundle.day

    row = await session.get(DailyPlan, (USER, day))
    assert row is not None
    stored = PlanDocument.model_validate(row.plan_json)
    assert stored == bundle.document
    assert stored.generated_at == NOW
    assert [item.slot_id for item in stored.items] == [
        "input-mining",
        "study-shadowing",
        "study-drill",
        "fluency-432",
        "output-friction",
    ]
    assert stored.minutes_by_strand() == {
        "input": 15,
        "study": 15,
        "fluency": 15,
        "output": 15,
    }

    activities = (
        await session.execute(
            select(Activity).where(Activity.user_id == USER, Activity.due_on == day)
        )
    ).scalars().all()
    assert len(activities) == len(stored.items)
    assert {row.status for row in activities} == {"pending"}
    assert {str(item.activity_id) for item in stored.items} == {str(row.id) for row in activities}

    with frozen_time(NOW + timedelta(hours=1)):
        again = await planner_service.load_today(session, USER, use_llm=False)
    assert again.document.generated_at == bundle.document.generated_at
    assert await count_activities(session) == len(stored.items)


async def test_database_inputs_drive_the_weakness_word_game_and_word_day(
    session: AsyncSession,
) -> None:
    vowel = await make_node(session, mastery=0.1)
    await make_node(
        session,
        taxonomy="pro_drop_syntax",
        pattern_key="missing_dummy_it",
        mastery=0.6,
    )
    await make_word(session, term="deadline", due_at=NOW - timedelta(hours=1))
    card = SpokenCard(
        user_id=USER,
        source="insight",
        prompt_cue="Recuse o prazo da sexta.",
        target_sentence="I can't commit to Friday.",
        status="active",
        due_at=NOW - timedelta(hours=1),
    )
    session.add(card)
    await session.flush()

    with frozen_time(NOW):
        bundle = await planner_service.load_today(session, USER, use_llm=False)
    items = {item.slot_id: item for item in bundle.document.items}

    assert items["study-shadowing"].error_node_id == str(vowel.id)
    assert "study-drill" not in items  # the 5-min slot is the word game today
    assert items["study-word-game"].activity == "word_game"
    assert items["study-word-game"].minutes == 5
    assert bundle.document.inputs.due_words == 1
    assert bundle.document.inputs.due_cards == 1

    activities = {row.type: row for row in await planner_service.day_activities(session, USER, DAY)}
    assert activities["word_game"].status == "pending"
    assert activities["word_game"].estimated_minutes == 5


async def test_a_pending_activity_is_reused_instead_of_duplicated(
    session: AsyncSession,
) -> None:
    node = await make_node(session)
    pending = await make_activity(session, error_node_id=node.id)

    with frozen_time(NOW):
        bundle = await planner_service.load_today(session, USER, use_llm=False)
    drill = next(item for item in bundle.document.items if item.slot_id == "study-drill")

    assert drill.activity_id == str(pending.id)
    assert drill.why_pt == pending.why_pt
    refreshed = await session.get(Activity, pending.id)
    assert refreshed is not None
    assert refreshed.status == "pending"
    assert refreshed.due_on == DAY
    assert await count_activities(session) == len(bundle.document.items)


async def test_the_human_day_gets_the_offline_friction_item(session: AsyncSession) -> None:
    thursday = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)

    with frozen_time(thursday):
        bundle = await planner_service.load_today(session, USER, use_llm=False)
    output = next(
        item for item in bundle.document.items if item.strand == "output"
    )

    assert output.mode == "human"
    assert "Episoden" in output.title
    assert "fricção humana" in output.why_pt
    assert bundle.document.inputs.human_day is True


async def test_the_last_432_round_feeds_the_topic_interleaving(
    session: AsyncSession,
) -> None:
    await make_voice_session(
        session,
        kind="four_three_two",
        started_at=NOW - timedelta(days=1),
        minutes=12,
    )
    previous = (
        await session.execute(
            select(VoiceSession).where(VoiceSession.user_id == USER)
        )
    ).scalar_one()
    previous.scenario = "revisão de incidente"
    await session.flush()

    with frozen_time(NOW):
        bundle = await planner_service.load_today(session, USER, use_llm=False)
    four = next(item for item in bundle.document.items if item.strand == "fluency")

    assert bundle.document.inputs.recent_sessions == 1
    assert four.topic != "revisão de incidente"
    assert "A rodada anterior foi sobre revisão de incidente" in four.why_pt


# --------------------------------------------------------------------------- #
# Adherence and streak
# --------------------------------------------------------------------------- #
async def test_adherence_comes_from_sessions_games_and_completed_activities(
    session: AsyncSession,
) -> None:
    day = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    await make_voice_session(session, kind="four_three_two", started_at=day, minutes=10)
    await make_voice_session(
        session, kind="roleplay", started_at=day + timedelta(hours=1), minutes=15
    )
    game = WordGameSession(
        user_id=USER,
        mode="endless",
        started_at=day + timedelta(hours=2),
        ended_at=day + timedelta(hours=2, minutes=6),
        words_seen=6,
    )
    session.add(game)
    await make_activity(
        session,
        type="mining",
        strand="input",
        status="done",
        estimated_minutes=5,
        completed_at=day + timedelta(hours=3),
        user=USER,
    )
    await session.flush()

    record = await planner_adherence.day_record(
        session, USER, day.date(), now=datetime(2026, 12, 2, 8, 0, tzinfo=UTC)
    )

    assert record.minutes == {"input": 5.0, "study": 6.0, "fluency": 10.0, "output": 15.0}
    assert record.total_minutes == 36.0
    assert record.sources == {"voice_sessions": 2, "word_game": 1, "activities": 1}


async def test_a_completed_session_backed_activity_is_not_counted_twice(
    session: AsyncSession,
) -> None:
    day = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    await make_voice_session(session, kind="four_three_two", started_at=day, minutes=10)
    await make_activity(
        session,
        type="four_three_two",
        strand="fluency",
        status="done",
        estimated_minutes=15,
        completed_at=day + timedelta(minutes=10),
    )

    record = await planner_adherence.day_record(session, USER, day.date())

    assert record.minutes["fluency"] == 10.0


async def test_the_weekly_metric_flags_the_strand_outside_the_tolerance(
    session: AsyncSession,
) -> None:
    monday = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
    for offset in range(3):
        await make_activity(
            session,
            type="mining",
            strand="input",
            status="done",
            estimated_minutes=5,
            completed_at=monday + timedelta(hours=offset),
        )
    await session.flush()

    week = await planner_adherence.week_adherence(
        session,
        USER,
        day=monday.date(),
        config=planner_service.load_plan_config(),
        now=datetime(2026, 11, 30, 20, 0, tzinfo=UTC),
    )

    assert week.week_start == date(2026, 11, 30)
    assert week.by_strand["input"].minutes == 15.0
    assert week.by_strand["input"].on_target is False
    assert week.by_strand["study"].on_target is False
    assert week.on_target is False
    assert week.adherence_pct == 25.0  # 15 of the 60 expected minutes of one day
    assert week.days_elapsed == 1


async def test_a_completed_week_is_balanced_inside_the_tolerance(
    session: AsyncSession,
) -> None:
    monday = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
    kinds = ("mining", "four_three_two", "roleplay", "review")
    for offset, kind in enumerate(kinds):
        if kind == "mining":
            await make_activity(
                session,
                type="mining",
                strand="input",
                status="done",
                estimated_minutes=15,
                completed_at=monday + timedelta(hours=offset),
            )
        else:
            await make_voice_session(
                session,
                kind=kind,
                started_at=monday + timedelta(hours=offset),
                minutes=15,
            )
    await session.flush()

    week = await planner_adherence.week_adherence(
        session,
        USER,
        day=monday.date(),
        config=planner_service.load_plan_config(),
        now=datetime(2026, 11, 30, 23, 0, tzinfo=UTC),
    )

    assert week.total_minutes == 60.0
    assert week.on_target is True
    assert week.adherence_pct == 100.0


async def test_the_streak_counts_consecutive_days_of_real_practice(
    session: AsyncSession,
) -> None:
    for offset in range(3):
        await make_voice_session(
            session,
            started_at=datetime(2026, 11, 30 + 0, 9, 0, tzinfo=UTC)
            + timedelta(days=offset),
            minutes=10,
        )
    await session.flush()

    streak = await planner_adherence.streak(
        session, USER, day=date(2026, 12, 2), now=NOW
    )

    assert streak.current_days == 3
    assert streak.best_days == 3


# --------------------------------------------------------------------------- #
# Completion
# --------------------------------------------------------------------------- #
async def test_completing_an_activity_records_the_real_minutes(session: AsyncSession) -> None:
    with frozen_time(NOW):
        bundle = await planner_service.load_today(session, USER, use_llm=False)
    mining = next(item for item in bundle.document.items if item.slot_id == "input-mining")

    row, updated = await planner_service.complete_activity(
        session,
        USER,
        uuid.UUID(str(mining.activity_id)),
        minutes_spent=7,
        now=NOW + timedelta(hours=1),
    )
    assert updated is True
    assert row.status == "done"
    assert row.result_json["minutes_spent"] == 7

    plan_row = await session.get(DailyPlan, (USER, DAY))
    assert plan_row is not None
    assert plan_row.adherence_json["day"] == DAY.isoformat()
    assert plan_row.adherence_json["minutes"]["input"] == 7.0

    _, again = await planner_service.complete_activity(
        session, USER, row.id, minutes_spent=99, now=NOW + timedelta(hours=2)
    )
    assert again is False
    refreshed = await session.get(DailyPlan, (USER, DAY))
    assert refreshed is not None
    assert refreshed.adherence_json["minutes"]["input"] == 7.0


async def test_completing_another_learners_activity_is_not_found(session: AsyncSession) -> None:
    foreign = await make_activity(session, user=OTHER_USER)

    with pytest.raises(planner_service.ActivityNotFoundError):
        await planner_service.complete_activity(session, USER, foreign.id)
    with pytest.raises(planner_service.ActivityNotFoundError):
        await planner_service.complete_activity(session, USER, uuid.uuid4())


# --------------------------------------------------------------------------- #
# Appendix A.5
# --------------------------------------------------------------------------- #
async def test_the_llm_choices_are_applied_and_their_usage_is_recorded(
    session: AsyncSession,
) -> None:
    router = FakeRouter()
    router.queue_structured(
        "voice_fast",
        {
            "items": [
                {
                    "slot_id": "input-mining",
                    "option_id": "mining:protocol",
                    "why_pt": "Fila de entrada com dois cards vencidos para minerar com contexto.",
                }
            ]
        },
    )

    with frozen_time(NOW):
        bundle = await planner_service.load_today(
            session, USER, use_llm=True, router=router
        )

    assert bundle.document.origin == "llm"
    mining = next(item for item in bundle.document.items if item.slot_id == "input-mining")
    assert mining.why_pt == "Fila de entrada com dois cards vencidos para minerar com contexto."
    assert bundle.document.model == "fake/voice_fast"
    assert bundle.document.prompt_sha256

    usage = (
        await session.execute(select(ProviderUsage).where(ProviderUsage.profile == "voice_fast"))
    ).scalars().all()
    assert len(usage) >= 1
    assert all(row.meta["day"] == DAY.isoformat() for row in usage)


async def test_an_invalid_a5_answer_falls_back_to_the_deterministic_plan(
    session: AsyncSession,
) -> None:
    router = FakeRouter()
    router.queue_structured(
        "voice_fast",
        {"items": [{"slot_id": "input-mining", "option_id": "invented"}]},
    )

    with frozen_time(NOW):
        bundle = await planner_service.load_today(
            session, USER, use_llm=True, router=router
        )

    assert bundle.document.origin == "deterministic"
    assert bundle.document.model is None
    assert all(item.why_pt for item in bundle.document.items)


async def test_a_provider_failure_does_not_fail_the_day(session: AsyncSession) -> None:
    router = FakeRouter()
    router.queue_failure("voice_fast", RuntimeError("provider down"))

    with frozen_time(NOW):
        bundle = await planner_service.load_today(
            session, USER, use_llm=True, router=router
        )

    assert bundle.document.origin == "deterministic"
    assert len(bundle.document.items) == 5


# --------------------------------------------------------------------------- #
# HTTP surface
# --------------------------------------------------------------------------- #
def _app(*, override_user: bool = True) -> FastAPI:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("plan",)))
    if override_user:
        application.dependency_overrides[current_user] = lambda: CurrentUser(id=USER)
    return application


def _client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=_app())
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def _patch_scope(
    monkeypatch: pytest.MonkeyPatch, session: AsyncSession
) -> None:
    @asynccontextmanager
    async def scope() -> Any:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    monkeypatch.setattr(plan_api, "session_scope", scope)


async def test_http_plan_today_answers_the_v1_blocks_and_the_v2_plan(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_scope(monkeypatch, session)
    await make_node(session)
    await make_word(session, term="deadline", due_at=NOW - timedelta(hours=1))
    await session.commit()

    with frozen_time(NOW):
        async with _client() as client:
            response = await client.get("/api/ext/plan/today")

    assert response.status_code == 200
    payload = response.json()
    assert payload["day"] == DAY.isoformat()
    assert payload["plan_minutes"] == 60
    assert payload["minutes"] == 420  # weekly target total of T4.4's contract
    assert payload["total_minutes"] == 420
    assert payload["tolerance_pp"] == 5.0
    assert set(payload["strands"]) == {"input", "study", "fluency", "output"}
    assert all(row["target_minutes"] == 105.0 for row in payload["strands"].values())
    assert all("on_target" in row for row in payload["strands"].values())
    assert payload["streak"] == {"current_days": 0, "best_days": 0}

    plan = payload["plan"]
    assert plan["source"] == "deterministic"
    assert [item["slot_id"] for item in plan["items"]] == [
        "input-mining",
        "study-shadowing",
        "study-word-game",
        "fluency-432",
        "output-friction",
    ]
    assert all(item["why_pt"] for item in plan["items"])
    assert all(item["source"]["kind"] for item in plan["items"])
    assert plan["budget"]["input"]["minutes"] == 15
    assert sum(item["minutes"] for item in plan["items"]) == 60

    activities = payload["activities"]
    assert len(activities) == len(plan["items"])
    assert all(row["status"] == "pending" for row in activities)
    assert {str(row["id"]) for row in activities} == {
        str(item["activity_id"]) for item in plan["items"]
    }

    adherence = payload["adherence"]
    assert adherence["week_start"] == "2026-11-30"
    assert adherence["week_end"] == "2026-12-06"
    assert adherence["days_elapsed"] == 3
    assert adherence["planned_minutes"] == 60
    assert set(adherence["by_strand"]) == {"input", "study", "fluency", "output"}
    assert len(adherence["days"]) == 7


async def test_http_plan_today_does_not_regenerate_the_day(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_scope(monkeypatch, session)
    with frozen_time(NOW):
        async with _client() as client:
            first = await client.get("/api/ext/plan/today")
            second = await client.get("/api/ext/plan/today")

    assert first.status_code == second.status_code == 200
    assert first.json()["generated_at"] == second.json()["generated_at"]
    assert len(first.json()["activities"]) == len(second.json()["activities"])
    assert await count_activities(session) == len(first.json()["activities"])


async def test_http_plan_today_keeps_the_jwt_dependency() -> None:
    transport = httpx.ASGITransport(app=_app(override_user=False))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        missing = await client.get("/api/ext/plan/today")
        unverified = await client.get(
            "/api/ext/plan/today", headers={"Authorization": "Bearer header.claims.signature"}
        )

    assert missing.status_code == 401
    assert unverified.status_code == 401


async def test_http_adherence_snaps_to_the_monday_of_the_week(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_scope(monkeypatch, session)
    wednesday = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
    await make_voice_session(session, started_at=wednesday, minutes=15)
    await session.commit()

    with frozen_time(wednesday + timedelta(hours=2)):
        async with _client() as client:
            response = await client.get(
                "/api/ext/plan/adherence", params={"week_start": "2026-12-02"}
            )

    assert response.status_code == 200
    payload = response.json()
    assert payload["week_start"] == "2026-11-30"
    assert payload["by_strand"]["fluency"]["minutes"] == 15.0
    assert payload["total_minutes"] == 15.0
    # Wednesday of the week: three of the seven days have elapsed.
    assert payload["days_elapsed"] == 3
    assert payload["adherence_pct"] == 8.3


async def test_http_complete_activity(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_scope(monkeypatch, session)
    with frozen_time(NOW):
        async with _client() as client:
            plan_response = await client.get("/api/ext/plan/today")
            mining = next(
                row
                for row in plan_response.json()["activities"]
                if row["strand"] == "input"
            )
            activity_id = mining["id"]
            completed = await client.post(
                f"/api/ext/activities/{activity_id}/complete", json={"minutes_spent": 7}
            )
            again = await client.post(f"/api/ext/activities/{activity_id}/complete", json={})
            missing = await client.post(
                f"/api/ext/activities/{uuid.uuid4()}/complete", json={}
            )
            invalid = await client.post(
                f"/api/ext/activities/{activity_id}/complete", json={"minutes_spent": -1}
            )
            foreign = await client.post(
                f"/api/ext/activities/{uuid.uuid4()}/complete", json={"extra": 1}
            )

    assert completed.status_code == 200
    body = completed.json()
    assert body["status"] == "done"
    assert body["updated"] is True
    assert body["minutes_spent"] == 7
    assert body["day"] == DAY.isoformat()
    assert body["adherence"]["minutes"]["input"] == 7.0

    assert again.status_code == 200
    assert again.json()["updated"] is False
    assert missing.status_code == 404
    assert invalid.status_code == 422
    assert foreign.status_code == 422  # extra fields are rejected before the lookup
