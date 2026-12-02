"""``/api/ext/reviews`` — the oral review queue (ROADMAP §3.7, §7 T4.3).

The two routes of T4.3:

* ``GET /reviews/due`` — the queue the learner is about to answer. It carries the
  **situational cue in Portuguese only**: no target sentence, no reference audio.
  That is the acceptance criterion "mostra só a pista situacional… só então vê o
  alvo" turned into a contract, and the reason the reveal lives in the response of
  the *submission*;
* ``POST /reviews/{card_id}`` — the spoken answer (multipart audio + the speech
  onset latency). It grades the answer (prompt A.4 + the fallback rubric of
  :mod:`app.ext.grading.semantic`), stores the recording, appends the review
  through :func:`app.ext.srs.service.log_review` and answers with the reveal:
  target sentence, its registers, the native audio at the guided speeds and the
  typed difference between what the learner said and the target.

The same route records the manual correction: a submission carrying
``override_rating`` is logged with ``is_override=true`` (the column §3.5 already
has). The review log is append-only, so an override is a *new* row — the audit
trail keeps both the rubric rating and the learner's judgement.

What this module deliberately does **not** do:

* it does not reschedule cards by itself — the single writer is
  :func:`app.ext.srs.queue.review` (T3.2);
* it does not call a speech provider. The verbatim must arrive with the request
  (the voice features of the app already produce one) or from a transcriber
  installed with :func:`set_transcriber`; without either, the route answers
  ``503`` instead of grading a guess. Wiring the T4.2 verbatim worker here is a
  one-line :func:`set_transcriber` call;
* it does not generate audio: the reference clips are the T3.4 objects of the
  §3.9 layout, only re-signed here.

Authentication is the upstream JWT through :func:`app.ext.api.deps.current_user`
(T3.3/issue #16: a missing or invalid bearer token answers ``401``; the acceptance
tests still drive the routes with ``dependency_overrides``).
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.api.deps import CurrentUser, current_user
from app.ext.core.clock import utcnow
from app.ext.db.models import (
    Activity,
    SessionInsight,
    SpokenCard,
    SpokenReviewLog,
    Utterance,
    VoiceSession,
)
from app.ext.db.session import session_scope
from app.ext.grading import rubric as review_rubric
from app.ext.grading import semantic
from app.ext.srs import service as srs_service
from app.ext.srs.cards import as_utc
from app.ext.srs.errors import (
    CardNotFoundError,
    CardNotReviewableError,
    InvalidMetricError,
    InvalidModeError,
    InvalidRatingError,
)
from app.ext.srs.queue import (
    DEFAULT_LIMIT,
    FROZEN_STATUSES,
    QueueItem,
    QueueKind,
    ReviewOutcome,
    publish_review_logged,
)
from app.ext.srs.scheduler import load_srs_config
from app.ext.tts.cache import TTSStore, build_store, card_audio_key, take_key

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ext:reviews"])

#: ``422`` — the constant was renamed in current Starlette; the literal is what
#: ``backend/constraints.txt`` pins (same seam as ``api/words.py``).
HTTP_422_UNPROCESSABLE: Final = int(getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422))

#: Upper bound of one answer recording (a spoken sentence is well under 1 MB).
MAX_AUDIO_BYTES: Final = 10 * 1024 * 1024

#: Speech-onset latency of a real answer; the rubric's slowest threshold is well
#: under a minute, so anything above this is a client bug, not a slow learner.
MAX_ONSET_MS: Final = 600_000

#: ``ep.spoken_review_logs.mode`` of a review answered in the queue (§3.5).
REVIEW_MODE: Final = semantic.REVIEW_MODE

#: Variant of ``ep.spoken_cards`` whose clips the reveal plays (§3.9 layout).
REVEAL_VARIANT: Final = "target"

#: Metadata written on the stored recording, so the T6.1 browser can tell it apart.
AUDIO_METADATA: Final = {"ep-kind": "review-answer", "ep-source": "review_queue"}

#: A transcriber turns (audio bytes, content type) into the answer verbatim.
Transcriber = Callable[[bytes, str], Awaitable[str]]


# --------------------------------------------------------------------------- #
# Injected seams (object store and transcriber)
# --------------------------------------------------------------------------- #
_audio_store: TTSStore | None = None
_transcriber: Transcriber | None = None


def get_audio_store() -> TTSStore:
    """Process-wide object store for the recordings (MinIO, filesystem or memory)."""
    global _audio_store
    if _audio_store is None:
        _audio_store = build_store()
    return _audio_store


def set_audio_store(store: TTSStore | None) -> None:
    """Install an object store (tests, or a worker with an injected one)."""
    global _audio_store
    _audio_store = store


def set_transcriber(transcriber: Transcriber | None) -> None:
    """Install the verbatim transcriber (the T4.2 worker plugs in here)."""
    global _transcriber
    _transcriber = transcriber


def get_transcriber() -> Transcriber | None:
    """The installed transcriber, or ``None`` when the audio cannot be transcribed."""
    return _transcriber


# --------------------------------------------------------------------------- #
# Injected seam of the CAPT→FSRS rubric (ROADMAP §7 T6.2)
# --------------------------------------------------------------------------- #
#: A CAPT assessor turns (audio bytes, content type, reference text) into the
#: canonical ``acoustic_evidence`` of T5.1 for that take.
CaptAssessor = Callable[[bytes, str, str], Awaitable[Mapping[str, Any]]]

_capt_assessor: CaptAssessor | None = None


def set_capt_assessor(assessor: CaptAssessor | None) -> None:
    """Install the CAPT assessor of the review path (T6.2 integration seam).

    The production wiring is one line at startup::

        set_capt_assessor(rubric.sync_takes_assessor())

    Without an assessor the route keeps the T4.3 behaviour exactly: the semantic
    grader plus ``fallback_without_capt``, with no acoustic call and no extra
    latency.  With one installed, a failure (provider, budget, malformed payload)
    is recorded and the same fallback table applies — the review is never lost.
    """
    global _capt_assessor
    _capt_assessor = assessor


def get_capt_assessor() -> CaptAssessor | None:
    """The installed CAPT assessor, or ``None`` for the T4.3-only path."""
    return _capt_assessor


@dataclass(frozen=True, slots=True)
class CaptAssessment:
    """One CAPT attempt of a review: its evidence, or why it could not happen."""

    evidence: dict[str, Any] | None = None
    failure: review_rubric.CaptFailure | None = None


async def assess_capt(
    data: bytes, content_type: str, reference_text: str
) -> CaptAssessment | None:
    """Assess the recording with the installed CAPT; never fails the review.

    Returns ``None`` when no assessor is installed (the T4.3 path).  A provider,
    budget or contract failure becomes a typed :class:`CaptFailure` so the rubric
    falls back to ``fallback_without_capt`` *and records why* (T6.2 criterion 2).
    """
    assessor = get_capt_assessor()
    if assessor is None:
        return None
    try:
        evidence = await assessor(data, content_type, reference_text)
    except Exception as error:  # noqa: BLE001 - a provider fault must not 500 the review
        logger.warning("the CAPT assessment of a review failed: %s", error)
        return CaptAssessment(failure=review_rubric.capt_failure(error))
    if not isinstance(evidence, Mapping):
        detail = f"assessor returned {type(evidence).__name__}, not an object"
        logger.warning("the CAPT assessment of a review failed: %s", detail)
        return CaptAssessment(
            failure=review_rubric.CaptFailure(code="capt_invalid_evidence", detail=detail)
        )
    return CaptAssessment(evidence=dict(evidence))


# --------------------------------------------------------------------------- #
# Response models
# --------------------------------------------------------------------------- #
class DueCardOut(BaseModel):
    """One queue entry: the cue the learner sees **before** answering.

    ``target_sentence``, ``reference_audio_url`` and the registers are absent on
    purpose — revealing them earlier would destroy the recall the review is
    measuring (acceptance criterion 1 of T4.3).
    """

    card_id: uuid.UUID
    kind: Literal["review", "new"]
    prompt_cue: str
    due_at: datetime | None = None


class ReviewQueueOut(BaseModel):
    """``GET /reviews/due``: the queue plus the counters of the day."""

    items: list[DueCardOut]
    count: int
    limit: int
    due_total: int = Field(description="Every card due now, not just this page")
    new_remaining: int = Field(description="New cards the daily budget still allows")
    new_limit: int = Field(description="flags.yaml['srs'].new_cards_per_day")
    done_today: int = Field(description="Distinct cards reviewed since 00:00 UTC")
    generated_at: datetime


class DeviationOut(BaseModel):
    """One typed difference between the answer and the target (schema enum)."""

    type: str
    quote: str
    expected: str


class SemanticOut(BaseModel):
    """The validated ``review_result`` of Apêndice A.4.

    ``suggested_rating_without_capt`` is the model's own suggestion and stays
    informational; the rating that was logged comes from the rubric.
    """

    model_config = ConfigDict(extra="forbid")

    target_structure_present: bool
    meaning_ok: bool
    deviations: list[DeviationOut]
    suggested_rating_without_capt: int
    reason_pt: str


class RegistersOut(BaseModel):
    """The three registers of the target sentence, revealed after submission."""

    casual: str | None = None
    native: str | None = None
    formal: str | None = None


class AudioVariantOut(BaseModel):
    """One reference clip of the target, already signed (0.75x / 1.0x)."""

    speed: float
    url: str


class RevealOut(BaseModel):
    """Everything the learner sees *after* answering (criterion 1)."""

    target_sentence: str
    target_ipa: str | None = None
    pb_trap_tip: str | None = None
    registers: RegistersOut
    audio: list[AudioVariantOut]
    answer_transcript: str | None = None
    answer_audio_url: str | None = None


class ReviewLoggedOut(BaseModel):
    """``POST /reviews/{card_id}``: what was logged, why, and the reveal."""

    card_id: uuid.UUID
    log_id: int
    rating: int = Field(description="FSRS rating written to the log (1–4)")
    suggested_rating: int | None = Field(
        default=None, description="Rubric rating before any override; null on an override"
    )
    is_override: bool
    mode: str
    status: str
    state: str
    due_at: datetime
    interval_seconds: float
    matched: str | None = Field(default=None, description="Rubric rule that decided the rating")
    reason_pt: str
    rubric_table: str | None = Field(
        default=None,
        description="Table that decided the rating: 'capt' or 'fallback_without_capt'",
    )
    open_studio: bool = Field(
        default=False,
        description="True when the rubric asks the Take Studio to open (Again/Hard)",
    )
    semantic: SemanticOut | None = None
    reveal: RevealOut


# --------------------------------------------------------------------------- #
# Read helpers
# --------------------------------------------------------------------------- #
def http_error(status_code: int, detail: str) -> HTTPException:
    """One ``HTTPException`` with the status/detail pair of this module."""
    return HTTPException(status_code=status_code, detail=detail)


def not_found(card_id: uuid.UUID) -> HTTPException:
    """404 that does not reveal whether the card belongs to somebody else."""
    return http_error(status.HTTP_404_NOT_FOUND, f"spoken card {card_id} not found")


async def count_due(session: AsyncSession, user_id: int, *, now: datetime) -> int:
    """Every card due right now — the ``due_total`` of the queue header.

    The filter mirrors :func:`app.ext.srs.queue.due_cards` and
    ``test_due_total_matches_the_queue`` pins the two together, so the counter can
    never quietly drift from the queue it describes.
    """
    statement = (
        select(func.count())
        .select_from(SpokenCard)
        .where(
            SpokenCard.user_id == user_id,
            SpokenCard.status == "active",
            SpokenCard.due_at.is_not(None),
            SpokenCard.due_at <= now,
        )
    )
    return int((await session.execute(statement)).scalar_one())


async def count_reviews_today(session: AsyncSession, user_id: int, *, now: datetime) -> int:
    """Cards reviewed on the current UTC day — the "feitos" of the progress bar.

    The window is the UTC day, exactly like the new-card budget of
    :func:`app.ext.srs.queue.introduced_today` (ADR-006 defines no learner-local
    day boundary for §3.6). Distinct cards, not log rows: an override appends a
    second row for the same card and must not count as a second review.
    """
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    statement = (
        select(func.count(func.distinct(SpokenReviewLog.card_id)))
        .select_from(SpokenReviewLog)
        .where(
            SpokenReviewLog.user_id == user_id,
            SpokenReviewLog.review_datetime_utc >= day_start,
            SpokenReviewLog.review_datetime_utc < day_start + timedelta(days=1),
        )
    )
    return int((await session.execute(statement)).scalar_one())


def reveal_speeds() -> tuple[float, ...]:
    """The guided speeds of ``review_rubric.yaml`` (``on_again_or_hard.guide_speeds``)."""
    rubric = semantic.load_rubric()
    guide = (rubric.get("on_again_or_hard") or {}).get("guide_speeds") or []
    speeds = tuple(float(speed) for speed in guide)
    return speeds or (0.75, 1.0)


def queue_item(item: QueueItem) -> DueCardOut:
    """Map one :class:`app.ext.srs.queue.QueueItem` to the wire shape."""
    card: SpokenCard = item.card
    kind = item.kind.value if isinstance(item.kind, QueueKind) else str(item.kind)
    return DueCardOut(
        card_id=card.id,
        kind="new" if kind == QueueKind.NEW.value else "review",
        prompt_cue=card.prompt_cue,
        due_at=as_utc(card.due_at) if card.due_at is not None else None,
    )


# --------------------------------------------------------------------------- #
# Audio helpers
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class CardSnapshot:
    """The card fields the reveal needs, read while the session is still open."""

    card_id: uuid.UUID
    user_id: int
    prompt_cue: str
    target_sentence: str
    register_casual: str | None
    register_native: str | None
    register_formal: str | None
    target_ipa: str | None
    pb_trap_tip: str | None
    reference_audio_url: str | None
    status: str


def snapshot(card: SpokenCard) -> CardSnapshot:
    """Freeze one ORM row into a :class:`CardSnapshot`."""
    return CardSnapshot(
        card_id=card.id,
        user_id=card.user_id,
        prompt_cue=card.prompt_cue,
        target_sentence=card.target_sentence,
        register_casual=card.register_casual,
        register_native=card.register_native,
        register_formal=card.register_formal,
        target_ipa=card.target_ipa,
        pb_trap_tip=card.pb_trap_tip,
        reference_audio_url=card.reference_audio_url,
        status=card.status,
    )


async def load_card(card_id: uuid.UUID, *, user_id: int) -> CardSnapshot:
    """The learner's card, or 404/409 when it cannot be answered now."""
    async with session_scope() as session:
        card = await srs_service.get_card(session, card_id)
        if card is None or card.user_id != user_id:
            raise not_found(card_id)
        if card.status in FROZEN_STATUSES:
            raise http_error(
                status.HTTP_409_CONFLICT,
                f"spoken card {card_id} is {card.status}; reactivate it before reviewing",
            )
        return snapshot(card)


async def reference_audio(card: CardSnapshot) -> list[AudioVariantOut]:
    """Signed clips of the target sentence at the guided speeds (0.75x, 1.0x).

    The objects are the ones the T3.4 worker wrote in the §3.9 layout; a clip that
    does not exist yet is simply absent from the list (the UI says so) instead of
    handing the browser a URL that 404s.

    The speed closest to 1.0x is the reference reading, so its clip falls back to
    ``ep.spoken_cards.reference_audio_url`` when the object is missing (the same
    convention as ``app.ext.tts.service``).
    """
    store = get_audio_store()
    speeds = reveal_speeds()
    reference_speed = min(speeds, key=lambda speed: abs(speed - 1.0))
    variants: list[AudioVariantOut] = []
    for speed in speeds:
        key = card_audio_key(str(card.card_id), REVEAL_VARIANT, speed)
        stored = await store.head(key)
        if stored is not None:
            variants.append(AudioVariantOut(speed=speed, url=await store.signed_url(key)))
            continue
        if speed == reference_speed and card.reference_audio_url:
            variants.append(AudioVariantOut(speed=speed, url=card.reference_audio_url))
    return variants


async def store_answer(card_id: uuid.UUID, data: bytes, content_type: str) -> tuple[str, str]:
    """Store the recording under the §3.9 ``takes/`` layout; return (key, signed URL)."""
    take_id = uuid.uuid4()
    key = take_key(str(card_id), str(take_id))
    await get_audio_store().put(
        key,
        data,
        cache_key=hashlib.sha256(data).hexdigest(),
        content_type=content_type or "application/octet-stream",
        metadata={**AUDIO_METADATA, "ep-take": str(take_id)},
    )
    return key, await get_audio_store().signed_url(key)


async def resolve_transcript(
    data: bytes | None, content_type: str, supplied: str | None
) -> str | None:
    """The answer verbatim: the one sent with the request, or the installed transcriber."""
    text = (supplied or "").strip()
    if text:
        return text
    transcriber = get_transcriber()
    if transcriber is None or data is None:
        return None
    try:
        return (await transcriber(data, content_type)).strip() or None
    except Exception as error:  # noqa: BLE001 - a provider fault must not 500 the review
        logger.warning("the review transcriber failed: %s", error)
        return None


# --------------------------------------------------------------------------- #
# GET /reviews/due
# --------------------------------------------------------------------------- #
@router.get("/reviews/due", response_model=ReviewQueueOut)
async def get_due_reviews(
    user: Annotated[CurrentUser, Depends(current_user)],
    limit: Annotated[int, Query(ge=0, le=100)] = DEFAULT_LIMIT,
) -> ReviewQueueOut:
    """The review queue: situational cue only, due cards first (``§3.7``)."""
    now = utcnow()
    async with session_scope() as session:
        items = await srs_service.get_due(session, user.id, limit, now=now)
        new_remaining = await srs_service.next_new_count(session, user.id, now=now)
        due_total = await count_due(session, user.id, now=now)
        done_today = await count_reviews_today(session, user.id, now=now)
    # A `proposed` card is a proposal until the report screen accepts it (T4.4:
    # "aceitar / editar / descartar antes de entrar no FSRS"). `new_cards()` of
    # T3.2 still lists `proposed` as reviewable, so the route drops it instead of
    # reviewing an unaccepted card; nothing enters FSRS before the accept.
    queue = [queue_item(item) for item in items if item.card.status == "active"]
    return ReviewQueueOut(
        items=queue,
        count=len(queue),
        limit=limit,
        due_total=due_total,
        new_remaining=new_remaining,
        new_limit=load_srs_config().new_cards_per_day,
        done_today=done_today,
        generated_at=now,
    )


# --------------------------------------------------------------------------- #
# POST /reviews/{card_id}
# --------------------------------------------------------------------------- #
@router.post("/reviews/{card_id}", response_model=ReviewLoggedOut)
async def submit_review(
    card_id: uuid.UUID,
    user: Annotated[CurrentUser, Depends(current_user)],
    audio: Annotated[UploadFile | None, File()] = None,
    transcript: Annotated[str | None, Form(max_length=4000)] = None,
    onset_latency_ms: Annotated[int | None, Form(ge=0, le=MAX_ONSET_MS)] = None,
    override_rating: Annotated[int | None, Form(ge=1, le=4)] = None,
) -> ReviewLoggedOut:
    """Grade one spoken answer (or log the learner's override) and reveal the target.

    Either an answer (``audio`` + ``transcript`` + ``onset_latency_ms``) or a manual
    correction (``override_rating``) — never both in the same request.
    """
    now = utcnow()
    card = await load_card(card_id, user_id=user.id)

    if override_rating is not None:
        if audio is not None or transcript:
            raise http_error(
                HTTP_422_UNPROCESSABLE,
                "override_rating cannot be combined with audio/transcript: send the "
                "correction alone, the original answer is already logged",
            )
        return await _log_and_answer(
            card,
            user_id=user.id,
            rating=override_rating,
            semantic_json={
                "override": {
                    "rating": override_rating,
                    "at": now.isoformat(),
                    "source": "learner_adjustment",
                },
                "reason_pt": "Nota ajustada manualmente pelo aluno.",
            },
            reason_pt="Nota ajustada manualmente por você; a sugestão da rubrica fica registrada "
            "na revisão original.",
            matched=None,
            semantic=None,
            suggested_rating=None,
            latency_ms=onset_latency_ms,
            is_override=True,
            now=now,
        )

    if audio is None:
        raise http_error(HTTP_422_UNPROCESSABLE, "audio is required to answer a card")
    if onset_latency_ms is None:
        raise http_error(
            HTTP_422_UNPROCESSABLE,
            "onset_latency_ms is required: it is the speech onset measured by the client",
        )
    # Refuse an oversized upload before reading it (Starlette knows the size from
    # the multipart headers; the post-read check stays as the authoritative one).
    if audio.size is not None and audio.size > MAX_AUDIO_BYTES:
        raise http_error(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"audio must be at most {MAX_AUDIO_BYTES} bytes, got {audio.size}",
        )
    data = await audio.read()
    if not data:
        raise http_error(HTTP_422_UNPROCESSABLE, "audio is empty")
    if len(data) > MAX_AUDIO_BYTES:
        raise http_error(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"audio must be at most {MAX_AUDIO_BYTES} bytes, got {len(data)}",
        )
    content_type = audio.content_type or "application/octet-stream"
    answer = await resolve_transcript(data, content_type, transcript)
    if answer is None:
        raise http_error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "no transcript was sent and no transcriber is installed: send the answer "
            "verbatim (the semantic check needs the text)",
        )

    grading = await _grade(card, answer, onset_latency_ms=onset_latency_ms, now=now)
    # T6.2 seam: when a CAPT assessor is installed the take is rated by the full
    # CAPT→FSRS table; a failure is recorded and the T4.3 fallback applies.
    capt = await assess_capt(data, content_type, card.target_sentence)
    review: review_rubric.ReviewGrading | None = None
    if capt is not None:
        review = review_rubric.evaluate_review(
            review_result=grading.result,
            transcript=answer,
            onset_latency_ms=onset_latency_ms,
            evidence=capt.evidence,
            capt_failure=capt.failure,
        )
    take_object_key, take_url = await store_answer(card_id, data, content_type)
    if review is not None:
        decision: review_rubric.RubricDecision | semantic.RatingDecision = review.decision
        semantic_json: dict[str, Any] = dict(review.as_semantic_json())
        scores: review_rubric.ReviewScores | None = review.scores
        open_studio = review.open_studio
        rubric_table = review.table
    else:
        decision = grading.decision
        semantic_json = dict(grading.as_semantic_json())
        scores = None
        open_studio = review_rubric.studio_plan(decision.rating)["open_studio"]
        rubric_table = review_rubric.FALLBACK_TABLE
    semantic_json.update(
        {
            "transcript": answer,
            "take_key": take_object_key,
            "onset_latency_ms": onset_latency_ms,
        }
    )
    return await _log_and_answer(
        card,
        user_id=user.id,
        rating=decision.rating,
        semantic_json=semantic_json,
        reason_pt=decision.reason_pt,
        matched=decision.key,
        semantic=SemanticOut(
            target_structure_present=bool(grading.result["target_structure_present"]),
            meaning_ok=bool(grading.result["meaning_ok"]),
            deviations=[
                DeviationOut(
                    type=str(item["type"]),
                    quote=str(item["quote"]),
                    expected=str(item["expected"]),
                )
                for item in grading.result["deviations"]
            ],
            suggested_rating_without_capt=int(
                grading.result["suggested_rating_without_capt"]
            ),
            reason_pt=str(grading.result["reason_pt"]),
        ),
        suggested_rating=decision.rating,
        latency_ms=onset_latency_ms,
        is_override=False,
        now=now,
        answer_transcript=answer,
        answer_audio_url=take_url,
        audio_bytes=len(data),
        content_type=content_type,
        scores=scores,
        open_studio=bool(open_studio),
        rubric_table=rubric_table,
    )


async def _grade(
    card: CardSnapshot, answer: str, *, onset_latency_ms: int, now: datetime
) -> semantic.SemanticGrading:
    """Run the semantic grader, mapping its typed errors to HTTP statuses."""
    try:
        return await semantic.grade_answer(
            prompt_cue=card.prompt_cue,
            target_sentence=card.target_sentence,
            transcript=answer,
            onset_latency_ms=onset_latency_ms,
        )
    except semantic.SemanticInputError as error:
        raise http_error(HTTP_422_UNPROCESSABLE, str(error)) from error
    except (semantic.SemanticAnswerError, semantic.SemanticUnavailable) as error:
        logger.warning("review %s could not be graded: %s", card.card_id, error)
        raise http_error(
            status.HTTP_502_BAD_GATEWAY,
            f"the semantic grader could not rate this answer: {error}",
        ) from error


async def _log_and_answer(
    card: CardSnapshot,
    *,
    user_id: int,
    rating: int,
    semantic_json: dict[str, Any],
    reason_pt: str,
    matched: str | None,
    semantic: SemanticOut | None,
    suggested_rating: int | None,
    latency_ms: int | None,
    is_override: bool,
    now: datetime,
    answer_transcript: str | None = None,
    answer_audio_url: str | None = None,
    audio_bytes: int | None = None,
    content_type: str | None = None,
    scores: review_rubric.ReviewScores | None = None,
    open_studio: bool = False,
    rubric_table: str | None = None,
) -> ReviewLoggedOut:
    """Append the review, publish ``review.logged`` and build the reveal."""
    outcome = await _append_review(
        card.card_id,
        user_id=user_id,
        rating=rating,
        semantic_json=semantic_json,
        latency_ms=latency_ms,
        is_override=is_override,
        now=now,
        scores=scores,
    )
    await publish_review_logged(outcome)
    logger.info(
        "review %s card=%s rating=%s override=%s bytes=%s type=%s",
        outcome.log_id,
        card.card_id,
        rating,
        is_override,
        audio_bytes,
        content_type,
    )
    reveal = RevealOut(
        target_sentence=card.target_sentence,
        target_ipa=card.target_ipa,
        pb_trap_tip=card.pb_trap_tip,
        registers=RegistersOut(
            casual=card.register_casual,
            native=card.register_native,
            formal=card.register_formal,
        ),
        audio=await reference_audio(card),
        answer_transcript=answer_transcript,
        answer_audio_url=answer_audio_url,
    )
    return ReviewLoggedOut(
        card_id=card.card_id,
        log_id=outcome.log_id,
        rating=outcome.rating,
        suggested_rating=suggested_rating,
        is_override=is_override,
        mode=outcome.mode,
        status=outcome.status,
        state=outcome.state,
        due_at=outcome.due_at,
        interval_seconds=outcome.interval_seconds,
        matched=matched,
        reason_pt=reason_pt,
        rubric_table=rubric_table,
        open_studio=open_studio,
        semantic=semantic,
        reveal=reveal,
    )


async def _append_review(
    card_id: uuid.UUID,
    *,
    user_id: int,
    rating: int,
    semantic_json: dict[str, Any],
    latency_ms: int | None,
    is_override: bool,
    now: datetime,
    scores: review_rubric.ReviewScores | None = None,
) -> ReviewOutcome:
    """The only write path: :func:`app.ext.srs.service.log_review` (T3.2)."""
    try:
        async with session_scope() as session:
            return await srs_service.log_review(
                session,
                card_id,
                rating,
                REVIEW_MODE,
                user_id=user_id,
                pron_score=scores.pron if scores is not None else None,
                prosody_score=scores.prosody if scores is not None else None,
                fluency_score=scores.fluency if scores is not None else None,
                recall_latency_ms=latency_ms,
                heard_ipa=scores.heard_ipa if scores is not None else None,
                semantic_json=semantic_json,
                is_override=is_override,
                now=now,
                commit=False,
            )
    except CardNotFoundError as error:
        raise not_found(card_id) from error
    except CardNotReviewableError as error:
        raise http_error(status.HTTP_409_CONFLICT, str(error)) from error
    except (InvalidRatingError, InvalidModeError, InvalidMetricError) as error:
        raise http_error(HTTP_422_UNPROCESSABLE, str(error)) from error


__all__ = [
    "AUDIO_METADATA",
    "CardSnapshot",
    "MAX_AUDIO_BYTES",
    "MAX_ONSET_MS",
    "REVEAL_VARIANT",
    "REVIEW_MODE",
    "DeviationOut",
    "DueCardOut",
    "ReviewLoggedOut",
    "ReviewQueueOut",
    "RevealOut",
    "SemanticOut",
    "count_due",
    "count_reviews_today",
    "get_audio_store",
    "get_transcriber",
    "load_card",
    "queue_item",
    "reference_audio",
    "resolve_transcript",
    "reveal_speeds",
    "router",
    "set_audio_store",
    "set_transcriber",
    "snapshot",
    "store_answer",
]


# --------------------------------------------------------------------------- #
# T4.4 — session report and the card decision (ROADMAP §4.1, §7 T4.4)
#
# This block is the T4.4 row of §6.3. `PATCH /cards/{id}` belongs next to the
# review queue because the queue is exactly where an accepted card lands, and
# `GET /sessions/{id}/insights` is served from this module too: `api/sessions.py`
# is T3.3's file and only accepts one appended router entry per task (§6.3), while
# this module already owns the spoken-card domain.
#
# The screen it feeds shows, for every finding, the literal quote **and** the
# player of that turn; the audio lives in MinIO under the §3.9 layout and is only
# ever handed to the browser as a signed URL minted here.
# --------------------------------------------------------------------------- #

#: `ep.spoken_cards.status` values (§3.5).
CARD_PROPOSED: Final = "proposed"
CARD_ACTIVE: Final = "active"
CARD_SUSPENDED: Final = "suspended"
CARD_ARCHIVED: Final = "archived"

CARD_STATUSES: Final[frozenset[str]] = frozenset(
    {CARD_PROPOSED, CARD_ACTIVE, CARD_SUSPENDED, CARD_ARCHIVED}
)

#: Statuses the learner can ask for. `proposed` is not one of them: a card is
#: proposed once, by the synthesizer (T3.5).
PATCHABLE_STATUSES: Final[frozenset[str]] = frozenset(
    {CARD_ACTIVE, CARD_SUSPENDED, CARD_ARCHIVED}
)

#: Allowed transitions. Re-sending the current status is an idempotent no-op, so a
#: double click never fails the second request; `archived` (discarded) is terminal.
CARD_TRANSITIONS: Final[dict[str, frozenset[str]]] = {
    CARD_PROPOSED: frozenset({CARD_ACTIVE, CARD_ARCHIVED}),
    CARD_ACTIVE: frozenset({CARD_SUSPENDED, CARD_ARCHIVED}),
    CARD_SUSPENDED: frozenset({CARD_ACTIVE, CARD_ARCHIVED}),
    CARD_ARCHIVED: frozenset(),
}


class CardDecisionError(ValueError):
    """Base of the `PATCH /cards/{id}` failures (mapped to HTTP by the route)."""


class SpokenCardNotFound(CardDecisionError):
    """The card does not exist or belongs to another learner (``404``)."""


class InvalidCardTransition(CardDecisionError):
    """The requested status is not reachable from the current one (``409``)."""


class InvalidCardField(CardDecisionError):
    """A field of the body is empty, of the wrong type or too long (``422``)."""


class SessionNotFound(LookupError):
    """The voice session does not exist or belongs to another learner (``404``)."""


class InsightsNotReady(LookupError):
    """The session exists but the synthesizer has not written the report (``409``)."""


def card_field_limits() -> dict[str, int]:
    """`maxLength`/`maxItems` of the editable card fields, from §4.1's schema.

    The contract is canonical in ``content/schemas/session_insights.json`` (§3.8):
    the limits are read from it instead of being copied here. The literals below are
    only a safety net for a schema that lost a key, and they match the committed one.
    """
    from app.ext.insights.contracts import insights_schema

    definitions = insights_schema().get("$defs") or {}
    card = definitions.get("card") or {}
    registers = definitions.get("registers") or {}
    properties = card.get("properties") or {}
    register_properties = registers.get("properties") or {}
    tag_property = properties.get("tags") or {}
    tag_items = tag_property.get("items") or {}

    def limit(node: dict[str, Any], name: str, fallback: int) -> int:
        value = (node.get(name) or {}).get("maxLength")
        return int(value) if isinstance(value, int) else fallback

    return {
        "prompt_cue": limit(properties, "prompt_cue_pt", 300),
        "target_sentence": limit(properties, "target_sentence", 300),
        "target_ipa": limit(properties, "target_ipa", 300),
        "pb_trap_tip": limit(properties, "pb_trap_tip_pt", 300),
        "register": limit(register_properties, "casual", 300),
        "tag": int(tag_items.get("maxLength") or 32),
        "tags": int(tag_property.get("maxItems") or 8),
    }


# --------------------------------------------------------------------------- #
# Wire models of T4.4
# --------------------------------------------------------------------------- #
class RegistersPatch(BaseModel):
    """Registers of a card in a PATCH body; only the keys sent are changed."""

    model_config = ConfigDict(extra="forbid")

    casual: str | None = Field(default=None, max_length=400)
    native: str | None = Field(default=None, max_length=400)
    formal: str | None = Field(default=None, max_length=400)


class CardPatch(BaseModel):
    """Body of ``PATCH /cards/{id}``: accept, edit or discard a proposed card.

    Every field is optional and only the ones present change — a PATCH, never a
    replacement. The names are the ones of §4.1 (``prompt_cue``, ``registers``,
    ``pb_trap_tip``), so the frontend can send back what the report handed it.
    """

    model_config = ConfigDict(extra="forbid")

    status: Literal["active", "archived", "suspended"] | None = None
    prompt_cue: str | None = Field(default=None, max_length=400)
    target_sentence: str | None = Field(default=None, max_length=400)
    registers: RegistersPatch | None = None
    target_ipa: str | None = Field(default=None, max_length=400)
    pb_trap_tip: str | None = Field(default=None, max_length=400)
    tags: list[str] | None = Field(default=None, max_length=12)

    def changes(self) -> dict[str, Any]:
        """Only the fields present in the request, nested registers included."""
        return self.model_dump(exclude_unset=True)


class ReportCardOut(BaseModel):
    """One persisted card of the session, as the report consumes it."""

    card_id: uuid.UUID
    status: str
    prompt_cue: str
    target_sentence: str
    registers: RegistersOut
    #: Flat mirrors of ``registers`` (kept for the review queue of T4.3).
    register_casual: str | None = None
    register_native: str | None = None
    register_formal: str | None = None
    target_ipa: str | None = None
    pb_trap_tip: str | None = None
    tags: list[str] = Field(default_factory=list)
    reference_audio_url: str | None = None
    due_at: datetime | None = None
    error_node_id: uuid.UUID | None = None


class CardOut(ReportCardOut):
    """``PATCH /cards/{id}`` answer: the card plus whether anything changed."""

    updated: bool = False


class EvidenceTurnOut(BaseModel):
    """One cited turn: its signed audio and its verbatim, never a paraphrase."""

    utterance_id: str
    audio_url: str | None = None
    transcript_verbatim: str | None = None
    turn_index: int | None = None
    duration_ms: int | None = None


class ReportActivityOut(BaseModel):
    """One persisted activity of the session, with the Portuguese "porquê"."""

    activity_id: uuid.UUID
    type: str
    strand: str
    title: str
    why_pt: str
    estimated_minutes: int
    status: str
    error_node_id: uuid.UUID | None = None


class SessionReportOut(BaseModel):
    """``GET /sessions/{id}/insights``: the document plus what it cites.

    ``insights`` is the canonical ``SessionInsights`` document exactly as T3.5
    validated and stored it (``ep.session_insights.insights_json``); the extra
    fields are what the screen needs and the document cannot carry — the signed
    audio of each cited turn and the ids of the persisted cards and activities.
    """

    session_id: uuid.UUID
    version: int
    model: str
    created_at: datetime | None = None
    insights: dict[str, Any]
    evidence: dict[str, EvidenceTurnOut]
    cards: list[ReportCardOut]
    activities: list[ReportActivityOut]


# --------------------------------------------------------------------------- #
# Service layer of T4.4 (unit-tested without HTTP)
# --------------------------------------------------------------------------- #
def _clean_text(value: object, field: str, limit: int, *, required: bool) -> str | None:
    """Strip and validate one free-text field; ``None`` clears an optional one."""
    if value is None:
        if required:
            raise InvalidCardField(f"{field} cannot be null")
        return None
    if not isinstance(value, str):
        raise InvalidCardField(f"{field} must be a string")
    text = value.strip()
    if not text:
        if required:
            raise InvalidCardField(f"{field} cannot be empty")
        return None
    if len(text) > limit:
        raise InvalidCardField(f"{field} must be at most {limit} characters, got {len(text)}")
    return text


def normalise_card_changes(changes: dict[str, Any]) -> dict[str, Any]:
    """Validate a PATCH body and map it to ``ep.spoken_cards`` column names.

    Raises :class:`InvalidCardField` for an empty required text, an unknown status
    or a list that exceeds the contract. Clearing an optional text is explicit:
    sending ``null`` (or an empty string) sets the column to ``NULL``.
    """
    limits = card_field_limits()
    cleaned: dict[str, Any] = {}
    unknown = set(changes) - {
        "status",
        "prompt_cue",
        "target_sentence",
        "registers",
        "target_ipa",
        "pb_trap_tip",
        "tags",
    }
    if unknown:
        raise InvalidCardField(f"unknown card fields: {sorted(unknown)}")

    for name in ("prompt_cue", "target_sentence"):
        if name in changes:
            cleaned[name] = _clean_text(changes[name], name, limits[name], required=True)
    for name in ("target_ipa", "pb_trap_tip"):
        if name in changes:
            cleaned[name] = _clean_text(changes[name], name, limits[name], required=False)

    if "registers" in changes:
        registers = changes["registers"] or {}
        if not isinstance(registers, dict):
            raise InvalidCardField("registers must be an object")
        for key in ("casual", "native", "formal"):
            if key not in registers:
                continue
            cleaned[f"register_{key}"] = _clean_text(
                registers[key], f"registers.{key}", limits["register"], required=False
            )

    if "tags" in changes:
        tags = changes["tags"]
        if tags is None:
            raise InvalidCardField("tags cannot be null; send [] to clear them")
        if not isinstance(tags, list):
            raise InvalidCardField("tags must be a list of strings")
        if len(tags) > limits["tags"]:
            raise InvalidCardField(
                f"tags must have at most {limits['tags']} items, got {len(tags)}"
            )
        unique: list[str] = []
        for tag in tags:
            text = _clean_text(tag, "tags[]", limits["tag"], required=True)
            if text is not None and text not in unique:
                unique.append(text)
        cleaned["tags"] = unique

    if "status" in changes:
        status_value = changes["status"]
        if not isinstance(status_value, str) or status_value not in PATCHABLE_STATUSES:
            raise InvalidCardField(
                f"status must be one of {sorted(PATCHABLE_STATUSES)}, got {status_value!r}"
            )
        cleaned["status"] = status_value
    return cleaned


def next_card_status(current: str, requested: str | None) -> str:
    """Status after the decision; same status is a no-op, the rest follow §3.5."""
    if requested is None or requested == current:
        return current
    if current not in CARD_TRANSITIONS:
        raise InvalidCardTransition(
            f"spoken card status {current!r} is not one of {sorted(CARD_STATUSES)}"
        )
    allowed = CARD_TRANSITIONS[current]
    if requested not in allowed:
        raise InvalidCardTransition(
            f"cannot move a {current} spoken card to {requested} (allowed: {sorted(allowed)})"
        )
    return requested


async def get_spoken_card(
    session: AsyncSession, card_id: uuid.UUID, *, user_id: int
) -> SpokenCard:
    """The learner's card, or :class:`SpokenCardNotFound` (same 404 for everybody)."""
    card = await srs_service.get_card(session, card_id)
    if card is None or card.user_id != user_id:
        raise SpokenCardNotFound(f"spoken card {card_id} not found")
    return card


def card_columns(row: SpokenCard) -> dict[str, Any]:
    """The card fields the report and the decision answer share."""
    return {
        "card_id": row.id,
        "status": row.status,
        "prompt_cue": row.prompt_cue,
        "target_sentence": row.target_sentence,
        "registers": RegistersOut(
            casual=row.register_casual,
            native=row.register_native,
            formal=row.register_formal,
        ),
        "register_casual": row.register_casual,
        "register_native": row.register_native,
        "register_formal": row.register_formal,
        "target_ipa": row.target_ipa,
        "pb_trap_tip": row.pb_trap_tip,
        "tags": [str(tag) for tag in (row.tags or [])],
        "due_at": as_utc(row.due_at) if row.due_at is not None else None,
        "error_node_id": row.error_node_id,
    }


async def card_audio_url(row: SpokenCard) -> str | None:
    """Signed clip of the target sentence, re-signed when the object still exists.

    The stored ``reference_audio_url`` is a signed URL minted by T3.4 and it expires
    (``EP_SIGNED_URL_TTL_S``, 15 min by default), so the report re-signs the §3.9
    object instead of handing the browser a dead link.
    """
    try:
        variants = await reference_audio(snapshot(row))
    except Exception as error:  # noqa: BLE001 - a missing clip never fails the report
        logger.warning("could not sign the audio of card %s: %s", row.id, error)
        return None
    if not variants:
        return None
    for variant in variants:
        if abs(variant.speed - 1.0) < 1e-9:
            return variant.url
    return variants[0].url


async def apply_card_patch(
    session: AsyncSession,
    card_id: uuid.UUID,
    *,
    user_id: int,
    changes: dict[str, Any],
    now: datetime | None = None,
) -> CardOut:
    """Accept, edit or discard one proposed card before it enters FSRS (T4.4).

    * **accept** — ``status: active``; a card without ``due_at`` becomes due now, so
      the review queue (:func:`app.ext.srs.queue.due_cards`) can see it at once;
    * **edit** — any of ``prompt_cue``, ``target_sentence``, ``registers``,
      ``target_ipa``, ``pb_trap_tip`` and ``tags``; the card keeps its status, so
      editing never schedules anything;
    * **discard** — ``status: archived``; terminal, the card never enters FSRS.

    Text edits are allowed on any status: they cannot schedule anything. Only the
    status machine is restricted (:data:`CARD_TRANSITIONS`).
    """
    row = await get_spoken_card(session, card_id, user_id=user_id)
    cleaned = normalise_card_changes(changes)
    requested_status = cleaned.pop("status", None)
    status_after = next_card_status(row.status, requested_status)
    updated = False
    for column, value in cleaned.items():
        if getattr(row, column) != value:
            setattr(row, column, value)
            updated = True
    if status_after != row.status:
        row.status = status_after
        updated = True
        if status_after == CARD_ACTIVE and row.due_at is None:
            row.due_at = as_utc(now) if now is not None else utcnow()
    await session.flush()
    if updated:
        logger.info(
            "card decision %s: status=%s updated=%s", row.id, row.status, updated
        )
    columns = card_columns(row)
    columns["reference_audio_url"] = await card_audio_url(row)
    return CardOut(**columns, updated=updated)


def _uuid_or_none(value: object) -> uuid.UUID | None:
    """Parse a cited ``utteranceRef``; the contract allows ids that are not uuids."""
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def _collect_utterance_ids(values: object, collected: list[str]) -> None:
    """Append the ``utteranceRef`` ids of one list, preserving the document order."""
    if not isinstance(values, (list, tuple)):
        return
    for value in values:
        if isinstance(value, str) and value and value not in collected:
            collected.append(value)


def referenced_utterance_ids(document: dict[str, Any]) -> list[str]:
    """Every ``utterance_id`` the document cites, without duplicates (§4.1)."""
    collected: list[str] = []

    def evidence_of(value: object) -> None:
        if isinstance(value, dict):
            _collect_utterance_ids(value.get("evidence"), collected)

    for pattern in document.get("error_patterns") or []:
        if isinstance(pattern, dict):
            for item in pattern.get("evidence") or []:
                if isinstance(item, dict):
                    _collect_utterance_ids([item.get("utterance_id")], collected)
    for collocation in document.get("collocations_missed") or []:
        evidence_of(collocation)
    evidence_of(document.get("pragmatic_note"))
    for statement in document.get("strengths") or []:
        evidence_of(statement)
    for word in document.get("suggested_words") or []:
        evidence_of(word)
    for finding in document.get("pronunciation_findings") or []:
        if isinstance(finding, dict):
            _collect_utterance_ids([finding.get("utterance_id")], collected)
    return collected


async def sign_utterance_audio(
    audio_s3_uri: str | None, *, store: TTSStore | None = None
) -> str | None:
    """Signed URL of one stored turn; ``None`` when there is no audio to play."""
    key = object_key(audio_s3_uri)
    if key is None:
        return None
    try:
        return await (store or get_audio_store()).signed_url(key)
    except Exception as error:  # noqa: BLE001 - a missing turn audio never 500s the report
        logger.warning("could not sign the turn audio %r: %s", key, error)
        return None


def object_key(audio_s3_uri: str | None) -> str | None:
    """Object key of a stored turn: accepts ``s3://bucket/key`` and a bare key."""
    if not audio_s3_uri:
        return None
    text = str(audio_s3_uri).strip()
    if not text:
        return None
    if text.startswith("s3://"):
        _, _, key = text[len("s3://") :].partition("/")
        return key or None
    return text


async def load_evidence(
    session: AsyncSession,
    session_id: uuid.UUID,
    referenced: list[str],
    *,
    user_id: int,
    store: TTSStore | None = None,
) -> dict[str, EvidenceTurnOut]:
    """The cited turns of the session, with the signed audio of each one."""
    parsed = {raw: _uuid_or_none(raw) for raw in referenced}
    wanted = sorted({value for value in parsed.values() if value is not None})
    rows: dict[uuid.UUID, Utterance] = {}
    if wanted:
        statement = select(Utterance).where(
            Utterance.id.in_(wanted),
            Utterance.session_id == session_id,
            Utterance.user_id == user_id,
        )
        rows = {row.id: row for row in (await session.execute(statement)).scalars().all()}
    evidence: dict[str, EvidenceTurnOut] = {}
    for raw in referenced:
        identifier = parsed[raw]
        utterance = rows.get(identifier) if identifier is not None else None
        evidence[raw] = EvidenceTurnOut(
            utterance_id=raw,
            audio_url=await sign_utterance_audio(
                utterance.audio_s3_uri if utterance is not None else None, store=store
            ),
            transcript_verbatim=utterance.transcript_verbatim if utterance is not None else None,
            turn_index=utterance.turn_index if utterance is not None else None,
            duration_ms=utterance.duration_ms if utterance is not None else None,
        )
    return evidence


async def load_report_cards(
    session: AsyncSession, session_id: uuid.UUID, *, user_id: int
) -> list[ReportCardOut]:
    """The cards the insights of this session created, newest last."""
    statement = (
        select(SpokenCard)
        .where(SpokenCard.user_id == user_id, SpokenCard.source_session_id == session_id)
        .order_by(SpokenCard.created_at, SpokenCard.id)
    )
    rows = (await session.execute(statement)).scalars().all()
    cards: list[ReportCardOut] = []
    for row in rows:
        columns = card_columns(row)
        columns["reference_audio_url"] = await card_audio_url(row)
        cards.append(ReportCardOut(**columns))
    return cards


async def load_report_activities(
    session: AsyncSession, session_id: uuid.UUID, *, user_id: int
) -> list[ReportActivityOut]:
    """The activities the insights of this session created (T7.1 completes them)."""
    statement = (
        select(Activity)
        .where(Activity.user_id == user_id, Activity.source_session_id == session_id)
        .order_by(Activity.id)
    )
    rows = (await session.execute(statement)).scalars().all()
    return [
        ReportActivityOut(
            activity_id=row.id,
            type=row.type,
            strand=row.strand,
            title=row.title,
            why_pt=row.why_pt,
            estimated_minutes=int(row.estimated_minutes),
            status=row.status,
            error_node_id=row.error_node_id,
        )
        for row in rows
    ]


async def load_session_report(
    session: AsyncSession,
    session_id: uuid.UUID,
    *,
    user_id: int,
    store: TTSStore | None = None,
) -> SessionReportOut:
    """The report of one session: latest insights row + evidence + rows (T4.4)."""
    voice_session = await session.get(VoiceSession, session_id)
    if voice_session is None or voice_session.user_id != user_id:
        raise SessionNotFound(f"voice session {session_id} not found")
    statement = (
        select(SessionInsight)
        .where(SessionInsight.session_id == session_id)
        .order_by(SessionInsight.version.desc())
        .limit(1)
    )
    insight = (await session.execute(statement)).scalar_one_or_none()
    if insight is None:
        raise InsightsNotReady(f"session {session_id} has no insights yet")
    document = dict(insight.insights_json or {})
    return SessionReportOut(
        session_id=session_id,
        version=int(insight.version),
        model=insight.model,
        created_at=as_utc(insight.created_at) if insight.created_at is not None else None,
        insights=document,
        evidence=await load_evidence(
            session,
            session_id,
            referenced_utterance_ids(document),
            user_id=user_id,
            store=store,
        ),
        cards=await load_report_cards(session, session_id, user_id=user_id),
        activities=await load_report_activities(session, session_id, user_id=user_id),
    )


# --------------------------------------------------------------------------- #
# Routes of T4.4
# --------------------------------------------------------------------------- #
@router.get("/sessions/{session_id}/insights", response_model=SessionReportOut)
async def get_session_insights(
    session_id: uuid.UUID,
    user: Annotated[CurrentUser, Depends(current_user)],
) -> SessionReportOut:
    """Report of a finished session (``GET /sessions/{id}/insights``, §3.7)."""
    try:
        async with session_scope() as session:
            return await load_session_report(session, session_id, user_id=user.id)
    except SessionNotFound as error:
        raise http_error(status.HTTP_404_NOT_FOUND, str(error)) from error
    except InsightsNotReady as error:
        raise http_error(status.HTTP_409_CONFLICT, str(error)) from error


@router.patch("/cards/{card_id}", response_model=CardOut)
async def patch_card(
    card_id: uuid.UUID,
    body: CardPatch,
    user: Annotated[CurrentUser, Depends(current_user)],
) -> CardOut:
    """Accept, edit or discard one card before it enters FSRS (``§3.7``)."""
    try:
        async with session_scope() as session:
            return await apply_card_patch(
                session, card_id, user_id=user.id, changes=body.changes()
            )
    except SpokenCardNotFound as error:
        raise not_found(card_id) from error
    except InvalidCardTransition as error:
        raise http_error(status.HTTP_409_CONFLICT, str(error)) from error
    except InvalidCardField as error:
        raise http_error(HTTP_422_UNPROCESSABLE, str(error)) from error


#: Names added by the T4.4 block; appended so the T4.3 list above stays untouched.
__all__ += [
    "CARD_ACTIVE",
    "CARD_ARCHIVED",
    "CARD_PROPOSED",
    "CARD_STATUSES",
    "CARD_SUSPENDED",
    "CARD_TRANSITIONS",
    "PATCHABLE_STATUSES",
    "CardDecisionError",
    "CardOut",
    "CardPatch",
    "EvidenceTurnOut",
    "InsightsNotReady",
    "InvalidCardField",
    "InvalidCardTransition",
    "ReportActivityOut",
    "ReportCardOut",
    "RegistersPatch",
    "SessionNotFound",
    "SessionReportOut",
    "SpokenCardNotFound",
    "apply_card_patch",
    "card_audio_url",
    "card_columns",
    "card_field_limits",
    "get_spoken_card",
    "load_evidence",
    "load_report_activities",
    "load_report_cards",
    "load_session_report",
    "next_card_status",
    "normalise_card_changes",
    "object_key",
    "referenced_utterance_ids",
    "sign_utterance_audio",
]


#: Names added by the T6.2 CAPT→FSRS seam; appended so the lists above stay untouched.
__all__ += [
    "CaptAssessment",
    "CaptAssessor",
    "assess_capt",
    "get_capt_assessor",
    "set_capt_assessor",
]
