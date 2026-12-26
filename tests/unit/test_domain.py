# system imports
import json
import re
from pathlib import Path

# third-party imports
import pytest

# local imports
import dotty
from dotty import ConformError, Graph, Message, NodeDefinition, TokenUsage
from dotty.domain.dynamic_variables import secret_variable, substitute
from dotty.domain.errors import DynamicVariableError, RegistrationError
from dotty.domain.identity import child_uid, is_node_name, is_uid
from dotty.domain.node import default_label, model_ports
from dotty.domain.port_types import (
    annotation_of,
    is_compatible,
    normalize_vectors,
    type_name,
)
from dotty.domain.usage import context_size, sum_usage
from dotty.domain.versioning import find_chain, make_step
from helpers import make_graph

DOCS = Path(__file__).parents[2] / "docs" / "spec" / "graphs.md"


def documented_json():
    return re.search(r"```json\n(.*?)```", DOCS.read_text(), re.S).group(1)


def test_documented_file_round_trips(engine):
    graph = Graph.from_json(documented_json(), engine.registry)
    data = json.loads(documented_json())
    assert json.loads(graph.to_json()) == data
    assert list(json.loads(graph.to_json())) == list(data)
    again = Graph.from_json(graph.to_json(), engine.registry)
    assert again.to_json() == graph.to_json()


def test_python_builds_the_documented_json(engine):
    graph = Graph(
        "explainer",
        "Explain a topic.",
        "0.1.0",
        registry=engine.registry,
        context_options={"language": "English", "model": "<openrouter-model-id>"},
        execution={"scheduler": "in-process"},
    )
    graph.add_input("topic", str)
    graph.add_output("answer", str)
    question = graph.add(
        "builtin:text-node",
        name="question",
        inputs={"text": "Answer in ${CONTEXT_OPTIONS.language}. Explain:"},
    )
    prompt = graph.add("builtin:merge-texts", name="prompt")
    answer = graph.add(
        "builtin:inference",
        name="answer",
        inputs={"model": "${CONTEXT_OPTIONS.model}"},
        description="Write the final explanation.",
        category="reasoning",
        post_cook=["my_package.hooks:record_cost"],
    )
    question.outputs.text > prompt.inputs.texts
    graph.inputs.topic > prompt.inputs.texts
    prompt.outputs.text > answer.inputs.prompt
    answer.outputs.text > graph.outputs.answer
    built, documented = (json.loads(graph.to_json()), json.loads(documented_json()))
    del built["uid"], documented["uid"]
    assert json.dumps(built) == json.dumps(documented)


def test_uids():
    parent = "6f1c1a0e-3b0f-4c53-9d0e-0b8a6f0f7d21"
    assert child_uid(parent, "a") == child_uid(parent, "a")
    assert child_uid(parent, "a") != child_uid(parent, "b")
    assert is_uid(parent) and not is_uid("a_node")
    assert not is_node_name("graph") and not is_node_name("aB")
    assert not is_node_name("a-b") and is_node_name("a_1")


def test_duplicate_changes_every_uid(engine):
    graph = make_graph(engine)
    node = graph.add("test:echo", name="a", inputs={"text": "x"})
    copy = graph.duplicate()
    assert copy.uid != graph.uid
    assert copy.node("a").uid != node.uid
    copy.node("a").set_input("text", "y")
    assert graph.node("a").spec.inputs == {"text": "x"}


@pytest.mark.parametrize(
    ("source", "target", "expected"),
    [
        ("str", "str", True),
        ("str", "int", False),
        ("int", "float", True),
        ("float", "int", False),
        ("bool", "int", False),
        ("str", "any", True),
        ("any", "message", True),
        ("list[int]", "list[float]", True),
        ("list[any]", "list[message]", True),
        ("list[str]", "str", False),
        ("str", "str | int", True),
        ("str | int", "str", False),
        ("dict[str, int]", "dict[str, float]", True),
        ("vector", "list[float]", False),
        ("message", "tool_call", False),
    ],
)
def test_compatibility(source, target, expected):
    assert is_compatible(source, target) is expected


def test_type_names():
    for name in ("list[message]", "dict[str, any]", "vector", "str | int"):
        assert type_name(annotation_of(name)) == name
    assert type_name(str | None) == "str"
    for wrong in ("strr", "list[", "list[str]]", "", "a:b"):
        with pytest.raises(RegistrationError):
            annotation_of(wrong)


def test_vectors_become_float32():
    [[value]] = normalize_vectors("list[vector]", [[0.1]])
    assert value != 0.1 and abs(value - 0.1) < 1e-6
    assert normalize_vectors("list[float]", [0.1]) == [0.1]


def test_substitution():
    options = {"n": 3, "text": "${ENV_VAR.HOME}", "list": [1]}
    env = {"HOME": "/me"}.get
    assert substitute("${CONTEXT_OPTIONS.n}", options, env) == 3
    assert substitute("n=${CONTEXT_OPTIONS.n}", options, env) == "n=3"
    assert substitute("$${CONTEXT_OPTIONS.n}", options, env) == ("${CONTEXT_OPTIONS.n}")
    assert substitute({"a": ["${ENV_VAR.HOME}"]}, options, env) == {"a": ["/me"]}
    # What was inserted is not resolved again.
    assert substitute("${CONTEXT_OPTIONS.text}", options, env) == ("${ENV_VAR.HOME}")
    assert substitute("${ENV_VAR.HOME}", options, None) == "${ENV_VAR.HOME}"
    for wrong in ("${CONTEXT_OPTIONS.x}", "${ENV_VAR.X}", "${other}"):
        with pytest.raises(DynamicVariableError):
            substitute(wrong, options, env)


def test_secret_literals():
    assert secret_variable("${ENV_VAR.A_KEY}") == "A_KEY"
    for wrong in ("sk-1", "x${ENV_VAR.A_KEY}", "${CONTEXT_OPTIONS.a}", None):
        assert secret_variable(wrong) is None


def test_usage_sums():
    one = TokenUsage(input_tokens=1, output_tokens=2, cost=0.5, model="a")
    two = TokenUsage(input_tokens=3, output_tokens=4, estimated=True)
    total = sum_usage([one, two])
    assert (total.input_tokens, total.output_tokens) == (4, 6)
    assert total.cost == 0.5 and total.estimated


def test_context_size_uses_the_latest_report():
    messages = [
        Message(role="user", tokens=50),
        Message(role="assistant", tokens=5, context_tokens=70),
        Message(role="user", tokens=7),
    ]
    assert context_size(messages) == 77
    assert context_size(messages[:1]) == 50


def test_conform_chains():
    steps = [make_step("0.1.0", "0.2.0", str), make_step("0.2.0", "0.10.0", str)]
    assert len(find_chain(steps, "0.1.0", {"0.10.0"})) == 2
    assert len(find_chain(steps, "0.1.0", {"0.2.0", "0.10.0"})) == 1
    assert find_chain(steps, "0.0.1", {"0.10.0"}) is None
    with pytest.raises(ConformError):
        make_step("0.2.0", "0.1.0", str)


@pytest.mark.parametrize("name", ["inference", "agent-loop"])
def test_old_model_nodes_are_conformed(engine, name):
    node = {"name": "a", "type": f"builtin:{name}", "type_version": "0.1.0"}
    old = {"schema_version": "1.0.0", "name": "g", "version": "0.1.0", "nodes": [node]}
    old["nodes"][0]["inputs"] = {"prompt": "question"}
    old["description"] = "Written before labels and web search."
    graph = Graph.from_json(json.dumps(old), engine.registry)
    data = json.loads(graph.to_json())
    assert data["schema_version"] == "1.2.0"
    assert data["nodes"][0]["type_version"] == "0.2.0"
    # A search costs money and sends text elsewhere: the author must ask for it.
    assert data["nodes"][0]["inputs"] == {"prompt": "question", "web_search": False}


def test_labels(engine):
    assert default_label("max_steps") == "Max steps"
    assert default_label("tone") == "Tone"
    graph = make_graph(engine)
    graph.add_input("user_prompt", str, label="Question")
    graph.add_input("other_text", str)
    again = Graph.from_json(graph.to_json(), engine.registry)
    inputs = json.loads(again.to_json())["inputs"]
    assert inputs["user_prompt"]["label"] == "Question"
    assert "label" not in inputs["other_text"]


def test_labels_of_node_ports():
    # third-party imports
    from pydantic import BaseModel

    # local imports
    from dotty import port_field

    class Ports(BaseModel):
        city: str = port_field(label="Town")
        zip_code: str

    assert [port.label for port in model_ports(Ports).values()] == ["Town", None]


def test_registration_checks():
    # third-party imports
    from pydantic import BaseModel

    # local imports
    from dotty import Node, port_field, register_node

    class Ports(BaseModel):
        text: str

    class Wrong(BaseModel):
        text: str = port_field(multiple=True)

    class Unknown(BaseModel):
        value: Ports

    def make(**more):
        class Made(Node[Ports, Ports]):
            definition = NodeDefinition(
                **{"name": "made", "description": "x", "version": "1.0.0", **more}
            )

        return Made

    register_node(make())
    with pytest.raises(RegistrationError, match="usage"):
        register_node(make(consumes_tokens=True))
    with pytest.raises(RegistrationError, match="semver"):
        register_node(make(version="1.0"))
    with pytest.raises(RegistrationError, match="list"):
        model_ports(Wrong)
    with pytest.raises(RegistrationError, match="register_port_type"):
        model_ports(Unknown)


def test_every_public_name_can_be_imported():
    for name in dotty.__all__:
        assert getattr(dotty, name) is not None
