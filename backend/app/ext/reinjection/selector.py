"""Target selection for the spontaneous reinjection (ROADMAP §7 T4.5, §3.4).

Before a session starts, :func:`select_targets` picks the 3–5 cards the tutor has
to steer the learner into producing.  The rules come from ROADMAP §7 T4.5,
§3.4 ("Reinjeção") and K2 §3.3:

1. **due first** — ``spoken_cards`` with ``status`` in ``proposed``/``active`` and
   ``due_at <= now``, ordered by the recurrence and the weakness of their
   ``error_nodes`` row (recurring patterns first, then most overdue, then lowest
   ``ewma_mastery``);
2. **weakest afterwards** — when fewer than ``targets_per_session[0]`` cards are
   due, the most-lapsed active cards top the selection up to the minimum;
3. **never a mastered pattern** — a card whose ``error_nodes.ewma_mastery`` is
   *above* ``reinjection.mastered_threshold`` is excluded (equality is allowed: the
   threshold is a ceiling, not a floor);
4. **one target per pattern** — two cards of the same ``error_nodes`` row would ask
   the tutor for the same structure twice in one conversation, so the strongest
   card of each node wins and the others are dropped;
5. **cap** — never more than ``targets_per_session[1]`` targets, never more than the
   ``[HIDDEN_TARGETS]`` ceiling of Appendix A.2.

Only cards linked to an ``error_nodes`` row are eligible, because ``[HIDDEN_TARGETS]``
renders the ``(taxonomy, pattern_key)`` coordinate of the node (§3.4, §4.2) and a
card without one would point the insight pipeline at the wrong error node (or at
none).  Unlinked cards keep flowing through the normal review queue; they are not
lost, they are simply not usable as a hidden target.  This is recorded in
``.work/roadmap/T4.5.md``.

Optional word targets (``reinjection.include_words``): up to
``words_per_session`` words of the bank whose FSRS **stability** is in the
"consolidating" band of ``flags.yaml['word_game']['tiers_stability_days']``
(ROADMAP §4.5: < 3 days learning · 3–21 consolidating · ≥ 21 mastered).

Determinism: the RNG is injected (``rng=``) and only breaks **ties** — candidates
are shuffled before the stable sort, so the same seed always yields the same plan
and two sessions of the same learner never look identical by accident.  The
default seed is derived from the session id, which makes a reselection after a
backend restart reproducible (:func:`seed_for`).
"""

from __future__ import annotations

import logging
import random
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.db.models import ErrorNode, SpokenCard, Word
from app.ext.reinjection.config import (
    ReinjectionConfig,
    ReinjectionConfigError,
    load_config,
)
from app.ext.srs.cards import as_utc, require_utc

logger = logging.getLogger(__name__)

TargetKind = Literal["card", "word"]

#: ``spoken_cards.status`` values that may be reinjected (§3.5).
CARD_STATUSES: tuple[str, ...] = ("proposed", "active")

#: ``words.status`` values that may be reinjected (§3.5: only enriched words).
WORD_STATUS = "ready"

#: Taxonomy coordinate used for a word target: using a word in speech is a lexical
#: gap, which is the ``collocation_gap`` row of ``content/taxonomy/keys.yaml`` (§4.2).
WORD_TAXONOMY = "collocation_gap"

#: Prefix of the ``pattern_key`` of a word target (``word:<term_norm>``).
WORD_PATTERN_PREFIX = "word:"

#: Fallback of ``word_game.tiers_stability_days`` when the block is absent.  The
#: canonical values live in ROADMAP §3.6; this constant exists so a checkout whose
#: ``flags.yaml`` predates the block still selects word targets sensibly.
DEFAULT_TIER_BOUNDS_DAYS = (3.0, 21.0)

Tier = Literal["new", "learning", "consolidating", "mastered"]


class ReinjectionSelectionError(RuntimeError):
    """The target selection cannot run with the data it was given."""


@dataclass(frozen=True, slots=True)
class Target:
    """One hidden target of the session.

    ``kind`` tells the detector which SRS preset the review belongs to:
    ``card`` → ``spoken_cards``/``spoken_review_logs``, ``word`` → ``words``/
    ``word_review_logs`` (ADR-011).
    """

    target_id: str
    kind: TargetKind
    text: str
    taxonomy: str
    pattern_key: str
    error_node_id: str | None = None
    recurrence: int = 0
    mastery: float | None = None
    due_at: datetime | None = None
    tier: str | None = None
    is_new: bool = False

    def __post_init__(self) -> None:
        if not str(self.text or "").strip():
            raise ReinjectionSelectionError("a target needs a non-empty sentence or word")
        if not str(self.pattern_key or "").strip():
            raise ReinjectionSelectionError(
                f"target {self.target_id!r} has no pattern_key; the tail renders the "
                "(taxonomy, pattern_key) coordinate of the error node"
            )
        if self.kind not in ("card", "word"):
            raise ReinjectionSelectionError(f"unknown target kind {self.kind!r}")

    @property
    def target_uuid(self) -> uuid.UUID:
        """The ``spoken_cards.id`` / ``words.id`` behind the target."""
        try:
            return uuid.UUID(self.target_id)
        except (TypeError, ValueError) as error:
            raise ReinjectionSelectionError(
                f"target id {self.target_id!r} is not a uuid"
            ) from error

    def as_dict(self) -> dict[str, Any]:
        """JSON-serialisable form (logs, API payloads, tests)."""
        return {
            "target_id": self.target_id,
            "kind": self.kind,
            "text": self.text,
            "taxonomy": self.taxonomy,
            "pattern_key": self.pattern_key,
            "error_node_id": self.error_node_id,
            "recurrence": self.recurrence,
            "mastery": self.mastery,
            "due_at": None if self.due_at is None else as_utc(self.due_at).isoformat(),
            "tier": self.tier,
            "is_new": self.is_new,
        }


@dataclass(frozen=True, slots=True)
class SessionPlan:
    """The frozen target set of one session (what the tail renders and the
    detector checks)."""

    session_id: str
    user_id: int
    targets: tuple[Target, ...] = ()
    created_at: datetime = field(default_factory=utcnow)
    reason: str = ""

    @property
    def card_targets(self) -> tuple[Target, ...]:
        return tuple(target for target in self.targets if target.kind == "card")

    @property
    def word_targets(self) -> tuple[Target, ...]:
        return tuple(target for target in self.targets if target.kind == "word")

    def by_id(self) -> dict[str, Target]:
        return {target.target_id: target for target in self.targets}

    def as_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "user_id": self.user_id,
            "created_at": self.created_at.isoformat().replace("+00:00", "Z"),
            "reason": self.reason,
            "targets": [target.as_dict() for target in self.targets],
        }


def seed_for(session_id: str | uuid.UUID | None) -> int:
    """Deterministic RNG seed of one session (stable across restarts).

    A string seed would also be stable, but hashing to an int keeps the value
    printable in a log and lets a test reproduce a plan with ``random.Random(seed)``.
    """
    text = "reinjection:" + ("" if session_id is None else str(session_id))
    return int.from_bytes(uuid.uuid5(uuid.NAMESPACE_URL, text).bytes[:8], "big")


def tie_break_rng() -> random.Random:
    """An unseeded generator used only to break ties in the selection.

    Not a security primitive: the shuffles below reorder candidates of identical
    priority so two sessions do not pick the identical subset (§7 T4.5).
    """
    return random.Random()  # noqa: S311 - a tie-breaker, never a secret


# --------------------------------------------------------------------------- #
# Card targets
# --------------------------------------------------------------------------- #
def _optional_utc(value: datetime | None) -> datetime | None:
    return None if value is None else as_utc(value)


def _is_due(target: Target, now: datetime) -> bool:
    return target.due_at is not None and target.due_at <= now


def _due_key(target: Target, now: datetime) -> tuple[int, int, float, float]:
    """Order of the *due* cards: recurring patterns, then most overdue, then weakest.

    The unique id is deliberately absent: equal keys are a tie, and a tie is broken
    by the injected RNG (the shuffle done before the stable sort), never by accident.
    """
    overdue = (now - target.due_at).total_seconds() if target.due_at is not None else 0.0
    return (
        -int(target.recurrence),
        -int(overdue),
        float(target.mastery if target.mastery is not None else 1.0),
        int(target.due_at.timestamp()) if target.due_at is not None else 0,
    )


def _weak_key(target: Target) -> tuple[float, int, float]:
    """Order of the *fallback* cards: lowest mastery, most recurring, earliest due."""
    return (
        float(target.mastery if target.mastery is not None else 1.0),
        -int(target.recurrence),
        target.due_at.timestamp() if target.due_at is not None else float("inf"),
    )


def card_target_from(card: SpokenCard, node: ErrorNode) -> Target:
    """Build the :class:`Target` of a card + its error node."""
    return Target(
        target_id=str(card.id),
        kind="card",
        text=str(card.target_sentence),
        taxonomy=str(node.taxonomy),
        pattern_key=str(node.pattern_key),
        error_node_id=str(node.id),
        recurrence=int(node.recurrence_count or 0),
        mastery=float(node.ewma_mastery) if node.ewma_mastery is not None else None,
        due_at=_optional_utc(card.due_at),
        is_new=not card.fsrs_state_json,
    )


async def _card_candidates(session: AsyncSession, user_id: int) -> list[tuple[SpokenCard, ErrorNode]]:
    statement = (
        select(SpokenCard, ErrorNode)
        .join(ErrorNode, SpokenCard.error_node_id == ErrorNode.id)
        .where(
            SpokenCard.user_id == user_id,
            SpokenCard.status.in_(CARD_STATUSES),
            ErrorNode.user_id == user_id,
        )
    )
    rows = (await session.execute(statement)).all()
    return [(row[0], row[1]) for row in rows]


def _dedupe(targets: Sequence[Target]) -> list[Target]:
    """Keep one target per error node and per sentence, preserving the order."""
    seen_nodes: set[str] = set()
    seen_text: set[str] = set()
    kept: list[Target] = []
    for target in targets:
        node_key = target.error_node_id or target.target_id
        text_key = " ".join(target.text.casefold().split())
        if node_key in seen_nodes or text_key in seen_text:
            continue
        seen_nodes.add(node_key)
        seen_text.add(text_key)
        kept.append(target)
    return kept


def choose_cards(
    candidates: Sequence[Target],
    *,
    config: ReinjectionConfig,
    now: datetime,
    rng: random.Random,
) -> list[Target]:
    """The deterministic card selection (pure: no I/O, fully unit-testable).

    Excludes mastered nodes, takes the due cards first, tops the selection up to
    ``targets_per_session[0]`` with the weakest cards and stops at
    ``targets_per_session[1]``.
    """
    eligible = [
        target
        for target in candidates
        if target.mastery is None or target.mastery <= config.mastered_threshold
    ]
    # Stable input order, then a shuffle: the stable sorts below break every tie
    # with the injected RNG, so the plan is reproducible per seed and never depends
    # on the row order the database happened to return.
    shuffled = sorted(eligible, key=lambda item: item.target_id)
    rng.shuffle(shuffled)
    due = _dedupe(
        sorted((target for target in shuffled if _is_due(target, now)), key=lambda t: _due_key(t, now))
    )
    weak = _dedupe(
        sorted((target for target in shuffled if not _is_due(target, now)), key=_weak_key)
    )
    picked = due[: config.max_targets]
    if len(picked) < config.min_targets:
        blocked = {target.error_node_id or target.target_id for target in picked}
        extra = [
            target
            for target in weak
            if (target.error_node_id or target.target_id) not in blocked
        ]
        picked = [*picked, *extra[: config.min_targets - len(picked)]]
    return picked[: config.max_targets]


async def select_card_targets(
    session: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
    config: ReinjectionConfig | None = None,
    rng: random.Random | None = None,
) -> list[Target]:
    """Select the hidden *card* targets of one session (ROADMAP §7 T4.5)."""
    settings = config or load_config()
    instant = require_utc(now) if now is not None else utcnow()
    if settings.max_targets == 0:
        return []
    rows = await _card_candidates(session, int(user_id))
    candidates = [card_target_from(card, node) for card, node in rows]
    generator = rng if rng is not None else tie_break_rng()
    return choose_cards(candidates, config=settings, now=instant, rng=generator)


# --------------------------------------------------------------------------- #
# Word targets (optional)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class TierBounds:
    """``word_game.tiers_stability_days`` as two day counts (§4.5)."""

    learning_days: float
    mastered_days: float

    def tier_of(self, stability_days: float | None) -> Tier:
        """Faixa of a word from its FSRS stability (§4.5: <3 · 3–21 · ≥21)."""
        if stability_days is None:
            return "new"
        if stability_days < self.learning_days:
            return "learning"
        if stability_days < self.mastered_days:
            return "consolidating"
        return "mastered"


def load_tier_bounds(data: Mapping[str, Any] | None = None) -> TierBounds:
    """Read the canonical tier bounds of ``flags.yaml['word_game']`` (§4.5)."""
    block: Any = data if data is not None else ext_config.flags().get("word_game")
    bounds = block.get("tiers_stability_days") if isinstance(block, Mapping) else None
    if not isinstance(bounds, Mapping):
        logger.warning(
            "config/flags.yaml has no word_game.tiers_stability_days; using the ROADMAP §4.5 "
            "defaults (%s, %s days)",
            *DEFAULT_TIER_BOUNDS_DAYS,
        )
        return TierBounds(*DEFAULT_TIER_BOUNDS_DAYS)
    try:
        learning = float(bounds["learning"])
        mastered = float(bounds["mastered"])
    except (KeyError, TypeError, ValueError) as error:
        raise ReinjectionConfigError(
            "config/flags.yaml['word_game']['tiers_stability_days'] must hold the numeric "
            f"keys 'learning' and 'mastered'; got {dict(bounds)!r}"
        ) from error
    if not 0 <= learning < mastered:
        raise ReinjectionConfigError(
            "config/flags.yaml['word_game']['tiers_stability_days'] must satisfy "
            f"0 <= learning < mastered, got {learning} / {mastered}"
        )
    return TierBounds(learning_days=learning, mastered_days=mastered)


def stability_days(word: Word) -> float | None:
    """FSRS stability of a word in days, or ``None`` when it never was reviewed."""
    state = word.fsrs_state_json
    if not isinstance(state, Mapping):
        return None
    value = state.get("stability")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def word_target_from(word: Word, *, tier: str, stability: float | None = None) -> Target:
    """Build the :class:`Target` of a bank word in the *consolidating* band."""
    term = str(word.term).strip()
    pattern_key = f"{WORD_PATTERN_PREFIX}{word.term_norm or term.casefold()}"
    return Target(
        target_id=str(word.id),
        kind="word",
        text=term,
        taxonomy=WORD_TAXONOMY,
        pattern_key=pattern_key[:128],
        mastery=stability if stability is not None else stability_days(word),
        due_at=_optional_utc(word.due_at),
        tier=tier,
    )


def _word_key(target: Target) -> tuple[int, float]:
    """Due words first, then the weakest (lowest stability) of the band."""
    stability = target.mastery
    return (0 if target.due_at is not None else 1, stability if stability is not None else 0.0)


def choose_words(
    candidates: Sequence[Target],
    *,
    config: ReinjectionConfig,
    rng: random.Random,
) -> list[Target]:
    """Up to ``words_per_session`` consolidating words (pure selection)."""
    if not config.include_words or config.words_per_session <= 0:
        return []
    shuffled = sorted(candidates, key=lambda item: item.target_id)
    rng.shuffle(shuffled)
    ordered = sorted(shuffled, key=_word_key)
    return _dedupe(ordered)[: config.words_per_session]


async def select_word_targets(
    session: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
    config: ReinjectionConfig | None = None,
    rng: random.Random | None = None,
    bounds: TierBounds | None = None,
) -> list[Target]:
    """Select the optional hidden *word* targets of one session (§4.5, T4.5)."""
    settings = config or load_config()
    if not settings.include_words or settings.words_per_session <= 0:
        return []
    if now is not None:
        require_utc(now)  # a caller-supplied instant must be aware UTC (ADR-006)
    limits = bounds or load_tier_bounds()
    statement = select(Word).where(Word.user_id == int(user_id), Word.status == WORD_STATUS)
    words = list((await session.execute(statement)).scalars().all())
    candidates: list[Target] = []
    for word in words:
        stability = stability_days(word)
        tier = limits.tier_of(stability)
        if tier != "consolidating":
            continue
        # ``mastery`` carries the stability (days) of the word: it is the sorting key
        # of the "consolidating" band, which has no error node (§4.5).
        candidates.append(word_target_from(word, tier=tier, stability=stability))
    generator = rng if rng is not None else tie_break_rng()
    return choose_words(candidates, config=settings, rng=generator)


# --------------------------------------------------------------------------- #
# The plan
# --------------------------------------------------------------------------- #
async def select_targets(
    session: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
    config: ReinjectionConfig | None = None,
    rng: random.Random | None = None,
    include_words: bool | None = None,
) -> tuple[Target, ...]:
    """Every hidden target of one session: the cards, then the optional words."""
    settings = config or load_config()
    if include_words is False:
        settings = replace(settings, include_words=False, words_per_session=0)
    generator = rng if rng is not None else tie_break_rng()
    cards = await select_card_targets(
        session, user_id, now=now, config=settings, rng=generator
    )
    words = await select_word_targets(session, user_id, now=now, config=settings, rng=generator)
    return (*cards, *words)


def new_plan(
    *,
    session_id: str | uuid.UUID,
    user_id: int,
    targets: Sequence[Target] = (),
    now: datetime | None = None,
    reason: str = "",
) -> SessionPlan:
    """Freeze a selection as the plan of one session."""
    return SessionPlan(
        session_id=str(session_id),
        user_id=int(user_id),
        targets=tuple(targets),
        created_at=utcnow() if now is None else require_utc(now),
        reason=reason,
    )


class SessionCache:
    """In-process memory of the plans and of the reviews already written.

    The plan has to survive several turns of the same session, and the ``ep``
    schema has no column for it (a new table would need a migration, which belongs
    to T2.2).  The cache is therefore deliberately small and disposable:

    * :meth:`remember` is called when the session is created and when the
      ``/internal/sessions/{id}/context`` route first renders the tail;
    * :meth:`plan` returns the frozen plan, or selects a new one (deterministically:
      the RNG seed comes from the session id, so a backend restart reproduces it);
    * the review ledger only *avoids a second review of the same target inside the
      same session* when the database anchor is unavailable; the durable guard is a
      query on the append-only log (:mod:`app.ext.reinjection.detector`).
    """

    def __init__(self, *, max_sessions: int = 512) -> None:
        self._plans: dict[str, SessionPlan] = {}
        self._reviewed: dict[str, set[str]] = {}
        self._max_sessions = max(1, int(max_sessions))

    def remember(self, plan: SessionPlan) -> SessionPlan:
        if len(self._plans) >= self._max_sessions and plan.session_id not in self._plans:
            for stale in list(self._plans)[: max(1, self._max_sessions // 8)]:
                self._plans.pop(stale, None)
                self._reviewed.pop(stale, None)
        self._plans[plan.session_id] = plan
        return plan

    def plan(self, session_id: str | uuid.UUID) -> SessionPlan | None:
        return self._plans.get(str(session_id))

    def mark_reviewed(self, session_id: str | uuid.UUID, target_id: str) -> bool:
        """Record a review; ``False`` when the target was already reviewed."""
        reviewed = self._reviewed.setdefault(str(session_id), set())
        if target_id in reviewed:
            return False
        reviewed.add(target_id)
        return True

    def is_reviewed(self, session_id: str | uuid.UUID, target_id: str) -> bool:
        return target_id in self._reviewed.get(str(session_id), set())

    def forget(self, session_id: str | uuid.UUID) -> None:
        self._plans.pop(str(session_id), None)
        self._reviewed.pop(str(session_id), None)

    def clear(self) -> None:
        self._plans.clear()
        self._reviewed.clear()

    def __len__(self) -> int:
        return len(self._plans)


_cache = SessionCache()


def get_cache() -> SessionCache:
    """Process-wide plan cache (the one the API seam talks to)."""
    return _cache


def set_cache(cache: SessionCache | None) -> None:
    """Replace the process-wide cache (tests and workers)."""
    global _cache
    _cache = cache or SessionCache()


def reset_cache() -> SessionCache:
    """Clear the process-wide cache (tests)."""
    set_cache(SessionCache())
    return get_cache()


async def plan_for_session(
    session: AsyncSession,
    *,
    session_id: str | uuid.UUID,
    user_id: int,
    now: datetime | None = None,
    config: ReinjectionConfig | None = None,
    rng: random.Random | None = None,
    refresh: bool = False,
) -> SessionPlan:
    """The plan of ``session_id``: the cached one, or a fresh (deterministic) one."""
    cache = get_cache()
    existing = cache.plan(session_id)
    if existing is not None and not refresh:
        return existing
    settings = config or load_config()
    instant = require_utc(now) if now is not None else utcnow()
    if rng is not None:
        generator = rng
    else:
        # Reproducible tie-breaker: the seed is the session id, so a reselection
        # after a backend restart yields the same plan (§7 T4.5).
        generator = random.Random(seed_for(session_id))  # noqa: S311 - never a secret
    targets = await select_targets(session, user_id, now=instant, config=settings, rng=generator)
    plan = new_plan(
        session_id=session_id, user_id=user_id, targets=targets, now=instant, reason="selected"
    )
    logger.info(
        "reinjection plan for session %s: %d card target(s), %d word target(s)",
        session_id,
        len(plan.card_targets),
        len(plan.word_targets),
    )
    return cache.remember(plan) if not refresh else plan


__all__ = [
    "CARD_STATUSES",
    "DEFAULT_TIER_BOUNDS_DAYS",
    "WORD_PATTERN_PREFIX",
    "WORD_STATUS",
    "WORD_TAXONOMY",
    "ReinjectionSelectionError",
    "SessionCache",
    "SessionPlan",
    "Target",
    "TierBounds",
    "card_target_from",
    "choose_cards",
    "choose_words",
    "get_cache",
    "load_tier_bounds",
    "new_plan",
    "plan_for_session",
    "reset_cache",
    "seed_for",
    "select_card_targets",
    "select_targets",
    "select_word_targets",
    "set_cache",
    "stability_days",
    "tie_break_rng",
    "word_target_from",
]
