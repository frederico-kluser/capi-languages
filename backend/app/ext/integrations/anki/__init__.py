"""Bidirectional bridge with Anki and the asbplayer mining flow (ROADMAP §7 T7.3).

The package is split so every piece can be tested offline:

* :mod:`app.ext.integrations.anki.client` — the AnkiConnect HTTP client;
* :mod:`app.ext.integrations.anki.config` — the bridge configuration;
* :mod:`app.ext.integrations.anki.notes` — the note type and the field/tag map;
* :mod:`app.ext.integrations.anki.asbplayer` — the sentence-mining adapter;
* :mod:`app.ext.integrations.anki.service` — export, import and sync;
* :mod:`app.ext.integrations.anki.worker` — the ``card.created`` consumer.

Nothing here touches a real Anki unless ``EP_ANKI_ENABLED`` is set: every test
intercepts the HTTP calls with ``respx`` and the suite never opens port 8765.
"""

from __future__ import annotations

__all__: list[str] = []
