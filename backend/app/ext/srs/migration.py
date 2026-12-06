"""SM-2 → FSRS decision for the spoken cards (ROADMAP §7 T3.2, ADR-016).

**Decision: SM-2 is not migrated and not re-enabled for our cards.** Every
``ep.spoken_cards`` row is scheduled by FSRS-6 only; the upstream
``flashcards`` table and ``app/services/flashcard_sm2.py`` stay exactly as the
fork received them.

Why converting the old cards would mean inventing history
---------------------------------------------------------
``backend/app/models/flashcard.py`` persists four SM-2 counters —``ease_factor``,
``interval``, ``repetitions`` and ``next_review``— and **no per-review log**.
FSRS needs the (rating, instant) pairs of every review to derive stability and
difficulty, and the T8.1 optimizer needs them to fit the 21 weights; those pairs
were never stored, so any conversion would fabricate ratings. ``next_review`` is a
``date`` (``datetime.date``) rather than a UTC instant, so even the due date has
no usable resolution. The remaining option, seeding ``stability``/``difficulty``
from ``interval``/``ease_factor``, would put the FSRS-6 state machine downstream
of a formula that FSRS-6 exists to replace — a state no optimizer could ever
reconcile.

Why the two schedulers must not be joined at all
------------------------------------------------
The objects differ: an upstream flashcard is a vocabulary item
(``word`` + ``definition`` + ``translation``, scoped by ``study_plan_id``), while
a spoken card is a production prompt (``prompt_cue`` + ``target_sentence``,
scoped by ``error_node_id``/``source_session_id``). Mapping one into the other
would not preserve what the learner is asked to produce, and the recognition
preset that *does* match the upstream object already exists (``ep.word_review_logs``,
preset ``words``, ADR-011). Writing FSRS state into an upstream table would also
drag our scheduler into the fork seam that §3.1/§3.5 keep clean.

Consequences
------------
* SM-2 keeps working for the Capi Languages vocabulary UI — nothing is disabled or
  rewired upstream, so merges stay cheap (ADR-007/ADR-008).
* ``ep`` cards never read ``flashcards``; the module is only able to *count* the
  upstream rows (:func:`inspect_upstream_sm2`, read-only) so the decision stays
  verifiable.
* Bringing old vocabulary into the closed cycle is an explicit product action
  (import/recreate as a ``proposed`` card through the insights/mining paths of
  T3.5 and T7.3), never a silent schedule conversion.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.clock import today_utc

logger = logging.getLogger(__name__)

#: The ADR row this task contributes to ROADMAP §R3 (T3.2 owns that section).
ADR_ID = "ADR-016"

#: Machine-readable identifier of the chosen option.
DECISION_ID = "sm2-disabled-upstream-untouched"

#: ADR status vocabulary of §R3 (proposto → aceito/revisado/rejeitado).
DECISION_STATUS = "aceito"

#: Date the decision was taken (same day it was recorded in §R3).
DECISION_DATE = "01/12/2026"

#: Upstream files the decision leaves untouched (§R2).
UPSTREAM_MODEL = "backend/app/models/flashcard.py"
UPSTREAM_SCHEDULER = "backend/app/services/flashcard_sm2.py"

#: SM-2 facts that make the conversion lossy (read from the upstream code).
SM2_QUALITY_SCALE: tuple[int, int] = (0, 5)
SM2_INITIAL_EASE = 2.5
SM2_MIN_EASE = 1.3
SM2_FIRST_INTERVALS_DAYS: tuple[int, int] = (1, 6)

#: The decision sentence that heads the ADR row.
DECISION_TITLE_PT = (
    "O SM-2 fica restrito aos `flashcards` do upstream e **não** é migrado: todo card "
    "de `ep.spoken_cards` é agendado só por FSRS-6"
)

#: Context and consequence of the ADR row (§R3, one markdown row).
DECISION_CONTEXT_PT = (
    "O `flashcards` do upstream guarda apenas quatro contadores SM-2 (`ease_factor`, "
    "`interval`, `repetitions`, `next_review`) e nenhum log por revisão: os pares "
    "(nota, instante) que o FSRS — e o otimizador da T8.1 — precisam não existem, então "
    "qualquer conversão inventaria avaliações. `next_review` é `date`, não instante UTC, e "
    "o card upstream é um item de vocabulário (`word`/`definition`/`translation` por "
    "`study_plan`), não um card falado (`prompt_cue` + `target_sentence`). Migrar também "
    "escreveria estado FSRS em tabela do upstream, acoplando nosso escalonador à costura do "
    "fork (§3.1). Consequência: o SM-2 continua ativo no vocabulário do Capi Languages, nenhuma "
    "tabela ou rota do upstream é tocada, os dois agendadores nunca se cruzam (ADR-011 já "
    "separa o preset `words`) e o caminho honesto para trazer vocabulário antigo é recriá-lo "
    "como card `proposed` via insights/mineração (T3.5, T7.3)."
)


@dataclass(frozen=True, slots=True)
class MigrationDecision:
    """The documented SM-2 → FSRS decision, as data (rendered into §R3)."""

    adr: str = ADR_ID
    decision: str = DECISION_ID
    status: str = DECISION_STATUS
    decided_on: str = DECISION_DATE
    title: str = DECISION_TITLE_PT
    context: str = DECISION_CONTEXT_PT
    upstream_files: tuple[str, ...] = field(
        default=(UPSTREAM_MODEL, UPSTREAM_SCHEDULER), compare=False
    )

    def adr_row(self) -> str:
        """The ready markdown row for ROADMAP §R3."""
        return (
            f"| {self.adr} | {self.title} | **{self.status}** (T3.2, {self.decided_on}) | "
            f"{self.context} |"
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "adr": self.adr,
            "decision": self.decision,
            "status": self.status,
            "decided_on": self.decided_on,
            "title": self.title,
            "context": self.context,
            "upstream_files": list(self.upstream_files),
            "migrates_sm2_cards": False,
            "sm2_disabled_for_ep_cards": False,
        }


def decision() -> MigrationDecision:
    """The single source of truth for what T3.2 decided about SM-2."""
    return MigrationDecision()


@dataclass(frozen=True, slots=True)
class Sm2Inventory:
    """Read-only count of the upstream SM-2 cards (evidence for the ADR)."""

    table_present: bool
    total_cards: int = 0
    cards_due: int = 0
    cards_with_history: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "table_present": self.table_present,
            "total_cards": self.total_cards,
            "cards_due": self.cards_due,
            "cards_with_history": self.cards_with_history,
        }


async def inspect_upstream_sm2(
    session: AsyncSession,
    *,
    today: date | None = None,
) -> Sm2Inventory:
    """Count the upstream SM-2 cards **without touching a single row**.

    ``cards_with_history`` counts rows with ``repetitions > 0``: they prove reviews
    happened, and that those reviews left no rating or timestamp behind — which is
    exactly why ADR-016 refuses to convert them.

    The query is skipped when the table is absent (the extension runs on its own
    ``ep`` schema in tests and in the SQLite fallback).
    """
    connection = await session.connection()
    present = await connection.run_sync(
        lambda sync_connection: inspect(sync_connection).has_table("flashcards")
    )
    if not present:
        return Sm2Inventory(table_present=False)

    day = (today or today_utc()).isoformat()
    total = int(await session.scalar(text("SELECT count(*) FROM flashcards")) or 0)
    due = int(
        await session.scalar(
            text("SELECT count(*) FROM flashcards WHERE next_review <= :day"), {"day": day}
        )
        or 0
    )
    with_history = int(
        await session.scalar(text("SELECT count(*) FROM flashcards WHERE repetitions > 0")) or 0
    )
    return Sm2Inventory(
        table_present=True,
        total_cards=total,
        cards_due=due,
        cards_with_history=with_history,
    )


__all__ = [
    "ADR_ID",
    "DECISION_CONTEXT_PT",
    "DECISION_DATE",
    "DECISION_ID",
    "DECISION_STATUS",
    "DECISION_TITLE_PT",
    "MigrationDecision",
    "SM2_FIRST_INTERVALS_DAYS",
    "SM2_INITIAL_EASE",
    "SM2_MIN_EASE",
    "SM2_QUALITY_SCALE",
    "Sm2Inventory",
    "UPSTREAM_MODEL",
    "UPSTREAM_SCHEDULER",
    "decision",
    "inspect_upstream_sm2",
]
