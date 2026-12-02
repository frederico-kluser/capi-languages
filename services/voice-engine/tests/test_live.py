"""GPT-Live full-duplex bridge offline: BYOK plan §4 acceptance criteria.

There is no network and no real key here: the provider is a *scripted* WebSocket
(``ScriptedLiveSocket``, the same demand-driven harness ``test_mode_b.py`` uses for
the Realtime engine) and the room is a gated transport, so the suite decides
exactly how much learner audio is appended before each server event.  That is what
makes the turn ledger, the barge-in flush and the handshake fallback deterministic
instead of timing-dependent.

The rules under test are the ones the BYOK plan §4 lists: the ``session.start``
handshake with the A.1b+A.2 instructions, learner audio appended as base64 PCM16,
output deltas reaching the transport, transcripts persisted once as display-only
dialogue, the T4.2 fork called once per learner turn and drained before
``/internal/sessions/{id}/end``, the graceful fallback to the Realtime bridge when
the handshake does not complete, the ``EP_VOICE_ENGINE``/``providers.yaml`` engine
selection and the backend BYOK key seam (no key ever in logs or on the wire).
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any

import httpx
import pytest

from tests.fakes import FakeBackend, FakeVAD, frame_bytes
from tests.test_mode_b import (
    FailingConnector,
    FakeConnector,
    Feed,
    GatedTransport,
    ScriptedRealtimeSocket,
)
from voice_engine.adapters import AudioChunk
from voice_engine.app import (
    _realtime_fallback_factory,
    build_pipeline,
    resolve_provider_settings,
)
from voice_engine.backend_client import (
    BackendClient,
    clear_provider_keys_cache,
)
from voice_engine.config import Settings
from voice_engine.context import (
    Message,
    ProviderRef,
    SessionContext,
    SessionFlags,
    SessionProfile,
)
from voice_engine.errors import (
    BackendAuthError,
    EngineDependencyError,
)
from voice_engine.pipelines.live import (
    INPUT_AUDIO_APPEND,
    SESSION_CLOSE,
    SESSION_START,
    SESSION_STARTED,
    LiveError,
    LiveProfile,
    LiveVoicePipeline,
    build_live_pipeline,
    live_url,
    realtime_fallback_profile,
)
from voice_engine.pipelines.mode_a_cascade import ModeACascadePipeline, PipelineResult
from voice_engine.pipelines.mode_b_realtime import (
    MEASURED_FROM_TODO,
    REALTIME_PROFILE,
    Engine,
    EngineMode,
    ModeBRealtimePipeline,
    build_instructions,
    engine_mode,
    load_catalog,
    load_realtime_instructions,
    profile_api,
    select_engine,
)

SAMPLE_RATE = 16_000
FRAME_MS = 20.0
FRAME_BYTES = len(frame_bytes(FRAME_MS))  # 640 bytes = 20 ms of PCM16 @ 16 kHz
DEFAULT_BASE = "https://api.openai.com/v1"
KEY = "sk-live-test-secret"  # noqa: S105 - fake


# --------------------------------------------------------------------------- #
# Fakes: a scripted provider socket (Live event names) and a recording fallback
# --------------------------------------------------------------------------- #
class ScriptedLiveSocket(ScriptedRealtimeSocket):
    """The fake WebSocket: records client frames and plays the Live server side.

    Everything the mode B harness offers (``Feed``/``WaitFor`` script steps,
    ``first``/``of``/``types``) is reused; only the appended-audio frame name and
    the resulting byte accounting change.
    """

    @property
    def appended(self) -> list[dict[str, Any]]:
        return [event for event in self.sent if event.get("type") == INPUT_AUDIO_APPEND]


class RecordingFork:
    """The T4.2 seam: records every learner turn the pipeline hands over."""

    def __init__(self, order: list[str] | None = None) -> None:
        self.turns: list[Any] = []
        self.drains = 0
        self._order = order

    async def on_learner_turn(self, turn: Any) -> None:
        self.turns.append(turn)

    async def drain(self) -> None:
        self.drains += 1
        if self._order is not None:
            self._order.append("drain")


class RecordingFallback:
    """The Realtime engine stand-in: proves the handshake fallback runs instead."""

    def __init__(self, result: PipelineResult) -> None:
        self.runs = 0
        self._result = result

    async def run(self) -> PipelineResult:
        self.runs += 1
        return self._result


# --------------------------------------------------------------------------- #
# Fixtures, context and the server scripts
# --------------------------------------------------------------------------- #
def _catalog(settings: Settings | None = None) -> dict[str, Any]:
    return dict(load_catalog(settings or Settings.from_env({})))


def _live_model(settings: Settings | None = None) -> str:
    profiles = _catalog(settings)["profiles"]
    return str(profiles[REALTIME_PROFILE]["model"])


PREFIX = "You are Coach, a demanding conversation partner.\n"
TAIL = (
    "[SESSION_CONTEXT]\nengine: realtime\npersona: sceptical_director\n\n"
    "[HIDDEN_TARGETS]\n- (none)\n\n[ACOUSTIC_EVIDENCE]\nnone\n"
)


def _context(**overrides: Any) -> SessionContext:
    """A full-duplex session context, as ``GET /internal/sessions/{id}/context`` sends it."""
    prefix = overrides.pop("prefix", PREFIX)
    values: dict[str, Any] = {
        "session_id": "5b8e7c62-1d3f-4e70-9a11-2c3d4e5f6a7b",
        "user_id": 7,
        "kind": "roleplay",
        "engine": "realtime",
        "mode": "B",
        "persona": "sceptical_director",
        "scenario": "prag_refuse_01",
        "prefix": prefix,
        "prefix_sha256": hashlib.sha256(prefix.encode("utf-8")).hexdigest(),
        "tail": overrides.pop("tail", TAIL),
        "profile": SessionProfile(
            mode="B",
            llm=ProviderRef(profile=REALTIME_PROFILE, provider="openai", model=_live_model()),
        ),
        "flags": SessionFlags(active_profile="elite", voice_profile="voice_nuance", realtime=True),
    }
    values.update(overrides)
    return SessionContext(**values)


def _settings(**overrides: Any) -> Settings:
    """Worker settings with the real providers.yaml mounted and a fake key."""
    base = replace(
        Settings.from_env({}),
        openai_api_key=KEY,
        endpoint_min_silence_ms=100.0,
        hesitation_ms=2000.0,
        hard_endpoint_ms=3000.0,
        vad_preroll_frames=2,
        vad_min_speech_frames=2,
        tts_sentence_max_chars=40,
    )
    return replace(base, **overrides)


def _providers_yaml(
    tmp_path: Any,
    *,
    name: str = "providers.yaml",
    api: str = "live",
    model: str = "gpt-live-1.1",
    alt_realtime_model: str = "gpt-realtime-2.1",
    voice: str = "",
) -> str:
    """A synthetic canonical block, so the contract is asserted without editing config/."""
    params = "    params:\n"
    if voice:
        params += f"      voices: {{tutor: {voice}}}\n"
    text = (
        "profiles:\n"
        "  realtime:\n"
        "    provider: openai\n"
        f"    model: {model}\n"
        f"    api: {api}\n"
        f"{params}"
        "    alt:\n"
        f"      - {{model: {alt_realtime_model}, api: realtime}}\n"
    )
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def _profile(settings: Settings) -> LiveProfile:
    return LiveProfile.from_catalog(load_catalog(settings), model=_live_model(settings))


def _pipeline(
    script: Sequence[Any],
    *,
    transport: GatedTransport | None = None,
    context: SessionContext | None = None,
    settings: Settings | None = None,
    profile: LiveProfile | None = None,
    backend: FakeBackend | None = None,
    fork: Any = None,
    connector: Any = None,
    fallback: Callable[[], Any] | None = None,
) -> tuple[LiveVoicePipeline, ScriptedLiveSocket, GatedTransport, Any, FakeBackend]:
    """Build a GPT-Live pipeline wired to the scripted socket and the gated room."""
    context = context or _context()
    settings = settings or _settings()
    transport = transport or GatedTransport()
    socket = ScriptedLiveSocket(script, transport=transport)
    resolved_connector: Any = connector if connector is not None else FakeConnector(socket)
    backend = backend or FakeBackend(context)
    resolved_fork: Any = fork if fork is not None else RecordingFork()
    pipeline = LiveVoicePipeline(
        transport=transport,
        context=context,
        settings=settings,
        backend=backend,
        profile=profile or _profile(settings),
        instructions=build_instructions(load_realtime_instructions(settings), context.tail),
        url=live_url(settings.openai_base_url or DEFAULT_BASE),
        api_key=settings.openai_api_key,
        connector=resolved_connector,
        vad=FakeVAD(),
        fork=resolved_fork,
        fallback=fallback,
    )
    return pipeline, socket, transport, resolved_connector, backend


# -- scripted server side ---------------------------------------------------
def _started() -> dict[str, Any]:
    return {"type": SESSION_STARTED, "session": {"id": "live_1"}}


def _closed() -> dict[str, Any]:
    return {"type": "session.closed"}


def _input_delta(text: str) -> dict[str, Any]:
    return {"type": "session.input_transcript.delta", "delta": text}


def _output_delta(text: str) -> dict[str, Any]:
    return {"type": "session.output_transcript.delta", "delta": text}


def _audio_delta(delta_ms: float = FRAME_MS) -> dict[str, Any]:
    payload = base64.b64encode(frame_bytes(delta_ms)).decode("ascii")
    return {"type": "session.output_audio.delta", "delta": payload}


def _turn_steps(
    *,
    learner: str,
    answer: str,
    speech: int = 30,
    silence: int = 12,
    deltas: int = 3,
) -> list[Any]:
    """One complete learner turn, in the order the GPT-Live server emits it."""
    return [
        Feed(speech=speech, silence=silence),
        _input_delta(learner),
        _output_delta(answer),
        *[_audio_delta() for _ in range(deltas)],
    ]


LEARNER_ONE = "I want to discuss the deadline."
ANSWER_ONE = "Which number matters most?"
LEARNER_TWO = "The one on the second page."
ANSWER_TWO = "Then defend it."


def _one_turn_script() -> list[Any]:
    return [_started(), *_turn_steps(learner=LEARNER_ONE, answer=ANSWER_ONE), _closed()]


def _two_turn_script() -> list[Any]:
    return [
        _started(),
        *_turn_steps(learner=LEARNER_ONE, answer=ANSWER_ONE),
        *_turn_steps(learner=LEARNER_TWO, answer=ANSWER_TWO),
        _closed(),
    ]


@pytest.fixture(autouse=True)
def _clean_provider_keys_cache() -> Any:
    """The provider-key cache is per process: isolate every test from its neighbours."""
    clear_provider_keys_cache()
    yield
    clear_provider_keys_cache()


# --------------------------------------------------------------------------- #
# 1. Handshake: session.start with A.1b + A.2 and the profile model
# --------------------------------------------------------------------------- #
async def test_the_first_frame_is_the_live_handshake_with_the_profile_model() -> None:
    pipeline, socket, _transport, connector, _backend = _pipeline(_one_turn_script())

    await pipeline.run()

    start = socket.sent[0]
    assert start["type"] == SESSION_START
    session = start["session"]
    assert session["model"] == _live_model()
    assert session["audio"]["input"]["format"] == {"type": "audio/pcm", "rate": SAMPLE_RATE}
    assert session["audio"]["output"]["format"] == {"type": "audio/pcm", "rate": SAMPLE_RATE}
    # The key travels in the connector call (Authorization header), nowhere else.
    assert connector.calls == [("wss://api.openai.com/v1/live/sessions", KEY)]
    assert KEY not in json.dumps(socket.sent)
    assert socket.of(SESSION_CLOSE), "the worker must close the session on the wire"
    assert socket.closed == 1


async def test_the_instructions_are_appendix_a1b_plus_the_session_tail() -> None:
    pipeline, socket, _transport, _connector, _backend = _pipeline(_one_turn_script())

    await pipeline.run()

    instructions = socket.sent[0]["session"]["instructions"]
    variant = load_realtime_instructions()
    assert instructions.startswith(variant)
    assert instructions.endswith(TAIL), "the A.2 tail must stay the last block (A.1b parity)"
    assert PREFIX.strip() not in instructions, "A.1 never replaces A.1b in full-duplex mode"


async def test_the_voice_of_the_profile_is_sent_when_configured(tmp_path: Any) -> None:
    path = _providers_yaml(tmp_path, voice="halo")
    settings = _settings(providers_config=path)
    profile = LiveProfile.from_catalog(load_catalog(settings), model="gpt-live-1.1")

    assert profile.voice == "halo"

    pipeline, socket, _transport, _connector, _backend = _pipeline(
        _one_turn_script(), settings=settings, profile=profile
    )
    await pipeline.run()

    assert socket.sent[0]["session"]["audio"]["output"]["voice"] == "halo"


def test_the_profile_reads_the_api_field_and_the_contract_defaults() -> None:
    live = LiveProfile.from_catalog(
        {
            "profiles": {
                "realtime": {
                    "provider": "openai",
                    "model": "gpt-live-1.1",
                    "api": "live",
                    "params": {"voices": {"tutor": "halo"}},
                }
            }
        }
    )
    assert (live.api, live.model, live.voice) == ("live", "gpt-live-1.1", "halo")

    # A pre-BYOK profile has no `api` field: it is a Realtime profile.
    legacy = LiveProfile.from_catalog(
        {"profiles": {"realtime": {"provider": "openai", "model": "gpt-realtime-2.1"}}}
    )
    assert legacy.api == "realtime"

    with pytest.raises(EngineDependencyError, match="no model"):
        LiveProfile.from_catalog({"profiles": {"realtime": {"provider": "openai"}}})
    with pytest.raises(EngineDependencyError, match="realtime"):
        LiveProfile.from_catalog({"profiles": {}})


def test_profile_api_reads_the_field_from_providers_yaml(tmp_path: Any) -> None:
    live_settings = _settings(
        providers_config=_providers_yaml(tmp_path, name="live.yaml", api="live")
    )
    realtime_settings = _settings(
        providers_config=_providers_yaml(tmp_path, name="realtime.yaml", api="realtime")
    )

    assert profile_api(live_settings) == "live"
    assert profile_api(realtime_settings) == "realtime"
    # A worker image without the catalogue keeps the pre-BYOK behaviour.
    assert profile_api(_settings(providers_config=str(tmp_path / "missing.yaml"))) == "realtime"


def test_the_live_url_is_derived_from_openai_base_url() -> None:
    assert live_url("https://api.openai.com/v1") == "wss://api.openai.com/v1/live/sessions"
    assert live_url("http://127.0.0.1:8080/v1/") == "ws://127.0.0.1:8080/v1/live/sessions"
    assert live_url("wss://api.openai.com/v1") == "wss://api.openai.com/v1/live/sessions"
    assert live_url("https://api.openai.com/v1/live/sessions") == (
        "wss://api.openai.com/v1/live/sessions"
    )
    with pytest.raises(EngineDependencyError, match="http"):
        live_url("api.openai.com/v1")


# --------------------------------------------------------------------------- #
# 2. Audio: learner frames appended, output deltas reaching the room
# --------------------------------------------------------------------------- #
async def test_learner_audio_is_appended_as_base64_pcm16_in_order() -> None:
    fork = RecordingFork()
    pipeline, socket, _transport, _connector, _backend = _pipeline(_one_turn_script(), fork=fork)

    await pipeline.run()

    appended = socket.appended
    assert len(appended) == 42  # 30 speech + 12 silence, one frame per client event
    assert all(len(base64.b64decode(event["audio"])) == FRAME_BYTES for event in appended)
    assert len(fork.turns) == 1
    # Byte-for-byte: what the provider received is what the fork turns into a WAV.
    assert socket.appended_pcm16.startswith(fork.turns[0].pcm16)


async def test_output_audio_deltas_reach_the_transport() -> None:
    pipeline, _socket, transport, _connector, backend = _pipeline(_one_turn_script())

    result = await pipeline.run()

    assert len(transport.written) == 3
    assert all(isinstance(chunk, AudioChunk) for chunk in transport.written)
    assert all(chunk.sample_rate == SAMPLE_RATE for chunk in transport.written)
    assert transport.written_ms == pytest.approx(3 * FRAME_MS)
    assert result.turns[0].tts_audio_ms == pytest.approx(3 * FRAME_MS)
    assert pipeline.spans.first_audio_delta is not None
    assert pipeline.spans.total is not None
    assert backend.turns, "the display turn must be persisted"


async def test_a_greeting_before_the_first_turn_still_reaches_the_room() -> None:
    """The tutor speaks first: the room must hear it, without inventing a turn."""
    script = [
        _started(),
        _audio_delta(delta_ms=40),
        _output_delta("Hello there."),
        *_turn_steps(learner=LEARNER_ONE, answer=ANSWER_ONE),
        _closed(),
    ]
    pipeline, _socket, transport, _connector, backend = _pipeline(script)

    result = await pipeline.run()

    assert transport.written_ms == pytest.approx(40 + 3 * FRAME_MS)
    assert len(result.turns) == 1
    # The greeting has no learner turn, so it is not accounted as this turn's TTS.
    assert result.turns[0].tts_audio_ms == pytest.approx(3 * FRAME_MS)
    assert backend.turns[0][1]["text"] == ANSWER_ONE


# --------------------------------------------------------------------------- #
# 3. Transcripts: display-only dialogue, persisted once
# --------------------------------------------------------------------------- #
async def test_transcripts_are_persisted_once_as_display_dialogue() -> None:
    pipeline, socket, _transport, _connector, backend = _pipeline(_two_turn_script())

    await pipeline.run()

    assert len(backend.turns) == 2, "one POST /turns per completed learner turn"
    learner_one, tutor_one = backend.turns[0]
    learner_two, tutor_two = backend.turns[1]
    # The only payload the worker is allowed to send: the T3.3 display turn.
    display_keys = {"turn_index", "speaker", "text", "duration_ms", "barge_in", "timings"}
    assert set(learner_one) == display_keys
    assert set(tutor_one) == {"turn_index", "speaker", "text", "duration_ms"}
    assert learner_one["speaker"] == "learner" and tutor_one["speaker"] == "tutor"
    assert (learner_one["text"], tutor_one["text"]) == (LEARNER_ONE, ANSWER_ONE)
    assert (learner_two["text"], tutor_two["text"]) == (LEARNER_TWO, ANSWER_TWO)
    assert [learner["turn_index"] for learner in (learner_one, learner_two)] == [0, 1]
    # Not a single evidence field exists on the wire (T4.2 owns the verbatim pass).
    wire = json.dumps({"turns": backend.turns, "sent": socket.sent})
    for forbidden in ("verbatim", "words_json", "azure", "capt", "transcript_verbatim"):
        assert forbidden not in wire, forbidden
    assert pipeline.history == (
        Message("user", LEARNER_ONE),
        Message("assistant", ANSWER_ONE),
        Message("user", LEARNER_TWO),
        Message("assistant", ANSWER_TWO),
    )


async def test_streamed_transcript_deltas_are_accumulated() -> None:
    script = [
        _started(),
        Feed(speech=30, silence=12),
        _input_delta("I want to "),
        _input_delta("discuss the deadline."),
        _output_delta("Which number "),
        _output_delta("matters most?"),
        _audio_delta(),
        _closed(),
    ]
    pipeline, _socket, _transport, _connector, backend = _pipeline(script)

    await pipeline.run()

    learner, tutor = backend.turns[0]
    assert learner["text"] == "I want to discuss the deadline."
    assert tutor["text"] == "Which number matters most?"


async def test_usage_records_the_spans_in_mode_b() -> None:
    pipeline, _socket, _transport, _connector, backend = _pipeline(_one_turn_script())

    await pipeline.run()

    usage = backend.usage[0]
    assert usage["mode"] == "B"
    assert set(usage["spans"]) == {"eot", "llm_ttft"}
    assert usage["records"] == []  # audio tokens are not priced by the ledger yet
    assert usage["turn_index"] == 0


# --------------------------------------------------------------------------- #
# 4. The T4.2 fork: once per learner turn, drained before the end
# --------------------------------------------------------------------------- #
async def test_the_fork_sees_every_learner_turn_like_mode_b() -> None:
    fork = RecordingFork()
    pipeline, socket, _transport, _connector, backend = _pipeline(
        _two_turn_script(), fork=fork
    )

    result = await pipeline.run()

    assert len(result.turns) == 2
    assert [turn.turn_index for turn in fork.turns] == [0, 1]
    assert [turn.transcript for turn in fork.turns] == [LEARNER_ONE, LEARNER_TWO]
    assert all(turn.session_id == pipeline.session_id for turn in fork.turns)
    assert all(turn.sample_rate == SAMPLE_RATE for turn in fork.turns)
    assert len(backend.turns) == 2
    # The forked windows are contiguous slices of the audio the provider received.
    for turn in fork.turns:
        assert turn.pcm16 in socket.appended_pcm16


async def test_the_fork_is_drained_before_the_session_ends() -> None:
    backend = FakeBackend(_context())
    ordered = RecordingFork(order=backend.order)
    pipeline, socket, transport, _connector, _backend = _pipeline(
        _one_turn_script(), fork=ordered, backend=backend
    )

    await pipeline.run()

    assert ordered.drains == 1
    assert "drain" in backend.order and "end" in backend.order
    assert backend.order.index("drain") < backend.order.index("end")
    # ... and the provider socket is closed after the drain, in the same teardown.
    assert socket.types[-1] == SESSION_CLOSE
    assert socket.types.count(SESSION_CLOSE) == 1
    assert backend.ended == 1
    assert transport.closed == 1


async def test_the_session_ends_once_and_the_adapters_are_released() -> None:
    pipeline, socket, transport, _connector, backend = _pipeline(_one_turn_script())

    result = await pipeline.run()
    await pipeline.close()  # idempotent: a second close must not end the session twice

    assert result.closed is True
    assert backend.ended == 1
    assert backend.closed == 1
    assert transport.closed == 1
    assert socket.closed == 1
    assert result.end_state == {"session_id": pipeline.session_id, "already_ended": False}


# --------------------------------------------------------------------------- #
# 5. Handshake failure: fall back to the Realtime bridge (never fail the learner)
# --------------------------------------------------------------------------- #
async def test_a_failed_handshake_falls_back_to_the_realtime_bridge(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fallback = RecordingFallback(
        PipelineResult(session_id="fallback-session", closed=True, end_state={"fallback": True})
    )
    connector = FailingConnector(LiveError("live/sessions is not available on this gateway"))
    pipeline, _socket, transport, _connector, backend = _pipeline(
        [], connector=connector, fallback=lambda: fallback
    )

    with caplog.at_level(logging.WARNING, logger="voice_engine"):
        result = await pipeline.run()

    assert fallback.runs == 1
    assert result.end_state == {"fallback": True}
    assert "falling back" in caplog.text
    assert "not available" in pipeline.degraded
    # The fallback owns the session: this pipeline must not end or close anything.
    assert backend.ended == 0
    assert backend.closed == 0
    assert transport.closed == 0


async def test_a_provider_that_never_confirms_session_start_falls_back() -> None:
    fallback = RecordingFallback(PipelineResult(session_id="s", closed=True))
    # A socket whose event stream ends before `session.started`: the handshake
    # contract was not honoured.
    pipeline, socket, _transport, _connector, _backend = _pipeline(
        [], fallback=lambda: fallback
    )

    result = await pipeline.run()

    assert fallback.runs == 1
    assert "session.started" in pipeline.degraded
    assert socket.closed == 1, "the unusable socket must be released before the fallback"
    assert result.closed is True


async def test_a_failed_handshake_without_fallback_ends_the_session() -> None:
    connector = FailingConnector(LiveError("the provider refused the WebSocket"))
    pipeline, _socket, transport, _connector, backend = _pipeline([], connector=connector)

    with pytest.raises(LiveError, match="refused"):
        await pipeline.run()

    assert connector.calls == 1
    assert backend.ended == 1, "a session that never connected must still be ended"
    assert transport.closed == 1
    assert pipeline.turns == ()


def test_build_live_pipeline_without_a_key_is_a_typed_error() -> None:
    settings = _settings(openai_api_key="")
    context = _context()

    with pytest.raises(EngineDependencyError, match="OPENAI_API_KEY"):
        build_live_pipeline(
            context=context,
            transport=GatedTransport(),
            settings=settings,
            backend=FakeBackend(context),
            vad=FakeVAD(),
            connector=FailingConnector(LiveError("unused")),
        )


def test_the_realtime_fallback_profile_survives_the_byok_block(tmp_path: Any) -> None:
    """The BYOK `realtime` profile is a live profile: the fallback reads its `alt`."""
    path = _providers_yaml(tmp_path, api="live", model="gpt-live-1.1")
    settings = _settings(providers_config=path)

    profile = realtime_fallback_profile(settings)

    assert profile.model == "gpt-realtime-2.1"
    assert profile.turn_detection == {"type": "semantic_vad", "eagerness": "auto"}

    # The repository catalogue is now the BYOK live block as well: its fallback must
    # resolve to the ``alt`` Realtime profile, never to the live model itself.
    legacy = realtime_fallback_profile(_settings())
    assert legacy.model == "gpt-realtime-2.1"
    assert _live_model(settings=_settings()) == "gpt-live-1.1"


def test_the_live_fallback_factory_builds_the_realtime_engine(tmp_path: Any) -> None:
    """The factory ``build_pipeline`` hands to the Live engine is usable as-is."""
    settings = _settings(providers_config=_providers_yaml(tmp_path, api="live"))
    context = _context()

    factory = _realtime_fallback_factory(
        context=context,
        transport=GatedTransport(),
        settings=settings,
        backend=FakeBackend(context),
        vad=FakeVAD(),
        fork=RecordingFork(),
        clock=None,
    )
    fallback = factory()

    assert isinstance(fallback, ModeBRealtimePipeline)
    assert fallback.engine is Engine.REALTIME
    assert fallback.profile.model == "gpt-realtime-2.1"
    assert fallback.profile.turn_detection == {"type": "semantic_vad", "eagerness": "auto"}


def test_live_and_realtime_labels() -> None:
    pipeline, _socket, _transport, _connector, _backend = _pipeline([])
    assert pipeline.engine == "live"
    assert Engine.LIVE.mode == "B"
    assert Engine.REALTIME.mode == "B"
    assert Engine.CASCADE.mode == "A"


# --------------------------------------------------------------------------- #
# 6. Engine selection (EP_VOICE_ENGINE / providers.yaml)
# --------------------------------------------------------------------------- #
def test_the_profile_api_prefers_live_and_keeps_realtime_as_fallback(tmp_path: Any) -> None:
    context = _context()

    live = select_engine(context, settings=_settings(providers_config=_providers_yaml(tmp_path)))
    assert live.requested is Engine.REALTIME
    assert live.engine is Engine.LIVE
    assert "api: live" in live.reason
    assert live.degraded is False

    realtime = select_engine(
        context, settings=_settings(providers_config=_providers_yaml(tmp_path, api="realtime"))
    )
    assert realtime.engine is Engine.REALTIME
    assert realtime.fallback is False


def test_ep_voice_engine_forces_the_engine(tmp_path: Any) -> None:
    realtime_block = _settings(
        providers_config=_providers_yaml(tmp_path, name="realtime.yaml", api="realtime")
    )
    live_block = _settings(
        providers_config=_providers_yaml(tmp_path, name="live.yaml", api="live")
    )
    context = _context()

    assert engine_mode(replace(live_block, voice_engine="live")) is EngineMode.LIVE
    assert select_engine(context, settings=replace(realtime_block, voice_engine="live")).engine is (
        Engine.LIVE
    )
    assert select_engine(context, settings=replace(live_block, voice_engine="realtime")).engine is (
        Engine.REALTIME
    )
    assert select_engine(context, settings=replace(live_block, voice_engine="cascade")).engine is (
        Engine.CASCADE
    )
    assert engine_mode(replace(live_block, voice_engine="bogus")) is EngineMode.AUTO


def test_a_cascade_session_is_redirected_once_the_profile_is_live(tmp_path: Any) -> None:
    cascade = _context(engine="cascade", mode="A")
    pre_byok = _settings(
        providers_config=_providers_yaml(tmp_path, name="rt.yaml", api="realtime")
    )
    live_block = _settings(
        providers_config=_providers_yaml(tmp_path, name="live.yaml", api="live")
    )

    # Pre-BYOK catalogue: the legacy A↔B switch still means what it says.
    legacy = select_engine(cascade, settings=pre_byok)
    assert legacy.engine is Engine.CASCADE
    assert legacy.fallback is False

    # BYOK catalogue: the cascade is not selected any more (plan §0 decision 2).
    redirected = select_engine(cascade, settings=live_block)
    assert redirected.requested is Engine.CASCADE
    assert redirected.engine is Engine.LIVE
    assert "not selected any more" in redirected.reason

    forced = select_engine(cascade, settings=replace(live_block, voice_engine="live"))
    assert forced.engine is Engine.LIVE


def test_a_missing_key_degrades_to_the_cascade_with_a_reason(tmp_path: Any) -> None:
    settings = _settings(
        providers_config=_providers_yaml(tmp_path), openai_api_key=""
    )

    selection = select_engine(_context(), settings=settings)

    assert selection.requested is Engine.REALTIME
    assert selection.engine is Engine.CASCADE
    assert selection.degraded is True
    assert "OPENAI_API_KEY" in selection.reason


def test_build_pipeline_selects_the_live_pipeline(tmp_path: Any) -> None:
    settings = _settings(providers_config=_providers_yaml(tmp_path, name="live.yaml"))
    pre_byok = _settings(
        providers_config=_providers_yaml(tmp_path, name="rt.yaml", api="realtime")
    )
    context = _context()

    live = build_pipeline(
        context=context,
        transport=GatedTransport(),
        settings=settings,
        backend=FakeBackend(context),
        vad=FakeVAD(),
        realtime_api="live",
    )
    realtime = build_pipeline(
        context=context,
        transport=GatedTransport(),
        settings=settings,
        backend=FakeBackend(context),
        vad=FakeVAD(),
        realtime_api="realtime",
    )
    cascade = build_pipeline(
        context=_context(engine="cascade", mode="A"),
        transport=GatedTransport(),
        settings=pre_byok,
        backend=FakeBackend(context),
        vad=FakeVAD(),
        barge_in_vad=FakeVAD(),
        stt=_stt(),
        tts=_tts(),
        llm=_llm(),
        detector=_detector(),
    )
    redirected = build_pipeline(
        context=_context(engine="cascade", mode="A"),
        transport=GatedTransport(),
        settings=settings,
        backend=FakeBackend(context),
        vad=FakeVAD(),
    )

    assert isinstance(live, LiveVoicePipeline)
    assert live.engine == "live"
    assert isinstance(realtime, ModeBRealtimePipeline)
    assert isinstance(cascade, ModeACascadePipeline)
    assert isinstance(redirected, LiveVoicePipeline), "cascade is not selected under BYOK"


def test_build_pipeline_without_a_key_degrades_to_the_cascade(tmp_path: Any) -> None:
    settings = _settings(providers_config=_providers_yaml(tmp_path), openai_api_key="")
    context = _context(engine="realtime")

    pipeline = build_pipeline(
        context=context,
        transport=GatedTransport(),
        settings=settings,
        backend=FakeBackend(context),
        vad=FakeVAD(),
        barge_in_vad=FakeVAD(),
        stt=_stt(),
        tts=_tts(),
        llm=_llm(),
        detector=_detector(),
    )

    assert isinstance(pipeline, ModeACascadePipeline)


# --------------------------------------------------------------------------- #
# 7. Provider keys: backend BYOK store, per-process cache, never logged
# --------------------------------------------------------------------------- #
def _stt() -> Any:
    from tests.fakes import FakeSTT

    return FakeSTT()


def _tts() -> Any:
    from tests.fakes import FakeTTS

    return FakeTTS()


def _llm() -> Any:
    from tests.fakes import FakeLLM

    return FakeLLM()


def _detector() -> Any:
    from tests.fakes import FakeDetector

    return FakeDetector(0.9)


async def test_the_backend_keys_are_used_when_the_environment_has_none(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _settings(openai_api_key="", openrouter_api_key="")
    backend = FakeBackend(
        _context(),
        provider_keys={"openai": "sk-byok-openai", "openrouter": "sk-byok-openrouter"},
    )

    with caplog.at_level(logging.DEBUG, logger="voice_engine"):
        resolved = await resolve_provider_settings(settings, backend)

    assert resolved.openai_api_key == "sk-byok-openai"
    assert resolved.openrouter_api_key == "sk-byok-openrouter"
    assert backend.keys_calls == 1
    assert "sk-byok" not in caplog.text, "a key must never reach a log line"


async def test_environment_keys_win_and_skip_the_backend_call() -> None:
    settings = _settings(openai_api_key="sk-env-openai", openrouter_api_key="sk-env-openrouter")
    backend = FakeBackend(_context(), provider_keys={"openai": "sk-byok"})

    resolved = await resolve_provider_settings(settings, backend)

    assert resolved is settings
    assert backend.keys_calls == 0


async def test_a_key_outage_keeps_the_worker_settings(caplog: pytest.LogCaptureFixture) -> None:
    settings = _settings(openai_api_key="", openrouter_api_key="")
    backend = FakeBackend(_context(), fail_keys=True)

    with caplog.at_level(logging.WARNING, logger="voice_engine"):
        resolved = await resolve_provider_settings(settings, backend)

    assert resolved.openai_api_key == ""
    assert backend.keys_calls == 1
    assert "could not read the provider keys" in caplog.text


async def test_fetch_provider_keys_uses_the_internal_route_and_caches(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"keys": {"openai": "sk-cache-secret"}})

    client = BackendClient(
        base_url="http://backend:8000",
        service_token="service-token",
        timeout_s=1.0,
        transport=httpx.MockTransport(handler),
    )
    try:
        with caplog.at_level(logging.DEBUG, logger="voice_engine"):
            first = await client.fetch_provider_keys()
            second = await client.fetch_provider_keys()
            await client.fetch_provider_keys(use_cache=False)
    finally:
        await client.aclose()

    assert dict(first) == {"openai": "sk-cache-secret"}
    assert dict(second) == dict(first)
    assert len(calls) == 2, "the second call must be served by the process cache"
    assert calls[0].url.path == "/internal/providers/keys"
    assert calls[0].headers["x-service-token"] == "service-token"
    assert "provider keys fetched" in caplog.text, "the cache test must see the client logs"
    assert "sk-cache-secret" not in caplog.text, "a key must never reach a log line"


async def test_fetch_provider_keys_maps_auth_errors() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "nope"})

    client = BackendClient(
        base_url="http://backend:8000",
        service_token="service-token",
        timeout_s=1.0,
        transport=httpx.MockTransport(handler),
    )
    try:
        with pytest.raises(BackendAuthError):
            await client.fetch_provider_keys()
    finally:
        await client.aclose()


# --------------------------------------------------------------------------- #
# 8. Resilience, barge-in and the honest gaps
# --------------------------------------------------------------------------- #
async def test_barge_in_flushes_the_room_and_marks_the_interrupted_turn() -> None:
    script = [
        _started(),
        *_turn_steps(learner=LEARNER_ONE, answer=ANSWER_ONE),
        # The learner speaks again while the tutor audio is still playing: a new
        # local utterance starts, the room is flushed and the cut turn is marked.
        *_turn_steps(learner=LEARNER_TWO, answer=ANSWER_TWO),
        _closed(),
    ]
    pipeline, _socket, transport, _connector, backend = _pipeline(script)

    result = await pipeline.run()

    first, second = result.turns
    assert first.barge_in is True
    assert second.barge_in is False
    assert first.turn_index == 0 and second.turn_index == 1
    assert transport.clears == 1
    assert backend.turns[0][0]["barge_in"] is True
    assert pipeline.barge_ins == 1


async def test_a_server_turn_done_event_finishes_the_turn_early() -> None:
    script = [
        _started(),
        Feed(speech=30, silence=12),
        _input_delta(LEARNER_ONE),
        _output_delta(ANSWER_ONE),
        _audio_delta(),
        {"type": "session.output_audio.done"},
        _closed(),
    ]
    pipeline, _socket, _transport, _connector, backend = _pipeline(script)

    result = await pipeline.run()

    assert len(backend.turns) == 1
    assert len(result.turns) == 1
    assert result.turns[0].end_reason == "response_done"


async def test_session_events_and_provider_errors_are_tolerated() -> None:
    script = [
        _started(),
        {"type": "session.updated"},
        {"type": "session.paused"},
        {"type": "session.resumed"},
        {"type": "error", "error": {"code": "unknown_parameter", "message": "bad optional"}},
        *_turn_steps(learner=LEARNER_ONE, answer=ANSWER_ONE),
        _closed(),
    ]
    pipeline, _socket, _transport, _connector, backend = _pipeline(script)

    result = await pipeline.run()

    assert pipeline.errors == ("bad optional",)
    assert len(result.turns) == 1
    assert len(backend.turns) == 1


async def test_spans_measure_the_worker_side_and_leave_the_sp_run_empty() -> None:
    pipeline, _socket, _transport, _connector, _backend = _pipeline(_one_turn_script())

    result = await pipeline.run()

    spans = pipeline.spans
    assert spans.realtime_connect is not None and spans.realtime_connect >= 0
    assert spans.first_audio_delta is not None and spans.first_audio_delta >= 0
    assert spans.total is not None and spans.total >= spans.first_audio_delta
    assert spans.measured_from == ""
    assert spans.measured_from_todo == MEASURED_FROM_TODO
    assert "São Paulo" in MEASURED_FROM_TODO
    turn = result.turns[0]
    # The local VAD closes the utterance when its endpoint threshold is crossed
    # (EP_ENDPOINT_MIN_SILENCE_MS = 100 ms in these settings), which is the
    # worker-side eot of this engine.
    assert turn.spans.eot == pytest.approx(100.0)
    assert turn.spans.llm_ttft is not None
    assert turn.spans.stt is None and turn.spans.tts_ttfb is None


async def test_the_key_never_reaches_a_log_line_or_the_wire(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pipeline, socket, _transport, _connector, backend = _pipeline(_one_turn_script())

    with caplog.at_level(logging.DEBUG, logger="voice_engine"):
        await pipeline.run()

    assert KEY not in caplog.text
    assert KEY not in json.dumps(socket.sent)
    assert KEY not in json.dumps(backend.turns)
    assert KEY not in json.dumps(backend.usage)
