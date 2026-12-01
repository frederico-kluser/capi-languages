"""Tests of the anti-sycophancy tutor and its agentic tools (ROADMAP §7 T3.1).

The suite exercises the *rules*, not the wiring:

* the static prefix is byte-identical on every turn of a session and the tail
  always carries ``[HIDDEN_TARGETS]`` and ``[ACOUSTIC_EVIDENCE]`` (§3.4, T2.4);
* ``content/personas.yaml`` and ``content/scenarios/pragmatics.yaml`` are
  validated, and an unknown id never starts a silent fallback session;
* the five OpenLingo tools are typed, their JSON Schema and their dataclass
  agree, and the persisting ones really persist (``ep.activities``, memory
  store);
* the post-checks enforce no praise, one critical error and at most three
  sentences, and the service regenerates at most once;
* ``session.ended`` carries the per-utterance transcript, and the ENDING block
  is requested **exactly once** no matter how the session ends.

No test touches the network or a paid provider: the router is ``FakeRouter``
and ``readArticle`` runs on ``httpx.MockTransport``.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import httpx
import jsonschema
import pytest
from sqlalchemy import select

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
ROUTER_PACKAGE = REPO_ROOT / "packages" / "llm_router"
for path in (str(BACKEND_DIR), str(REPO_ROOT), str(ROUTER_PACKAGE)):
    if path not in sys.path:
        sys.path.insert(0, path)

from app.ext.db.models import Activity, ProviderUsage  # noqa: E402
from app.ext.events.bus import EventBus  # noqa: E402
from app.ext.tutor import guardrails, memory, personas, prompting, service, tools  # noqa: E402
from app.ext.tutor.guardrails import (  # noqa: E402
    DEFAULT_PRAISE_PHRASES,
    FALLBACK_REPAIR_PROMPT,
    REGENERATION_NUDGE,
    ReplyPolicy,
    count_corrections,
    default_policy,
    enforce_reply_policy,
    find_praise,
    policy_for,
    praise_phrases_from_env,
    split_sentences,
)
from app.ext.tutor.memory import (  # noqa: E402
    MAX_MEMORIES,
    InMemoryMemoryStore,
    JsonFileMemoryStore,
    MemoryEntry,
    MemoryStoreError,
    normalise,
)
from app.ext.tutor.personas import (  # noqa: E402
    SPEECH_ACTS,
    ScenarioCatalog,
    TutorContentError,
    default_personas,
    default_scenarios,
    load_personas,
    load_scenarios,
    pick_scenario,
    render_persona_block,
    render_scenario_block,
)
from app.ext.tutor.prompting import (  # noqa: E402
    CORE_PROMPT,
    DEFAULT_HISTORY_TURNS,
    MAX_HIDDEN_TARGETS,
    TAIL_PROMPT,
    HiddenTarget,
    PromptError,
    PromptTemplateError,
    Turn,
    build_context,
    read_prompt_file,
    render_evidence,
    render_targets,
    taxonomy_keys,
)
from app.ext.tutor.service import (  # noqa: E402
    ENDING_REQUEST,
    ENDING_TRIGGER,
    SESSION_ENDED_EVENT,
    SessionEndedError,
    TutorError,
    TutorSession,
    UnknownSessionError,
    end_session,
    is_ending_request,
    reset_registry,
    resolve_profile,
    run_turn,
    scenario_targets,
    start_session,
    utterance_transcript,
)
from app.ext.tutor.tools import (  # noqa: E402
    TOOL_NAMES,
    ToolContext,
    ToolError,
    activity_types,
    execute_tool,
    extract_readable,
    fetch_article,
    html_to_text,
    strand_for,
    tool_definitions,
    tool_specs,
    validate_article_url,
)
from llm_router import FakeRouter, set_router  # noqa: E402

SESSION_ID = "6f1d0c1e-7a1f-4b0c-9d3e-2f5a8c4b7e11"
USER_ID = 42
CLEAN_REPLY = "That claim has no number behind it. Which number should I remember?"


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def tutor_environment(monkeypatch: pytest.MonkeyPatch):
    """Isolate the process-wide registry, memory store and praise blocklist."""
    monkeypatch.delenv("EP_TUTOR_PRAISE_BLOCKLIST", raising=False)
    monkeypatch.setenv("EP_TUTOR_MEMORY_STORE", "memory")
    personas.clear_catalog_cache()
    memory.set_memory_store(InMemoryMemoryStore())
    reset_registry()
    yield
    memory.set_memory_store(None)
    set_router(None)
    reset_registry()
    personas.clear_catalog_cache()


@pytest.fixture
def router() -> FakeRouter:
    """Deterministic router installed process-wide (the service takes it too)."""
    fake = FakeRouter(default_text=CLEAN_REPLY)
    set_router(fake)
    return fake


@pytest.fixture
def store() -> InMemoryMemoryStore:
    in_memory = InMemoryMemoryStore()
    memory.set_memory_store(in_memory)
    return in_memory


def _start(**overrides) -> TutorSession:
    params = {
        "session_id": SESSION_ID,
        "user_id": USER_ID,
        "speech_act": "refuse_deadline",
        "kind": "roleplay",
        "goal": "Lead the migration without lying about dates",
    }
    params.update(overrides)
    return start_session(**params)


def _tool_context(tutor_session, **overrides) -> ToolContext:
    params = {
        "user_id": tutor_session.user_id,
        "session_id": tutor_session.session_id,
        "memory": tutor_session.memory,
    }
    params.update(overrides)
    return ToolContext(**params)


def _ending_requests(router: FakeRouter) -> int:
    """How many times the ENDING block was put in front of the model."""
    return sum(
        1
        for _profile, messages in router.prompts
        if any(message.content == ENDING_REQUEST for message in messages)
    )


# --------------------------------------------------------------------------- #
# A. Prefix and tail
# --------------------------------------------------------------------------- #
def test_package_exports_resolve():
    """Every name of ``app.ext.tutor.__all__`` is importable (the T3.3 seam)."""
    import app.ext.tutor as package

    missing = [name for name in package.__all__ if getattr(package, name, None) is None]
    assert missing == []
    assert "build_context" in package.__all__
    assert "start_session" in package.__all__
    assert "run_turn" in package.__all__
    assert "end_session" in package.__all__
    assert "tool_definitions" in package.__all__
    assert "execute_tool" in package.__all__
    assert "tutor_system_prompt" in package.__all__

@pytest.mark.asyncio
async def test_prefix_hash_is_stable_across_ten_turns(router: FakeRouter):
    session = _start()
    hashes = {
        (await run_turn(session.session_id, f"turn {index}", record_telemetry=False)).prefix_sha256
        for index in range(10)
    }
    assert len(hashes) == 1
    assert hashes.pop() == session.prefix_sha256()
    assert session.turn_index == 10


def test_prefix_is_the_rendered_core_prompt_and_nothing_else():
    core = read_prompt_file(CORE_PROMPT)
    session = _start()
    context = build_context(session, [])
    assert context.prefix == core
    assert context.prefix_sha256 == hashlib.sha256(core.encode("utf-8")).hexdigest()
    # The session identity lives in the tail, never in the prefix.
    assert session.persona.id not in context.prefix
    assert (session.scenario.id if session.scenario else "") not in context.prefix


@pytest.mark.asyncio
async def test_prefix_does_not_change_with_history(router: FakeRouter):
    session = _start()
    empty = build_context(session, [])
    for index in range(4):
        await run_turn(session.session_id, f"utterance {index}", record_telemetry=False)
    later = build_context(session, session.history)
    assert later.prefix == empty.prefix
    assert later.prefix_sha256 == empty.prefix_sha256
    assert later.tail != empty.tail


def test_prefix_is_shared_by_every_session():
    """Option A: one prefix per prompt version, whatever the persona is (K2 §5)."""
    first = _start(session_id="session-a", persona="busy_client", scenario="prag_refuse_01")
    second = _start(session_id="session-b", persona="busy_client", scenario="prag_refuse_01")
    other = _start(
        session_id="session-c", persona="toastmasters_evaluator", scenario="prag_disagree_01"
    )
    hashes = {
        build_context(session, []).prefix_sha256 for session in (first, second, other)
    }
    assert len(hashes) == 1
    # Everything that differs between the two learners is in the tail.
    assert build_context(first, []).tail != build_context(other, []).tail
    assert "busy_client" in build_context(first, []).tail
    assert "toastmasters_evaluator" in build_context(other, []).tail


def test_tail_carries_hidden_targets_and_acoustic_evidence():
    session = _start()
    evidence = {
        "engine": "azure",
        "utterance_id": "9f1d0c1e-7a1f-4b0c-9d3e-2f5a8c4b7e11",
        "mode": "spontaneous",
        "overall": {"accuracy_score": 71.5},
        "words": [],
        "deviations": [
            {
                "taxonomy": "pb_epenthesis",
                "word": "speak",
                "expected_ipa": "spiːk",
                "heard_ipa": "ispiːk",
                "score": 41,
                "rule": "prothesis before /s/ + consonant",
            }
        ],
    }
    context = build_context(session, [Turn("user", "we shipped it")], acoustic_evidence=evidence)
    assert "[HIDDEN_TARGETS]" in context.tail
    assert "[ACOUSTIC_EVIDENCE]" in context.tail
    assert "pragmatic_hedging/refuse_deadline" in context.tail
    target = session.hidden_targets[0].text
    assert f"- {target} (pattern: pragmatic_hedging/refuse_deadline)" in context.tail
    rendered = context.tail.split("[ACOUSTIC_EVIDENCE]\n", 1)[1].strip()
    assert json.loads(rendered) == evidence
    assert '{"' in rendered and ", " not in rendered.split("\n")[0]  # compact JSON
    # The session line of the canonical tail template is filled in too.
    assert f"persona: {session.persona.id}" in context.tail
    assert "session_type: roleplay" in context.tail
    # Persona and scenario travel in the tail, as Appendix A.1/A.2 require.
    assert "[PERSONA]" in context.tail
    assert "[SCENARIO]" in context.tail
    assert session.persona.name in context.tail
    assert session.hidden_targets[0].text in context.tail


def test_tail_says_none_without_evidence_or_targets():
    session = _start()
    context = build_context(session, [], hidden_targets=(), acoustic_evidence=None)
    assert "- none" in context.tail
    assert context.tail.rstrip().endswith("none")


def test_tail_is_the_last_message_and_history_is_capped():
    session = _start()
    history = [Turn("user" if index % 2 == 0 else "assistant", f"line {index}") for index in range(20)]
    context = build_context(session, history, history_turns=6)
    assert context.messages[0].role == "system"
    assert context.messages[-1].role == "user"
    assert context.messages[-1].content == context.tail
    assert len(context.messages) == 1 + 6 + 1
    assert context.history_turns == 6
    assert [message.content for message in context.messages[1:3]] == ["line 14", "line 15"]


def test_default_history_window_is_used_when_unspecified():
    session = _start()
    history = [Turn("user", f"line {index}") for index in range(DEFAULT_HISTORY_TURNS + 5)]
    context = build_context(session, history)
    assert context.history_turns == DEFAULT_HISTORY_TURNS


def test_template_with_unknown_placeholder_is_rejected():
    session = _start()
    with pytest.raises(PromptTemplateError, match="unrenderable placeholder"):
        build_context(session, [], tail_template="line\n[[ {{mystery}} ]]\n")


def test_tail_validates_the_session_type():
    session = _start()
    session.kind = "drill"
    with pytest.raises(PromptError, match="unknown session type"):
        build_context(session, [])


def test_tail_renders_the_proposed_a2_tokens():
    """The T2.4 review renames/adds tokens; every spelling must render."""
    template = (
        "[SESSION_CONTEXT]\n"
        "persona: {{persona}} | scenario: {{scenario}}\n"
        "session_type: {{session_type}} | attempt: {{attempt}} | clues_given: {{clues_given}}\n"
        "\n[HIDDEN_TARGETS]\n"
        "- {{target_sentence_or_structure}} (pattern: {{taxonomy}}/{{pattern_key}})\n"
        "- ...\n"
        "\n[ACOUSTIC_EVIDENCE]\n"
        "{{acoustic_evidence_json_or_none}}\n"
    )
    session = _start()
    context = build_context(
        session,
        [],
        tail_template=template,
        acoustic_evidence={"engine": "azure", "utterances": []},
        attempt=2,
        clues_given=1,
    )
    assert "session_type: roleplay" in context.tail
    assert "attempt: 2" in context.tail
    assert "clues_given: 1" in context.tail
    assert "[ACOUSTIC_EVIDENCE]\n{\"engine\":\"azure\"" in context.tail
    assert "- ..." not in context.tail
    # Both evidence spellings are accepted, so a partial merge still renders.
    legacy = build_context(
        session, [], tail_template="[ACOUSTIC_EVIDENCE]\n{{acoustic_evidence_json_or_none}}\n"
    )
    assert "[ACOUSTIC_EVIDENCE]\nnone" in legacy.tail


@pytest.mark.skipif(
    not (REPO_ROOT / ".work" / "prompts" / "tutor_tail.txt").is_file(),
    reason="the T2.4 proposal is a git-ignored working file",
)
def test_the_t2_4_proposed_tail_template_renders():
    """The merged A.2 block must not raise PromptTemplateError (T2.4 seam)."""
    template = (REPO_ROOT / ".work" / "prompts" / "tutor_tail.txt").read_text(encoding="utf-8")
    session = _start()
    context = build_context(session, [], tail_template=template)
    assert "{{" not in context.tail
    assert f"persona: {session.persona.id}" in context.tail
    assert "attempt: 1" in context.tail
    assert "clues_given: 0" in context.tail


def test_correction_state_advances_attempt_and_clues():
    """``attempt``/``clues_given`` are derived from the guards (A.2, RETRY rule)."""
    session = _start()
    assert session.attempt == 1 and session.clues_given == 0
    service._update_correction_state(
        session, enforce_reply_policy("Which preposition goes with 'depend'?")
    )
    assert session.attempt == 2 and session.clues_given == 1
    service._update_correction_state(session, enforce_reply_policy(CLEAN_REPLY))
    assert session.attempt == 1 and session.clues_given == 1
    service._update_correction_state(
        session, enforce_reply_policy("Which preposition goes with 'depend'?")
    )
    service._update_correction_state(
        session, enforce_reply_policy("Did you drop the subject there?")
    )
    # attempt never exceeds the 2 the core prompt knows how to act on.
    assert session.attempt == 2 and session.clues_given == 3


COUNTER_TEMPLATE = (
    "[SESSION_CONTEXT]\n"
    "session_type: {{session_type}} | attempt: {{attempt}} | clues_given: {{clues_given}}\n"
)


@pytest.mark.asyncio
async def test_attempt_and_clues_reach_the_tail(router: FakeRouter):
    router.queue_completion("voice_nuance", "Which preposition goes with 'depend'?")
    session = _start()
    await run_turn(session.session_id, "it depends of the scope", record_telemetry=False)
    assert session.attempt == 2 and session.clues_given == 1
    rendered = build_context(session, session.history, tail_template=COUNTER_TEMPLATE)
    assert "attempt: 2 | clues_given: 1" in rendered.tail
    # When the canonical A.2 block carries the counters (T2.4 merge), the live
    # tail renders them too; this checkout may still hold the older block.
    if "{{attempt}}" in read_prompt_file(TAIL_PROMPT):
        live = session.context()
        assert "attempt: 2" in live.tail
        assert "clues_given: 1" in live.tail


def test_evidence_is_truncated_not_dropped():
    long_evidence = {"engine": "azure", "words": [{"word": "x" * 200}] * 80}
    rendered = render_evidence(long_evidence, limit=100)
    assert rendered.endswith("…(truncated)")
    assert len(rendered) < 200


def test_targets_render_at_most_the_cap():
    targets = [
        HiddenTarget(text=f"sentence {index}", taxonomy="collocation_gap", pattern_key=f"k{index}")
        for index in range(MAX_HIDDEN_TARGETS + 4)
    ]
    bullets = render_targets(targets)
    assert len(bullets) == MAX_HIDDEN_TARGETS
    assert bullets[0].startswith("- sentence 0")


def test_hidden_target_taxonomy_is_validated():
    bad = HiddenTarget(text="ship it", taxonomy="not_a_key", pattern_key="ship")
    with pytest.raises(PromptError, match="not in content/taxonomy/keys.yaml"):
        prompting.validate_targets([bad])
    prompting.validate_targets(
        [HiddenTarget(text="ship it", taxonomy="pragmatic_hedging", pattern_key="ship")]
    )


def test_prompt_files_are_read_byte_for_byte():
    path = REPO_ROOT / "content" / "prompts" / CORE_PROMPT
    assert read_prompt_file(CORE_PROMPT) == path.read_text(encoding="utf-8")
    with pytest.raises(PromptError, match="bare file name"):
        read_prompt_file("../personas.yaml")


def test_pronunciation_needs_acoustic_evidence():
    with pytest.raises(PromptError, match="pronunciation discussed"):
        prompting.assert_no_unsupported_pronunciation(
            "Your pronunciation of 'ship' is nearly there.", None
        )
    prompting.assert_no_unsupported_pronunciation(
        "Your pronunciation of 'ship' is nearly there.", {"engine": "azure"}
    )


# --------------------------------------------------------------------------- #
# B. Personas and scenarios
# --------------------------------------------------------------------------- #
def test_catalogs_load_every_canonical_item():
    catalogue = load_personas()
    scenarios = load_scenarios(catalogue)
    assert len(catalogue) == 8
    assert len(scenarios) == 24
    assert len(scenarios.speech_acts) == 6
    assert set(scenarios.speech_act_ids()) == set(SPEECH_ACTS)
    for scenario in scenarios:
        assert catalogue.get(scenario.persona).id == scenario.persona
        assert 3 <= len(scenario.chunks) <= 5


def test_persona_block_uses_only_the_english_fields():
    persona = default_personas().get("busy_client")
    block = render_persona_block(persona)
    assert block.startswith("[PERSONA]")
    assert f"name: {persona.name}" in block
    assert persona.behavior_rules[0] in block
    assert persona.opening_line in block
    assert "max_reply_sentences: 3" in block
    # Portuguese UI text must never reach the prompt.
    assert persona.role_pt not in block
    assert all(trait not in block for trait in persona.friction_traits)


def test_scenario_block_labels_the_portuguese_briefing():
    scenarios = default_scenarios()
    scenario = scenarios.get("prag_refuse_02")
    block = render_scenario_block(scenario, speech_act=scenarios.speech_act(scenario.speech_act))
    assert f"id: {scenario.id}" in block
    assert f"speech_act: {scenario.speech_act}" in block
    assert "briefing_pt (read-only context" in block
    assert " ".join(scenario.situation_pt.split()) in block
    for criterion in scenario.success_criteria:
        assert criterion.id in block


def test_unknown_ids_are_rejected():
    with pytest.raises(TutorContentError, match="unknown persona"):
        load_personas().get("nope")
    with pytest.raises(TutorContentError, match="unknown scenario"):
        load_scenarios().get("prag_nope_99")
    with pytest.raises(TutorContentError, match="unknown speech act"):
        pick_scenario("not_an_act")
    with pytest.raises(TutorContentError, match="unknown persona"):
        start_session(session_id="x", user_id=1, persona="nope")
    with pytest.raises(TutorContentError, match="unknown scenario"):
        start_session(session_id="x", user_id=1, scenario="prag_nope_99")


def test_pick_scenario_is_deterministic_and_filtered():
    catalogue = default_scenarios()
    first = pick_scenario("refuse_deadline", seed="abc", catalog=catalogue)
    again = pick_scenario("refuse_deadline", seed="abc", catalog=catalogue)
    assert first.id == again.id
    assert first.speech_act == "refuse_deadline"
    assert pick_scenario("refuse_deadline", seed="abc", catalog=catalogue).id == first.id
    excluded = pick_scenario(
        "refuse_deadline", seed="abc", exclude={first.id}, catalog=catalogue
    )
    assert excluded.id != first.id
    assert excluded.speech_act == "refuse_deadline"
    by_persona = pick_scenario("refuse_deadline", persona="impatient_colleague", catalog=catalogue)
    assert by_persona.persona == "impatient_colleague"


def test_persona_and_scenario_are_resolved_together():
    explicit = _start(persona="procurement_lead", scenario="prag_hedge_01")
    assert explicit.persona.id == "procurement_lead"
    assert explicit.scenario is not None and explicit.scenario.id == "prag_hedge_01"
    from_act = _start(session_id="session-act", speech_act="take_hold_turn")
    assert from_act.scenario is not None
    assert from_act.scenario.speech_act == "take_hold_turn"
    from_scenario = _start(session_id="session-scenario", scenario="prag_feedback_01")
    assert from_scenario.persona.id == default_scenarios().get("prag_feedback_01").persona
    free_chat = _start(session_id="session-chat", kind="conversation", speech_act=None)
    assert "refuse_deadline" not in str(free_chat.scenario)


def test_scenario_targets_come_from_the_chunks():
    scenario = default_scenarios().get("prag_refuse_02")
    targets = scenario_targets(scenario)
    assert len(targets) == len(scenario.chunks)
    assert targets[0].text == scenario.chunks[0].text
    assert {target.pattern_key for target in targets} == {scenario.speech_act}
    assert {target.taxonomy for target in targets} <= set(taxonomy_keys())


def _persona_payload() -> dict:
    return {
        "content_schema": "content_personas",
        "global_rules": [{"id": "no_praise", "rule_pt": "x" * 20}],
        "personas": [
            {
                "id": "ok_persona",
                "name": "Ok persona",
                "role_pt": "x" * 20,
                "register": "formal",
                "friction_traits": ["a trait"],
                "behavior_rules": ["Do a thing for the learner."],
                "opening_line": "Say something now.",
                "push_back_on": ["scope"],
                "never": ["Praise the learner"],
                "max_reply_sentences": 3,
                "target_acts": ["negotiate_scope"],
                "source": "K1 §1 Pragmática Explícita",
            }
        ],
    }


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        (lambda data: data["personas"][0].update(id="bad_id!"), "snake_case"),
        (lambda data: data["personas"][0].update(register="shouty"), "register"),
        (lambda data: data["personas"][0].update(max_reply_sentences=4), "max_reply_sentences"),
        (lambda data: data["personas"][0].update(target_acts=["not_an_act"]), "unknown speech act"),
        (lambda data: data.update(personas=[]), "at least one persona"),
        (
            lambda data: data["personas"].append(dict(data["personas"][0])),
            "duplicate persona id",
        ),
    ],
)
def test_persona_validation_rejects_schema_violations(
    monkeypatch: pytest.MonkeyPatch, mutation, expected: str
):
    payload = _persona_payload()
    mutation(payload)
    monkeypatch.setattr(personas.ext_config, "read_yaml", lambda _path: payload)
    with pytest.raises(TutorContentError, match=expected):
        load_personas()


def _scenarios_payload(persona_id: str = "busy_client") -> dict:
    return {
        "content_schema": "content_pragmatics",
        "speech_acts": [
            {
                "id": "negotiate_scope",
                "label_pt": "Negociar",
                "definition_pt": "x" * 20,
                "source": "K1 §1 Pragmática Explícita",
            }
        ],
        "scenarios": [
            {
                "id": "prag_scope_01",
                "speech_act": "negotiate_scope",
                "title": "A negotiation happens here",
                "situation_pt": "x" * 30,
                "target_act_pt": "y" * 30,
                "pb_trap_pt": "z" * 30,
                "chunks": [
                    {"text": "one chunk", "register": "casual", "function_pt": "note"},
                    {"text": "two chunks", "register": "native", "function_pt": "note"},
                    {"text": "three chunk", "register": "formal", "function_pt": "note"},
                ],
                "success_criteria": [
                    {"id": "tradeoff", "observable_pt": "x" * 20, "pass_pt": "y" * 15},
                    {"id": "clear_no", "observable_pt": "x" * 20, "pass_pt": "y" * 15},
                ],
                "persona": persona_id,
                "turns_max": 5,
                "source": "K1 §1 Pragmática Explícita",
            }
        ],
    }


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        (lambda data: data["scenarios"][0].update(persona="ghost"), "does not exist"),
        (lambda data: data["scenarios"][0].update(chunks=data["scenarios"][0]["chunks"][:2]), "chunks"),
        (lambda data: data["scenarios"][0].update(speech_act="nope"), "speech_act"),
        (lambda data: data["scenarios"][0].update(turns_max=99), "turns_max"),
        (lambda data: data["scenarios"][0].update(id="scope_01"), "prag_"),
        (
            lambda data: data["scenarios"][0].update(success_criteria=[{"id": "only"}][:1]),
            "success_criteria",
        ),
    ],
)
def test_scenario_validation_rejects_schema_violations(
    monkeypatch: pytest.MonkeyPatch, mutation, expected: str
):
    catalogue = load_personas()
    payload = _scenarios_payload()
    mutation(payload)
    monkeypatch.setattr(personas.ext_config, "read_yaml", lambda _path: payload)
    with pytest.raises(TutorContentError, match=expected):
        load_scenarios(catalogue)


def test_scenario_catalog_of_act_and_lookup():
    catalogue = ScenarioCatalog(
        scenarios=default_scenarios().scenarios,
        speech_acts=default_scenarios().speech_acts,
    )
    assert len(catalogue.of_act("refuse_deadline")) == 4
    with pytest.raises(TutorContentError, match="unknown speech act"):
        catalogue.speech_act("nope")


# --------------------------------------------------------------------------- #
# C. Tools: schemas, validation and persistence
# --------------------------------------------------------------------------- #
def test_tool_definitions_are_the_five_openlingo_tools():
    definitions = tool_definitions()
    assert tuple(item["function"]["name"] for item in definitions) == TOOL_NAMES
    for definition in definitions:
        assert definition["type"] == "function"
        function = definition["function"]
        assert function["description"]
        parameters = function["parameters"]
        assert parameters["type"] == "object"
        assert parameters["additionalProperties"] is False
        assert isinstance(parameters["required"], list)
    assert len(tool_specs()) == len(TOOL_NAMES)


TOOL_SAMPLES: dict[str, dict] = {
    "readMemory": {"query": "numbers", "limit": 5},
    "addMemory": {"content": "Prefers numbers over adjectives.", "kind": "preference"},
    "rewriteAllMemory": {"memories": ["Works on platform reliability."]},
    "createUnit": {
        "title": "Refuse a deadline without hedging",
        "why_pt": "Seu 'I'll see if I can' soa como talvez para o americano.",
        "activity_type": "pragmatics_roleplay",
        "focus_structures": ["I'm not going to be able to hit Friday."],
    },
    "readArticle": {"url": "https://example.com/post", "max_chars": 1000},
}


@pytest.mark.parametrize("name", TOOL_NAMES)
def test_tool_schema_and_dataclass_agree(name: str):
    spec = tools.spec_for(name)
    sample = TOOL_SAMPLES[name]
    jsonschema.validate(sample, spec.parameters)
    parsed = spec.args_type.from_arguments(sample)
    assert parsed is not None
    # A missing required argument is rejected by both implementations.
    required = spec.parameters["required"]
    if required:
        incomplete = {key: value for key, value in sample.items() if key != required[0]}
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(incomplete, spec.parameters)
        with pytest.raises(ToolError):
            spec.args_type.from_arguments(incomplete)


@pytest.mark.parametrize("name", TOOL_NAMES)
def test_tool_rejects_unknown_arguments(name: str):
    sample = {**TOOL_SAMPLES[name], "surprise": 1}
    with pytest.raises(ToolError, match="unknown argument"):
        tools.spec_for(name).args_type.from_arguments(sample)


def test_unknown_tool_is_a_tool_error():
    with pytest.raises(ToolError, match="unknown tool"):
        tools.spec_for("readSpreadsheet")


@pytest.mark.asyncio
async def test_memory_tools_persist_and_deduplicate():
    session = _start()
    context = _tool_context(session)
    added = await execute_tool(
        "addMemory", {"content": "Works on platform reliability.", "kind": "preference"}, context
    )
    assert added.ok and added.data["added"] is True and added.data["total"] == 1
    duplicate = await execute_tool(
        "addMemory", {"content": "works on platform reliability."}, context
    )
    assert duplicate.ok and duplicate.data["duplicate"] is True
    assert duplicate.data["total"] == 1

    read = await execute_tool("readMemory", {"query": "platform"}, context)
    assert read.ok and read.data["returned"] == 1
    assert read.data["entries"][0]["content"] == "Works on platform reliability."
    assert read.data["entries"][0]["kind"] == "preference"

    rewritten = await execute_tool(
        "rewriteAllMemory", {"memories": ["Goal: C1 by June.", "Dislikes filler praise."]}, context
    )
    assert rewritten.ok and rewritten.data == {"total": 2, "replaced": 1}
    after = await execute_tool("readMemory", {}, context)
    assert after.data["total"] == 2
    assert [entry["kind"] for entry in after.data["entries"]] == ["fact", "fact"]


@pytest.mark.asyncio
async def test_memory_tool_surfaces_store_errors_as_results():
    class BrokenStore:
        async def load(self, _user_id: int):
            raise MemoryStoreError("disk on fire")

        async def save(self, _user_id: int, _entries):
            raise MemoryStoreError("disk on fire")

    session = _start()
    result = await execute_tool(
        "addMemory", {"content": "anything at all"}, _tool_context(session, memory=BrokenStore())
    )
    assert result.ok is False
    assert "disk on fire" in (result.error or "")
    assert json.loads(result.as_content())["ok"] is False


@pytest.mark.asyncio
async def test_json_store_is_durable_across_instances(tmp_path: Path):
    first = JsonFileMemoryStore(tmp_path)
    await first.save(USER_ID, [MemoryEntry(content="Prefers UK spelling.", kind="preference")])
    assert sorted(path.name for path in tmp_path.iterdir()) == [f"user-{USER_ID}.json"]
    second = JsonFileMemoryStore(tmp_path)
    entries = await second.load(USER_ID)
    assert [entry.content for entry in entries] == ["Prefers UK spelling."]
    assert entries[0].kind == "preference"
    payload = json.loads((tmp_path / f"user-{USER_ID}.json").read_text(encoding="utf-8"))
    assert payload["version"] == 1 and payload["user_id"] == USER_ID
    assert payload["updated_at"].endswith("Z")


@pytest.mark.asyncio
async def test_json_store_returns_empty_for_unknown_user(tmp_path: Path):
    assert await JsonFileMemoryStore(tmp_path).load(999) == []


def test_memory_entry_rejects_bad_input():
    with pytest.raises(MemoryStoreError, match="cannot be empty"):
        MemoryEntry(content="   ")
    with pytest.raises(MemoryStoreError, match="unknown memory kind"):
        MemoryEntry(content="ok content", kind="gossip")
    with pytest.raises(MemoryStoreError, match="limited to"):
        MemoryEntry(content="x" * 501)


def test_memory_cap_keeps_the_most_recent_entries():
    entries = [MemoryEntry(content=f"entry {index}") for index in range(MAX_MEMORIES + 5)]
    kept = normalise(entries)
    assert len(kept) == MAX_MEMORIES
    assert kept[-1].content == f"entry {MAX_MEMORIES + 4}"


@pytest.mark.asyncio
async def test_create_unit_persists_an_activity(session):
    tutor_session = _start()
    result = await execute_tool(
        "createUnit",
        {
            "title": "Refuse a deadline without hedging",
            "why_pt": "Seu 'I'll see if I can' soa como talvez para o americano.",
            "activity_type": "pragmatics_roleplay",
            "estimated_minutes": 7,
            "focus_structures": ["I'm not going to be able to hit Friday."],
        },
        _tool_context(tutor_session, session=session),
    )
    assert result.ok, result.error
    assert result.data["strand"] == "output"
    assert result.data["status"] == "pending"
    await session.flush()
    rows = (await session.execute(select(Activity))).scalars().all()
    assert len(rows) == 1
    row = rows[0]
    assert str(row.id) == result.data["activity_id"]
    assert row.type == "pragmatics_roleplay" and row.strand == "output"
    assert row.user_id == USER_ID and row.estimated_minutes == 7
    assert row.payload_json["focus_structures"] == ["I'm not going to be able to hit Friday."]
    assert row.payload_json["source"] == "tutor.createUnit"
    assert row.payload_json["session_id"] == tutor_session.session_id


@pytest.mark.asyncio
async def test_create_unit_needs_a_session_and_a_known_type():
    tutor_session = _start()
    without_db = await execute_tool(
        "createUnit", {"title": "A unit title", "why_pt": "x" * 25}, _tool_context(tutor_session)
    )
    assert without_db.ok is False and "database session" in (without_db.error or "")
    unknown = await execute_tool(
        "createUnit",
        {"title": "A unit title", "why_pt": "x" * 25, "activity_type": "telepathy"},
        _tool_context(tutor_session),
    )
    assert unknown.ok is False and "activity_type" in (unknown.error or "")


@pytest.mark.parametrize("activity_type", activity_types())
def test_every_activity_type_has_a_strand(activity_type: str):
    assert strand_for(activity_type) in {"input", "study", "fluency", "output"}


def test_read_article_extracts_readable_text():
    markup = """
    <html><head><title>Reliability budgets</title>
    <style>body { color: red }</style></head>
    <body>
      <nav>Home | Pricing</nav>
      <article>
        <h1>Error budgets</h1>
        <p>An error budget is one minus the SLO &amp; that is it.</p>
        <script>alert('nope')</script>
        <ul><li>first</li><li>second</li></ul>
      </article>
    </body></html>
    """
    title, text = html_to_text(markup)
    assert title == "Reliability budgets"
    assert "error budget is one minus the SLO & that is it." in text
    assert "alert" not in text and "color: red" not in text and "Pricing" not in text
    assert "first\nsecond" in text


@pytest.mark.asyncio
async def test_read_article_fetches_through_the_injected_transport():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["user-agent"].startswith("english-project-tutor")
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text="<html><head><title>Post</title></head><body><p>"
            + "word " * 300
            + "</p></body></html>",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        payload = await execute_tool(
            "readArticle",
            {"url": "https://example.com/post", "max_chars": 600},
            ToolContext(user_id=USER_ID, http=client),
        )
    assert payload.ok, payload.error
    assert payload.data["title"] == "Post"
    assert payload.data["chars"] == 600
    assert payload.data["truncated"] is True
    assert payload.data["final_url"] == "https://example.com/post"


@pytest.mark.asyncio
async def test_read_article_reports_http_failures_as_tool_errors():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="gone")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await execute_tool(
            "readArticle",
            {"url": "https://example.com/missing"},
            ToolContext(user_id=USER_ID, http=client),
        )
    assert result.ok is False and "HTTP 404" in (result.error or "")


@pytest.mark.asyncio
async def test_read_article_rejects_unsupported_content_type():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "application/pdf"}, content=b"%PDF-1.7"
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ToolError, match="unsupported content-type"):
            await fetch_article("https://example.com/x.pdf", client=client)


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("ftp://example.com/post", "http or https"),
        ("https://localhost/post", "public site"),
        ("https://127.0.0.1/post", "public site"),
        ("https://10.1.2.3/post", "public site"),
        ("https://intranet.internal/post", "public site"),
        ("https://user:secret@example.com/post", "credentials"),
        ("https://example.com:99999/post", "url"),
    ],
)
def test_article_urls_cannot_reach_the_intranet(url: str, message: str):
    with pytest.raises(ToolError, match=message):
        validate_article_url(url)


def test_article_urls_respect_the_professional_domain_allowlist():
    assert validate_article_url(
        "https://blog.example.com/post", allowed_hosts=("example.com",)
    ) == "https://blog.example.com/post"
    with pytest.raises(ToolError, match="professional domains"):
        validate_article_url("https://other.org/post", allowed_hosts=("example.com",))


def test_extract_readable_handles_plain_text():
    article = extract_readable(
        url="https://example.com/a",
        final_url="https://example.com/a",
        content_type="text/plain",
        body=b"  plain   text  ",
        max_chars=100,
    )
    assert article.title == ""
    assert article.text == "plain   text"
    assert article.truncated is False


# --------------------------------------------------------------------------- #
# D. Anti-sycophancy guards
# --------------------------------------------------------------------------- #
def test_sentence_ceiling_is_three():
    reply = "One point here. Two points here. Three points here. Four points here."
    guarded = enforce_reply_policy(reply)
    assert len(split_sentences(guarded.text)) == 3
    assert "too_many_sentences" in guarded.violations
    assert guarded.dropped_sentences >= 1


@pytest.mark.parametrize(
    "praise",
    [
        "Great job on that answer.",
        "Your English is excellent, honestly.",
        "well done!",
        "You sound like a native speaker.",
        "You're improving a lot.",
    ],
)
def test_praise_is_removed(praise: str):
    reply = f"{praise} Which number should I remember?"
    guarded = enforce_reply_policy(reply)
    assert "praise" in guarded.violations
    assert guarded.removed_praise
    assert find_praise(guarded.text) == ()
    assert guarded.text.startswith("Which number")


def test_a_reply_that_is_only_praise_falls_back_to_a_repair_prompt():
    guarded = enforce_reply_policy("Great job! Your English is excellent.")
    assert guarded.violations == ("praise", "empty_after_guard")
    assert guarded.text == FALLBACK_REPAIR_PROMPT
    assert guarded.needs_regeneration is True


def test_two_corrections_become_one():
    reply = (
        "Which preposition goes with 'depend'? "
        "Did you drop the subject there? "
        "That is my point about the budget."
    )
    guarded = enforce_reply_policy(reply)
    assert count_corrections(reply) == 2
    assert "multiple_corrections" in guarded.violations
    assert guarded.corrections == 1
    assert "Did you drop the subject" not in guarded.text
    assert "That is my point about the budget." in guarded.text


def test_three_corrections_leave_exactly_one():
    reply = (
        "Try that clause again. "
        "Which preposition goes with 'depend'? "
        "Instead of 'discuss about', say 'discuss'."
    )
    guarded = enforce_reply_policy(reply)
    assert count_corrections(reply) == 3
    assert guarded.corrections == 1
    assert len(split_sentences(guarded.text)) == 1


def test_sentence_cap_can_be_disabled_for_the_ending_report():
    reply = (
        "1. You said 'I will see if I can' — say 'I can't hit Friday'. "
        "2. You said 'depend of it' — say 'depend on it'. "
        "3. You said 'explain me' — say 'explain it to me'. "
        "4. Missing collocation: 'push the deadline'. "
        "5. Missing collocation: 'scope creep'. "
        "6. Pragmatic note: hedge once, then commit."
    )
    guarded = enforce_reply_policy(reply, sentence_cap=False)
    assert len(split_sentences(guarded.text)) > 3
    assert "too_many_sentences" not in guarded.violations


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("One. Two. Three.", 3),
        ("Dr. Silva arrived. He left.", 2),
        ("It grew 3.5 percent. That matters.", 2),
        ("Use e.g. this one. Then stop.", 2),
        ("No terminator here", 1),
        ("", 0),
        ("He said \"stop.\" Then he left.", 2),
    ],
)
def test_split_sentences_is_abbreviation_aware(text: str, expected: int):
    assert len(split_sentences(text)) == expected


def test_blocklist_is_configurable_by_environment(monkeypatch: pytest.MonkeyPatch):
    assert "great job" in DEFAULT_PRAISE_PHRASES
    monkeypatch.setenv("EP_TUTOR_PRAISE_BLOCKLIST", "lovely answer, superb")
    phrases = praise_phrases_from_env()
    assert "superb" in phrases and "great job" in phrases
    guarded = enforce_reply_policy("Superb work on that number. What about Friday?", default_policy())
    assert "praise" in guarded.violations
    assert "Superb" not in guarded.text


def test_policy_cap_is_derived_from_the_persona():
    persona = default_personas().get("sceptical_director")
    assert policy_for(persona).max_sentences == persona.max_reply_sentences
    with pytest.raises(guardrails.GuardError):
        ReplyPolicy(max_sentences=4)


@pytest.mark.asyncio
async def test_praising_model_is_regenerated_once(router: FakeRouter):
    router.queue_completion("voice_nuance", "Great job! Which number matters most?")
    router.queue_completion("voice_nuance", CLEAN_REPLY)
    session = _start()
    result = await run_turn(session.session_id, "we shipped it", record_telemetry=False)
    assert len(router.prompts) == 2
    assert REGENERATION_NUDGE in router.prompts[1][1][-1].content
    assert result.text == CLEAN_REPLY
    assert "praise" not in result.violations


@pytest.mark.asyncio
async def test_a_second_praising_answer_is_guarded_not_retried_again(router: FakeRouter):
    router.queue_completion("voice_nuance", "Great job! Which number matters most?")
    router.queue_completion("voice_nuance", "Excellent work! Which number matters most?")
    session = _start()
    result = await run_turn(session.session_id, "we shipped it", record_telemetry=False)
    assert len(router.prompts) == 2  # exactly one regeneration
    assert find_praise(result.text) == ()
    assert result.text == "Which number matters most?"


@pytest.mark.asyncio
async def test_pronunciation_without_evidence_is_a_violation(router: FakeRouter):
    router.queue_completion("voice_nuance", "Your pronunciation of 'ship' slipped. Let's try again.")
    session = _start()
    result = await run_turn(
        session.session_id, "I ship it", record_telemetry=False, regenerate=False
    )
    assert "pronunciation_without_evidence" in result.violations


@pytest.mark.asyncio
async def test_pronunciation_with_evidence_is_allowed(router: FakeRouter):
    router.queue_completion("voice_nuance", "The vowel in 'ship' came out as /iː/. Try it once more.")
    session = _start()
    session.acoustic_evidence = {"engine": "azure", "deviations": [{"word": "ship"}]}
    result = await run_turn(session.session_id, "I ship it", record_telemetry=False)
    assert "pronunciation_without_evidence" not in result.violations


# --------------------------------------------------------------------------- #
# E. Turns, telemetry and session lifecycle
# --------------------------------------------------------------------------- #
def test_tutor_system_prompt_is_the_upstream_seam():
    """The one function the `/ws/conversation` diff needs (ROADMAP §R2, T3.1)."""
    session = _start()
    prompt = service.tutor_system_prompt(session.session_id)
    assert prompt.startswith(read_prompt_file(CORE_PROMPT))
    assert "[SESSION_CONTEXT]" in prompt and "[PERSONA]" in prompt
    assert session.persona.id in prompt
    # Unknown and expired sessions never break the upstream tutor.
    assert service.tutor_system_prompt("gone") == ""


def test_ending_trigger_is_exact():
    assert is_ending_request("END SESSION")
    assert is_ending_request("  end   session ")
    assert not is_ending_request("I want to end session soon")
    assert ENDING_TRIGGER == "END SESSION"


@pytest.mark.asyncio
async def test_run_turn_unknown_session_is_rejected():
    with pytest.raises(UnknownSessionError):
        await run_turn("missing-session", "hello")


@pytest.mark.asyncio
async def test_run_turn_rejects_an_empty_utterance():
    session = _start()
    with pytest.raises(TutorError, match="empty"):
        await run_turn(session.session_id, "   ")


@pytest.mark.asyncio
async def test_run_turn_records_usage_in_provider_usage(session, router: FakeRouter):
    tutor_session = _start()
    result = await run_turn(tutor_session.session_id, "we shipped it", db=session)
    assert result.usage_recorded is True
    rows = (await session.execute(select(ProviderUsage))).scalars().all()
    assert {row.unit for row in rows} == {"tokens_in", "tokens_out"}
    assert all(row.profile == tutor_session.profile for row in rows)
    assert all(row.meta["estimated"] is True for row in rows)
    assert any(row.meta.get("ttft_ms") == 0 for row in rows)
    assert all(str(row.session_id) in {SESSION_ID, SESSION_ID.replace("-", "")} for row in rows)


@pytest.mark.asyncio
async def test_telemetry_failure_never_breaks_a_turn(router: FakeRouter, monkeypatch):
    async def explode(**_kwargs):
        raise RuntimeError("ledger down")

    monkeypatch.setattr(service, "record_usage", explode)
    session = _start()
    result = await run_turn(session.session_id, "we shipped it")
    assert result.text
    assert result.usage_recorded is False


def test_profile_comes_from_the_flags(monkeypatch: pytest.MonkeyPatch):
    assert resolve_profile("cascade") == "voice_nuance"  # elite profile in flags.yaml
    monkeypatch.setattr(
        service.ext_config, "profile_flags", lambda *_args, **_kwargs: {"voice_profile": "voice_fast"}
    )
    assert resolve_profile("cascade") == "voice_fast"
    assert resolve_profile("realtime") == "realtime"
    with pytest.raises(TutorError, match="unknown provider profile"):
        resolve_profile("cascade", "voice_imaginary")
    with pytest.raises(TutorError, match="unknown engine"):
        resolve_profile("telepathy")


def test_session_validates_its_inputs():
    with pytest.raises(TutorError, match="session_id"):
        TutorSession(session_id="", user_id=1, persona=default_personas().get("busy_client"))
    with pytest.raises(TutorError, match="session type"):
        _start(kind="drill")
    with pytest.raises(TutorError, match="unknown engine"):
        _start(session_id="engine", engine="smoke-signals")


@pytest.mark.asyncio
async def test_turns_are_kept_in_the_history():
    session = _start()
    await run_turn(session.session_id, "first", record_telemetry=False)
    await run_turn(session.session_id, "second", record_telemetry=False)
    assert [turn.role for turn in session.history] == ["user", "assistant", "user", "assistant"]
    assert session.history[0].text == "first"
    assert session.turn_index == 2


# --------------------------------------------------------------------------- #
# F. session.ended
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_end_session_publishes_the_transcript(bus: EventBus, router: FakeRouter):
    router.queue_completion("voice_nuance", "I can't hit Friday. Here's what I can do.")
    session = _start()
    await run_turn(session.session_id, "we shipped it", record_telemetry=False)
    queue = bus.subscribe(SESSION_ENDED_EVENT)
    ended = await end_session(session.session_id, reason="learner_ended")

    assert ended.published_id and not ended.published_id.startswith("duplicate:")
    envelope = queue.get_nowait()
    assert envelope.event == SESSION_ENDED_EVENT
    assert envelope.key == SESSION_ID
    payload = envelope.payload
    assert payload["session_id"] == SESSION_ID
    assert payload["kind"] == "roleplay"
    assert payload["persona"] == session.persona.id
    assert payload["scenario"] is not None
    assert payload["reason"] == "learner_ended"
    assert payload["ended_at"].endswith("Z")
    assert payload["turns"] == 2  # the ENDING report is not a dialogue turn
    assert [row["speaker"] for row in payload["transcript"]] == ["learner", "tutor"]
    assert payload["transcript"][0]["text"] == "we shipped it"
    assert payload["transcript"][0]["turn_index"] == 1
    assert payload["report"]
    assert payload["prefix_sha256"] == session.prefix_sha256()


@pytest.mark.asyncio
async def test_session_ended_payload_keeps_the_declared_contract(bus: EventBus, router: FakeRouter):
    spec = bus.catalog.get(SESSION_ENDED_EVENT)
    session = _start()
    await run_turn(session.session_id, "hello there", record_telemetry=False)
    ended = await end_session(session.session_id)
    assert spec.key in ended.payload
    assert set(spec.payload) <= set(ended.payload)
    assert {"transcript", "report", "turns", "ended_at"} <= set(ended.payload)


@pytest.mark.asyncio
async def test_transcript_ids_are_deterministic():
    session = _start()
    await run_turn(session.session_id, "hello there", record_telemetry=False)
    first = utterance_transcript(session)
    second = utterance_transcript(session)
    assert first == second
    assert len({row["utterance_id"] for row in first}) == len(first)
    assert first[0]["chars"] == len("hello there")


@pytest.mark.asyncio
async def test_turns_are_refused_after_the_session_ended(bus: EventBus, router: FakeRouter):
    session = _start()
    await end_session(session.session_id)
    with pytest.raises(SessionEndedError):
        await run_turn(session.session_id, "one more thing", record_telemetry=False)


# ---- the ENDING block is requested exactly once (table-driven) ------------- #
ENDING_CASES = [
    # (turns, learner said END SESSION, end calls, ending requests, publishes)
    (1, False, 1, 1, 1),
    (1, True, 1, 0, 1),
    (2, False, 2, 1, 1),
    (2, True, 2, 0, 1),
    (0, False, 1, 1, 1),
    (0, True, 1, 0, 1),
]


@pytest.mark.parametrize(
    ("turns", "learner_end", "end_calls", "expected_requests", "expected_publishes"),
    ENDING_CASES,
)
@pytest.mark.asyncio
async def test_ending_block_is_requested_exactly_once(
    bus: EventBus,
    router: FakeRouter,
    turns: int,
    learner_end: bool,
    end_calls: int,
    expected_requests: int,
    expected_publishes: int,
):
    session = _start()
    for index in range(turns):
        await run_turn(session.session_id, f"utterance {index}", record_telemetry=False)
    if learner_end:
        await run_turn(session.session_id, ENDING_TRIGGER, record_telemetry=False)
    queue = bus.subscribe(SESSION_ENDED_EVENT)
    results = [await end_session(session.session_id) for _ in range(end_calls)]
    assert _ending_requests(router) == expected_requests
    assert all(result.report for result in results)
    assert results[0] is results[-1] or results[0] == results[-1]
    assert len(results) == end_calls
    published = 0
    while not queue.empty():
        queue.get_nowait()
        published += 1
    assert published == expected_publishes


@pytest.mark.asyncio
async def test_end_session_without_publishing(bus: EventBus, router: FakeRouter):
    session = _start()
    await run_turn(session.session_id, "hello", record_telemetry=False)
    ended = await end_session(session.session_id, publish_event=False)
    assert ended.published_id == ""
    assert ended.payload["transcript"]


@pytest.mark.asyncio
async def test_ending_report_is_not_sentence_capped(bus: EventBus, router: FakeRouter):
    report = (
        "1. You said 'I will see if I can' — say 'I can't hit Friday'. "
        "2. You said 'depend of it' — say 'depend on it'. "
        "3. You said 'explain me' — say 'explain it to me'. "
        "4. Missing collocation: 'push the deadline'. "
        "5. Missing collocation: 'scope creep'. "
        "6. Pragmatic note: hedge once, then commit."
    )
    session = _start()
    await run_turn(session.session_id, "hello", record_telemetry=False)
    router.queue_completion("voice_nuance", report)
    ended = await end_session(session.session_id)
    assert len(split_sentences(ended.report)) > 3
    assert "explain it to me" in ended.report


@pytest.mark.asyncio
async def test_end_session_praise_is_still_removed(bus: EventBus, router: FakeRouter):
    session = _start()
    await run_turn(session.session_id, "hello", record_telemetry=False)
    router.queue_completion(
        "voice_nuance", "Great job today! 1. Say 'I can't hit Friday'. 2. Use 'depend on'."
    )
    ended = await end_session(session.session_id)
    assert "Great job" not in ended.report
    assert "I can't hit Friday" in ended.report
