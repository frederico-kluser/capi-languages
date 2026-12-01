"""Engine selection of the 4/3/2 (ROADMAP T5.3: "uses Mode B when latency matters").

The rules are T4.1's: a missing ``OPENAI_API_KEY`` or a profile with
``realtime: false`` degrades to the cascade instead of failing the learner, and
the reported reason says why.  The flow adds one knob, ``EP_FOUR_THREE_TWO_ENGINE``.
"""

from __future__ import annotations

import pytest

from tests.fakes import make_context, make_settings
from voice_engine.config import Settings
from voice_engine.context import SessionContext, SessionFlags
from voice_engine.errors import PipelineError
from voice_engine.flows.engine import (
    ENGINE_ENV,
    FlowEngineChoice,
    FlowEngineSettings,
    plan_flow_engine,
)
from voice_engine.pipelines.mode_b_realtime import Engine

REALTIME_FLAGS = SessionFlags(active_profile="elite", realtime=True, voice_profile="voice_nuance")
CASCADE_FLAGS = SessionFlags(active_profile="lite", realtime=False, voice_profile="voice_fast")


def _realtime_context() -> SessionContext:
    return make_context(engine="realtime", mode="B", flags=REALTIME_FLAGS)


def _cascade_context() -> SessionContext:
    return make_context(engine="cascade", mode="A", flags=CASCADE_FLAGS)


def _realtime_settings() -> Settings:
    # Any non-empty key is enough: no provider is contacted by the selector.
    return make_settings(openai_api_key="sk-test", openai_base_url="https://api.openai.com/v1")


def test_auto_keeps_the_realtime_room_when_the_profile_enables_it() -> None:
    decision = plan_flow_engine(
        _realtime_context(),
        settings=_realtime_settings(),
        flow_settings=FlowEngineSettings(choice=FlowEngineChoice.AUTO),
    )

    assert decision.requested is Engine.REALTIME
    assert decision.engine is Engine.REALTIME
    assert decision.fallback is False
    assert decision.mode == "B"


def test_a_missing_realtime_key_degrades_to_the_cascade_with_the_reason() -> None:
    decision = plan_flow_engine(
        _realtime_context(),
        settings=make_settings(),
        flow_settings=FlowEngineSettings(choice=FlowEngineChoice.AUTO),
    )

    assert decision.engine is Engine.CASCADE
    assert decision.fallback is True
    assert "OPENAI_API_KEY" in decision.reason


def test_a_lite_profile_degrades_to_the_cascade_with_the_reason() -> None:
    context = make_context(engine="realtime", mode="B", flags=CASCADE_FLAGS)
    decision = plan_flow_engine(
        context,
        settings=_realtime_settings(),
        flow_settings=FlowEngineSettings(choice=FlowEngineChoice.AUTO),
    )

    assert decision.engine is Engine.CASCADE
    assert "realtime" in decision.reason


def test_the_engine_can_be_pinned_to_the_cascade() -> None:
    decision = plan_flow_engine(
        _realtime_context(),
        settings=_realtime_settings(),
        flow_settings=FlowEngineSettings(choice=FlowEngineChoice.CASCADE),
    )

    assert decision.requested is Engine.CASCADE
    assert decision.engine is Engine.REALTIME, "the room is already realtime; it is not downgraded"
    assert decision.fallback is True


def test_a_cascade_room_is_not_upgraded_by_the_flow() -> None:
    decision = plan_flow_engine(
        _cascade_context(),
        settings=_realtime_settings(),
        flow_settings=FlowEngineSettings(choice=FlowEngineChoice.AUTO),
    )

    assert decision.requested is Engine.REALTIME
    assert decision.engine is Engine.CASCADE
    assert decision.fallback is True
    assert "created as cascade" in decision.reason


def test_latency_can_be_declared_irrelevant_for_a_session() -> None:
    decision = plan_flow_engine(
        _realtime_context(),
        settings=_realtime_settings(),
        flow_settings=FlowEngineSettings(choice=FlowEngineChoice.AUTO),
        latency_sensitive=False,
    )

    assert decision.requested is Engine.CASCADE


def test_the_knob_is_read_from_the_environment_and_tolerates_garbage() -> None:
    assert FlowEngineSettings.from_env({}).choice is FlowEngineChoice.AUTO
    assert FlowEngineSettings.from_env({ENGINE_ENV: "realtime"}).choice is FlowEngineChoice.REALTIME
    assert FlowEngineSettings.from_env({ENGINE_ENV: "CASCADE"}).choice is FlowEngineChoice.CASCADE
    assert FlowEngineSettings.from_env({ENGINE_ENV: "harder"}).choice is FlowEngineChoice.AUTO
    assert FlowEngineChoice.parse("") is FlowEngineChoice.AUTO


def test_an_unknown_engine_in_the_context_is_a_configuration_error() -> None:
    context = make_context(engine="text")
    with pytest.raises(PipelineError):
        plan_flow_engine(
            context,
            settings=_realtime_settings(),
            flow_settings=FlowEngineSettings(choice=FlowEngineChoice.AUTO),
        )
