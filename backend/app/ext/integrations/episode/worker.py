"""``daily.tick`` consumer: the morning episode of every active learner (T7.4).

``packages/contracts/events.yaml`` declares ``daily.tick`` (``05:00
America/Sao_Paulo``) with the consumers ``planner`` and ``episode``; this module
is the ``episode`` consumer, registered in ``workers.__main__.GROUPS`` as
``episode``.  The entrypoint is::

    python -m app.ext.workers --groups episode

The scheduler that *publishes* ``daily.tick`` is not part of this checkout (the
same gap T7.1/T6.3 report); the cron wiring is proposed in
``.work/roadmap/T7.4.md``.  :func:`generate_for_day` is the callable a scheduler
can invoke directly while that wiring does not exist.

One learner failing must not stop the others and must not lose the event: a
typed :class:`EpisodeError` is logged and the loop continues, while an unexpected
exception is logged with its traceback and also contained — a morning job that
crashes on one learner would leave every later learner without an episode.
"""

from __future__ import annotations

import logging
from datetime import date

from app.ext.core.clock import utcnow
from app.ext.db.session import session_scope
from app.ext.events.bus import Envelope
from app.ext.integrations.episode.calendar import local_today, parse_day
from app.ext.integrations.episode.config import EpisodeConfig, load_config
from app.ext.integrations.episode.errors import EpisodeError
from app.ext.integrations.episode.selection import candidate_users
from app.ext.integrations.episode.service import generate_episode, get_runtime

logger = logging.getLogger(__name__)


async def handle(envelope: Envelope) -> None:
    """Generate the episode of the day named by one ``daily.tick`` event."""
    runtime = get_runtime()
    config = runtime.config or load_config()
    if not config.enabled:
        logger.debug("daily.tick %s ignored: the episode flag is off", envelope.key)
        return
    day = _day_from_envelope(envelope, config)
    await generate_for_day(day, config=config)


async def generate_for_day(
    day: date | None = None,
    *,
    config: EpisodeConfig | None = None,
    user_ids: list[int] | None = None,
) -> dict[str, int]:
    """Generate the episode of every candidate learner for ``day``.

    Returns a small counter map (``{"ready": n, "skipped": n, "failed": n}``) so a
    scheduler or the CLI can log/tests can assert the outcome.  Users are read
    from the extension-owned tables (:func:`candidate_users`); an explicit
    ``user_ids`` list bypasses the query (tests, manual backfill).
    """
    runtime = get_runtime()
    resolved = config or runtime.config or load_config()
    target_day = day if day is not None else local_today(
        utcnow(), offset_hours=resolved.utc_offset_h
    )
    if user_ids is not None:
        users = [int(user_id) for user_id in user_ids]
    else:
        async with session_scope() as session:
            users = await candidate_users(
                session, target_day, utc_offset_h=resolved.utc_offset_h
            )
    counters = {"ready": 0, "skipped": 0, "failed": 0}
    for user_id in users:
        try:
            async with session_scope() as session:
                result = await generate_episode(
                    session,
                    user_id,
                    day=target_day,
                    config=resolved,
                    router=runtime.router,
                    tts=runtime.tts,
                    notes_store=runtime.notes_store,
                    chunk_loader=runtime.chunk_loader,
                )
        except EpisodeError as error:
            counters["failed"] += 1
            logger.warning(
                "episode of user %s on %s was not generated: %s", user_id, target_day, error
            )
            continue
        except Exception:  # noqa: BLE001 - one learner must not stop the others
            counters["failed"] += 1
            logger.exception("unexpected failure generating the episode of user %s", user_id)
            continue
        if result.ready:
            counters["ready"] += 1
            logger.info(
                "episode of user %s on %s is ready (%s, US$ %.4f, %d cache hits)",
                user_id,
                target_day,
                result.manifest.get("source") if result.manifest else "?",
                result.cost_usd,
                result.cache_hits,
            )
        else:
            counters["skipped"] += 1
            logger.info(
                "episode of user %s on %s was skipped: %s", user_id, target_day, result.reason
            )
    return counters


def _day_from_envelope(envelope: Envelope, config: EpisodeConfig) -> date:
    """The day of the event (``payload.date`` or its key), local today as fallback."""
    raw = (envelope.payload or {}).get("date") or envelope.key
    try:
        return parse_day(raw)
    except ValueError:
        logger.warning("daily.tick with an invalid day %r; using the local today", raw)
        return local_today(utcnow(), offset_hours=config.utc_offset_h)


__all__ = ["generate_for_day", "handle"]
