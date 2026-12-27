"""Node types by id and version."""

from __future__ import annotations

# system imports
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

# third-party imports
from pydantic import BaseModel

# local imports
from dotty.domain.errors import NotFoundError, RegistrationError
from dotty.domain.models import GraphBody, NodeSpec, PortSpec
from dotty.domain.node import (
    ContainerNode,
    Node,
    NodeDefinition,
    PortInfo,
    declared_port,
    model_ports,
)
from dotty.domain.versioning import ConformStep, latest

Ports = tuple[dict[str, PortInfo], dict[str, PortInfo]]


@dataclass(frozen=True)
class CodeLocation:
    """Where a worker process finds the class of a node type."""

    namespace: str
    module: str
    class_name: str
    root: Path | None = None


@dataclass(frozen=True)
class NodeType:
    """A registered node type, in Python or in another language."""

    type_id: str
    definition: NodeDefinition
    inputs_model: type[BaseModel]
    outputs_model: type[BaseModel]
    runtime: str
    cls: type[Node] | None = None
    location: CodeLocation | None = None
    entrypoint: Path | None = None
    source: str = ""
    source_digest: str | None = None
    _ports: dict[str, Ports] = field(default_factory=dict, compare=False)

    @property
    def version(self) -> str:
        """Version of the type."""
        return self.definition.version

    @property
    def is_container(self) -> bool:
        """Whether nodes of this type contain nodes."""
        return self.cls is not None and issubclass(self.cls, ContainerNode)

    @property
    def conform_steps(self) -> list[ConformStep]:
        """Upgrades of stored nodes of this type."""
        return self.cls.conform_steps if self.cls else []

    def ports(self, body: GraphBody | None = None) -> Ports:
        """Return the input and output ports.

        :param body: Body of the node, for a container.
        """
        if self.cls is not None and issubclass(self.cls, ContainerNode):
            return self.cls.ports(body)
        if "ports" not in self._ports:
            self._ports["ports"] = (
                model_ports(self.inputs_model),
                model_ports(self.outputs_model),
            )
        return self._ports["ports"]

    def ports_of(self, node: NodeSpec) -> Ports:
        """Return the ports of a node: those of its type, then its own."""
        inputs, outputs = self.ports(node.body)
        if node.ports is None or not self.definition.declares_ports:
            return inputs, outputs
        own = node.ports
        return (
            {**inputs, **_declared(own.inputs, inputs)},
            {**outputs, **_declared(own.outputs, outputs)},
        )


def _declared(
    specs: dict[str, PortSpec], taken: dict[str, PortInfo]
) -> dict[str, PortInfo]:
    return {
        name: declared_port(spec) for name, spec in specs.items() if name not in taken
    }


class Registry:
    """Every node type that graphs can use."""

    def __init__(self, node_types: Iterable[NodeType] = ()) -> None:
        """Create the registry.

        :param node_types: Types to register.
        """
        self._types: dict[str, dict[str, NodeType]] = {}
        for node_type in node_types:
            self.add(node_type)

    def add(self, node_type: NodeType) -> None:
        """Register a type.

        :raises RegistrationError: If the same version is there already.
        """
        versions = self._types.setdefault(node_type.type_id, {})
        other = versions.get(node_type.version)
        if other is not None:
            raise RegistrationError(
                f"{node_type.type_id} {node_type.version} is declared twice: "
                f"in {other.source} and in {node_type.source}."
            )
        versions[node_type.version] = node_type

    def versions(self, type_id: str) -> list[str]:
        """Return the registered versions of a type, or an empty list."""
        return list(self._types.get(type_id, {}))

    def get(self, type_id: str, version: str = "") -> NodeType:
        """Return a type.

        :param type_id: For example ``builtin:inference``.
        :param version: Exact version; default the latest one.
        :raises NotFoundError: If it is not registered.
        """
        versions = self._types.get(type_id)
        if not versions:
            raise NotFoundError(
                f"Unknown node type {type_id!r}. Check its spelling, and that "
                "its library is in DOTTY_LIBRARY_PATH."
            )
        version = version or latest(versions)
        if version not in versions:
            raise NotFoundError(
                f"{type_id} has no version {version}. Registered: "
                f"{', '.join(sorted(versions))}."
            )
        return versions[version]

    def steps(self, type_id: str) -> list[ConformStep]:
        """Return the conform steps shipped by every version of a type."""
        return [
            step
            for node_type in self._types.get(type_id, {}).values()
            for step in node_type.conform_steps
        ]

    def all(self) -> list[NodeType]:
        """Return every type, sorted by id then version."""
        return [
            self._types[type_id][version]
            for type_id in sorted(self._types)
            for version in sorted(self._types[type_id])
        ]
