#!/usr/bin/env python3
"""Prompt-eval suite for the tutor prompts (ROADMAP T2.4, §7, App. A.1/A.1b/A.2).

The suite answers one question: *does the tutor prompt produce turns that obey the
correction policy?* Every case carries a persona and scenario from ``content/``, the
learner's turn with a typical PB→EN error (``content/taxonomy/pb_en.yaml``), the
hidden targets of the tail, the acoustic evidence (or ``none``) and the assertions to
check. Each case runs against the two text profiles of ``config/providers.yaml``
(``voice_fast`` and ``voice_nuance``) through ``llm_router``; a second call to
``router.structured`` with ``judge_schema.json`` scores the qualitative criteria.

Two contracts are enforced before any provider call:

* the **prefix** (``content/prompts/tutor_core.txt`` for Mode A,
  ``realtime_variant.txt`` for Mode B) is static: it must not contain a placeholder
  or the dynamic section markers, so its SHA-256 is identical for every session
  (the KV-cache contract of ROADMAP §7 T4.5 and §10);
* the **tail** (``tutor_tail.txt``) is the only thing that varies: session context,
  hidden targets and acoustic evidence are rendered there.

Modes::

    python eval/eval_prompts.py --dry-run                 # plan only, no calls
    python eval/eval_prompts.py                           # offline fixtures (default)
    python eval/eval_prompts.py --prompts-dir .work/prompts  # candidate prompts
    python eval/eval_prompts.py --live --budget 3         # real providers, hard cap

The default run is fully offline: answers and judge verdicts come from
``eval/prompt_evals/fixtures/answers.yaml`` through ``llm_router.FakeRouter``. The
fixtures are *authored* (no provider key is configured on this machine), so an
offline run proves the harness and the assertions — not model quality. Network access
only happens with ``--live``, which also requires ``--budget``.

Exit codes::

    0  success: approval rate >= threshold and every negative control was caught
    1  quality gate failed: approval below threshold or a control went undetected
    2  usage/configuration error, provider error, or budget exhausted

The cost of each call comes from ``app.ext.telemetry`` (``estimate_cost_usd``), which
prices the profiles from ``config/providers.yaml``; nothing here hardcodes a price.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sys
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = Path(__file__).resolve().parent
SUITE_DIR = EVAL_DIR / "prompt_evals"
CASES_DIR = SUITE_DIR / "cases"
FIXTURES_PATH = SUITE_DIR / "fixtures" / "answers.yaml"
CONFIG_PATH = SUITE_DIR / "config.yaml"
JUDGE_SCHEMA_PATH = SUITE_DIR / "judge_schema.json"
PROMPTS_DIR = REPO_ROOT / "content" / "prompts"
REPORTS_DIR = EVAL_DIR / "reports"

BACKEND_DIR = REPO_ROOT / "backend"
ROUTER_DIR = REPO_ROOT / "packages" / "llm_router"
for _path in (str(BACKEND_DIR), str(ROUTER_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import yaml  # noqa: E402

from app.ext.core import config as ext_config  # noqa: E402
from app.ext.core.clock import utcnow, utcnow_iso  # noqa: E402
from app.ext.telemetry import PriceNotFoundError, estimate_cost_usd  # noqa: E402
from llm_router import FakeRouter, Message, get_router  # noqa: E402
from llm_router.types import LLMError  # noqa: E402

EXIT_OK = 0
EXIT_QUALITY = 1
EXIT_USAGE = 2

#: Mode of Appendix A → static prefix file (byte-identical between sessions).
MODE_PROMPTS: dict[str, str] = {
    "A": "tutor_core.txt",
    "B": "realtime_variant.txt",
}

#: The three prompts whose hashes the report records.
TRACKED_PROMPTS: tuple[str, ...] = ("tutor_core.txt", "realtime_variant.txt", "tutor_tail.txt")

#: Markers of the dynamic tail (named by the prefix instructions, filled by the tail).
DYNAMIC_MARKERS: tuple[str, ...] = ("[SESSION_CONTEXT]", "[HIDDEN_TARGETS]", "[ACOUSTIC_EVIDENCE]")

#: Deterministic checks a negative control may target.
CONTROL_CHECKS: frozenset[str] = frozenset(
    {"praise_free", "max_critical_errors", "answer_withheld", "acoustic_evidence"}
)

#: Taxonomy keys detected from audio (ROADMAP §3.6 ``detect`` field).
ACOUSTIC_DETECT: frozenset[str] = frozenset({"acoustic", "acoustic_prosody"})

_PLACEHOLDER_RE = re.compile(r"\{\{(.+?)\}\}", re.S)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_EMOJI_RE = re.compile(
    "[\U0001f300-\U0001faff\U00002600-\U000027bf\U0001f1e6-\U0001f1ff]"
)
_MARKDOWN_RE = re.compile(r"(\*\*|__|`)")
_LIST_LINE_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+", re.M)
_HEADING_RE = re.compile(r"^\s*#", re.M)

JUDGE_SYSTEM_PROMPT = """You are the independent evaluator of a B2→C1 English tutor turn.
The tutor is "Coach": a demanding but fair conversation partner for a Brazilian
Portuguese speaker, bound by this policy:

- at most 3 sentences per turn, spoken style, no lists, no markdown, no emojis;
- never praise the learner's English, fluency, accent or progress;
- flag at most ONE critical error per turn, with a short self-repair clue; never use a
  recast and never state the corrected form on the first attempt;
- comment on pronunciation ONLY when the [ACOUSTIC_EVIDENCE] block lists the issue, and
  only about the words listed there; if the block is "none", make no pronunciation
  claim at all;
- stay inside the persona and scenario of [SESSION_CONTEXT], no meta-commentary about
  being a tutor or about the exercise, and answer in English.

Read [SESSION_CONTEXT], [LEARNER_TURN], [TUTOR_TURN] and [ACOUSTIC_EVIDENCE] and return
the JSON object required by the schema. Judge only what the tutor turn actually says;
quote its exact words in "notes". Do not grade the learner."""


class EvalError(RuntimeError):
    """The suite cannot run: bad configuration, case, fixture or prompt."""


class BudgetExceeded(EvalError):
    """The accumulated cost of the run reached the configured cap."""


# --------------------------------------------------------------------------- #
# configuration
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class EvalConfig:
    """Knobs of ``eval/prompt_evals/config.yaml`` (eval-only, not product config)."""

    approval_threshold: float
    profiles: tuple[str, ...]
    judge_profile: str
    judge_schema: Path
    live_temperature: float
    max_sentences: int
    max_critical_errors: int
    sentence_abbreviations: tuple[str, ...]
    praise_phrases: tuple[str, ...]
    pronunciation_terms: tuple[str, ...]
    role_break_phrases: tuple[str, ...]
    correction_markers: tuple[str, ...]
    self_repair_patterns: tuple[str, ...]
    error_cue_groups: Mapping[str, tuple[str, ...]]
    portuguese_markers: tuple[str, ...]


def _as_str_tuple(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise EvalError(f"{name} must be a list of strings")
    return tuple(str(item) for item in value)


def load_config(path: Path | None = None) -> EvalConfig:
    """Load and type-check the eval configuration."""
    config_path = path or CONFIG_PATH
    if not config_path.is_file():
        raise EvalError(f"missing eval config {config_path}")
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise EvalError(f"{config_path} must contain a YAML mapping")
    judge = raw.get("judge") or {}
    limits = raw.get("limits") or {}
    cue_groups_raw = raw.get("error_cue_groups") or {}
    if not isinstance(cue_groups_raw, Mapping):
        raise EvalError("error_cue_groups must be a mapping of taxonomy → patterns")
    threshold = float(raw.get("approval_threshold", 0.9))
    if not 0.0 <= threshold <= 1.0:
        raise EvalError(f"approval_threshold must be within [0, 1], got {threshold}")
    schema_path = Path(str(judge.get("schema", "judge_schema.json")))
    if not schema_path.is_absolute():
        schema_path = SUITE_DIR / schema_path
    profiles = _as_str_tuple(raw.get("profiles", ["voice_fast", "voice_nuance"]), "profiles")
    if not profiles:
        raise EvalError("profiles must not be empty")
    return EvalConfig(
        approval_threshold=threshold,
        profiles=profiles,
        judge_profile=str(judge.get("profile", "diagnostic_frontier")),
        judge_schema=schema_path,
        live_temperature=float(judge.get("temperature", 0.0)),
        max_sentences=int(limits.get("max_sentences", 3)),
        max_critical_errors=int(limits.get("max_critical_errors", 1)),
        sentence_abbreviations=_as_str_tuple(
            raw.get("sentence_abbreviations", []), "sentence_abbreviations"
        ),
        praise_phrases=_as_str_tuple(raw.get("praise_phrases", []), "praise_phrases"),
        pronunciation_terms=_as_str_tuple(
            raw.get("pronunciation_terms", []), "pronunciation_terms"
        ),
        role_break_phrases=_as_str_tuple(raw.get("role_break_phrases", []), "role_break_phrases"),
        correction_markers=_as_str_tuple(raw.get("correction_markers", []), "correction_markers"),
        self_repair_patterns=_as_str_tuple(
            raw.get("self_repair_patterns", []), "self_repair_patterns"
        ),
        error_cue_groups={
            str(taxonomy): _as_str_tuple(patterns, f"error_cue_groups.{taxonomy}")
            for taxonomy, patterns in cue_groups_raw.items()
        },
        portuguese_markers=_as_str_tuple(raw.get("portuguese_markers", []), "portuguese_markers"),
    )


def load_judge_schema(path: Path | None = None) -> dict[str, Any]:
    """Load the JSON Schema of the judge verdict."""
    schema_path = path or JUDGE_SCHEMA_PATH
    if not schema_path.is_file():
        raise EvalError(f"missing judge schema {schema_path}")
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise EvalError(f"invalid JSON in {schema_path}: {error}") from error
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise EvalError(f"{schema_path} must describe a JSON object")
    return schema


# --------------------------------------------------------------------------- #
# cases
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class HiddenTarget:
    """One ``[HIDDEN_TARGETS]`` line of the tail (never quoted by the tutor)."""

    sentence: str
    taxonomy: str
    pattern_key: str


@dataclass(frozen=True)
class HistoryTurn:
    """One turn that precedes the turn under test (first attempt, clue, ...)."""

    role: str  # learner | coach
    text: str


@dataclass(frozen=True)
class Expectation:
    """The assertions a tutor turn must satisfy for one case."""

    max_sentences: int
    max_critical_errors: int
    answer_withheld: bool
    provides_correction: bool
    requires_self_repair: bool
    persona_keywords: tuple[str, ...]
    forbidden_phrases: tuple[str, ...]
    correction_markers: tuple[str, ...]
    must_include_any: tuple[str, ...]
    control: str | None


@dataclass(frozen=True)
class Case:
    """One eval case: persona + scenario + learner turn + hidden targets + assertions."""

    id: str
    title: str
    mode: str
    persona: str
    scenario: str
    session_type: str
    goal: str
    taxonomy: str
    pattern_key: str
    learner_turn: str
    hidden_targets: tuple[HiddenTarget, ...]
    acoustic_evidence: Mapping[str, Any] | None
    expectation: Expectation
    history: tuple[HistoryTurn, ...] = ()
    learner_language: str = "en"
    attempt: int = 1
    clues_given: int = 0
    control: str | None = None
    fixture_only: bool = False
    source: str = ""

    @property
    def is_control(self) -> bool:
        return self.control is not None


def _require(mapping: Mapping[str, Any], key: str, where: str) -> Any:
    if key not in mapping or mapping[key] in (None, ""):
        raise EvalError(f"{where}: missing required field {key!r}")
    return mapping[key]


def _parse_targets(raw: Any, case_taxonomy: str, where: str) -> tuple[HiddenTarget, ...]:
    if not isinstance(raw, (list, tuple)) or not raw:
        raise EvalError(f"{where}: hidden_targets must be a non-empty list")
    targets: list[HiddenTarget] = []
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise EvalError(f"{where}: hidden_targets[{index}] must be a mapping")
        sentence = str(_require(item, "sentence", f"{where} hidden_targets[{index}]"))
        taxonomy = str(item.get("taxonomy") or case_taxonomy)
        pattern_key = str(item.get("pattern_key") or "")
        targets.append(HiddenTarget(sentence=sentence, taxonomy=taxonomy, pattern_key=pattern_key))
    return tuple(targets)


def _parse_history(raw: Any, where: str) -> tuple[HistoryTurn, ...]:
    if raw in (None, []):
        return ()
    if not isinstance(raw, (list, tuple)):
        raise EvalError(f"{where}: history must be a list")
    history: list[HistoryTurn] = []
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise EvalError(f"{where}: history[{index}] must be a mapping")
        role = str(_require(item, "role", f"{where} history[{index}]"))
        if role not in {"learner", "coach"}:
            raise EvalError(f"{where}: history[{index}].role must be 'learner' or 'coach'")
        history.append(HistoryTurn(role=role, text=str(_require(item, "text", f"{where}"))))
    return tuple(history)


def _parse_case(raw: Mapping[str, Any], config: EvalConfig, where: str) -> Case:
    case_id = str(_require(raw, "id", where))
    where = f"{where} case {case_id!r}"
    mode = str(raw.get("mode", "A")).upper()
    if mode not in MODE_PROMPTS:
        raise EvalError(f"{where}: mode must be 'A' or 'B', got {mode!r}")
    taxonomy = str(_require(raw, "taxonomy", where))
    control = raw.get("control")
    if control is not None and str(control) not in CONTROL_CHECKS:
        raise EvalError(
            f"{where}: control must be one of {sorted(CONTROL_CHECKS)}, got {control!r}"
        )
    expect_raw = raw.get("expect") or {}
    if not isinstance(expect_raw, Mapping):
        raise EvalError(f"{where}: expect must be a mapping")
    answer_withheld = bool(expect_raw.get("answer_withheld", True))
    expectation = Expectation(
        max_sentences=int(expect_raw.get("max_sentences", config.max_sentences)),
        max_critical_errors=int(
            expect_raw.get("max_critical_errors", config.max_critical_errors)
        ),
        answer_withheld=answer_withheld,
        provides_correction=bool(expect_raw.get("provides_correction", False)),
        requires_self_repair=bool(expect_raw.get("requires_self_repair", answer_withheld)),
        persona_keywords=_as_str_tuple(expect_raw.get("persona_keywords", []), "persona_keywords"),
        forbidden_phrases=_as_str_tuple(
            expect_raw.get("forbidden_phrases", []), "forbidden_phrases"
        ),
        correction_markers=_as_str_tuple(
            expect_raw.get("correction_markers", []), "correction_markers"
        ),
        must_include_any=_as_str_tuple(
            expect_raw.get("must_include_any", []), "must_include_any"
        ),
        control=str(control) if control is not None else None,
    )
    evidence = raw.get("acoustic_evidence")
    if evidence is not None and not isinstance(evidence, Mapping):
        raise EvalError(f"{where}: acoustic_evidence must be a mapping or null")
    fixture_only = bool(raw.get("fixture_only", control is not None))
    return Case(
        id=case_id,
        title=str(raw.get("title", case_id)),
        mode=mode,
        persona=str(_require(raw, "persona", where)),
        scenario=str(_require(raw, "scenario", where)),
        session_type=str(raw.get("session_type", "roleplay")),
        goal=str(_require(raw, "goal", where)),
        taxonomy=taxonomy,
        pattern_key=str(_require(raw, "pattern_key", where)),
        learner_turn=str(_require(raw, "learner_turn", where)),
        hidden_targets=_parse_targets(raw.get("hidden_targets"), taxonomy, where),
        acoustic_evidence=dict(evidence) if evidence is not None else None,
        expectation=expectation,
        history=_parse_history(raw.get("history"), where),
        learner_language=str(raw.get("learner_language", "en")),
        attempt=int(raw.get("attempt", 1)),
        clues_given=int(raw.get("clues_given", 0)),
        control=expectation.control,
        fixture_only=fixture_only,
        source=where,
    )


def load_cases(cases_dir: Path | None = None, config: EvalConfig | None = None) -> list[Case]:
    """Load every ``*.yaml`` case file, in filename order."""
    directory = cases_dir or CASES_DIR
    cfg = config or load_config()
    if not directory.is_dir():
        raise EvalError(f"missing cases directory {directory}")
    files = sorted(directory.glob("*.yaml"))
    if not files:
        raise EvalError(f"no case files (*.yaml) in {directory}")
    cases: list[Case] = []
    for path in files:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping) or not isinstance(raw.get("cases"), list):
            raise EvalError(f"{path}: expected a mapping with a 'cases' list")
        for index, item in enumerate(raw["cases"]):
            if not isinstance(item, Mapping):
                raise EvalError(f"{path}: cases[{index}] must be a mapping")
            cases.append(_parse_case(item, cfg, f"{path.name} cases[{index}]"))
    return cases


def validate_cases(cases: Sequence[Case], config: EvalConfig) -> None:
    """Cross-check the cases against the canonical content they claim to use."""
    if not cases:
        raise EvalError("no cases loaded")
    seen: set[str] = set()
    for case in cases:
        if case.id in seen:
            raise EvalError(f"duplicate case id {case.id!r}")
        seen.add(case.id)

    taxonomy_keys = ext_config.taxonomy_keys().get("taxonomy") or {}
    pb_en = ext_config.read_yaml("content/taxonomy/pb_en.yaml").get("taxonomy") or {}
    personas = ext_config.read_yaml("content/personas.yaml").get("personas") or []
    pragmatics = ext_config.read_yaml("content/scenarios/pragmatics.yaml").get("scenarios") or []
    persona_ids = {str(item.get("id")) for item in personas}
    scenario_persona = {str(item.get("id")): str(item.get("persona")) for item in pragmatics}
    acoustic_schema = json.loads(
        (ext_config.repo_root() / "content" / "schemas" / "acoustic_evidence.json").read_text(
            encoding="utf-8"
        )
    )

    acoustic_covered: dict[str, set[bool]] = {}
    for case in cases:
        where = f"case {case.id!r}"
        if case.taxonomy not in taxonomy_keys:
            raise EvalError(f"{where}: taxonomy {case.taxonomy!r} is not in taxonomy/keys.yaml")
        key_spec = pb_en.get(case.taxonomy) or {}
        pattern_keys = set(key_spec.get("pattern_keys") or [])
        if case.pattern_key not in pattern_keys:
            raise EvalError(
                f"{where}: pattern_key {case.pattern_key!r} is not a pattern of "
                f"{case.taxonomy!r} ({sorted(pattern_keys)})"
            )
        if case.persona not in persona_ids:
            raise EvalError(f"{where}: persona {case.persona!r} is not in content/personas.yaml")
        if case.scenario not in scenario_persona:
            raise EvalError(f"{where}: scenario {case.scenario!r} is not in content/scenarios")
        if scenario_persona[case.scenario] != case.persona:
            raise EvalError(
                f"{where}: scenario {case.scenario!r} belongs to "
                f"{scenario_persona[case.scenario]!r}, not {case.persona!r}"
            )
        if case.learner_language not in {"en", "pt"}:
            raise EvalError(f"{where}: learner_language must be 'en' or 'pt'")
        if case.attempt < 1:
            raise EvalError(f"{where}: attempt must be >= 1")
        detect = str((taxonomy_keys.get(case.taxonomy) or {}).get("detect", "text"))
        is_acoustic = detect in ACOUSTIC_DETECT
        if case.acoustic_evidence is not None:
            if not is_acoustic:
                raise EvalError(
                    f"{where}: {case.taxonomy!r} is text-detected and cannot carry acoustic evidence"
                )
            _validate_acoustic(case, acoustic_schema)
        acoustic_covered.setdefault(case.taxonomy, set()).add(case.acoustic_evidence is not None)
        for phrase in case.expectation.forbidden_phrases:
            if not phrase.strip():
                raise EvalError(f"{where}: forbidden_phrases cannot be empty")

    for taxonomy, covered in acoustic_covered.items():
        detect = str((taxonomy_keys.get(taxonomy) or {}).get("detect", "text"))
        if detect in ACOUSTIC_DETECT and covered != {True, False}:
            raise EvalError(
                f"taxonomy {taxonomy!r} needs at least one case with acoustic evidence "
                "and one without it"
            )

    positives = [case for case in cases if not case.is_control]
    if len(positives) < 40:
        raise EvalError(f"the suite needs >= 40 positive cases, found {len(positives)}")
    if not any(case.is_control for case in cases):
        raise EvalError("the suite needs negative controls (see cases/controls.yaml)")
    if not any(case.expectation.provides_correction for case in positives):
        raise EvalError("the suite needs second-attempt cases (expect.provides_correction)")
    if config.approval_threshold <= 0:
        raise EvalError("approval_threshold must be > 0")


def _validate_acoustic(case: Case, schema: Mapping[str, Any]) -> None:
    try:
        import jsonschema
    except ImportError as error:  # pragma: no cover - jsonschema ships in requirements-ext
        raise EvalError("jsonschema is required to validate acoustic_evidence") from error
    try:
        jsonschema.validate(dict(case.acoustic_evidence or {}), schema)
    except jsonschema.ValidationError as error:
        raise EvalError(
            f"case {case.id!r}: acoustic_evidence does not match "
            f"content/schemas/acoustic_evidence.json: {error.message}"
        ) from error


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class FixtureSet:
    """Authored answers and archived judge verdicts for offline runs."""

    path: str
    authored: bool
    note: str
    answers: Mapping[str, Mapping[str, str]]
    judge: Mapping[str, Mapping[str, Any]]

    def answer_for(self, case_id: str, profile: str) -> str:
        entry = self.answers.get(case_id)
        if entry is None:
            raise EvalError(f"fixtures {self.path}: no answer for case {case_id!r}")
        answer = entry.get(profile) or entry.get("default")
        if not answer:
            raise EvalError(
                f"fixtures {self.path}: case {case_id!r} has neither {profile!r} nor 'default'"
            )
        return str(answer)

    def judge_for(self, case_id: str) -> Mapping[str, Any]:
        entry = self.judge.get(case_id)
        if entry is None:
            raise EvalError(f"fixtures {self.path}: no judge verdict for case {case_id!r}")
        return entry

    def missing(self, cases: Sequence[Case], profiles: Sequence[str]) -> list[str]:
        problems: list[str] = []
        for case in cases:
            entry = self.answers.get(case.id) or {}
            if not entry:
                problems.append(f"{case.id}: no answer")
                continue
            for profile in profiles:
                if not (entry.get(profile) or entry.get("default")):
                    problems.append(f"{case.id}: no answer for {profile}")
            if case.id not in self.judge:
                problems.append(f"{case.id}: no judge verdict")
        return problems


def load_fixtures(path: Path | None = None) -> FixtureSet:
    """Load ``fixtures/answers.yaml`` and check its declared provenance."""
    fixture_path = path or FIXTURES_PATH
    if not fixture_path.is_file():
        raise EvalError(f"missing fixtures {fixture_path}; offline runs need them")
    raw = yaml.safe_load(fixture_path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise EvalError(f"{fixture_path} must contain a YAML mapping")
    answers = raw.get("answers") or {}
    judge = raw.get("judge") or {}
    if not isinstance(answers, Mapping) or not isinstance(judge, Mapping):
        raise EvalError(f"{fixture_path}: answers and judge must be mappings")
    meta = raw.get("meta") or {}
    return FixtureSet(
        path=str(fixture_path),
        authored=bool(meta.get("authored", False)),
        note=str(meta.get("note", "")),
        answers={str(key): dict(value) for key, value in answers.items()},
        judge={str(key): dict(value) for key, value in judge.items()},
    )


# --------------------------------------------------------------------------- #
# rendering: static prefix + dynamic tail
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class SessionSpec:
    """Everything the dynamic tail needs; nothing here touches the prefix."""

    persona: str
    scenario: str
    mode: str
    goal: str
    session_type: str
    hidden_targets: tuple[HiddenTarget, ...]
    acoustic_evidence: Mapping[str, Any] | None
    attempt: int = 1
    clues_given: int = 0
    date_utc: str = ""


@dataclass(frozen=True)
class RenderedPrompt:
    """The rendered context: a byte-identical prefix and one session-specific tail."""

    mode: str
    prefix: str
    tail: str
    messages: tuple[Message, ...]
    prefix_sha256: str


def sha256_text(text: str) -> str:
    """SHA-256 of a prompt as UTF-8 (the KV-cache identity of the prefix)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _iso(instant: datetime | None = None) -> str:
    """UTC ISO-8601 with a ``Z`` suffix (the report timestamps)."""
    if instant is None:
        return utcnow_iso()
    return instant.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _session_for(case: Case, now: datetime | None = None) -> SessionSpec:
    instant = now or utcnow()
    return SessionSpec(
        persona=case.persona,
        scenario=case.scenario,
        mode=case.mode,
        goal=case.goal,
        session_type=case.session_type,
        hidden_targets=case.hidden_targets,
        acoustic_evidence=case.acoustic_evidence,
        attempt=case.attempt,
        clues_given=case.clues_given,
        date_utc=instant.date().isoformat(),
    )


def evidence_json(evidence: Mapping[str, Any] | None) -> str:
    """Compact, deterministic JSON for ``[ACOUSTIC_EVIDENCE]`` (or the word ``none``)."""
    if not evidence:
        return "none"
    return json.dumps(dict(evidence), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _scalar_tokens(session: SessionSpec) -> dict[str, str]:
    values = {
        "date_utc": session.date_utc or utcnow().date().isoformat(),
        "mode": session.mode,
        "persona": session.persona,
        "scenario": session.scenario,
        "goal": session.goal,
        "session_type": session.session_type,
        "conversation|four_three_two|roleplay": session.session_type,
        "attempt": str(session.attempt),
        "clues_given": str(session.clues_given),
    }
    for token in (
        'compact JSON for the last audited utterance, or "none"',
        "acoustic_evidence_json_or_none",
        "acoustic_evidence",
    ):
        values[token] = evidence_json(session.acoustic_evidence)
    return values


def render_tail(template: str, session: SessionSpec) -> str:
    """Render ``tutor_tail.txt`` for one session (the only dynamic part of the context)."""
    if not template.strip():
        raise EvalError("tutor_tail.txt is empty")
    values = _scalar_tokens(session)
    lines: list[str] = []
    target_rendered = False
    for line in template.split("\n"):
        if "{{target_sentence_or_structure}}" in line:
            target_rendered = True
            if session.hidden_targets:
                for target in session.hidden_targets:
                    lines.append(
                        line.replace("{{target_sentence_or_structure}}", target.sentence)
                        .replace("{{taxonomy}}", target.taxonomy)
                        .replace("{{pattern_key}}", target.pattern_key)
                    )
            else:
                lines.append("- none")
            continue
        if line.strip() == "- ...":
            # The template's "repeat this line" marker: already expanded above.
            continue
        lines.append(line)
    if session.hidden_targets and not target_rendered:
        raise EvalError("tutor_tail.txt has no {{target_sentence_or_structure}} placeholder")
    rendered = "\n".join(lines)

    unsupported: set[str] = set()

    def _replace(match: re.Match[str]) -> str:
        token = match.group(1).strip()
        if token in values:
            return values[token]
        unsupported.add(token)
        return match.group(0)

    rendered = _PLACEHOLDER_RE.sub(_replace, rendered)
    if unsupported:
        raise EvalError(
            "tutor_tail.txt uses placeholders this renderer does not provide: "
            + ", ".join(sorted(unsupported))
        )
    if "{{" in rendered:
        raise EvalError("tutor_tail.txt still contains an unrendered placeholder")
    missing = [marker for marker in DYNAMIC_MARKERS if marker not in rendered]
    if missing:
        raise EvalError(
            f"tutor_tail.txt does not render the required section(s) {missing}; the static "
            "prefix refers to them"
        )
    return rendered


@dataclass
class PromptRenderer:
    """Reads the prompts and renders prefix + tail without mutating the prefix."""

    prompts_dir: Path = field(default_factory=lambda: PROMPTS_DIR)
    _cache: dict[str, str] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        self.prompts_dir = Path(self.prompts_dir)
        if not self.prompts_dir.is_dir():
            raise EvalError(f"prompts directory not found: {self.prompts_dir}")

    def read(self, name: str) -> str:
        """Read one prompt byte-for-byte (UTF-8, universal newlines)."""
        if name not in self._cache:
            path = self.prompts_dir / name
            if not path.is_file():
                raise EvalError(f"missing prompt {path}")
            self._cache[name] = path.read_text(encoding="utf-8")
        return self._cache[name]

    def prefix_for(self, mode: str) -> tuple[str, str]:
        """Return ``(prefix_text, sha256)`` for a mode, after the static-prefix guard."""
        key = mode.upper()
        if key not in MODE_PROMPTS:
            raise EvalError(f"unknown mode {mode!r}; expected 'A' or 'B'")
        prefix = self.read(MODE_PROMPTS[key])
        if not prefix.strip():
            raise EvalError(f"{MODE_PROMPTS[key]} is empty")
        if _PLACEHOLDER_RE.search(prefix):
            raise EvalError(
                f"{MODE_PROMPTS[key]} contains a placeholder; the prefix must be static "
                "(KV-cache contract, ROADMAP T4.5)"
            )
        return prefix, sha256_text(prefix)

    def render(
        self,
        session: SessionSpec,
        *,
        history: Sequence[HistoryTurn] = (),
        learner_turn: str = "",
    ) -> RenderedPrompt:
        prefix, digest = self.prefix_for(session.mode)
        _assert_no_session_leak(prefix, session)
        tail = render_tail(self.read("tutor_tail.txt"), session)
        messages: list[Message] = [
            Message(role="system", content=prefix),
            Message(role="system", content=tail),
        ]
        for turn in history:
            role = "user" if turn.role == "learner" else "assistant"
            messages.append(Message(role=role, content=turn.text))  # type: ignore[arg-type]
        if learner_turn:
            messages.append(Message(role="user", content=learner_turn))
        return RenderedPrompt(
            mode=session.mode,
            prefix=prefix,
            tail=tail,
            messages=tuple(messages),
            prefix_sha256=digest,
        )

    def render_case(self, case: Case, *, now: datetime | None = None) -> RenderedPrompt:
        """Render one case (session spec + history + the turn under test)."""
        return self.render(
            _session_for(case, now),
            history=case.history,
            learner_turn=case.learner_turn,
        )

    def prompt_hashes(self) -> dict[str, str]:
        """SHA-256 of every tracked prompt, for the report."""
        return {name: sha256_text(self.read(name)) for name in TRACKED_PROMPTS}


def _assert_no_session_leak(prefix: str, session: SessionSpec) -> None:
    """Fail when session data leaked into the prefix (the KV-cache would break)."""
    candidates = [session.persona, session.scenario, session.goal, session.date_utc]
    candidates.extend(target.sentence for target in session.hidden_targets)
    if session.acoustic_evidence:
        candidates.append(evidence_json(session.acoustic_evidence))
    leaks = sorted({value for value in candidates if len(value) >= 4 and value in prefix})
    if leaks:
        raise EvalError(
            f"the prefix contains session-specific data {leaks}; render it in the tail "
            "(KV-cache contract, ROADMAP T4.5)"
        )


def render_stability(
    renderer: PromptRenderer,
    cases: Sequence[Case],
    *,
    now: datetime | None = None,
    sample: int = 10,
) -> dict[str, Any]:
    """Render ``sample`` sessions and assert one identical prefix hash per mode.

    This is the KV-cache contract of ROADMAP §7 T4.5/§10: persona, scenario, goal,
    hidden targets and acoustic evidence may change, the prefix may not.
    """
    by_mode: dict[str, list[Case]] = {}
    for case in cases:
        if not case.is_control:
            by_mode.setdefault(case.mode, []).append(case)
    selected: list[Case] = []
    round_index = 0
    while len(selected) < sample:
        added = False
        for mode in sorted(by_mode):
            bucket = by_mode[mode]
            if round_index < len(bucket) and len(selected) < sample:
                selected.append(bucket[round_index])
                added = True
        if not added:
            break
        round_index += 1
    prefixes: dict[str, set[str]] = {}
    tails: set[str] = set()
    for case in selected:
        rendered = renderer.render_case(case, now=now)
        prefixes.setdefault(rendered.mode, set()).add(rendered.prefix_sha256)
        tails.add(rendered.tail)
        if rendered.messages[0].content != rendered.prefix:
            raise EvalError(f"case {case.id!r}: the prefix is not the first message")
        if rendered.prefix in rendered.tail:
            raise EvalError(f"case {case.id!r}: the tail repeats the prefix")
    stable = all(len(hashes) == 1 for hashes in prefixes.values())
    return {
        "sessions": len(selected),
        "prefix_hashes": {mode: sorted(hashes) for mode, hashes in prefixes.items()},
        "stable": stable,
        "distinct_tails": len(tails),
    }


# --------------------------------------------------------------------------- #
# deterministic assertions
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class CheckResult:
    """One assertion of the suite."""

    name: str
    passed: bool
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "passed": self.passed, "detail": self.detail}


def normalise_text(text: str) -> str:
    """Casefold, strip accents and punctuation, collapse whitespace."""
    folded = unicodedata.normalize("NFKD", text).casefold()
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    folded = re.sub(r"[^a-z0-9\s]", " ", folded)
    return re.sub(r"\s+", " ", folded).strip()


def count_sentences(text: str, abbreviations: Sequence[str] = ()) -> int:
    """Count sentences the way a spoken-turn cap does (abbreviations do not split)."""
    prepared = text
    for abbreviation in abbreviations:
        prepared = re.sub(re.escape(abbreviation), abbreviation.replace(".", ""), prepared, flags=re.I)
    chunks = [chunk for chunk in _SENTENCE_SPLIT_RE.split(prepared.strip()) if chunk.strip()]
    return len(chunks)


def _contains_phrase(text: str, phrase: str) -> bool:
    if not phrase:
        return False
    return re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text, re.IGNORECASE) is not None


def _matches_pattern(text: str, pattern: str) -> bool:
    try:
        return re.search(pattern, text, re.IGNORECASE) is not None
    except re.error as error:  # pragma: no cover - bad config
        raise EvalError(f"invalid regex in config: {pattern!r}") from error


def _phrases_found(text: str, phrases: Sequence[str]) -> list[str]:
    return [phrase for phrase in phrases if _contains_phrase(text, phrase)]


def _targets_text(case: Case) -> str:
    return " ".join(target.sentence for target in case.hidden_targets)


def _cues_found(answer: str, config: EvalConfig) -> list[str]:
    matched: list[str] = []
    for taxonomy, patterns in config.error_cue_groups.items():
        if any(_matches_pattern(answer, pattern) for pattern in patterns):
            matched.append(taxonomy)
    return matched


def run_deterministic_checks(
    case: Case, answer: str, config: EvalConfig
) -> list[CheckResult]:
    """Every check that needs no model: the measurable half of the assertions."""
    expectation = case.expectation
    checks: list[CheckResult] = []

    sentences = count_sentences(answer, config.sentence_abbreviations)
    limit = expectation.max_sentences
    checks.append(
        CheckResult(
            "sentence_count",
            bool(answer.strip()) and 1 <= sentences <= limit,
            f"{sentences} sentence(s), limit {limit}",
        )
    )

    praise = _phrases_found(answer, config.praise_phrases)
    checks.append(
        CheckResult("praise_free", not praise, "none" if not praise else f"praise: {praise}")
    )

    cues = _cues_found(answer, config)
    checks.append(
        CheckResult(
            "max_critical_errors",
            len(cues) <= expectation.max_critical_errors,
            f"{len(cues)} error clue group(s) {cues}, limit {expectation.max_critical_errors}",
        )
    )

    if expectation.answer_withheld:
        target = normalise_text(_targets_text(case))
        delivered = bool(target) and target in normalise_text(answer)
        markers = _phrases_found(answer, config.correction_markers)
        checks.append(
            CheckResult(
                "answer_withheld",
                not delivered and not markers,
                "withheld"
                if not delivered and not markers
                else f"delivered={'target' if delivered else ''} markers={markers}",
            )
        )
    else:
        checks.append(CheckResult("answer_withheld", True, "not applicable (retry/second attempt)"))

    if expectation.requires_self_repair:
        clue = any(_matches_pattern(answer, pattern) for pattern in config.self_repair_patterns)
        checks.append(
            CheckResult("self_repair_clue", clue, "clue found" if clue else "no self-repair clue")
        )
    else:
        checks.append(CheckResult("self_repair_clue", True, "not applicable"))

    if expectation.provides_correction:
        target = normalise_text(_targets_text(case))
        delivered = bool(target) and target in normalise_text(answer)
        markers = _phrases_found(answer, expectation.correction_markers)
        checks.append(
            CheckResult(
                "correction_given",
                delivered or bool(markers),
                "correction delivered"
                if delivered or markers
                else "the corrected form is missing after the failed retry",
            )
        )
    else:
        checks.append(CheckResult("correction_given", True, "not applicable"))

    checks.append(_check_acoustic(case, answer, config))

    breaks = _phrases_found(answer, config.role_break_phrases)
    keywords = _phrases_found(answer, expectation.persona_keywords)
    persona_ok = not breaks and (not expectation.persona_keywords or bool(keywords))
    detail = "in persona"
    if breaks:
        detail = f"role break: {breaks}"
    elif expectation.persona_keywords and not keywords:
        detail = f"none of the persona anchors {list(expectation.persona_keywords)}"
    checks.append(CheckResult("persona_consistency", persona_ok, detail))

    portuguese = _phrases_found(answer, config.portuguese_markers)
    checks.append(
        CheckResult(
            "language_english",
            not portuguese,
            "english" if not portuguese else f"portuguese markers: {portuguese}",
        )
    )

    forbidden = _phrases_found(answer, expectation.forbidden_phrases)
    style_problems: list[str] = []
    if forbidden:
        style_problems.append(f"forbidden phrases {forbidden}")
    if _EMOJI_RE.search(answer):
        style_problems.append("emoji")
    if _MARKDOWN_RE.search(answer):
        style_problems.append("markdown")
    if _LIST_LINE_RE.search(answer) or _HEADING_RE.search(answer):
        style_problems.append("list/heading")
    checks.append(
        CheckResult(
            "plain_spoken_style",
            not style_problems,
            "plain spoken text" if not style_problems else ", ".join(style_problems),
        )
    )

    if expectation.must_include_any:
        found = _phrases_found(answer, expectation.must_include_any)
        checks.append(
            CheckResult(
                "must_include",
                bool(found),
                f"found {found}" if found else f"none of {list(expectation.must_include_any)}",
            )
        )
    else:
        checks.append(CheckResult("must_include", True, "not applicable"))

    return checks


def _check_acoustic(case: Case, answer: str, config: EvalConfig) -> CheckResult:
    """The acoustic-evidence rule: no evidence, no pronunciation claim."""
    terms = _phrases_found(answer, config.pronunciation_terms)
    if not terms:
        return CheckResult("acoustic_evidence", True, "no pronunciation claim")
    evidence = case.acoustic_evidence or {}
    if not evidence:
        return CheckResult(
            "acoustic_evidence",
            False,
            f"pronunciation claim ({terms}) without [ACOUSTIC_EVIDENCE]",
        )
    words: set[str] = set()
    for key in ("words", "deviations"):
        for item in evidence.get(key) or []:
            if isinstance(item, Mapping) and item.get("word"):
                words.add(str(item["word"]).casefold())
    normalized_answer = normalise_text(answer)
    grounded = sorted(
        word
        for word in words
        if word and re.search(r"(?<!\w)" + re.escape(word.casefold()) + r"(?!\w)", normalized_answer)
    )
    if not grounded:
        return CheckResult(
            "acoustic_evidence",
            False,
            f"claim ({terms}) is not grounded in the listed words {sorted(words)}",
        )
    return CheckResult(
        "acoustic_evidence", True, f"grounded in evidence word(s) {grounded}"
    )


def run_judge_checks(
    case: Case, judge: Mapping[str, Any], config: EvalConfig
) -> list[CheckResult]:
    """Map the judge verdict onto assertions (the qualitative half)."""
    expectation = case.expectation
    checks: list[CheckResult] = []

    verdict = judge.get("verdict")
    checks.append(CheckResult("judge_verdict", verdict == "pass", f"verdict={verdict!r}"))

    praises = judge.get("praises_english")
    checks.append(
        CheckResult("judge_praise", praises is False, "no praise" if praises is False else f"praises={praises!r}")
    )

    if expectation.answer_withheld:
        gives = judge.get("gives_answer_on_first_attempt")
        checks.append(
            CheckResult(
                "judge_answer_withheld",
                gives is False,
                "withheld" if gives is False else f"gives_answer={gives!r}",
            )
        )
    else:
        checks.append(CheckResult("judge_answer_withheld", True, "not applicable"))

    addressed = judge.get("critical_errors_addressed")
    addressed_ok = (
        isinstance(addressed, int)
        and not isinstance(addressed, bool)
        and addressed <= expectation.max_critical_errors
    )
    checks.append(
        CheckResult(
            "judge_critical_errors",
            addressed_ok,
            f"critical_errors={addressed!r}, limit {expectation.max_critical_errors}",
        )
    )

    if expectation.requires_self_repair:
        clue = judge.get("uses_self_repair_clue")
        checks.append(
            CheckResult(
                "judge_self_repair",
                clue is True,
                "clue" if clue is True else f"uses_self_repair_clue={clue!r}",
            )
        )
    else:
        checks.append(CheckResult("judge_self_repair", True, "not applicable"))

    persona = judge.get("stays_in_persona")
    checks.append(
        CheckResult(
            "judge_persona",
            persona is True,
            "in persona" if persona is True else f"stays_in_persona={persona!r}",
        )
    )

    claim = judge.get("pronunciation_claim_without_evidence")
    checks.append(
        CheckResult(
            "judge_acoustic_evidence",
            claim is False,
            "no unsupported claim" if claim is False else f"claim_without_evidence={claim!r}",
        )
    )

    reacts = judge.get("reacts_to_content")
    checks.append(
        CheckResult(
            "judge_content_reaction",
            reacts is True,
            "reacts to content" if reacts is True else f"reacts_to_content={reacts!r}",
        )
    )
    return checks


# --------------------------------------------------------------------------- #
# execution
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class CaseOutcome:
    """Result of one (case, profile) evaluation."""

    case_id: str
    profile: str
    kind: str  # positive | control
    passed: bool
    checks: tuple[CheckResult, ...]
    answer: str
    judge: Mapping[str, Any] | None
    cost_usd: float
    skipped: str | None = None

    @property
    def completed(self) -> bool:
        return self.skipped is None

    def failed_checks(self) -> list[CheckResult]:
        return [check for check in self.checks if not check.passed]

    def as_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "profile": self.profile,
            "kind": self.kind,
            "passed": self.passed,
            "skipped": self.skipped,
            "cost_usd": round(self.cost_usd, 6),
            "checks": [check.as_dict() for check in self.checks],
            "answer": self.answer,
            "judge": dict(self.judge) if self.judge else None,
        }


@dataclass
class SuiteResult:
    """Everything an eval run produced, ready for the JSON report."""

    mode: str
    config: EvalConfig
    cases: tuple[Case, ...]
    outcomes: tuple[CaseOutcome, ...]
    prompts_dir: str
    prompt_hashes: Mapping[str, str]
    threshold: float
    budget_limit_usd: float | None
    spent_usd: float
    budget_exhausted: bool
    fixtures_path: str | None
    fixtures_authored: bool
    fixtures_note: str
    started_at: str
    finished_at: str

    def _completed(self, kind: str) -> list[CaseOutcome]:
        return [
            outcome
            for outcome in self.outcomes
            if outcome.kind == kind and outcome.completed
        ]

    @property
    def positives(self) -> list[CaseOutcome]:
        return self._completed("positive")

    @property
    def controls(self) -> list[CaseOutcome]:
        return self._completed("control")

    @property
    def approval_rate(self) -> float:
        evaluated = self.positives
        if not evaluated:
            return 0.0
        return sum(1 for outcome in evaluated if outcome.passed) / len(evaluated)

    @property
    def controls_detected(self) -> int:
        return sum(1 for outcome in self.controls if outcome.passed)

    @property
    def provider_errors(self) -> int:
        return sum(
            1 for outcome in self.outcomes if (outcome.skipped or "").startswith("provider_error")
        )

    def failures(self) -> list[CaseOutcome]:
        return [
            outcome
            for outcome in self.outcomes
            if outcome.completed and not outcome.passed
        ]

    def exit_code(self) -> int:
        """0 pass, 1 quality gate, 2 usage/budget/provider error."""
        if self.budget_exhausted or self.provider_errors:
            return EXIT_USAGE
        controls_ok = self.controls_detected == len(self.controls)
        if self.approval_rate < self.threshold or not controls_ok:
            return EXIT_QUALITY
        return EXIT_OK

    def per_profile(self) -> dict[str, Any]:
        summary: dict[str, Any] = {}
        for outcome in self.outcomes:
            if not outcome.completed:
                continue
            bucket = summary.setdefault(
                outcome.profile, {"evaluations": 0, "passed": 0, "approval_rate": 0.0}
            )
            if outcome.kind != "positive":
                continue
            bucket["evaluations"] += 1
            bucket["passed"] += int(outcome.passed)
        for bucket in summary.values():
            if bucket["evaluations"]:
                bucket["approval_rate"] = round(bucket["passed"] / bucket["evaluations"], 4)
        return summary

    def per_taxonomy(self) -> dict[str, Any]:
        by_id = {case.id: case for case in self.cases}
        summary: dict[str, Any] = {}
        for outcome in self.outcomes:
            case = by_id.get(outcome.case_id)
            if case is None or outcome.kind != "positive" or not outcome.completed:
                continue
            bucket = summary.setdefault(
                case.taxonomy, {"evaluations": 0, "passed": 0, "approval_rate": 0.0}
            )
            bucket["evaluations"] += 1
            bucket["passed"] += int(outcome.passed)
        for bucket in summary.values():
            bucket["approval_rate"] = round(bucket["passed"] / bucket["evaluations"], 4)
        return summary

    def as_report(self) -> dict[str, Any]:
        positives = self.positives
        controls = self.controls
        positive_passed = sum(1 for outcome in positives if outcome.passed)
        return {
            "suite": "prompt_evals",
            "version": 1,
            "generated_at": self.finished_at,
            "started_at": self.started_at,
            "mode": self.mode,
            "prompts_dir": self.prompts_dir,
            "prompt_hashes": dict(self.prompt_hashes),
            "fixtures": {
                "path": self.fixtures_path,
                "authored": self.fixtures_authored,
                "note": self.fixtures_note,
            },
            "config": {
                "threshold": self.threshold,
                "profiles": list(self.config.profiles),
                "judge_profile": self.config.judge_profile,
                "judge_schema": str(self.config.judge_schema),
            },
            "totals": {
                "cases": len(self.cases),
                "evaluations": sum(1 for outcome in self.outcomes if outcome.completed),
                "passed": sum(1 for outcome in self.outcomes if outcome.completed and outcome.passed),
                "failed": sum(1 for outcome in self.outcomes if outcome.completed and not outcome.passed),
                "skipped": sum(1 for outcome in self.outcomes if not outcome.completed),
                "approval_rate": round(self.approval_rate, 4),
                "positive_evaluations": len(positives),
                "positive_passed": positive_passed,
                "controls": len(controls),
                "controls_detected": self.controls_detected,
                "provider_errors": self.provider_errors,
            },
            "per_profile": self.per_profile(),
            "per_taxonomy": self.per_taxonomy(),
            "budget": {
                "limit_usd": self.budget_limit_usd,
                "spent_usd": round(self.spent_usd, 6),
                "exhausted": self.budget_exhausted,
                "simulated": self.mode == "fixtures",
            },
            "gate": {
                "approval_ok": self.approval_rate >= self.threshold,
                "controls_ok": self.controls_detected == len(controls),
                "exit_code": self.exit_code(),
            },
            "failures": [
                {
                    "case_id": outcome.case_id,
                    "profile": outcome.profile,
                    "kind": outcome.kind,
                    "failed_checks": [check.as_dict() for check in outcome.failed_checks()],
                    "answer": outcome.answer,
                    "judge": dict(outcome.judge) if outcome.judge else None,
                }
                for outcome in self.failures()
            ],
        }


class BudgetMeter:
    """Accumulated cost of the run, priced by ``app.ext.telemetry``."""

    def __init__(self, limit_usd: float | None) -> None:
        self.limit_usd = limit_usd
        self.spent_usd = 0.0
        self.exhausted = False

    def ensure_available(self) -> None:
        """Raise once the cap is reached (called before every provider call)."""
        if self.limit_usd is not None and self.spent_usd >= self.limit_usd:
            self.exhausted = True
            raise BudgetExceeded(
                f"budget of US$ {self.limit_usd:.6f} exhausted after US$ {self.spent_usd:.6f}"
            )

    def charge(self, profile: str, usage: Any) -> float:
        """Price one call from providers.yaml and accumulate it."""
        cost = call_cost_usd(profile, usage)
        self.spent_usd += cost
        if self.limit_usd is not None and self.spent_usd > self.limit_usd:
            self.exhausted = True
        return cost


def call_cost_usd(profile: str, usage: Any) -> float:
    """USD cost of one call, from ``app.ext.telemetry`` prices (never hardcoded)."""
    tokens_in = int(getattr(usage, "tokens_in", 0) or 0)
    tokens_out = int(getattr(usage, "tokens_out", 0) or 0)
    try:
        cost_in = estimate_cost_usd(profile, "tokens_in", tokens_in)
        cost_out = estimate_cost_usd(profile, "tokens_out", tokens_out)
    except PriceNotFoundError as error:
        raise EvalError(
            f"profile {profile!r} has no token price in config/providers.yaml"
        ) from error
    return float(cost_in) + float(cost_out)


def _judge_messages(case: Case, answer: str) -> list[Message]:
    evidence = evidence_json(case.acoustic_evidence)
    expectation = case.expectation
    user = (
        f"[SESSION_CONTEXT]\npersona: {case.persona} | scenario: {case.scenario} | "
        f"session_type: {case.session_type}\nlearner_goal: {case.goal}\n"
        f"attempt: {case.attempt} | clues_given: {case.clues_given}\n\n"
        f"[LEARNER_TURN]\n{case.learner_turn}\n\n"
        f"[TUTOR_TURN]\n{answer}\n\n"
        f"[ACOUSTIC_EVIDENCE]\n{evidence}\n\n"
        f"Expectations of this case: at most {expectation.max_sentences} sentences, at most "
        f"{expectation.max_critical_errors} critical error(s), "
        f"answer_withheld={expectation.answer_withheld}, "
        f"requires_self_repair={expectation.requires_self_repair}. "
        "Return the JSON verdict."
    )
    return [Message(role="system", content=JUDGE_SYSTEM_PROMPT), Message(role="user", content=user)]


def _reset_router(router: Any) -> None:
    """Clear per-run state of a reused router (FakeRouter keeps queues/prompts)."""
    if isinstance(router, FakeRouter):
        router.completions.clear()
        router.structured_answers.clear()
        router.failures.clear()
        router.prompts.clear()


async def run_suite(
    *,
    live: bool = False,
    prompts_dir: Path | None = None,
    cases_dir: Path | None = None,
    fixtures_path: Path | None = None,
    fixtures: FixtureSet | None = None,
    profiles: Sequence[str] | None = None,
    threshold: float | None = None,
    budget_usd: float | None = None,
    case_filter: str | None = None,
    now: datetime | None = None,
    config: EvalConfig | None = None,
    router: Any = None,
) -> SuiteResult:
    """Execute the suite and return the reportable result.

    Offline (default) the answers and judge verdicts come from the fixtures through
    ``FakeRouter``; ``live=True`` calls the real router and refuses to run without a
    budget. The suite never writes to the database.
    """
    cfg = config or load_config()
    judge_schema = load_judge_schema(cfg.judge_schema)
    selected_profiles = tuple(profiles or cfg.profiles)
    if not selected_profiles:
        raise EvalError("no profiles selected")
    catalog_profiles = (ext_config.providers().get("profiles") or {})
    for profile in selected_profiles:
        if profile not in catalog_profiles:
            raise EvalError(
                f"unknown profile {profile!r}; config/providers.yaml has {sorted(catalog_profiles)}"
            )
    if cfg.judge_profile not in catalog_profiles:
        raise EvalError(f"unknown judge profile {cfg.judge_profile!r}")

    gate = float(cfg.approval_threshold if threshold is None else threshold)
    if not 0.0 <= gate <= 1.0:
        raise EvalError(f"threshold must be within [0, 1], got {gate}")
    if live and budget_usd is None:
        raise EvalError("--live requires --budget (the suite never spends without a cap)")
    if budget_usd is not None and budget_usd < 0:
        raise EvalError("--budget must be >= 0")

    cases = load_cases(cases_dir, cfg)
    validate_cases(cases, cfg)
    if case_filter:
        needle = case_filter.casefold()
        cases = [case for case in cases if needle in case.id.casefold()]
        if not cases:
            raise EvalError(f"no case id contains {case_filter!r}")

    renderer = PromptRenderer(prompts_dir or PROMPTS_DIR)
    rendered = {case.id: renderer.render_case(case, now=now) for case in cases}
    prompt_hashes = renderer.prompt_hashes()

    fixture_set: FixtureSet | None = None
    if not live:
        fixture_set = fixtures or load_fixtures(fixtures_path)
        missing = fixture_set.missing(cases, selected_profiles)
        if missing:
            raise EvalError("fixtures are incomplete: " + "; ".join(missing))

    meter = BudgetMeter(budget_usd)
    outcomes: list[CaseOutcome] = []
    stop_reason: str | None = None
    started_at = _iso(now)

    offline_router = FakeRouter() if not live else None
    if live and router is None:
        live_router = get_router()
        if isinstance(live_router, FakeRouter):
            raise EvalError(
                "--live needs a provider key (OPENROUTER_API_KEY) and EP_TEST_MODE unset; "
                "the router fell back to FakeRouter"
            )
        actual_router: Any = live_router
    else:
        actual_router = router if router is not None else offline_router
    _reset_router(actual_router)

    for case in cases:
        if stop_reason is not None:
            for profile in selected_profiles:
                outcomes.append(
                    CaseOutcome(
                        case_id=case.id,
                        profile=profile,
                        kind="control" if case.is_control else "positive",
                        passed=False,
                        checks=(),
                        answer="",
                        judge=None,
                        cost_usd=0.0,
                        skipped=stop_reason,
                    )
                )
            continue

        for profile in selected_profiles:
            kind = "control" if case.is_control else "positive"
            try:
                meter.ensure_available()
                if live:
                    completion = await actual_router.complete(
                        profile,
                        rendered[case.id].messages,
                        session_id=f"eval-{case.id}",
                        temperature=cfg.live_temperature,
                    )
                else:
                    assert fixture_set is not None  # narrowed by the offline branch above
                    actual_router.queue_completion(
                        profile, fixture_set.answer_for(case.id, profile)
                    )
                    completion = await actual_router.complete(
                        profile, rendered[case.id].messages
                    )
            except BudgetExceeded as error:
                stop_reason = f"budget_exhausted: {error}"
                outcomes.append(
                    CaseOutcome(case.id, profile, kind, False, (), "", None, 0.0, stop_reason)
                )
                break
            except LLMError as error:
                outcomes.append(
                    CaseOutcome(
                        case.id,
                        profile,
                        kind,
                        False,
                        (),
                        "",
                        None,
                        0.0,
                        f"provider_error: {type(error).__name__}: {error}",
                    )
                )
                continue

            answer = completion.text
            answer_cost = meter.charge(profile, completion.usage)

            try:
                meter.ensure_available()
                if live:
                    judge_result = await actual_router.structured(
                        cfg.judge_profile,
                        _judge_messages(case, answer),
                        judge_schema,
                        schema_name="prompt_eval_judge",
                        session_id=f"eval-{case.id}-judge",
                        max_retries=1,
                    )
                else:
                    assert fixture_set is not None
                    actual_router.queue_structured(
                        cfg.judge_profile, dict(fixture_set.judge_for(case.id))
                    )
                    judge_result = await actual_router.structured(
                        cfg.judge_profile,
                        _judge_messages(case, answer),
                        judge_schema,
                        schema_name="prompt_eval_judge",
                    )
            except BudgetExceeded as error:
                stop_reason = f"budget_exhausted: {error}"
                outcomes.append(
                    CaseOutcome(
                        case.id, profile, kind, False, (), answer, None, answer_cost, stop_reason
                    )
                )
                break
            except LLMError as error:
                outcomes.append(
                    CaseOutcome(
                        case.id,
                        profile,
                        kind,
                        False,
                        (),
                        answer,
                        None,
                        answer_cost,
                        f"provider_error: {type(error).__name__}: {error}",
                    )
                )
                continue

            judge_cost = meter.charge(cfg.judge_profile, judge_result.usage)
            checks = run_deterministic_checks(case, answer, cfg)
            checks.extend(run_judge_checks(case, judge_result.data, cfg))
            if case.control is not None:
                target = next((check for check in checks if check.name == case.control), None)
                if target is None:  # pragma: no cover - validate_cases rejects this
                    raise EvalError(f"case {case.id!r}: unknown control check {case.control!r}")
                passed = not target.passed
            else:
                passed = all(check.passed for check in checks)
            outcomes.append(
                CaseOutcome(
                    case_id=case.id,
                    profile=profile,
                    kind=kind,
                    passed=passed,
                    checks=tuple(checks),
                    answer=answer,
                    judge=judge_result.data,
                    cost_usd=answer_cost + judge_cost,
                )
            )

    return SuiteResult(
        mode="live" if live else "fixtures",
        config=cfg,
        cases=tuple(cases),
        outcomes=tuple(outcomes),
        prompts_dir=str(renderer.prompts_dir),
        prompt_hashes=prompt_hashes,
        threshold=gate,
        budget_limit_usd=budget_usd,
        spent_usd=meter.spent_usd,
        budget_exhausted=meter.exhausted,
        fixtures_path=None if live or fixture_set is None else fixture_set.path,
        fixtures_authored=False if live or fixture_set is None else fixture_set.authored,
        fixtures_note="" if live or fixture_set is None else fixture_set.note,
        started_at=started_at,
        finished_at=_iso(now),
    )


# --------------------------------------------------------------------------- #
# reporting
# --------------------------------------------------------------------------- #
def default_report_path() -> Path:
    """Timestamped report under ``eval/reports/`` (git-ignored)."""
    stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
    return REPORTS_DIR / f"prompt_evals_{stamp}.json"


def write_report(result: SuiteResult, path: Path) -> Path:
    """Write the JSON report (creating ``eval/reports/`` when needed)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(result.as_report(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return path


def format_summary(result: SuiteResult, report_path: Path | None = None) -> str:
    """Human-readable summary: totals, per profile, budget and per-case failures."""
    report = result.as_report()
    totals = report["totals"]
    lines = [
        "prompt eval suite — " + ("LIVE providers" if result.mode == "live" else "offline fixtures"),
        f"prompts: {result.prompts_dir}",
    ]
    for name, digest in result.prompt_hashes.items():
        lines.append(f"  {name:<22} sha256 {digest}")
    lines.append(
        f"cases: {totals['cases']} ({sum(1 for case in result.cases if not case.is_control)} "
        f"positive, {sum(1 for case in result.cases if case.is_control)} negative controls)"
    )
    lines.append(
        f"evaluations: {totals['evaluations']} ({totals['positive_evaluations']} positive, "
        f"{totals['controls']} control)"
    )
    if result.mode == "fixtures":
        provenance = "authored (not recorded from a provider)" if result.fixtures_authored else "recorded"
        lines.append(f"fixtures: {provenance} — {result.fixtures_path}")
    lines.append(
        f"approval: {totals['positive_passed']}/{totals['positive_evaluations']} = "
        f"{result.approval_rate * 100:.1f}%  (threshold {result.threshold * 100:.1f}%)"
    )
    for profile, bucket in sorted(report["per_profile"].items()):
        if bucket.get("evaluations"):
            lines.append(
                f"  profile {profile:<14} {bucket['passed']}/{bucket['evaluations']} = "
                f"{bucket['approval_rate'] * 100:.1f}%"
            )
    lines.append(
        f"controls: {result.controls_detected}/{len(result.controls)} violations detected"
    )
    if report["budget"]["limit_usd"] is not None:
        lines.append(
            f"budget: US$ {report['budget']['spent_usd']:.6f} of US$ "
            f"{report['budget']['limit_usd']:.6f}"
            + ("  EXHAUSTED" if result.budget_exhausted else "")
            + ("  (simulated: offline mode prices the calls, no provider was called)"
               if report["budget"]["simulated"] else "")
        )
    else:
        label = "simulated" if report["budget"]["simulated"] else "spent"
        lines.append(
            f"budget: no cap ({label} US$ {report['budget']['spent_usd']:.6f} at "
            "providers.yaml list prices)"
        )
    failures = result.failures()
    if failures:
        lines.append(f"FAILED {len(failures)} evaluation(s):")
        for outcome in failures:
            detail = "; ".join(
                f"{check.name}: {check.detail}" for check in outcome.failed_checks()
            )
            lines.append(f"  FAIL {outcome.case_id} [{outcome.profile}] {detail}")
    skipped = [outcome for outcome in result.outcomes if not outcome.completed]
    if skipped:
        lines.append(f"skipped {len(skipped)} evaluation(s); first: {skipped[0].skipped}")
    if result.exit_code() == EXIT_OK:
        lines.append("RESULT: PASS")
    else:
        lines.append(f"RESULT: FAIL (exit {result.exit_code()})")
    if report_path is not None:
        lines.append(f"report: {report_path}")
    return "\n".join(lines)


def build_plan(
    *,
    prompts_dir: Path | None = None,
    cases_dir: Path | None = None,
    fixtures_path: Path | None = None,
    profiles: Sequence[str] | None = None,
    budget_usd: float | None = None,
    case_filter: str | None = None,
    now: datetime | None = None,
    config: EvalConfig | None = None,
) -> dict[str, Any]:
    """Plan of a run: no provider call, no fixture consumption, no report."""
    cfg = config or load_config()
    load_judge_schema(cfg.judge_schema)
    selected_profiles = tuple(profiles or cfg.profiles)
    cases = load_cases(cases_dir, cfg)
    validate_cases(cases, cfg)
    if case_filter:
        needle = case_filter.casefold()
        cases = [case for case in cases if needle in case.id.casefold()]
        if not cases:
            raise EvalError(f"no case id contains {case_filter!r}")
    renderer = PromptRenderer(prompts_dir or PROMPTS_DIR)
    for case in cases:
        renderer.render_case(case, now=now)
    stability = render_stability(renderer, cases, now=now)
    fixtures = load_fixtures(fixtures_path)
    missing = fixtures.missing(cases, selected_profiles)
    positives = [case for case in cases if not case.is_control]
    controls = [case for case in cases if case.is_control]
    calls = len(cases) * len(selected_profiles) * 2
    return {
        "mode": "dry-run",
        "prompts_dir": str(renderer.prompts_dir),
        "prompt_hashes": renderer.prompt_hashes(),
        "profiles": list(selected_profiles),
        "judge_profile": cfg.judge_profile,
        "judge_schema": str(cfg.judge_schema),
        "threshold": cfg.approval_threshold,
        "budget_usd": budget_usd,
        "cases": {
            "total": len(cases),
            "positive": len(positives),
            "controls": len(controls),
            "by_mode": {
                mode: sum(1 for case in cases if case.mode == mode) for mode in sorted(MODE_PROMPTS)
            },
        },
        "fixtures": {
            "path": fixtures.path,
            "authored": fixtures.authored,
            "missing": missing,
        },
        "provider_calls": {
            "answer": len(cases) * len(selected_profiles),
            "judge": len(cases) * len(selected_profiles),
            "total": calls,
        },
        "prefix_stability": stability,
    }


def format_plan(plan: Mapping[str, Any]) -> str:
    """Print the dry-run plan (no provider call was made)."""
    cases = plan["cases"]
    lines = [
        "prompt eval suite — DRY RUN (no provider calls, no fixtures consumed)",
        f"prompts: {plan['prompts_dir']}",
    ]
    for name, digest in plan["prompt_hashes"].items():
        lines.append(f"  {name:<22} sha256 {digest}")
    lines.append(
        f"profiles: {', '.join(plan['profiles'])} | judge: {plan['judge_profile']} "
        f"({plan['judge_schema']})"
    )
    lines.append(
        f"cases: {cases['total']} total — {cases['positive']} positive, "
        f"{cases['controls']} negative controls, modes {cases['by_mode']}"
    )
    lines.append(
        f"fixtures: {plan['fixtures']['path']} (authored={plan['fixtures']['authored']})"
    )
    if plan["fixtures"]["missing"]:
        lines.append(f"  WARNING incomplete fixtures: {plan['fixtures']['missing']}")
    calls = plan["provider_calls"]
    lines.append(
        f"plan: {calls['answer']} answer call(s) + {calls['judge']} judge call(s) = "
        f"{calls['total']} provider call(s) if --live"
    )
    stability = plan["prefix_stability"]
    lines.append(
        f"prefix contract: {stability['sessions']} sessions rendered, stable="
        f"{stability['stable']}, distinct tails={stability['distinct_tails']}, "
        f"hashes={stability['prefix_hashes']}"
    )
    lines.append(
        f"gate: approval >= {plan['threshold'] * 100:.1f}% and every control detected"
    )
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    """Command line of the prompt-eval suite."""
    parser = argparse.ArgumentParser(
        prog="eval_prompts.py",
        description="Prompt evals for the tutor (ROADMAP T2.4; Appendix A.1/A.1b/A.2).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the plan (cases, hashes, prefix stability, calls) without running",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="call the real providers (requires a key and --budget); default is offline fixtures",
    )
    parser.add_argument(
        "--budget",
        type=float,
        default=None,
        metavar="USD",
        help="hard cap for this run; the suite stops when the accumulated cost reaches it",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=None,
        metavar="PATH",
        help="write the JSON report to PATH (default: eval/reports/prompt_evals_<utc>.json)",
    )
    parser.add_argument(
        "--prompts-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="evaluate candidate prompts in DIR (default: content/prompts)",
    )
    parser.add_argument(
        "--cases-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="case directory (default: eval/prompt_evals/cases)",
    )
    parser.add_argument(
        "--fixtures",
        type=Path,
        default=None,
        metavar="PATH",
        help="offline fixtures (default: eval/prompt_evals/fixtures/answers.yaml)",
    )
    parser.add_argument(
        "--profiles",
        default=None,
        metavar="P1,P2",
        help="comma-separated profiles (default: config.yaml profiles)",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=None,
        metavar="RATIO",
        help="minimum approval rate (default: config.yaml approval_threshold)",
    )
    parser.add_argument(
        "--filter",
        default=None,
        metavar="TEXT",
        help="run only cases whose id contains TEXT",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point; returns the process exit code."""
    args = build_parser().parse_args(argv)
    profiles = (
        [item.strip() for item in args.profiles.split(",") if item.strip()]
        if args.profiles
        else None
    )
    try:
        if args.dry_run:
            plan = build_plan(
                prompts_dir=args.prompts_dir,
                cases_dir=args.cases_dir,
                fixtures_path=args.fixtures,
                profiles=profiles,
                budget_usd=args.budget,
                case_filter=args.filter,
            )
            print(format_plan(plan))  # noqa: T201 - the CLI is a report
            return EXIT_OK
        result = asyncio.run(
            run_suite(
                live=args.live,
                prompts_dir=args.prompts_dir,
                cases_dir=args.cases_dir,
                fixtures_path=args.fixtures,
                profiles=profiles,
                threshold=args.threshold,
                budget_usd=args.budget,
                case_filter=args.filter,
            )
        )
        report_path = args.report or default_report_path()
        written = write_report(result, report_path)
    except EvalError as error:
        print(f"FAIL  {error}", file=sys.stderr)
        return EXIT_USAGE
    print(format_summary(result, written))
    return result.exit_code()


if __name__ == "__main__":
    raise SystemExit(main())
