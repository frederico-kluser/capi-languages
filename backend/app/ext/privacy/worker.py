"""``daily.tick`` consumer: the daily audio-retention sweep (ROADMAP §7 T9.2).

The scheduler that publishes ``daily.tick`` is not part of this checkout (the
same gap T7.1/T7.4 report), so the job ships in three shapes that share
:func:`app.ext.privacy.retention.run_retention`:

* this worker handler, registered in the §6.3 seam
  ``app.ext.workers.__main__.GROUPS`` as ``audio_retention``;
* the CLI ``python -m app.ext.privacy purge`` (cron/unit example:
  ``infra/backup``);
* the callable imported directly by tests and by an external scheduler.

The kill switch (``EP_AUDIO_RETENTION_ENABLED=false``) makes the event a no-op
instead of an error: a disabled sweep must never delete anything, and the
backup schedule keeps running next to it.
"""

from __future__ import annotations

import logging

from app.ext.events.bus import Envelope
from app.ext.privacy.retention import RetentionPolicy, run_retention

logger = logging.getLogger(__name__)

#: Worker group of ``workers.__main__.GROUPS`` (append-only seam, §6.3).
GROUP = "audio_retention"


async def handle(envelope: Envelope) -> None:
    """Run one dated sweep (the event payload is informational)."""
    policy = RetentionPolicy.load()
    if not policy.enabled:
        logger.debug(
            "daily.tick %s ignored: the audio-retention flag is off", envelope.key
        )
        return
    result = await run_retention(policy=policy)
    logger.info(
        "audio retention %s (window %d d): %d object(s) deleted, %d uri(s) cleared",
        result.cutoff.isoformat(),
        result.retention_days,
        result.deleted_objects,
        result.nulled_audio_uris,
    )


__all__ = ["GROUP", "handle"]
