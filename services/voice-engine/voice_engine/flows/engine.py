"""Which engine runs a modified 4/3/2 session (ROADMAP T5.3, T4.1).

The acceptance criterion is "uses Mode B when latency matters (configurable)".
The 4/3/2 is not a turn-by-turn conversation: the learner speaks a monologue and
the tutor answers only between rounds, so the *only* place latency is felt is the
feedback between rounds 1 and 2 and the time signals themselves.  Mode B (the
GPT-Live bridge, or ``gpt-realtime-2.1`` when the profile is a Realtime one)
makes that feedback feel immediate; Mode A (cascade, ~750–1000 ms) is the fallback
and the default when the budget profile does not enable realtime.

The decision is a pure function of the session context (flags + engine column),
the worker settings (keys) and one configurable knob, ``EP_FOUR_THREE_TWO_ENGINE``:

* ``auto`` (default) — ask for Mode B when the profile enables it and the worker
  has the key; fall back to the cascade with the reason recorded otherwise;
* ``cascade`` — always run the cascade (the A/B measurement switch);
* ``realtime`` — ask for Mode B; if the room was created as cascade the flow
  keeps the cascade and reports that the latency cost was not paid.

The fallback rules are the ones of :func:`voice_engine.pipelines.mode_b_realtime.
select_engine` (T4.1): a missing ``OPENAI_API_KEY`` or a profile with
``realtime: false`` degrades to the cascade instead of failing a learner who is
already in the room.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from voice_engine.config import Settings
from voice_engine.context import SessionContext

if TYPE_CHECKING:  # pragma: no cover - imported lazily to keep the import graph acyclic
    from voice_engine.pipelines.mode_b_realtime import Engine, EngineSelection

logger = logging.getLogger(__name__)

#: Worker knob that pins the engine of a 4/3/2 session (``auto|cascade|realtime``).
ENGINE_ENV = "EP_FOUR_THREE_TWO_ENGINE"


class FlowEngineChoice(StrEnum):
    """The ``EP_FOUR_THREE_TWO_ENGINE`` values."""

    AUTO = "auto"
    CASCADE = "cascade"
    REALTIME = "realtime"

    @classmethod
    def parse(cls, raw: str | None) -> FlowEngineChoice:
        """Read the knob tolerantly: an unknown value logs and behaves as auto."""
        text = str(raw or "").strip().lower()
        if not text:
            return cls.AUTO
        for choice in cls:
            if text == choice.value:
                return choice
        logger.warning(
            "%s=%r is not one of auto|cascade|realtime; using auto", ENGINE_ENV, raw
        )
        return cls.AUTO


@dataclass(frozen=True, slots=True)
class FlowEngineSettings:
    """The single knob plus the two facts that make ``auto`` fall back."""

    choice: FlowEngineChoice = FlowEngineChoice.AUTO
    #: ``latency_sensitive`` sessions ask for realtime (the between-round feedback).
    latency_sensitive: bool = True

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> FlowEngineSettings:
        """Read ``EP_FOUR_THREE_TWO_ENGINE`` (default ``auto``)."""
        source: Mapping[str, str] = os.environ if env is None else env
        return cls(choice=FlowEngineChoice.parse(source.get(ENGINE_ENV)))


@dataclass(frozen=True, slots=True)
class FlowEngineDecision:
    """The engine the flow asked for, the one it gets, and why."""

    requested: Engine
    engine: Engine
    reason: str = ""

    @property
    def fallback(self) -> bool:
        return self.engine is not self.requested

    @property
    def mode(self) -> str:
        return self.engine.mode


def plan_flow_engine(
    context: SessionContext,
    *,
    settings: Settings,
    flow_settings: FlowEngineSettings | None = None,
    latency_sensitive: bool | None = None,
) -> FlowEngineDecision:
    """Decide (and, when needed, degrade) the engine of a 4/3/2 session.

    ``context.engine`` is authoritative because the room was already dispatched
    with it by ``POST /api/ext/sessions``; this function never changes the running
    pipeline, it only decides whether Mode B *should* have been selected and
    reports the gap so the UI/summary can say the latency cost was not paid.
    """
    # Lazy import: ``mode_b_realtime`` imports the Mode A pipeline, which imports
    # the 4/3/2 flow package back (T5.3).  Keeping this hop inside the function
    # leaves the import graph acyclic for a worker that enters by the pipeline
    # package first (``pytest.importorskip("voice_engine.pipelines.fork")``).
    from voice_engine.pipelines.mode_b_realtime import Engine, select_engine

    flow = flow_settings or FlowEngineSettings.from_env()
    sensitive = flow.latency_sensitive if latency_sensitive is None else bool(latency_sensitive)
    wants_realtime = flow.choice is FlowEngineChoice.REALTIME or (
        flow.choice is FlowEngineChoice.AUTO and sensitive
    )
    requested = Engine.REALTIME if wants_realtime else Engine.CASCADE
    current = Engine.from_context(context)
    if requested is Engine.CASCADE:
        return FlowEngineDecision(requested=requested, engine=current)
    if current in (Engine.REALTIME, Engine.LIVE):
        # The room is already full-duplex: the rules of T4.1 decide whether it can run.
        selection: EngineSelection = select_engine(context, settings=settings)
        reason = selection.reason
        if selection.degraded:
            logger.warning("4/3/2 asked for realtime but runs cascade: %s", reason)
        return FlowEngineDecision(
            requested=requested, engine=selection.engine, reason=reason
        )
    reason = (
        "the session was created with engine 'cascade' (POST /api/ext/sessions); "
        "4/3/2 keeps it and does not pay the realtime latency"
    )
    if flow.choice is FlowEngineChoice.AUTO and sensitive:
        reason = (
            "auto asked for realtime when latency matters, but the room was created "
            "as cascade; the between-round feedback keeps the cascade latency"
        )
    logger.info("4/3/2 runs %s: %s", current.value, reason)
    return FlowEngineDecision(requested=requested, engine=current, reason=reason)


__all__ = [
    "ENGINE_ENV",
    "FlowEngineChoice",
    "FlowEngineDecision",
    "FlowEngineSettings",
    "plan_flow_engine",
]
