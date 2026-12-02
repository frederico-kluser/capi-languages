"""Pipecat Flows adapter of the modified 4/3/2 (ROADMAP T5.3, §3.2).

Pipecat Flows is an **optional extra** of this image (``services/voice-engine/
pyproject.toml [project.optional-dependencies] worker``): the offline suite must
import this module without Pipecat installed.  So the graph is described here as
plain Python data (:class:`FlowNodeSpec` — role/task messages and the functions the
LLM may call) and the dependency is touched only by :func:`flows_module`, which
raises :class:`~voice_engine.errors.EngineDependencyError` with the install hint
when it is missing.

The node graph mirrors the phases of the state machine:

``topic_choice -> chunks -> round_1 -> corrections -> round_2 -> round_3 -> self_assessment``

Transitions between nodes are driven by the protocol timer (the runtime calls the
flow manager), not by the learner: a round ends when its 4/3/2 minutes are over.
The round nodes exist precisely to make the **silence rule** explicit to the
model — their task message says "do not speak" — and the ``corrections`` node is
the only one that asks the tutor for feedback, with the acceptance cap of 2–3
prompts written into its message.

Tested offline with an injected fake module (the suite checks the graph data and
the typed error); the real integration is one call to :func:`build_flow_config`
in the worker entrypoint once the image installs the ``worker`` extra.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib import import_module
from typing import Any

from voice_engine.errors import EngineDependencyError
from voice_engine.flows.corrections import CORRECTION_MAX
from voice_engine.flows.four_three_two import (
    KIND,
    FourThreeTwoFlow,
    Phase,
    ProtocolMode,
)

logger = logging.getLogger(__name__)

#: Modules that may provide Flows, newest first (``pipecat.flows`` >= 1.5, legacy).
FLOWS_MODULES: tuple[str, ...] = ("pipecat.flows", "pipecat_flows")

#: Install hint of the optional extra (never a paid dependency of the offline suite).
INSTALL_HINT = "pip install 'ep-voice-engine[worker]' (services/voice-engine/requirements.txt)"

#: The node the graph starts from.
INITIAL_NODE = "topic_choice"


def flows_module(module: Any | None = None) -> Any:
    """Return the installed Flows module, or raise the typed dependency error.

    Accepts ``pipecat.flows`` (bundled since ``pipecat-ai`` 1.5) and the legacy
    ``pipecat_flows`` package, so the image works with both generations.
    """
    if module is not None:
        return module
    for name in FLOWS_MODULES:
        try:
            return import_module(name)
        except ImportError:
            continue
    raise EngineDependencyError(
        "Pipecat Flows is not installed in this image: "
        f"{INSTALL_HINT} (imports tried: {', '.join(FLOWS_MODULES)})"
    )


def flows_available(module: Any | None = None) -> bool:
    """True when a Flows module can be imported (never raises)."""
    try:
        flows_module(module)
    except EngineDependencyError:
        return False
    return True


@dataclass(frozen=True, slots=True)
class FlowFunctionSpec:
    """One function the LLM may call in a node (Flows ``functions`` entry)."""

    name: str
    description: str
    transition_to: str
    properties: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    required: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": {
                "type": "object",
                "properties": dict(self.properties),
                "required": list(self.required),
            },
            "transition_to": self.transition_to,
        }


@dataclass(frozen=True, slots=True)
class FlowNodeSpec:
    """One node of the declarative Flows graph."""

    name: str
    phase: Phase
    task: str
    functions: tuple[FlowFunctionSpec, ...] = ()
    role: str = ""

    def as_dict(self) -> dict[str, Any]:
        node: dict[str, Any] = {
            "task_messages": [{"role": "system", "content": self.task}],
        }
        if self.role:
            node["role_messages"] = [{"role": "system", "content": self.role}]
        if self.functions:
            node["functions"] = [function.as_dict() for function in self.functions]
        return node


def _topic_function() -> FlowFunctionSpec:
    return FlowFunctionSpec(
        name="record_plan",
        description=(
            "Record the professional topic and its three angles (A, B, C) chosen with "
            "the learner. Nothing new is taught in the fluency strand."
        ),
        transition_to="chunks",
        properties={
            "topic": {"type": "string", "description": "Topic of the learner's domain"},
            "angle_a": {"type": "string"},
            "angle_b": {"type": "string"},
            "angle_c": {"type": "string"},
        },
        required=("topic", "angle_a", "angle_b", "angle_c"),
    )


def _chunks_function(flow: FourThreeTwoFlow) -> FlowFunctionSpec:
    minimum = max(flow.protocol.chunks_min, 3)
    maximum = min(flow.protocol.chunks_max, 5)
    return FlowFunctionSpec(
        name="plan_chunks",
        description=(
            f"Record the {minimum} to {maximum} formulaic chunks the learner rehearsed "
            "out loud. They are the scaffold of the deliveries, never a script."
        ),
        transition_to="round_1",
        properties={
            "chunks": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": minimum,
                "maxItems": maximum,
            }
        },
        required=("chunks",),
    )


def _corrections_function() -> FlowFunctionSpec:
    return FlowFunctionSpec(
        name="deliver_corrections",
        description=(
            f"Deliver the {CORRECTION_MAX} or fewer self-repair prompts taken from the "
            "round-1 verbatim, then start round 2."
        ),
        transition_to="round_2",
        properties={"corrections_ready": {"type": "boolean"}},
        required=("corrections_ready",),
    )


def _assessment_function(flow: FourThreeTwoFlow) -> FlowFunctionSpec:
    properties: dict[str, Mapping[str, Any]] = {}
    for criterion in flow.protocol.criteria:
        properties[criterion] = {
            "type": "integer",
            "minimum": flow.protocol.scale_min,
            "maximum": flow.protocol.scale_max,
        }
    return FlowFunctionSpec(
        name="submit_assessment",
        description=(
            "Record the learner's rubric marks (1 to 4 on each criterion) given right "
            "after round 3, before listening to the recording."
        ),
        transition_to="done",
        properties=properties,
        required=tuple(properties),
    )


def node_specs(flow: FourThreeTwoFlow) -> tuple[FlowNodeSpec, ...]:
    """The whole declarative graph of one 4/3/2 session (transport-free data)."""
    rounds = flow.protocol.rounds(flow.mode)
    round_nodes = tuple(
        FlowNodeSpec(
            name=f"round_{spec.round}",
            phase=Phase.SPEAKING,
            task=(
                f"Round {spec.round}: {spec.minutes:g} minutes. The learner delivers "
                f"angle {spec.round} to listener {spec.round} without text. STAY SILENT: "
                "do not speak, do not interrupt, do not correct. Only the protocol timer "
                "signals the remaining time; the feedback happens after round 1 only."
            ),
        )
        for spec in rounds
    )
    topic_node = FlowNodeSpec(
        name="topic_choice",
        phase=Phase.TOPIC,
        role=(
            "You run the modified 4/3/2 protocol of the english-project. The theme is "
            "the learner's professional domain and nothing new is introduced: the "
            "fluency strand only uses vocabulary and structures the learner already owns."
        ),
        task=(
            "Ask the learner for a professional topic and exactly three angles (A, B, C) "
            "of it, interleaved with the previous sessions' themes. Record them with "
            "record_plan; do not start the delivery before the three angles exist."
        ),
        functions=(_topic_function(),),
    )
    chunks_node = FlowNodeSpec(
        name="chunks",
        phase=Phase.CHUNKS,
        task=(
            "Have the learner say the 3 to 5 formulaic chunks of the topic out loud once. "
            "They are a scaffold, not a text to read: round 3 must use them whole without "
            "consulting the list. Record them with plan_chunks."
        ),
        functions=(_chunks_function(flow),),
    )
    corrections_node = FlowNodeSpec(
        name="corrections",
        phase=Phase.CORRECTIONS,
        task=(
            f"Round 1 is over. Give at most {CORRECTION_MAX} corrections, always as "
            "self-repair prompts and never as recasts, each quoting a real fragment of the "
            "round-1 verbatim. Two corrections are the target; more than three becomes a "
            "lesson and drops the fluency round 3 must measure. Then start round 2."
        ),
        functions=(_corrections_function(),),
    )
    assessment_node = FlowNodeSpec(
        name="self_assessment",
        phase=Phase.SELF_ASSESSMENT,
        task=(
            "The three deliveries are over. Ask the learner to mark the four-criterion "
            "rubric from 1 to 4 before listening to the recording, and record it with "
            "submit_assessment."
        ),
        functions=(_assessment_function(flow),),
    )
    ordered: list[FlowNodeSpec] = [topic_node, chunks_node, round_nodes[0], corrections_node]
    ordered.extend(round_nodes[1:])
    ordered.append(assessment_node)
    return tuple(ordered)


def flow_definition(flow: FourThreeTwoFlow, *, initial_node: str = INITIAL_NODE) -> dict[str, Any]:
    """The declarative definition handed to ``FlowConfig`` (loadable as YAML)."""
    nodes = {node.name: node.as_dict() for node in node_specs(flow)}
    return {"initial_node": initial_node, "nodes": nodes}


def build_flow_config(flow: FourThreeTwoFlow, *, module: Any | None = None) -> Any:
    """Build the Flows config object, importing the optional dependency lazily."""
    resolved = flows_module(module)
    definition = flow_definition(flow)
    config_class = getattr(resolved, "FlowConfig", None)
    if config_class is None:
        # Legacy ``pipecat-ai-flows`` accepted the plain ``flow_config`` dict.
        return definition
    validator = getattr(config_class, "model_validate", None)
    if callable(validator):
        return validator(definition)
    from_json = getattr(config_class, "from_json", None)
    if callable(from_json):
        return from_json(json.dumps(definition))
    return config_class(**definition)


def build_flow(handlers: Any, *, flow: FourThreeTwoFlow, module: Any | None = None) -> Any:
    """Join the config to its handlers (``Flow(config, handlers=...)``, new API)."""
    resolved = flows_module(module)
    factory = getattr(resolved, "Flow", None)
    if factory is None:  # pragma: no cover - depends on the installed generation
        raise EngineDependencyError(
            "the installed Pipecat Flows has no 'Flow' class; install the current "
            f"pipecat-ai ({INSTALL_HINT})"
        )
    return factory(build_flow_config(flow, module=resolved), handlers=handlers)


def node_for_phase(flow: FourThreeTwoFlow, phase: Phase) -> str:
    """Name of the graph node that announces ``phase`` (used by the runtime driver)."""
    for node in node_specs(flow):
        if node.phase is phase:
            if phase is Phase.SPEAKING:
                return f"round_{max(flow.round_index, 1)}"
            return node.name
    raise EngineDependencyError(f"the 4/3/2 graph has no node for phase {phase.value}")


def describe(flow: FourThreeTwoFlow) -> dict[str, Any]:
    """Small diagnostic payload: is Flows installed, and what would be built."""
    return {
        "kind": KIND,
        "mode": flow.mode.value if isinstance(flow.mode, ProtocolMode) else str(flow.mode),
        "flows_available": flows_available(),
        "modules": list(FLOWS_MODULES),
        "initial_node": INITIAL_NODE,
        "nodes": [node.name for node in node_specs(flow)],
    }


__all__ = [
    "FLOWS_MODULES",
    "INITIAL_NODE",
    "INSTALL_HINT",
    "FlowFunctionSpec",
    "FlowNodeSpec",
    "build_flow",
    "build_flow_config",
    "describe",
    "flow_definition",
    "flows_available",
    "flows_module",
    "node_for_phase",
    "node_specs",
]
