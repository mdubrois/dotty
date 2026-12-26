"""Decides what cooks next in one run."""

from __future__ import annotations

# system imports
import asyncio
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal, TypeAlias

# third-party imports
from pydantic import ValidationError

# local imports
from dotty.application.bindings import bind_inputs
from dotty.application.cook_node import NodeCooker
from dotty.application.expansion import apply_insertion, apply_patch
from dotty.application.failures import traceback_text
from dotty.application.leaf_cook import LeafResult, LeafTask, RunTools
from dotty.application.registry import NodeType
from dotty.application.scope import Scope, Settled, settled_value
from dotty.application.stopwatch import Stopwatch
from dotty.application.validation import describe_error, input_adapter
from dotty.domain.cook_key import digest
from dotty.domain.errors import DottyError, NodeCookError
from dotty.domain.events import (
    NodeFinished,
    NodesAdded,
    NodeStarted,
    NodeState,
    NodeStatus,
    SkipReason,
)
from dotty.domain.identity import child_uid, is_inside, join_path
from dotty.domain.messages import Json
from dotty.domain.models import GraphBody, GraphPatch, NodeSpec, dump_patch
from dotty.domain.node import (
    DynamicComposite,
    InputSource,
    IterativeComposite,
    PortInfo,
)
from dotty.domain.topology import topological_order
from dotty.domain.usage import TokenUsage, sum_usage

_logger = logging.getLogger(__name__)
State: TypeAlias = Literal["value", "inactive", "failed", "unknown"]
_FINAL = frozenset({"cooked", "failed", "skipped", "cancelled"})


@dataclass(frozen=True)
class RunOptions:
    """What one run was asked to do."""

    recook: frozenset[str] = frozenset()
    recook_downstream: bool = False
    fail_fast: bool = False
    dry: bool = False


def _checked(
    ports: Mapping[str, PortInfo], node_type: NodeType, name: str, value: Json
) -> Json:
    """Return the value of an input of a container, with the type of its port.

    :raises NodeCookError: If it has another type.
    """
    port = ports[name]
    if value is None and not port.required and port.default is None:
        return None
    adapter = input_adapter(port, node_type, name)
    try:
        return adapter.dump_python(adapter.validate_python(value), mode="json")
    except ValidationError as error:
        problem = describe_error(error)
        raise NodeCookError(f"Invalid value: input {name!r}: {problem}") from error


class RunAborted(DottyError):  # noqa: N818
    """A node failed and the run must stop at once."""


class Orchestrator:
    """Cooks the nodes of a graph as soon as their inputs are settled."""

    def __init__(
        self,
        tools: RunTools,
        options: RunOptions,
        statuses: dict[str, NodeStatus],
        on_body_changed: Callable[[str, GraphBody], None],
    ) -> None:
        """Create the orchestrator of one run.

        :param tools: What cooking needs.
        :param options: What the run was asked to do.
        :param statuses: Filled with the status of every node, by path.
        :param on_body_changed: Called with the path and new body of a graph
            in which nodes were generated.
        """
        self._tools = tools
        self._options = options
        self._cooker = NodeCooker(tools)
        self._on_body_changed = on_body_changed
        self.statuses = statuses
        self.touched: set[str] = set()

    # Statuses

    def set_state(self, path: str, uid: str, state: NodeState) -> None:
        """Change the status of a node that is not finished."""
        previous = self.statuses.get(path)
        self.touched.add(path)
        self.statuses[path] = NodeStatus(
            node_uid=uid,
            node_path=path,
            status=state,
            type=previous.type if previous else "",
            category=previous.category if previous else "generic",
            container=previous.container if previous else False,
        )

    def _finish(self, status: NodeStatus) -> None:
        self.touched.add(status.node_path)
        self.statuses[status.node_path] = status
        if self._options.dry:
            return
        self._tools.events.emit(
            NodeFinished,
            status.node_uid,
            status.node_path,
            status=status.status,
            from_cache=status.from_cache,
            reason=status.reason,
            cook_id=status.cook_id,
            error=status.error,
            traceback=status.traceback,
            timing=status.timing,
            usage=status.usage,
        )
        if status.status == "failed" and self._options.fail_fast:
            raise RunAborted(status.error or status.node_path)

    def cancel_unfinished(self) -> None:
        """Mark every node that was waiting or cooking as cancelled."""
        for path in sorted(self.touched):
            status = self.statuses[path]
            if status.status not in _FINAL:
                self.statuses[path] = status.model_copy(update={"status": "cancelled"})
                self._tools.events.emit(
                    NodeFinished, status.node_uid, path, status="cancelled"
                )

    def _children(self, path: str) -> Iterable[NodeStatus]:
        return [
            status
            for child, status in self.statuses.items()
            if is_inside(child, path) and child in self.touched
        ]

    def usage_of(self, path: str) -> TokenUsage | None:
        """Return the sum of what the leaves of a container consumed."""
        found = [
            status.usage
            for status in self._children(path)
            if status.usage is not None and not status.container
        ]
        return sum_usage(found) if found else None

    # Scopes

    async def cook_scope(self, scope: Scope) -> State:
        """Cook the nodes of a graph body.

        :param scope: The body and its inputs.
        :returns: ``failed`` if a node failed, ``unknown`` if one is not
            cooked (dry run only), else ``value``.
        """
        for node in scope.body.nodes:
            scope.add_slots(node.name, self._output_names(node))
        if scope.body.sequential:
            for name in topological_order(scope.body):
                await self._drive(scope, name)
        else:
            async with asyncio.TaskGroup() as group:
                scope.group = group
                for node in scope.body.nodes:
                    group.create_task(self._drive(scope, node.name))
        states = {
            self.statuses[path].status
            for node in scope.body.nodes
            if (path := scope.path_of(node.name)) in self.touched
        }
        if "failed" in states:
            return "failed"
        return "unknown" if states & {"idle", "dirty"} else "value"

    def _type(self, node: NodeSpec) -> NodeType:
        return self._tools.registry.get(node.type, node.type_version)

    def _output_names(self, node: NodeSpec) -> list[str]:
        return list(self._type(node).ports_of(node)[1])

    async def _drive(self, scope: Scope, name: str) -> None:
        """Wait for the inputs of a node, then cook it."""
        node = scope.node(name)
        if not scope.selects(node):
            return
        node_type = self._type(node)
        inserted = False
        while True:
            ports = node_type.ports_of(node)[0]
            edges, blocked = await self._read_inputs(scope, node, ports)
            if blocked is not None:
                self._skip(scope, node, node_type, blocked)
                return
            if node_type.is_container:
                await self._cook_container(scope, node, node_type, edges)
                return
            result = await self._cook_leaf(
                scope, node, node_type, edges, may_insert=not inserted
            )
            if result.insertion is None:
                forced = self._forced(scope, scope.path_of(name), edges)
                self._finish_leaf(scope, node, node_type, result, forced=forced)
                return
            inserted = True
            try:
                body, patch = apply_insertion(
                    scope.body, name, result.insertion, self._tools.registry
                )
            except DottyError as error:
                failed = LeafResult(
                    "failed",
                    error=f"{scope.path_of(name)}: {error}",
                    traceback=traceback_text(error),
                )
                self._finish_leaf(scope, node, node_type, failed, forced=False)
                return
            self._add_nodes(scope, name, body, patch)

    async def _read_inputs(
        self, scope: Scope, node: NodeSpec, ports: Mapping[str, PortInfo]
    ) -> tuple[dict[str, list[Settled]], State | None]:
        """Wait for every edge entering a node.

        :returns: The settled values, and why the node must be skipped.
        """
        found: dict[str, list[Settled]] = {}
        states: set[str] = set()
        for name, port in ports.items():
            edges = scope.edges_to(node.name, name)
            if not edges:
                continue
            found[name] = [await scope.read(edge.source) for edge in edges]
            own = {item.state for item in found[name]}
            if port.multiple and own != {"inactive"}:
                own.discard("inactive")
            states |= own
        if "failed" in states:
            return found, "failed"
        if "inactive" in states:
            return found, "inactive"
        return found, None

    def _skip(
        self, scope: Scope, node: NodeSpec, node_type: NodeType, state: State
    ) -> None:
        reason: SkipReason = (
            "upstream_failed" if state == "failed" else "inactive_branch"
        )
        for port in node_type.ports_of(node)[1]:
            scope.settle(node.name, port, Settled(state))
        self._finish(self._status(scope, node, node_type, "skipped", reason=reason))

    def _status(
        self,
        scope: Scope,
        node: NodeSpec,
        node_type: NodeType,
        state: NodeState,
        **more: Json,
    ) -> NodeStatus:
        return NodeStatus(
            node_uid=scope.uid_of(node.name),
            node_path=scope.path_of(node.name),
            status=state,
            type=node.type,
            category=node.category or node_type.definition.category,
            container=node_type.is_container,
            **more,
        )

    def _forced(
        self, scope: Scope, path: str, edges: Mapping[str, list[Settled]]
    ) -> bool:
        """Tell whether a node recooks because of another one."""
        return (
            scope.recooked
            or any(is_inside(path, name) for name in self._options.recook)
            or (
                self._options.recook_downstream
                and any(i.recooked for items in edges.values() for i in items)
            )
        )

    # Leaves

    async def _cook_leaf(
        self,
        scope: Scope,
        node: NodeSpec,
        node_type: NodeType,
        edges: Mapping[str, list[Settled]],
        *,
        may_insert: bool,
    ) -> LeafResult:
        path = scope.path_of(node.name)
        self.statuses[path] = self._status(scope, node, node_type, "idle")
        task = LeafTask(
            scope=scope,
            node=node,
            node_type=node_type,
            execution=node.execution.merged_into(scope.execution),
            edges=edges,
            recook=path in self._options.recook,
            forced=self._forced(scope, path, edges),
            may_insert=may_insert,
        )
        if self._options.dry:
            return await self._cooker.peek(task)
        return await self._cooker.cook(task)

    def _finish_leaf(
        self,
        scope: Scope,
        node: NodeSpec,
        node_type: NodeType,
        result: LeafResult,
        *,
        forced: bool,
    ) -> None:
        if result.patch is not None and result.status == "cooked":
            try:
                body, patch = apply_patch(
                    scope.body, node.name, result.patch, self._tools.registry
                )
                self._add_nodes(scope, node.name, body, patch)
            except DottyError as error:
                text = f"{scope.path_of(node.name)}: {error}"
                result = replace(
                    result,
                    status="failed",
                    error=text,
                    traceback=traceback_text(error),
                    patch=None,
                )
        state: State = "failed" if result.status == "failed" else "unknown"
        recooked = not result.from_cache and (
            forced or scope.path_of(node.name) in self._options.recook
        )
        forwards = result.patch.forwards if result.patch else {}
        for port in node_type.ports_of(node)[1]:
            if port in forwards:
                scope.forward(node.name, port, forwards[port])
            elif result.status == "cooked":
                settled = result.outputs[port]
                scope.settle(node.name, port, replace(settled, recooked=recooked))
            else:
                scope.settle(node.name, port, Settled(state))
        self._finish(
            self._status(
                scope,
                node,
                node_type,
                result.status,
                from_cache=result.from_cache,
                cook_id=result.cook_id,
                error=result.error,
                traceback=result.traceback,
                usage=result.usage,
                timing=result.timing,
            )
        )

    def _add_nodes(
        self, scope: Scope, owner: str, body: GraphBody, patch: GraphPatch
    ) -> None:
        """Put generated nodes in a scope and start them."""
        scope.body = body
        for node in patch.nodes:
            scope.add_slots(node.name, self._output_names(node))
        if not self._options.dry:
            if scope.static:
                self._on_body_changed(scope.path, body)
            data = dump_patch(patch)
            self._tools.events.emit(
                NodesAdded,
                scope.uid_of(owner),
                scope.path_of(owner),
                nodes=data["nodes"],
                edges=data["edges"],
                forwards=data["forwards"],
                generated_by=scope.path_of(owner),
            )
        if scope.group is None:
            raise NodeCookError(
                f"{scope.path_of(owner)}: nodes cannot be added to a loop."
            )
        for node in patch.nodes:
            scope.group.create_task(self._drive(scope, node.name))

    # Containers

    async def _cook_container(
        self,
        scope: Scope,
        node: NodeSpec,
        node_type: NodeType,
        edges: Mapping[str, list[Settled]],
    ) -> None:
        path, uid = scope.path_of(node.name), scope.uid_of(node.name)
        watch = Stopwatch(self._tools.adapters.clock)
        self.statuses[path] = self._status(scope, node, node_type, "cooking")
        self.touched.add(path)
        if not self._options.dry:
            self._tools.events.emit(NodeStarted, uid, path)
        outputs: dict[str, Settled] = {}
        error: str | None = None
        trace: str | None = None
        try:
            state, outputs = await self._cook_body(scope, node, node_type, edges)
            if state == "failed":
                error = self._failure_in(path)
        except (DottyError, ValueError) as problem:
            if isinstance(problem, RunAborted):
                raise
            state, error = "failed", f"{path}: {problem}"
            trace = traceback_text(problem)
            if self._options.dry:
                state = "unknown"
            else:
                self._tools.log_failure(path, error)
        for port in node_type.ports_of(node)[1]:
            scope.settle(
                node.name,
                port,
                (
                    outputs[port]
                    if state == "value" and port in outputs
                    else Settled("unknown" if state == "value" else state)
                ),
            )
        if state == "unknown":
            known = any(
                self._tools.cooked_before(child.node_uid)
                for child in self._children(path)
            )
            self._finish(
                self._status(scope, node, node_type, "dirty" if known else "idle")
            )
            return
        leaves = [child for child in self._children(path) if not child.container]
        children_ms = sum(c.timing.cook_ms for c in leaves if c.timing is not None)
        self._finish(
            self._status(
                scope,
                node,
                node_type,
                "failed" if state == "failed" else "cooked",
                from_cache=bool(leaves)
                and all(c.from_cache or c.status == "skipped" for c in leaves),
                error=error,
                traceback=trace,
                usage=self.usage_of(path),
                timing=watch.timing(round(children_ms, 3)),
            )
        )

    def _failure_in(self, path: str) -> str:
        """Return the error of a container, which names its failed nodes."""
        failed = [
            child.node_path
            for child in self._children(path)
            if child.status == "failed" and not child.container
        ]
        return f"{path}: failed in {', '.join(failed) or 'its body'}"

    async def _cook_body(
        self,
        scope: Scope,
        node: NodeSpec,
        node_type: NodeType,
        edges: Mapping[str, list[Settled]],
    ) -> tuple[State, dict[str, Settled]]:
        path = scope.path_of(node.name)
        execution = node.execution.merged_into(scope.execution)
        ports = node_type.ports_of(node)[0]
        recooked = self._forced(scope, path, edges) or (path in self._options.recook)
        inputs = await self._settle_inputs(
            scope, node, node_type, edges, recooked=recooked
        )
        category = node.category or node_type.definition.category
        body = node.body or GraphBody()
        inner = Scope(
            path=path,
            uid=scope.uid_of(node.name),
            body=body,
            inputs=inputs,
            execution=execution,
            context_options={**body.context_options, **scope.context_options},
            authored=scope.is_authored(node) or scope.has_authored(body),
            static=scope.static,
            recooked=recooked,
            selection=(
                scope.selection.inner.get(node.name) if scope.selection else None
            ),
            owner=InputSource(path, category),
        )
        cls = node_type.cls
        if cls is None or not issubclass(cls, DynamicComposite | IterativeComposite):
            return await self._cook_inner(inner)
        inner.authored_body = body if inner.authored else None
        inner.authored, inner.static = False, False
        composite = cls(node.body)
        if any(item.state == "unknown" for item in inputs.values()):
            return "unknown", {}
        values = {
            name: _checked(ports, node_type, name, await item.load())
            for name, item in inputs.items()
            if item.load is not None and item.secret is None
        }
        if isinstance(composite, IterativeComposite):
            return await self._iterate(inner, composite, values)
        inner.body = composite.expand(values)
        return await self._cook_inner(inner)

    async def _settle_inputs(
        self,
        scope: Scope,
        node: NodeSpec,
        node_type: NodeType,
        edges: Mapping[str, list[Settled]],
        *,
        recooked: bool,
    ) -> dict[str, Settled]:
        """Return the value of each input of a container."""
        ports = node_type.ports_of(node)[0]
        bindings = bind_inputs(
            scope,
            node,
            ports,
            edges,
            node.execution.merged_into(scope.execution),
            self._tools.adapters.environment,
        )
        inputs: dict[str, Settled] = {}
        for name, binding in bindings.items():
            if name in edges and not ports[name].multiple:
                item = edges[name][0]
                inputs[name] = replace(item, recooked=item.recooked or recooked)
            elif binding.secret:
                dynamic_variable = binding.key.get("secret")
                inputs[name] = Settled(
                    "value",
                    digest({"secret": dynamic_variable}),
                    binding.load,
                    secret=dynamic_variable,
                    recooked=recooked,
                )
            elif any(i.state == "unknown" for i in edges.get(name, ())):
                inputs[name] = Settled("unknown")
            else:
                value = _checked(ports, node_type, name, await binding.load())
                inputs[name] = settled_value(
                    value,
                    digest(value),
                    source=binding.source or scope.owner,
                    recooked=recooked,
                )
        return inputs

    async def _cook_inner(self, scope: Scope) -> tuple[State, dict[str, Settled]]:
        """Cook a body and gather its outputs."""
        state = await self.cook_scope(scope)
        return state, await self.gather_outputs(scope)

    async def gather_outputs(self, scope: Scope) -> dict[str, Settled]:
        """Return the outputs of a body that are settled."""
        outputs = {}
        for name, port in scope.body.outputs.items():
            sources = [
                edge.source
                for edge in scope.body.edges
                if edge.target == f"graph.outputs.{name}" and not edge.replaced_by
            ]
            items = []
            for source in sources:
                owner, _, source_port = source.split(".")
                if owner == "graph":
                    absent = Settled("inactive")
                    items.append(scope.inputs.get(source_port, absent))
                elif scope.slots[owner, source_port].done():
                    items.append(scope.slots[owner, source_port].result())
            if len(items) != len(sources):
                continue
            if not port.multiple:
                outputs[name] = items[0]
                continue
            items = [item for item in items if item.state != "inactive"]
            if any(item.state != "value" for item in items):
                continue
            values = [await item.load() for item in items if item.load]
            outputs[name] = settled_value(
                values,
                digest(values),
                source=scope.owner,
                recooked=any(item.recooked for item in items),
            )
        return outputs

    async def _iterate(
        self, scope: Scope, composite: IterativeComposite, values: dict[str, Any]
    ) -> tuple[State, dict[str, Settled]]:
        """Cook numbered iterations until the container says to stop."""
        previous: dict[str, Any] | None = None
        inputs = dict(scope.inputs)
        index = 0
        while True:
            body = composite.next_iteration(values, index, previous)
            if body is None:
                break
            path = join_path(scope.path, str(index))
            inner = replace(
                scope,
                path=path,
                uid=child_uid(scope.uid, str(index)),
                body=body,
                inputs=inputs,
                slots={},
                group=None,
                selection=None,
            )
            state, outputs = await self._cook_iteration(inner)
            if state != "value":
                return state, {}
            previous = {
                name: await item.load()
                for name, item in outputs.items()
                if item.load is not None
            }
            inputs = {**inputs, **outputs}
            index += 1
        usage = self.usage_of(scope.path) or sum_usage([])
        final = composite.finish(previous or {}, index, usage)
        return "value", {
            name: settled_value(value, digest(value), port=name, source=scope.owner)
            for name, value in final.items()
        }

    async def _cook_iteration(self, scope: Scope) -> tuple[State, dict[str, Settled]]:
        watch = Stopwatch(self._tools.adapters.clock)
        status = NodeStatus(
            node_uid=scope.uid,
            node_path=scope.path,
            status="cooking",
            type="builtin:graph",
            category="control",
            container=True,
        )
        self.statuses[scope.path] = status
        self.touched.add(scope.path)
        if not self._options.dry:
            self._tools.events.emit(NodeStarted, scope.uid, scope.path)
        state, outputs = await self._cook_inner(scope)
        names: dict[State, NodeState] = {
            "value": "cooked",
            "failed": "failed",
            "unknown": "idle",
            "inactive": "skipped",
        }
        self._finish(
            status.model_copy(
                update={
                    "status": names[state],
                    "usage": self.usage_of(scope.path),
                    "timing": watch.timing(),
                }
            )
        )
        return state, outputs
