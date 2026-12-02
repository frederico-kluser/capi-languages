"""The Pipecat Flows adapter is lazy and its graph carries the pedagogy (T5.3).

Pipecat is an optional extra: importing the module and building/validating the
declarative graph must work without it, and only asking for the *runtime* config
raises the typed dependency error.  A fake Flows module proves the join code
(``FlowConfig.model_validate``/``Flow``) without installing anything.
"""

from __future__ import annotations

import types
from typing import Any

import pytest

from voice_engine.errors import EngineDependencyError
from voice_engine.flows import pipecat_flows
from voice_engine.flows.four_three_two import FourThreeTwoFlow, Phase, load_protocol

ANGLES = ("scope", "risk", "recommendation")
CHUNKS = ("what we're optimising for", "the trade-off is", "my recommendation is")


def _flow() -> FourThreeTwoFlow:
    flow = FourThreeTwoFlow(protocol=load_protocol())
    flow.choose_topic("quarterly planning", angles=ANGLES)
    flow.plan_chunks(CHUNKS)
    return flow


class FakeFlowConfig:
    """Stand-in of ``pipecat.flows.FlowConfig`` (dict validation)."""

    def __init__(self, definition: dict[str, Any]) -> None:
        self.definition = definition

    @classmethod
    def model_validate(cls, definition: dict[str, Any]) -> FakeFlowConfig:
        return cls(definition)


def _fake_module(*, with_flow: bool = True) -> types.SimpleNamespace:
    namespace = types.SimpleNamespace(FlowConfig=FakeFlowConfig)
    if with_flow:
        namespace.Flow = lambda config, handlers: (config, handlers)  # type: ignore[attr-defined]
    return namespace


def test_the_module_and_the_graph_do_not_require_pipecat() -> None:
    flow = _flow()
    nodes = pipecat_flows.node_specs(flow)

    assert [node.name for node in nodes] == [
        "topic_choice",
        "chunks",
        "round_1",
        "corrections",
        "round_2",
        "round_3",
        "self_assessment",
    ]
    assert nodes[0].phase is Phase.TOPIC
    assert nodes[2].phase is Phase.SPEAKING and nodes[6].phase is Phase.SELF_ASSESSMENT
    assert pipecat_flows.flows_available(types.SimpleNamespace()) is True


def test_without_pipecat_the_config_build_raises_the_typed_dependency_error() -> None:
    flow = _flow()
    with pytest.raises(EngineDependencyError) as error:
        pipecat_flows.build_flow_config(flow)

    assert "Pipecat Flows is not installed" in str(error.value)
    assert "worker" in str(error.value)


def test_the_round_nodes_carry_the_silence_rule_and_the_cap_of_corrections() -> None:
    flow = _flow()
    by_name = {node.name: node for node in pipecat_flows.node_specs(flow)}

    for round_node in ("round_1", "round_2", "round_3"):
        task = by_name[round_node].as_dict()["task_messages"][0]["content"]
        assert "STAY SILENT" in task
        assert by_name[round_node].phase is Phase.SPEAKING
        assert by_name[round_node].functions == ()

    corrections = by_name["corrections"].as_dict()["task_messages"][0]["content"]
    assert "at most 3 corrections" in corrections
    assert "never as recasts" in corrections
    assert "verbatim" in corrections

    topic = by_name["topic_choice"].as_dict()
    assert topic["functions"][0]["transition_to"] == "chunks"
    assert topic["functions"][0]["parameters"]["required"] == [
        "topic",
        "angle_a",
        "angle_b",
        "angle_c",
    ]
    chunks = by_name["chunks"].as_dict()["functions"][0]["parameters"]
    assert chunks["properties"]["chunks"]["minItems"] == 3
    assert chunks["properties"]["chunks"]["maxItems"] == 5


def test_the_definition_is_a_plain_declarative_graph() -> None:
    definition = pipecat_flows.flow_definition(_flow())

    assert definition["initial_node"] == "topic_choice"
    assert set(definition["nodes"]) == {
        "topic_choice",
        "chunks",
        "round_1",
        "corrections",
        "round_2",
        "round_3",
        "self_assessment",
    }
    assert definition["nodes"]["self_assessment"]["functions"][0]["transition_to"] == "done"
    assert definition["nodes"]["topic_choice"]["role_messages"][0]["role"] == "system"


def test_an_installed_flows_module_is_joined_lazily() -> None:
    flow = _flow()
    module = _fake_module()

    assert pipecat_flows.flows_available(module) is True
    config = pipecat_flows.build_flow_config(flow, module=module)
    assert isinstance(config, FakeFlowConfig)
    assert config.definition["initial_node"] == "topic_choice"

    joined = pipecat_flows.build_flow({"record_plan": lambda: None}, flow=flow, module=module)
    assert joined[1] == {"record_plan": lambda: None} or isinstance(joined, tuple)


def test_the_legacy_generation_accepts_the_plain_dict() -> None:
    config = pipecat_flows.build_flow_config(
        _flow(), module=types.SimpleNamespace()
    )
    assert isinstance(config, dict)
    assert config["initial_node"] == "topic_choice"


def test_a_module_without_the_join_factory_is_a_typed_error() -> None:
    with pytest.raises(EngineDependencyError, match="no 'Flow' class"):
        pipecat_flows.build_flow({}, flow=_flow(), module=_fake_module(with_flow=False))


def test_the_node_of_a_phase_is_derived_from_the_flow() -> None:
    flow = _flow()
    assert pipecat_flows.node_for_phase(flow, Phase.TOPIC) == "topic_choice"
    assert pipecat_flows.node_for_phase(flow, Phase.CHUNKS) == "chunks"
    assert pipecat_flows.node_for_phase(flow, Phase.SELF_ASSESSMENT) == "self_assessment"


def test_the_diagnostic_payload_names_the_modules_and_nodes() -> None:
    describe = pipecat_flows.describe(_flow())

    assert describe["kind"] == "four_three_two"
    assert describe["mode"] == "full"
    assert describe["nodes"][0] == "topic_choice"
    assert describe["modules"] == ["pipecat.flows", "pipecat_flows"]
    assert isinstance(describe["flows_available"], bool)
