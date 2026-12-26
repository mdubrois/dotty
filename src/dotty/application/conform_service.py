"""Upgrades stored graphs while loading them."""

from __future__ import annotations

# system imports
import copy
from typing import Any, Literal, TypeAlias

# third-party imports
from pydantic import ValidationError

# local imports
from dotty.application.registry import Registry
from dotty.domain.errors import ConformError, GraphValidationError
from dotty.domain.identity import join_path
from dotty.domain.models import SCHEMA_VERSION, GraphSpec, strip_generated
from dotty.domain.versioning import (
    ConformChange,
    ConformNode,
    ConformStep,
    find_chain,
    graph_steps,
    is_version,
    latest,
    parse_version,
    schema_conform_step,
    schema_steps,
)

ConformMode: TypeAlias = Literal["exact", "latest"]


@schema_conform_step(from_version="1.0.0", to_version="1.1.0")
def allow_labels(data: dict[str, Any]) -> dict[str, Any]:
    """Accept the optional ``label`` of ports. Old files have none."""
    return data


@schema_conform_step(from_version="1.1.0", to_version="1.2.0")
def allow_appearance(data: dict[str, Any]) -> dict[str, Any]:
    """Accept colors, groups and declared ports. Old files have none."""
    return data


class _Loader:
    """Upgrades one file, collecting changes and problems."""

    def __init__(self, registry: Registry, mode: ConformMode) -> None:
        self.registry = registry
        self.mode = mode
        self.changes: list[ConformChange] = []
        self.errors: list[str] = []

    def changed(self, path: str, subject: str, start: str, end: str) -> None:
        self.changes.append(
            ConformChange(
                node_path=path, subject=subject, from_version=start, to_version=end
            )
        )

    def schema(self, data: dict[str, Any]) -> dict[str, Any]:
        stored = data.get("schema_version", SCHEMA_VERSION)
        if stored == SCHEMA_VERSION:
            return data
        chain = find_chain(schema_steps(), stored, {SCHEMA_VERSION})
        if chain is None:
            raise ConformError(
                f"This file has schema_version {stored!r}, and this version "
                f"of Dotty reads {SCHEMA_VERSION}. Upgrade Dotty."
            )
        for step in chain:
            data = step.apply(data)
        data["schema_version"] = SCHEMA_VERSION
        self.changed("", "schema", stored, SCHEMA_VERSION)
        return data

    def graph(self, data: dict[str, Any]) -> dict[str, Any]:
        steps = graph_steps(data.get("name"))
        start = data.get("version")
        while True:
            step = next(
                (s for s in steps if s.from_version == data.get("version")), None
            )
            if step is None:
                break
            data = step.apply(data)
            data["version"] = step.to_version
        if data.get("version") != start:
            self.changed("", "graph", str(start), data["version"])
        return data

    def nodes(self, body: dict[str, Any], path: str) -> None:
        nodes, edges = body.get("nodes"), body.get("edges", [])
        if not isinstance(nodes, list) or not isinstance(edges, list):
            return
        edges = [edge for edge in edges if isinstance(edge, dict)]
        for index, node in enumerate(nodes):
            if not isinstance(node, dict) or not isinstance(node.get("name"), str):
                continue
            node_path = join_path(path, node["name"])
            if isinstance(node.get("body"), dict):
                self.nodes(node["body"], node_path)
            nodes[index] = self.node(node, edges, node_path)

    def node(
        self, node: dict[str, Any], edges: list[dict[str, Any]], path: str
    ) -> dict[str, Any]:
        type_id, stored = node.get("type"), node.get("type_version", "")
        versions = self.registry.versions(str(type_id))
        if not versions:
            return node
        newest = latest(versions)
        if not stored:
            node["type_version"] = newest
            return node
        if not isinstance(stored, str) or not is_version(stored):
            self.errors.append(f"{path}: type_version {stored!r} is not strict semver")
            return node
        goals = {newest} if self.mode == "latest" else set(versions)
        chain = find_chain(self.registry.steps(str(type_id)), stored, goals)
        if chain is None:
            newer = parse_version(stored) > parse_version(newest)
            reason = (
                "is newer than the installed type; update its library"
                if newer
                else "cannot be upgraded; its library lacks a conform step"
            )
            raise ConformError(
                f"{path}: {type_id} {stored} {reason}. Installed: {newest}."
            )
        return self._apply(node, edges, path, chain)

    def _apply(
        self,
        node: dict[str, Any],
        edges: list[dict[str, Any]],
        path: str,
        chain: list[ConformStep],
    ) -> dict[str, Any]:
        start = node["type_version"]
        for step in chain:
            result = step.apply(ConformNode(node, edges))
            node = result.data
            node["type_version"] = step.to_version
        if chain:
            self.changed(path, node["type"], start, node["type_version"])
        return node


def parse_spec(
    data: dict[str, Any], registry: Registry, conform: ConformMode = "exact"
) -> tuple[GraphSpec, list[str], list[ConformChange]]:
    """Turn the JSON object of a file into a graph that may be incomplete.

    Nodes generated by an earlier run are left out: the cache restores them.

    :param data: The JSON object. It is not modified.
    :param registry: Known node types.
    :param conform: ``latest`` to upgrade every node to the latest version.
    :returns: The graph, what could not be conformed, and what was upgraded.
    :raises GraphValidationError: If it is malformed.
    :raises ConformError: If something cannot be upgraded.
    """
    loader = _Loader(registry, conform)
    data = loader.graph(loader.schema(copy.deepcopy(data)))
    _drop_generated(data)
    loader.nodes(data, "")
    try:
        spec = GraphSpec.model_validate(data)
    except ValidationError as error:
        problems = [
            f"{_locate(data, item['loc'])}: {item['msg']}"
            for item in error.errors(include_input=False, include_url=False)
        ]
        raise GraphValidationError(loader.errors + problems) from error
    except RecursionError as error:
        raise GraphValidationError(["graph: nested too deeply"]) from error
    return spec.with_body(strip_generated(spec.body)), loader.errors, loader.changes


def _drop_generated(body: dict[str, Any]) -> None:
    """Remove generated nodes before conforming, at any depth."""
    for key in ("nodes", "edges"):
        items = body.get(key)
        if isinstance(items, list):
            body[key] = [
                item
                for item in items
                if not (isinstance(item, dict) and item.get("generated_by"))
            ]
    for node in body.get("nodes") or []:
        if isinstance(node, dict) and isinstance(node.get("body"), dict):
            _drop_generated(node["body"])


def _locate(data: dict[str, Any], location: tuple[int | str, ...]) -> str:
    """Turn a Pydantic location into a node path and a field."""
    path: list[str] = []
    rest: list[str] = []
    current: object = data
    for index, part in enumerate(location):
        try:
            current = current[part]  # type: ignore[index]
        except (KeyError, IndexError, TypeError):
            current = None
        if (
            isinstance(part, int)
            and index
            and location[index - 1] == "nodes"
            and isinstance(current, dict)
        ):
            path.append(str(current.get("name", part)))
            rest = []
        elif part not in ("nodes", "body"):
            rest.append(str(part))
    return ": ".join(filter(None, ["/".join(path) or "graph", ".".join(rest)]))
