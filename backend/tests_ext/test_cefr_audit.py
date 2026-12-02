"""Tests of the monthly multimodal CEFR audit (ROADMAP §7 T8.2, Appendix A.6).

Offline only: SQLite ``ep`` schema, a scripted router (no network, no keys) and a
frozen clock.  The suite covers the acceptance criteria of the task:

* evidence assembly: up to three recordings of the month, the measured metrics,
  the acoustic overalls and the weekly snapshots — never anything outside the
  month;
* prompt assembly from the canonical Appendix A.6 file plus the monthly
  addendum, and the structured schemas (citations + four-week plan);
* citation validation: a band without a verbatim span of a real month utterance
  is dropped and the audit is refused;
* the panel (N examiner calls) and the separate judge call, with the fusion text
  stored in ``ep.cefr_snapshots.fusion_audit_md``;
* idempotency per month (the marker inside the text), the gate (disabled,
  offline, month in progress, not enough evidence) and the worker seam.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import func, select

REPO_ROOT = Path(__file__).resolve().parents[2]
ROUTER_PACKAGE = REPO_ROOT / "packages" / "llm_router"
if str(ROUTER_PACKAGE) not in sys.path:
    sys.path.insert(0, str(ROUTER_PACKAGE))

from app.ext.cefr import audit  # noqa: E402
from app.ext.cefr import snapshot as weekly  # noqa: E402
from app.ext.core import config as ext_config  # noqa: E402
from app.ext.db import repo  # noqa: E402
from app.ext.db.models import CefrSnapshot, ProviderUsage, Utterance, VoiceSession  # noqa: E402
from app.ext.events import Envelope  # noqa: E402
from app.ext.workers.__main__ import GROUPS  # noqa: E402
from llm_router import FakeRouter, Usage  # noqa: E402
from tests_ext.conftest import install_fork_capt_flags  # noqa: E402


@pytest.fixture(autouse=True)
def fork_capt_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    """The monthly acoustic evidence is fork CAPT (canonical: CAPT disabled)."""
    install_fork_capt_flags(monkeypatch)

MONTH = date(2026, 11, 1)  # November 2026 (ends on 30 Nov)
NOW = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)  # the month is closed
USER = 7
OTHER_USER = 8
IN_MONTH = datetime(2026, 11, 18, 20, 0, tzinfo=UTC)
IN_MONTH_LATER = datetime(2026, 11, 24, 20, 0, tzinfo=UTC)
OUTSIDE = datetime(2026, 10, 20, 20, 0, tzinfo=UTC)
VERBATIM = "we need to ship the build to the client before the demo"
SECOND = "honestly I have been struggling with the deadline pressure here"
THIRD = "the meeting was about the new roadmap and the hiring plan"
PROFILE = "diagnostic_frontier"


# --------------------------------------------------------------------------- #
# Fixtures and builders
# --------------------------------------------------------------------------- #
def flags_with(**blocks: Any) -> dict[str, Any]:
    """A minimal ``flags.yaml`` document with the given top-level blocks."""
    return {"active_profile": "elite", **blocks}


def patch_flags(monkeypatch: pytest.MonkeyPatch, data: dict[str, Any]) -> None:
    """Pin ``ext_config.flags`` for the duration of one test."""
    payload = dict(data)

    def fake_flags() -> dict[str, Any]:
        return payload

    fake_flags.cache_clear = lambda: None  # type: ignore[attr-defined]
    monkeypatch.setattr(ext_config, "flags", fake_flags)


def fixed_scope(session: Any) -> Any:
    """A transaction context over the test session (no commit of its own)."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        yield session

    return scope


def committing_scope(session: Any) -> Any:
    """A ``session_scope`` stand-in for the worker (commits like production)."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    return scope


async def make_voice(
    session: Any, *, user_id: int = USER, at: datetime = IN_MONTH
) -> VoiceSession:
    return await repo.create_voice_session(
        session, user_id=user_id, kind="conversation", started_at=at
    )


async def add_turn(
    session: Any,
    voice: VoiceSession,
    turn_index: int,
    *,
    user_id: int = USER,
    verbatim: str = VERBATIM,
    words: int | None = None,
    fillers: int = 1,
    duration_ms: int = 4000,
    wpm: float | None = 120.0,
    mean_length_run: float | None = 8.0,
    azure: dict[str, Any] | None = None,
    at: datetime = IN_MONTH,
) -> Utterance:
    """One learner turn with the measured metrics the audit reads."""
    counted = len(verbatim.split()) if words is None else words
    words_json: dict[str, Any] = {
        "metrics": {
            "words": counted,
            "fillers": fillers,
            "duration_ms": float(duration_ms),
            "wpm": wpm,
            "mean_length_run": mean_length_run,
        }
    }
    return await repo.append_utterance(
        session,
        session_id=voice.id,
        user_id=user_id,
        turn_index=turn_index,
        speaker="learner",
        duration_ms=duration_ms,
        transcript_verbatim=verbatim,
        words_json=words_json,
        filler_count=fillers,
        wpm=wpm,
        mean_length_run=mean_length_run,
        azure_capt_json=azure,
        created_at=at,
    )


def azure_evidence(utterance_id: str) -> dict[str, Any]:
    """A canonical ``acoustic_evidence`` payload measured by Azure (T5.1)."""
    return {
        "engine": "azure",
        "utterance_id": utterance_id,
        "mode": "spontaneous",
        "reference_text": VERBATIM,
        "audio_duration_ms": 4000,
        "overall": {
            "accuracy_score": 88.0,
            "fluency_score": 82.0,
            "completeness_score": 95.0,
            "prosody_score": 80.0,
            "pron_score": 85.0,
            "cefr_score": None,
            "expected_score": None,
        },
        "words": [],
        "deviations": [],
    }


async def add_snapshot(session: Any, *, week: date = date(2026, 11, 23), user_id: int = USER) -> CefrSnapshot:
    return await repo.upsert_cefr_snapshot(
        session,
        user_id=user_id,
        week_start=week,
        source="rubric",
        cefr_pron="B2",
        cefr_fluency="B2",
        cefr_grammar="B1",
        cefr_vocab="B2",
        cefr_coherence="B2",
        pb_interference_index=3.5,
        filler_rate_per_100w=4.2,
        wpm=118.0,
        mean_length_run=7.6,
    )


class ScriptedRouter:
    """Deterministic router: one queued answer per ``schema_name`` call."""

    def __init__(self, *, examiner: Sequence[Mapping[str, Any]], judge: Mapping[str, Any]) -> None:
        self.examiner = list(examiner)
        self.judge = dict(judge)
        self.calls: list[tuple[str, str]] = []

    async def structured(
        self,
        profile: str,
        messages: Sequence[Any],
        schema: dict[str, Any],
        *,
        schema_name: str = "output",
        session_id: str | None = None,
        max_retries: int = 1,
        **kwargs: Any,
    ) -> Any:
        self.calls.append((profile, schema_name))
        if schema_name == audit.JUDGE_SCHEMA_NAME:
            data = dict(self.judge)
        else:
            if not self.examiner:
                raise AssertionError("the panel was called more times than expected")
            data = dict(self.examiner.pop(0))
        usage = Usage(
            provider="openrouter",
            model=f"scripted/{profile}",
            profile=profile,
            tokens_in=10,
            tokens_out=5,
            cost_usd=0.01,
        )
        return SimpleNamespace(data=data, usage=usage)


def examiner_payload(
    evidence: audit.AuditEvidence,
    *,
    band: str = "B2",
    quote: str | None = None,
) -> dict[str, Any]:
    """A valid examiner answer: every criterion anchored on a real turn."""
    sample = next(iter(evidence.utterance_index().values()))
    anchor = quote if quote is not None else " ".join(sample.verbatim.split(" ")[:3])
    criteria = {
        criterion: {
            "band": band,
            "citations": [{"utterance_id": sample.utterance_id, "quote": anchor}],
        }
        for criterion in audit.AUDIT_CRITERIA
    }
    return {"criteria": criteria, "priorities": ["p1", "p2", "p3"]}


def judge_payload(evidence: audit.AuditEvidence) -> dict[str, Any]:
    """A valid judge answer: final bands, one disagreement and the 4-week plan."""
    sample = next(iter(evidence.utterance_index().values()))
    anchor = " ".join(sample.verbatim.split(" ")[:3])
    final = {
        criterion: {
            "band": "C1",
            "citations": [{"utterance_id": sample.utterance_id, "quote": anchor}],
        }
        for criterion in audit.AUDIT_CRITERIA
    }
    return {
        "final_bands": final,
        "disagreements": [
            {"criterion": "fluency", "bands": ["B2", "C2"], "note": "divergência de duas bandas"}
        ],
        "four_week_plan": [
            {"week": week, "focus_pt": f"foco da semana {week}"} for week in (1, 2, 3, 4)
        ],
        "summary_pt": "O mês consolidou o B2; a fluência é o eixo a atacar.",
    }


async def month_evidence(session: Any, *, user_id: int = USER) -> audit.AuditEvidence:
    """A month with three recordings and the newest weekly snapshot."""
    first = await make_voice(session, user_id=user_id, at=IN_MONTH)
    turn = await add_turn(session, first, 1, user_id=user_id)
    turn.azure_capt_json = azure_evidence(str(turn.id))
    await session.flush()
    await add_turn(session, first, 2, user_id=user_id, verbatim=SECOND)
    await add_turn(session, first, 3, user_id=user_id, verbatim=THIRD)
    second = await make_voice(session, user_id=user_id, at=IN_MONTH_LATER)
    await add_turn(session, second, 1, user_id=user_id, verbatim=SECOND)
    await add_turn(session, second, 2, user_id=user_id, verbatim=THIRD)
    await add_turn(session, second, 3, user_id=user_id, verbatim=VERBATIM)
    outside = await make_voice(session, user_id=user_id, at=OUTSIDE)
    await add_turn(session, outside, 1, user_id=user_id, verbatim=THIRD, at=OUTSIDE)
    await add_snapshot(session, user_id=user_id)
    return await audit.load_month_evidence(
        session, user_id, MONTH, config=audit.AuditConfig()
    )


def config_with(**overrides: Any) -> audit.AuditConfig:
    """The default audit configuration with explicit overrides."""
    return audit.AuditConfig(**overrides)


# --------------------------------------------------------------------------- #
# Calendar and configuration
# --------------------------------------------------------------------------- #
def test_parse_month_defaults_to_the_previous_month() -> None:
    assert audit.parse_month(None, today=date(2026, 12, 2)) == date(2026, 11, 1)
    assert audit.parse_month(None, today=date(2026, 1, 15)) == date(2025, 12, 1)


def test_parse_month_accepts_iso_strings_and_dates() -> None:
    assert audit.parse_month("2026-11") == date(2026, 11, 1)
    assert audit.parse_month("2026-11-18") == date(2026, 11, 1)
    assert audit.parse_month(date(2026, 11, 18)) == date(2026, 11, 1)
    assert audit.parse_month(datetime(2026, 11, 18, 12, tzinfo=UTC)) == date(2026, 11, 1)


def test_parse_month_rejects_garbage() -> None:
    with pytest.raises(audit.AuditConfigError):
        audit.parse_month("November")
    with pytest.raises(audit.AuditConfigError):
        audit.parse_month("2026-13")


def test_month_helpers_are_consistent() -> None:
    assert audit.month_key(MONTH) == "2026-11"
    assert audit.month_end(MONTH) == date(2026, 12, 1)
    assert audit.month_start_of(date(2026, 11, 18)) == MONTH
    assert audit.previous_month(date(2026, 1, 1)) == date(2025, 12, 1)
    start, end = audit.month_window(MONTH)
    assert start == datetime(2026, 11, 1, tzinfo=UTC)
    assert end == datetime(2026, 12, 1, tzinfo=UTC)


def test_month_week_starts_include_the_weeks_that_intersect_the_month() -> None:
    weeks = audit.month_week_starts(MONTH)
    assert weeks[0] == weekly.week_start_of(MONTH)  # 2026-10-26
    assert weeks[-1] == date(2026, 11, 30)
    assert all(day.weekday() == 0 for day in weeks)


def test_month_is_complete_only_after_the_month_closed() -> None:
    assert audit.month_is_complete(MONTH, now=NOW) is True
    assert audit.month_is_complete(MONTH, now=datetime(2026, 11, 30, 12, tzinfo=UTC)) is False


def test_load_audit_config_falls_back_to_the_documented_defaults() -> None:
    config = audit.load_audit_config(flags_with())
    assert config.enabled is True
    assert config.require_provider is True
    assert config.panel_profiles == (PROFILE,)
    assert config.judge_profile == PROFILE
    assert config.target_sessions == 3


def test_load_audit_config_reads_the_flags_block() -> None:
    config = audit.load_audit_config(
        flags_with(
            cefr={
                "audit": {
                    "enabled": False,
                    "require_provider": False,
                    "panel_profiles": [PROFILE, "voice_nuance"],
                    "judge_profile": "voice_nuance",
                    "target_sessions": 2,
                    "min_sessions": 2,
                    "min_spoken_words": 20,
                }
            }
        )
    )
    assert config.enabled is False
    assert config.require_provider is False
    assert config.panel_profiles == (PROFILE, "voice_nuance")
    assert config.judge_profile == "voice_nuance"
    assert config.target_sessions == 2
    assert config.min_sessions == 2
    assert config.min_spoken_words == 20


def test_load_audit_config_rejects_malformed_values() -> None:
    with pytest.raises(audit.AuditConfigError):
        audit.load_audit_config(flags_with(cefr={"audit": {"enabled": "yes"}}))
    with pytest.raises(audit.AuditConfigError):
        audit.load_audit_config(flags_with(cefr={"audit": {"panel_profiles": []}}))
    with pytest.raises(audit.AuditConfigError):
        audit.load_audit_config(flags_with(cefr={"audit": []}))
    with pytest.raises(audit.AuditConfigError):
        audit.load_audit_config(flags_with(cefr={"audit": {"target_sessions": 0}}))


# --------------------------------------------------------------------------- #
# Evidence assembly
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_month_evidence_groups_turns_by_session_and_keeps_the_three_biggest(session: Any) -> None:
    for index, at in enumerate((IN_MONTH, IN_MONTH, IN_MONTH_LATER)):
        voice = await make_voice(session, at=at)
        for turn in range(index + 1):
            await add_turn(session, voice, turn, verbatim=VERBATIM, at=at)
    evidence = await audit.load_month_evidence(session, USER, MONTH)
    assert len(evidence.sessions) == 3
    assert evidence.spoken_words == sum(
        len(VERBATIM.split()) * (index + 1) for index in range(3)
    )
    assert all(item.samples for item in evidence.sessions)


@pytest.mark.asyncio
async def test_month_evidence_ignores_turns_outside_the_month(session: Any) -> None:
    voice = await make_voice(session, at=IN_MONTH)
    await add_turn(session, voice, 1)
    outside = await make_voice(session, at=OUTSIDE)
    await add_turn(session, outside, 1, verbatim=THIRD, at=OUTSIDE)
    evidence = await audit.load_month_evidence(session, USER, MONTH)
    assert len(evidence.utterance_index()) == 1
    assert THIRD not in {sample.verbatim for sample in evidence.utterance_index().values()}


@pytest.mark.asyncio
async def test_month_evidence_without_turns_is_empty(session: Any) -> None:
    evidence = await audit.load_month_evidence(session, USER, MONTH)
    assert evidence.has_evidence is False
    assert evidence.sessions == ()
    assert evidence.prompt_payload(config=audit.AuditConfig())["sessions"] == []


@pytest.mark.asyncio
async def test_month_evidence_reads_the_measured_acoustics(session: Any) -> None:
    voice = await make_voice(session)
    turn = await add_turn(session, voice, 1)
    turn.azure_capt_json = azure_evidence(str(turn.id))
    await session.flush()
    evidence = await audit.load_month_evidence(session, USER, MONTH)
    sample = next(iter(evidence.utterance_index().values()))
    assert sample.acoustic["accuracy_score"] == 88.0
    assert evidence.acoustic["accuracy_score"] == 88.0
    assert sample.as_prompt_dict(max_chars=240)["acoustic"]["accuracy_score"] == 88.0


@pytest.mark.asyncio
async def test_month_evidence_caps_the_utterances_of_each_recording(session: Any) -> None:
    voice = await make_voice(session)
    for turn in range(12):
        await add_turn(session, voice, turn, verbatim=f"turn {turn} of the recording")
    evidence = await audit.load_month_evidence(
        session, USER, MONTH, config=config_with(max_utterances_per_session=4)
    )
    payload = evidence.prompt_payload(config=config_with(max_utterances_per_session=4))
    assert len(payload["sessions"][0]["utterances"]) == 4
    assert len(evidence.utterance_index()) == 12


@pytest.mark.asyncio
async def test_month_evidence_measures_wpm_mlr_and_fillers(session: Any) -> None:
    voice = await make_voice(session)
    await add_turn(session, voice, 1, verbatim="one two three four", words=4, fillers=1, duration_ms=2000)
    await add_turn(session, voice, 2, verbatim="five six seven eight", words=4, fillers=0, duration_ms=2000)
    evidence = await audit.load_month_evidence(session, USER, MONTH)
    assert evidence.spoken_words == 8
    assert evidence.filler_rate_per_100w == 12.5
    assert evidence.wpm == pytest.approx(120.0)
    assert evidence.duration_ms == 4000


@pytest.mark.asyncio
async def test_month_evidence_reads_the_weekly_snapshots_of_the_month(session: Any) -> None:
    await add_snapshot(session)
    await add_snapshot(session, week=date(2026, 10, 26))
    evidence = await audit.load_month_evidence(session, USER, MONTH)
    assert [snapshot.week_start for snapshot in evidence.snapshots] == [date(2026, 10, 26), date(2026, 11, 23)]
    assert evidence.snapshots[-1].cefr_pron == "B2"


# --------------------------------------------------------------------------- #
# Prompts and schemas
# --------------------------------------------------------------------------- #
def test_audit_prompt_is_the_canonical_appendix_plus_the_addendum() -> None:
    prompt = audit.default_audit_prompt()
    assert prompt.startswith(ext_config.read_prompt(audit.CEFR_PROMPT).rstrip())
    assert "MONTHLY AUDIT ADDENDUM" in prompt
    assert "JUDGE (separate call)" in prompt  # the canonical A.6 text is untouched
    judge = audit.default_judge_prompt()
    assert "JUDGE ADDENDUM" in judge


@pytest.mark.asyncio
async def test_build_audit_messages_carries_the_turn_evidence(session: Any) -> None:
    evidence = await month_evidence(session)
    messages = audit.build_audit_messages(evidence)
    assert len(messages) == 2
    assert messages[0].role == "system"
    assert "MONTHLY AUDIT ADDENDUM" in messages[0].content
    assert "utterance_id" in messages[1].content
    assert evidence.sessions[0].session_id in messages[1].content


@pytest.mark.asyncio
async def test_build_judge_messages_include_the_panel_verdicts(session: Any) -> None:
    evidence = await month_evidence(session)
    verdict = audit.ExaminerVerdict(
        profile=PROFILE,
        bands={criterion: "B2" for criterion in audit.AUDIT_CRITERIA},
    )
    messages = audit.build_judge_messages(evidence, [verdict])
    assert "JUDGE ADDENDUM" in messages[0].content
    assert PROFILE in messages[1].content
    assert "examiners" in messages[1].content


def test_schemas_require_a_citation_per_criterion_and_the_four_week_plan() -> None:
    criteria = audit.AUDIT_SCHEMA["properties"]["criteria"]
    assert set(criteria["required"]) == set(audit.AUDIT_CRITERIA)
    for criterion in audit.AUDIT_CRITERIA:
        assert criteria["properties"][criterion]["required"] == ["band", "citations"]
    judge = audit.JUDGE_SCHEMA["properties"]
    assert judge["four_week_plan"]["minItems"] == 4
    assert judge["four_week_plan"]["maxItems"] == 4
    assert "disagreements" in judge


# --------------------------------------------------------------------------- #
# Citation validation and fusion
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_validate_examiner_keeps_only_anchored_bands(session: Any) -> None:
    evidence = await month_evidence(session)
    verdict = audit.validate_examiner(examiner_payload(evidence), evidence)
    assert verdict.bands == {criterion: "B2" for criterion in audit.AUDIT_CRITERIA}
    assert all(verdict.citations[criterion] for criterion in audit.AUDIT_CRITERIA)
    assert verdict.dropped == ()
    assert verdict.priorities == ("p1", "p2", "p3")


@pytest.mark.asyncio
async def test_validate_examiner_drops_an_invented_quote_or_unknown_turn(session: Any) -> None:
    evidence = await month_evidence(session)
    sample = next(iter(evidence.utterance_index().values()))
    payload = examiner_payload(evidence)
    payload["criteria"]["fluency"] = {
        "band": "C1",
        "citations": [{"utterance_id": sample.utterance_id, "quote": "isto nunca foi dito"}],
    }
    payload["criteria"]["range"] = {
        "band": "C1",
        "citations": [{"utterance_id": "00000000-0000-0000-0000-000000000000", "quote": "x"}],
    }
    verdict = audit.validate_examiner(payload, evidence)
    assert "fluency" not in verdict.bands
    assert "range" not in verdict.bands
    assert set(verdict.dropped) == {"fluency", "range"}


@pytest.mark.asyncio
async def test_validate_examiner_accepts_an_explicit_insufficient_band(session: Any) -> None:
    evidence = await month_evidence(session)
    payload = examiner_payload(evidence)
    payload["criteria"]["interaction"] = {"band": "insufficient", "citations": []}
    verdict = audit.validate_examiner(payload, evidence)
    assert verdict.bands["interaction"] == "insufficient"
    assert "interaction" not in verdict.dropped


@pytest.mark.asyncio
async def test_validate_fusion_requires_a_citation_per_final_criterion(session: Any) -> None:
    evidence = await month_evidence(session)
    payload = judge_payload(evidence)
    del payload["final_bands"]["interaction"]
    with pytest.raises(audit.InsufficientAuditEvidenceError) as error:
        audit.validate_fusion(payload, evidence, [])
    assert error.value.missing == ("interaction",)


@pytest.mark.asyncio
async def test_validate_fusion_requires_the_four_week_plan(session: Any) -> None:
    evidence = await month_evidence(session)
    payload = judge_payload(evidence)
    payload["four_week_plan"] = payload["four_week_plan"][:2]
    with pytest.raises(audit.InsufficientAuditEvidenceError) as error:
        audit.validate_fusion(payload, evidence, [])
    assert "four_week_plan" in error.value.missing


@pytest.mark.asyncio
async def test_validate_fusion_normalises_the_disagreements_and_plan(session: Any) -> None:
    evidence = await month_evidence(session)
    fusion = audit.validate_fusion(judge_payload(evidence), evidence, [])
    assert fusion.bands == {criterion: "C1" for criterion in audit.AUDIT_CRITERIA}
    assert fusion.disagreements[0]["criterion"] == "fluency"
    assert [item["week"] for item in fusion.four_week_plan] == [1, 2, 3, 4]
    assert fusion.summary_pt.startswith("O mês consolidou")


# --------------------------------------------------------------------------- #
# Panel, judge and storage
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_assess_month_calls_every_panel_profile(session: Any) -> None:
    evidence = await month_evidence(session)
    router = ScriptedRouter(
        examiner=[examiner_payload(evidence), examiner_payload(evidence, band="C1")],
        judge=judge_payload(evidence),
    )
    config = config_with(panel_profiles=(PROFILE, "voice_nuance"))
    verdicts = await audit.assess_month(evidence, router=router, config=config)
    assert [verdict.profile for verdict in verdicts] == [PROFILE, "voice_nuance"]
    assert [call[0] for call in router.calls] == [PROFILE, "voice_nuance"]


@pytest.mark.asyncio
async def test_judge_runs_in_a_separate_call_and_profile(session: Any) -> None:
    evidence = await month_evidence(session)
    router = ScriptedRouter(
        examiner=[examiner_payload(evidence)], judge=judge_payload(evidence)
    )
    verdicts = await audit.assess_month(evidence, router=router)
    fusion = await audit.judge_verdicts(evidence, verdicts, router=router)
    assert fusion.summary_pt
    schemas = [call[1] for call in router.calls]
    assert schemas == [audit.SCHEMA_NAME, audit.JUDGE_SCHEMA_NAME]


@pytest.mark.asyncio
async def test_audit_user_month_writes_the_fusion_text(session: Any) -> None:
    evidence = await month_evidence(session)
    router = ScriptedRouter(
        examiner=[examiner_payload(evidence)], judge=judge_payload(evidence)
    )
    outcome = await audit.audit_user_month(
        session, USER, MONTH, router=router, now=NOW
    )
    assert outcome.audited is True
    assert outcome.reason == "written"
    assert outcome.snapshot_week_start == date(2026, 11, 23)
    row = (
        await session.execute(
            select(CefrSnapshot).where(
                CefrSnapshot.user_id == USER,
                CefrSnapshot.week_start == date(2026, 11, 23),
            )
        )
    ).scalar_one()
    text = str(row.fusion_audit_md)
    assert audit.audit_marker(MONTH) in text
    assert "Auditoria CEFR · 2026-11" in text
    assert "Bandas finais" in text
    assert "**fluency**: C1" in text
    assert "Plano das 4 semanas" in text
    assert "foco da semana 4" in text
    # the weekly bands of the row are preserved (the audit only adds the text)
    assert row.cefr_pron == "B2"
    assert row.wpm == 118.0


@pytest.mark.asyncio
async def test_audit_is_idempotent_per_month(session: Any) -> None:
    evidence = await month_evidence(session)
    first_router = ScriptedRouter(
        examiner=[examiner_payload(evidence)], judge=judge_payload(evidence)
    )
    await audit.audit_user_month(session, USER, MONTH, router=first_router, now=NOW)
    second_router = ScriptedRouter(examiner=[], judge=judge_payload(evidence))
    second = await audit.audit_user_month(
        session, USER, MONTH, router=second_router, now=NOW
    )
    assert second.audited is False
    assert second.reason == "already_audited"
    assert second_router.calls == []


@pytest.mark.asyncio
async def test_audit_force_replaces_the_stored_text(session: Any) -> None:
    evidence = await month_evidence(session)
    router = ScriptedRouter(
        examiner=[examiner_payload(evidence)], judge=judge_payload(evidence)
    )
    await audit.audit_user_month(session, USER, MONTH, router=router, now=NOW)
    forced_router = ScriptedRouter(
        examiner=[examiner_payload(evidence)], judge=judge_payload(evidence)
    )
    forced = await audit.audit_user_month(
        session,
        USER,
        MONTH,
        router=forced_router,
        config=config_with(),
        now=NOW,
        force=True,
    )
    assert forced.audited is True
    # the store always carries the month marker; the text is replaced, not appended
    row = await audit.find_audit_snapshot(session, USER, MONTH)
    assert row is not None
    assert str(row.fusion_audit_md).count(audit.audit_marker(MONTH)) == 1


@pytest.mark.asyncio
async def test_audit_refuses_a_month_without_evidence(session: Any) -> None:
    router = ScriptedRouter(examiner=[], judge={})
    outcome = await audit.audit_user_month(session, USER, MONTH, router=router, now=NOW)
    assert outcome.audited is False
    assert outcome.reason == "no_learner_evidence"


@pytest.mark.asyncio
async def test_audit_refuses_when_the_month_has_no_snapshot(session: Any) -> None:
    voice = await make_voice(session)
    await add_turn(session, voice, 1)
    router = ScriptedRouter(examiner=[], judge={})
    outcome = await audit.audit_user_month(
        session,
        USER,
        MONTH,
        router=router,
        config=config_with(min_spoken_words=1),
        now=NOW,
    )
    assert outcome.audited is False
    assert outcome.reason == "no_snapshot_to_attach"


@pytest.mark.asyncio
async def test_audit_refuses_an_uncited_panel_answer(session: Any) -> None:
    await month_evidence(session)
    payload = {
        "criteria": {
            criterion: {"band": "B2", "citations": []} for criterion in audit.AUDIT_CRITERIA
        },
        "priorities": ["p1", "p2", "p3"],
    }
    router = ScriptedRouter(examiner=[payload], judge={})
    outcome = await audit.audit_user_month(session, USER, MONTH, router=router, now=NOW)
    assert outcome.audited is False
    assert outcome.reason == "insufficient_evidence"
    row = await audit.find_audit_snapshot(session, USER, MONTH)
    assert row is not None and row.fusion_audit_md is None


@pytest.mark.asyncio
async def test_audit_refuses_a_judge_that_cannot_anchor_every_criterion(session: Any) -> None:
    evidence = await month_evidence(session)
    broken = judge_payload(evidence)
    broken["final_bands"]["coherence"] = {"band": "C1", "citations": []}
    router = ScriptedRouter(examiner=[examiner_payload(evidence)], judge=broken)
    outcome = await audit.audit_user_month(session, USER, MONTH, router=router, now=NOW)
    assert outcome.audited is False
    assert outcome.reason == "insufficient_evidence"
    assert "coherence" in outcome.missing


# --------------------------------------------------------------------------- #
# Gate
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_audit_gate_refuses_a_month_in_progress(session: Any) -> None:
    voice = await make_voice(session)
    await add_turn(session, voice, 1, at=datetime(2026, 12, 1, 12, tzinfo=UTC))
    await add_snapshot(session, week=date(2026, 11, 30))
    evidence = await audit.load_month_evidence(session, USER, date(2026, 12, 1))
    gate = audit.audit_gate(
        evidence, config=config_with(), router=ScriptedRouter(examiner=[], judge={}),
        month_start=date(2026, 12, 1), now=NOW,
    )
    assert gate.allowed is False
    assert gate.reason == "month_in_progress"


@pytest.mark.asyncio
async def test_audit_gate_skips_without_a_provider_key(session: Any) -> None:
    evidence = await month_evidence(session)
    gate = audit.audit_gate(
        evidence, config=config_with(), router=FakeRouter(), month_start=MONTH, now=NOW
    )
    assert gate.allowed is False
    assert gate.reason == "no_provider_key"
    outcome = await audit.audit_user_month(session, USER, MONTH, router=FakeRouter(), now=NOW)
    assert outcome.audited is False
    assert outcome.reason == "no_provider_key"


@pytest.mark.asyncio
async def test_audit_gate_skips_a_disabled_audit(session: Any) -> None:
    evidence = await month_evidence(session)
    gate = audit.audit_gate(
        evidence,
        config=config_with(enabled=False),
        router=ScriptedRouter(examiner=[], judge={}),
        month_start=MONTH,
        now=NOW,
    )
    assert gate.reason == "disabled"


@pytest.mark.asyncio
async def test_audit_gate_refuses_too_little_evidence(session: Any) -> None:
    voice = await make_voice(session)
    await add_turn(session, voice, 1, verbatim="short", words=1)
    await add_snapshot(session)
    evidence = await audit.load_month_evidence(session, USER, MONTH)
    gate = audit.audit_gate(
        evidence, config=config_with(), router=ScriptedRouter(examiner=[], judge={}),
        month_start=MONTH, now=NOW,
    )
    assert gate.allowed is False
    assert gate.reason == "insufficient_evidence"


def test_audit_gate_accepts_a_complete_month_with_evidence() -> None:
    evidence = audit.AuditEvidence(
        user_id=USER,
        month_start=MONTH,
        sessions=(
            audit.AuditSession(
                session_id="s1",
                kind="conversation",
                scenario=None,
                started_at=IN_MONTH,
                ended_at=None,
                spoken_words=80,
            ),
        ),
        snapshots=(audit.AuditSnapshot(
            week_start=date(2026, 11, 23),
            source="rubric",
            cefr_pron="B2",
            cefr_fluency="B2",
            cefr_grammar="B1",
            cefr_vocab="B2",
            cefr_coherence="B2",
            pb_interference_index=3.5,
            filler_rate_per_100w=4.2,
            wpm=118.0,
            mean_length_run=7.6,
        ),),
        spoken_words=80,
    )
    gate = audit.audit_gate(
        evidence,
        config=config_with(require_provider=False),
        router=ScriptedRouter(examiner=[], judge={}),
        month_start=MONTH,
        now=NOW,
    )
    assert gate.allowed is True
    assert gate.reason == "ok"


# --------------------------------------------------------------------------- #
# Monthly job and worker seam
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_monthly_job_fans_out_to_the_eligible_learners(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await make_voice(session, user_id=USER)
    await add_turn(session, first, 1, user_id=USER)
    second = await make_voice(session, user_id=OTHER_USER)
    await add_turn(session, second, 1, user_id=OTHER_USER, verbatim=THIRD)
    await add_snapshot(session, user_id=USER)
    evidence = await audit.load_month_evidence(session, USER, MONTH)
    router = ScriptedRouter(
        examiner=[examiner_payload(evidence)], judge=judge_payload(evidence)
    )
    outcome = await audit.run_monthly_audit(
        session,
        month=MONTH,
        router=router,
        config=config_with(min_spoken_words=1),
        now=NOW,
    )
    assert [item.user_id for item in outcome] == [USER, OTHER_USER]
    assert [item.reason for item in outcome] == ["written", "no_snapshot_to_attach"]
    del monkeypatch


@pytest.mark.asyncio
async def test_audit_records_the_usage_of_every_call(session: Any) -> None:
    evidence = await month_evidence(session)
    router = ScriptedRouter(
        examiner=[examiner_payload(evidence)], judge=judge_payload(evidence)
    )
    await audit.audit_user_month(session, USER, MONTH, router=router, now=NOW)
    total = (
        await session.execute(select(func.count()).select_from(ProviderUsage))
    ).scalar_one()
    assert total == 4  # two rows (tokens_in + tokens_out) per call: panel + judge


def test_worker_group_is_registered_in_the_append_only_seam() -> None:
    events, handler = GROUPS[audit.GROUP]
    assert events == audit.EVENTS == ("cefr.audit",)
    assert handler == "app.ext.cefr.audit:handle"


@pytest.mark.asyncio
async def test_worker_handle_audits_the_event_month(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence = await month_evidence(session)
    router = ScriptedRouter(
        examiner=[examiner_payload(evidence)], judge=judge_payload(evidence)
    )
    monkeypatch.setattr(audit, "session_scope", fixed_scope(session))
    monkeypatch.setattr(audit, "default_router", lambda: router)
    envelope = Envelope(
        id="1", event="cefr.audit", key="2026-11", payload={"month": "2026-11"}
    )
    await audit.handle(envelope)
    row = await audit.find_audit_snapshot(session, USER, MONTH)
    assert row is not None
    assert row.fusion_audit_md is not None


@pytest.mark.asyncio
async def test_worker_ignores_an_unexpected_event(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audit, "session_scope", lambda: committing_scope(session))
    envelope = Envelope(id="1", event="weekly.tick", key="x", payload={})
    await audit.handle(envelope)  # must not touch the database or raise


@pytest.mark.asyncio
async def test_audited_month_reads_the_marker_of_a_stored_text() -> None:
    assert audit.audited_month(audit.audit_marker(MONTH)) == "2026-11"
    assert audit.audited_month("sem marcador") is None
    assert audit.audited_month(None) is None


def test_cli_requires_a_command() -> None:
    with pytest.raises(SystemExit):
        audit.main([])
