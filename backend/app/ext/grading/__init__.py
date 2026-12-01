"""Grading of spoken answers (ROADMAP §7 T4.3 and T6.2).

* :mod:`app.ext.grading.semantic` — the v1 grader of the oral review queue: prompt
  A.4 through ``llm_router.structured`` plus the ``fallback_without_capt`` table of
  ``content/rubrics/review_rubric.yaml`` (no CAPT yet).
* ``app.ext.grading.rubric`` — the full CAPT → FSRS rubric, added by T6.2.

The package only grades; it never writes ``ep.spoken_review_logs``. The single
writer of a review is :func:`app.ext.srs.queue.review`, called by the API layer
(``backend/app/ext/api/reviews.py``), so the append-only log keeps one owner.
"""

from __future__ import annotations

__all__: list[str] = []
