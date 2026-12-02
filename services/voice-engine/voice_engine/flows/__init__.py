"""Guided protocols of the voice engine (ROADMAP §3.2, T5.3).

``four_three_two`` is the modified 4/3/2 (and its 3/2/1 short variant): a pure
state machine that owns the rounds, the timer, the time signals, the correction
budget of 2–3 and the per-round metrics, plus the glue that runs it over the
existing pipeline (:mod:`voice_engine.flows.runtime`) and the declarative Pipecat
Flows adapter (:mod:`voice_engine.flows.pipecat_flows`).
"""

from __future__ import annotations

from voice_engine.flows.four_three_two import (
    CORRECTION_MAX,
    CORRECTION_TARGET,
    KIND,
    ROUND_SECONDS,
    SELF_ASSESSMENT_CRITERIA,
    SIGNAL_SECONDS,
    Correction,
    FlowError,
    FlowSummary,
    FourThreeTwoFlow,
    ProtocolMode,
    RoundResult,
    SelfAssessment,
    TimerState,
    load_protocol,
)
from voice_engine.flows.runtime import (
    ROUND_TOPIC,
    CueSink,
    FourThreeTwoSession,
    ProtocolPlan,
    RoundTurnPolicy,
    RoundVerbatim,
    TutorVoice,
)
from voice_engine.flows.verbatim import (
    BackendRoundVerbatim,
    VerbatimBackend,
    transcript_from_payload,
)

__all__ = [
    "CORRECTION_MAX",
    "CORRECTION_TARGET",
    "KIND",
    "ROUND_SECONDS",
    "ROUND_TOPIC",
    "SELF_ASSESSMENT_CRITERIA",
    "SIGNAL_SECONDS",
    "Correction",
    "CueSink",
    "FlowError",
    "FlowSummary",
    "FourThreeTwoFlow",
    "FourThreeTwoSession",
    "BackendRoundVerbatim",
    "ProtocolMode",
    "ProtocolPlan",
    "RoundResult",
    "RoundTurnPolicy",
    "RoundVerbatim",
    "SelfAssessment",
    "TimerState",
    "TutorVoice",
    "VerbatimBackend",
    "load_protocol",
    "transcript_from_payload",
]
