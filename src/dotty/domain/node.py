"""Base classes of nodes, their definition and their context."""

from __future__ import annotations

# system imports
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass, field
from typing import (
    Any,
    ClassVar,
    Generic,
    Literal,
    NoReturn,
    Protocol,
    TypeAlias,
    TypeVar,
    get_args,
    get_origin,
)

# third-party imports
from pydantic import BaseModel, ConfigDict, Field, SecretStr, TypeAdapter
from pydantic_core import PydanticUndefined

# local imports
from dotty.domain.errors import RegistrationError
from dotty.domain.messages import Json, SideEffects
from dotty.domain.models import CachePolicy, GraphBody, GraphPatch, NodeSpec, PortSpec
from dotty.domain.port_types import type_name
from dotty.domain.services import Services
from dotty.domain.usage import TokenUsage, UsageReport
from dotty.domain.versioning import ConformNode, ConformStep, is_version, make_step

InputsT = TypeVar("InputsT")
OutputsT = TypeVar("OutputsT")
NodeClass = TypeVar("NodeClass", bound="type[Node[Any, Any]]")
Runtime: TypeAlias = Literal["host", "python", "code", "ruby", "go", "rust", "file"]

_TO_JSON: TypeAdapter[Any] = TypeAdapter(Any)

GENERIC = "generic"
INSTRUCTION = "instruction"
CONTEXT = "context"
TOOL_RESULT = "tool-result"
REASONING = "reasoning"
SUMMARY = "summary"
CONTROL = "control"


def default_label(name: str) -> str:
    """Return the label of a port that declares none: ``max_steps``, ``Max steps``."""
    text = name.replace("_", " ").strip()
    return text[:1].upper() + text[1:]


def port_field(
    default: Json = PydanticUndefined,
    *,
    multiple: bool = False,
    resolve_dynamic_variables: bool = False,
    label: str | None = None,
    description: str | None = None,
    verbatim: bool = False,
) -> Json:
    """Declare a port with options.

    :param default: Default value. Without one, the input is required.
    :param multiple: Accept many edges; the port must have a list type.
    :param resolve_dynamic_variables: On an output, resolve ``CONTEXT_OPTIONS``
        dynamic variables in the value.
    :param label: Name of the port for people. Default: made from its name.
    :param description: What the port is for.
    :param verbatim: On an input, take the literal as it is written: no
        dynamic variable is resolved, and no edge can enter the port.
    """
    extra: dict[str, Json] = {
        "multiple": multiple,
        "resolve_dynamic_variables": resolve_dynamic_variables,
        "verbatim": verbatim,
    }
    return Field(default, title=label, description=description, json_schema_extra=extra)


class PortInfo(BaseModel):
    """A port of a node, whatever declared it.

    ``label`` is None when none was declared: see ``default_label``.
    """

    model_config = ConfigDict(frozen=True)

    type: str
    label: str | None = None
    required: bool = False
    default: Any = None
    multiple: bool = False
    resolve_dynamic_variables: bool = False
    description: str | None = None
    verbatim: bool = False


def declared_port(spec: PortSpec) -> PortInfo:
    """Return the input port that a description declares, seen from outside."""
    return PortInfo(
        type=spec.type,
        label=spec.label,
        required=not spec.has_default,
        default=spec.default,
        multiple=spec.multiple,
        description=spec.description,
    )


class NodeDefinition(BaseModel):
    """Metadata of a node type.

    With ``side_effects_from_tool``, the side effects of a cook are those of
    the tool in its inputs, and its action begins when the tool is called.
    With ``acts_through_web``, the action begins when a web request is sent.
    With ``declares_ports``, each node adds its own ports to those of the type,
    and the inputs and outputs models must allow extra fields.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
    description: str = Field(min_length=1)
    version: str
    category: str = Field(default=GENERIC, pattern=r"^[a-z][a-z0-9-]*$")
    runtime: Runtime | None = None
    entrypoint: str | None = None
    consumes_tokens: bool = False
    side_effects: SideEffects = "read_only"
    side_effects_from_tool: bool = False
    acts_through_web: bool = False
    cache_policy: CachePolicy = "auto"
    default_pre_cook: tuple[str, ...] = ()
    default_post_cook: tuple[str, ...] = ()
    accepts_files: bool = False
    declares_ports: bool = False


@dataclass(frozen=True)
class InputSource:
    """The node connected to an input."""

    path: str
    category: str


class _Done:
    """An awaitable that is already finished."""

    def __await__(self) -> Generator[None, None, None]:
        """Finish at once."""
        return iter(())  # type: ignore[return-value]


class CookSink(Protocol):
    """Receives what a node says while it cooks, from any thread."""

    def log(self, level: str, message: str) -> None:
        """Record a log message."""
        ...

    def chunk(self, port: str, text: str) -> None:
        """Record a part of a text output."""
        ...


@dataclass
class CookContext:
    """What node code knows of its cook, and what it can do."""

    services: Services
    sink: CookSink
    node_uid: str
    parent_uid: str
    node_path: str
    run_id: str
    category: str = GENERIC
    idempotency_key: str = ""
    env: Mapping[str, str] = field(default_factory=dict)
    context_options: Mapping[str, Any] = field(default_factory=dict)
    sources: Mapping[str, InputSource] = field(default_factory=dict)
    cancelled: Callable[[], bool] = lambda: False
    inactive_outputs: set[str] = field(default_factory=set)

    @property
    def is_cancelled(self) -> bool:
        """Whether the cook was cancelled. Long loops should check it."""
        return self.cancelled()

    def log(self, message: str, level: str = "info") -> _Done:
        """Log a message. A synchronous node may call it without await."""
        self.sink.log(level, message)
        return _Done()

    def stream(self, port: str, text: str) -> _Done:
        """Send a part of a text output before the node is finished."""
        self.sink.chunk(port, text)
        return _Done()

    def deactivate(self, port: str) -> None:
        """Make an output inactive: nodes that need it are skipped."""
        self.inactive_outputs.add(port)


@dataclass(frozen=True)
class GeneratorResult:
    """The outputs of a generator, and the nodes to add after it."""

    outputs: BaseModel
    patch: GraphPatch


class Node(Generic[InputsT, OutputsT]):
    """Base class of node types. Subclasses implement ``cook``."""

    definition: ClassVar[NodeDefinition]
    inputs_model: ClassVar[type[BaseModel]]
    outputs_model: ClassVar[type[BaseModel]]
    conform_steps: ClassVar[list[ConformStep]]
    registered: ClassVar[bool] = False
    generator: ClassVar[bool] = False

    def __init_subclass__(cls, **kwargs: Json) -> None:
        """Read the inputs and outputs models from the type arguments."""
        super().__init_subclass__(**kwargs)
        cls.conform_steps = []
        cls.registered = False
        for base in getattr(cls, "__orig_bases__", ()):
            origin, args = get_origin(base), get_args(base)
            if (
                isinstance(origin, type)
                and issubclass(origin, Node)
                and len(args) == 2
                and all(isinstance(arg, type) for arg in args)
            ):
                cls.inputs_model, cls.outputs_model = args

    def cook(self, inputs: InputsT, context: CookContext) -> Json:
        """Cook the node. May be ``async def``.

        :param inputs: Validated input values.
        :param context: Services, logging and streaming for this cook.
        :returns: The outputs, or a ``GeneratorResult``.
        """
        raise NotImplementedError

    @classmethod
    def conform_step(
        cls, from_version: str, to_version: str
    ) -> Callable[
        [Callable[[ConformNode], ConformNode]], Callable[[ConformNode], ConformNode]
    ]:
        """Register an upgrade of stored nodes of this type.

        :returns: A decorator for a function that upgrades a ``ConformNode``.
        """

        def register(
            function: Callable[[ConformNode], ConformNode],
        ) -> Callable[[ConformNode], ConformNode]:
            step = make_step(from_version, to_version, function)
            cls.conform_steps.append(step)
            return function

        return register

    @classmethod
    def validate_in_graph(cls, node: NodeSpec, body: GraphBody) -> list[str]:
        """Return the problems of a node that depend on its graph."""
        return []


class ContainerNode(Node[InputsT, OutputsT]):
    """A node that contains nodes. Its ports may depend on its body."""

    def __init__(self, body: GraphBody | None = None) -> None:
        """Create the container.

        :param body: The body its author wrote, if it takes one.
        """
        self.body = body

    @classmethod
    def ports(
        cls, body: GraphBody | None
    ) -> tuple[dict[str, PortInfo], dict[str, PortInfo]]:
        """Return the input and output ports for a body."""
        return model_ports(cls.inputs_model), model_ports(cls.outputs_model)


class DynamicComposite(ContainerNode[InputsT, OutputsT]):
    """A container that builds its body when its inputs are known."""

    def expand(self, inputs: dict[str, Any]) -> GraphBody:
        """Build the body. Must be pure, as it is repeated on each run.

        :param inputs: Input values, as JSON. Secrets are left out.
        """
        raise NotImplementedError


class IterativeComposite(ContainerNode[InputsT, OutputsT]):
    """A container that builds one numbered iteration after another."""

    def next_iteration(
        self, inputs: dict[str, Any], index: int, previous: dict[str, Any] | None
    ) -> GraphBody | None:
        """Build the next iteration, or return None to stop. Must be pure.

        An input of the body gets the output of the previous iteration that
        has the same name, else the input of the container.

        :param inputs: Input values of the container, as JSON.
        :param index: Number of the iteration, from 0.
        :param previous: Outputs of the previous iteration, as JSON.
        """
        raise NotImplementedError

    def finish(
        self, previous: dict[str, Any], steps: int, usage: TokenUsage
    ) -> dict[str, Any]:
        """Return the outputs of the container, as JSON.

        :param previous: Outputs of the last iteration.
        :param steps: How many iterations there were.
        :param usage: What all of them consumed.
        """
        raise NotImplementedError


def model_ports(model: type[BaseModel]) -> dict[str, PortInfo]:
    """Return the ports declared by an inputs or outputs model.

    :raises RegistrationError: If a field cannot be a port.
    """
    ports = {}
    for name, info in model.model_fields.items():
        extra = info.json_schema_extra
        extra = extra if isinstance(extra, dict) else {}
        kind = type_name(info.rebuild_annotation())
        multiple = bool(extra.get("multiple"))
        if multiple and not kind.startswith("list["):
            raise RegistrationError(
                f"{model.__name__}.{name}: a port that accepts many edges "
                "must have a list type."
            )
        default = None
        if not info.is_required():
            default = info.get_default(call_default_factory=True)
            if isinstance(default, SecretStr):
                default = default.get_secret_value()
            else:
                default = _TO_JSON.dump_python(default, mode="json")
        ports[name] = PortInfo(
            type=kind,
            label=info.title,
            required=info.is_required(),
            default=default,
            multiple=multiple,
            resolve_dynamic_variables=bool(extra.get("resolve_dynamic_variables")),
            description=info.description,
            verbatim=bool(extra.get("verbatim")),
        )
    return ports


def register_node(cls: NodeClass) -> NodeClass:
    """Mark a class as a node type, so that its library provides it.

    :raises RegistrationError: If the class is not a complete node type.
    """

    def fail(problem: str) -> NoReturn:
        raise RegistrationError(f"{cls.__name__}: {problem}")

    for name in ("definition", "inputs_model", "outputs_model"):
        if not hasattr(cls, name):
            fail("declare a definition and derive from Node[Inputs, Outputs].")
    if not is_version(cls.definition.version):
        fail(f"version {cls.definition.version!r} is not strict semver.")
    outputs = model_ports(cls.outputs_model)
    model_ports(cls.inputs_model)
    if any("secret" in port.type for port in outputs.values()):
        fail("an output cannot be a secret.")
    if cls.definition.consumes_tokens and (
        "usage" not in outputs or outputs["usage"].type != "usage"
    ):
        fail("a node that consumes tokens needs a 'usage' output.")
    cls.registered = True
    return cls


@dataclass
class HookContext:
    """What a hook can read and change."""

    node: NodeSpec
    graph: GraphBody
    node_path: str
    inputs: BaseModel
    usage: UsageReport
    run_id: str
    services: Services
    sink: CookSink
    set_input_value: Callable[[str, Any], None]
    set_output_value: Callable[[str, Any], None] | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    insertion: Insertion | None = None
    may_insert: bool = False

    def log(self, message: str, level: str = "info") -> _Done:
        """Log a message on behalf of the node."""
        self.sink.log(level, message)
        return _Done()

    def set_input(self, port: str, value: Json) -> None:
        """Replace an input value. Only for a pre hook.

        :raises RegistrationError: If called from a post hook.
        """
        if self.set_output_value is not None:
            raise RegistrationError("A post hook cannot change an input.")
        self.set_input_value(port, value)

    def set_output(self, port: str, value: Json) -> None:
        """Replace an output value. Only for a post hook.

        :raises RegistrationError: If called from a pre hook.
        """
        if self.set_output_value is None:
            raise RegistrationError("A pre hook cannot change an output.")
        self.set_output_value(port, value)

    def insert_before(
        self,
        port: str,
        node: NodeSpec,
        *,
        input_port: str | None = None,
        output_port: str | None = None,
    ) -> None:
        """Put a new node on the edge entering a port. Only for a pre hook.

        A hook can do this once per cook. The node may use ``inherits_from``.

        :param port: Input port of this node, which must have one edge.
        :param node: The new node, named ``<node>_<role>``.
        :param input_port: Port that takes over the edge; default ``port``.
        :param output_port: Port to connect here; default ``port``.
        :raises RegistrationError: If an insertion is not allowed now.
        """
        if not self.may_insert or self.insertion is not None:
            raise RegistrationError(
                f"{self.node_path}: a pre hook can insert one node per cook."
            )
        self.insertion = Insertion(
            port=port,
            node=node,
            input_port=input_port or port,
            output_port=output_port or port,
        )


class Insertion(BaseModel):
    """A node that a hook puts on the edge entering a port."""

    model_config = ConfigDict(frozen=True)

    port: str
    node: NodeSpec
    input_port: str
    output_port: str
