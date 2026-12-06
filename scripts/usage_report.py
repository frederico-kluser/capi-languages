#!/usr/bin/env python3
"""CLI report of usage, cost, cap and latency (ROADMAP T2.3, §3.2).

Prints the same numbers as ``GET /api/ext/usage`` for the database the process is
pointed at (``EP_DATABASE_URL``/``DATABASE_URL``; local SQLite by default)::

    python scripts/usage_report.py                 # last 30 days, human-readable
    python scripts/usage_report.py --days 90
    python scripts/usage_report.py --days 30 --json
    python scripts/usage_report.py --user 7 --fx 5.57

The report is metrics only — no audio, no transcript — and the cap comes from
``config/flags.yaml`` with the ``EP_MONTHLY_CAP_USD`` override, exactly like the
API (ROADMAP §2.5, §3.6).

A PostgreSQL deployment gets its schema from Alembic; a local SQLite file is
created from the ORM metadata on demand, so the command works on a fresh
checkout (§R6).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy.exc import SQLAlchemyError

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

if TYPE_CHECKING:  # pragma: no cover - annotations only
    from app.ext.telemetry.report import UsageReport

LOGGER = logging.getLogger("usage_report")


def build_parser() -> argparse.ArgumentParser:
    """Command line of the usage report."""
    parser = argparse.ArgumentParser(
        prog="usage_report.py",
        description="Usage, cost, monthly cap and BRL per speaking hour (ROADMAP T2.3).",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=30,
        help="window in UTC calendar days, counting today (default: 30)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the report as JSON, the same payload as GET /api/ext/usage",
    )
    parser.add_argument(
        "--user",
        type=int,
        default=None,
        help="restrict the report to one learner id (users.id, ADR-014)",
    )
    parser.add_argument(
        "--fx",
        type=float,
        default=None,
        help="BRL per USD override (default: EP_FX_BRL_PER_USD or providers.yaml)",
    )
    parser.add_argument(
        "--db-url",
        default=None,
        help="SQLAlchemy URL override (default: EP_DATABASE_URL/DATABASE_URL)",
    )
    return parser


def _usd(value: float) -> str:
    return f"US$ {value:,.4f}"


def _brl(value: float) -> str:
    return f"R$ {value:,.2f}"


def _speaking_line(report: UsageReport) -> str:
    speaking = report.speaking
    if report.cost_brl_per_hour is None:
        price = "no active speaking time in the window"
    else:
        price = f"{_brl(report.cost_brl_per_hour)} per active speaking hour"
    return (
        f"Speaking: {speaking.active_hours:.2f} h active · {price} "
        f"(fx {report.fx_brl_per_usd:.4f} BRL/USD)"
    )


def render_text(report: UsageReport) -> str:
    """Human-readable rendering of the usage report."""
    window = report.window
    totals = report.totals
    cap = report.cap
    lines = [
        (
            f"Capi Languages usage report — {window.from_utc.isoformat()} → "
            f"{window.to_utc.isoformat()} ({window.days} days)"
        ),
        (
            f"Total: {_usd(totals.cost_usd)} ({_brl(report.cost_brl_total)}) "
            f"over {totals.records} usage records"
        ),
        (
            f"Cap: {_usd(cap.cap_usd)}/month · spent {_usd(cap.spent_usd)} "
            f"({cap.ratio * 100:.1f}%) · state {cap.state} · "
            f"{_usd(cap.remaining_usd)} left"
        ),
        _speaking_line(report),
    ]

    lines.append("By provider:")
    if report.by_provider:
        for bucket in report.by_provider:
            units = ", ".join(
                f"{unit} {quantity:,.2f}" for unit, quantity in bucket.units.items()
            )
            lines.append(
                f"  {bucket.provider:<16} {bucket.model:<34} {_usd(bucket.cost_usd):>16} "
                f"{bucket.records:>5} records  {units}"
            )
    else:
        lines.append("  (no usage recorded)")

    lines.append("By day:")
    active_days = [day for day in report.by_day if day.records]
    for day in active_days:
        lines.append(
            f"  {day.day.isoformat()}  {_usd(day.cost_usd):>16}  {day.records:>5} records"
        )
    if not active_days:
        lines.append("  (no usage recorded)")

    lines.append("By profile:")
    for bucket in report.by_profile:
        lines.append(
            f"  {bucket.profile or '(unknown)':<18} {_usd(bucket.cost_usd):>16} "
            f"{bucket.records:>5} records"
        )
    if not report.by_profile:
        lines.append("  (no usage recorded)")

    lines.append("Latency by voice mode (p50/p95 ms):")
    has_spans = any(report.latency.values())
    for mode, per_kind in sorted(report.latency.items()):
        parts = [
            f"{kind} {summary.p50_ms:.0f}/{summary.p95_ms:.0f} (n={summary.count})"
            for kind, summary in sorted(per_kind.items())
        ]
        lines.append(f"  mode {mode}: " + (" · ".join(parts) if parts else "no samples"))
    if not has_spans:
        lines.append("  (no spans in this process; mode A/B spans are per worker)")
    return "\n".join(lines)


async def run(args: argparse.Namespace) -> int:
    """Build and print the report for the configured database."""
    from app.ext.db.session import (
        dispose_engine,
        ensure_schema,
        get_engine,
        session_scope,
    )
    from app.ext.telemetry.report import build_usage_report, report_as_json

    engine = get_engine()
    try:
        if engine.dialect.name == "sqlite":
            # Local fallback only: PostgreSQL deployments are migrated by Alembic.
            await ensure_schema(engine)
        async with session_scope() as session:
            report = await build_usage_report(
                days=args.days,
                user_id=args.user,
                session=session,
                fx_brl_per_usd=args.fx,
            )
    except SQLAlchemyError as error:
        LOGGER.error(
            "database error: %s — check EP_DATABASE_URL or run the ep_* migrations", error
        )
        return 1
    finally:
        await dispose_engine()

    print(report_as_json(report) if args.json else render_text(report))
    return 0


def main(argv: list[str] | None = None) -> int:
    """Entry point: parse arguments, point the process at the database, run."""
    args = build_parser().parse_args(argv)
    if args.db_url:
        os.environ["EP_DATABASE_URL"] = args.db_url
    logging.basicConfig(
        level=os.environ.get("EP_LOG_LEVEL", "WARNING").upper(),
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:  # pragma: no cover - interactive only
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
