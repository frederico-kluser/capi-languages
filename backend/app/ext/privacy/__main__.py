"""CLI of the audio privacy job (ROADMAP §7 T9.2).

The canonical producer of ``daily.tick`` is the ``scheduler`` service (§3.3/§3.4:
``python -m app.ext.scheduler run``); the daily sweep also ships with a documented
manual entrypoint:

.. code-block:: text

    # the policy the backend would apply right now (no change)
    python -m app.ext.privacy status

    # what a sweep would delete today (no change)
    python -m app.ext.privacy plan

    # run the sweep now (the same callable as the audio_retention worker group)
    python -m app.ext.privacy purge

    # operator tool: erase every raw recording of one learner
    python -m app.ext.privacy erase-user --user-id 7

Every subcommand prints one JSON object per line, so cron can log it and a
human can read it.  ``purge`` is idempotent; running it twice reports zeros the
second time instead of deleting anything twice.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

from app.ext.core.clock import utcnow


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.ext.privacy", description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("status", help="print the resolved retention policy")
    subcommands.add_parser("plan", help="print what a sweep would delete today")
    subcommands.add_parser("purge", help="run the retention sweep now")
    erase = subcommands.add_parser("erase-user", help="erase one learner's raw audio")
    erase.add_argument("--user-id", type=int, required=True, help="learner id (users.id)")
    return parser


def _print(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")


def _run_status() -> int:
    from app.ext.privacy.retention import RetentionPolicy

    policy = RetentionPolicy.load()
    _print({"now": utcnow().isoformat(), "cutoff": policy.cutoff().isoformat(), **policy.as_dict()})
    return 0


def _run_plan() -> int:
    from app.ext.db.session import session_scope
    from app.ext.privacy.retention import build_retention_plan
    from app.ext.verbatim.storage import get_audio_store

    async def _main() -> int:
        async with session_scope() as session:
            plan = await build_retention_plan(session, get_audio_store().store)
        _print(plan.as_dict())
        return 0

    return asyncio.run(_main())


def _run_purge() -> int:
    from app.ext.privacy.retention import run_retention

    async def _main() -> int:
        result = await run_retention()
        _print(result.as_dict())
        return 0

    return asyncio.run(_main())


def _run_erase_user(user_id: int) -> int:
    from app.ext.db.session import session_scope
    from app.ext.privacy.retention import erase_user_audio
    from app.ext.verbatim.storage import get_audio_store

    async def _main() -> int:
        async with session_scope() as session:
            result = await erase_user_audio(session, get_audio_store().store, user_id)
        _print(result.as_dict())
        return 0

    return asyncio.run(_main())


def main(argv: list[str] | None = None) -> int:
    """Parse ``argv`` and run one subcommand (returns the process exit code)."""
    args = _parser().parse_args(argv)
    command = str(args.command)
    if command == "status":
        return _run_status()
    if command == "plan":
        return _run_plan()
    if command == "purge":
        return _run_purge()
    if command == "erase-user":
        return _run_erase_user(int(args.user_id))
    raise SystemExit(f"unknown command {command!r}")


if __name__ == "__main__":
    raise SystemExit(main())
