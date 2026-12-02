"""Daily audio episode (ROADMAP §7 T7.4, §3.4 "Diário e semanal").

The morning job that weaves the learner's due cards, "notas do dia" and one
pragmatic chunk into a ~5-minute two-voice episode, with marked pauses for
shadowing, published on "Hoje" and downloadable as MP3.

* :mod:`.config` — ``config/flags.yaml['episode']`` + ``EP_EPISODE_*``;
* :mod:`.calendar` — the learner-local day of the 05:00 job (``America/Sao_Paulo``);
* :mod:`.notes` — the additive "notas do dia" field (object store until §R3 owns a table);
* :mod:`.selection` — due cards + notes + pragmatic chunk, read-only;
* :mod:`.script` — the structured LLM script and its grounding validator, plus the
  deterministic fallback built only from input facts;
* :mod:`.audio` — two-voice synthesis through T3.4, content-addressed cache, MP3
  assembly with silent frames for the repetition pauses;
* :mod:`.service` — idempotent per learner/day orchestration, cost limit and the
  signed payload of "Hoje";
* :mod:`.worker` — the ``daily.tick`` consumer (worker group ``episode``).
"""

from __future__ import annotations

from app.ext.integrations.episode.audio import (
    AudioBundle,
    episode_audio_key,
    episode_manifest_key,
    load_manifest,
    synthesize_episode,
)
from app.ext.integrations.episode.config import EpisodeConfig, load_config
from app.ext.integrations.episode.contracts import (
    SCRIPT_SCHEMA,
    EpisodeScript,
    ScriptContext,
    ScriptSegment,
)
from app.ext.integrations.episode.errors import (
    EpisodeAudioError,
    EpisodeConfigError,
    EpisodeDisabledError,
    EpisodeError,
    EpisodeNotFoundError,
    EpisodeScriptError,
    EpisodeStorageError,
    InvalidNotesError,
)
from app.ext.integrations.episode.notes import DayNotes, MemoryNotesStore, NotesStore
from app.ext.integrations.episode.service import (
    DOWNLOAD_PATH,
    EpisodeResult,
    build_payload,
    generate_episode,
    load_day_notes,
    load_episode,
    save_day_notes,
)

__all__ = [
    "DOWNLOAD_PATH",
    "SCRIPT_SCHEMA",
    "AudioBundle",
    "DayNotes",
    "EpisodeAudioError",
    "EpisodeConfig",
    "EpisodeConfigError",
    "EpisodeDisabledError",
    "EpisodeError",
    "EpisodeNotFoundError",
    "EpisodeResult",
    "EpisodeScript",
    "EpisodeScriptError",
    "EpisodeStorageError",
    "InvalidNotesError",
    "MemoryNotesStore",
    "NotesStore",
    "ScriptContext",
    "ScriptSegment",
    "build_payload",
    "episode_audio_key",
    "episode_manifest_key",
    "generate_episode",
    "load_config",
    "load_day_notes",
    "load_episode",
    "load_manifest",
    "save_day_notes",
    "synthesize_episode",
]
