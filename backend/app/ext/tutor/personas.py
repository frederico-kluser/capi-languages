"""Friction personas and pragmatics scenarios for the tutor (ROADMAP §7 T3.1).

The pedagogical content lives in ``content/personas.yaml`` and
``content/scenarios/pragmatics.yaml`` (T0.4), validated against
``content/schemas/content_personas.json`` / ``content_pragmatics.json``.  This
module is the typed, *validating* view of that content:

* :func:`load_personas` / :func:`load_scenarios` parse the YAML into frozen
  dataclasses and reject anything the schema forbids (unknown ids, a scenario
  pointing at a persona that does not exist, a chunk count outside 3–5…);
* :func:`pick_scenario` chooses the scenario of a target speech act
  deterministically, so the same session always gets the same scenario;
* :func:`render_persona_block` / :func:`render_scenario_block` render the
  *English* prompt fragment that goes into the static prefix of the tutor
  context (see :mod:`app.ext.tutor.prompting`).

Nothing here hardcodes content: person ids, registers, speech acts and rules all
come from the canonical YAML (preâmbulo, rule 5).  The language convention of
``personas.yaml`` is respected literally — ``role_pt``/``friction_traits`` are
Portuguese UI text and never enter the prompt; ``behavior_rules``, ``never``,
``push_back_on`` and ``opening_line`` are English prompt fragments and do.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from app.ext.core import config as ext_config

#: The six corporate speech acts of §4.2/§7 T0.4 (mirrors the JSON Schema enum).
SPEECH_ACTS: tuple[str, ...] = (
    "refuse_deadline",
    "disagree_politely",
    "negotiate_scope",
    "give_negative_feedback",
    "calibrated_hedging",
    "take_hold_turn",
)

#: Registers of ``content_personas.json`` and ``content_pragmatics.json``.
REGISTERS: tuple[str, ...] = ("casual", "neutral", "formal")

#: ``max_reply_sentences`` ceiling of the persona schema (anti-sycophancy cap).
MAX_REPLY_SENTENCES = 3

#: Bounds the scenario schema imposes on ``turns_max``.
MIN_TURNS_MAX, MAX_TURNS_MAX = 3, 10


class TutorContentError(ValueError):
    """``content/personas.yaml`` or ``content/scenarios`` violates its schema."""


@dataclass(frozen=True, slots=True)
class Persona:
    """One friction persona (``content/personas.yaml``)."""

    id: str
    name: str
    role_pt: str
    register: str
    friction_traits: tuple[str, ...]
    behavior_rules: tuple[str, ...]
    opening_line: str
    push_back_on: tuple[str, ...]
    never: tuple[str, ...]
    max_reply_sentences: int
    target_acts: tuple[str, ...]
    source: str


@dataclass(frozen=True, slots=True)
class Chunk:
    """One useful chunk of a scenario (English text + register + function)."""

    text: str
    register: str
    function_pt: str


@dataclass(frozen=True, slots=True)
class SuccessCriterion:
    """One observable success criterion of a scenario."""

    id: str
    observable_pt: str
    pass_pt: str


@dataclass(frozen=True, slots=True)
class Scenario:
    """One role-play scenario (``content/scenarios/pragmatics.yaml``)."""

    id: str
    speech_act: str
    title: str
    situation_pt: str
    target_act_pt: str
    pb_trap_pt: str
    chunks: tuple[Chunk, ...]
    success_criteria: tuple[SuccessCriterion, ...]
    persona: str
    turns_max: int
    source: str


@dataclass(frozen=True, slots=True)
class SpeechAct:
    """One speech act of the scenario catalog."""

    id: str
    label_pt: str
    definition_pt: str
    source: str


@dataclass(frozen=True, slots=True)
class PersonaCatalog:
    """Every persona plus the global anti-sycophancy rules."""

    personas: tuple[Persona, ...]
    global_rules: tuple[tuple[str, str], ...]

    def __iter__(self) -> Iterator[Persona]:
        return iter(self.personas)

    def __len__(self) -> int:
        return len(self.personas)

    def ids(self) -> tuple[str, ...]:
        return tuple(persona.id for persona in self.personas)

    def get(self, persona_id: str) -> Persona:
        """Return one persona by id, or raise :class:`TutorContentError`."""
        for persona in self.personas:
            if persona.id == persona_id:
                return persona
        raise TutorContentError(
            f"unknown persona {persona_id!r}; known: {', '.join(self.ids())}"
        )


@dataclass(frozen=True, slots=True)
class ScenarioCatalog:
    """Every scenario of the pragmatics catalog plus its speech acts."""

    scenarios: tuple[Scenario, ...]
    speech_acts: tuple[SpeechAct, ...]

    def __iter__(self) -> Iterator[Scenario]:
        return iter(self.scenarios)

    def __len__(self) -> int:
        return len(self.scenarios)

    def ids(self) -> tuple[str, ...]:
        return tuple(scenario.id for scenario in self.scenarios)

    def get(self, scenario_id: str) -> Scenario:
        """Return one scenario by id, or raise :class:`TutorContentError`."""
        for scenario in self.scenarios:
            if scenario.id == scenario_id:
                return scenario
        raise TutorContentError(
            f"unknown scenario {scenario_id!r}; known: {', '.join(self.ids())}"
        )

    def of_act(self, speech_act: str) -> tuple[Scenario, ...]:
        """Scenarios that train ``speech_act`` (empty when the act is unknown)."""
        return tuple(
            scenario for scenario in self.scenarios if scenario.speech_act == speech_act
        )

    def speech_act_ids(self) -> tuple[str, ...]:
        return tuple(act.id for act in self.speech_acts)

    def speech_act(self, speech_act_id: str) -> SpeechAct:
        for act in self.speech_acts:
            if act.id == speech_act_id:
                return act
        raise TutorContentError(
            f"unknown speech act {speech_act_id!r}; known: "
            f"{', '.join(self.speech_act_ids())}"
        )


# --------------------------------------------------------------------------- #
# Loading and validation
# --------------------------------------------------------------------------- #
def _as_str(data: dict[str, Any], key: str, where: str, *, minimum: int = 1) -> str:
    value = data.get(key)
    if not isinstance(value, str) or len(value.strip()) < minimum:
        raise TutorContentError(f"{where}.{key} must be a string of >= {minimum} chars")
    return value.strip()


def _as_str_tuple(data: dict[str, Any], key: str, where: str, *, minimum: int = 1) -> tuple[str, ...]:
    value = data.get(key)
    if not isinstance(value, list) or not value:
        raise TutorContentError(f"{where}.{key} must be a non-empty list")
    items: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or len(item.strip()) < minimum:
            raise TutorContentError(
                f"{where}.{key}[{index}] must be a string of >= {minimum} chars"
            )
        items.append(item.strip())
    return tuple(items)


def _as_enum(data: dict[str, Any], key: str, where: str, allowed: tuple[str, ...]) -> str:
    value = data.get(key)
    if value not in allowed:
        raise TutorContentError(f"{where}.{key} must be one of {', '.join(allowed)}, got {value!r}")
    return str(value)


def _as_int(data: dict[str, Any], key: str, where: str, *, low: int, high: int) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise TutorContentError(f"{where}.{key} must be an integer, got {value!r}")
    if not low <= value <= high:
        raise TutorContentError(f"{where}.{key} must be within {low}..{high}, got {value}")
    return value


def _id_pattern_ok(persona_id: str, where: str) -> str:
    if not persona_id or not persona_id[0].islower():
        raise TutorContentError(f"{where}.id must start with a lowercase letter")
    if not all(char.isalnum() or char == "_" for char in persona_id):
        raise TutorContentError(f"{where}.id must be snake_case, got {persona_id!r}")
    return persona_id


def _parse_persona(raw: Any, index: int) -> Persona:
    where = f"personas[{index}]"
    if not isinstance(raw, dict):
        raise TutorContentError(f"{where} must be a mapping")
    persona_id = _id_pattern_ok(_as_str(raw, "id", where), where)
    max_sentences = _as_int(
        raw, "max_reply_sentences", where, low=1, high=MAX_REPLY_SENTENCES
    )
    target_acts = _as_str_tuple(raw, "target_acts", where)
    for act in target_acts:
        if act not in SPEECH_ACTS:
            raise TutorContentError(
                f"{where}.target_acts contains unknown speech act {act!r}; "
                f"known: {', '.join(SPEECH_ACTS)}"
            )
    return Persona(
        id=persona_id,
        name=_as_str(raw, "name", where, minimum=3),
        role_pt=_as_str(raw, "role_pt", where, minimum=20),
        register=_as_enum(raw, "register", where, REGISTERS),
        friction_traits=_as_str_tuple(raw, "friction_traits", where, minimum=5),
        behavior_rules=_as_str_tuple(raw, "behavior_rules", where, minimum=15),
        opening_line=_as_str(raw, "opening_line", where, minimum=10),
        push_back_on=_as_str_tuple(raw, "push_back_on", where, minimum=3),
        never=_as_str_tuple(raw, "never", where, minimum=5),
        max_reply_sentences=max_sentences,
        target_acts=target_acts,
        source=_as_str(raw, "source", where, minimum=7),
    )


def load_personas() -> PersonaCatalog:
    """Parse and validate ``content/personas.yaml`` (ROADMAP §7 T0.4/T3.1)."""
    raw = ext_config.read_yaml("content/personas.yaml")
    if raw.get("content_schema") != "content_personas":
        raise TutorContentError("content/personas.yaml must declare content_schema: content_personas")
    entries = raw.get("personas")
    if not isinstance(entries, list) or not entries:
        raise TutorContentError("content/personas.yaml must declare at least one persona")
    personas: list[Persona] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        persona = _parse_persona(entry, index)
        if persona.id in seen:
            raise TutorContentError(f"duplicate persona id {persona.id!r}")
        seen.add(persona.id)
        personas.append(persona)
    rules: list[tuple[str, str]] = []
    for index, rule in enumerate(raw.get("global_rules") or []):
        if not isinstance(rule, dict):
            raise TutorContentError(f"global_rules[{index}] must be a mapping")
        rules.append(
            (
                _as_str(rule, "id", f"global_rules[{index}]"),
                _as_str(rule, "rule_pt", f"global_rules[{index}]", minimum=20),
            )
        )
    return PersonaCatalog(personas=tuple(personas), global_rules=tuple(rules))


def _parse_chunk(raw: Any, where: str) -> Chunk:
    if not isinstance(raw, dict):
        raise TutorContentError(f"{where} must be a mapping")
    return Chunk(
        text=_as_str(raw, "text", where, minimum=5),
        register=_as_enum(raw, "register", where, ("casual", "native", "formal")),
        function_pt=_as_str(raw, "function_pt", where, minimum=4),
    )


def _parse_criterion(raw: Any, where: str) -> SuccessCriterion:
    if not isinstance(raw, dict):
        raise TutorContentError(f"{where} must be a mapping")
    return SuccessCriterion(
        id=_id_pattern_ok(_as_str(raw, "id", where), where),
        observable_pt=_as_str(raw, "observable_pt", where, minimum=20),
        pass_pt=_as_str(raw, "pass_pt", where, minimum=15),
    )


def _parse_scenario(raw: Any, index: int, personas: PersonaCatalog) -> Scenario:
    where = f"scenarios[{index}]"
    if not isinstance(raw, dict):
        raise TutorContentError(f"{where} must be a mapping")
    scenario_id = _as_str(raw, "id", where)
    if not scenario_id.startswith("prag_"):
        raise TutorContentError(f"{where}.id must look like prag_<act>_<nn>, got {scenario_id!r}")
    chunks_raw = raw.get("chunks")
    if not isinstance(chunks_raw, list) or not 3 <= len(chunks_raw) <= 5:
        raise TutorContentError(f"{where}.chunks must contain 3 to 5 items")
    criteria_raw = raw.get("success_criteria")
    if not isinstance(criteria_raw, list) or len(criteria_raw) < 2:
        raise TutorContentError(f"{where}.success_criteria must contain at least 2 items")
    persona_id = _as_str(raw, "persona", where)
    if persona_id not in personas.ids():
        raise TutorContentError(
            f"{where}.persona {persona_id!r} does not exist in content/personas.yaml; "
            f"known: {', '.join(personas.ids())}"
        )
    return Scenario(
        id=scenario_id,
        speech_act=_as_enum(raw, "speech_act", where, SPEECH_ACTS),
        title=_as_str(raw, "title", where, minimum=10),
        situation_pt=_as_str(raw, "situation_pt", where, minimum=30),
        target_act_pt=_as_str(raw, "target_act_pt", where, minimum=30),
        pb_trap_pt=_as_str(raw, "pb_trap_pt", where, minimum=30),
        chunks=tuple(
            _parse_chunk(chunk, f"{where}.chunks[{position}]")
            for position, chunk in enumerate(chunks_raw)
        ),
        success_criteria=tuple(
            _parse_criterion(item, f"{where}.success_criteria[{position}]")
            for position, item in enumerate(criteria_raw)
        ),
        persona=persona_id,
        turns_max=_as_int(raw, "turns_max", where, low=MIN_TURNS_MAX, high=MAX_TURNS_MAX),
        source=_as_str(raw, "source", where, minimum=7),
    )


def load_scenarios(personas: PersonaCatalog | None = None) -> ScenarioCatalog:
    """Parse and validate ``content/scenarios/pragmatics.yaml``.

    Every scenario must point at a persona that exists in
    ``content/personas.yaml`` — the cross-file check ``lint_content.py`` performs
    for the data, repeated here because the tutor resolves the pair at runtime.
    """
    catalog = personas if personas is not None else load_personas()
    raw = ext_config.read_yaml("content/scenarios/pragmatics.yaml")
    if raw.get("content_schema") != "content_pragmatics":
        raise TutorContentError(
            "content/scenarios/pragmatics.yaml must declare content_schema: content_pragmatics"
        )
    acts_raw = raw.get("speech_acts")
    if not isinstance(acts_raw, list) or not acts_raw:
        raise TutorContentError("content/scenarios/pragmatics.yaml must declare speech_acts")
    acts: list[SpeechAct] = []
    for index, entry in enumerate(acts_raw):
        if not isinstance(entry, dict):
            raise TutorContentError(f"speech_acts[{index}] must be a mapping")
        act_id = _as_enum(entry, "id", f"speech_acts[{index}]", SPEECH_ACTS)
        acts.append(
            SpeechAct(
                id=act_id,
                label_pt=_as_str(entry, "label_pt", f"speech_acts[{index}]", minimum=3),
                definition_pt=_as_str(
                    entry, "definition_pt", f"speech_acts[{index}]", minimum=20
                ),
                source=_as_str(entry, "source", f"speech_acts[{index}]", minimum=7),
            )
        )
    entries = raw.get("scenarios")
    if not isinstance(entries, list) or not entries:
        raise TutorContentError("content/scenarios/pragmatics.yaml must declare scenarios")
    scenarios: list[Scenario] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        scenario = _parse_scenario(entry, index, catalog)
        if scenario.id in seen:
            raise TutorContentError(f"duplicate scenario id {scenario.id!r}")
        seen.add(scenario.id)
        scenarios.append(scenario)
    return ScenarioCatalog(scenarios=tuple(scenarios), speech_acts=tuple(acts))


@lru_cache(maxsize=1)
def default_personas() -> PersonaCatalog:
    """Process-wide validated persona catalog (read once, never edited at runtime)."""
    return load_personas()


@lru_cache(maxsize=1)
def default_scenarios() -> ScenarioCatalog:
    """Process-wide validated scenario catalog (read once, lazily)."""
    return load_scenarios(default_personas())


def clear_catalog_cache() -> None:
    """Drop the cached catalogs (tests that rewrite ``content/``)."""
    default_personas.cache_clear()
    default_scenarios.cache_clear()


# --------------------------------------------------------------------------- #
# Selection
# --------------------------------------------------------------------------- #
def _stable_index(key: str, size: int) -> int:
    """Deterministic index in ``0..size-1`` derived from ``key`` (no RNG state)."""
    if size <= 0:
        raise TutorContentError("cannot index into an empty candidate list")
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return int(digest, 16) % size


def pick_scenario(
    speech_act: str | None = None,
    *,
    exclude: tuple[str, ...] | set[str] | None = None,
    persona: str | None = None,
    seed: str | None = None,
    catalog: ScenarioCatalog | None = None,
) -> Scenario:
    """Choose a scenario for a target speech act (ROADMAP §7 T3.1).

    Deterministic by design: with the same ``seed`` (the session id), speech act,
    exclusion set and persona, the same scenario is returned — a reconnecting
    voice session never changes the role-play under the learner's feet.  When
    ``seed`` is omitted the choice is still deterministic (it is derived from the
    filters themselves) instead of depending on process-wide RNG state.
    """
    scenarios = catalog if catalog is not None else load_scenarios()
    if speech_act is not None and speech_act not in SPEECH_ACTS:
        raise TutorContentError(
            f"unknown speech act {speech_act!r}; known: {', '.join(SPEECH_ACTS)}"
        )
    skipped = set(exclude or ())
    candidates = [
        scenario
        for scenario in scenarios.scenarios
        if scenario.id not in skipped and (speech_act is None or scenario.speech_act == speech_act)
    ]
    if persona is not None:
        preferred = [scenario for scenario in candidates if scenario.persona == persona]
        if preferred:
            candidates = preferred
    if not candidates:
        raise TutorContentError(
            f"no scenario left for speech_act={speech_act!r} persona={persona!r} "
            f"exclude={sorted(skipped)!r}"
        )
    key = seed if seed is not None else f"{speech_act}|{persona}|{sorted(skipped)}"
    return candidates[_stable_index(key, len(candidates))]


def pick_scenario_for_act(
    speech_act: str, *, seed: str | None = None, catalog: ScenarioCatalog | None = None
) -> Scenario:
    """``pick_scenario`` restricted to one speech act (explicit-name variant)."""
    return pick_scenario(speech_act, seed=seed, catalog=catalog)


def random_scenario(
    *,
    catalog: ScenarioCatalog | None = None,
    rng: random.Random | None = None,
) -> Scenario:
    """Uniformly random scenario — for offline tooling only (never for a session).

    Sessions use :func:`pick_scenario`, whose result is reproducible; this helper
    exists so an operator (or a future "surprise me" button) can sample with a
    seeded :class:`random.Random` without duplicating the filter logic.
    """
    scenarios = catalog if catalog is not None else load_scenarios()
    generator = rng or random.Random()  # noqa: S311 - not cryptographic, not a session
    return generator.choice(list(scenarios.scenarios))


# --------------------------------------------------------------------------- #
# Prompt rendering (English fragments for the static prefix)
# --------------------------------------------------------------------------- #
def _bullets(items: tuple[str, ...]) -> list[str]:
    return [f"- {item}" for item in items]


def _one_line(text: str) -> str:
    return " ".join(text.split())


def render_persona_block(persona: Persona) -> str:
    """Render the English persona block used in the tutor prefix.

    Only the English fields of ``personas.yaml`` enter the prompt (see the file's
    language convention): ``behavior_rules``, ``never``, ``push_back_on``,
    ``opening_line`` and the caps.  ``role_pt`` and ``friction_traits`` stay in the
    UI.
    """
    lines = [
        "[PERSONA]",
        f"name: {persona.name}",
        f"register: {persona.register}",
        f"opening_line: {persona.opening_line}",
        "behavior_rules:",
        *_bullets(persona.behavior_rules),
        "never:",
        *_bullets(persona.never),
        f"push_back_on: {', '.join(persona.push_back_on)}",
        f"max_reply_sentences: {persona.max_reply_sentences}",
        f"target_acts: {', '.join(persona.target_acts)}",
    ]
    return "\n".join(lines)


def render_scenario_block(
    scenario: Scenario, *, speech_act: SpeechAct | None = None
) -> str:
    """Render the English scenario block used in the tutor prefix.

    The briefing itself (``situation_pt``) is Portuguese by design — it is the
    situation the learner walks into, written in their native language.  It is
    labelled as a briefing so the tutor reads it without echoing or translating
    it, which keeps the conversation in English (``tutor_core.txt``, LANGUAGE).
    """
    act_label = f" · act: {speech_act.label_pt}" if speech_act is not None else ""
    lines = [
        "[SCENARIO]",
        f"id: {scenario.id}",
        f"speech_act: {scenario.speech_act}{act_label}",
        f"turn_cap: {scenario.turns_max}",
        f"success_criteria: {', '.join(item.id for item in scenario.success_criteria)}",
        "briefing_pt (read-only context for you; the learner sees it in the app):",
        _one_line(scenario.situation_pt),
    ]
    return "\n".join(lines)


__all__ = [
    "MAX_REPLY_SENTENCES",
    "MAX_TURNS_MAX",
    "MIN_TURNS_MAX",
    "REGISTERS",
    "SPEECH_ACTS",
    "Chunk",
    "Persona",
    "PersonaCatalog",
    "Scenario",
    "ScenarioCatalog",
    "SpeechAct",
    "SuccessCriterion",
    "TutorContentError",
    "clear_catalog_cache",
    "default_personas",
    "default_scenarios",
    "load_personas",
    "load_scenarios",
    "pick_scenario",
    "pick_scenario_for_act",
    "random_scenario",
    "render_persona_block",
    "render_scenario_block",
]
