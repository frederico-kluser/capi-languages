"""Post-turn detector of the spontaneous use of a hidden target (ROADMAP §7 T4.5).

Flow of §3.4 ("Reinjeção")::

    utterance.verbatim_ready → detector (structured) → alvo produzido corretamente?
        → review mode=spontaneous_live (4 fluente / 3 hesitante)

One learner turn costs **one** ``llm_router.structured`` call, whatever the number
of targets: the schema is built for the turn and its ``target_id`` enum is closed
over the plan, so the model can neither invent a target nor answer about a card the
session never received.

The answer is a judgement, not evidence: every ``produced: true`` is discarded
unless its ``evidence_quote`` really is a verbatim slice of the learner's turn
(NFKC + case + whitespace normalised, the same tolerance T3.5 applies to the
synthesizer).  A rejected verdict writes nothing and is reported in
:attr:`Detection.rejected`, never silently "fixed".

The evidence source matters and is recorded, not inferred (ROADMAP §7 T4.5,
preâmbulo rule 9):

* ``verbatim`` — ``ep.utterances.transcript_verbatim`` (T4.2, AssemblyAI): the
  review is trustworthy;
* ``dialogue`` — only the STT text the dialogue used (``transcript_stream``): the
  review is written with ``low_confidence``, so the CEFR/optimizer consumers of
  T6.2/T8.1 can exclude it.  Today every voice turn is in this state because the
  verbatim track is not wired yet; the detector never invents a verbatim.

Idempotency: the durable guard is the append-only log itself.  A ``spontaneous_live``
review of the same target after the session started (``since=``, the session's
``started_at``) means the target was already credited, so a retried turn, a repeated
use and a doubled worker delivery all write exactly one row per target per session.
When no anchor is available (a session that is not persisted, as in the in-process
tutor), the ledger of :class:`app.ext.reinjection.selector.SessionCache` is used.
"""

from __future__ import annotations

import json
import logging
import sys
import unicodedata
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.clock import utcnow
from app.ext.db.models import SpokenReviewLog, Word, WordReviewLog
from app.ext.reinjection.config import (
    ReinjectionConfig,
    detector_profile,
    load_config,
)
from app.ext.reinjection.selector import (
    SessionPlan,
    Target,
    get_cache,
)
from app.ext.srs import cards as card_state
from app.ext.srs import scheduler as srs_scheduler
from app.ext.srs.queue import ReviewOutcome, publish_review_logged
from app.ext.srs.service import log_review

logger = logging.getLogger(__name__)

#: The review mode of §3.5 used by the reinjection.
MODE = "spontaneous_live"

#: FSRS grade of a correct, fluent use and of a hesitant one (§7 T4.5).
RATING_FLUENT = 4
RATING_HESITANT = 3

#: ``schema_name`` sent to the provider (stable across versions of the prompt).
SCHEMA_NAME = "reinjection_detection"

#: Where ``llm_router`` lives in a checkout that never ran ``pip install -e``.
LOCAL_ROUTER_PATH = "packages/llm_router"

#: Longest quote accepted from the detector (characters).
MAX_QUOTE_CHARS = 400

TranscriptSource = Literal["verbatim", "dialogue"]

#: System prompt of the detector (proposal for Appendix A.10, see .work/roadmap/T4.5.md).
DETECTION_PROMPT = """\
You are a strict examiner of ONE learner turn of an English conversation with a tutor.

INPUT — a single JSON object with these keys (nothing else is provided):
(a) "learner_turn": the learner's words for this turn. This is the ONLY evidence you may quote.
(b) "tutor_turn": the tutor's previous line (may be empty). It sets the situation; it is never
    evidence that the learner produced anything.
(c) "targets": the structures the tutor is steering the learner into. Each has "target_id",
    "text" (the structure or word) and "pattern" (taxonomy/pattern_key).
(d) "transcript_source": "verbatim" (disfluencies preserved) or "dialogue" (speech-to-text used
    by the conversation; punctuation and casing are unreliable).

TASK
For every target, decide whether the learner produced it correctly in THIS turn.

RULES
1. produced: true only when "learner_turn" contains the target structure, or a clear equivalent
   that serves the same communicative function with the same grammar and lexis. Talking about the
   topic is NOT production. A mention inside a quote of someone else is not production.
2. fluent: true only when the structure is produced without a self-repair, restart, filler
   ("um", "uh", "like" as a filler) or a pause marker before or inside it. fluent is false when
   produced is false.
3. evidence_quote: copied verbatim from "learner_turn", the smallest slice that contains the
   structure (at most 40 words). A quote that is not literally in "learner_turn" invalidates the
   result. No quote, no result.
4. With transcript_source "dialogue", ignore punctuation, casing and missing commas: judge the
   words. Never infer a word that is not written.
5. Answer once per target, in the order of "targets". Never invent a target_id and never add a
   target that is not in the list.
6. Return only the JSON object: no prose, no markdown fences, no comments.
"""


class DetectionError(RuntimeError):
    """The detector cannot produce a verdict (schema, provider or plan mismatch)."""


# --------------------------------------------------------------------------- #
# Late binding to llm_router (the package is not installed in every checkout)
# --------------------------------------------------------------------------- #
def llm_module() -> Any:
    """The imported :mod:`llm_router`, adding the monorepo path when needed."""
    try:
        import llm_router
    except ImportError:
        from app.ext.core.config import repo_root

        local = repo_root() / LOCAL_ROUTER_PATH
        if not local.is_dir():  # pragma: no cover - deployment installs the package
            raise DetectionError(
                "llm_router is not importable and packages/llm_router is missing; "
                "run `pip install -e packages/llm_router` (ROADMAP T2.1)"
            ) from None
        if str(local) not in sys.path:
            sys.path.insert(0, str(local))
        import llm_router
    return llm_router


def default_router() -> Any:
    """Process-wide router (``FakeRouter`` in tests and without API keys)."""
    return llm_module().get_router()


# --------------------------------------------------------------------------- #
# Evidence and verdicts
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class TurnEvidence:
    """One learner turn, as the detector sees it."""

    learner_text: str
    tutor_text: str = ""
    source: TranscriptSource = "dialogue"
    session_id: str = ""
    turn_key: str = ""
    utterance_id: uuid.UUID | None = None

    def __post_init__(self) -> None:
        if not " ".join(str(self.learner_text or "").split()):
            raise DetectionError("the learner turn is empty; there is nothing to detect")
        if self.source not in ("verbatim", "dialogue"):
            raise DetectionError(f"unknown transcript source {self.source!r}")

    @property
    def low_confidence(self) -> bool:
        """True when only the dialogue transcript is available (§7 T4.5)."""
        return self.source != "verbatim"


@dataclass(frozen=True, slots=True)
class Verdict:
    """One target's verdict, after the quote guard."""

    target_id: str
    produced: bool
    fluent: bool
    evidence_quote: str = ""
    rejected: str = ""

    @property
    def accepted(self) -> bool:
        return not self.rejected

    @property
    def rating(self) -> int:
        """4 for a fluent use, 3 when the learner hesitated (§7 T4.5)."""
        return RATING_FLUENT if self.fluent else RATING_HESITANT


@dataclass(frozen=True, slots=True)
class Detection:
    """What one detection did (returned to the caller and to the wiring)."""

    verdicts: tuple[Verdict, ...] = ()
    reviewed: tuple[str, ...] = ()
    reviews: tuple[ReviewOutcome, ...] = ()
    word_log_ids: tuple[int, ...] = ()
    low_confidence: bool = False
    profile: str = ""
    model: str = ""
    usage_recorded: bool = False
    skipped: str = ""
    committed: bool = False

    @property
    def produced(self) -> tuple[Verdict, ...]:
        return tuple(verdict for verdict in self.verdicts if verdict.produced and verdict.accepted)

    @property
    def rejected(self) -> tuple[Verdict, ...]:
        return tuple(verdict for verdict in self.verdicts if not verdict.accepted)

    def as_dict(self) -> dict[str, Any]:
        return {
            "verdicts": [
                {
                    "target_id": verdict.target_id,
                    "produced": verdict.produced,
                    "fluent": verdict.fluent,
                    "evidence_quote": verdict.evidence_quote,
                    "rejected": verdict.rejected,
                }
                for verdict in self.verdicts
            ],
            "reviewed": list(self.reviewed),
            "review_count": len(self.reviews) + len(self.word_log_ids),
            "low_confidence": self.low_confidence,
            "profile": self.profile,
            "model": self.model,
            "skipped": self.skipped,
        }


def normalise(text: str) -> str:
    """NFKC + case-folded + whitespace-collapsed text (quote comparison)."""
    folded = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return " ".join(folded.split())


def detection_schema(target_ids: Sequence[str]) -> dict[str, Any]:
    """The JSON Schema of one turn: one answer per target of the plan."""
    ids = [str(target_id) for target_id in target_ids]
    if not ids:
        raise DetectionError("a detection needs at least one target")
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "ReinjectionDetection",
        "type": "object",
        "additionalProperties": False,
        "required": ["results"],
        "properties": {
            "results": {
                "type": "array",
                "maxItems": len(ids),
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["target_id", "produced", "fluent", "evidence_quote"],
                    "properties": {
                        "target_id": {"type": "string", "enum": ids},
                        "produced": {"type": "boolean"},
                        "fluent": {"type": "boolean"},
                        "evidence_quote": {"type": "string", "maxLength": MAX_QUOTE_CHARS},
                    },
                },
            }
        },
    }


def evidence_payload(
    evidence: TurnEvidence, targets: Sequence[Target]
) -> dict[str, Any]:
    """The single JSON document the model sees (no other session content)."""
    return {
        "learner_turn": " ".join(str(evidence.learner_text).split()),
        "tutor_turn": " ".join(str(evidence.tutor_text or "").split()),
        "transcript_source": evidence.source,
        "targets": [
            {
                "target_id": target.target_id,
                "text": target.text,
                "pattern": f"{target.taxonomy}/{target.pattern_key}",
            }
            for target in targets
        ],
    }


def build_messages(
    evidence: TurnEvidence, targets: Sequence[Target], *, prompt: str | None = None
) -> list[Any]:
    """System prompt (Appendix A.10 proposal) plus the evidence document."""
    system = DETECTION_PROMPT if prompt is None else prompt
    if not str(system).strip():
        raise DetectionError("the detector prompt is empty")
    llm = llm_module()
    content = (
        "EVIDENCE (JSON). The learner turn is the only quotable text.\n"
        + json.dumps(evidence_payload(evidence, targets), ensure_ascii=False, sort_keys=True)
    )
    return [llm.Message("system", system), llm.Message("user", content)]


def _parse_verdicts(payload: Mapping[str, Any], targets: Sequence[Target], evidence: TurnEvidence) -> list[Verdict]:
    """Validate the answer against the plan and the learner's own words."""
    known = {target.target_id: target for target in targets}
    haystack = normalise(evidence.learner_text)
    verdicts: list[Verdict] = []
    seen: set[str] = set()
    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        raise DetectionError(f"the detector answer has no 'results' array: {payload!r}")
    for item in raw_results:
        if not isinstance(item, Mapping):
            raise DetectionError(f"a detector result is not an object: {item!r}")
        target_id = str(item.get("target_id") or "")
        if target_id not in known:
            raise DetectionError(
                f"the detector answered about {target_id!r}, which is not a target of this plan"
            )
        if target_id in seen:
            raise DetectionError(f"the detector answered twice about {target_id!r}")
        seen.add(target_id)
        produced = item.get("produced")
        fluent = item.get("fluent")
        if not isinstance(produced, bool) or not isinstance(fluent, bool):
            raise DetectionError(
                f"the detector answer for {target_id!r} is not boolean: "
                f"produced={produced!r} fluent={fluent!r}"
            )
        quote = " ".join(str(item.get("evidence_quote") or "").split())
        rejected = ""
        if produced and not quote:
            rejected = "missing_quote"
        elif produced and normalise(quote) not in haystack:
            rejected = "quote_not_in_learner_turn"
        if rejected:
            logger.warning(
                "reinjection: dropping target %s of turn %s (%s): quote %r",
                target_id,
                evidence.turn_key or evidence.utterance_id or "?",
                rejected,
                quote[:80],
            )
        verdicts.append(
            Verdict(
                target_id=target_id,
                produced=produced,
                fluent=fluent and produced,
                evidence_quote=quote[:MAX_QUOTE_CHARS],
                rejected=rejected,
            )
        )
    return verdicts


# --------------------------------------------------------------------------- #
# Reviews
# --------------------------------------------------------------------------- #
async def _reviewed_since(
    session: AsyncSession,
    *,
    user_id: int,
    target: Target,
    since: datetime,
) -> bool:
    """True when the target already collected a ``spontaneous_live`` review."""
    if target.kind == "card":
        statement = select(func.count()).select_from(SpokenReviewLog).where(
            SpokenReviewLog.card_id == target.target_uuid,
            SpokenReviewLog.user_id == user_id,
            SpokenReviewLog.mode == MODE,
            SpokenReviewLog.review_datetime_utc >= since,
        )
    else:
        statement = select(func.count()).select_from(WordReviewLog).where(
            WordReviewLog.word_id == target.target_uuid,
            WordReviewLog.user_id == user_id,
            WordReviewLog.mode == MODE,
            WordReviewLog.review_datetime_utc >= since,
        )
    return int((await session.execute(statement)).scalar_one()) > 0


def semantic_payload(
    verdict: Verdict, *, evidence: TurnEvidence, target: Target, profile: str
) -> dict[str, Any]:
    """``spoken_review_logs.semantic_json`` of a spontaneous review (auditability)."""
    return {
        "reinjection": {
            "target_id": target.target_id,
            "kind": target.kind,
            "pattern": f"{target.taxonomy}/{target.pattern_key}",
            "turn_key": evidence.turn_key or str(evidence.utterance_id or ""),
            "produced": verdict.produced,
            "fluent": verdict.fluent,
            "evidence_quote": verdict.evidence_quote,
            "source": evidence.source,
            "low_confidence": evidence.low_confidence,
            "detector_profile": profile,
        }
    }


async def _review_word(
    session: AsyncSession,
    target: Target,
    rating: int,
    *,
    user_id: int,
    now: datetime,
) -> int | None:
    """Append the ``words`` preset review and reschedule the word (§4.5, ADR-011).

    ``word_review_logs.session_id`` references a *game* session (§3.5), so a
    spontaneous review leaves it null; the voice session is recorded in the review
    cache and in ``spoken_review_logs``/``semantic_json`` of the card targets.
    """
    from app.ext.db.repo import append_word_review_log

    word = await session.get(Word, target.target_uuid)
    if word is None:
        logger.warning("reinjection: word %s disappeared before the review", target.target_id)
        return None
    scheduler = srs_scheduler.build_scheduler(
        desired_retention=srs_scheduler.load_srs_config().desired_retention,
        parameters=await srs_scheduler.load_active_parameters(session, user_id, preset="words"),
    )
    # ``Word`` carries the same (id, fsrs_state_json, due_at) shape as ``SpokenCard``,
    # so the canonical card loader/serialiser of T3.2 is reused (ADR-011, one preset
    # per log table, one implementation of the FSRS state document).
    scheduled, _log = srs_scheduler.schedule(
        card_state.load_card(word),  # type: ignore[arg-type]
        srs_scheduler.to_rating(rating),
        now,
        scheduler=scheduler,
    )
    word.fsrs_state_json = card_state.serialise_state(scheduled)
    word.due_at = card_state.as_utc(scheduled.due, field="word due instant")
    row = await append_word_review_log(
        session,
        word_id=word.id,
        user_id=user_id,
        rating=rating,
        mode=MODE,
        review_datetime_utc=now,
    )
    return int(row.id)


async def apply_reviews(
    session: AsyncSession,
    plan: SessionPlan,
    verdicts: Sequence[Verdict],
    *,
    evidence: TurnEvidence,
    now: datetime,
    profile: str = "",
    since: datetime | None = None,
    commit: bool = True,
) -> Detection:
    """Write one ``spontaneous_live`` review per accepted, not-yet-credited target."""
    cache = get_cache()
    reviewed: list[str] = []
    reviews: list[ReviewOutcome] = []
    word_ids: list[int] = []
    targets = plan.by_id()
    for verdict in verdicts:
        if not verdict.accepted or not verdict.produced:
            continue
        target = targets.get(verdict.target_id)
        if target is None:  # pragma: no cover - guarded when the verdicts are parsed
            continue
        if since is not None and await _reviewed_since(
            session, user_id=plan.user_id, target=target, since=since
        ):
            logger.info(
                "reinjection: target %s already credited in this session", target.target_id
            )
            continue
        if cache.is_reviewed(plan.session_id, target.target_id):
            logger.info(
                "reinjection: target %s already credited in the process ledger",
                target.target_id,
            )
            continue
        payload = semantic_payload(verdict, evidence=evidence, target=target, profile=profile)
        if target.kind == "card":
            outcome = await log_review(
                session,
                target.target_id,
                verdict.rating,
                MODE,
                user_id=plan.user_id,
                semantic_json=payload,
                utterance_id=evidence.utterance_id,
                now=now,
                commit=False,
            )
            reviews.append(outcome)
        else:
            log_id = await _review_word(
                session, target, verdict.rating, user_id=plan.user_id, now=now
            )
            if log_id is None:
                continue
            word_ids.append(log_id)
        cache.mark_reviewed(plan.session_id, target.target_id)
        reviewed.append(target.target_id)
    detection = Detection(
        verdicts=tuple(verdicts),
        reviewed=tuple(reviewed),
        reviews=tuple(reviews),
        word_log_ids=tuple(word_ids),
        low_confidence=evidence.low_confidence,
        profile=profile,
        committed=False,
    )
    if commit:
        await session.commit()
        detection = replace(detection, committed=True)
        for outcome in detection.reviews:
            await publish_review_logged(outcome)
    return detection


async def _record_usage(
    usage: Any,
    *,
    session: AsyncSession | None,
    session_id: str | uuid.UUID | None,
    profile: str,
) -> bool:
    """Record the paid call of the detector (T2.3), best effort."""
    if session is None or usage is None:
        return False
    try:
        from app.ext.telemetry.usage import usage_from_completion

        session_uuid = None
        if session_id:
            try:
                session_uuid = uuid.UUID(str(session_id))
            except (TypeError, ValueError):
                session_uuid = None
        await usage_from_completion(
            usage,
            session_id=session_uuid,
            profile=profile,
            meta={"stage": "reinjection_detector"},
            session=session,
        )
        return True
    except Exception as error:  # noqa: BLE001 - telemetry never breaks a turn
        logger.warning("reinjection: could not record the detector usage: %s", error)
        return False


async def detect(
    session: AsyncSession,
    plan: SessionPlan,
    evidence: TurnEvidence,
    *,
    router: Any | None = None,
    prompt: str | None = None,
    config: ReinjectionConfig | None = None,
    now: datetime | None = None,
    since: datetime | None = None,
    commit: bool = True,
) -> Detection:
    """One ``structured()`` call: did the learner produce each target correctly?

    Writes a ``spontaneous_live`` review — 4 when the use was fluent, 3 when it was
    hesitant — for every accepted target (ROADMAP §7 T4.5).  Nothing is called when
    the session has no target, which is the common case for a learner with no due
    card.
    """
    if not plan.targets:
        return Detection(skipped="no-targets", low_confidence=evidence.low_confidence)
    settings = config or load_config()
    profile = detector_profile(settings)
    instant = now or utcnow()
    messages = build_messages(evidence, plan.targets, prompt=prompt)
    schema = detection_schema([target.target_id for target in plan.targets])
    try:
        result = await (router or default_router()).structured(
            profile,
            messages,
            schema,
            schema_name=SCHEMA_NAME,
            session_id=evidence.session_id or plan.session_id,
            max_retries=1,
        )
    except DetectionError:
        raise
    except Exception as error:  # noqa: BLE001 - the router raises several types
        raise DetectionError(f"the detector call to {profile} failed: {error}") from error
    verdicts = _parse_verdicts(dict(result.data or {}), plan.targets, evidence)
    usage = getattr(result, "usage", None)
    # The usage row joins the same transaction as the reviews: a rollback never
    # leaves a paid call uncounted or a review without its cost (T2.3).
    usage_recorded = await _record_usage(
        usage,
        session=session,
        session_id=evidence.session_id or plan.session_id,
        profile=profile,
    )
    detection = await apply_reviews(
        session,
        plan,
        verdicts,
        evidence=evidence,
        now=instant,
        profile=profile,
        since=since,
        commit=commit,
    )
    return replace(
        detection,
        profile=profile,
        model=str(getattr(usage, "model", "") or ""),
        usage_recorded=usage_recorded,
    )


__all__ = [
    "DETECTION_PROMPT",
    "LOCAL_ROUTER_PATH",
    "MAX_QUOTE_CHARS",
    "MODE",
    "RATING_FLUENT",
    "RATING_HESITANT",
    "SCHEMA_NAME",
    "Detection",
    "DetectionError",
    "TurnEvidence",
    "Verdict",
    "apply_reviews",
    "build_messages",
    "default_router",
    "detect",
    "detection_schema",
    "evidence_payload",
    "llm_module",
    "normalise",
    "semantic_payload",
]
