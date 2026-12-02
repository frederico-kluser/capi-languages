"""Human conversations in the insight loop (ROADMAP §3.2, §4, §7 T7.5).

Public surface of the package:

* :mod:`app.ext.integrations.human.ingest` — the form/transcript/audio entry paths;
* :mod:`app.ext.integrations.human.diarization` — AssemblyAI ``speaker_labels``
  diarisation and the WAV slicing of the learner's segments;
* :mod:`app.ext.integrations.human.manifest` — the consent/provenance sidecar;
* :mod:`app.ext.integrations.human.worker` — the ``human_ingest`` worker group;
* :mod:`app.ext.integrations.human.status` — the progress the upload screen polls.

A human conversation is a ``human_upload`` voice session: its learner turns are
ordinary ``ep.utterances`` rows, so the verbatim, CAPT, audit and synthesizer paths
run unchanged and the produced cards carry ``source='human_session'``.
"""

from __future__ import annotations

from app.ext.integrations.human.diarization import (
    AssemblyAIDiarizer,
    DiarizationResult,
    DiarizedSegment,
    Diarizer,
    parse_diarization,
    select_learner_speaker,
    wav_slice,
)
from app.ext.integrations.human.errors import (
    HumanConfigError,
    HumanConsentError,
    HumanIngestError,
    HumanNotFoundError,
    HumanPayloadError,
    HumanProviderError,
    HumanSessionError,
)
from app.ext.integrations.human.ingest import (
    KIND_HUMAN_UPLOAD,
    AudioIngestResult,
    HumanSessionRecord,
    create_audio_session,
    create_form_session,
    create_transcript_session,
    ingest_audio_conversation,
    load_human_session,
)
from app.ext.integrations.human.manifest import (
    STATUS_FAILED,
    STATUS_INGESTED,
    STATUS_INGESTING,
    STATUS_PENDING,
    HumanManifest,
    HumanManifestStore,
    get_manifest_store,
    set_manifest_store,
)
from app.ext.integrations.human.schemas import (
    HumanProgressOut,
    HumanSessionCreatedOut,
    HumanSessionOut,
    HumanSessionStatus,
)
from app.ext.integrations.human.status import load_status
from app.ext.integrations.human.transcript import (
    FormNotes,
    TranscriptTurn,
    parse_form_notes,
    parse_transcript,
)
from app.ext.integrations.human.worker import (
    GROUP,
    HumanIngestOutcome,
    handle,
    ingest,
)

__all__ = [
    "GROUP",
    "KIND_HUMAN_UPLOAD",
    "STATUS_FAILED",
    "STATUS_INGESTED",
    "STATUS_INGESTING",
    "STATUS_PENDING",
    "AssemblyAIDiarizer",
    "AudioIngestResult",
    "DiarizationResult",
    "DiarizedSegment",
    "Diarizer",
    "FormNotes",
    "HumanConfigError",
    "HumanConsentError",
    "HumanIngestError",
    "HumanIngestOutcome",
    "HumanManifest",
    "HumanManifestStore",
    "HumanNotFoundError",
    "HumanPayloadError",
    "HumanProgressOut",
    "HumanProviderError",
    "HumanSessionCreatedOut",
    "HumanSessionError",
    "HumanSessionOut",
    "HumanSessionRecord",
    "HumanSessionStatus",
    "TranscriptTurn",
    "create_audio_session",
    "create_form_session",
    "create_transcript_session",
    "get_manifest_store",
    "handle",
    "ingest",
    "ingest_audio_conversation",
    "load_human_session",
    "load_status",
    "parse_diarization",
    "parse_form_notes",
    "parse_transcript",
    "select_learner_speaker",
    "set_manifest_store",
    "wav_slice",
]
