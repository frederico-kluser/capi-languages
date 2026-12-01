"""FSRS card state ⇄ ``ep.spoken_cards`` (ROADMAP §3.5, §7 T3.2).

``fsrs_state_json`` is the *only* persisted card state: this module is the single
place that reads and writes it, and the only place that owns the two timestamp
rules of the schema:

* every instant is UTC (ADR-006) — :func:`require_utc` refuses a naive or
  non-UTC value coming from a caller, :func:`as_utc` normalises a value coming
  back from the database (SQLite drops ``tzinfo``; the wall clock it keeps is
  UTC because that is what was written);
* ``due_at`` stays a real, indexed column (``spoken_cards_due``) and is always
  the same instant as ``fsrs_state_json["due"]``; :func:`store_state` writes
  both at once so a reader can query the queue without parsing JSON.

The JSON document is a py-fsrs :class:`~fsrs.Card.to_dict` payload plus a
``schema_version`` key: ``Card.from_dict`` ignores unknown keys, so T8.1 can
rebuild a :class:`~fsrs.Card` straight from the column and remap it with
``Scheduler.reschedule_card`` when new weights are activated.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fsrs import Card, State

from app.ext.core.clock import utcnow
from app.ext.db.models import SpokenCard
from app.ext.srs.errors import CardStateError, InvalidTimestampError

#: The columns every state document must carry (a py-fsrs ``CardDict``).
STATE_KEYS: tuple[str, ...] = (
    "card_id",
    "state",
    "step",
    "stability",
    "difficulty",
    "due",
    "last_review",
)

#: Version of the document layout; bump only with a migration for the column.
STATE_SCHEMA_VERSION = 1

#: ``spoken_cards.status`` values that still accept a review (ROADMAP §3.5).
REVIEWABLE_STATUSES: tuple[str, ...] = ("proposed", "active")

#: ``card_id`` is a signed 64-bit integer in py-fsrs; derive it deterministically.
CARD_ID_MASK = (1 << 63) - 1


def as_utc(value: datetime, *, field: str = "timestamp") -> datetime:
    """Return ``value`` as an aware UTC instant, normalising naive input.

    A naive value is what a SQLite round trip returns for a ``timestamptz``
    column: the wall clock is already UTC because :func:`require_utc` only ever
    let UTC instants reach the database, so attaching UTC restores the contract
    instead of guessing a zone.
    """
    if not isinstance(value, datetime):
        raise InvalidTimestampError(
            f"{field} must be a datetime, got {type(value).__name__}: {value!r}"
        )
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def require_utc(value: datetime, *, field: str = "timestamp") -> datetime:
    """Validate a *caller supplied* instant: aware, UTC, no silent conversion."""
    if not isinstance(value, datetime):
        raise InvalidTimestampError(
            f"{field} must be a datetime, got {type(value).__name__}: {value!r}"
        )
    if value.tzinfo is None or value.utcoffset() is None:
        raise InvalidTimestampError(
            f"{field} must be timezone-aware UTC, got naive {value.isoformat()}; "
            "use app.ext.core.clock.utcnow() (ADR-006)"
        )
    offset = value.utcoffset()
    if offset != timedelta(0):
        raise InvalidTimestampError(
            f"{field} must be UTC, got offset {offset}; convert with .astimezone(UTC) first"
        )
    return value.astimezone(UTC)


def iso_utc(value: datetime) -> str:
    """Serialise an instant the way the extension writes it (``…Z``)."""
    return as_utc(value).isoformat().replace("+00:00", "Z")


def parse_utc(value: str, *, field: str = "timestamp") -> datetime:
    """Parse an ISO-8601 instant written by :func:`iso_utc` (or py-fsrs)."""
    if not isinstance(value, str):
        raise InvalidTimestampError(
            f"{field} must be an ISO-8601 string, got {type(value).__name__}: {value!r}"
        )
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise InvalidTimestampError(f"{field} is not ISO-8601: {value!r}") from error
    return as_utc(parsed, field=field)


def card_id_for(card_uuid: uuid.UUID) -> int:
    """Deterministic py-fsrs ``card_id`` for a ``spoken_cards.id`` uuid.

    py-fsrs would otherwise mint an epoch-millisecond id (and sleep 1 ms to avoid
    collisions), which makes scheduling irreproducible across runs.
    """
    if not isinstance(card_uuid, uuid.UUID):
        raise CardStateError(f"spoken card id must be a uuid, got {card_uuid!r}")
    return (card_uuid.int & CARD_ID_MASK) or 1


def new_card(card_uuid: uuid.UUID, *, now: datetime | None = None) -> Card:
    """A fresh FSRS-6 card in ``Learning`` step 0, due at ``now``."""
    instant = require_utc(now, field="card due instant") if now is not None else utcnow()
    return Card(card_id=card_id_for(card_uuid), state=State.Learning, step=0, due=instant)


def is_new(card: SpokenCard) -> bool:
    """True until the card collects its first review (``fsrs_state_json`` null)."""
    return not card.fsrs_state_json


def load_card(card: SpokenCard) -> Card:
    """Rebuild the py-fsrs card stored in ``fsrs_state_json``.

    A card without state is a new card, due at ``due_at`` when the row sets it
    (a ``proposed`` card may be accepted with a due date before its first
    review) and due now otherwise.
    """
    stored = card.fsrs_state_json
    if not stored:
        due = as_utc(card.due_at, field="spoken_cards.due_at") if card.due_at else None
        return new_card(card.id, now=due)

    if not isinstance(stored, dict):
        raise CardStateError(
            f"spoken_cards.fsrs_state_json of card {card.id} must be an object, "
            f"got {type(stored).__name__}"
        )
    missing = [key for key in STATE_KEYS if key not in stored]
    if missing:
        raise CardStateError(
            f"spoken_cards.fsrs_state_json of card {card.id} is missing {missing}; "
            "call scripts/roadmap_sync.py --write if the canonical layout changed"
        )
    try:
        last_review = stored["last_review"]
        return Card(
            card_id=int(stored["card_id"]),
            state=State(int(stored["state"])),
            step=None if stored["step"] is None else int(stored["step"]),
            stability=None if stored["stability"] is None else float(stored["stability"]),
            difficulty=None if stored["difficulty"] is None else float(stored["difficulty"]),
            due=parse_utc(stored["due"], field="fsrs_state_json['due']"),
            last_review=(
                None if last_review is None else parse_utc(last_review, field="last_review")
            ),
        )
    except (TypeError, ValueError) as error:
        raise CardStateError(
            f"spoken_cards.fsrs_state_json of card {card.id} is invalid: {error}"
        ) from error


def serialise_state(card: Card) -> dict[str, Any]:
    """The ``fsrs_state_json`` document for a scheduled card."""
    return {
        "schema_version": STATE_SCHEMA_VERSION,
        "card_id": int(card.card_id),
        "state": int(card.state),
        "step": card.step,
        "stability": card.stability,
        "difficulty": card.difficulty,
        "due": iso_utc(card.due),
        "last_review": None if card.last_review is None else iso_utc(card.last_review),
    }


def store_state(row: SpokenCard, card: Card) -> None:
    """Persist a scheduled card: JSON state and the indexed ``due_at`` together."""
    row.fsrs_state_json = serialise_state(card)
    row.due_at = as_utc(card.due, field="card due instant")


def desired_retention_of(row: SpokenCard) -> float:
    """The card's own retention target (``spoken_cards.desired_retention``).

    Per card, not global: a ``proposed`` card that is hard for this learner can be
    scheduled at a higher retention without changing the preset (ROADMAP §3.5).
    """
    stored = row.desired_retention
    if stored is None:
        raise CardStateError(f"spoken_cards.desired_retention of card {row.id} is null")
    retention = float(stored)
    if not 0.0 < retention < 1.0:
        raise CardStateError(
            f"spoken_cards.desired_retention of card {row.id} must be in (0, 1), "
            f"got {retention}"
        )
    return retention


def state_name(row: SpokenCard) -> str:
    """``learning`` · ``review`` · ``relearning`` (lower case, for the API)."""
    stored = row.fsrs_state_json
    if not stored:
        return State.Learning.name.lower()
    try:
        return State(int(stored["state"])).name.lower()
    except (KeyError, TypeError, ValueError) as error:
        raise CardStateError(
            f"spoken_cards.fsrs_state_json of card {row.id} has no valid state"
        ) from error


__all__ = [
    "CARD_ID_MASK",
    "REVIEWABLE_STATUSES",
    "STATE_KEYS",
    "STATE_SCHEMA_VERSION",
    "as_utc",
    "card_id_for",
    "desired_retention_of",
    "is_new",
    "iso_utc",
    "load_card",
    "new_card",
    "parse_utc",
    "require_utc",
    "serialise_state",
    "state_name",
    "store_state",
]
