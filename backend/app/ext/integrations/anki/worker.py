"""``card.created`` consumer: mirror a new active card to Anki (ROADMAP §7 T7.3).

``packages/contracts/events.yaml`` declares ``card.created`` with the consumer
``anki_export``; this module is that consumer.  It only mirrors what the learner
already accepted (``status = active``): a ``proposed`` card is not exported
before the report screen of T4.4 decides, so the deck never fills with cards the
learner discarded.

The handler is deliberately resilient: a missing local Anki (or a logical refusal)
must not fail the event pipeline nor lose the card.  It logs the actionable error
and returns, and the card stays in the export queue for the next sync.  Only a
genuine programming error propagates.
"""

from __future__ import annotations

import logging
import uuid

from app.ext.db.session import session_scope
from app.ext.events.bus import Envelope
from app.ext.integrations.anki import service
from app.ext.integrations.anki.config import load_config
from app.ext.integrations.anki.errors import AnkiError
from app.ext.srs import service as srs_service

logger = logging.getLogger(__name__)


async def handle(envelope: Envelope) -> None:
    """Export the card named by one ``card.created`` event, best effort."""
    config = load_config()
    if not config.enabled or not config.export_on_create:
        logger.debug(
            "card.created %s ignored: the Anki bridge is disabled or export_on_create "
            "is off (the card stays pending)",
            envelope.key,
        )
        return
    raw = (envelope.payload or {}).get("card_id") or envelope.key
    try:
        card_id = uuid.UUID(str(raw))
    except (TypeError, ValueError):
        logger.warning("card.created with an invalid card_id %r; nothing to export", raw)
        return
    try:
        async with session_scope() as session:
            card = await srs_service.get_card(session, card_id)
            if card is None:
                logger.warning("card.created for unknown spoken card %s", card_id)
                return
            if card.status != service.EXPORTABLE_STATUS:
                logger.info(
                    "card %s is %s; it waits for the T4.4 decision before being mirrored",
                    card_id,
                    card.status,
                )
                return
            await service.export_card(
                session, service.get_client(config), config, card.user_id, card_id
            )
    except AnkiError as error:
        logger.warning("card %s was not mirrored to Anki: %s", card_id, error)


__all__ = ["handle"]
