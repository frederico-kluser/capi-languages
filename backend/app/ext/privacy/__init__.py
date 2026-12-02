"""Audio privacy of the learner (ROADMAP §7 T9.2): retention and erase-my-audios.

* :mod:`.retention` — the policy, the daily sweep and the per-learner erase;
* :mod:`.worker` — the ``daily.tick`` consumer (worker group ``audio_retention``);
* :mod:`.errors` — the typed failures the HTTP layer maps onto its contract.

The public surface is ``backend/app/ext/api/privacy.py``:
``GET /api/ext/privacy/audio`` (policy + how much raw audio is stored) and
``DELETE /api/ext/privacy/audio`` (erase the learner's raw audio on demand).
"""

from __future__ import annotations

from app.ext.privacy.retention import (
    DEFAULT_RETENTION_DAYS,
    PRESERVED_FAMILIES,
    RAW_PREFIXES,
    RetentionPlan,
    RetentionPolicy,
    RetentionResult,
    UserAudioSummary,
    UserEraseResult,
    apply_retention_plan,
    build_retention_plan,
    erase_user_audio,
    run_retention,
    summarize_user_audio,
)

__all__ = [
    "DEFAULT_RETENTION_DAYS",
    "PRESERVED_FAMILIES",
    "RAW_PREFIXES",
    "RetentionPlan",
    "RetentionPolicy",
    "RetentionResult",
    "UserAudioSummary",
    "UserEraseResult",
    "apply_retention_plan",
    "build_retention_plan",
    "erase_user_audio",
    "run_retention",
    "summarize_user_audio",
]
