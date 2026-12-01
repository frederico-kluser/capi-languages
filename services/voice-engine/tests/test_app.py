"""Worker entrypoint glue: metadata, dependency errors and the real imports.

The point of these tests is the T3.3 constraint that ``voice_engine`` must import
(and be testable) on a machine **without** Pipecat, LiveKit or any provider key:
the SDK imports are lazy and their absence is a typed error, not a traceback.
"""

from __future__ import annotations

import importlib.util
from collections.abc import AsyncIterator

import pytest

from tests.fakes import (
    FakeBackend,
    FakeDetector,
    FakeLLM,
    FakeSTT,
    FakeTransport,
    FakeTTS,
    FakeVAD,
    frames,
    make_context,
    make_settings,
)
from voice_engine import app as worker
from voice_engine.errors import ContextIntegrityError, EngineDependencyError, PipelineError
from voice_engine.llm import LLMRouterAdapter
from voice_engine.pipelines.mode_a_cascade import ModeACascadePipeline


def _sdk_installed(name: str) -> bool:
    """``find_spec`` raises for a dotted name whose parent is missing."""
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:
        return False


# --------------------------------------------------------------------------- #
# Job metadata → session id
# --------------------------------------------------------------------------- #
def test_session_id_is_read_from_the_dispatch_metadata() -> None:
    payload = '{"engine": "cascade", "kind": "roleplay", "session_id": "abc-123"}'
    assert worker.session_from_metadata(payload) == "abc-123"


@pytest.mark.parametrize(
    ("metadata", "message"),
    [
        ("", "no metadata"),
        ("not-json", "not JSON"),
        ("[1, 2]", "JSON object"),
        ('{"engine": "cascade"}', "no session_id"),
    ],
)
def test_invalid_metadata_is_rejected(metadata: str, message: str) -> None:
    with pytest.raises(PipelineError, match=message):
        worker.session_from_metadata(metadata)


def test_job_metadata_of_a_bare_object_is_empty() -> None:
    assert worker.job_metadata(object()) == ""


# --------------------------------------------------------------------------- #
# Dependency errors instead of ModuleNotFoundError
# --------------------------------------------------------------------------- #
def test_main_without_livekit_agents_is_a_typed_error() -> None:
    if _sdk_installed("livekit"):
        pytest.skip("livekit-agents is installed: the real CLI would start")
    with pytest.raises(EngineDependencyError, match="LiveKit Agents"):
        worker.main([])


def test_real_adapters_fail_loudly_without_their_sdk() -> None:
    from voice_engine.pipecat_adapters import (
        CartesiaTTS,
        DeepgramFluxSTT,
        SileroVAD,
        SmartTurnDetector,
    )

    if not _sdk_installed("pipecat"):
        with pytest.raises(EngineDependencyError, match="Pipecat"):
            SileroVAD()
        with pytest.raises(EngineDependencyError, match="Smart Turn"):
            SmartTurnDetector()

    with pytest.raises(EngineDependencyError, match="DEEPGRAM_API_KEY"):
        DeepgramFluxSTT(api_key="", model="flux-general-en")
    with pytest.raises(EngineDependencyError, match="CARTESIA_API_KEY"):
        CartesiaTTS(api_key="", model="sonic-3.6")


def test_the_package_imports_without_any_optional_sdk() -> None:
    for module in (
        "voice_engine",
        "voice_engine.adapters",
        "voice_engine.app",
        "voice_engine.backend_client",
        "voice_engine.config",
        "voice_engine.context",
        "voice_engine.errors",
        "voice_engine.llm",
        "voice_engine.pipecat_adapters",
        "voice_engine.livekit_transport",
        "voice_engine.pipelines.mode_a_cascade",
        "voice_engine.pipelines.mode_b_realtime",
        "voice_engine.telemetry",
        "voice_engine.turn",
    ):
        assert importlib.import_module(module) is not None


# --------------------------------------------------------------------------- #
# Pipeline construction
# --------------------------------------------------------------------------- #
def test_mode_b_without_a_key_degrades_to_mode_a() -> None:
    """T4.1: Mode B is server-side and needs OPENAI_API_KEY; without it the
    learner still gets the cascade instead of a failed session (ADR-009)."""
    context = make_context(mode="B", engine="realtime")
    settings = make_settings()
    assert not settings.has_realtime
    pipeline = worker.build_pipeline(
        context=context,
        transport=FakeTransport(),
        settings=settings,
        backend=FakeBackend(context),
        vad=FakeVAD(),
        barge_in_vad=FakeVAD(),
        stt=FakeSTT(),
        tts=FakeTTS(),
        llm=FakeLLM(),
        detector=FakeDetector(0.9),
    )
    assert isinstance(pipeline, ModeACascadePipeline)


def test_build_pipeline_wires_the_injected_adapters() -> None:
    context = make_context()
    pipeline = worker.build_pipeline(
        context=context,
        transport=FakeTransport(),
        settings=make_settings(),
        backend=FakeBackend(context),
        vad=FakeVAD(),
        stt=FakeSTT(),
        tts=FakeTTS(),
        llm=FakeLLM(),
        detector=FakeDetector(0.9),
    )
    assert isinstance(pipeline, ModeACascadePipeline)
    assert pipeline.session_id == context.session_id


async def test_run_session_fetches_and_verifies_the_context() -> None:
    context = make_context()
    backend = FakeBackend(context)
    transport = FakeTransport(frames("s", count=20) + frames("q", count=10))

    result = await worker.run_session(
        context.session_id,
        settings=make_settings(),
        transport=transport,
        backend=backend,
        vad=FakeVAD(),
        stt=FakeSTT(["hello there"]),
        tts=FakeTTS(),
        llm=FakeLLM(["Sure."]),
        detector=FakeDetector(0.9),
    )

    assert len(result.turns) == 1
    assert backend.ended == 1


async def test_run_session_refuses_a_tampered_prefix() -> None:
    context = make_context(prefix_sha256="f" * 64)
    with pytest.raises(ContextIntegrityError):
        await worker.run_session(
            context.session_id,
            settings=make_settings(),
            transport=FakeTransport(),
            backend=FakeBackend(context),
            vad=FakeVAD(),
            stt=FakeSTT(),
            tts=FakeTTS(),
            llm=FakeLLM(),
        )


# --------------------------------------------------------------------------- #
# llm_router adapter
# --------------------------------------------------------------------------- #
async def test_llm_adapter_translates_messages_and_streams() -> None:
    from voice_engine.context import Message

    seen: list[tuple[str, list, dict]] = []

    class FakeRouter:
        async def stream(
            self, profile: str, messages: list, **kwargs: object
        ) -> AsyncIterator[str]:
            seen.append((profile, messages, kwargs))
            for token in ("Hel", "lo"):
                yield token

    adapter = LLMRouterAdapter(router=FakeRouter(), profile="voice_fast")
    deltas = [delta async for delta in adapter.stream([Message("user", "hi")], session_id="s1")]

    assert deltas == ["Hel", "lo"]
    profile, messages, kwargs = seen[0]
    assert profile == "voice_fast"
    assert messages[0].role == "user" and messages[0].content == "hi"
    assert kwargs == {"session_id": "s1"}
    assert adapter.profile == "voice_fast"


def test_build_llm_without_a_key_is_a_typed_error() -> None:
    from voice_engine.llm import build_llm

    with pytest.raises(EngineDependencyError, match="OPENROUTER_API_KEY"):
        build_llm(make_settings(), profile="voice_fast")
