"""Vocabulary bank, enrichment and distractor pools (ROADMAP §4.5, §7 T3.6).

The package is deliberately plain: import the module you need.

* :mod:`app.ext.words.lexicon` — local CMUdict subset and word-frequency bands;
* :mod:`app.ext.words.bank` — CRUD over ``ep.words``, normalisation and the
  status machine;
* :mod:`app.ext.words.enrichment` — the ``word.created`` worker (prompt A.8);
* :mod:`app.ext.words.distractors` — the ``word.enriched`` worker and the pure
  "exactly one correct answer" validator (prompt A.9).
"""

__all__ = ["bank", "distractors", "enrichment", "lexicon"]
