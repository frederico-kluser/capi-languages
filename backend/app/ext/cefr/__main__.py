"""Command line entrypoints of the CEFR evolution job (ROADMAP §7 T7.2).

There is no scheduler in the repository yet (§3.4 describes ``weekly.tick`` but
nothing produces it), so the weekly job ships with a documented entrypoint and a
worker handler that consumes ``weekly.tick`` as soon as a scheduler exists:

.. code-block:: text

    # one week for every learner with spoken evidence in it
    python -m app.ext.cefr snapshot --week-start 2026-11-30

    # one learner (backfill, re-run, smoke test)
    python -m app.ext.cefr snapshot --week-start 2026-11-30 --user-id 7

    # historical series as CSV (stdout or file)
    python -m app.ext.cefr export --user-id 7 --out .local/cefr-7.csv

The job is idempotent (``UNIQUE (user_id, week_start)``), so running it twice is
safe.  Without a configured LLM provider the router falls back to the
deterministic ``FakeRouter``; its empty citations are refused by the rubric, so
the CLI reports ``insufficient_evidence`` instead of writing invented bands.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any


def _add_snapshot_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--week-start",
        default="",
        help="ISO date of the Monday of the week (default: the current ISO week)",
    )
    parser.add_argument(
        "--user-id",
        action="append",
        type=int,
        default=None,
        help="learner id (repeatable; default: every learner with evidence in the week)",
    )


def _add_export_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--user-id", type=int, required=True, help="learner id")
    parser.add_argument("--out", default="", help="CSV file (default: stdout)")
    parser.add_argument("--limit", type=int, default=None, help="most recent N weeks")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.ext.cefr", description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    _add_snapshot_parser(subcommands.add_parser("snapshot", help="run the weekly job"))
    _add_export_parser(subcommands.add_parser("export", help="export the historical CSV"))
    return parser


def _run_snapshot(args: argparse.Namespace) -> int:
    from app.ext.cefr.snapshot import parse_week_start, run_weekly_snapshot
    from app.ext.db.session import session_scope

    async def _main() -> int:
        week_start = parse_week_start(args.week_start or None)
        async with session_scope() as session:
            outcomes = await run_weekly_snapshot(
                session, week_start=week_start, user_ids=args.user_id
            )
        for outcome in outcomes:
            print(json.dumps(outcome.as_dict(), ensure_ascii=False))
        return 0

    return asyncio.run(_main())


def _run_export(args: argparse.Namespace) -> int:
    from app.ext.cefr.snapshot import export_user_csv
    from app.ext.db.session import session_scope

    async def _main() -> int:
        async with session_scope() as session:
            text = await export_user_csv(
                session, args.user_id, path=args.out or None, limit=args.limit
            )
        if not args.out:
            sys.stdout.write(text)
        else:
            print(f"wrote {args.out}")
        return 0

    return asyncio.run(_main())


def main(argv: list[str] | None = None) -> int:
    """Parse ``argv`` and run one subcommand (returns the process exit code)."""
    args = _parser().parse_args(argv)
    handlers: dict[str, Any] = {"snapshot": _run_snapshot, "export": _run_export}
    return int(handlers[str(args.command)](args))


if __name__ == "__main__":
    raise SystemExit(main())
