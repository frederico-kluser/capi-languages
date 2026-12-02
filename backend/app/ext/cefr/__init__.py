"""CEFR evolution: weekly snapshots, PB→EN interference index and mastery gates.

ROADMAP §7 T7.2.  The package is deliberately import-light: the upstream
curriculum seams (``app/services/progress_service.py`` and
``app/routers/assessment.py``) import :mod:`app.ext.cefr.gates` lazily, so this
module must not pull the database, the event bus or the LLM router into an
upstream request just to read a flag.

* :mod:`app.ext.cefr.index` — the documented PB→EN interference index (pure);
* :mod:`app.ext.cefr.gates` — the N-consistent-demonstrations mastery gates and
  their two additive upstream seams;
* :mod:`app.ext.cefr.snapshot` — the weekly ``cefr_snapshot`` job, the examiner
  rubric and the historical CSV export;
* ``python -m app.ext.cefr {snapshot,export}`` — the documented entrypoints.
"""

from __future__ import annotations

__all__: list[str] = []
