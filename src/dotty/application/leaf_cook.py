"""One cook of one leaf node: hooks, code, checks and record."""

from __future__ import annotations

# system imports
import asyncio
import contextlib
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal

# third-party imports
from pydantic import BaseModel

# local imports
from dotty.application.bindings import Binding, effective_env, side_effects_of
from dotty.application.cook_session import CookSession, redact
from dotty.application.event_log import EventLog
from dotty.application.expansion import apply_patch
from dotty.application.failures import error_text, traceback_text
from dotty.application.hooks import call_hook
from dotty.application.ports.adapters import Adapters
from dotty.application.ports.artifact_store import CookData
from dotty.application.ports.scheduler import CookOutcome, CookRequest, Scheduler
from dotty.application.ports.tool_client import ToolClient
from dotty.application.registry import NodeType, Registry
from dotty.application.scope import Loader, Scope, Settled, settled_value
from dotty.application.stopwatch import Stopwatch
from dotty.application.validation import adapter_of
from dotty.application.value_codec import encode
from dotty.domain.cook_key import digest
from dotty.domain.dynamic_variables import is_secret_name, substitute
from dotty.domain.errors import LeaseLostError, NodeCookError, NotStartedError
from dotty.domain.events import CookRecord, NodeState, Timing
from dotty.domain.identity import new_uid
from dotty.domain.messages import Json
from dotty.domain.models import ExecutionSpec, GraphPatch, NodeSpec, dump_patch
from dotty.domain.node import HookContext, InputSource, Insertion, PortInfo
from dotty.domain.port_types import normalize_vectors
from dotty.domain.services import PrivacyRules
from dotty.domain.usage import TokenUsage, UsageReport, sum_usage

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LeafTask:
    """One leaf node to cook, with its inputs settled."""

    scope: Scope
    node: NodeSpec
    node_type: NodeType
    execution: ExecutionSpec
    edges: Mapping[str, list[Settled]]
    recook: bool = False
    forced: bool = False
    may_insert: bool = True

    @property
    def path(self) -> str:
        """Path of the node."""
        return self.scope.path_of(self.node.name)

    @property
    def uid(self) -> str:
        """Uid of the node."""
        return self.scope.uid_of(self.node.name)

    @property
    def category(self) -> str:
        """Category of the node, or of its type."""
        return self.node.category or self.node_type.definition.category


@dataclass(frozen=True)
class LeafResult:
    """How cooking a leaf node ended.

    With an ``insertion``, the node did not cook: it must be evaluated again
    after the new node.
    """

    status: Literal["cooked", "failed", "idle", "dirty"]
    outputs: dict[str, Settled] = field(default_factory=dict)
    from_cache: bool = False
    cook_id: str | None = None
    error: str | None = None
    traceback: str | None = None
    usage: TokenUsage | None = None
    timing: Timing | None = None
    patch: GraphPatch | None = None
    insertion: Insertion | None = None


@dataclass(frozen=True)
class RunTools:
    """What cooking needs during one run."""

    run_id: str
    registry: Registry
    data: CookData
    adapters: Adapters
    events: EventLog
    scheduler: Callable[[str], Scheduler]
    tools: ToolClient
    slots: asyncio.Semaphore
    usage: Callable[[], UsageReport]
    cooked_before: Callable[[str], bool]
    set_state: Callable[[str, str, NodeState], None]
    encrypted: bool = False
    privacy: PrivacyRules = field(default_factory=PrivacyRules)

    def log_failure(self, path: str, error: str | None) -> None:
        """Log that a node failed, and why unless the cook is encrypted.

        The text of an error can quote the data.
        """
        if self.encrypted:
            error = f"{path}: the cook is encrypted, see the result of the run"
        _logger.warning("Node failed: %s", error)


def _typed(port: PortInfo, value: Json) -> Json:
    """Return a value checked against the type of a port, as JSON."""
    adapter = adapter_of(port.type)
    return adapter.dump_python(adapter.validate_python(value), mode="json")


class LeafCook:
    """One cook of one leaf node, from its hooks to its record."""

    def __init__(
        self,
        tools: RunTools,
        task: LeafTask,
        bindings: Mapping[str, Binding],
        key: str,
        watch: Stopwatch,
    ) -> None:
        """Prepare the cook.

        :param tools: What the run gives to its nodes.
        :param task: The node.
        :param bindings: Where its inputs come from.
        :param key: Its cook key.
        :param watch: Already measuring.
        """
        self.task = task
        self.bindings = bindings
        self.key = key
        self.timing = watch.timing
        self.cook_id = new_uid()
        self.tools = tools
        self.store = self.tools.data.artifacts
        self.value_store = self.tools.data.values
        self.in_ports, self.out_ports = task.node_type.ports_of(task.node)
        self.env = effective_env(task.execution, self.tools.adapters.environment)
        self.inputs: dict[str, Any] = {}
        self.model: BaseModel | None = None
        self.insertion: Insertion | None = None
        self.marked = False
        self.traceback: str | None = None
        self.session = CookSession(
            uid=task.uid,
            path=task.path,
            events=self.tools.events,
            adapters=self.tools.adapters,
            secrets={
                value
                for name, value in self.env.items()
                if is_secret_name(name) and value
            },
            tools=self.tools.tools,
            privacy=self.tools.privacy,
            encrypted=self.tools.encrypted,
        )

    async def run(self) -> LeafResult:
        """Cook the node and store its record, whatever happens."""
        outcome: CookOutcome | None = None
        error: str | None = None
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(self.session.pump())
                try:
                    outcome = await self._attempt()
                except Exception as problem:
                    error = self._describe(problem)
                if self.insertion is None:
                    outcome, error = await self._post_hooks(outcome, error)
                self.session.end()
            if self.insertion is not None:
                data = self.insertion.model_dump(mode="json")
                await asyncio.to_thread(self.store.write_insertion, self.key, data)
                return LeafResult("idle", insertion=self.insertion)
            return await self._store_result(outcome, error)
        except asyncio.CancelledError:
            # If the lock is lost, the run says so itself.
            with contextlib.suppress(LeaseLostError):
                await asyncio.shield(
                    asyncio.to_thread(
                        self._write, None, "cancelled", "Cancelled.", self.timing()
                    )
                )
            raise
        finally:
            await asyncio.shield(
                asyncio.to_thread(self.value_store.remove_scratch, self.cook_id)
            )

    def _describe(self, error: BaseException) -> str:
        """Return the text of an error, and keep its traceback."""
        self.traceback = redact(traceback_text(error), self.session.secrets)
        text = f"{self.task.path}: {error_text(error)}"
        return redact(text, self.session.secrets)

    async def _load_inputs(self) -> None:
        for name, binding in self.bindings.items():
            value = await binding.load()
            if binding.secret and value:
                self.session.secrets.add(value)
            self.inputs[name] = value
        self._validate_inputs()

    def _validate_inputs(self) -> None:
        model = self.task.node_type.inputs_model
        self.model = model.model_validate(self.inputs)
        for name, port in self.in_ports.items():
            if name not in model.model_fields and name in self.inputs:
                _typed(port, self.inputs[name])

    async def _attempt(self) -> CookOutcome | None:
        await self._load_inputs()
        await self._pre_hooks()
        if self.insertion is not None:
            return None
        task, tools = self.task, self.tools
        bindings = {
            name: replace(item, load=_constant(self.inputs[name]))
            for name, item in self.bindings.items()
        }
        if await side_effects_of(task.node_type, bindings) != "read_only":
            await asyncio.to_thread(self.store.mark_started, self.key, self.cook_id)
            self.marked = True
        request = CookRequest(
            node_type=task.node_type,
            inputs=self.inputs,
            node_uid=task.uid,
            parent_uid=task.scope.uid,
            node_path=task.path,
            run_id=tools.run_id,
            category=task.category,
            idempotency_key=self.key,
            context_options=task.scope.context_options,
            env=self.env,
            sources={
                name: item.source
                for name, item in self.bindings.items()
                if item.source is not None
            },
            execution=task.execution,
            output_dir=self.value_store.scratch_folder(self.cook_id),
            inline_limit=self.value_store.inline_limit,
            sink=self.session,
            services=self.session,
            encrypted=tools.encrypted,
        )
        return self._check_outcome(await self._run(request))

    async def _run(self, request: CookRequest) -> CookOutcome:
        """Run the code of the node, noting whether its action began."""
        definition = self.task.node_type.definition
        name = self.task.execution.scheduler or "in-process"
        scheduler = self.tools.scheduler(name)
        self.session.action_began = not (
            definition.side_effects_from_tool or definition.acts_through_web
        )
        try:
            return await scheduler.cook(request)
        except NotStartedError:
            self.session.action_began = False
            raise

    def _check_outcome(self, outcome: CookOutcome) -> CookOutcome:
        """Validate and normalize what the code of the node returned."""
        inactive = set(outcome.inactive_outputs)
        unknown = inactive - self.out_ports.keys()
        if unknown:
            raise NodeCookError(f"There is no output {sorted(unknown)}.")
        model = self.task.node_type.outputs_model
        checked = model.model_validate(outcome.outputs).model_dump(mode="json")
        if self.task.node_type.definition.declares_ports:
            checked = self._check_declared(checked, inactive)
        outputs = {}
        for name, port in self.out_ports.items():
            if name in inactive:
                continue
            value = checked[name]
            if port.resolve_dynamic_variables:
                options = self.task.scope.context_options
                value = substitute(value, options, None)
            outputs[name] = self._clean(port, value)
        if outcome.patch is not None:
            patch = GraphPatch.model_validate(outcome.patch)
            apply_patch(
                self.task.scope.body, self.task.node.name, patch, self.tools.registry
            )
        return CookOutcome(outputs, tuple(sorted(inactive)), outcome.patch)

    def _check_declared(
        self, values: dict[str, Any], inactive: set[str]
    ) -> dict[str, Any]:
        """Check the outputs of a node that declares its own ports."""
        missing = self.out_ports.keys() - values.keys() - inactive
        if missing:
            raise NodeCookError(f"No value was given to the outputs {sorted(missing)}.")
        unknown = values.keys() - self.out_ports.keys()
        if unknown:
            raise NodeCookError(f"There is no output {sorted(unknown)}; declare it.")
        fixed = self.task.node_type.outputs_model.model_fields
        return {
            name: value if name in fixed else _typed(self.out_ports[name], value)
            for name, value in values.items()
        }

    def _clean(self, port: PortInfo, value: Json) -> Json:
        value = redact(value, self.session.secrets)
        return normalize_vectors(port.type, value)

    def _hook_context(self, **more: Json) -> HookContext:
        def set_input(name: str, value: Json) -> None:
            if name not in self.in_ports:
                raise NodeCookError(f"There is no input {name!r}.")
            if isinstance(value, BaseModel):
                value = value.model_dump(mode="json")
            self.inputs[name] = value
            self._validate_inputs()
            context.inputs = self.model

        context = HookContext(
            node=self.task.node,
            graph=self.task.scope.body,
            node_path=self.task.path,
            inputs=self.model,
            usage=self.tools.usage(),
            run_id=self.tools.run_id,
            services=self.session,
            sink=self.session,
            set_input_value=set_input,
            **more,
        )
        return context

    async def _pre_hooks(self) -> None:
        definition = self.task.node_type.definition
        hooks = (*definition.default_pre_cook, *self.task.node.hooks.pre_cook)
        for hook in hooks:
            context = self._hook_context(may_insert=self.task.may_insert)
            await call_hook(hook, context)
            if context.insertion is not None:
                self.insertion = context.insertion
                return

    async def _post_hooks(
        self, outcome: CookOutcome | None, error: str | None
    ) -> tuple[CookOutcome | None, str | None]:
        definition = self.task.node_type.definition
        hooks = (*definition.default_post_cook, *self.task.node.hooks.post_cook)
        for hook in hooks:
            outputs = dict(outcome.outputs) if outcome else None

            def set_output(name: str, value: Json, outputs: Json = outputs) -> None:
                if outputs is None or name not in outputs:
                    raise NodeCookError(f"There is no output {name!r} to set.")
                port = self.out_ports[name]
                outputs[name] = self._clean(port, _typed(port, value))

            if self.model is None:
                break
            context = self._hook_context(
                set_output_value=set_output, result=outputs, error=error
            )
            try:
                await call_hook(hook, context)
            except Exception as problem:
                error = error or self._describe(problem)
                outcome = None
            if outcome is not None and outputs is not None:
                outcome = replace(outcome, outputs=outputs)
        return outcome, error

    def _usage(self, outputs: Mapping[str, Json]) -> TokenUsage | None:
        port = self.out_ports.get("usage")
        if port and port.type == "usage" and outputs.get("usage"):
            return TokenUsage.model_validate(outputs["usage"])
        return sum_usage(self.session.usages) if self.session.usages else None

    async def _store_result(
        self, outcome: CookOutcome | None, error: str | None
    ) -> LeafResult:
        timing = self.timing()
        if outcome is None:
            await asyncio.to_thread(self._write, None, "failed", error, timing)
            self.tools.log_failure(self.task.path, error)
            return LeafResult(
                "failed",
                cook_id=self.cook_id,
                error=error,
                traceback=self.traceback,
                usage=self._usage({}),
                timing=timing,
            )
        digests = await asyncio.to_thread(self._write, outcome, "cooked", None, timing)
        source = InputSource(self.task.path, self.task.category)
        outputs = {
            name: (
                settled_value(
                    outcome.outputs[name],
                    digests[name],
                    cook_id=self.cook_id,
                    port=name,
                    source=source,
                )
                if name in outcome.outputs
                else Settled("inactive")
            )
            for name in self.out_ports
        }
        return LeafResult(
            "cooked",
            outputs,
            cook_id=self.cook_id,
            usage=self._usage(outcome.outputs),
            timing=timing,
            patch=(GraphPatch.model_validate(outcome.patch) if outcome.patch else None),
        )

    def _write(
        self,
        outcome: CookOutcome | None,
        status: Literal["cooked", "failed", "cancelled"],
        error: str | None,
        timing: Timing,
    ) -> dict[str, str]:
        """Store the record, and return the digest of each output."""
        outputs = outcome.outputs if outcome else {}
        digests = {name: digest(value) for name, value in outputs.items()}
        record = CookRecord(
            cook_id=self.cook_id,
            cook_key=self.key,
            run_id=self.tools.run_id,
            node_uid=self.task.uid,
            node_path=self.task.path,
            type=self.task.node_type.type_id,
            type_version=self.task.node_type.version,
            status=status,
            inputs={
                name: (
                    encode(self.value_store, self.in_ports[name].type, item.recorded)
                    if item.literal and not item.secret
                    else item.recorded
                )
                for name, item in self.bindings.items()
                if item.recorded is not None
            },
            outputs={
                name: encode(self.value_store, self.out_ports[name].type, value)
                for name, value in outputs.items()
            },
            output_digests=digests,
            inactive_outputs=outcome.inactive_outputs if outcome else (),
            patch=(
                dump_patch(GraphPatch.model_validate(outcome.patch))
                if outcome and outcome.patch
                else None
            ),
            error=error,
            usage=self._usage(outputs),
            timing=timing,
        )
        over = outcome is not None or not self.session.action_began
        self.store.write_record(
            record, self.session.logs, clear_started=self.marked and over
        )
        return digests


def _constant(value: Json) -> Loader:
    async def load() -> Json:
        return value

    return load
