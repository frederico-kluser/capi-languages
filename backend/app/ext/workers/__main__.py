"""``python -m app.ext.workers --groups ...`` — long-running event consumers.

The registry maps an event-consumer group to its handler.  Every worker task
appends one entry; the entrypoint itself never changes (ROADMAP §6.3 seam).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import Callable
from typing import Any

from app.ext.events.bus import EventBus, get_bus

logger = logging.getLogger("app.ext.workers")

#: group -> (events consumed, handler import path)
GROUPS: dict[str, tuple[tuple[str, ...], str]] = {
    # T4.2 — literal transcript + fluency metrics, off the dialogue path.
    "verbatim": (("utterance.recorded",), "app.ext.verbatim.worker:handle"),
    # T5.1 — Azure pronunciation assessment of every verbatim turn (§3.4 step 6).
    "capt": (("utterance.verbatim_ready",), "app.ext.capt.worker:handle"),
    "insights": (("session.ended",), "app.ext.insights.worker:handle"),
    # T6.3 — multimodal synthesizer, once the audit track closed the session.
    "insights_v2": (("session.audit_complete",), "app.ext.insights.worker:handle_v2"),
    # §3.4 step 8 — close the audit window; the only producer of the v2 trigger.
    "audit_tracker": (("session.ended",), "app.ext.audit.tracker:handle"),
    # T3.6 — vocabulary bank: enrich on creation, then build the distractor pools.
    "word_enrichment": (("word.created",), "app.ext.words.enrichment:handle_word_created"),
    "word_distractors": (("word.enriched",), "app.ext.words.distractors:handle_word_enriched"),
    # T4.6 — HVPT audio of every word, from the same event as the pools.
    "words_audio": (("word.enriched",), "app.ext.words.audio:handle_word_enriched"),
    # T7.3 — mirror a new active spoken card to Anki (best effort; §3.7 events).
    "anki_export": (("card.created",), "app.ext.integrations.anki.worker:handle"),
    # T7.2 — weekly CEFR snapshots from the canonical weekly.tick (§3.7).
    "cefr_snapshot": (("weekly.tick",), "app.ext.cefr.snapshot:handle"),
    # T8.2 — monthly multimodal CEFR audit (Appendix A.6) on the 1st of the month.
    "cefr_audit": (("cefr.audit",), "app.ext.cefr.audit:handle"),
    # T7.4 — the morning episode: daily.tick → script + two-voice MP3 (§3.4).
    "episode": (("daily.tick",), "app.ext.integrations.episode.worker:handle"),
    # T7.5 — diarise an uploaded human conversation on the session.ended trigger.
    "human_ingest": (("session.ended",), "app.ext.integrations.human.worker:handle"),
    # T8.1 — weekly personal FSRS-6 optimization (the ``fsrs_optimizer`` consumer
    # of ``weekly.tick`` in ``packages/contracts/events.yaml``, §3.7).
    "fsrs_optimizer": (("weekly.tick",), "app.ext.srs.optimizer:handle"),
    # T9.2 — daily raw-audio retention sweep (callable + CLI in the same module);
    # proposed ``audio_retention`` consumer of ``daily.tick`` (§3.7, T9.2 note).
    "audio_retention": (("daily.tick",), "app.ext.privacy.worker:handle"),
}


def _resolve(path: str) -> Callable[..., Any]:
    module_name, _, attribute = path.partition(":")
    module = __import__(module_name, fromlist=[attribute])
    return getattr(module, attribute)


async def run_groups(groups: list[str], bus: EventBus, stop: asyncio.Event) -> None:
    tasks = []
    for group in groups:
        if group not in GROUPS:
            raise SystemExit(f"unknown worker group {group!r}; known: {sorted(GROUPS)}")
        events, handler_path = GROUPS[group]
        handler = _resolve(handler_path)
        tasks.append(asyncio.create_task(bus.run(events, group, handler, stop=stop)))
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--groups", default="", help="comma-separated worker groups")
    args = parser.parse_args(argv)
    groups = [group.strip() for group in args.groups.split(",") if group.strip()]
    if not groups:
        parser.error("--groups is required (e.g. --groups verbatim,capt)")
    logging.basicConfig(level=logging.INFO)
    bus = get_bus()
    stop = asyncio.Event()
    try:
        asyncio.run(run_groups(groups, bus, stop))
    except KeyboardInterrupt:
        logger.info("workers stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
