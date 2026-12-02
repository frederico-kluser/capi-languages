"""The weekly/monthly window of one dossier (ROADMAP §7 T7.5).

A dossier is **idempotent by period**: the document depends only on the period and
on the persisted evidence, never on the instant it was generated.  The period is
therefore a first-class value with a stable key (``2026-W49`` for a week,
``2026-12`` for a month) used by the cache and by the export routes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from app.ext.integrations.dossier.errors import DossierEvidenceError

PeriodKind = Literal["week", "month"]

#: Accepted period kinds (the request model validates against this tuple).
PERIOD_KINDS: tuple[str, ...] = ("week", "month")


def as_utc(value: datetime) -> datetime:
    """Normalise a database timestamp to aware UTC (SQLite reads it naive)."""
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class DossierPeriod:
    """One closed window: ``[start, end)`` in the learner's calendar (UTC)."""

    kind: PeriodKind
    key: str
    start: date
    end: date

    @property
    def start_at(self) -> datetime:
        return datetime(self.start.year, self.start.month, self.start.day, tzinfo=UTC)

    @property
    def end_at(self) -> datetime:
        return datetime(self.end.year, self.end.month, self.end.day, tzinfo=UTC)

    def as_dict(self) -> dict[str, str]:
        return {
            "kind": self.kind,
            "key": self.key,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
        }

    @classmethod
    def from_key(cls, key: str) -> DossierPeriod:
        """Rebuild a period from its stable key (used by the cached read routes)."""
        text = str(key or "").strip()
        if "-W" in text:
            year_text, _, week_text = text.partition("-W")
            try:
                year, week = int(year_text), int(week_text)
                monday = date.fromisocalendar(year, week, 1)
            except (TypeError, ValueError) as error:
                raise DossierEvidenceError(f"invalid ISO week key {key!r}") from error
            return cls(kind="week", key=text, start=monday, end=monday + timedelta(days=7))
        if len(text) == 7 and text[4] == "-":
            try:
                year, month = int(text[:4]), int(text[5:])
                first = date(year, month, 1)
            except (TypeError, ValueError) as error:
                raise DossierEvidenceError(f"invalid month key {key!r}") from error
            following = date(year + (1 if month == 12 else 0), 1 if month == 12 else month + 1, 1)
            return cls(kind="month", key=text, start=first, end=following)
        raise DossierEvidenceError(
            f"invalid dossier period key {key!r}; expected YYYY-Www or YYYY-MM"
        )


def resolve_period(
    kind: PeriodKind = "week",
    *,
    reference: date | None = None,
    now: datetime | None = None,
) -> DossierPeriod:
    """The window that contains ``reference`` (defaults to the current UTC day)."""
    if kind not in PERIOD_KINDS:
        raise DossierEvidenceError(
            f"unknown dossier period {kind!r}; expected one of {list(PERIOD_KINDS)}"
        )
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    day = reference or moment.astimezone(UTC).date()
    if kind == "week":
        monday = day - timedelta(days=day.weekday())
        iso = monday.isocalendar()
        key = f"{iso.year}-W{iso.week:02d}"
        return DossierPeriod(kind="week", key=key, start=monday, end=monday + timedelta(days=7))
    first = date(day.year, day.month, 1)
    following = date(
        day.year + (1 if day.month == 12 else 0), 1 if day.month == 12 else day.month + 1, 1
    )
    return DossierPeriod(
        kind="month", key=f"{first.year}-{first.month:02d}", start=first, end=following
    )


__all__ = ["PERIOD_KINDS", "DossierPeriod", "PeriodKind", "as_utc", "resolve_period"]
