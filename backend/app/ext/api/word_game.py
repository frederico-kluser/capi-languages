"""``/api/ext/word-game/*`` and ``/api/ext/words/ranking`` (ROADMAP §3.7, T4.6).

The routes are thin on purpose: the queue lives in
:mod:`app.ext.words.selection`, the round in :mod:`app.ext.words.game`, the grade
in :mod:`app.ext.words.rating` and the Ranking screen in
:mod:`app.ext.words.ranking`.  Authentication is the upstream JWT through
:func:`app.ext.api.deps.current_user`; a missing or invalid bearer token answers
``401`` (T3.3/issue #16), which is why the acceptance tests exercise the layer.

Endpoints (ROADMAP §3.7):

* ``POST /word-game/sessions`` — start a match (``endless``, ``time_attack_60``,
  ``time_attack_120``);
* ``GET /word-game/next`` — the next word: the drawn voice's signed URL plus the
  shuffled options of **both** steps, never the answer key;
* ``POST /word-game/answers`` — one answered step → factual feedback and, when the
  word is finished, the FSRS grade of ``word_game_rubric.yaml``;
* ``POST /word-game/sessions/{id}/end`` — close the match and refresh the records;
* ``POST /word-game/ambiguous`` — "this option is ambiguous": counts the report and
  takes the distractor out of the pool after
  ``word_game.distractors.drop_after_ambiguous_reports`` (2);
* ``GET /words/ranking`` — the Ranking screen of §4.5 (tiers, counters, records).

``GET /words/ranking`` lives here — not in ``app.ext.api.words`` — because the
T3.6 router is not part of this task; the aggregated router mounts both modules
under ``/api/ext``, so the public path is exactly the one §3.7 specifies.

``POST /word-game/pronounce`` is the optional step 3 of §4.5, added by T6.5 behind
``word_game.pronunciation.enabled``: the multipart WAV of the learner saying the
word is assessed by the scripted CAPT engine of :mod:`app.ext.words.pronounce`
(``ReferenceText`` = the word, phoneme IPA) and the answer is **indicative** — it
never reschedules the FSRS preset ``words`` (ADR-012).
"""

from __future__ import annotations

import logging
import uuid
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field

from app.ext.api.deps import CurrentUser, current_user
from app.ext.capt.azure import (
    CaptAudioError,
    CaptAuthError,
    CaptBudgetError,
    CaptConfigurationError,
    CaptError,
    CaptNormalizationError,
    CaptNoSpeechError,
    CaptProviderError,
    CaptRateLimitError,
    CaptTimeoutError,
)
from app.ext.db.session import session_scope
from app.ext.srs.cards import iso_utc
from app.ext.words import audio as word_audio
from app.ext.words import game, pronounce, ranking, rating
from app.ext.words.selection import WordGameConfigError

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ext:word-game"])

Mode = Literal["endless", "time_attack_60", "time_attack_120"]

#: ``422`` — spelled as a number: Starlette renamed the constant.
HTTP_422_UNPROCESSABLE: Final = 422


# --------------------------------------------------------------------------- #
# Wire models
# --------------------------------------------------------------------------- #
class SessionStartIn(BaseModel):
    """Body of ``POST /word-game/sessions``."""

    model_config = ConfigDict(extra="forbid")

    mode: Mode = "endless"


class StatsOut(BaseModel):
    """Aggregate columns of ``ep.word_game_sessions``."""

    words_seen: int = 0
    words_correct: int = 0
    best_streak: int = 0
    median_rt_ms: int | None = None


class SessionOut(BaseModel):
    """One match as the frontend sees it."""

    session_id: uuid.UUID
    mode: str
    started_at: str
    ended_at: str | None = None
    duration_s: int | None = None
    stats: StatsOut


class SessionEndedOut(BaseModel):
    """Answer of ``POST /word-game/sessions/{id}/end``."""

    session_id: uuid.UUID
    ended_at: str
    already_ended: bool
    stats: StatsOut


class ClipOut(BaseModel):
    """One audio clip: a signed URL and the voice that reads it."""

    voice: str
    accent: str
    url: str
    speed: float


class StepOptionsOut(BaseModel):
    """The four options of one step, in the order they must be displayed."""

    step: str
    options: list[str]


class PronunciationOut(BaseModel):
    """The §4.5 step 3 upgrade (T6.5): announced, never scored here."""

    enabled: bool = False
    available_in: str = "T6.5"
    affects_rating: bool = False


class RoundOut(BaseModel):
    """``GET /word-game/next`` — audio plus both option sets, **no** answer key."""

    word_id: uuid.UUID
    position: int
    queue: str
    audio: ClipOut
    slow: ClipOut | None = None
    slow_speed: float
    steps: list[StepOptionsOut]
    pronunciation: PronunciationOut


class NextOut(BaseModel):
    """Wrapper so "the bank is exhausted" is a value, not a ``404``."""

    word: RoundOut | None = None


class ReviewOut(BaseModel):
    """Grade of one appearance (``ep.word_review_logs`` + FSRS state)."""

    word_id: uuid.UUID
    log_id: int
    entry: str
    rating: int
    mode: str
    was_new: bool
    state: str
    due_at: str
    interval_seconds: float
    stability: float | None = None
    difficulty: float | None = None


class WordFeedbackOut(BaseModel):
    """The factual feedback of §4.5: IPA, translation and example."""

    term: str
    ipa: str | None = None
    pos: str | None = None
    translation_main: str | None = None
    translations_accepted: list[str] = Field(default_factory=list)
    example_en: str | None = None
    example_pt: str | None = None
    false_friend_note: str | None = None


class AnswerIn(BaseModel):
    """Body of ``POST /word-game/answers`` (one answered step)."""

    model_config = ConfigDict(extra="forbid")

    session_id: uuid.UUID
    word_id: uuid.UUID
    step: Literal["listen", "translate"]
    chosen: str = Field(min_length=1, max_length=game.MAX_CHOSEN_LENGTH)
    rt_ms: int | None = Field(default=None, ge=0, le=game.MAX_RT_MS)
    replays: int = Field(default=0, ge=0, le=game.MAX_REPLAYS)
    voice: str | None = Field(default=None, max_length=120)


class AnswerOut(BaseModel):
    """Answer of ``POST /word-game/answers``: the key is revealed only now."""

    answer_id: int
    word_id: uuid.UUID
    step: str
    is_correct: bool
    chosen: str
    correct_option: str
    round_finished: bool
    next_step: str | None = None
    requeue_after: int | None = None
    review: ReviewOut | None = None
    word: WordFeedbackOut | None = None
    stats: StatsOut


class AmbiguousIn(BaseModel):
    """Body of ``POST /word-game/ambiguous``."""

    model_config = ConfigDict(extra="forbid")

    word_id: uuid.UUID
    step: Literal["listen", "translate"]
    option: str = Field(min_length=1, max_length=game.MAX_CHOSEN_LENGTH)


class AmbiguousOut(BaseModel):
    """How many times the option was reported and whether it left the pool."""

    word_id: uuid.UUID
    step: str
    option_text: str
    reported_ambiguous: int
    removed: bool


class PronounceHintOut(BaseModel):
    """One PB→EN hint of the pronunciation step (expected vs heard IPA, §4.2)."""

    taxonomy: str
    label_pt: str
    tip_pt: str = ""
    expected_ipa: str = ""
    heard_ipa: str = ""
    rule: str = ""
    activities: list[str] = Field(default_factory=list)


class PronounceActivityOut(BaseModel):
    """The ``minimal_pairs``/``shadowing`` drill a recurrent error proposed (§4.3)."""

    activity_id: uuid.UUID
    type: str
    title: str
    strand: str
    why_pt: str


class PronounceOut(BaseModel):
    """Answer of ``POST /word-game/pronounce``: indicative score, never FSRS."""

    answer_id: int
    session_id: uuid.UUID
    word_id: uuid.UUID
    term: str
    expected_ipa: str | None = None
    heard_ipa: str | None = None
    accuracy_score: float | None = None
    is_correct: bool
    verdict: Literal["clear", "attention", "unmeasured"]
    indicative: bool
    affects_rating: bool
    engine: str
    hints: list[PronounceHintOut] = Field(default_factory=list)
    deviations: list[dict[str, Any]] = Field(default_factory=list)
    rt_ms: int | None = None
    pronounced_at: str
    latency_ms: int = 0
    requests: int = 0
    already_answered: bool = False
    rating_note: str
    practice_activity: PronounceActivityOut | None = None


class RankItemOut(BaseModel):
    """One row of the Ranking screen."""

    word_id: uuid.UUID
    term: str
    translation_main: str | None = None
    ipa: str | None = None
    pos: str | None = None
    status: str
    tier: str
    stability_days: float | None = None
    accuracy: float | None = None
    appearances: int = 0
    median_rt_ms: int | None = None
    due_at: str | None = None
    audio_voices: int = 0


class RecordsOut(BaseModel):
    """Personal records of §4.5."""

    sessions: int = 0
    words_correct: int = 0
    minutes_played: float = 0.0
    words_per_minute: float | None = None
    best_streak: int = 0
    median_rt_ms: int | None = None


class RankingOut(BaseModel):
    """``GET /words/ranking``."""

    items: list[RankItemOut]
    counts: dict[str, int]
    records: RecordsOut
    needs_attention: list[uuid.UUID]
    generated_at: str


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _iso(value: Any) -> str:
    """UTC instant as the extension writes it (``…Z``)."""
    return iso_utc(value)


def _duration_s(mode: str) -> int | None:
    """Seconds of a *contra o relógio* match (``None`` for ``endless``)."""
    suffix = mode.rsplit("_", 1)[-1]
    return int(suffix) if mode.startswith("time_attack_") and suffix.isdigit() else None


def _session_out(row: Any, stats: game.SessionStats) -> SessionOut:
    return SessionOut(
        session_id=row.id,
        mode=row.mode,
        started_at=_iso(row.started_at),
        ended_at=None if row.ended_at is None else _iso(row.ended_at),
        duration_s=_duration_s(row.mode),
        stats=StatsOut(**stats.public()),
    )


def _not_found(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def _unavailable(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail)


def _forbidden(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


def _too_large(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=detail)


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@router.post("/word-game/sessions", response_model=SessionOut, status_code=status.HTTP_201_CREATED)
async def start_game(
    body: SessionStartIn,
    user: Annotated[CurrentUser, Depends(current_user)],
) -> SessionOut:
    """Start a match (``endless`` / ``time_attack_60`` / ``time_attack_120``)."""
    try:
        async with session_scope() as session:
            row = await game.start_session(session, user.id, body.mode)
            return _session_out(row, game.SessionStats())
    except game.InvalidGameState as error:
        raise _unprocessable(str(error)) from error
    except WordGameConfigError as error:  # pragma: no cover - broken deployment config
        raise _unavailable(f"word_game configuration is invalid: {error}") from error


@router.get("/word-game/next", response_model=NextOut)
async def next_word(
    user: Annotated[CurrentUser, Depends(current_user)],
    session_id: Annotated[uuid.UUID, Query()],
) -> NextOut:
    """The next word of the match: voice, audio URL and both option sets."""
    try:
        async with session_scope() as session:
            row = await game.load_session(session, session_id, user_id=user.id)
            if row.ended_at is not None:
                raise _conflict(f"session {row.id} is already closed")
            round_ = await game.next_word(session, row)
            return NextOut(word=None if round_ is None else RoundOut(**round_.public()))
    except game.InvalidGameState as error:
        raise _conflict(str(error)) from error
    except game.GameError as error:
        raise _not_found(str(error)) from error
    except word_audio.WordAudioError as error:
        raise _unavailable(str(error)) from error
    except WordGameConfigError as error:  # pragma: no cover - broken deployment config
        raise _unavailable(f"word_game configuration is invalid: {error}") from error


@router.post("/word-game/answers", response_model=AnswerOut)
async def answer(
    body: AnswerIn,
    user: Annotated[CurrentUser, Depends(current_user)],
) -> AnswerOut:
    """Check one step, grade the appearance when it ends, reveal the right option."""
    try:
        async with session_scope() as session:
            session_row = await game.load_session(session, body.session_id, user_id=user.id)
            word = await game.load_word(session, body.word_id)
            if word.user_id != user.id:
                raise _not_found(f"word {word.id} not found")
            outcome = await game.answer_step(
                session,
                session_row,
                word=word,
                step=body.step,
                chosen=body.chosen,
                rt_ms=body.rt_ms,
                replays=body.replays,
                voice=body.voice,
            )
            return AnswerOut(**outcome.public())
    except game.InvalidGameState as error:
        raise _conflict(str(error)) from error
    except game.RoundNotReadyError as error:
        raise _conflict(str(error)) from error
    except game.GameError as error:
        raise _not_found(str(error)) from error
    except rating.WordRatingError as error:
        raise _unprocessable(str(error)) from error
    except word_audio.WordAudioError as error:
        raise _unavailable(str(error)) from error


@router.post("/word-game/sessions/{session_id}/end", response_model=SessionEndedOut)
async def end_game(
    session_id: uuid.UUID,
    user: Annotated[CurrentUser, Depends(current_user)],
) -> SessionEndedOut:
    """Close the match and refresh its records (idempotent)."""
    try:
        async with session_scope() as session:
            row = await game.load_session(session, session_id, user_id=user.id)
            ended = await game.end_session(session, row)
            return SessionEndedOut(
                session_id=ended.session_id,
                ended_at=_iso(ended.ended_at),
                already_ended=ended.already_ended,
                stats=StatsOut(**ended.stats.public()),
            )
    except game.GameError as error:
        raise _not_found(str(error)) from error


@router.post("/word-game/ambiguous", response_model=AmbiguousOut)
async def report_ambiguous(
    body: AmbiguousIn,
    user: Annotated[CurrentUser, Depends(current_user)],
) -> AmbiguousOut:
    """Report an ambiguous option; the second report drops the distractor."""
    try:
        async with session_scope() as session:
            word = await game.load_word(session, body.word_id)
            if word.user_id != user.id:
                raise _not_found(f"word {word.id} not found")
            outcome = await game.report_ambiguous(
                session, word_id=word.id, step=body.step, option=body.option
            )
            return AmbiguousOut(**outcome.public())
    except game.InvalidGameState as error:
        raise _unprocessable(str(error)) from error
    except game.GameError as error:
        raise _not_found(str(error)) from error


@router.post("/word-game/pronounce", response_model=PronounceOut)
async def pronounce_word(
    user: Annotated[CurrentUser, Depends(current_user)],
    audio: Annotated[UploadFile, File()],
    session_id: Annotated[uuid.UUID, Form()],
    word_id: Annotated[uuid.UUID, Form()],
    rt_ms: Annotated[int | None, Form(ge=0, le=game.MAX_RT_MS)] = None,
) -> PronounceOut:
    """Assess one spoken word (optional §4.5 step 3) and answer the indicative result.

    The route exists only while ``word_game.pronunciation.enabled`` is true; the
    answer is always provisional (``affects_rating=false``, ADR-012) and a retried
    upload of the same WAV answers the stored row instead of paying the provider
    twice.
    """
    try:
        config = pronounce.load_config()
    except pronounce.PronounceConfigError as error:
        raise _unavailable(str(error)) from error
    if not config.enabled:
        raise _forbidden(
            "the pronunciation step is disabled: set "
            f"{pronounce.CONFIG_PATH}['enabled'] = true to use it"
        )
    if audio.size is not None and audio.size > pronounce.MAX_PRONOUNCE_WAV_BYTES:
        raise _too_large(
            f"audio must be at most {pronounce.MAX_PRONOUNCE_WAV_BYTES} bytes, "
            f"got {audio.size}"
        )
    data = await audio.read()
    if not data:
        raise _unprocessable("audio is empty")
    try:
        async with session_scope() as session:
            session_row = await game.load_session(session, session_id, user_id=user.id)
            word = await game.load_word(session, word_id)
            if word.user_id != user.id:
                raise _not_found(f"word {word.id} not found")
            outcome = await pronounce.pronounce_word(
                session,
                session_row=session_row,
                word=word,
                audio=data,
                rt_ms=rt_ms,
                config=config,
            )
            return PronounceOut(**outcome.public())
    except HTTPException:
        raise
    except pronounce.PronunciationDisabled as error:
        raise _forbidden(str(error)) from error
    except pronounce.PronounceStateError as error:
        raise _conflict(str(error)) from error
    except pronounce.PronounceAudioError as error:
        raise _unprocessable(str(error)) from error
    except (pronounce.PronounceEngineError, pronounce.PronounceConfigError) as error:
        raise _unavailable(str(error)) from error
    except CaptBudgetError as error:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(error)) from error
    except CaptRateLimitError as error:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(error)) from error
    except CaptTimeoutError as error:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=str(error)) from error
    except (CaptAuthError, CaptProviderError) as error:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(error)) from error
    except (CaptNoSpeechError, CaptAudioError) as error:
        raise _unprocessable(str(error)) from error
    except (CaptConfigurationError, CaptNormalizationError) as error:
        raise _unavailable(str(error)) from error
    except CaptError as error:  # pragma: no cover - every CAPT error is mapped above
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(error)) from error
    except game.InvalidGameState as error:
        raise _conflict(str(error)) from error
    except game.GameError as error:
        raise _not_found(str(error)) from error
    except word_audio.WordAudioError as error:
        raise _unavailable(str(error)) from error


@router.get("/words/ranking", response_model=RankingOut)
async def words_ranking(
    user: Annotated[CurrentUser, Depends(current_user)],
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> RankingOut:
    """The Ranking screen of §4.5: tiers, counters, records and the flags."""
    try:
        async with session_scope() as session:
            report = await ranking.build_ranking(session, user.id, limit=limit)
            payload = report.public()
            return RankingOut(**payload)
    except ValueError as error:
        raise _unprocessable(str(error)) from error


def _unprocessable(detail: str) -> HTTPException:
    return HTTPException(status_code=HTTP_422_UNPROCESSABLE, detail=detail)


__all__ = ["router"]
