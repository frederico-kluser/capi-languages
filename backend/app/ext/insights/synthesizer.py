"""Structured call to the diagnostic profile (ROADMAP §4.1, §7 T3.5, Appendix A.3).

The synthesizer is a single ``structured()`` call:

* **system message** — the canonical prompt ``content/prompts/synthesizer.txt``,
  generated from ROADMAP Appendix A.3 by ``scripts/roadmap_sync.py``. The prompt is
  read on every call (never cached in code) so a ``--write`` regeneration is
  picked up without a restart;
* **user message** — the evidence document of :class:`EvidenceBundle`, one JSON
  object, no prose. That is the only session content the model sees;
* **schema** — ``content/schemas/session_insights.json``, passed verbatim as
  ``response_format=json_schema`` by the ``diagnostic_frontier`` profile (§3.6);
* **profile** — ``diagnostic_frontier`` (ROADMAP §7 T3.5). The id comes from
  ``config/providers.yaml``; this module only names the profile and validates that
  the canonical file still defines it.

The answer is parsed with the Pydantic model generated from the schema (T1.1). The
``session_id`` is **context, not a finding**: the evidence is authoritative, so a
divergent id is replaced before validation and logged. Every other divergence is a
:class:`InsightsSynthesisError` — nothing is written for a half-valid document.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.insights.contracts import insights_schema, session_insights_model
from app.ext.insights.errors import InsightsSynthesisError
from app.ext.insights.evidence import EvidenceBundle
from app.ext.insights.llm import default_router, message

logger = logging.getLogger(__name__)

#: Provider profile of the synthesizer (ROADMAP §3.6, §7 T3.5).
DIAGNOSTIC_PROFILE = "diagnostic_frontier"

#: Canonical prompt generated from Appendix A.3 (``content/prompts``).
SYNTHESIZER_PROMPT = "synthesizer.txt"

#: ``schema_name`` sent to the provider (stable across versions of the prompt).
SCHEMA_NAME = "session_insights"


@dataclass(frozen=True, slots=True)
class SynthesisOutcome:
    """One validated synthesis: the document plus what the call cost."""

    insights: Any
    raw: dict[str, Any]
    model: str
    usage: Any
    attempts: int = 1
    prompt_sha256: str = ""

    def as_json(self) -> dict[str, Any]:
        """The contract document (what ``ep.session_insights.insights_json`` stores)."""
        return dict(self.insights.model_dump(mode="json"))


def default_prompt() -> str:
    """The canonical system prompt, byte-for-byte (ROADMAP §3.8)."""
    return ext_config.read_prompt(SYNTHESIZER_PROMPT)


def build_messages(evidence: EvidenceBundle, *, prompt: str | None = None) -> list[Any]:
    """System prompt (Appendix A.3) plus the evidence document as the user turn."""
    system = default_prompt() if prompt is None else prompt
    if not system.strip():
        raise InsightsSynthesisError("the synthesizer prompt is empty")
    # Fail before spending money when the canonical profile disappeared (§3.6).
    ext_config.profile(DIAGNOSTIC_PROFILE)
    content = (
        "EVIDENCE (JSON). ``utterances`` is the verbatim transcript of the session; "
        "there is no acoustic evidence.\n"
        f"{evidence.prompt_json()}"
    )
    return [message("system", system), message("user", content)]


def prompt_fingerprint(messages: list[Any]) -> str:
    """SHA-256 of the system prompt (traceability for the eval and §R4.5)."""
    system = str(getattr(messages[0], "content", "")) if messages else ""
    return hashlib.sha256(system.encode("utf-8")).hexdigest()


async def _record_usage(
    usage: Any,
    *,
    evidence: EvidenceBundle,
    prompt_sha256: str,
    session: AsyncSession | None,
) -> None:
    """Write ``ep.provider_usage`` rows for the call (T2.3), best effort.

    Only a caller with a database session records usage; the eval harness runs
    without a database and reads ``outcome.usage`` directly.
    """
    if session is None:
        return
    try:
        from app.ext.telemetry.usage import usage_from_completion

        await usage_from_completion(
            usage,
            session_id=evidence.session_id,
            profile=DIAGNOSTIC_PROFILE,
            meta={
                "prompt_sha256": prompt_sha256,
                "evidence_utterances": len(evidence.utterances),
            },
            session=session,
        )
    except Exception:  # noqa: BLE001 - telemetry never breaks synthesis
        logger.warning("could not record the synthesizer usage row", exc_info=True)


async def synthesize(
    evidence: EvidenceBundle,
    *,
    router: Any | None = None,
    prompt: str | None = None,
    schema: dict[str, Any] | None = None,
    session: AsyncSession | None = None,
    max_retries: int = 1,
    max_tokens: int | None = None,
) -> SynthesisOutcome:
    """Call ``diagnostic_frontier`` and parse the answer into the generated model.

    ``router`` defaults to :func:`app.ext.insights.llm.default_router` (a
    deterministic ``FakeRouter`` in tests and without API keys). ``prompt`` lets the
    eval harness test a proposed Appendix A.3 before it is merged into the ROADMAP.
    """
    messages = build_messages(evidence, prompt=prompt)
    fingerprint = prompt_fingerprint(messages)
    kwargs: dict[str, Any] = {"max_retries": max_retries}
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens
    result = await (router or default_router()).structured(
        DIAGNOSTIC_PROFILE,
        messages,
        schema if schema is not None else insights_schema(),
        schema_name=SCHEMA_NAME,
        session_id=evidence.session_id,
        **kwargs,
    )
    data = dict(result.data or {})
    if str(data.get("session_id") or "") != evidence.session_id:
        logger.warning(
            "the synthesizer echoed session_id %r instead of %s; the evidence wins",
            data.get("session_id"),
            evidence.session_id,
        )
        data["session_id"] = evidence.session_id
    try:
        parsed = session_insights_model().model_validate(data)
    except Exception as error:  # noqa: BLE001 - pydantic raises several subclasses
        raise InsightsSynthesisError(
            f"the {DIAGNOSTIC_PROFILE} answer is not a valid session_insights document: {error}"
        ) from error
    usage = result.usage
    await _record_usage(
        usage, evidence=evidence, prompt_sha256=fingerprint, session=session
    )
    return SynthesisOutcome(
        insights=parsed,
        raw=data,
        model=str(getattr(usage, "model", "") or ""),
        usage=usage,
        attempts=int(getattr(result, "attempts", 1) or 1),
        prompt_sha256=fingerprint,
    )


__all__ = [
    "DIAGNOSTIC_PROFILE",
    "SCHEMA_NAME",
    "SYNTHESIZER_PROMPT",
    "SynthesisOutcome",
    "build_messages",
    "default_prompt",
    "prompt_fingerprint",
    "synthesize",
]
