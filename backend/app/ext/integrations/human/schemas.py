"""Typed wire shapes of ``/api/ext/human-sessions`` (ROADMAP §3.7, §7 T7.5)."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

#: Lifecycle of a human session as the upload screen polls it.
HumanSessionStatus = Literal[
    "queued",
    "processing",
    "transcribing",
    "analyzing",
    "ready",
    "failed",
]

#: How the conversation entered the loop.
HumanSessionMode = Literal["form", "transcript", "audio"]


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HumanProgressOut(_Base):
    """How much of the pipeline already ran (the upload form's progress bar)."""

    learner_turns: int = Field(default=0, ge=0)
    transcribed_turns: int = Field(default=0, ge=0)
    measured_turns: int = Field(default=0, ge=0)
    other_turns: int = Field(default=0, ge=0)
    insights_ready: bool = False


class HumanSessionOut(_Base):
    """One human session and its ingestion state."""

    session_id: uuid.UUID
    mode: HumanSessionMode
    status: HumanSessionStatus
    progress: HumanProgressOut = Field(default_factory=HumanProgressOut)
    #: Human-readable PT reason when the ingestion failed (``None`` while running).
    error: str | None = None
    source: str | None = None
    learner_speaker: str | None = None
    consent: bool = True
    created_at: str | None = None
    audit_status: str | None = None


class HumanSessionCreatedOut(HumanSessionOut):
    """Answer of ``POST /human-sessions`` (the row is committed and announced)."""

    #: Where the screen polls the progress.
    status_url: str


__all__ = [
    "HumanProgressOut",
    "HumanSessionCreatedOut",
    "HumanSessionMode",
    "HumanSessionOut",
    "HumanSessionStatus",
]
