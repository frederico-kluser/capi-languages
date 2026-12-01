"""FSRS-6 scheduler for the spoken cards (ROADMAP §7 T3.2).

Layout:

* :mod:`app.ext.srs.scheduler` — ``flags.yaml['srs']`` → :class:`fsrs.Scheduler`,
  plus the active ``ep.fsrs_parameters`` weights (T8.1's seam);
* :mod:`app.ext.srs.cards` — ``spoken_cards.fsrs_state_json`` ⇄ :class:`fsrs.Card`
  and the UTC rules of §3.5;
* :mod:`app.ext.srs.queue` — the due queue, the daily new-card budget and the
  single append-only review write path;
* :mod:`app.ext.srs.service` — the functions the HTTP layer (T4.3) calls;
* :mod:`app.ext.srs.migration` — the SM-2 decision (ADR-016).

``optimizer.py`` belongs to T8.1 and is not part of this package yet.
"""

from app.ext.srs.cards import (
    as_utc,
    desired_retention_of,
    is_new,
    iso_utc,
    load_card,
    new_card,
    parse_utc,
    require_utc,
    serialise_state,
    state_name,
    store_state,
)
from app.ext.srs.errors import (
    CardNotFoundError,
    CardNotReviewableError,
    CardStateError,
    InvalidMetricError,
    InvalidModeError,
    InvalidRatingError,
    InvalidTimestampError,
    SrsConfigError,
    SrsError,
)
from app.ext.srs.migration import (
    ADR_ID,
    DECISION_ID,
    DECISION_STATUS,
    MigrationDecision,
    Sm2Inventory,
    decision,
    inspect_upstream_sm2,
)
from app.ext.srs.queue import (
    REVIEW_MODES,
    QueueItem,
    QueueKind,
    ReviewOutcome,
    due_cards,
    introduced_today,
    new_cards,
    publish_review_logged,
    review,
    review_queue,
)
from app.ext.srs.scheduler import (
    SrsConfig,
    build_scheduler,
    load_active_parameters,
    load_srs_config,
    schedule,
    seeded_fuzz,
    to_rating,
)
from app.ext.srs.service import get_card, get_due, log_review, next_new_count

__all__ = [
    "ADR_ID",
    "DECISION_ID",
    "DECISION_STATUS",
    "REVIEW_MODES",
    "CardNotFoundError",
    "CardNotReviewableError",
    "CardStateError",
    "InvalidMetricError",
    "InvalidModeError",
    "InvalidRatingError",
    "InvalidTimestampError",
    "MigrationDecision",
    "QueueItem",
    "QueueKind",
    "ReviewOutcome",
    "Sm2Inventory",
    "SrsConfig",
    "SrsConfigError",
    "SrsError",
    "as_utc",
    "build_scheduler",
    "decision",
    "desired_retention_of",
    "due_cards",
    "get_card",
    "get_due",
    "inspect_upstream_sm2",
    "introduced_today",
    "is_new",
    "iso_utc",
    "load_active_parameters",
    "load_card",
    "load_srs_config",
    "log_review",
    "new_cards",
    "new_card",
    "next_new_count",
    "parse_utc",
    "publish_review_logged",
    "require_utc",
    "review",
    "review_queue",
    "schedule",
    "seeded_fuzz",
    "serialise_state",
    "state_name",
    "store_state",
    "to_rating",
]
