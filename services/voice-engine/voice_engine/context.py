"""Session context: static prefix + dynamic tail (ROADMAP T3.3, Appendix A.2).

The worker never composes prompts: the backend sends ``prefix`` (byte-for-byte
``content/prompts/tutor_core.txt``) and ``tail`` (the rendered
``content/prompts/tutor_tail.txt``).  This module holds that answer and enforces
the two rules the pipeline depends on:

* **the prefix is immutable** — its SHA-256 must match the one the backend
  computed and must not change between turns; a change would invalidate the
  provider's prompt cache (T2.1) and, worse, silently alter the tutor's policy
  mid-session;
* **the tail is always the last message** — it carries ``[SESSION_CONTEXT]``,
  ``[HIDDEN_TARGETS]`` and ``[ACOUSTIC_EVIDENCE]`` (Appendix A.2), rendered by
  the backend with the canonical engine of ``app.ext.tutor.prompting``.  The
  layout mirrors that engine exactly: ``[system(prefix)] + history + [user(tail)]``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from voice_engine.errors import ContextIntegrityError

Role = Literal["system", "user", "assistant"]


@dataclass(frozen=True)
class Message:
    """One chat message, in the shape ``llm_router.Message`` expects."""

    role: Role
    content: str

    def as_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


@dataclass(frozen=True)
class ProviderRef:
    """A resolved provider profile (ids come from ``config/providers.yaml``)."""

    profile: str = ""
    provider: str = ""
    model: str = ""

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any] | None) -> ProviderRef:
        if not payload:
            return cls()
        return cls(
            profile=str(payload.get("profile", "")),
            provider=str(payload.get("provider", "")),
            model=str(payload.get("model", "")),
        )


@dataclass(frozen=True)
class SessionFlags:
    """Feature flags the worker needs (``config/flags.yaml``, §2.5)."""

    active_profile: str = ""
    voice_profile: str = ""
    realtime: bool = False
    capt_primary: bool = False
    capt_cefr: bool = False
    capt_local: bool = False
    azure_tier: str = ""
    session_audit_timeout_s: int = 90
    audio_retention_days: int = 90

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any] | None) -> SessionFlags:
        """Tolerate a backend that grows fields this worker does not use yet."""
        if not isinstance(payload, Mapping):
            return cls()
        known = {
            "active_profile",
            "voice_profile",
            "realtime",
            "capt_primary",
            "capt_cefr",
            "capt_local",
            "azure_tier",
            "session_audit_timeout_s",
            "audio_retention_days",
        }
        return cls(**{key: value for key, value in payload.items() if key in known})


@dataclass(frozen=True)
class SessionProfile:
    """Which providers the cascade must use, resolved by the backend."""

    mode: str = "A"
    llm: ProviderRef = field(default_factory=ProviderRef)
    stt: ProviderRef = field(default_factory=ProviderRef)
    tts: ProviderRef = field(default_factory=ProviderRef)

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any] | None) -> SessionProfile:
        if not payload:
            return cls()
        return cls(
            mode=str(payload.get("mode", "A")).upper(),
            llm=ProviderRef.from_payload(payload.get("llm")),
            stt=ProviderRef.from_payload(payload.get("stt")),
            tts=ProviderRef.from_payload(payload.get("tts")),
        )


@dataclass(frozen=True)
class SessionContext:
    """The answer of ``GET /internal/sessions/{id}/context`` (§3.4 step 2)."""

    session_id: str
    user_id: int = 0
    kind: str = "conversation"
    engine: str = "cascade"
    mode: str = "A"
    persona: str = ""
    scenario: str = ""
    prefix: str = ""
    prefix_sha256: str = ""
    tail: str = ""
    profile: SessionProfile = field(default_factory=SessionProfile)
    flags: SessionFlags = field(default_factory=SessionFlags)
    hidden_targets: tuple[Mapping[str, Any], ...] = ()
    acoustic_evidence: str | None = None

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> SessionContext:
        """Validate and normalise the backend answer (no prefix, no session id)."""
        session_id = str(payload.get("session_id", "")).strip()
        if not session_id:
            raise ContextIntegrityError("the backend context has no session_id")
        prefix = str(payload.get("prefix", ""))
        if not prefix:
            raise ContextIntegrityError("the backend context has an empty static prefix")
        return cls(
            session_id=session_id,
            user_id=int(payload.get("user_id", 0) or 0),
            kind=str(payload.get("kind", "conversation")),
            engine=str(payload.get("engine", "cascade")),
            mode=str(payload.get("mode", "A")).upper(),
            persona=str(payload.get("persona") or ""),
            scenario=str(payload.get("scenario") or ""),
            prefix=prefix,
            prefix_sha256=str(payload.get("prefix_sha256", "")),
            tail=str(payload.get("tail", "")),
            profile=SessionProfile.from_payload(payload.get("profile")),
            flags=SessionFlags.from_payload(payload.get("flags")),
            hidden_targets=tuple(payload.get("hidden_targets") or ()),
            acoustic_evidence=payload.get("acoustic_evidence"),
        )

    # -- integrity -----------------------------------------------------------
    @property
    def prefix_hash(self) -> str:
        """SHA-256 of the prefix the worker actually holds."""
        return hashlib.sha256(self.prefix.encode("utf-8")).hexdigest()

    def verify_prefix(self) -> str:
        """Assert that the prefix still hashes to what the backend announced.

        The check runs once per turn (cheap: the prefix is a couple of KB) and
        raises :class:`ContextIntegrityError` instead of letting the session
        continue with a mutated system prompt.
        """
        computed = self.prefix_hash
        if self.prefix_sha256 and computed != self.prefix_sha256:
            raise ContextIntegrityError(
                "the static prefix changed: backend announced "
                f"{self.prefix_sha256[:12]}…, worker has {computed[:12]}… "
                "(the KV-cache key of T2.1 must be stable for the whole session)"
            )
        return computed

    # -- prompt assembly -----------------------------------------------------
    def messages(self, history: Sequence[Message] = ()) -> list[Message]:
        """``[system(prefix), *history, user(tail)]`` — the tail always last.

        The role of the tail is ``user`` because that is what the canonical
        assembler of the tutor does (``app.ext.tutor.prompting.build_context``):
        the voice worker must not send a different prompt layout for the same
        system (ROADMAP §3.4 step 3, Appendix A.2).
        """
        return [Message("system", self.prefix), *history, Message("user", self.tail)]

    def turn_messages(self, transcript: str, history: Sequence[Message] = ()) -> list[Message]:
        """Messages of one turn: the learner's line goes between header and tail."""
        said = Message("user", transcript.strip())
        return [Message("system", self.prefix), *history, said, Message("user", self.tail)]


__all__ = [
    "Message",
    "ProviderRef",
    "Role",
    "SessionContext",
    "SessionFlags",
    "SessionProfile",
]
