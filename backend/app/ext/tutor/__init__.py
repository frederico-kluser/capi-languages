"""The anti-sycophancy tutor of ROADMAP §7 T3.1.

Public surface of the package — the seam the rest of the system (and the voice
engine of T3.3) uses:

* :func:`app.ext.tutor.prompting.build_context` — ``prefix + last k turns +
  tail`` for one turn, with ``prefix_sha256`` and the ``messages`` handed to
  ``llm_router``;
* :func:`app.ext.tutor.service.start_session` / ``run_turn`` / ``end_session`` —
  the session lifecycle and the ``session.ended`` event;
* :func:`app.ext.tutor.tools.tool_definitions` / ``execute_tool`` — the five
  tools adapted from OpenLingo (MIT), typed and persisted in ``ep``;
* :func:`app.ext.tutor.personas.load_personas` / ``load_scenarios`` — the
  validated catalogs of ``content/`` and the persona/scenario selector;
* :mod:`app.ext.tutor.guardrails` — the post-checks that enforce the anti-
  sycophancy rules on every turn (no praise, one error, ≤ 3 sentences).

Nothing here opens HTTP or reads a key: the tutor talks to the model through
``packages/llm_router`` only (ADR-003).
"""

from __future__ import annotations

from app.ext.tutor.guardrails import (
    FALLBACK_REPAIR_PROMPT,
    REGENERATION_NUDGE,
    GuardedReply,
    ReplyPolicy,
    count_corrections,
    default_policy,
    enforce_reply_policy,
    find_praise,
    policy_for,
    split_sentences,
)
from app.ext.tutor.memory import (
    InMemoryMemoryStore,
    JsonFileMemoryStore,
    MemoryEntry,
    MemoryStore,
    MemoryStoreError,
    memory_store,
    set_memory_store,
)
from app.ext.tutor.personas import (
    SPEECH_ACTS,
    Persona,
    PersonaCatalog,
    Scenario,
    ScenarioCatalog,
    SpeechAct,
    TutorContentError,
    default_personas,
    default_scenarios,
    load_personas,
    load_scenarios,
    pick_scenario,
    render_persona_block,
    render_scenario_block,
)
from app.ext.tutor.prompting import (
    DEFAULT_HISTORY_TURNS,
    SESSION_TYPES,
    HiddenTarget,
    PromptContext,
    PromptError,
    PromptTemplateError,
    Turn,
    build_context,
    read_prompt_file,
    render_prefix,
    render_tail,
)
from app.ext.tutor.service import (
    ENDING_REQUEST,
    ENDING_TRIGGER,
    SESSION_ENDED_EVENT,
    SessionEnd,
    SessionEndedError,
    SessionRegistry,
    TurnResult,
    TutorError,
    TutorSession,
    UnknownSessionError,
    end_session,
    get_registry,
    is_ending_request,
    reset_registry,
    resolve_profile,
    run_turn,
    scenario_targets,
    set_registry,
    start_session,
    tutor_system_prompt,
    utterance_transcript,
)
from app.ext.tutor.tools import (
    TOOL_NAMES,
    ToolContext,
    ToolError,
    ToolResult,
    ToolSpec,
    execute_tool,
    execute_tool_calls,
    tool_definitions,
    tool_specs,
)

__all__ = [
    "DEFAULT_HISTORY_TURNS",
    "ENDING_REQUEST",
    "ENDING_TRIGGER",
    "FALLBACK_REPAIR_PROMPT",
    "REGENERATION_NUDGE",
    "SESSION_ENDED_EVENT",
    "SESSION_TYPES",
    "SPEECH_ACTS",
    "TOOL_NAMES",
    "GuardedReply",
    "HiddenTarget",
    "InMemoryMemoryStore",
    "JsonFileMemoryStore",
    "MemoryEntry",
    "MemoryStore",
    "MemoryStoreError",
    "Persona",
    "PersonaCatalog",
    "PromptContext",
    "PromptError",
    "PromptTemplateError",
    "ReplyPolicy",
    "Scenario",
    "ScenarioCatalog",
    "SessionEnd",
    "SessionEndedError",
    "SessionRegistry",
    "SpeechAct",
    "ToolContext",
    "ToolError",
    "ToolResult",
    "ToolSpec",
    "Turn",
    "TurnResult",
    "TutorContentError",
    "TutorError",
    "TutorSession",
    "UnknownSessionError",
    "build_context",
    "count_corrections",
    "default_personas",
    "default_policy",
    "default_scenarios",
    "end_session",
    "enforce_reply_policy",
    "execute_tool",
    "execute_tool_calls",
    "find_praise",
    "get_registry",
    "is_ending_request",
    "load_personas",
    "load_scenarios",
    "memory_store",
    "pick_scenario",
    "policy_for",
    "read_prompt_file",
    "render_persona_block",
    "render_prefix",
    "render_scenario_block",
    "render_tail",
    "reset_registry",
    "resolve_profile",
    "run_turn",
    "scenario_targets",
    "set_memory_store",
    "set_registry",
    "split_sentences",
    "start_session",
    "tool_definitions",
    "tool_specs",
    "tutor_system_prompt",
    "utterance_transcript",
]
