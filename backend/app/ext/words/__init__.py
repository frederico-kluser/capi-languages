"""Vocabulary bank, enrichment, distractors and the listening game (ROADMAP §4.5).

The package is deliberately plain: import the module you need.

T3.6 — the bank:
* :mod:`app.ext.words.lexicon` — local CMUdict subset and word-frequency bands;
* :mod:`app.ext.words.bank` — CRUD over ``ep.words``, normalisation and the
  status machine;
* :mod:`app.ext.words.enrichment` — the ``word.created`` worker (prompt A.8);
* :mod:`app.ext.words.distractors` — the ``word.enriched`` worker and the pure
  "exactly one correct answer" validator (prompt A.9).

T4.6 — the game:
* :mod:`app.ext.words.selection` — the queue (errors → due → new → free) and the
  canonical reader of ``flags.yaml['word_game']``;
* :mod:`app.ext.words.audio` — HVPT clips in ``ep.words.audio_json`` and the voice
  drawn per appearance;
* :mod:`app.ext.words.game` — round assembly, answer checking and
  ``ep.word_game_answers``;
* :mod:`app.ext.words.rating` — ``word_game_rubric.yaml`` → FSRS preset ``words``
  → ``ep.word_review_logs``;
* :mod:`app.ext.words.ranking` — the Ranking screen (tiers, accuracy, records).
"""

__all__ = [
    "audio",
    "bank",
    "distractors",
    "enrichment",
    "game",
    "lexicon",
    "ranking",
    "rating",
    "selection",
]
