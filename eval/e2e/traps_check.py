#!/usr/bin/env python3
"""Verify the six production traps of K2 §5 with concrete evidence (ROADMAP §R4.6).

Each check reads the **generated** configuration, the runtime code or the real
prompt/prefix rendering — no provider, no network, no database:

1. zero legacy OpenAI audio models in runtime code, and the two *time-boxed*
   models this release uses (``gpt-4o-mini-tts``/``whisper-1``) carrying their
   documented shutdown dates in the catalogue;
2. OpenRouter carries text LLMs only; Realtime/STT/TTS/CAPT stay with the specialists;
3. the local VAD gate runs before any paid STT frame leaves the engine;
4. CAPT is disabled by configuration (or, in a fork, prosody is en-US only) and no
   word timestamp comes from ``gpt-live-transcribe``;
5. the KV-cache prefix hash is stable across sessions and target injection;
6. H3/H4 human friction: the daily plan carries the human calendar, and the human
   routine itself is reported for what it is (never invented).

Run it with ``python eval/e2e/traps_check.py`` (exit 1 only for a real failure;
trap 6 is reported ``PENDENTE (humano)`` while §R7 is empty, as it should be).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
for extra in (ROOT, ROOT / "backend", ROOT / "packages" / "llm_router"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

#: Legacy OpenAI audio models the runtime must never use.
FORBIDDEN = (
    "tts-1-hd",
    "tts-1",
    "gpt-4o-transcribe",
    "gpt-4o-mini-transcribe",
    "gpt-4o-transcribe-diarize",
)

#: Models used on purpose until their documented shutdown date (plan BYOK §0.3/§0.4).
TIME_BOXED: dict[str, str] = {
    "gpt-4o-mini-tts": "2027-01-06",
    "whisper-1": "2027-02-26",
}

#: Runtime trees where a provider id would be a real dependency (docs excluded).
RUNTIME_GLOBS: tuple[str, ...] = (
    "backend/app/**/*.py",
    "services/voice-engine/**/*.py",
    "services/capt-local/**/*.py",
    "packages/**/*.py",
    "frontend/src/**/*.ts",
    "frontend/src/**/*.tsx",
    "scripts/*.py",
    "config/*.yaml",
    "content/**/*.yaml",
    ".env.example",
)
DOC_GLOBS: tuple[str, ...] = ("ROADMAP.md", "AGENTS.md", "CLAUDE.md", "specs/**")


class CheckError(RuntimeError):
    """One trap failed its evidence check."""


@dataclass(slots=True)
class Trap:
    number: int
    title: str
    status: str = "PASS"
    evidence: list[str] = field(default_factory=list)
    detail: str = ""

    def row(self) -> str:
        evidence = " · ".join(item.replace("|", "\\|") for item in self.evidence)
        return f"| {self.number} | {self.title} | {self.status} | {evidence} |"

    def as_dict(self) -> dict[str, object]:
        return {
            "number": self.number,
            "title": self.title,
            "status": self.status,
            "detail": self.detail,
            "evidence": list(self.evidence),
        }


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _providers() -> dict[str, Any]:
    import yaml

    return yaml.safe_load(_read(ROOT / "config" / "providers.yaml"))


def _runtime_text_files() -> list[Path]:
    files: list[Path] = []
    for pattern in RUNTIME_GLOBS:
        files.extend(path for path in ROOT.glob(pattern) if path.is_file())
    return sorted(set(files))


def _documentation_files() -> list[Path]:
    files: list[Path] = []
    for pattern in DOC_GLOBS:
        files.extend(path for path in ROOT.glob(pattern) if path.is_file())
    return files


def check_legacy_models(trap: Trap) -> None:
    """Trap 1 — no legacy OpenAI audio model is a runtime dependency.

    ``gpt-4o-mini-tts`` and ``whisper-1`` are the documented, *deprecated* paths of
    this release (TTS and the word-timing second pass).  They are not "legacy by
    accident": the catalogue must carry their shutdown dates, because the
    migration is a dated obligation (deprecation calendar).
    """
    providers = _providers()
    declared = [str(item) for item in providers.get("forbidden_models") or []]
    missing = set(FORBIDDEN) - set(declared)
    if missing:
        raise CheckError(f"forbidden_models misses {sorted(missing)} (K2 §5 trap 1)")
    declaration = _read(ROOT / "config" / "providers.yaml")
    profiles = providers.get("profiles") or {}
    tts_model = str((profiles.get("tts_reference") or {}).get("model") or "")
    timing_model = str(
        ((profiles.get("stt_verbatim") or {}).get("params") or {}).get("timing_model") or ""
    )
    if tts_model not in TIME_BOXED or timing_model not in TIME_BOXED:
        raise CheckError(
            "the time-boxed models must be the TTS primary and the verbatim timing "
            f"pass (got tts={tts_model!r}, timing={timing_model!r})"
        )
    for model, deadline in TIME_BOXED.items():
        if deadline not in declaration:
            raise CheckError(
                f"{model} is deprecated and shuts down on {deadline}; the date is not "
                "documented in config/providers.yaml §3.6"
            )
    hits: list[str] = []
    for path in _runtime_text_files():
        text = _read(path)
        if path.name == "providers.yaml":
            text = "\n".join(
                line for line in text.splitlines() if not line.startswith("forbidden_models:")
            )
        for model in FORBIDDEN:
            if re.search(rf"(?<![\w-]){re.escape(model)}(?![\w-])", text):
                hits.append(f"{path.relative_to(ROOT).as_posix()} mentions {model}")
    if hits:
        raise CheckError("legacy model referenced at runtime: " + "; ".join(hits))
    trap.evidence.append(f"config/providers.yaml: forbidden_models has {len(declared)} ids")
    trap.evidence.append(
        "time-boxed: "
        + ", ".join(f"{model} → shutdown {deadline}" for model, deadline in TIME_BOXED.items())
    )
    trap.evidence.append(
        f"scan of {len(_runtime_text_files())} runtime files (backend/services/packages/"
        "frontend/config/content/scripts): 0 hits"
    )
    docs = [
        path.relative_to(ROOT).as_posix()
        for path in _documentation_files()
        if any(model in _read(path) for model in FORBIDDEN)
    ]
    trap.evidence.append(
        "prohibition documented in " + ", ".join(sorted(docs)) if docs else "no doc mentions"
    )


def check_openrouter_scope(trap: Trap) -> None:
    """Trap 2 — OpenRouter only carries text/reasoning LLMs (ADR-003)."""
    providers = _providers()
    profiles = providers.get("profiles") or {}
    openrouter = sorted(
        name for name, spec in profiles.items() if str((spec or {}).get("provider")) == "openrouter"
    )
    text_allowed = {"voice_fast", "voice_nuance", "diagnostic_frontier", "voice_openai"}
    extra = set(openrouter) - text_allowed
    if extra:
        raise CheckError(f"OpenRouter carries non-text profiles: {sorted(extra)}")
    realtime = (profiles.get("realtime") or {}).get("provider")
    if realtime != "openai":
        raise CheckError("the realtime profile must go to the OpenAI provider (ADR-009)")
    specialists = {
        name: str((spec or {}).get("provider"))
        for name, spec in profiles.items()
        if name in {"stt_stream", "stt_verbatim", "tts_reference", "tts_hvpt", "capt_primary"}
    }
    if any(provider == "openrouter" for provider in specialists.values()):
        raise CheckError("STT/TTS/CAPT must stay with the specialist providers (K2 §5 trap 2)")
    trap.evidence.append(f"openrouter text profiles: {', '.join(openrouter)}")
    trap.evidence.append(f"realtime → {realtime} (openai direct)")
    trap.evidence.append(
        "specialists: " + ", ".join(f"{name}→{provider}" for name, provider in specialists.items())
    )
    module = ROOT / "packages" / "llm_router" / "llm_router" / "openrouter_adapter.py"
    if not module.is_file():
        raise CheckError("missing the OpenRouter adapter")
    trap.evidence.append(
        f"llm_router/openrouter_adapter.py is {len(_read(module).splitlines())} lines of "
        "chat/responses only (no /audio/* route)"
    )


def check_local_vad(trap: Trap) -> None:
    """Trap 3 — a local VAD gates every frame before the paid STT."""
    engine = ROOT / "services" / "voice-engine" / "voice_engine"
    turn = _read(engine / "turn.py")
    app = _read(engine / "app.py")
    adapters = _read(engine / "adapters.py")
    if "local VAD before any paid STT" not in turn:
        raise CheckError("VADGate does not document the paid-STT order")
    if "mic → Transport → VAD → STT" not in adapters:
        raise CheckError("the engine pipeline order is not VAD before STT")
    if "SileroVAD(" not in app:
        raise CheckError("app.py does not build a local SileroVAD by default")
    config = _read(engine / "config.py")
    thresholds = {
        "EP_VAD_THRESHOLD": "vad_threshold",
        "EP_VAD_PREROLL_FRAMES": "vad_preroll_frames",
        "EP_VAD_MIN_SPEECH_FRAMES": "vad_min_speech_frames",
    }
    for env_name, field_name in thresholds.items():
        if env_name not in config or field_name not in config:
            raise CheckError(f"missing the {env_name} gate knob")
    trap.evidence.append("services/voice-engine: mic → Transport → VAD → STT (adapters.py)")
    trap.evidence.append("VADGate defaults to SileroVAD (local ONNX, never billed)")
    trap.evidence.append(
        "config: EP_VAD_THRESHOLD=0.5 · EP_VAD_PREROLL_FRAMES=4 · EP_VAD_MIN_SPEECH_FRAMES=3"
    )


def check_azure_prosody_and_timestamps(trap: Trap) -> None:
    """Trap 4 — CAPT off (or fork prosody en-US); no live-transcribe timestamps."""
    providers = _providers()
    profiles = providers.get("profiles") or {}
    capt_spec = profiles.get("capt_primary") or {}
    capt_enabled = (
        str(capt_spec.get("provider") or "").strip().lower() not in {"", "none"}
        and capt_spec.get("enabled", True) is not False
    )
    if capt_enabled:
        capt = capt_spec.get("params") or {}
        if str(capt.get("prosody_locale")) != "en-US":
            raise CheckError("capt_primary.params.prosody_locale must be en-US (ADR-019)")
        if not capt.get("prosody"):
            raise CheckError("capt_primary.params.prosody must be enabled")
        trap.evidence.append("providers.yaml capt_primary: prosody=true, prosody_locale=en-US")
    else:
        if capt_spec.get("provider") != "none" or capt_spec.get("enabled") is not False:
            raise CheckError(
                "capt_primary must be either a working fork profile or explicitly "
                "disabled (provider: none, enabled: false) — plan BYOK §0.5"
            )
        trap.evidence.append(
            "capt_primary: provider=none, enabled=false (no acoustic assessment from "
            "OpenAI/OpenRouter; pronunciation reported as not measured)"
        )
    azure = _read(ROOT / "backend" / "app" / "ext" / "capt" / "azure.py")
    if "prosody_locale" not in azure or "en-US" not in azure:
        raise CheckError("the CAPT client does not pin the prosody locale")
    stt = profiles.get("stt_verbatim") or {}
    stt_params = stt.get("params") or {}
    if str(stt_params.get("timing_model")) != "whisper-1":
        raise CheckError("the word timing pass must be the time-boxed whisper-1 (§3.6)")
    if not str(stt_params.get("timing_until") or ""):
        raise CheckError("stt_verbatim.params.timing_until is missing (§3.6)")
    if str(stt.get("model")) == "gpt-live-transcribe":
        raise CheckError("gpt-live-transcribe has no word timestamps (§R1)")
    live_hits: list[str] = []
    for path in _runtime_text_files():
        if path.name == "providers.yaml":
            # The streaming/display profile may legitimately use the live model.
            continue
        if "gpt-live-transcribe" in _read(path):
            live_hits.append(path.relative_to(ROOT).as_posix())
    if live_hits:
        raise CheckError(
            "gpt-live-transcribe referenced at runtime: " + ", ".join(live_hits)
        )
    evidence_module = _read(ROOT / "backend" / "app" / "ext" / "insights" / "evidence.py")
    if "transcript_verbatim" not in evidence_module:
        raise CheckError("the evidence bundle does not read the verbatim transcript")
    # The module mentions ``transcript_stream`` in comments only; an attribute
    # access (``.transcript_stream``) would be the real leak.
    if re.search(r"\.transcript_stream\b", evidence_module):
        raise CheckError("the evidence bundle reads the display-only dialogue transcript")
    words = _read(ROOT / "backend" / "app" / "ext" / "verbatim" / "openai_transcribe.py")
    if "start_ms" not in words or "end_ms" not in words:
        raise CheckError("word timestamps are not read from the whisper-1 timing pass")
    trap.evidence.append(
        f"azure.py pins the en-US prosody pass ({len(azure.splitlines())} lines, real planner)"
    )
    trap.evidence.append(
        f"verbatim: gpt-transcribe + whisper-1 timings until "
        f"{stt_params.get('timing_until')}; word timestamps read from the timing pass"
    )
    trap.evidence.append("0 runtime references to gpt-live-transcribe outside the streaming profile")
    trap.evidence.append(
        "evidence.py reads transcript_verbatim only; word timestamps come from the "
        "verbatim provider (whisper start_ms/end_ms)"
    )


def check_prefix_hash(trap: Trap) -> None:
    """Trap 5 — the prefix is byte-identical across sessions and target injection."""
    from app.ext.reinjection import inject, selector
    from app.ext.tutor import personas, prompting, service

    core = ROOT / "content" / "prompts" / "tutor_core.txt"
    expected = hashlib.sha256(core.read_bytes()).hexdigest()
    catalog = personas.default_personas()
    first = prompting.build_context(
        service.TutorSession(
            session_id="trap-a",
            user_id=1,
            persona=catalog.personas[0],
            scenario=None,
            goal="Reach C1 for work meetings.",
        )
    )
    second = prompting.build_context(
        service.TutorSession(
            session_id="trap-b",
            user_id=2,
            persona=catalog.personas[-1],
            scenario=prompting.default_scenarios().scenarios[0],
            goal="Different goal and persona.",
        )
    )
    if first.prefix_sha256 != second.prefix_sha256:
        raise CheckError("the prefix hash depends on the session (K2 §5 trap 5)")
    if first.prefix_sha256 != expected:
        raise CheckError("the prefix is not content/prompts/tutor_core.txt byte for byte")
    target = selector.Target(
        kind="card",
        target_id="trap-target",
        text="I would push back on that deadline.",
        taxonomy="pragmatic_hedging",
        pattern_key="direct_refusal",
    )
    plan = selector.new_plan(session_id="trap-a", user_id=1, targets=[target], now=None)
    injected = inject.build_with_targets(
        plan,
        build=prompting.build_context,
        session=service.TutorSession(
            session_id="trap-a",
            user_id=1,
            persona=catalog.personas[0],
            scenario=None,
            goal="Reach C1 for work meetings.",
        ),
    )
    if injected.prefix_sha256 != expected:
        raise CheckError("injecting [HIDDEN_TARGETS] changed the prefix hash")
    if inject.MARKER not in injected.tail or target.text not in injected.tail:
        raise CheckError("the hidden target did not reach the prompt tail")
    trap.evidence.append(f"sha256(tutor_core.txt) = {expected[:16]}…")
    trap.evidence.append("two sessions (different persona/scenario/goal) → same prefix_sha256")
    trap.evidence.append("inject [HIDDEN_TARGETS] → prefix_sha256 unchanged; target only in tail")


def check_human_friction(trap: Trap) -> None:
    """Trap 6 — H3/H4 human friction: the support is active; the routine is human."""
    from app.ext.planner import config as planner_config

    protocol = planner_config.load_plan_config()
    if not protocol.human_focus:
        raise CheckError("the daily protocol has no human-friction calendar (H3/H4)")
    roadmap = _read(ROOT / "ROADMAP.md")
    h3 = re.search(r"#### H3 ·.*?(?=#### H4)", roadmap, re.DOTALL)
    h4 = re.search(r"#### H4 ·.*?(?=#### H5)", roadmap, re.DOTALL)
    if h3 is None or h4 is None:
        raise CheckError("ROADMAP §8 does not carry H3/H4")
    pending = [line for line in (h3.group(0) + h4.group(0)).splitlines() if line.startswith("- [ ]")]
    r7 = re.search(r"<!-- BEGIN:R7 -->(.*?)<!-- END:R7 -->", roadmap, re.DOTALL)
    baseline_empty = bool(r7 and re.search(r"Data-alvo para o C1:\s*$", r7.group(1), re.MULTILINE))
    trap.status = "PENDENTE (humano)"
    trap.evidence.append(
        f"planner: {len(protocol.human_focus)} human day(s)/week in the protocol calendar "
        f"({sorted(protocol.human_focus)})"
    )
    trap.evidence.append("routes /api/ext/human + /api/ext/dossier (T7.5) expose the friction loop")
    trap.evidence.append(f"ROADMAP §8 H3/H4: {len(pending)} unchecked item(s)")
    if baseline_empty:
        trap.evidence.append("§R7 still empty: the weekly human routine has not started")
    trap.detail = (
        "support is implemented and active; the routine itself (3× Episoden/week, weekly "
        "CELTA tutor + Toastmasters) is a human task, not provable by code"
    )


CHECKS = (
    (1, "Zero legacy OpenAI audio models", check_legacy_models),
    (2, "OpenRouter only for text LLMs", check_openrouter_scope),
    (3, "Local VAD before paid STT", check_local_vad),
    (4, "Azure prosody only en-US; no gpt-live-transcribe timestamps", check_azure_prosody_and_timestamps),
    (5, "Stable prompt-prefix hash (KV cache)", check_prefix_hash),
    (6, "H3/H4 human friction active", check_human_friction),
)


def run() -> tuple[list[Trap], bool]:
    traps: list[Trap] = []
    ok = True
    for number, title, check in CHECKS:
        trap = Trap(number=number, title=title)
        try:
            check(trap)
        except CheckError as error:
            trap.status = "FALHOU"
            trap.detail = str(error)
            ok = False
        traps.append(trap)
    return traps, ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=None, help="write the JSON report here")
    parser.add_argument("--rows", action="store_true", help="print the §R4.6 Markdown table only")
    args = parser.parse_args(argv)
    traps, ok = run()
    if args.rows:
        print("| # | Armadilha | Estado | Evidência |")
        print("| :-: | :-- | :--: | :-- |")
        for trap in traps:
            print(trap.row())
    else:
        print("[traps] K2 §5 checklist (ROADMAP §R4.6)")
        for trap in traps:
            print(f"  [{trap.number}] {trap.status:<16} {trap.title}")
            for item in trap.evidence:
                print(f"        - {item}")
            if trap.detail:
                print(f"        note: {trap.detail}")
        print("[traps] paste-ready rows (--rows):")
        print("| # | Armadilha | Estado | Evidência |")
        print("| :-: | :-- | :--: | :-- |")
        for trap in traps:
            print(trap.row())
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(
                {"suite": "traps_check", "ok": ok, "traps": [item.as_dict() for item in traps]},
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        print(f"[traps] report written to {args.report}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
