"""The word-game cycle, end to end (ROADMAP §4.5, §7 T4.6 · T9.1).

The loop: register a word → enrichment (A.8) → distractor pools validated (A.9) →
HVPT audio → play listen → translate → the ``words`` FSRS preset reschedules the
word → the Ranking screen updates.  Every step is the real module of T3.6/T4.6;
providers are the offline ``FakeRouter`` and the T3.4 ``memory_service``.

Run it with ``python eval/e2e/run_closed_loop.py`` (offline by default).
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from app.ext.db.models import (
    Word,
    WordDistractor,
    WordGameAnswer,
    WordReviewLog,
)
from app.ext.db.session import session_scope
from app.ext.words import audio as word_audio
from app.ext.words import bank as word_bank
from app.ext.words import distractors as word_distractors
from app.ext.words import enrichment as word_enrichment
from app.ext.words import game as word_game
from app.ext.words import ranking as word_ranking
from eval.e2e import fixtures
from llm_router import FakeRouter

SUITE = "word_game_loop"

#: The word the conversation of the closed loop produced (ship / sheep trap).
TARGET_TERM = "ship"

#: Supporting words of the bank so the A.9 candidate pool has neighbours.
SUPPORT_TERMS: tuple[tuple[str, str, str], ...] = (
    ("sheep", "ovelha", "ʃiːp"),
    ("boat", "barco", "boʊt"),
    ("deadline", "prazo", "ˈdɛdlaɪn"),
)

#: The recorded A.8 answers of the words above (schema-valid).
ENRICHMENT: dict[str, dict[str, Any]] = {
    "ship": {
        "term_norm": "ship",
        "part_of_speech": "noun",
        "ipa": "ʃɪp",
        "ipa_source": "cmudict",
        "translation_main": "navio",
        "translations_accepted": ["enviar"],
        "homophones": [],
        "example_en": "The ship left the harbour on Friday.",
        "example_pt": "O navio deixou o porto na sexta.",
        "false_friend_note": None,
        "status": "ready",
        "suggestion": None,
        "reason": None,
    },
    "sheep": {
        "term_norm": "sheep",
        "part_of_speech": "noun",
        "ipa": "ʃiːp",
        "ipa_source": "cmudict",
        "translation_main": "ovelha",
        "translations_accepted": [],
        "homophones": [],
        "example_en": "The sheep stayed near the fence.",
        "example_pt": "A ovelha ficou perto da cerca.",
        "false_friend_note": None,
        "status": "ready",
        "suggestion": None,
        "reason": None,
    },
    "boat": {
        "term_norm": "boat",
        "part_of_speech": "noun",
        "ipa": "boʊt",
        "ipa_source": "cmudict",
        "translation_main": "barco",
        "translations_accepted": [],
        "homophones": [],
        "example_en": "The boat is waiting at the pier.",
        "example_pt": "O barco está esperando no cais.",
        "false_friend_note": None,
        "status": "ready",
        "suggestion": None,
        "reason": None,
    },
    "deadline": {
        "term_norm": "deadline",
        "part_of_speech": "noun",
        "ipa": "ˈdɛdlaɪn",
        "ipa_source": "cmudict",
        "translation_main": "prazo",
        "translations_accepted": ["data limite"],
        "homophones": [],
        "example_en": "The deadline is next Monday.",
        "example_pt": "O prazo é na próxima segunda.",
        "false_friend_note": None,
        "status": "ready",
        "suggestion": None,
        "reason": None,
    },
}


class WordGamePrerequisitesError(RuntimeError):
    """The offline word-game scenario cannot be built (a module contract changed)."""


@dataclass(slots=True)
class WordStep:
    """One step of the word-game cycle."""

    id: str
    name: str
    status: str = "pass"
    detail: str = ""
    latency_ms: float = 0.0
    evidence: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "status": self.status,
            "detail": self.detail,
            "latency_ms": round(self.latency_ms, 2),
            "evidence": self.evidence,
        }


@dataclass(slots=True)
class WordGameReport:
    """The machine-readable result of one word-game run."""

    mode: str = "offline"
    steps: list[WordStep] = field(default_factory=list)
    anchors: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and all(step.status in {"pass", "skip"} for step in self.steps)

    def as_dict(self) -> dict[str, Any]:
        return {
            "suite": SUITE,
            "mode": self.mode,
            "ok": self.ok,
            "steps": [step.as_dict() for step in self.steps],
            "anchors": self.anchors,
            "errors": list(self.errors),
        }

    def summary_lines(self) -> list[str]:
        lines = [f"[{SUITE}] mode={self.mode} steps={len(self.steps)} ok={self.ok}"]
        for step in self.steps:
            lines.append(
                f"  {step.id:<2} {step.status:<5} {step.name} ({step.latency_ms:.1f} ms)"
            )
        for name, value in self.anchors.items():
            lines.append(f"  anchor {name}: {value}")
        for error in self.errors:
            lines.append(f"  ERROR {error}")
        return lines


async def run_word_game_loop(
    *, report: WordGameReport | None = None, now: datetime | None = None
) -> WordGameReport:
    """Execute the word-game cycle offline and return the evidence report."""
    outcome = report or WordGameReport()
    instant = now or datetime.now(UTC)
    router = FakeRouter()
    # The queue order is the call order: the supporting words are enriched while
    # registering them, the target word in its own step.
    for term in (*(entry[0] for entry in SUPPORT_TERMS), TARGET_TERM):
        router.queue_structured(word_enrichment.ENRICHMENT_PROFILE, ENRICHMENT[term])
    from eval.e2e import harness
    from llm_router import set_router

    install = harness.install_offline()
    set_router(router)
    try:
        state = await _step_register(outcome, instant, router)
        await _step_enrichment(outcome, state)
        await _step_distractors(outcome, state)
        await _step_audio(outcome, state)
        # The TTS usage rows are written after the audio transaction committed.
        flushed = await harness.flush_tts_usage(install.tts_usage)
        outcome.anchors["tts_usage_rows_flushed"] = flushed
        ranking_before = await _ranking(instant)
        await _step_play(outcome, state, instant)
        await _step_ranking(outcome, state, instant, ranking_before)
    finally:
        set_router(None)
        harness.uninstall()
    return outcome


@dataclass(slots=True)
class _GameState:
    word_id: uuid.UUID
    router: FakeRouter
    game_session_id: uuid.UUID | None = None
    round_word_id: uuid.UUID | None = None
    answer_id: int | None = None
    log_id: int | None = None


async def _step_register(
    report: WordGameReport, now: datetime, router: FakeRouter
) -> _GameState:
    started = time.perf_counter()
    supported: list[str] = []
    async with session_scope() as db:
        for term, _translation, _ipa in SUPPORT_TERMS:
            created = await word_bank.create_word(db, fixtures.USER_ID, term, publish=False)
            enriched = await word_enrichment.enrich_word(db, created.word.id, router=router)
            if enriched.status != word_bank.STATUS_READY:
                raise WordGamePrerequisitesError(f"supporting word {term!r} could not be enriched")
            supported.append(term)
        created = await word_bank.create_word(db, fixtures.USER_ID, TARGET_TERM, publish=False)
        word_id = created.word.id
        row = await db.get(Word, word_id)
        assert row is not None
        status = row.status
    report.steps.append(
        WordStep(
            id="1",
            name="register the word in the bank (T3.6, deduped by term_norm)",
            latency_ms=(time.perf_counter() - started) * 1000,
            detail=f"word {TARGET_TERM!r} created with status {status!r}",
            evidence={
                "word_id": str(word_id),
                "term": TARGET_TERM,
                "status": status,
                "supporting_words": supported,
            },
        )
    )
    return _GameState(word_id=word_id, router=router)


async def _step_enrichment(report: WordGameReport, state: _GameState) -> None:
    started = time.perf_counter()
    async with session_scope() as db:
        outcome = await word_enrichment.enrich_word(db, state.word_id, router=state.router)
        word = await db.get(Word, state.word_id)
        assert word is not None
        evidence = {
            "term": word.term,
            "translation_main": word.translation_main,
            "ipa": word.ipa,
            "part_of_speech": word.pos,
            "status": word.status,
            "outcome_status": outcome.status,
        }
        if word.status != word_bank.STATUS_READY:
            report.errors.append("the enrichment did not leave the word ready")
    report.steps.append(
        WordStep(
            id="2",
            name="enrichment (A.8 via the diagnostic profile, validated payload)",
            status="pass" if report.ok else "fail",
            latency_ms=(time.perf_counter() - started) * 1000,
            detail=f"status={evidence['status']} translation={evidence['translation_main']!r}",
            evidence=evidence,
        )
    )


async def _step_distractors(report: WordGameReport, state: _GameState) -> None:
    started = time.perf_counter()
    async with session_scope() as db:
        result = await word_distractors.generate_distractors(
            db, state.word_id, router=None, seed=7, ask_model=False
        )
        rows = list(
            (
                await db.execute(_select_distractors(state.word_id))
            ).scalars()
        )
        evidence = {
            "listen_ok": result.listen.validation.ok,
            "translate_ok": result.translate.validation.ok,
            "listen_selected": [item.option_text for item in result.listen.selected],
            "translate_selected": [item.option_text for item in result.translate.selected],
            "listen_candidates": [item.option_text for item in result.listen.candidates],
            "translate_candidates": [item.option_text for item in result.translate.candidates],
            "validated_rows": len(rows),
            "ready": result.ready,
            "source": "local lexicon + user bank (ask_model=False)",
        }
        if not (result.listen.validation.ok and result.translate.validation.ok):
            report.errors.append("the distractor pools are not valid")
        if not rows:
            report.errors.append("no validated distractor rows were stored")
    report.steps.append(
        WordStep(
            id="3",
            name="distractors validated (exactly one correct option per step)",
            status="pass" if report.ok else "fail",
            latency_ms=(time.perf_counter() - started) * 1000,
            detail=(
                f"listen={len(evidence['listen_candidates'])} candidates · "
                f"translate={len(evidence['translate_candidates'])} candidates"
            ),
            evidence=evidence,
        )
    )


async def _step_audio(report: WordGameReport, state: _GameState) -> None:
    started = time.perf_counter()
    async with session_scope() as db:
        word = await db.get(Word, state.word_id)
        assert word is not None
        choices = await word_audio.generate_word_audio(db, word)
        word = await db.get(Word, state.word_id)
        assert word is not None
        voices = len({choice.voice for choice in choices})
        evidence: dict[str, Any] = {
            "voices": voices,
            "accents": sorted({choice.accent for choice in choices}),
            "urls": [choice.url for choice in choices],
            "stored": bool(word.audio_json),
        }
        if voices < 4:
            report.errors.append("the HVPT audio has fewer than four voices")
    report.steps.append(
        WordStep(
            id="4",
            name="HVPT audio (T3.4 cache: ≥ 4 voices/accents, slow replay)",
            status="pass" if voices >= 4 else "fail",
            latency_ms=(time.perf_counter() - started) * 1000,
            detail=f"{voices} voices, accents {evidence['accents']}",
            evidence=evidence,
        )
    )


async def _ranking(now: datetime) -> dict[str, Any]:
    async with session_scope() as db:
        report = await word_ranking.build_ranking(db, fixtures.USER_ID, now=now)
    return report.public()


async def _step_play(report: WordGameReport, state: _GameState, now: datetime) -> None:
    started = time.perf_counter()
    async with session_scope() as db:
        game_session = await word_game.start_session(db, fixtures.USER_ID, "endless", now=now)
        state.game_session_id = game_session.id
        round_ = await word_game.next_word(db, game_session, now=now)
        if round_ is None:
            raise WordGamePrerequisitesError("the word game could not assemble a round")
        state.round_word_id = round_.word_id
        word = await word_game.load_word(db, round_.word_id)
        listen = round_.step(word_game.STEP_LISTEN)
        translate = round_.step(word_game.STEP_TRANSLATE)
        first = await word_game.answer_step(
            db,
            game_session,
            word=word,
            step=word_game.STEP_LISTEN,
            chosen=str(listen.correct_option),
            rt_ms=850,
            now=now,
        )
        state.answer_id = first.answer_id
        second = await word_game.answer_step(
            db,
            game_session,
            word=word,
            step=word_game.STEP_TRANSLATE,
            chosen=str(translate.correct_option),
            rt_ms=900,
            now=now + timedelta(seconds=2),
        )
        ended = await word_game.end_session(db, game_session, now=now + timedelta(seconds=5))
        word = await db.get(Word, round_.word_id)
        assert word is not None
        logs = list(
            (
                await db.execute(_select_word_logs(round_.word_id))
            ).scalars()
        )
        state.log_id = int(logs[-1].id) if logs else None
        due_at = word.due_at
        evidence = {
            "word_id": str(round_.word_id),
            "game_session_id": str(game_session.id),
            "first_step": {
                "correct": first.is_correct,
                "next_step": first.next_step,
                "review": None if first.review is None else first.review.public(),
            },
            "second_step": {
                "correct": second.is_correct,
                "round_finished": second.round_finished,
                "review": None if second.review is None else second.review.public(),
            },
            "stats": ended.stats.public(),
            "review_log": None
            if state.log_id is None
            else {
                "log_id": state.log_id,
                "rating": int(logs[-1].rating),
                "mode": logs[-1].mode,
                "session_id": str(logs[-1].session_id) if logs[-1].session_id else None,
            },
            "fsrs_state": dict(word.fsrs_state_json or {}),
            "due_at": due_at.isoformat() if due_at else None,
        }
    if not (first.is_correct and second.is_correct):
        report.errors.append("the scripted correct answers were rejected")
    if state.log_id is None:
        report.errors.append("the word game wrote no words review log")
    if due_at is None or _as_utc(due_at) <= now:
        report.errors.append("the words FSRS preset did not reschedule the word")
    rating_value = evidence["review_log"]["rating"] if evidence["review_log"] else None
    if rating_value != 4:
        report.errors.append(f"expected the rubric 'easy' rating (4), got {rating_value}")
    report.steps.append(
        WordStep(
            id="5",
            name="play listen → translate (FSRS words preset reschedules the word)",
            status="pass" if report.ok else "fail",
            latency_ms=(time.perf_counter() - started) * 1000,
            detail=(
                f"rating={rating_value} due={evidence['due_at']} "
                f"stability={evidence['fsrs_state'].get('stability')}"
            ),
            evidence=evidence,
        )
    )


async def _step_ranking(
    report: WordGameReport,
    state: _GameState,
    now: datetime,
    before: dict[str, Any],
) -> None:
    started = time.perf_counter()
    after = await _ranking(now + timedelta(seconds=10))
    word_id = str(state.round_word_id or state.word_id)
    before_row = _ranking_row(before, word_id)
    after_row = _ranking_row(after, word_id)
    evidence = {
        "before": before_row,
        "after": after_row,
        "counts_before": before.get("counts"),
        "counts_after": after.get("counts"),
        "records_before": before.get("records"),
        "records_after": after.get("records"),
    }
    updated = (
        before_row is not None
        and after_row is not None
        and after_row.get("accuracy") is not None
        and int(after_row.get("appearances") or 0) >= 1
    )
    if not updated:
        report.errors.append("the ranking did not update after the played word")
    report.steps.append(
        WordStep(
            id="6",
            name="ranking updates (accuracy, appearances, FSRS tier)",
            status="pass" if updated else "fail",
            latency_ms=(time.perf_counter() - started) * 1000,
            detail=(
                f"accuracy={None if after_row is None else after_row.get('accuracy')} "
                f"appearances={None if after_row is None else after_row.get('appearances')}"
            ),
            evidence=evidence,
        )
    )
    report.anchors["word_ranking_updates_after_the_round"] = (
        "the played word has accuracy/appearances/tier in the Ranking payload"
        if updated
        else "FAILED"
    )


def _ranking_row(payload: dict[str, Any], word_id: str) -> dict[str, Any] | None:
    for item in payload.get("items", []):
        if str(item.get("word_id")) == word_id:
            return {
                "term": item.get("term"),
                "accuracy": item.get("accuracy"),
                "appearances": item.get("appearances"),
                "median_rt_ms": item.get("median_rt_ms"),
                "tier": item.get("tier"),
                "stability_days": item.get("stability_days"),
                "due_at": item.get("due_at"),
            }
    return None


def _select_distractors(word_id: uuid.UUID) -> Any:
    from sqlalchemy import select

    return select(WordDistractor).where(WordDistractor.word_id == word_id)


def _select_word_logs(word_id: uuid.UUID) -> Any:
    from sqlalchemy import select

    return (
        select(WordReviewLog)
        .where(WordReviewLog.word_id == word_id)
        .order_by(WordReviewLog.id)
    )


def _select_answers(session_id: uuid.UUID) -> Any:
    from sqlalchemy import select

    return select(WordGameAnswer).where(WordGameAnswer.session_id == session_id)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


__all__ = [
    "SUPPORT_TERMS",
    "TARGET_TERM",
    "WordGamePrerequisitesError",
    "WordGameReport",
    "WordStep",
    "run_word_game_loop",
]
