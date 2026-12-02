"""``/api/ext/takes`` — the Estúdio de Takes (ROADMAP §3.7, §7 T6.1).

The studio is the retraining loop of the oral cycle (§3.4): when the review gives
*Again* or *Hard*, the learner rehearses the audited sentence with the native audio
at 0.75x / 1.0x / 1.15x and records a **new take**; the take is re-evaluated by the
synchronous CAPT path of T5.1 (:mod:`app.ext.capt.sync_takes`) and the screen marks
each word of the sentence in amber (70–79) or red (< 70), with a tooltip showing the
expected vs heard IPA and the PB→EN tip of the taxonomy.

Three routes:

* ``GET /takes/{card_id}`` — everything the studio needs to open: the card, its
  three register variants with the guided audio of the T3.4 cache, the take
  history with the best score and the current practice *attempt*;
* ``POST /takes`` — one recording (multipart) re-evaluated **synchronously**
  (``evaluate_take``: one request per locale pass, no event bus, no worker;
  < 2 s p50) and persisted as ``takes/{card}/{take}.wav`` plus its JSON record;
* ``GET /takes/{card_id}/history`` — the take history of the card with the best
  take.

Contract decisions worth knowing:

* **Evidence is the only judge.** A take is scored from the canonical
  ``acoustic_evidence`` of T5.1 (accuracy per word, expected vs heard phonemes,
  taxonomy deviations); nothing here guesses pronunciation (principle P3). The
  PB hint text comes from ``content/taxonomy/pb_en.yaml`` (T0.4) — never from the
  donor project, whose L1 table is Mandarin.
* **The repetition cap is per practice attempt.** ``content/protocols/shadowing.yaml``
  (5–8 repetitions per passage) plus ``content/rubrics/review_rubric.yaml``
  (``on_again_or_hard.max_reps_per_passage``) bound the loop; an *attempt* is the
  studio session, kept open while the last take is younger than the protocol's
  session window (10–15 min). The eighth take answers ``fatigue=true`` and
  ``suggest_other_passage=true``; a ninth take of the same attempt is refused
  (``409``) instead of drilling a fossilised sentence.
* **Automatic progression.** ``0.75x → 1.0x`` once a take reaches the rubric's
  ``target_score`` (80); the reference speed is the canonical speed closest to
  1.0x, so the studio never auto-promotes past the native reading (1.15x stays a
  manual choice, as the criterion requires).
* **Storage uses the T3.4/T4.3 patterns.** Audio goes to the §3.9 layout through
  the injected :class:`~app.ext.tts.cache.TTSStore` (MinIO in production, the
  in-memory store in tests); the per-take record and the per-card index are JSON
  sidecars of the same store (``takes/{card}/{take}.json``,
  ``takes/{card}/index.json``). The canonical §3.5 schema has no ``ep.takes``
  table, so no schema change is invented here: a first-class table needs §R3 plus a
  migration, which is outside this task (proposal in the T6.1 note).
* **Idempotency.** A retried submission may carry ``Idempotency-Key``; the
  original take is returned (with ``idempotent_replay=true``) instead of paying
  Azure twice.

Authentication is the upstream JWT through :func:`app.ext.api.deps.current_user`
(T3.3/issue #16: a missing or invalid bearer token answers ``401``; the tests still
drive the routes with ``dependency_overrides``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Final, Literal, Protocol, cast

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    UploadFile,
    status,
)
from pydantic import BaseModel, ConfigDict, Field

from app.ext.api.deps import CurrentUser, current_user
from app.ext.capt import taxonomy_map
from app.ext.capt.azure import (
    MODE_SCRIPTED,
    AzureSpeechClient,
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
    segment_wav,
)
from app.ext.capt.sync_takes import evaluate_take
from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.db.models import SpokenCard
from app.ext.db.session import session_scope
from app.ext.srs import service as srs_service
from app.ext.tts.cache import (
    TTSStorageError,
    TTSStore,
    build_store,
    card_audio_key,
    take_key,
)
from app.ext.tts.providers import reference_speeds

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ext:takes"])

#: ``422`` — the constant was renamed in current Starlette; the literal is what
#: ``backend/constraints.txt`` pins (same seam as ``api/reviews.py``).
HTTP_422_UNPROCESSABLE: Final = int(getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422))

#: Upper bound of one take recording (a sentence is well under 1 MB).
MAX_AUDIO_BYTES: Final = 10 * 1024 * 1024

#: The audited sentence's word marks (T6.1 acceptance criterion). The canonical
#: ROADMAP states the bands but has no config block for them yet; the proposal to
#: move them into ``config/flags.yaml`` is in the T6.1 note. ``UNMARKED_MIN`` is
#: also the rubric's ``target_score`` (80), read from the config.
AMBER_MIN: Final = 70.0
UNMARKED_MIN: Final = 80.0

#: Registers of a card (§4.1). ``target`` is the base sentence, not a selector entry.
REGISTER_VALUES: Final[tuple[str, ...]] = ("target", "casual", "native", "formal")

#: The three registers the studio selector offers (T6.1 criterion 2).
SELECTOR_REGISTERS: Final[tuple[str, ...]] = ("casual", "native", "formal")

#: Wire literal of the register fields.
Register = Literal["target", "casual", "native", "formal"]

#: How many takes the history response carries (the index keeps more).
MAX_HISTORY: Final = 20

#: How many take summaries the per-card index keeps (the JSON record of each take
#: keeps the full evidence; only the list is trimmed).
MAX_INDEX_TAKES: Final = 100

#: Longest accepted ``Idempotency-Key`` (the usual client-generated uuid).
MAX_IDEMPOTENCY_CHARS: Final = 200

#: Content types of the recordings the browser uploads (``recorder.ts`` → WAV PCM16).
WAV_CONTENT_TYPE: Final = "audio/wav"

#: Audio metadata, so the object browser can tell a take from a review answer.
AUDIO_METADATA: Final[dict[str, str]] = {"ep-kind": "take", "ep-source": "studio"}

#: JSON metadata of the take record and of the per-card index.
RECORD_CONTENT_TYPE: Final = "application/json"

#: ``content/protocols/shadowing.yaml`` — the canonical repetition/session limits.
SHADOWING_PROTOCOL_PATH: Final = "content/protocols/shadowing.yaml"

#: ``content/taxonomy/pb_en.yaml`` — the PB→EN tips of the tooltip (T0.4).
TAXONOMY_PATH: Final = "content/taxonomy/pb_en.yaml"

#: ``content/rubrics/review_rubric.yaml`` — target score and repetition cap.
REVIEW_RUBRIC_PATH: Final = "content/rubrics/review_rubric.yaml"

#: Rubric block that describes the studio trigger and its limits (§3.6).
STUDIO_RUBRIC_KEY: Final = "on_again_or_hard"

_PUNCTUATION = re.compile(r"^[^0-9A-Za-z']+|[^0-9A-Za-z']+$")
_WORD_JUNK = re.compile(r"[^a-z0-9']+")
_EPSILON = 1e-9


class TakeConfigError(RuntimeError):
    """The canonical configuration of the studio is missing a required value."""


# --------------------------------------------------------------------------- #
# Injected seams (object store, synchronous CAPT and its fast test double)
# --------------------------------------------------------------------------- #
class AssessmentLike(Protocol):
    """The part of :class:`app.ext.capt.sync_takes.TakeAssessment` the route uses."""

    @property
    def evidence(self) -> dict[str, Any]: ...

    @property
    def latency_ms(self) -> int: ...

    @property
    def requests(self) -> int: ...


#: A fast evaluator for tests (no HTTP, no Azure and no ledger).
Assessor = Callable[..., Awaitable[AssessmentLike]]

_audio_store: TTSStore | None = None
_assessor: Assessor | None = None
_capt_client: AzureSpeechClient | None = None


def get_audio_store() -> TTSStore:
    """Process-wide object store for the takes (MinIO, filesystem or memory)."""
    global _audio_store
    if _audio_store is None:
        _audio_store = build_store()
    return _audio_store


def set_audio_store(store: TTSStore | None) -> None:
    """Install an object store (tests, or a worker with an injected one)."""
    global _audio_store
    _audio_store = store


def get_assessor() -> Assessor | None:
    """The installed fast evaluator, or ``None`` to use the T5.1 path."""
    return _assessor


def set_assessor(assessor: Assessor | None) -> None:
    """Install a fast evaluator (tests and offline turns) in place of the CAPT call."""
    global _assessor
    _assessor = assessor


def get_capt_client() -> AzureSpeechClient | None:
    """The injected Azure client, or ``None`` to build the configured one."""
    return _capt_client


def set_capt_client(client: AzureSpeechClient | None) -> None:
    """Install a CAPT client (tests use the fake transport of T5.1)."""
    global _capt_client
    _capt_client = client


# --------------------------------------------------------------------------- #
# Canonical limits of the studio
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class StudioConfig:
    """The thresholds the studio obeys — all read from canonical files (§3.6)."""

    guide_speeds: tuple[float, ...]
    target_score: float
    min_reps: int
    max_reps: int
    session_minutes: int
    passage_max_seconds: int

    @property
    def reference_speed(self) -> float:
        """The native reading: the guided speed closest to 1.0x."""
        return min(self.guide_speeds, key=lambda speed: abs(speed - 1.0))

    @property
    def start_speed(self) -> float:
        """The slowest guided speed: where a fresh attempt starts (0.75x)."""
        return self.guide_speeds[0]


def _positive_float(value: Any, *, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise TakeConfigError(f"{name} must be a number, got {value!r}") from error
    if not math.isfinite(number) or number <= 0:
        raise TakeConfigError(f"{name} must be positive, got {number!r}")
    return number


def _positive_int(value: Any, *, name: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as error:
        raise TakeConfigError(f"{name} must be an integer, got {value!r}") from error
    if number <= 0:
        raise TakeConfigError(f"{name} must be positive, got {number!r}")
    return number


def _mapping(value: Any, *, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TakeConfigError(f"{name} must be a mapping, got {type(value).__name__}")
    return value


def load_studio_config() -> StudioConfig:
    """Read the studio limits from the canonical content and configuration.

    * repetitions and session window — ``content/protocols/shadowing.yaml``
      (T0.4; the T6.1 prompt names this file) and, for the take loop, the rubric's
      ``on_again_or_hard.max_reps_per_passage``;
    * target score — ``content/rubrics/review_rubric.yaml`` ``target_score``;
    * guided speeds — ``config/providers.yaml`` ``tts_reference.params.speeds``
      (0.75 / 1.0 / 1.15, the clips T3.4 generates).

    Every failure is a :class:`TakeConfigError` (an operator error, not a client
    error): a threshold missing from the canonical files must never fall back to a
    number written in Python (preamble, rule 5).
    """
    protocol = _mapping(ext_config.read_yaml(SHADOWING_PROTOCOL_PATH), name=SHADOWING_PROTOCOL_PATH)
    repetitions = _mapping(
        protocol.get("repetitions"), name=f"{SHADOWING_PROTOCOL_PATH}:repetitions"
    )
    session = _mapping(protocol.get("session"), name=f"{SHADOWING_PROTOCOL_PATH}:session")
    passage = _mapping(protocol.get("passage"), name=f"{SHADOWING_PROTOCOL_PATH}:passage")
    min_reps = _positive_int(repetitions.get("min"), name="shadowing.repetitions.min")
    max_reps = _positive_int(repetitions.get("max"), name="shadowing.repetitions.max")
    if min_reps > max_reps:
        raise TakeConfigError(
            f"shadowing.repetitions.min ({min_reps}) exceeds max ({max_reps})"
        )
    session_minutes = _positive_int(
        session.get("minutes_max"), name="shadowing.session.minutes_max"
    )

    rubric = _mapping(ext_config.review_rubric(), name=REVIEW_RUBRIC_PATH)
    studio_rubric = _mapping(
        rubric.get(STUDIO_RUBRIC_KEY), name=f"{REVIEW_RUBRIC_PATH}:{STUDIO_RUBRIC_KEY}"
    )
    target_score = _positive_float(
        studio_rubric.get("target_score"),
        name=f"{REVIEW_RUBRIC_PATH}:{STUDIO_RUBRIC_KEY}.target_score",
    )
    if target_score > 100:
        raise TakeConfigError(f"target_score must be at most 100, got {target_score!r}")
    capped_reps = _positive_int(
        studio_rubric.get("max_reps_per_passage"),
        name=f"{REVIEW_RUBRIC_PATH}:{STUDIO_RUBRIC_KEY}.max_reps_per_passage",
    )

    try:
        speeds = reference_speeds()
    except Exception as error:  # noqa: BLE001 - a broken config is an operator error
        raise TakeConfigError(f"invalid tts_reference speeds: {error}") from error
    ordered = tuple(dict.fromkeys(round(float(speed), 4) for speed in speeds))
    if len(ordered) < 2:
        raise TakeConfigError(
            "tts_reference.params.speeds must declare the guided speeds (0.75/1.0/1.15)"
        )
    if any(speed <= 0 for speed in ordered):
        raise TakeConfigError(f"guided speeds must be positive, got {ordered!r}")

    return StudioConfig(
        guide_speeds=ordered,
        target_score=target_score,
        min_reps=min_reps,
        max_reps=min(max_reps, capped_reps),
        session_minutes=session_minutes,
        passage_max_seconds=_positive_int(
            passage.get("seconds_max"), name="shadowing.passage.seconds_max"
        ),
    )


# --------------------------------------------------------------------------- #
# Object-store persistence (audio + JSON sidecars, T3.4/T4.3 patterns)
# --------------------------------------------------------------------------- #
def take_audio_key(card_id: uuid.UUID | str, take_id: uuid.UUID | str) -> str:
    """§3.9 layout of the learner's recording: ``takes/{card}/{take}.wav``."""
    return take_key(str(card_id), str(take_id))


def _card_prefix(card_id: uuid.UUID | str) -> str:
    """The §3.9 prefix of a card's takes (``takes/{card}``), never empty."""
    return take_key(str(card_id), "index").rsplit("/", 1)[0]


def take_record_key(card_id: uuid.UUID | str, take_id: uuid.UUID | str) -> str:
    """JSON sidecar of one take: ``takes/{card}/{take}.json``."""
    return f"{_card_prefix(card_id)}/{uuid.UUID(str(take_id))}.json"


def take_index_key(card_id: uuid.UUID | str) -> str:
    """Per-card take index: ``takes/{card}/index.json``."""
    return f"{_card_prefix(card_id)}/index.json"


async def _get_json(store: TTSStore, key: str) -> dict[str, Any] | None:
    """Read one JSON object; a missing or corrupt object reads as ``None``."""
    try:
        raw = await store.get(key)
    except TTSStorageError:
        return None
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        logger.warning("take record %r is not valid JSON; ignoring it", key)
        return None
    return dict(document) if isinstance(document, Mapping) else None


async def _put_json(
    store: TTSStore, key: str, document: Mapping[str, Any], *, kind: str
) -> None:
    """Write one JSON object with its content identity (like the audio cache)."""
    data = json.dumps(
        document, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    await store.put(
        key,
        data,
        cache_key=hashlib.sha256(data).hexdigest(),
        content_type=RECORD_CONTENT_TYPE,
        metadata={"ep-kind": kind, "ep-source": "studio"},
    )


def empty_index(card_id: uuid.UUID) -> dict[str, Any]:
    """A fresh per-card take index."""
    return {"version": 1, "card_id": str(card_id), "takes": [], "best": None}


async def read_index(card_id: uuid.UUID, *, store: TTSStore | None = None) -> dict[str, Any]:
    """The per-card take index (empty when the card has no take yet)."""
    document = await _get_json(store or get_audio_store(), take_index_key(card_id))
    if document is None:
        return empty_index(card_id)
    takes = document.get("takes")
    if not isinstance(takes, list):
        logger.warning("take index of card %s has no takes list; resetting", card_id)
        return empty_index(card_id)
    clean = [summary for summary in takes if isinstance(summary, Mapping)]
    return {
        "version": int(document.get("version") or 1),
        "card_id": str(card_id),
        "takes": clean,
        "best": document.get("best") if isinstance(document.get("best"), Mapping) else None,
    }


async def write_index(
    card_id: uuid.UUID, index: Mapping[str, Any], *, store: TTSStore | None = None
) -> None:
    """Persist the take index (trimmed to :data:`MAX_INDEX_TAKES`)."""
    takes = [summary for summary in index.get("takes") or () if isinstance(summary, Mapping)]
    document = {
        "version": 1,
        "card_id": str(card_id),
        "updated_at": _iso(utcnow()),
        "takes": takes[-MAX_INDEX_TAKES:],
        "best": index.get("best"),
    }
    await _put_json(store or get_audio_store(), take_index_key(card_id), document, kind="take-index")


def _iso(value: datetime) -> str:
    """UTC ISO-8601 with ``Z`` (the canonical timestamp form, §3.5)."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_instant(value: Any) -> datetime | None:
    """Parse one stored ISO instant; an unusable value reads as ``None``."""
    if not isinstance(value, str) or not value:
        return None
    text = value.replace("Z", "+00:00")
    try:
        instant = datetime.fromisoformat(text)
    except ValueError:
        return None
    return instant if instant.tzinfo else instant.replace(tzinfo=UTC)


def _parse_uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def _number(value: Any) -> float | None:
    """Coerce one stored/assessed number; an unusable value reads as ``None``."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _rounded(value: Any) -> float | None:
    """One four-decimal number, or ``None`` when the value is unusable."""
    number = _number(value)
    return None if number is None else round(number, 4)


def _summary_instant(summary: Mapping[str, Any]) -> datetime:
    """Creation instant of one stored summary (now when it cannot be parsed)."""
    return _parse_instant(summary.get("created_at")) or utcnow()


# --------------------------------------------------------------------------- #
# Wire models
# --------------------------------------------------------------------------- #
class AudioVariantOut(BaseModel):
    """One guided clip of a register variant, already signed (0.75x/1.0x/1.15x)."""

    speed: float
    url: str


class GuideVariantOut(BaseModel):
    """One selectable register: its text and the guide audio of each speed."""

    model_config = ConfigDict(populate_by_name=True)

    #: The wire field is ``register``; the attribute avoids shadowing the
    #: ``BaseModel.register`` classmethod of pydantic's metaclass.
    register_variant: Register = Field(alias="register")
    text: str
    audio: list[AudioVariantOut]


class StudioCardOut(BaseModel):
    """The card the studio rehearses (the audited sentence and its cue)."""

    card_id: uuid.UUID
    status: str
    prompt_cue: str
    target_sentence: str
    target_ipa: str | None = None
    pb_trap_tip: str | None = None


class WordAuditOut(BaseModel):
    """One reference token with the evidence of the last take.

    ``score`` is ``None`` when the assessment returned no word for that token (an
    omission is not given an invented score — principle P3); ``mark`` is ``none``,
    ``amber`` (70–79) or ``red`` (< 70).
    """

    model_config = ConfigDict(extra="forbid")

    index: int
    token: str
    word: str | None = None
    score: float | None = None
    mark: Literal["none", "amber", "red"]
    expected_ipa: str | None = None
    heard_ipa: str | None = None
    taxonomy: str | None = None
    rule: str | None = None
    pb_hint: str | None = None


class DeviationAuditOut(BaseModel):
    """One typed PB→EN deviation of the take, with its Portuguese tip."""

    model_config = ConfigDict(extra="forbid")

    taxonomy: str
    word: str
    expected_ipa: str
    heard_ipa: str
    score: float
    rule: str
    pb_hint: str | None = None


class OverallOut(BaseModel):
    """The full-text scores of the take (``accuracy_score`` is the take score)."""

    accuracy_score: float
    fluency_score: float | None = None
    completeness_score: float | None = None
    prosody_score: float | None = None
    pron_score: float | None = None


class AuditOut(BaseModel):
    """The audited sentence the studio renders (marks, IPA tooltips and tips)."""

    sentence: str
    words: list[WordAuditOut]
    deviations: list[DeviationAuditOut]
    tips: list[str]
    overall: OverallOut


class HistoryTakeOut(BaseModel):
    """One row of the take history (a summary; the audit lives in the record)."""

    model_config = ConfigDict(populate_by_name=True)

    take_id: uuid.UUID
    score: float
    register_variant: str = Field(alias="register")
    guide_speed: float
    created_at: datetime
    latency_ms: int
    is_best: bool = False


class HistoryOut(BaseModel):
    """Take history of a card with the best score of all attempts."""

    model_config = ConfigDict(extra="forbid")

    takes: list[HistoryTakeOut]
    count: int
    best_score: float | None = None
    best_take_id: uuid.UUID | None = None


class ProgressionOut(BaseModel):
    """The repetition loop: cap, fatigue and the next guided speed."""

    model_config = ConfigDict(extra="forbid")

    guide_speeds: list[float]
    target_score: float
    next_speed: float
    min_reps: int
    max_reps: int
    reps: int
    fatigue: bool
    suggest_other_passage: bool
    can_take_more: bool
    target_reached: bool


class TakeOut(BaseModel):
    """One evaluated take: score, audio and the audited sentence."""

    model_config = ConfigDict(populate_by_name=True)

    take_id: uuid.UUID
    card_id: uuid.UUID
    attempt_id: uuid.UUID
    register_variant: Register = Field(alias="register")
    guide_speed: float
    score: float
    best_score: float
    is_best: bool
    target_reached: bool
    created_at: datetime
    latency_ms: int
    requests: int
    audio_url: str | None = None
    audit: AuditOut


class TakeEvaluateOut(BaseModel):
    """``POST /takes`` answer: the take, the history and the next iteration."""

    take: TakeOut
    history: HistoryOut
    progression: ProgressionOut
    evidence: dict[str, Any] = Field(description="Canonical acoustic_evidence (T5.1)")
    idempotent_replay: bool = False


class StudioOut(BaseModel):
    """``GET /takes/{card_id}``: everything the studio needs to open."""

    card: StudioCardOut
    variants: list[GuideVariantOut]
    attempt_id: uuid.UUID
    history: HistoryOut
    progression: ProgressionOut
    latest: TakeOut | None = None


# --------------------------------------------------------------------------- #
# Error contract
# --------------------------------------------------------------------------- #
def http_error(status_code: int, detail: str) -> HTTPException:
    """One ``HTTPException`` with the status/detail pair of this module."""
    return HTTPException(status_code=status_code, detail=detail)


def not_found(card_id: uuid.UUID) -> HTTPException:
    """404 that does not reveal whether the card belongs to somebody else."""
    return http_error(status.HTTP_404_NOT_FOUND, f"spoken card {card_id} not found")


def config_error(error: TakeConfigError) -> HTTPException:
    """500 for canonical configuration that lost a value (operator error)."""
    logger.error("takes: invalid studio configuration: %s", error)
    return http_error(
        status.HTTP_500_INTERNAL_SERVER_ERROR,
        f"the studio configuration is invalid: {error}",
    )


def capt_error(error: CaptError) -> HTTPException:
    """Map the typed CAPT failures of T5.1 onto the HTTP contract."""
    if isinstance(error, CaptBudgetError):
        return http_error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"the take cannot be assessed right now (CAPT budget): {error}",
        )
    if isinstance(error, (CaptAuthError, CaptConfigurationError)):
        return http_error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"the CAPT provider is not configured correctly: {error}",
        )
    if isinstance(error, (CaptAudioError, CaptNoSpeechError)):
        return http_error(HTTP_422_UNPROCESSABLE, str(error))
    if isinstance(error, CaptNormalizationError):
        return http_error(
            status.HTTP_502_BAD_GATEWAY,
            f"the CAPT provider returned an unusable assessment: {error}",
        )
    if isinstance(error, (CaptTimeoutError, CaptRateLimitError, CaptProviderError)):
        return http_error(
            status.HTTP_502_BAD_GATEWAY,
            f"the CAPT provider could not assess this take: {error}",
        )
    return http_error(
        status.HTTP_502_BAD_GATEWAY, f"the take could not be assessed: {error}"
    )


def storage_error(error: TTSStorageError) -> HTTPException:
    """502 when the object store (MinIO) rejects a take."""
    logger.error("takes: object storage failed: %s", error)
    return http_error(
        status.HTTP_502_BAD_GATEWAY,
        f"the take audio could not be stored: {error}",
    )


# --------------------------------------------------------------------------- #
# Card helpers
# --------------------------------------------------------------------------- #
async def load_card(card_id: uuid.UUID, *, user_id: int) -> SpokenCard:
    """The learner's card; 404 when it is not theirs, 409 when archived."""
    async with session_scope() as session:
        card = await srs_service.get_card(session, card_id)
        if card is None or card.user_id != user_id:
            raise not_found(card_id)
        if card.status == "archived":
            raise http_error(
                status.HTTP_409_CONFLICT,
                f"spoken card {card_id} is archived; the studio only rehearses "
                "cards that are active, proposed or suspended",
            )
        return card


def card_out(card: SpokenCard) -> StudioCardOut:
    """Map the persisted card to the studio view (no scheduling fields)."""
    return StudioCardOut(
        card_id=card.id,
        status=card.status,
        prompt_cue=card.prompt_cue,
        target_sentence=card.target_sentence,
        target_ipa=card.target_ipa,
        pb_trap_tip=card.pb_trap_tip,
    )


def resolve_reference(card: SpokenCard, register: str) -> tuple[str, str]:
    """The sentence a take is compared with and the register actually used.

    The base sentence is the fallback when the requested register has no text (a
    card synthesized before the registers existed, or a manual card).
    """
    if register not in REGISTER_VALUES:
        raise http_error(
            HTTP_422_UNPROCESSABLE,
            f"register must be one of {list(REGISTER_VALUES)}, got {register!r}",
        )
    if register == "target":
        return "target", card.target_sentence
    text = getattr(card, f"register_{register}", None)
    if isinstance(text, str) and text.strip():
        return register, text
    return "target", card.target_sentence


# --------------------------------------------------------------------------- #
# Audited sentence (expected vs heard IPA + PB→EN tip)
# --------------------------------------------------------------------------- #
def _normalise_word(value: Any) -> str:
    """Comparable form of a word/token: lowercase, apostrophes kept, punctuation out."""
    return _WORD_JUNK.sub("", _PUNCTUATION.sub("", str(value or "").casefold()))


def pb_tip(taxonomy: str) -> str | None:
    """The Portuguese PB tip of one taxonomy key (``content/taxonomy/pb_en.yaml``)."""
    try:
        node = taxonomy_map.pb_en().get(taxonomy)
    except Exception as error:  # noqa: BLE001 - the hint never fails the take
        logger.warning("takes: cannot read %s for %r: %s", TAXONOMY_PATH, taxonomy, error)
        return None
    if not isinstance(node, Mapping):
        return None
    tip = node.get("tip_pt")
    return str(tip).strip() if isinstance(tip, str) and tip.strip() else None


def word_mark(score: float | None) -> Literal["none", "amber", "red"]:
    """The T6.1 underline band of one word score (amber 70–79, red < 70)."""
    if score is None:
        return "none"
    if score < AMBER_MIN:
        return "red"
    if score < UNMARKED_MIN:
        return "amber"
    return "none"


def _ipa_of(phonemes: Sequence[Any], *, heard: bool) -> str | None:
    """Join the expected (or heard) phonemes of one word into an IPA reading."""
    symbols: list[str] = []
    for phoneme in phonemes:
        if not isinstance(phoneme, Mapping):
            continue
        symbol = phoneme.get("heard") if heard else phoneme.get("phoneme")
        if not isinstance(symbol, str) or not symbol:
            symbol = phoneme.get("phoneme")
        if isinstance(symbol, str) and symbol:
            symbols.append(symbol)
    joined = "".join(symbols).strip()
    return joined or None


def align_words(
    tokens: Sequence[str], evidence_words: Sequence[Mapping[str, Any]]
) -> list[Mapping[str, Any] | None]:
    """Pair each reference token with the assessed word it was compared against.

    Azure returns the words of the recording; in scripted mode that is the
    reference sentence, but an insertion or an omission can shift the list. The
    greedy walk with a small lookahead re-synchronises after an inserted word; a
    purely positional pairing is the fallback when no token matches textually (the
    provider normalised the display form, e.g. ``I'm`` → ``I am``).
    """
    pairs: list[Mapping[str, Any] | None] = [None] * len(tokens)
    cursor = 0
    for index, token in enumerate(tokens):
        wanted = _normalise_word(token)
        match: int | None = None
        for offset in range(0, 3):
            candidate = cursor + offset
            if candidate >= len(evidence_words):
                break
            if _normalise_word(evidence_words[candidate].get("word")) == wanted:
                match = candidate
                break
        if match is None:
            continue
        pairs[index] = evidence_words[match]
        cursor = match + 1
    if not any(pair is not None for pair in pairs) and len(evidence_words) == len(tokens):
        return list(evidence_words)
    return pairs


def _deviation_for(
    word: Mapping[str, Any], deviations: Sequence[Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    """The first taxonomy deviation that points at this word."""
    wanted = _normalise_word(word.get("word"))
    for deviation in deviations:
        if _normalise_word(deviation.get("word")) == wanted:
            return deviation
    return None


def build_audit(evidence: Mapping[str, Any], reference_text: str) -> AuditOut:
    """Turn the canonical ``acoustic_evidence`` into the audited sentence.

    Nothing is invented: a reference token without a matching assessed word keeps
    ``score=None`` (no mark) and a word without phonemes keeps the IPA fields null.
    The PB hint of a marked word is the taxonomy tip of the deviation that points at
    it — the Portuguese mechanism of ``content/taxonomy/pb_en.yaml``, never the
    donor's L1 table.
    """
    raw_words = evidence.get("words")
    words = (
        [item for item in raw_words if isinstance(item, Mapping)]
        if isinstance(raw_words, Sequence) and not isinstance(raw_words, (str, bytes))
        else []
    )
    raw_deviations = evidence.get("deviations")
    deviations = (
        [item for item in raw_deviations if isinstance(item, Mapping)]
        if isinstance(raw_deviations, Sequence)
        and not isinstance(raw_deviations, (str, bytes))
        else []
    )
    tokens = reference_text.split()
    pairs = align_words(tokens, words)
    audited: list[WordAuditOut] = []
    for index, token in enumerate(tokens):
        word = pairs[index] if index < len(pairs) else None
        if word is None:
            audited.append(WordAuditOut(index=index, token=token, mark="none"))
            continue
        score = _rounded(word.get("accuracy_score"))
        phonemes = word.get("phonemes")
        phoneme_list = (
            list(phonemes)
            if isinstance(phonemes, Sequence) and not isinstance(phonemes, (str, bytes))
            else []
        )
        deviation = _deviation_for(word, deviations)
        taxonomy = str(deviation.get("taxonomy")) if deviation is not None else None
        audited.append(
            WordAuditOut(
                index=index,
                token=token,
                word=str(word.get("word") or "") or None,
                score=score,
                mark=word_mark(score),
                expected_ipa=_ipa_of(phoneme_list, heard=False),
                heard_ipa=_ipa_of(phoneme_list, heard=True),
                taxonomy=taxonomy,
                rule=str(deviation.get("rule")) if deviation is not None else None,
                pb_hint=pb_tip(taxonomy) if taxonomy else None,
            )
        )

    deviation_outs: list[DeviationAuditOut] = []
    tips: list[str] = []
    for deviation in deviations:
        taxonomy = str(deviation.get("taxonomy") or "")
        hint = pb_tip(taxonomy) if taxonomy else None
        score = _rounded(deviation.get("score")) or 0.0
        deviation_outs.append(
            DeviationAuditOut(
                taxonomy=taxonomy,
                word=str(deviation.get("word") or ""),
                expected_ipa=str(deviation.get("expected_ipa") or ""),
                heard_ipa=str(deviation.get("heard_ipa") or ""),
                score=score,
                rule=str(deviation.get("rule") or ""),
                pb_hint=hint,
            )
        )
        if hint is not None and hint not in tips:
            tips.append(hint)

    overall_raw = evidence.get("overall")
    overall_mapping = overall_raw if isinstance(overall_raw, Mapping) else {}
    accuracy = _rounded(overall_mapping.get("accuracy_score")) or 0.0

    def optional_score(name: str) -> float | None:
        return _rounded(overall_mapping.get(name))

    return AuditOut(
        sentence=reference_text,
        words=audited,
        deviations=deviation_outs,
        tips=tips,
        overall=OverallOut(
            accuracy_score=accuracy,
            fluency_score=optional_score("fluency_score"),
            completeness_score=optional_score("completeness_score"),
            prosody_score=optional_score("prosody_score"),
            pron_score=optional_score("pron_score"),
        ),
    )


# --------------------------------------------------------------------------- #
# Guide audio (the T3.4 cache, §3.9 layout)
# --------------------------------------------------------------------------- #
async def guide_audio(
    card_id: uuid.UUID, register: str, *, config: StudioConfig, store: TTSStore | None = None
) -> list[AudioVariantOut]:
    """Signed clips of one variant at every guided speed that exists.

    The objects are the ones the T3.4 worker wrote in the §3.9 layout; a clip that
    does not exist yet is simply absent from the list (the UI plays what exists and
    falls back to the nearest speed), instead of handing the browser a URL that
    404s — the same convention as the review reveal of T4.3.
    """
    resolved = store or get_audio_store()
    variants: list[AudioVariantOut] = []
    for speed in config.guide_speeds:
        key = card_audio_key(str(card_id), register, speed)
        try:
            stored = await resolved.head(key)
            if stored is None:
                continue
            variants.append(AudioVariantOut(speed=speed, url=await resolved.signed_url(key)))
        except TTSStorageError as error:
            logger.warning("takes: cannot sign %r: %s", key, error)
    return variants


async def build_variants(
    card: SpokenCard, *, config: StudioConfig, store: TTSStore | None = None
) -> list[GuideVariantOut]:
    """Target sentence plus the three register variants, each with its guide audio."""
    variants: list[GuideVariantOut] = []
    candidates: list[tuple[Register, str | None]] = [("target", card.target_sentence)]
    for register in SELECTOR_REGISTERS:
        candidates.append((cast(Register, register), getattr(card, f"register_{register}", None)))
    for register, text in candidates:
        if not isinstance(text, str) or not text.strip():
            continue
        variants.append(
            GuideVariantOut(
                register=register,
                text=text.strip(),
                audio=await guide_audio(card.id, register, config=config, store=store),
            )
        )
    return variants


# --------------------------------------------------------------------------- #
# History and progression
# --------------------------------------------------------------------------- #
def history_from_index(
    index: Mapping[str, Any], *, best_take_id: uuid.UUID | None = None
) -> HistoryOut:
    """The take history (newest first) with the all-time best score."""
    summaries = [item for item in index.get("takes") or () if isinstance(item, Mapping)]
    best = index.get("best") if isinstance(index.get("best"), Mapping) else None
    best_score: float | None = None
    best_id: uuid.UUID | None = best_take_id
    if best is not None:
        try:
            best_score = round(float(best.get("score")), 4)
        except (TypeError, ValueError):
            best_score = None
        best_id = _parse_uuid(best.get("take_id")) or best_id
    rows: list[HistoryTakeOut] = []
    for summary in reversed(summaries[-MAX_HISTORY:]):
        take_id = _parse_uuid(summary.get("take_id"))
        created_at = _parse_instant(summary.get("created_at"))
        if take_id is None or created_at is None:
            continue
        score = _rounded(summary.get("score"))
        guide_speed = _rounded(summary.get("guide_speed"))
        if score is None or guide_speed is None:
            continue
        rows.append(
            HistoryTakeOut(
                take_id=take_id,
                score=score,
                register=str(summary.get("register") or "target"),
                guide_speed=guide_speed,
                created_at=created_at,
                latency_ms=int(summary.get("latency_ms") or 0),
                is_best=best_id is not None and take_id == best_id,
            )
        )
    return HistoryOut(
        takes=rows,
        count=len(summaries),
        best_score=best_score if best_score is not None else _best_of(rows),
        best_take_id=best_id,
    )


def _best_of(rows: Sequence[HistoryTakeOut]) -> float | None:
    if not rows:
        return None
    return max(row.score for row in rows)


def attempt_takes(
    index: Mapping[str, Any], attempt_id: uuid.UUID
) -> list[Mapping[str, Any]]:
    """The summaries that belong to one practice attempt, in recording order."""
    wanted = str(attempt_id)
    return [
        summary
        for summary in index.get("takes") or ()
        if isinstance(summary, Mapping) and str(summary.get("attempt_id")) == wanted
    ]


def resolve_attempt(
    index: Mapping[str, Any],
    *,
    config: StudioConfig,
    now: datetime,
    requested: uuid.UUID | None = None,
) -> uuid.UUID:
    """The practice attempt a take belongs to.

    A client-supplied attempt is honoured (the studio hands back what ``GET`` gave
    it). Without one, the most recent attempt is reused while the protocol's session
    window is open — a page refresh neither resets the cap nor loses the reps — and
    a session older than ``shadowing.session.minutes_max`` starts a new attempt.
    """
    if requested is not None:
        return requested
    summaries = [item for item in index.get("takes") or () if isinstance(item, Mapping)]
    if not summaries:
        return uuid.uuid4()
    latest = _parse_uuid(summaries[-1].get("attempt_id"))
    if latest is None:
        return uuid.uuid4()
    attempt = attempt_takes(index, latest)
    if not attempt:
        return uuid.uuid4()
    started = _summary_instant(attempt[0])
    if now - started <= timedelta(minutes=config.session_minutes):
        return latest
    return uuid.uuid4()


def progression_for(
    index: Mapping[str, Any],
    attempt_id: uuid.UUID,
    *,
    config: StudioConfig,
    last_speed: float | None = None,
) -> ProgressionOut:
    """The repetition loop state of one attempt (cap, fatigue, next guided speed).

    Progression is automatic only up to the reference speed: a take that reaches
    ``target_score`` (80) moves ``0.75x → 1.0x``; 1.15x is a manual choice and the
    studio never promotes itself past the native reading of the criterion.
    """
    summaries = attempt_takes(index, attempt_id)
    reps = len(summaries)
    scores: list[float] = []
    speeds: list[float] = []
    for summary in summaries:
        score = _number(summary.get("score"))
        if score is not None:
            scores.append(score)
        speed = _number(summary.get("guide_speed"))
        if speed is not None:
            speeds.append(speed)
    attempt_best = max(scores) if scores else 0.0
    target_reached = attempt_best >= config.target_score
    current = last_speed if last_speed is not None else (speeds[-1] if speeds else config.start_speed)
    next_speed = current
    if target_reached:
        reference = config.reference_speed
        higher = [
            speed
            for speed in config.guide_speeds
            if speed > current + _EPSILON and speed <= reference + _EPSILON
        ]
        if higher:
            next_speed = higher[0]
    fatigue = reps >= config.max_reps and not target_reached
    return ProgressionOut(
        guide_speeds=list(config.guide_speeds),
        target_score=config.target_score,
        next_speed=round(next_speed, 4),
        min_reps=config.min_reps,
        max_reps=config.max_reps,
        reps=reps,
        fatigue=fatigue,
        suggest_other_passage=fatigue,
        can_take_more=reps < config.max_reps,
        target_reached=target_reached,
    )


def _best_summary(index: Mapping[str, Any]) -> Mapping[str, Any] | None:
    best = index.get("best")
    return best if isinstance(best, Mapping) else None


def _take_record(
    *,
    take_id: uuid.UUID,
    card: SpokenCard,
    user_id: int,
    attempt_id: uuid.UUID,
    register: str,
    reference_text: str,
    guide_speed: float,
    score: float,
    assessment: AssessmentLike,
    audio_key: str,
    content_type: str,
    bytes_stored: int,
    idempotency_key: str,
    replayed_best: float,
    was_best: bool,
    created_at: datetime,
) -> dict[str, Any]:
    """The JSON record of one take (the audit is rebuilt from the evidence)."""
    return {
        "version": 1,
        "take_id": str(take_id),
        "card_id": str(card.id),
        "user_id": user_id,
        "attempt_id": str(attempt_id),
        "register": register,
        "reference_text": reference_text,
        "guide_speed": guide_speed,
        "score": score,
        "best_score_at_creation": replayed_best,
        "was_best": was_best,
        "created_at": _iso(created_at),
        "latency_ms": int(assessment.latency_ms),
        "requests": int(assessment.requests),
        "audio_key": audio_key,
        "audio_content_type": content_type,
        "audio_bytes": bytes_stored,
        "idempotency_key": idempotency_key,
        "evidence": dict(assessment.evidence),
    }


def _take_summary(record: Mapping[str, Any]) -> dict[str, Any]:
    """The index entry of one take."""
    return {
        "take_id": record.get("take_id"),
        "attempt_id": record.get("attempt_id"),
        "score": record.get("score"),
        "register": record.get("register"),
        "guide_speed": record.get("guide_speed"),
        "created_at": record.get("created_at"),
        "latency_ms": record.get("latency_ms"),
        "is_best": record.get("was_best"),
        "idempotency_key": record.get("idempotency_key") or "",
    }


async def take_out_from_record(
    record: Mapping[str, Any],
    *,
    index: Mapping[str, Any],
    target_score: float = UNMARKED_MIN,
    store: TTSStore | None = None,
) -> TakeOut | None:
    """Rebuild one wire take from its stored record (fresh signed URL included)."""
    take_id = _parse_uuid(record.get("take_id"))
    card_id = _parse_uuid(record.get("card_id"))
    attempt_id = _parse_uuid(record.get("attempt_id"))
    created_at = _parse_instant(record.get("created_at"))
    if take_id is None or card_id is None or attempt_id is None or created_at is None:
        return None
    evidence = record.get("evidence")
    reference_text = record.get("reference_text")
    if not isinstance(evidence, Mapping) or not isinstance(reference_text, str):
        return None
    score = _rounded(record.get("score"))
    guide_speed = _rounded(record.get("guide_speed"))
    if score is None or guide_speed is None:
        return None
    best = _best_summary(index)
    best_score = score
    best_take_id = _parse_uuid(best.get("take_id")) if best is not None else take_id
    if best is not None:
        best_score = _rounded(best.get("score")) or score
    attempt = attempt_takes(index, attempt_id)
    attempt_best = 0.0
    for summary in attempt:
        attempt_score = _number(summary.get("score"))
        if attempt_score is not None:
            attempt_best = max(attempt_best, attempt_score)
    resolved_store = store or get_audio_store()
    audio_url: str | None = None
    audio_key = record.get("audio_key")
    if isinstance(audio_key, str) and audio_key:
        try:
            if await resolved_store.head(audio_key) is not None:
                audio_url = await resolved_store.signed_url(audio_key)
        except TTSStorageError as error:
            logger.warning("takes: cannot sign the stored take %r: %s", audio_key, error)
    register = str(record.get("register") or "target")
    if register not in REGISTER_VALUES:
        register = "target"
    return TakeOut(
        take_id=take_id,
        card_id=card_id,
        attempt_id=attempt_id,
        register=cast(Register, register),
        guide_speed=guide_speed,
        score=score,
        best_score=best_score,
        is_best=best_take_id is not None and best_take_id == take_id,
        target_reached=attempt_best >= target_score,
        created_at=created_at,
        latency_ms=int(record.get("latency_ms") or 0),
        requests=int(record.get("requests") or 0),
        audio_url=audio_url,
        audit=build_audit(evidence, reference_text),
    )


async def latest_take(
    index: Mapping[str, Any], *, store: TTSStore | None = None
) -> Mapping[str, Any] | None:
    """The record of the most recent take of a card, if the sidecar still exists."""
    summaries = [item for item in index.get("takes") or () if isinstance(item, Mapping)]
    if not summaries:
        return None
    take_id = _parse_uuid(summaries[-1].get("take_id"))
    card_id = _parse_uuid(index.get("card_id"))
    if take_id is None or card_id is None:
        return None
    return await _get_json(
        store or get_audio_store(), take_record_key(card_id, take_id)
    )


# --------------------------------------------------------------------------- #
# Synchronous assessment
# --------------------------------------------------------------------------- #
async def _assess(
    audio: bytes, *, reference_text: str
) -> AssessmentLike:
    """Re-evaluate one take with the injected fast evaluator or the T5.1 path."""
    assessor = get_assessor()
    if assessor is not None:
        return await assessor(audio, reference_text=reference_text)
    async with session_scope() as session:
        return await evaluate_take(
            audio,
            reference_text=reference_text,
            mode=MODE_SCRIPTED,
            client=get_capt_client(),
            session=session,
            record=True,
        )


#: Field order of the ``POST /takes`` multipart body (documented for the UI).
def _validate_speed(value: float | None, config: StudioConfig) -> float:
    """The guide speed of a take must be one of the canonical clips."""
    if value is None:
        return config.start_speed
    for speed in config.guide_speeds:
        if abs(float(value) - speed) < 1e-3:
            return speed
    raise http_error(
        HTTP_422_UNPROCESSABLE,
        f"guide_speed must be one of {list(config.guide_speeds)}, got {value!r}",
    )


def _validate_idempotency_key(value: str) -> str:
    key = (value or "").strip()
    if not key:
        return ""
    if len(key) > MAX_IDEMPOTENCY_CHARS:
        raise http_error(
            HTTP_422_UNPROCESSABLE,
            f"Idempotency-Key must be at most {MAX_IDEMPOTENCY_CHARS} characters",
        )
    return key


def _idempotent_record(index: Mapping[str, Any], key: str) -> Mapping[str, Any] | None:
    """The take already recorded under ``key``, if any."""
    for summary in reversed(index.get("takes") or ()):
        if isinstance(summary, Mapping) and summary.get("idempotency_key") == key:
            take_id = _parse_uuid(summary.get("take_id"))
            if take_id is not None:
                return {"take_id": take_id, "summary": summary}
    return None


def _read_upload_size(upload: UploadFile) -> int | None:
    size = getattr(upload, "size", None)
    return int(size) if isinstance(size, int) else None


async def _read_audio(audio: UploadFile, *, config: StudioConfig) -> tuple[bytes, str]:
    """Read the recording, enforcing the size and the passage duration limits."""
    size = _read_upload_size(audio)
    if size is not None and size > MAX_AUDIO_BYTES:
        raise http_error(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"audio must be at most {MAX_AUDIO_BYTES} bytes, got {size}",
        )
    data = await audio.read()
    if not data:
        raise http_error(HTTP_422_UNPROCESSABLE, "audio is empty")
    if len(data) > MAX_AUDIO_BYTES:
        raise http_error(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"audio must be at most {MAX_AUDIO_BYTES} bytes, got {len(data)}",
        )
    try:
        segments = segment_wav(data)
    except CaptAudioError as error:
        raise capt_error(error) from error
    duration_ms = sum(max(segment.end_ms - segment.start_ms, 0) for segment in segments)
    if duration_ms > config.passage_max_seconds * 1000:
        raise http_error(
            HTTP_422_UNPROCESSABLE,
            f"the take is {duration_ms / 1000.0:.1f} s long; the shadowing protocol "
            f"caps one passage at {config.passage_max_seconds} s",
        )
    content_type = audio.content_type or WAV_CONTENT_TYPE
    return data, content_type


async def _store_audio(
    data: bytes,
    *,
    card_id: uuid.UUID,
    take_id: uuid.UUID,
    attempt_id: uuid.UUID,
    register: str,
    content_type: str,
    store: TTSStore,
) -> str:
    """Store the recording in the §3.9 layout and return its object key."""
    key = take_audio_key(card_id, take_id)
    try:
        await store.put(
            key,
            data,
            cache_key=hashlib.sha256(data).hexdigest(),
            content_type=content_type,
            metadata={
                **AUDIO_METADATA,
                "ep-card": str(card_id),
                "ep-take": str(take_id),
                "ep-attempt": str(attempt_id),
                "ep-register": register,
            },
        )
    except TTSStorageError as error:
        raise storage_error(error) from error
    return key


# --------------------------------------------------------------------------- #
# POST /takes
# --------------------------------------------------------------------------- #
@router.post("/takes", response_model=TakeEvaluateOut)
async def create_take(
    user: Annotated[CurrentUser, Depends(current_user)],
    card_id: Annotated[uuid.UUID, Form()],
    audio: Annotated[UploadFile, File()],
    attempt_id: Annotated[uuid.UUID | None, Form()] = None,
    #: The multipart field is ``register``; the parameter name keeps pydantic from
    #: shadowing ``BaseModel.register`` in the generated body model.
    register_variant: Annotated[str, Form(alias="register")] = "target",
    guide_speed: Annotated[float | None, Form()] = None,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")] = "",
) -> TakeEvaluateOut:
    """Re-evaluate one take synchronously and append it to the history.

    ``register`` selects the sentence the take is compared against (``target`` or
    one of the three register variants); ``guide_speed`` is the clip the learner
    shadowed and must be one of the canonical speeds. A retried request with the
    same ``Idempotency-Key`` returns the original take without a second CAPT call.
    """
    try:
        config = load_studio_config()
    except TakeConfigError as error:
        raise config_error(error) from error
    key = _validate_idempotency_key(idempotency_key)
    store = get_audio_store()
    card = await load_card(card_id, user_id=user.id)
    index = await read_index(card_id, store=store)

    if key:
        existing = _idempotent_record(index, key)
        if existing is not None:
            record = await _get_json(
                store, take_record_key(card_id, existing["take_id"])
            )
            if record is not None:
                take = await take_out_from_record(
                    record, index=index, target_score=config.target_score, store=store
                )
                if take is not None:
                    return TakeEvaluateOut(
                        take=take,
                        history=history_from_index(index),
                        progression=progression_for(
                            index, take.attempt_id, config=config
                        ),
                        evidence=dict(record.get("evidence") or {}),
                        idempotent_replay=True,
                    )
            logger.warning(
                "takes: idempotency key %r points at a missing record; new take", key
            )

    effective_register, reference_text = resolve_reference(card, register_variant)
    requested_speed = _validate_speed(guide_speed, config)
    data, content_type = await _read_audio(audio, config=config)

    now = utcnow()
    resolved_attempt = resolve_attempt(index, config=config, now=now, requested=attempt_id)
    reps = len(attempt_takes(index, resolved_attempt))
    if reps >= config.max_reps:
        raise http_error(
            status.HTTP_409_CONFLICT,
            f"the take limit of this passage was reached ({config.max_reps} "
            "repetitions, content/protocols/shadowing.yaml); change to another "
            "excerpt instead of drilling the same sentence again",
        )

    try:
        assessment = await _assess(data, reference_text=reference_text)
    except CaptError as error:
        raise capt_error(error) from error

    audit = build_audit(assessment.evidence, reference_text)
    score = audit.overall.accuracy_score
    previous_best = _best_summary(index)
    previous_best_score = (
        _number(previous_best.get("score")) if previous_best is not None else None
    )
    was_best = previous_best_score is None or score > previous_best_score

    take_id = uuid.uuid4()
    created_at = now
    audio_key = await _store_audio(
        data,
        card_id=card_id,
        take_id=take_id,
        attempt_id=resolved_attempt,
        register=effective_register,
        content_type=content_type,
        store=store,
    )
    record = _take_record(
        take_id=take_id,
        card=card,
        user_id=user.id,
        attempt_id=resolved_attempt,
        register=effective_register,
        reference_text=reference_text,
        guide_speed=requested_speed,
        score=score,
        assessment=assessment,
        audio_key=audio_key,
        content_type=content_type,
        bytes_stored=len(data),
        idempotency_key=key,
        replayed_best=previous_best_score if previous_best_score is not None else score,
        was_best=was_best,
        created_at=created_at,
    )
    try:
        await _put_json(
            store, take_record_key(card_id, take_id), record, kind="take-record"
        )
    except TTSStorageError as error:
        raise storage_error(error) from error

    index["takes"] = [
        *[summary for summary in index.get("takes") or () if isinstance(summary, Mapping)],
        _take_summary(record),
    ]
    if was_best:
        index["best"] = {
            "take_id": str(take_id),
            "score": score,
            "created_at": _iso(created_at),
            "register": effective_register,
            "guide_speed": requested_speed,
        }
    elif index.get("best") is None:
        index["best"] = {
            "take_id": str(take_id),
            "score": score,
            "created_at": _iso(created_at),
            "register": effective_register,
            "guide_speed": requested_speed,
        }
    try:
        await write_index(card_id, index, store=store)
    except TTSStorageError as error:
        raise storage_error(error) from error

    take = await take_out_from_record(
        record, index=index, target_score=config.target_score, store=store
    )
    if take is None:  # pragma: no cover - the record was just built
        raise http_error(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "the take record could not be read"
        )
    logger.info(
        "take %s card=%s attempt=%s register=%s speed=%s score=%.1f best=%s "
        "latency_ms=%s requests=%s",
        take_id,
        card_id,
        resolved_attempt,
        effective_register,
        requested_speed,
        score,
        was_best,
        take.latency_ms,
        take.requests,
    )
    return TakeEvaluateOut(
        take=take,
        history=history_from_index(index),
        progression=progression_for(
            index, resolved_attempt, config=config, last_speed=requested_speed
        ),
        evidence=dict(assessment.evidence),
        idempotent_replay=False,
    )


# --------------------------------------------------------------------------- #
# GET /takes/{card_id} and the history
# --------------------------------------------------------------------------- #
@router.get("/takes/{card_id}", response_model=StudioOut)
async def get_studio(
    card_id: uuid.UUID,
    user: Annotated[CurrentUser, Depends(current_user)],
) -> StudioOut:
    """Open the studio for one card: audited sentence, guides, history, attempt."""
    try:
        config = load_studio_config()
    except TakeConfigError as error:
        raise config_error(error) from error
    store = get_audio_store()
    card = await load_card(card_id, user_id=user.id)
    index = await read_index(card_id, store=store)
    now = utcnow()
    attempt_id = resolve_attempt(index, config=config, now=now)
    record = await latest_take(index, store=store)
    latest: TakeOut | None = None
    if record is not None:
        latest = await take_out_from_record(
            record, index=index, target_score=config.target_score, store=store
        )
    return StudioOut(
        card=card_out(card),
        variants=await build_variants(card, config=config, store=store),
        attempt_id=attempt_id,
        history=history_from_index(index),
        progression=progression_for(index, attempt_id, config=config),
        latest=latest,
    )


@router.get("/takes/{card_id}/history", response_model=HistoryOut)
async def get_take_history(
    card_id: uuid.UUID,
    user: Annotated[CurrentUser, Depends(current_user)],
) -> HistoryOut:
    """Take history of one card with the best score (T6.1 criterion 3)."""
    await load_card(card_id, user_id=user.id)
    index = await read_index(card_id, store=get_audio_store())
    return history_from_index(index)


__all__ = [
    "AMBER_MIN",
    "AUDIO_METADATA",
    "Assessor",
    "AssessmentLike",
    "AuditOut",
    "DeviationAuditOut",
    "GuideVariantOut",
    "HistoryOut",
    "HistoryTakeOut",
    "MAX_AUDIO_BYTES",
    "MAX_HISTORY",
    "MAX_INDEX_TAKES",
    "OverallOut",
    "ProgressionOut",
    "SELECTOR_REGISTERS",
    "SHADOWING_PROTOCOL_PATH",
    "STUDIO_RUBRIC_KEY",
    "StudioCardOut",
    "StudioConfig",
    "StudioOut",
    "TakeConfigError",
    "TakeEvaluateOut",
    "TakeOut",
    "UNMARKED_MIN",
    "align_words",
    "attempt_takes",
    "build_audit",
    "build_variants",
    "card_out",
    "config_error",
    "capt_error",
    "create_take",
    "empty_index",
    "get_assessor",
    "get_audio_store",
    "get_capt_client",
    "get_studio",
    "get_take_history",
    "guide_audio",
    "history_from_index",
    "http_error",
    "latest_take",
    "load_card",
    "load_studio_config",
    "not_found",
    "pb_tip",
    "progression_for",
    "read_index",
    "resolve_attempt",
    "resolve_reference",
    "router",
    "set_assessor",
    "set_audio_store",
    "set_capt_client",
    "storage_error",
    "take_audio_key",
    "take_index_key",
    "take_out_from_record",
    "take_record_key",
    "word_mark",
    "write_index",
]
