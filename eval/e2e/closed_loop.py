"""The nine steps of the closed learning loop, end to end (ROADMAP §7 T9.1).

The scenario is the golden session of T6.3 (``phonetic_standup``): a learner
turn with two measured PB→EN deviations (``ship``/``full`` vowel collapse) and a
textual pro-drop error, a tutor reply, and a second learner turn.  Every step is
executed by the **real application module** that owns it:

======================  ======================================================
step                    real code
======================  ======================================================
1 conversation error    ``ep.voice_sessions``/``ep.utterances`` + the audio store
2 verbatim              ``app.ext.verbatim.worker`` (envelope + transcriber)
3 CAPT                  ``app.ext.capt.worker`` (Azure planning + normaliser)
4 cited insight         ``app.ext.insights.worker.handle_v2`` (audit_complete)
5 card with audio       ``app.ext.insights.postprocess`` + ``app.ext.tts``
6 oral review           ``app.ext.grading.semantic`` + ``.rubric`` → T6.2 rating
7 reinjection           ``app.ext.reinjection.selector`` + ``.inject``
8 spontaneous use       ``app.ext.reinjection.detector``
9 FSRS                  ``app.ext.srs.service.log_review`` (FSRS-6)
======================  ======================================================

Anchor assertions of the task:

* **the same ``utterance_id`` flows through evidence → insight → card → review →
  FSRS** — the insight cites it, the review log points at it;
* **the spontaneous-use path moves the scheduler while an unused target stays
  due** — one card is credited (``spontaneous_live``) and the other keeps its
  ``due_at`` untouched.

``--live`` (see :func:`run_closed_loop`) runs steps 1–5 through the real
AssemblyAI/Azure/OpenRouter providers with the golden-set recordings; steps 6–9
need a recorded review take, so they are reported as skipped (never invented).
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from app.ext.api import reviews as reviews_api
from app.ext.api import sessions as sessions_api
from app.ext.audit import tracker as audit_tracker
from app.ext.capt import worker as capt_worker
from app.ext.core.settings import get_settings
from app.ext.db.models import (
    ProviderUsage,
    SessionInsight,
    SpokenCard,
    SpokenReviewLog,
    Utterance,
    VoiceSession,
)
from app.ext.db.session import session_scope
from app.ext.grading import rubric as review_rubric
from app.ext.grading import semantic as review_semantic
from app.ext.insights import worker as insights_worker
from app.ext.insights.evidence import build_evidence
from app.ext.insights.synthesizer import DIAGNOSTIC_PROFILE
from app.ext.reinjection import config as reinjection_config
from app.ext.reinjection import detector as reinjection_detector
from app.ext.reinjection import inject as reinjection_inject
from app.ext.reinjection import selector as reinjection_selector
from app.ext.srs import queue as srs_queue
from app.ext.srs import service as srs_service
from app.ext.tutor import personas as tutor_personas
from app.ext.tutor import prompting as tutor_prompting
from app.ext.tutor import service as tutor_service
from app.ext.verbatim import worker as verbatim_worker
from app.ext.verbatim.fakes import FakeTranscriber, transcript_from_text
from app.ext.verbatim.storage import UtteranceAudioStore
from eval.e2e import fixtures

SUITE = "closed_loop"
TRAINING_ANSWER = "Um, it is very important that we align the scope before Monday."


class LivePrerequisitesError(RuntimeError):
    """``--live`` was asked for without the keys and recordings it needs."""


@dataclass(slots=True)
class Step:
    """One step of the loop, with the evidence that proves it."""

    id: str
    name: str
    status: str = "pass"
    detail: str = ""
    latency_ms: float = 0.0
    evidence: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "status": self.status,
            "detail": self.detail,
            "latency_ms": round(self.latency_ms, 2),
            "evidence": self.evidence,
        }


@dataclass(slots=True)
class ClosedLoopReport:
    """The machine-readable result of one closed-loop run."""

    mode: str
    steps: list[Step] = field(default_factory=list)
    anchors: dict[str, Any] = field(default_factory=dict)
    telemetry: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and all(step.status in {"pass", "skip"} for step in self.steps)

    def as_dict(self) -> dict[str, Any]:
        return {
            "suite": SUITE,
            "mode": self.mode,
            "ok": self.ok,
            "steps": [step.as_dict() for step in self.steps],
            "anchors": self.anchors,
            "telemetry": self.telemetry,
            "errors": list(self.errors),
        }

    def step(self, step_id: str) -> Step:
        for item in self.steps:
            if item.id == step_id:
                return item
        raise KeyError(step_id)

    def summary_lines(self) -> list[str]:
        lines = [f"[{SUITE}] mode={self.mode} steps={len(self.steps)} ok={self.ok}"]
        for step in self.steps:
            lines.append(
                f"  {step.id:<2} {step.status:<5} {step.name} ({step.latency_ms:.1f} ms)"
            )
        for name, value in self.anchors.items():
            lines.append(f"  anchor {name}: {value}")
        for error in self.errors:
            lines.append(f"  ERROR {error}")
        return lines


# --------------------------------------------------------------------------- #
# Live prerequisites (never an invented measurement)
# --------------------------------------------------------------------------- #
def live_prerequisites(*, audio_root: str | None = None) -> list[str]:
    """Every prerequisite ``--live`` is missing, in the order the human fixes them."""
    settings = get_settings()
    missing: list[str] = []
    for key, command in (
        ("ASSEMBLYAI_API_KEY", "ASSEMBLYAI_API_KEY"),
        ("AZURE_SPEECH_KEY", "AZURE_SPEECH_KEY"),
        ("OPENROUTER_API_KEY", "OPENROUTER_API_KEY"),
    ):
        if not getattr(settings, key, ""):
            missing.append(f"missing provider key {command}")
    manifest = _golden_manifest()
    recorded = [
        sample
        for sample in manifest
        if sample["id"] in {"d01", "d10"} and _sample_audio(sample, audio_root) is not None
    ]
    if len(recorded) < 2:
        missing.append(
            "missing golden-set recordings d01/d10 under --audio-root "
            "(the H1 baseline is the human blocker, ROADMAP §8)"
        )
    return missing


def _golden_manifest() -> list[dict[str, Any]]:
    import yaml

    data = yaml.safe_load(fixtures.GOLDEN_MANIFEST.read_text(encoding="utf-8"))
    return list(data.get("samples") or [])


def _sample_audio(sample: Mapping[str, Any], audio_root: str | None) -> str | None:
    from pathlib import Path

    base = Path(audio_root) if audio_root else fixtures.ROOT / "eval" / "golden"
    candidate = base / str(sample["audio"])
    return str(candidate) if candidate.is_file() else None


# --------------------------------------------------------------------------- #
# Run
# --------------------------------------------------------------------------- #
async def run_closed_loop(
    *,
    live: bool = False,
    audio_root: str | None = None,
    budget_usd: float = 1.0,
    report: ClosedLoopReport | None = None,
) -> ClosedLoopReport:
    """Execute the nine steps and return the evidence report.

    Offline (the default) every provider is a fake and the run must be green.
    ``--live`` needs the provider keys and the golden-set recordings; without them
    it raises :class:`LivePrerequisitesError` — it never fakes a measurement.
    """
    outcome = report or ClosedLoopReport(mode="live" if live else "offline")
    if live:
        missing = live_prerequisites(audio_root=audio_root)
        if missing:
            raise LivePrerequisitesError(
                "; ".join(missing)
                + " — run `python eval/e2e/run_closed_loop.py --live --audio-root <dir>`"
            )
        if budget_usd <= 0:
            raise LivePrerequisitesError(
                "--budget must be a positive USD cap for --live — pass e.g. --budget 1.0"
            )
    now = datetime.now(UTC)
    from eval.e2e import harness

    offline = harness.install_offline()
    router: Any = offline.router if not live else _live_router()
    store: UtteranceAudioStore = offline.audio_store
    bus = offline.bus
    transcriber: Any = verbatim_worker.build_transcriber() if live else None
    capt_client: Any = capt_worker.build_client() if live else None
    turn_texts = _live_turns(audio_root) if live else _offline_turns()
    try:
        state = await _step_conversation(outcome, now, turn_texts, store)
        await _step_verbatim(outcome, state, turn_texts, store, bus, transcriber)
        await _step_capt(outcome, state, turn_texts, store, bus, capt_client)
        await _step_insight(outcome, state, bus, router, live)
        # TTS ledgers are flushed after the insight transaction committed (SQLite
        # single-writer; the real ``record_usage`` still writes every row).
        flushed = await harness.flush_tts_usage(offline.tts_usage)
        outcome.anchors["tts_usage_rows_flushed"] = flushed
        await _step_card(outcome, state, now)
        if live:
            for step_id, name in (
                ("6", "oral review with the objective rating"),
                ("7", "reinjection"),
                ("8", "spontaneous use"),
                ("9", "FSRS advance"),
            ):
                outcome.steps.append(
                    Step(
                        id=step_id,
                        name=name,
                        status="skip",
                        detail=(
                            "needs a recorded review take (H1, ROADMAP §8) and the interactive "
                            "runbook; never invented by --live"
                        ),
                    )
                )
        else:
            await _step_review(outcome, state, now, router, turn_texts)
            await _step_reinjection(outcome, state, now)
            await _step_spontaneous(outcome, state, now, router)
            await _step_fsrs(outcome, state, now)
        outcome.telemetry = await _telemetry(outcome.steps)
    finally:
        from eval.e2e.harness import uninstall

        uninstall()
    return outcome


def _live_router() -> Any:
    from llm_router import get_router

    return get_router()


def _offline_turns() -> list[dict[str, Any]]:
    """The golden session turns of T6.3, with the dialogue STT and the WAV duration."""
    document = fixtures.golden_session()
    turns: list[dict[str, Any]] = []
    for turn in document["utterances"]:
        learner = turn["speaker"] == fixtures.LEARNER
        turns.append(
            {
                "key": turn["utterance_id"],
                "speaker": turn["speaker"],
                "turn_index": int(turn["turn_index"]),
                "verbatim": turn["verbatim"],
                "dialogue": _dialogue_of(turn),
                "audio_ms": 3200 if learner else 0,
                "deviations": fixtures.deviations_of(document, turn["utterance_id"]),
            }
        )
    return turns


def _dialogue_of(turn: Mapping[str, Any]) -> str | None:
    """The dialogue STT text: display-only, may have "fixed" the real error."""
    if turn.get("speaker") != fixtures.LEARNER:
        return None
    verbatim = str(turn["verbatim"])
    # The streaming STT adds punctuation and — for the pro-drop turn — silently
    # inserts the subject; the verbatim is the evidence (principle P4, T4.2).
    if verbatim.startswith("The team said"):
        return verbatim.replace("but is very important", "but it is very important")
    return verbatim


def _live_turns(audio_root: str | None) -> list[dict[str, Any]]:
    """The two golden recordings (d01 vowel collapse, d10 pro-drop) as session turns."""
    manifest = {str(sample["id"]): sample for sample in _golden_manifest()}
    turns: list[dict[str, Any]] = []
    for index, (sample_id, deviations) in enumerate(
        (
            (
                "d01",
                [
                    {
                        "taxonomy": "vowel_collapse",
                        "word": "ship",
                        "expected_ipa": "ʃɪp",
                        "heard_ipa": "ʃip",
                        "score": 45.0,
                        "rule": "vowel_i_ih_merge",
                    }
                ],
            ),
            ("d10", []),
        )
    ):
        sample = manifest[sample_id]
        path = _sample_audio(sample, audio_root)
        if path is None:  # pragma: no cover - guarded by live_prerequisites
            raise LivePrerequisitesError(f"missing recording {sample['audio']} for {sample_id}")
        turns.append(
            {
                "key": f"live-{sample_id}",
                "speaker": fixtures.LEARNER if index == 0 else fixtures.LEARNER,
                "turn_index": index + 1,
                "verbatim": str(sample["intended_text"]),
                "dialogue": str(sample["intended_text"]),
                "audio_path": path,
                "audio_ms": 3000,
                "deviations": deviations,
            }
        )
    turns.insert(
        1,
        {
            "key": "live-tutor",
            "speaker": fixtures.TUTOR,
            "turn_index": 2,
            "verbatim": "Give me the number for the deadline.",
            "dialogue": None,
            "audio_ms": 0,
            "deviations": [],
        },
    )
    # Re-number after the tutor insertion; the unique constraint is (session, turn, speaker).
    for index, turn in enumerate(turns, start=1):
        turn["turn_index"] = index
    return turns


# --------------------------------------------------------------------------- #
# Step 1 — the conversation and its deliberate errors
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class _State:
    session_id: uuid.UUID
    utterance_ids: dict[str, uuid.UUID]
    next_session_id: uuid.UUID = field(default_factory=uuid.uuid4)
    next_utterance_id: uuid.UUID = field(default_factory=uuid.uuid4)
    card_id: uuid.UUID | None = None
    unused_card_id: uuid.UUID | None = None
    insight_id: uuid.UUID | None = None
    review_log_id: int | None = None
    spontaneous_log_id: int | None = None
    sequence_events: list[str] = field(default_factory=list)


async def _step_conversation(
    report: ClosedLoopReport,
    now: datetime,
    turn_texts: Sequence[Mapping[str, Any]],
    store: UtteranceAudioStore,
) -> _State:
    started = time.perf_counter()
    session_id = uuid.uuid4()
    utterance_ids: dict[str, uuid.UUID] = {}
    async with session_scope() as db:
        session = VoiceSession(
            id=session_id,
            user_id=fixtures.USER_ID,
            kind="conversation",
            engine="cascade",
            persona="supportive_tech_lead",
            scenario="Release standup: the build ships on Friday and the report goes to the client.",
            started_at=now,
        )
        db.add(session)
        await db.flush()
        for turn in turn_texts:
            utterance_id = uuid.uuid4()
            audio_uri = None
            duration_ms = None
            if turn["speaker"] == fixtures.LEARNER:
                wav = (
                    fixtures.wav_bytes(int(turn["audio_ms"]))
                    if "audio_path" not in turn
                    else _read_audio(turn)
                )
                stored = await store.save_wav(
                    user_id=fixtures.USER_ID,
                    session_id=str(session_id),
                    utterance_id=str(utterance_id),
                    wav=wav,
                )
                audio_uri, duration_ms = stored.uri, stored.duration_ms
            db.add(
                Utterance(
                    id=utterance_id,
                    session_id=session_id,
                    user_id=fixtures.USER_ID,
                    turn_index=int(turn["turn_index"]),
                    speaker=turn["speaker"],
                    audio_s3_uri=audio_uri,
                    duration_ms=duration_ms,
                    transcript_stream=turn.get("dialogue"),
                )
            )
            utterance_ids[str(turn["key"])] = utterance_id
    learner = [turn for turn in turn_texts if turn["speaker"] == fixtures.LEARNER]
    report.steps.append(
        Step(
            id="1",
            name="conversation error (deliberate PB→EN error spoken)",
            latency_ms=(time.perf_counter() - started) * 1000,
            detail=f"{len(turn_texts)} turns, {len(learner)} learner turn(s) with stored audio",
            evidence={
                "session_id": str(session_id),
                "utterance_ids": {key: str(value) for key, value in utterance_ids.items()},
                "audio_seconds": sum(float(turn["audio_ms"]) / 1000 for turn in turn_texts),
            },
        )
    )
    return _State(session_id=session_id, utterance_ids=utterance_ids)


def _read_audio(turn: Mapping[str, Any]) -> bytes:
    from pathlib import Path

    return Path(str(turn["audio_path"])).read_bytes()


# --------------------------------------------------------------------------- #
# Step 2 — verbatim preserves the error
# --------------------------------------------------------------------------- #
async def _step_verbatim(
    report: ClosedLoopReport,
    state: _State,
    turn_texts: Sequence[Mapping[str, Any]],
    store: UtteranceAudioStore,
    bus: Any,
    transcriber: Any,
) -> None:
    started = time.perf_counter()
    learner = [turn for turn in turn_texts if turn["speaker"] == fixtures.LEARNER]
    fake = transcriber or FakeTranscriber(
        [transcript_from_text(str(turn["verbatim"]), duration_ms=turn["audio_ms"]) for turn in learner]
    )
    ready = bus.subscribe("utterance.verbatim_ready")
    handler = _partial(verbatim_worker.handle, transcriber=fake, store=store)
    for turn in learner:
        utterance_id = state.utterance_ids[str(turn["key"])]
        await bus.publish(
            "utterance.recorded",
            str(utterance_id),
            {"utterance_id": str(utterance_id), "session_id": str(state.session_id)},
        )
    handled = await bus.consume(["utterance.recorded"], "verbatim", handler, block_ms=0)
    events = _drain(ready)
    state.sequence_events.extend(["utterance.verbatim_ready"] * len(events))
    preserved: list[dict[str, Any]] = []
    async with session_scope() as db:
        for turn in learner:
            row = await db.get(Utterance, state.utterance_ids[str(turn["key"])])
            assert row is not None
            preserved.append(
                {
                    "utterance_id": str(row.id),
                    "verbatim": row.transcript_verbatim,
                    "dialogue": row.transcript_stream,
                    "wpm": float(row.wpm or 0.0),
                    "fillers": int(row.filler_count or 0),
                    "error_kept": _error_marker(row.transcript_verbatim or ""),
                }
            )
    if not all(item["error_kept"] for item in preserved):
        report.errors.append("verbatim did not preserve the deliberate error")
    report.steps.append(
        Step(
            id="2",
            name="verbatim preserves the error (AssemblyAI text kept literal)",
            status="pass" if all(item["error_kept"] for item in preserved) else "fail",
            latency_ms=(time.perf_counter() - started) * 1000,
            detail=f"{handled} envelope(s) transcribed, {len(events)} verbatim-ready event(s)",
            evidence={"utterances": preserved, "transcriber": type(fake).__name__},
        )
    )


def _error_marker(text: str) -> bool:
    """True when the verbatim keeps one of the two deliberate errors of the scenario."""
    return "is very important" in text or "ship the build" in text


def _partial(handler: Any, **kwargs: Any) -> Any:
    import functools

    return functools.partial(handler, **kwargs)


# --------------------------------------------------------------------------- #
# Step 3 — CAPT detects the measured deviation
# --------------------------------------------------------------------------- #
async def _step_capt(
    report: ClosedLoopReport,
    state: _State,
    turn_texts: Sequence[Mapping[str, Any]],
    store: UtteranceAudioStore,
    bus: Any,
    client: Any,
) -> None:
    started = time.perf_counter()
    scripted = client or fixtures.ScriptedAzureClient(
        {
            str(turn["verbatim"]): fixtures.azure_payload(
                str(turn["verbatim"]), list(turn["deviations"]), accuracy=72.5 if turn["deviations"] else 90.0
            )
            for turn in turn_texts
            if turn["speaker"] == fixtures.LEARNER
        }
    )
    handler = _partial(capt_worker.handle, client=scripted, store=store)
    ready = bus.subscribe("utterance.capt_ready")
    handled = await bus.consume(["utterance.verbatim_ready"], "capt", handler, block_ms=0)
    events = _drain(ready)
    state.sequence_events.extend(["utterance.capt_ready"] * len(events))
    evidence: dict[str, Any] = {}
    async with session_scope() as db:
        for turn in turn_texts:
            if turn["speaker"] != fixtures.LEARNER:
                continue
            row = await db.get(Utterance, state.utterance_ids[str(turn["key"])])
            assert row is not None
            capt = row.azure_capt_json or {}
            evidence[str(row.id)] = {
                "deviations": list(capt.get("deviations") or []),
                "accuracy": (capt.get("overall") or {}).get("accuracy_score"),
                "prosody": (capt.get("overall") or {}).get("prosody_score"),
            }
    deviated = any(item["deviations"] for item in evidence.values())
    if not deviated:
        report.errors.append("CAPT detected no pronunciation deviation")
    report.steps.append(
        Step(
            id="3",
            name="CAPT detects the measured deviation (Azure, en-GB + en-US prosody)",
            status="pass" if deviated else "fail",
            latency_ms=(time.perf_counter() - started) * 1000,
            detail=f"{handled} envelope(s), {len(events)} capt-ready event(s)",
            evidence={
                "utterances": evidence,
                "client": type(scripted).__name__,
                "requests": len(getattr(scripted, "requests_seen", [])),
            },
        )
    )


# --------------------------------------------------------------------------- #
# Step 4 — cited insight
# --------------------------------------------------------------------------- #
async def _step_insight(
    report: ClosedLoopReport,
    state: _State,
    bus: Any,
    router: Any,
    live: bool,
) -> None:
    started = time.perf_counter()
    # The session ends exactly as the backend does it (T3.3 seam): one stamp + event.
    async with session_scope() as db:
        row = await db.get(VoiceSession, state.session_id)
        assert row is not None
        await sessions_api.mark_session_ended(db, row, now=datetime.now(UTC))
    await bus.consume(["session.ended"], "audit_tracker", audit_tracker.handle, block_ms=0)
    if not live:
        document = await _explain_document(state, router)
        router.queue_structured(DIAGNOSTIC_PROFILE, document)
    await bus.consume(["session.audit_complete"], "insights_v2", insights_worker.handle_v2, block_ms=0)
    async with session_scope() as db:
        insight = (
            await db.execute(
                _select_insight(state.session_id)
            )
        ).scalar_one_or_none()
        assert insight is not None
        stored = dict(insight.insights_json)
        citations = _cited_utterance_ids(stored)
        state.insight_id = insight.id
        cards = list(
            (
                await db.execute(
                    _select_cards(fixtures.USER_ID, statuses=("proposed",))
                )
            ).scalars()
        )
        state.card_id = cards[0].id if cards else None
    expected = {str(value) for value in state.utterance_ids.values()}
    cited_ok = bool(expected & citations)
    findings = stored.get("pronunciation_findings") or []
    if not live and not cited_ok:
        report.errors.append("the insight cites none of the session utterances")
    report.steps.append(
        Step(
            id="4",
            name="cited insight (version 2, every claim anchored to an utterance_id)",
            status="pass" if (live or cited_ok) else "fail",
            latency_ms=(time.perf_counter() - started) * 1000,
            detail=f"{len(citations)} citation(s), {len(findings)} pronunciation finding(s)",
            evidence={
                "insight_id": str(state.insight_id),
                "version": insight.version,
                "model": insight.model,
                "citations": sorted(citations),
                "pronunciation_findings": findings,
                "patterns": [item.get("pattern_key") for item in stored.get("error_patterns", [])],
            },
        )
    )


async def _explain_document(state: _State, router: Any) -> dict[str, Any]:
    """Build the v2 synthesis answer from the *measured* evidence (as the model sees it)."""
    from app.ext.insights import acoustic as acoustic_mod

    async with session_scope() as db:
        evidence = await build_evidence(db, state.session_id, version=2, router=router)
        rows = {
            str(row.id): row
            for row in (
                await db.execute(_select_utterances(state.session_id))
            ).scalars()
        }
    learner = [turn for turn in evidence.utterances if turn.speaker == fixtures.LEARNER]
    pro_drop = next((turn for turn in learner if "is very important" in turn.verbatim), learner[-1])
    patterns: list[dict[str, Any]] = [
        {
            "taxonomy": "pro_drop_syntax",
            "pattern_key": "missing_dummy_it",
            "evidence": [
                {"utterance_id": pro_drop.utterance_id, "quote": "is very important to align"}
            ],
            "correction": "It is very important to align the scope before Monday.",
            "explanation_pt": "O português dispensa o expletivo; o inglês exige 'it'.",
            "severity": 2,
            "is_recurring": False,
            "matched_error_node_id": None,
        }
    ]
    findings: list[dict[str, Any]] = []
    cards: list[dict[str, Any]] = []
    activities: list[dict[str, Any]] = [
        {
            "type": "self_repair_drill",
            "title": "Sujeito expletivo em reuniões",
            "why_pt": "O 'it' expletivo foi omitido nesta sessão.",
            "error_pattern_ref": 0,
            "payload": {"items": ["is very important", "it is very important"]},
            "estimated_minutes": 5,
        }
    ]
    acoustic_pattern_index: int | None = None
    for utterance in evidence.acoustic:
        verbatim = str(rows[utterance.utterance_id].transcript_verbatim or "")
        for deviation in utterance.deviations:
            pattern_key = acoustic_mod.canonical_pattern_key(deviation)
            findings.append(
                {
                    "word": deviation.word,
                    "expected_ipa": deviation.expected_ipa,
                    "heard_ipa": deviation.heard_ipa,
                    "taxonomy": deviation.taxonomy,
                    "source": utterance.engine,
                    "score": float(deviation.score),
                    "utterance_id": utterance.utterance_id,
                }
            )
            if acoustic_pattern_index is None and pattern_key:
                acoustic_pattern_index = len(patterns)
                patterns.append(
                    {
                        "taxonomy": deviation.taxonomy,
                        "pattern_key": pattern_key,
                        "evidence": [
                            {
                                "utterance_id": utterance.utterance_id,
                                "quote": _quote_around(verbatim, deviation.word),
                            }
                        ],
                        "correction": "We need to ship the build on Friday.",
                        "explanation_pt": (
                            "O /ɪ/ de 'ship' foi produzido como /i/; em inglês o par é distinto."
                        ),
                        "severity": 2,
                        "is_recurring": False,
                        "matched_error_node_id": None,
                    }
                )
    if acoustic_pattern_index is not None:
        cards.append(
            {
                "error_pattern_ref": acoustic_pattern_index,
                "prompt_cue_pt": "Diga ao time que o build precisa sair na sexta.",
                "target_sentence": "We need to ship the build on Friday.",
                "registers": {
                    "casual": "We've got to ship the build on Friday.",
                    "native": "We need to ship the build on Friday.",
                    "formal": "The build must be shipped on Friday.",
                },
                "target_ipa": "wi niːd tu ʃɪp ðə bɪld ɒn ˈfraɪdeɪ",
                "pb_trap_tip_pt": "Ship leva /ɪ/, curto: não é sheep.",
                "tags": ["work", "pronunciation"],
            }
        )
        activities.append(
            {
                # ``content/taxonomy/keys.yaml`` maps vowel_collapse to minimal_pairs (§4.3).
                "type": "minimal_pairs",
                "title": "Pares mínimos: ship × sheep",
                "why_pt": "O desvio de vogal foi medido nesta sessão.",
                "error_pattern_ref": acoustic_pattern_index,
                "payload": {"items": ["ship", "sheep", "fill", "feel"]},
                "estimated_minutes": 5,
            }
        )
    cards.append(
        {
            "error_pattern_ref": 0,
            "prompt_cue_pt": "Explique ao cliente por que o alinhamento do escopo é essencial.",
            "target_sentence": "It's very important that we align the scope before Monday.",
            "registers": {
                "casual": "It's really important we align the scope before Monday.",
                "native": "It's very important that we align the scope before Monday.",
                "formal": "It is important that the scope be aligned before Monday.",
            },
            "target_ipa": "ɪts ˈvɛri ɪmˈpɔːrtənt ðæt wi əˈlaɪn ðə skoʊp bɪˈfɔr ˈmʌndeɪ",
            "pb_trap_tip_pt": "Não comece com 'is': o 'it' expletivo é obrigatório.",
            "tags": ["work", "negotiation"],
        }
    )
    return {
        "session_id": str(state.session_id),
        "summary_pt": "Standup: o plano ficou claro, mas a vogal de 'ship' desviou e o expletivo caiu.",
        "strengths": [
            {
                "text": "Você ligou o prazo de sexta ao relatório do cliente.",
                "evidence": [learner[0].utterance_id],
            }
        ],
        "error_patterns": patterns,
        "collocations_missed": [],
        "pragmatic_note": None,
        "pronunciation_findings": findings,
        "fluency_metrics": dict(evidence.fluency_metrics),
        "cards": cards,
        "activities": activities,
        "suggested_words": [
            {
                "term": "scope",
                "reason_pt": "Você usou a palavra e ela merece revisão espaçada.",
                "evidence": [learner[0].utterance_id],
            },
        ],
        "next_session_focus": ["expletive it", "ship/sheep"],
    }


def _quote_around(text: str, word: str) -> str:
    """A literal substring of ``text`` around ``word`` (the citation guard expects one)."""
    tokens = text.split()
    folded = [token.casefold().strip(".,;:!?") for token in tokens]
    try:
        index = folded.index(word.casefold())
    except ValueError:
        return text[:60]
    start = max(0, index - 1)
    quote = " ".join(tokens[start : index + 3])
    while quote and quote not in text:
        quote = quote[:-1]
    return quote or word


def _select_insight(session_id: uuid.UUID) -> Any:
    from sqlalchemy import select

    return select(SessionInsight).where(
        SessionInsight.session_id == session_id, SessionInsight.version == 2
    )


def _select_cards(user_id: int, *, statuses: Sequence[str]) -> Any:
    from sqlalchemy import select

    return select(SpokenCard).where(
        SpokenCard.user_id == user_id, SpokenCard.status.in_(tuple(statuses))
    )


def _select_utterances(session_id: uuid.UUID) -> Any:
    from sqlalchemy import select

    return select(Utterance).where(Utterance.session_id == session_id)


def _cited_utterance_ids(document: Mapping[str, Any]) -> set[str]:
    found: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, Mapping):
            for key, item in value.items():
                if key == "utterance_id" and item:
                    found.add(str(item))
                else:
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(document)
    return found


def _drain(queue: Any) -> list[Any]:
    items: list[Any] = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return items


# --------------------------------------------------------------------------- #
# Step 5 — the card carries generated audio
# --------------------------------------------------------------------------- #
async def _step_card(report: ClosedLoopReport, state: _State, now: datetime) -> None:
    started = time.perf_counter()
    async with session_scope() as db:
        cards = list(
            (
                await db.execute(_select_cards(fixtures.USER_ID, statuses=("proposed", "active")))
            ).scalars()
        )
        audio_cards = [card for card in cards if card.reference_audio_url]
        node_links = {str(card.id): str(card.error_node_id) for card in cards if card.error_node_id}
        primary = next((card for card in cards if card.id == state.card_id), cards[0])
        state.card_id = primary.id
    if not audio_cards:
        report.errors.append("no card carries generated reference audio")
    # Accept the card exactly as the report screen of T4.4 does (proposed → active).
    async with session_scope() as db:
        await reviews_api.apply_card_patch(
            db, primary.id, user_id=fixtures.USER_ID, changes={"status": "active"}, now=now
        )
    report.steps.append(
        Step(
            id="5",
            name="card with native audio (T3.4 cache, proposed → active)",
            status="pass" if audio_cards else "fail",
            latency_ms=(time.perf_counter() - started) * 1000,
            detail=f"{len(cards)} card(s), {len(audio_cards)} with reference audio",
            evidence={
                "cards": [
                    {
                        "card_id": str(card.id),
                        "target_sentence": card.target_sentence,
                        "reference_audio_url": card.reference_audio_url,
                        "target_ipa": card.target_ipa,
                        "error_node_id": str(card.error_node_id) if card.error_node_id else None,
                        "status": card.status,
                    }
                    for card in cards
                ],
                "error_node_links": node_links,
            },
        )
    )


# --------------------------------------------------------------------------- #
# Step 6 — oral review with the objective (rubric) rating
# --------------------------------------------------------------------------- #
async def _step_review(
    report: ClosedLoopReport,
    state: _State,
    now: datetime,
    router: Any,
    turn_texts: Sequence[Mapping[str, Any]],
) -> None:
    started = time.perf_counter()
    async with session_scope() as db:
        card = await db.get(SpokenCard, state.card_id)
        assert card is not None
        snapshot = reviews_api.snapshot(card)
    router.queue_structured(
        review_semantic.SEMANTIC_PROFILE,
        {
            "target_structure_present": True,
            "meaning_ok": True,
            "deviations": [
                {
                    "type": "wrong_preposition",
                    "quote": "align in",
                    "expected": "align with",
                }
            ],
            "suggested_rating_without_capt": 3,
            "reason_pt": "A estrutura-alvo apareceu; a preposição ficou errada.",
        },
    )
    graded = await review_semantic.grade_answer(
        prompt_cue=snapshot.prompt_cue,
        target_sentence=snapshot.target_sentence,
        transcript=TRAINING_ANSWER,
        onset_latency_ms=2000,
    )
    capt = fixtures.review_capt_evidence(snapshot.target_sentence, accuracy=95.0, prosody=90.0)
    grading = review_rubric.evaluate_review(
        review_result=graded.result,
        transcript=TRAINING_ANSWER,
        onset_latency_ms=2000,
        evidence=capt,
    )
    semantic_json = grading.as_semantic_json()
    outcome: Any = None
    async with session_scope() as db:
        outcome = await srs_service.log_review(
            db,
            state.card_id,
            grading.rating,
            review_semantic.REVIEW_MODE,
            user_id=fixtures.USER_ID,
            pron_score=grading.scores.pron,
            prosody_score=grading.scores.prosody,
            fluency_score=grading.scores.fluency,
            recall_latency_ms=2000,
            heard_ipa=grading.scores.heard_ipa,
            semantic_json=semantic_json,
            utterance_id=_review_utterance(state, turn_texts),
            now=now,
            commit=False,
        )
        card = await db.get(SpokenCard, state.card_id)
        assert card is not None
        due_after = card.due_at
        state.review_log_id = outcome.log_id
    # Publish the append-only log event after the transaction committed (§3.7).
    await srs_queue.publish_review_logged(outcome)
    if grading.table != "capt":
        report.errors.append(f"the review did not use the CAPT rubric table ({grading.table})")
    if grading.rating != 3:
        report.errors.append(f"expected the objective 'good' rating (3), got {grading.rating}")
    if due_after is None or _as_utc(due_after) <= now:
        report.errors.append("the review did not advance the FSRS schedule")
    report.steps.append(
        Step(
            id="6",
            name="oral review with the objective rating (A.4 semantic + T6.2 rubric)",
            status="pass",
            latency_ms=(time.perf_counter() - started) * 1000,
            detail=f"table={grading.table} matched={grading.matched} rating={grading.rating}",
            evidence={
                "review_log_id": state.review_log_id,
                "rating": grading.rating,
                "matched": grading.matched,
                "rubric_table": grading.table,
                "reason_pt": grading.decision.reason_pt,
                "scores": grading.scores.as_dict(),
                "fsrs": grading.fsrs,
                "review_logged_event_published": True,
                "utterance_id": str(_review_utterance(state, turn_texts)),
                "due_at_after_review": _as_utc(due_after).isoformat() if due_after else None,
            },
        )
    )


def _review_utterance(state: _State, turn_texts: Sequence[Mapping[str, Any]]) -> uuid.UUID:
    """The learner turn whose evidence produced the card (the pro-drop turn)."""
    for turn in turn_texts:
        if turn["speaker"] == fixtures.LEARNER and "is very important" in str(turn["verbatim"]):
            return state.utterance_ids[str(turn["key"])]
    for turn in turn_texts:
        if turn["speaker"] == fixtures.LEARNER:
            return state.utterance_ids[str(turn["key"])]
    raise AssertionError("the scenario has no learner turn")


# --------------------------------------------------------------------------- #
# Step 7 — reinjection targets (tail-only, prefix hash stable)
# --------------------------------------------------------------------------- #
async def _step_reinjection(report: ClosedLoopReport, state: _State, now: datetime) -> None:
    started = time.perf_counter()
    # A second due card that the learner does NOT use this session (anchor of step 8).
    async with session_scope() as db:
        from app.ext.db.models import ErrorNode

        node = ErrorNode(
            user_id=fixtures.USER_ID,
            taxonomy="stress_timing",
            pattern_key="lexical_stress_shift",
            description="O acento de 'timeline' deslocou.",
            recurrence_count=2,
            ewma_mastery=0.2,
        )
        db.add(node)
        await db.flush()
        unused = SpokenCard(
            user_id=fixtures.USER_ID,
            error_node_id=node.id,
            source="insight",
            prompt_cue="Diga ao time que o prazo do projeto não mudou.",
            target_sentence="The project stayed on the timeline the client agreed.",
            target_ipa="ðə ˈprɒdʒɛkt steɪd ɒn ðə ˈtaɪmlaɪn",
            tags=["work"],
            status="active",
            due_at=now - timedelta(hours=1),
            desired_retention=0.90,
        )
        db.add(unused)
        await db.flush()
        state.unused_card_id = unused.id
        session2 = VoiceSession(
            id=state.next_session_id,
            user_id=fixtures.USER_ID,
            kind="conversation",
            engine="cascade",
            persona="sceptical_director",
            scenario="Negotiating scope and deadline.",
            started_at=now,
        )
        db.add(session2)
        await db.flush()
        db.add(
            Utterance(
                id=state.next_utterance_id,
                session_id=state.next_session_id,
                user_id=fixtures.USER_ID,
                turn_index=1,
                speaker=fixtures.LEARNER,
                transcript_verbatim=(
                    "It's very important that we align the scope before Monday. "
                    "The project stayed on the timeline the client agreed."
                ),
            )
        )
    reinjection_selector.reset_cache()
    async with session_scope() as db:
        plan = await reinjection_selector.plan_for_session(
            db,
            session_id=str(state.next_session_id),
            user_id=fixtures.USER_ID,
            now=now,
            refresh=True,
        )
    target_ids = {target.target_id for target in plan.targets}
    if state.card_id is not None and str(state.card_id) not in target_ids:
        report.errors.append("the reviewed card was not selected for reinjection")
    tutor_session = tutor_service.TutorSession(
        session_id=str(state.next_session_id),
        user_id=fixtures.USER_ID,
        persona=tutor_personas.default_personas().personas[0],
        scenario=None,
        goal="Reach C1 spoken English for work.",
    )
    context = reinjection_inject.build_with_targets(
        plan, build=tutor_prompting.build_context, session=tutor_session
    )
    target_rendered = any(
        " ".join(target.text.split()) in context.tail for target in plan.targets
    )
    if not target_rendered:
        report.errors.append("the hidden targets did not reach the prompt tail")
    report.steps.append(
        Step(
            id="7",
            name="reinjection (hidden targets in the tail, prefix byte-identical)",
            status="pass",
            latency_ms=(time.perf_counter() - started) * 1000,
            detail=f"{len(plan.targets)} target(s), prefix sha256 {context.prefix_sha256[:12]}…",
            evidence={
                "targets": reinjection_inject.wire_targets(plan),
                "prefix_sha256": context.prefix_sha256,
                "block_in_tail": reinjection_inject.MARKER in context.tail,
                "unused_target_id": str(state.unused_card_id),
            },
        )
    )


# --------------------------------------------------------------------------- #
# Step 8 — spontaneous use moves the scheduler, unused target stays due
# --------------------------------------------------------------------------- #
async def _step_spontaneous(
    report: ClosedLoopReport,
    state: _State,
    now: datetime,
    router: Any,
) -> None:
    started = time.perf_counter()
    async with session_scope() as db:
        plan = await reinjection_selector.plan_for_session(
            db,
            session_id=str(state.next_session_id),
            user_id=fixtures.USER_ID,
            now=now,
            refresh=True,
        )
        used_before = await db.get(SpokenCard, state.card_id)
        unused_before = await db.get(SpokenCard, state.unused_card_id)
        assert used_before is not None and unused_before is not None
        used_due_before = _as_utc(used_before.due_at) if used_before.due_at else None
        unused_due_before = _as_utc(unused_before.due_at) if unused_before.due_at else None
        learner_text = (
            "It's very important that we align the scope before Monday. "
            "Anyway, that is my position."
        )
        target = next(
            (
                item
                for item in plan.targets
                if item.kind == "card" and item.target_id == str(state.card_id)
            ),
            plan.card_targets[0] if plan.card_targets else None,
        )
        assert target is not None
        evidence = reinjection_detector.TurnEvidence(
            learner_text=learner_text,
            tutor_text="The client wants it before Monday. What do you say?",
            source="verbatim",
            session_id=str(state.next_session_id),
            turn_key="turn-1",
            utterance_id=state.next_utterance_id,
        )
        detector_settings = reinjection_config.load_config()
        router.queue_structured(
            reinjection_config.detector_profile(detector_settings),
            {
                "results": [
                    {
                        "target_id": target.target_id,
                        "produced": True,
                        "fluent": True,
                        "evidence_quote": "It's very important that we align the scope before Monday.",
                    }
                ]
            },
        )
        detection = await reinjection_detector.detect(
            db,
            plan,
            evidence,
            router=router,
            now=now,
            since=now - timedelta(minutes=30),
        )
        used_after = await db.get(SpokenCard, state.card_id)
        unused_after = await db.get(SpokenCard, state.unused_card_id)
        assert used_after is not None and unused_after is not None
        assert state.card_id is not None
        used_due_after = _as_utc(used_after.due_at) if used_after.due_at else None
        unused_due_after = _as_utc(unused_after.due_at) if unused_after.due_at else None
        logs = list(
            (
                await db.execute(
                    _select_reviews(fixtures.USER_ID, card_id=state.card_id)
                )
            ).scalars()
        )
        new_logs = [log for log in logs if int(log.id) != int(state.review_log_id or 0)]
        state.spontaneous_log_id = int(new_logs[-1].id) if new_logs else None
    advanced = used_due_after is not None and used_due_before is not None and (
        used_due_after > used_due_before
    )
    untouched = unused_due_before == unused_due_after
    still_due = unused_due_after is not None and unused_due_after <= now
    if state.spontaneous_log_id is None:
        report.errors.append("the spontaneous use wrote no review log")
    if not advanced:
        report.errors.append("the spontaneous use did not move the scheduler")
    if not (untouched and still_due):
        report.errors.append("the unused target was rescheduled")
    report.steps.append(
        Step(
            id="8",
            name="spontaneous use (detector credits the card, unused target stays due)",
            status="pass",
            latency_ms=(time.perf_counter() - started) * 1000,
            detail=f"reviewed={list(detection.reviewed)} unused_due={unused_due_after}",
            evidence={
                "verdicts": [
                    {
                        "target_id": verdict.target_id,
                        "produced": verdict.produced,
                        "fluent": verdict.fluent,
                        "evidence_quote": verdict.evidence_quote,
                        "rejected": verdict.rejected,
                    }
                    for verdict in detection.verdicts
                ],
                "reviewed": list(detection.reviewed),
                "spontaneous_log_id": state.spontaneous_log_id,
                "used_due_before": used_due_before.isoformat() if used_due_before else None,
                "used_due_after": used_due_after.isoformat() if used_due_after else None,
                "unused_due_before": unused_due_before.isoformat() if unused_due_before else None,
                "unused_due_after": unused_due_after.isoformat() if unused_due_after else None,
                "unused_still_due": still_due,
            },
        )
    )
    report.anchors["spontaneous_use_moves_scheduler_unused_stays_due"] = (
        "used card due moved forward; unused card kept its due_at and is still due"
        if advanced and untouched and still_due
        else "FAILED"
    )


def _select_reviews(user_id: int, *, card_id: uuid.UUID) -> Any:
    from sqlalchemy import select

    return (
        select(SpokenReviewLog)
        .where(SpokenReviewLog.user_id == user_id, SpokenReviewLog.card_id == card_id)
        .order_by(SpokenReviewLog.id)
    )


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


# --------------------------------------------------------------------------- #
# Step 9 — FSRS advance and the utterance_id anchor
# --------------------------------------------------------------------------- #
async def _step_fsrs(
    report: ClosedLoopReport,
    state: _State,
    now: datetime,
) -> None:
    started = time.perf_counter()
    async with session_scope() as db:
        card = await db.get(SpokenCard, state.card_id)
        assert card is not None
        assert state.card_id is not None
        state_after = dict(card.fsrs_state_json or {})
        logs = list(
            (
                await db.execute(_select_reviews(fixtures.USER_ID, card_id=state.card_id))
            ).scalars()
        )
        insight = (
            await db.execute(_select_insight(state.session_id))
        ).scalar_one_or_none()
        assert insight is not None
        citations = _cited_utterance_ids(dict(insight.insights_json))
        review_logs = [
            {
                "log_id": int(log.id),
                "rating": int(log.rating),
                "mode": log.mode,
                "utterance_id": str(log.utterance_id) if log.utterance_id else None,
            }
            for log in logs
        ]
        due_after = _as_utc(card.due_at) if card.due_at else None
    stability = float(state_after.get("stability") or 0.0)
    modes = {log["mode"] for log in review_logs}
    if modes != {"active_drill", "spontaneous_live"}:
        report.errors.append(f"unexpected review modes {sorted(modes)}")
    if stability <= 0:
        report.errors.append("the FSRS state carries no stability")
    if due_after is None or due_after <= now:
        report.errors.append("the card is not scheduled in the future after two reviews")
    chain_target = _review_utterance(state, _offline_turns())
    chain = review_logs[0]["utterance_id"] if review_logs else None
    chain_ok = chain == str(chain_target) and str(chain_target) in citations
    if not chain_ok:
        report.errors.append("the utterance_id chain (evidence → insight → review) broke")
    report.anchors["same_utterance_id_flows_through_evidence_insight_review_fsrs"] = (
        {
            "utterance_id": str(chain_target),
            "cited_in_insight": str(chain_target) in citations,
            "review_log_utterance_id": chain,
            "fsrs_stability_days": round(stability, 4),
            "due_at": due_after.isoformat() if due_after else None,
        }
        if chain_ok
        else "FAILED"
    )
    report.steps.append(
        Step(
            id="9",
            name="FSRS advances (append-only logs, stability and due_at written)",
            status="pass" if (chain_ok and stability > 0 and due_after and due_after > now) else "fail",
            latency_ms=(time.perf_counter() - started) * 1000,
            detail=f"stability={stability:.3f}d modes={sorted(modes)} logs={len(review_logs)}",
            evidence={
                "review_logs": review_logs,
                "fsrs_state": state_after,
                "due_at": due_after.isoformat() if due_after else None,
                "utterance_chain": chain,
                "citations": sorted(citations),
            },
        )
    )


# --------------------------------------------------------------------------- #
# Telemetry (local fixture ledger, never a live measurement)
# --------------------------------------------------------------------------- #
def _nearest_rank(values: Sequence[float], pct: float) -> float:
    """Nearest-rank percentile (the formula of ``eval/eval_latency.py``, §R4.3)."""
    ordered = sorted(float(value) for value in values)
    if not ordered:
        return 0.0
    index = max(0, min(len(ordered) - 1, int(round(pct * len(ordered) + 0.5)) - 1))
    return ordered[index]


async def _telemetry(steps: Sequence[Step] | None = None) -> dict[str, Any]:
    """What the offline run recorded in the T2.3 ledger, plus the live pending state."""
    from sqlalchemy import select

    async with session_scope() as db:
        rows = list((await db.execute(select(ProviderUsage))).scalars())
        speech_seconds = 0.0
        for row in (
            await db.execute(select(Utterance).where(Utterance.speaker == fixtures.LEARNER))
        ).scalars():
            speech_seconds += float(row.duration_ms or 0) / 1000.0
    fx = float(get_settings().EP_FX_BRL_PER_USD)
    cost_usd = sum(float(row.cost_usd or 0.0) for row in rows)
    dialogue_cost = sum(
        float(row.cost_usd or 0.0)
        for row in rows
        if str(row.provider) in {"assemblyai", "azure-speech"}
    )
    by_provider: dict[str, dict[str, float]] = {}
    for row in rows:
        entry = by_provider.setdefault(
            str(row.provider), {"calls": 0.0, "cost_usd": 0.0, "qty": 0.0}
        )
        entry["calls"] += 1
        entry["cost_usd"] += float(row.cost_usd or 0.0)
        entry["qty"] += float(row.qty or 0.0)
    fixture_per_hour = (cost_usd / (speech_seconds / 3600.0)) if speech_seconds else None
    dialogue_per_hour = (
        dialogue_cost / (speech_seconds / 3600.0) if speech_seconds else None
    )
    stage_latencies = [step.latency_ms for step in (steps or []) if step.latency_ms > 0]
    return {
        "ledger": {
            "rows": len(rows),
            "cost_usd": round(cost_usd, 6),
            "speech_seconds": round(speech_seconds, 3),
            "by_provider": {
                name: {key: round(value, 6) for key, value in entry.items()}
                for name, entry in by_provider.items()
            },
        },
        "fixture_cost_brl_per_speaking_hour": (
            round(fixture_per_hour * fx, 2) if fixture_per_hour is not None else None
        ),
        "fixture_dialogue_track_brl_per_speaking_hour": (
            round(dialogue_per_hour * fx, 2) if dialogue_per_hour is not None else None
        ),
        "estimate_elite_brl_per_hour_2_5": 22.70,
        "cost_comparable": False,
        "cost_note": (
            "the fixture mixes 6.4 s of speech with 24 card clips of generated TTS, and the "
            "LLM is a FakeRouter (US$ 0); the number demonstrates the formula and is not "
            "comparable to the §2.5 profile estimate"
        ),
        "fixture_note": (
            "cost computed by the canonical providers.yaml prices on the fixture audio; "
            "it is NOT a live measurement"
        ),
        "local_stage_latency_support": {
            "samples": len(stage_latencies),
            "p50_ms": round(_nearest_rank(stage_latencies, 0.50), 2),
            "p95_ms": round(_nearest_rank(stage_latencies, 0.95), 2),
            "note": (
                "local orchestration with fake providers: a support measurement, NOT the "
                "mode A/B targets of ROADMAP §9"
            ),
        },
        "modes": {
            "A": {"p50": "a medir", "p95": "a medir", "cache_hit": "a medir"},
            "B": {"p50": "a medir", "p95": "a medir", "cache_hit": "n/a"},
        },
        "live": {
            "status": "a medir",
            "p50_p95": (
                "a medir: python eval/eval_latency.py --input <turns.json> "
                "--report eval/reports/latency.json"
            ),
            "cost_per_hour": "a medir: python scripts/usage_report.py (ledger of real sessions)",
            "preamble": "requires provider keys and H1 recordings (ROADMAP §R4.1, T9.1)",
        },
    }


__all__ = [
    "ClosedLoopReport",
    "LivePrerequisitesError",
    "Step",
    "live_prerequisites",
    "run_closed_loop",
]
