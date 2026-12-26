"""Validation of graph descriptions against the registry."""

from __future__ import annotations

# system imports
import re
from collections.abc import Mapping
from functools import lru_cache

# third-party imports
from pydantic import BaseModel, TypeAdapter, ValidationError

# local imports
from dotty.application.registry import NodeType, Registry
from dotty.domain.dynamic_variables import (
    find_dynamic_variables,
    has_dynamic_variable,
    is_secret_name,
    secret_variable,
)
from dotty.domain.errors import (
    DynamicVariableError,
    EncryptionError,
    NotFoundError,
    RegistrationError,
    SchedulerNotAvailableError,
)
from dotty.domain.identity import is_node_name, join_path
from dotty.domain.messages import Json
from dotty.domain.models import (
    SCHEDULERS,
    EdgeSpec,
    ExecutionSpec,
    GraphBody,
    GraphSpec,
    NodePortsSpec,
    NodeSpec,
    parse_port_ref,
)
from dotty.domain.node import PortInfo, declared_port
from dotty.domain.port_types import annotation_of, element_type, is_compatible
from dotty.domain.topology import find_cycle
from dotty.domain.versioning import is_version

_HOOK = re.compile(r"[A-Za-z_][\w.]*:[A-Za-z_][\w.]*\Z")
_CATEGORY = re.compile(r"[a-z][a-z0-9-]*\Z")
_PORT = re.compile(r"[a-z][a-z0-9_]*\Z")


def describe_error(error: ValidationError) -> str:
    """Return a validation error as text, without the values it rejects."""
    parts = []
    for item in error.errors(include_input=False, include_url=False):
        place = ".".join(str(part) for part in item["loc"])
        parts.append(f"{place}: {item['msg']}" if place else item["msg"])
    return "; ".join(parts)


@lru_cache(maxsize=512)
def adapter_of(type_name: str) -> TypeAdapter[Json]:
    """Return the validator of a port type name."""
    return TypeAdapter(annotation_of(type_name))


@lru_cache(maxsize=512)
def _field_adapter(model: type[BaseModel], name: str) -> TypeAdapter[Json]:
    """Return the validator of a field, with its constraints."""
    return TypeAdapter(model.model_fields[name].rebuild_annotation())


def input_adapter(
    port: PortInfo, node_type: NodeType | None, name: str
) -> TypeAdapter[Json]:
    """Return the validator of an input.

    :param port: The input port.
    :param node_type: Type of the node, whose model can say more than the port.
    :param name: Name of the port.
    """
    if node_type is not None and name in node_type.inputs_model.model_fields:
        return _field_adapter(node_type.inputs_model, name)
    return adapter_of(port.type)


def check_literal(
    port: PortInfo, value: Json, node_type: NodeType | None, name: str
) -> str | None:
    """Return what is wrong with an authored literal, or None.

    :param port: The input port.
    :param value: The literal.
    :param node_type: Type of the node, if its inputs model is fixed.
    :param name: Name of the port.
    """
    if port.type == "secret":
        if secret_variable(value) is None:
            return (
                "a secret must be exactly one ${ENV_VAR.NAME} dynamic variable, "
                "never the value itself"
            )
        return None
    if port.verbatim:
        return _check_type(port, value, node_type, name)
    try:
        found = list(find_dynamic_variables(value))
    except DynamicVariableError as error:
        return str(error)
    for space, variable in found:
        if space == "ENV_VAR" and is_secret_name(variable):
            return f"{variable} looks like a secret; use it in a secret port"
    if has_dynamic_variable(value):
        return None
    return _check_type(port, value, node_type, name)


def _check_type(
    port: PortInfo, value: Json, node_type: NodeType | None, name: str
) -> str | None:
    """Return why a value does not have the type of a port, or None."""
    try:
        input_adapter(port, node_type, name).validate_python(value)
    except ValidationError as error:
        return describe_error(error)
    return None


def _find_port(
    body: GraphBody, registry: Registry, reference: str, *, source: bool
) -> tuple[PortInfo, str]:
    """Return the port of one end of an edge.

    :raises ValueError: If there is no such port on that side.
    """
    name, kind, port = parse_port_ref(reference)
    if name == "graph":
        expected, specs = (
            ("inputs", body.inputs) if source else ("outputs", body.outputs)
        )
        if kind != expected:
            side = "start from" if source else "end at"
            raise ValueError(f"an edge can only {side} graph.{expected}")
        ports = {key: declared_port(spec) for key, spec in specs.items()}
    else:
        expected = "outputs" if source else "inputs"
        if kind != expected:
            side = "start from an output" if source else "end at an input"
            raise ValueError(f"{reference} is wrong: an edge must {side}")
        node = body.node(name)
        if node is None:
            raise ValueError(
                f"there is no node {name!r} in this graph; edges connect "
                "siblings and cross levels through graph ports"
            )
        try:
            node_type = registry.get(node.type, node.type_version)
        except NotFoundError as error:
            raise ValueError(str(error)) from error
        ports = node_type.ports_of(node)[1 if source else 0]
    if port not in ports:
        known = ", ".join(ports) or "none"
        raise ValueError(f"{name} has no {expected} port {port!r} ({known})")
    return ports[port], name


def check_edge(body: GraphBody, registry: Registry, edge: EdgeSpec) -> str | None:
    """Return why an edge is not allowed, or None.

    :param body: The graph, without the edge or with it.
    :param registry: Known node types.
    :param edge: The edge.
    """
    try:
        source, source_name = _find_port(body, registry, edge.source, source=True)
        target, _ = _find_port(body, registry, edge.target, source=False)
        if target.verbatim:
            return "this input is only written in the node: it takes no edge"
        wanted = element_type(target.type) if target.multiple else target.type
        secrets = (source.type == "secret", wanted == "secret")
        if any(secrets):
            if all(secrets) and source_name == "graph":
                return None
            return "a secret can only go from a graph input to a secret input"
        if not is_compatible(source.type, wanted):
            return f"type {source.type} cannot be connected to {wanted}"
    except (ValueError, RegistrationError) as error:
        return str(error)
    return None


def needed_ports(node: NodeSpec, node_type: NodeType, registry: Registry) -> set[str]:
    """Return the inputs of a node that must have a value.

    Those that come from the body of a container depend on what the body does with them.
    """
    inputs = node_type.ports_of(node)[0]
    needed = {name for name, port in inputs.items() if port.required}
    if node.body is None:
        return needed
    return needed - (node.body.inputs.keys() - needed_inputs(node.body, registry))


def needed_inputs(body: GraphBody, registry: Registry) -> set[str]:
    """Return the inputs of a graph that must have a value.

    They have no default, and an edge takes them to an input that a node requires.
    """
    needed = set()
    for edge in body.edges:
        source, _, name = parse_port_ref(edge.source)
        target, _, port = parse_port_ref(edge.target)
        node = body.node(target)
        spec = body.inputs.get(name)
        if source != "graph" or edge.replaced_by or node is None:
            continue
        if spec is None or spec.has_default or name in needed:
            continue
        try:
            node_type = registry.get(node.type, node.type_version)
            if port in needed_ports(node, node_type, registry):
                needed.add(name)
        except (NotFoundError, RegistrationError, ValueError):
            # validate_graph reports it, with the path of the node.
            continue
    return needed


class _Validator:
    """Collects every problem of a graph."""

    def __init__(self, registry: Registry) -> None:
        self.registry = registry
        self.errors: list[str] = []

    def add(self, path: str, problem: str) -> None:
        self.errors.append(f"{path or 'graph'}: {problem}")

    def body(self, body: GraphBody, path: str) -> None:
        self._ports(body, path)
        seen: set[str] = set()
        for node in body.nodes:
            node_path = join_path(path, node.name)
            if not is_node_name(node.name):
                self.add(
                    node_path,
                    "a node name must be snake_case, start with a letter, and "
                    "not be graph, inputs or outputs",
                )
            if node.name in seen:
                self.add(node_path, "another node has the same name")
            seen.add(node.name)
            self._node(body, node, node_path)
        self._groups(body, path)
        connected = self._edges(body, path)
        for name in body.outputs:
            if not any(e.target == f"graph.outputs.{name}" for e in body.edges):
                self.add(path, f"graph output {name!r} is not connected")
        cycle = find_cycle(body) if connected else None
        if cycle:
            self.add(path, f"there is a cycle: {' > '.join(cycle)}")

    def _groups(self, body: GraphBody, path: str) -> None:
        grouped: set[str] = set()
        for group in body.groups:
            for name in group.nodes:
                if body.node(name) is None:
                    self.add(path, f"group {group.name!r} has no node {name!r}")
                elif name in grouped:
                    self.add(path, f"node {name!r} is in two groups")
                grouped.add(name)

    def _edges(self, body: GraphBody, path: str) -> bool:
        """Check the edges, and return whether all of them are valid."""
        valid = True
        entering: dict[str, int] = {}
        for edge in body.edges:
            if edge.replaced_by:
                continue
            problem = check_edge(body, self.registry, edge)
            if problem:
                valid = False
                self.add(path, f"edge {edge.source} > {edge.target}: {problem}")
                continue
            entering[edge.target] = entering.get(edge.target, 0) + 1
            target, _ = _find_port(body, self.registry, edge.target, source=False)
            if entering[edge.target] == 2 and not target.multiple:
                self.add(path, f"{edge.target} accepts one edge only")
        return valid

    def _ports(
        self, body: GraphBody | NodePortsSpec, path: str, owner: str = "graph"
    ) -> None:
        for kind, ports in (("input", body.inputs), ("output", body.outputs)):
            for name, port in ports.items():
                place = f"{owner} {kind} {name!r}"
                if not _PORT.match(name):
                    self.add(path, f"{place} must be snake_case")
                try:
                    annotation_of(port.type)
                except RegistrationError as error:
                    self.add(path, f"{place}: {error}")
                    continue
                if "secret" in port.type and (
                    kind == "output" or port.type != "secret" or not path
                ):
                    self.add(
                        path, f"{place}: only inputs of nested graphs can be secrets"
                    )
                elif port.multiple and not port.type.startswith("list["):
                    self.add(path, f"{place}: multiple needs a list type")
                elif port.has_default and port.default is not None:
                    info = declared_port(port)
                    problem = check_literal(info, port.default, None, name)
                    if problem:
                        self.add(path, f"{place} default: {problem}")

    def _node(self, body: GraphBody, node: NodeSpec, path: str) -> None:
        try:
            node_type = self.registry.get(node.type, node.type_version)
        except NotFoundError as error:
            self.add(path, str(error))
            return
        self._settings(node, node_type, path)
        if node.body is not None:
            if not node_type.is_container:
                self.add(path, f"{node.type} does not take a body")
                return
            self.body(node.body, path)
        if node.ports is not None:
            self._declared_ports(node.ports, node_type, path)
        try:
            ports, _ = node_type.ports_of(node)
        except (ValueError, RegistrationError) as error:
            self.add(path, str(error))
            return
        self._literals(node, node_type, ports, path)
        needed = needed_ports(node, node_type, self.registry)
        for name in ports:
            given = name in node.inputs or name in node.inherit_inputs
            if name in needed and not given and not body.edges_to(node.name, name):
                self.add(path, f"input {name!r} is required")
        if node_type.cls is not None:
            for problem in node_type.cls.validate_in_graph(node, body):
                self.add(path, problem)

    def _declared_ports(
        self, declared: NodePortsSpec, node_type: NodeType, path: str
    ) -> None:
        if not node_type.definition.declares_ports:
            self.add(path, f"{node_type.type_id} does not take its own ports")
            return
        self._ports(declared, path, "node")
        fixed_inputs, fixed_outputs = node_type.ports()
        clashes = (declared.inputs.keys() & fixed_inputs.keys()) | (
            declared.outputs.keys() & fixed_outputs.keys()
        )
        for name in sorted(clashes):
            self.add(path, f"{node_type.type_id} already has a port {name!r}")

    def _settings(self, node: NodeSpec, node_type: NodeType, path: str) -> None:
        if node.category is not None and not _CATEGORY.match(node.category):
            self.add(path, "a category is a lowercase name")
        hooks = (*node.hooks.pre_cook, *node.hooks.post_cook)
        for hook in hooks:
            if not _HOOK.match(hook):
                self.add(path, f"hook {hook!r} must be 'module:function'")
        if hooks and node_type.is_container:
            self.add(path, "a container has no hooks; put them on its nodes")
        self.execution(node.execution, path)

    def _literals(
        self,
        node: NodeSpec,
        node_type: NodeType,
        ports: Mapping[str, PortInfo],
        path: str,
    ) -> None:
        fixed = None if node_type.is_container else node_type
        for name, value in node.inputs.items():
            if name not in ports:
                known = ", ".join(ports) or "none"
                self.add(path, f"there is no input {name!r} ({known})")
                continue
            problem = check_literal(ports[name], value, fixed, name)
            if problem:
                self.add(path, f"input {name!r}: {problem}")

    def execution(self, spec: ExecutionSpec, path: str) -> None:
        if spec.scheduler is not None and spec.scheduler not in SCHEDULERS:
            self.add(
                path,
                f"unknown scheduler {spec.scheduler!r}; use one of "
                f"{', '.join(SCHEDULERS)}",
            )


def validate_graph(spec: GraphSpec, registry: Registry) -> list[str]:
    """Return every problem of a graph, each with its node path."""
    validator = _Validator(registry)
    if not is_version(spec.version):
        validator.add("", f"version {spec.version!r} is not strict semver")
    validator.execution(spec.execution, "")
    validator.body(spec.body, "")
    return validator.errors


def check_schedulers(
    spec: GraphSpec, argument: str | None, *, encrypted: bool = False
) -> None:
    """Refuse a graph that needs a scheduler that does not exist.

    :param argument: The scheduler given to the run, if any.
    :param encrypted: Whether the data of the cook is encrypted.
    :raises SchedulerNotAvailableError: If one is unknown or reserved.
    :raises EncryptionError: If one would let data leave the engine readable.
    """

    def names(body: GraphBody) -> set[str | None]:
        found: set[str | None] = set()
        for node in body.nodes:
            found.add(node.execution.scheduler)
            if node.body is not None:
                found |= names(node.body)
        return found

    wanted = {argument} if argument else {spec.execution.scheduler} | names(spec.body)
    for name in wanted - {None, "in-process", "out-of-process"}:
        raise SchedulerNotAvailableError(
            f"The {name!r} scheduler is not available in this version. Use "
            "in-process or out-of-process."
        )
    if encrypted and "out-of-process" in wanted:
        raise EncryptionError(
            "An encrypted cook graph cannot use the out-of-process scheduler: large "
            "values would go through readable files. Use in-process."
        )
