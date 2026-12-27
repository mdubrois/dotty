"""Semver rules, and chains of conform steps."""

from __future__ import annotations

# system imports
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from typing import Any

# third-party imports
import semver
from pydantic import BaseModel, ConfigDict

# local imports
from dotty.domain.errors import ConformError
from dotty.domain.messages import Json

JsonStep = Callable[[dict[str, Any]], dict[str, Any]]


def parse_version(text: str) -> semver.Version:
    """Parse a strict semantic version.

    :raises ValueError: If the text is not one.
    """
    return semver.Version.parse(text)


def is_version(text: str) -> bool:
    """Tell whether a text is a strict semantic version."""
    return semver.Version.is_valid(text)


def latest(versions: Iterable[str]) -> str:
    """Return the highest of some versions."""
    return max(versions, key=parse_version)


@dataclass
class ConformNode:
    """A stored node that a conform step can change.

    ``edges`` are the edges of its graph, as dictionaries; renaming a port
    rewrites them.
    """

    data: dict[str, Any]
    edges: list[dict[str, Any]] = field(default_factory=list)

    @property
    def name(self) -> str:
        """Name of the node."""
        return self.data["name"]

    @property
    def inputs(self) -> dict[str, Any]:
        """Input literals, which can be changed in place."""
        return self.data.setdefault("inputs", {})

    def rename_input(self, old: str, new: str) -> None:
        """Rename an input port, with its literal and its edges."""
        self.data["inputs"] = {
            (new if key == old else key): value for key, value in self.inputs.items()
        }
        self._rename("target", "inputs", old, new)

    def rename_output(self, old: str, new: str) -> None:
        """Rename an output port, with its edges."""
        self._rename("source", "outputs", old, new)

    def _rename(self, side: str, kind: str, old: str, new: str) -> None:
        for edge in self.edges:
            if edge.get(side) == f"{self.name}.{kind}.{old}":
                edge[side] = f"{self.name}.{kind}.{new}"


@dataclass(frozen=True)
class ConformStep:
    """One upgrade, from a version to a later one."""

    from_version: str
    to_version: str
    apply: Callable[[Any], Any]


class ConformChange(BaseModel):
    """One description that was upgraded while loading."""

    model_config = ConfigDict(frozen=True)

    node_path: str
    subject: str
    from_version: str
    to_version: str


class ConformReport(BaseModel):
    """Everything that was upgraded while loading a file."""

    model_config = ConfigDict(frozen=True)

    changes: tuple[ConformChange, ...] = ()


def make_step(
    from_version: str, to_version: str, apply: Callable[[Any], Any]
) -> ConformStep:
    """Create a step, checking that it goes forward.

    :raises ConformError: If a version is malformed or not later.
    """
    if not (is_version(from_version) and is_version(to_version)):
        raise ConformError(
            f"Conform step {from_version} -> {to_version}: versions must be "
            "strict semver."
        )
    if parse_version(to_version) <= parse_version(from_version):
        raise ConformError(
            f"Conform step {from_version} -> {to_version} must go to a later version."
        )
    return ConformStep(from_version, to_version, apply)


def find_chain(
    steps: Iterable[ConformStep], start: str, goals: Collection[str]
) -> list[ConformStep] | None:
    """Find the steps from a version to the first one that is a goal.

    :param steps: Known steps.
    :param start: Version of the stored description.
    :param goals: Versions at which to stop.
    :returns: The steps, or None if there is a gap.
    """
    by_start: dict[str, ConformStep] = {}
    for step in steps:
        other = by_start.get(step.from_version)
        if other is None or parse_version(step.to_version) > parse_version(
            other.to_version
        ):
            by_start[step.from_version] = step
    chain: list[ConformStep] = []
    current = start
    while current not in goals:
        if current not in by_start:
            return None
        chain.append(by_start[current])
        current = by_start[current].to_version
    return chain


_schema_steps: list[ConformStep] = []
_graph_steps: dict[str, list[ConformStep]] = {}


def schema_conform_step(
    from_version: str, to_version: str
) -> Callable[[JsonStep], JsonStep]:
    """Register an upgrade of the file format.

    :returns: A decorator for a function that takes and returns the JSON
        object of the file.
    """

    def register(function: JsonStep) -> JsonStep:
        _schema_steps.append(make_step(from_version, to_version, function))
        return function

    return register


def graph_conform_step(
    graph_name: str, from_version: str, to_version: str
) -> Callable[[JsonStep], JsonStep]:
    """Register an upgrade of one particular graph, by its author.

    :returns: A decorator for a function that takes and returns the JSON
        object of the file.
    """

    def register(function: JsonStep) -> JsonStep:
        step = make_step(from_version, to_version, function)
        _graph_steps.setdefault(graph_name, []).append(step)
        return function

    return register


def schema_steps() -> list[ConformStep]:
    """Return the registered upgrades of the file format."""
    return list(_schema_steps)


def graph_steps(graph_name: Json) -> list[ConformStep]:
    """Return the registered upgrades of a graph."""
    return list(_graph_steps.get(graph_name, []))
