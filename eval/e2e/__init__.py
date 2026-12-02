"""Closed-loop end-to-end suite (ROADMAP §7 T9.1, §4, §R4.6).

``eval/e2e`` proves the two loops of the product with the **real application
modules** and offline providers:

* ``closed_loop`` — the nine steps of §4 (conversation error → verbatim → CAPT →
  cited insight → card with audio → oral review with the objective rating →
  reinjection → spontaneous use → FSRS) plus the anchor assertions: the same
  ``utterance_id`` travels through evidence, insight, card and review, and the
  spontaneous-use path moves the scheduler while an unused target stays due.
* ``word_game_loop`` — §4.5/T4.6: register a word → enrichment and validated
  distractor pools → play listen→translate → the ``words`` FSRS preset reschedules
  → the ranking updates.

The suite never touches the network: the transcriber is
:class:`app.ext.verbatim.fakes.FakeTranscriber`, CAPT is a scripted Azure client,
the LLM is :class:`llm_router.FakeRouter`, the TTS is
:func:`app.ext.tts.memory_service` and the event bus is the in-memory transport.
The golden-set audio of ``eval/golden`` is optional: ``--live`` runs the same
scenario through the real providers, needs the provider keys **and** the recorded
WAVs, refuses cleanly when either is missing, and respects ``--budget``.

Run it with ``python eval/e2e/run_closed_loop.py`` (offline by default).
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
for _path in (_ROOT, _ROOT / "backend", _ROOT / "packages" / "llm_router"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

__all__ = ["closed_loop", "fixtures", "word_game_loop"]
