"""Verbatim track: literal transcript, words and fluency metrics (ROADMAP T4.2).

Track 2 of the architecture (§3.4 step 5, §6.7) is an *audit* of what the learner
actually said, so it is deliberately independent of the dialogue:

* :mod:`app.ext.verbatim.metrics` — pure fluency metrics over word timestamps
  (``wpm``, ``articulation_rate``, ``mean_length_run``, fillers, fillers/100
  words, pauses > 1 s).  No I/O, no clock: the eval imports this same module.
* :mod:`app.ext.verbatim.assemblyai` — the AssemblyAI v2 client
  (``disfluencies: true``, ``format_text: false``, word timestamps) plus the
  provider protocol.  The model id and both parameters come from
  ``config/providers.yaml`` (profile ``stt_verbatim``).
* :mod:`app.ext.verbatim.storage` — the object store of the turn WAV
  (``utterances/{user}/{session}/{utterance}.wav``, §3.9) and the ADR-006 format
  check; it reuses the T3.4 store instead of opening a second S3 client.
* :mod:`app.ext.verbatim.uploads` — ``POST /internal/utterances``: one row in
  ``ep.utterances`` and one ``utterance.recorded`` (§3.4 steps 3–4), idempotent on
  ``(session, turn_index, speaker)``.
* :mod:`app.ext.verbatim.worker` — the ``verbatim`` consumer group: transcribe,
  write ``transcript_verbatim`` + ``words_json`` + metrics, publish
  ``utterance.verbatim_ready``.  Idempotent and never retried for a turn that has
  no audio.
* :mod:`app.ext.verbatim.fakes` — the offline provider the suite injects; the
  tests never call AssemblyAI.
"""

from __future__ import annotations

from app.ext.verbatim.assemblyai import (
    ASSEMBLYAI_BASE_URL,
    VERBATIM_PROFILE,
    AssemblyAIClient,
    TranscriptResult,
    VerbatimTranscriber,
    parse_transcript,
    profile_config,
)
from app.ext.verbatim.errors import (
    VerbatimAudioError,
    VerbatimAuthError,
    VerbatimConfigurationError,
    VerbatimError,
    VerbatimNotFoundError,
    VerbatimProviderError,
    VerbatimRateLimitError,
    VerbatimStorageError,
    VerbatimTimeoutError,
)
from app.ext.verbatim.fakes import FakeTranscriber, transcript_from_text
from app.ext.verbatim.metrics import (
    FILLER_LEXICON,
    LONG_PAUSE_MS,
    RUN_BREAK_MS,
    FillerHit,
    FluencyMetrics,
    MetricsError,
    Word,
    compute_metrics,
    filler_counts,
    filler_f1,
    filler_hits,
    is_non_speech,
    normalise_token,
    tokenize,
    words_payload,
)
from app.ext.verbatim.storage import (
    MAX_WAV_BYTES,
    StoredUtterance,
    UtteranceAudioStore,
    build_audio_store,
    get_audio_store,
    object_key,
    set_audio_store,
    validate_wav,
)
from app.ext.verbatim.uploads import (
    RECORDED_EVENT,
    SPEAKERS,
    UtteranceRecord,
    UtteranceUpload,
    find_utterance,
    publish_utterance_recorded,
    record_utterance,
)
from app.ext.verbatim.worker import (
    EVENTS,
    GROUP,
    READY_EVENT,
    UtteranceSnapshot,
    VerbatimOutcome,
    already_transcribed,
    build_transcriber,
    handle,
    load_snapshot,
    persist_verbatim,
    publish_verbatim_ready,
    transcribe_snapshot,
)

__all__ = [
    "ASSEMBLYAI_BASE_URL",
    "EVENTS",
    "FILLER_LEXICON",
    "GROUP",
    "LONG_PAUSE_MS",
    "MAX_WAV_BYTES",
    "READY_EVENT",
    "RECORDED_EVENT",
    "RUN_BREAK_MS",
    "SPEAKERS",
    "VERBATIM_PROFILE",
    "AssemblyAIClient",
    "FakeTranscriber",
    "FillerHit",
    "FluencyMetrics",
    "MetricsError",
    "StoredUtterance",
    "TranscriptResult",
    "UtteranceAudioStore",
    "UtteranceRecord",
    "UtteranceSnapshot",
    "UtteranceUpload",
    "VerbatimAudioError",
    "VerbatimAuthError",
    "VerbatimConfigurationError",
    "VerbatimError",
    "VerbatimNotFoundError",
    "VerbatimOutcome",
    "VerbatimProviderError",
    "VerbatimRateLimitError",
    "VerbatimStorageError",
    "VerbatimTimeoutError",
    "VerbatimTranscriber",
    "Word",
    "already_transcribed",
    "build_audio_store",
    "build_transcriber",
    "compute_metrics",
    "filler_counts",
    "filler_f1",
    "filler_hits",
    "find_utterance",
    "get_audio_store",
    "handle",
    "is_non_speech",
    "load_snapshot",
    "normalise_token",
    "object_key",
    "parse_transcript",
    "persist_verbatim",
    "profile_config",
    "publish_utterance_recorded",
    "publish_verbatim_ready",
    "record_utterance",
    "set_audio_store",
    "tokenize",
    "transcribe_snapshot",
    "transcript_from_text",
    "validate_wav",
    "words_payload",
]
