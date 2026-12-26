"""Finds the result of leaf nodes: in the cache, or by cooking them."""

from __future__ import annotations

# system imports
import asyncio
from collections.abc import Mapping
from dataclasses import replace

# local imports
from dotty.application.bindings import (
    BASE_ENV,
    Binding,
    bind_inputs,
    effective_env,
    side_effects_of,
)
from dotty.application.failures import error_text, traceback_text
from dotty.application.leaf_cook import LeafCook, LeafResult, LeafTask, RunTools
from dotty.application.scope import Loader, Settled
from dotty.application.stopwatch import Stopwatch
from dotty.application.value_codec import decode
from dotty.domain.cook_key import cook_key, digest
from dotty.domain.errors import DottyError, UncertainOutcomeError
from dotty.domain.events import CookRecord, NodeLog, NodeQueued, NodeStarted
from dotty.domain.messages import Json
from dotty.domain.models import GraphPatch, NodePortsSpec
from dotty.domain.node import InputSource, Insertion


def _port_types(ports: NodePortsSpec | None) -> Json:
    """Return what of the declared ports of a node can change its result."""
    if ports is None:
        return None
    return {
        side: {name: port.type for name, port in declared.items()}
        for side, declared in (("inputs", ports.inputs), ("outputs", ports.outputs))
    }


class NodeCooker:
    """Cooks the leaf nodes of one run."""

    def __init__(self, tools: RunTools) -> None:
        """Create the cooker.

        :param tools: What it needs during the run.
        """
        self._tools = tools
        self._store = tools.data.artifacts
        self._values = tools.data.values

    def _key(self, task: LeafTask, bindings: Mapping[str, Binding]) -> str:
        execution = task.execution
        env = effective_env(execution, self._tools.adapters.environment)
        definition = task.node_type.definition
        return cook_key(
            node_uid=task.uid,
            type_id=task.node_type.type_id,
            type_version=task.node_type.version,
            inputs={name: item.key for name, item in bindings.items()},
            execution={
                "env": {
                    name: digest(value)
                    for name, value in env.items()
                    if name not in BASE_ENV or name in execution.env
                },
                "interpreters": execution.interpreters,
                "working_dir": execution.working_dir,
                "timeout_seconds": execution.timeout_seconds,
            },
            hooks={
                "pre_cook": [*definition.default_pre_cook, *task.node.hooks.pre_cook],
                "post_cook": [
                    *definition.default_post_cook,
                    *task.node.hooks.post_cook,
                ],
            },
            source_digest=task.node_type.source_digest,
            ports=_port_types(task.node.ports),
        )

    def _bind(self, task: LeafTask) -> dict[str, Binding]:
        return bind_inputs(
            task.scope,
            task.node,
            task.node_type.ports_of(task.node)[0],
            task.edges,
            task.execution,
            self._tools.adapters.environment,
        )

    async def peek(self, task: LeafTask) -> LeafResult:
        """Tell what is known of a node, without cooking it."""
        before = self._tools.cooked_before(task.uid)
        unknown = LeafResult("dirty" if before else "idle")
        if any(
            item.state == "unknown" for items in task.edges.values() for item in items
        ):
            return unknown
        try:
            key = self._key(task, self._bind(task))
        except DottyError:
            return unknown
        if task.may_insert:
            stored = await asyncio.to_thread(self._store.read_insertion, key)
            if stored is not None:
                insertion = Insertion.model_validate(stored)
                return replace(unknown, insertion=insertion)
        cached = await asyncio.to_thread(self._store.find_cached, key)
        return self._from_record(task, cached) if cached else unknown

    async def cook(self, task: LeafTask) -> LeafResult:
        """Return the result of a node, from the cache or by cooking it."""
        try:
            bindings = self._bind(task)
            key = self._key(task, bindings)
            effects = await side_effects_of(task.node_type, bindings)
        except Exception as error:
            return self._failure(task, error_text(error), traceback_text(error))
        definition = task.node_type.definition
        never = (task.node.cache_policy or definition.cache_policy) == "never"
        started = effects != "read_only" and await asyncio.to_thread(
            self._store.has_started, key
        )
        if started and effects == "unsafe" and not task.recook:
            error = UncertainOutcomeError(
                "An earlier cook began this unsafe action and its result is "
                "unknown: it may have happened. Check, then use "
                f"recook=[{task.path!r}] (--recook {task.path}) to repeat it."
            )
            return self._failure(task, str(error))
        cached = (
            None
            if started or task.recook
            else await asyncio.to_thread(self._store.find_cached, key)
        )
        if cached is not None:
            if not task.forced and not (never and effects != "unsafe"):
                return self._from_record(task, cached)
            if effects == "unsafe":
                self._warn(
                    task,
                    "This unsafe node is not repeated. To do it, name it in "
                    f"recook: {task.path}.",
                )
                return self._from_record(task, cached)
        if task.may_insert and not (task.recook or task.forced):
            stored = await asyncio.to_thread(self._store.read_insertion, key)
            if stored is not None:
                return LeafResult("idle", insertion=Insertion.model_validate(stored))
        return await self._wait_and_run(task, bindings, key)

    def _warn(self, task: LeafTask, message: str) -> None:
        self._tools.events.emit(
            NodeLog, task.uid, task.path, level="warning", message=message
        )

    def _failure(
        self, task: LeafTask, error: str, traceback: str | None = None
    ) -> LeafResult:
        text = f"{task.path}: {error}"
        self._tools.log_failure(task.path, text)
        return LeafResult("failed", error=text, traceback=traceback)

    async def _wait_and_run(
        self, task: LeafTask, bindings: Mapping[str, Binding], key: str
    ) -> LeafResult:
        tools = self._tools
        watch = Stopwatch(tools.adapters.clock)
        tools.events.emit(NodeQueued, task.uid, task.path)
        tools.set_state(task.path, task.uid, "queued")
        async with tools.slots:
            watch.start()
            tools.events.emit(NodeStarted, task.uid, task.path)
            tools.set_state(task.path, task.uid, "cooking")
            return await LeafCook(tools, task, bindings, key, watch).run()

    def _from_record(self, task: LeafTask, record: CookRecord) -> LeafResult:
        source = InputSource(task.path, task.category)
        outputs = {}

        def loader(kind: str, stored: Json) -> Loader:
            async def load() -> Json:
                return await asyncio.to_thread(decode, self._values, kind, stored)

            return load

        for name, port in task.node_type.ports_of(task.node)[1].items():
            if name in record.inactive_outputs or name not in record.outputs:
                outputs[name] = Settled("inactive")
                continue
            outputs[name] = Settled(
                "value",
                record.output_digests[name],
                loader(port.type, record.outputs[name]),
                cook_id=record.cook_id,
                port=name,
                source=source,
            )
        return LeafResult(
            "cooked",
            outputs,
            from_cache=True,
            cook_id=record.cook_id,
            usage=record.usage,
            timing=record.timing,
            patch=(GraphPatch.model_validate(record.patch) if record.patch else None),
        )
