"""Cook records, statuses and events."""

from __future__ import annotations

# system imports
from typing import Any, Literal, TypeAlias

# third-party imports
from pydantic import BaseModel, ConfigDict, Field

# local imports
from dotty.domain.usage import TokenUsage, UsageReport

NodeState: TypeAlias = Literal[
    "idle", "dirty", "queued", "cooking", "cooked", "failed", "skipped", "cancelled"
]
RunState: TypeAlias = Literal["cooking", "cooked", "failed", "cancelled"]
SkipReason: TypeAlias = Literal["inactive_branch", "upstream_failed"]


class _Model(BaseModel):
    """Base of the immutable models of this module."""

    model_config = ConfigDict(frozen=True)


class Timing(_Model):
    """When a node waited and cooked."""

    queued_at: str
    started_at: str
    finished_at: str
    wait_ms: float
    cook_ms: float
    children_ms: float | None = None


class CookRecord(_Model):
    """The stored result of cooking one leaf node."""

    cook_id: str
    cook_key: str
    run_id: str
    node_uid: str
    node_path: str
    type: str
    type_version: str
    status: Literal["cooked", "failed", "cancelled"]
    inputs: dict[str, Any] = Field(default_factory=dict)
    outputs: dict[str, Any] = Field(default_factory=dict)
    output_digests: dict[str, str] = Field(default_factory=dict)
    inactive_outputs: tuple[str, ...] = ()
    patch: dict[str, Any] | None = None
    error: str | None = None
    usage: TokenUsage | None = None
    timing: Timing


class NodeStatus(_Model):
    """What is known of a node during and after a run."""

    node_uid: str
    node_path: str
    status: NodeState
    type: str = ""
    category: str = "generic"
    container: bool = False
    from_cache: bool = False
    reason: SkipReason | None = None
    cook_id: str | None = None
    error: str | None = None
    traceback: str | None = None
    """Where the error comes from. A container has it in the nodes that failed."""
    usage: TokenUsage | None = None
    timing: Timing | None = None


class RunRecord(_Model):
    """The state of a run, and of every node it met."""

    run_id: str
    cook_uid: str
    status: RunState
    started_at: str
    finished_at: str | None = None
    outputs: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    nodes: dict[str, NodeStatus] = Field(default_factory=dict)


class Event(_Model):
    """Something that happened during a run."""

    type: str
    run_id: str
    seq: int
    time: str
    node_uid: str
    node_path: str


class RunStarted(Event):
    """A run began."""

    type: Literal["run_started"] = "run_started"
    cook_path: str | None = None
    """The cook file, if the store has files. ``node_uid`` is the cook uid."""


class NodeQueued(Event):
    """All the inputs of a node are settled."""

    type: Literal["node_queued"] = "node_queued"


class NodeStarted(Event):
    """A node began to cook."""

    type: Literal["node_started"] = "node_started"


class NodeLog(Event):
    """A node logged a message."""

    type: Literal["node_log"] = "node_log"
    level: str
    message: str


class NodeChunk(Event):
    """A node produced a part of a text output."""

    type: Literal["node_chunk"] = "node_chunk"
    port: str
    value: str


class NodesAdded(Event):
    """A node or a hook added nodes to the graph."""

    type: Literal["nodes_added"] = "nodes_added"
    nodes: list[dict[str, Any]]
    edges: list[dict[str, Any]]
    forwards: dict[str, str]
    generated_by: str


class NodeFinished(Event):
    """A node reached its final status."""

    type: Literal["node_finished"] = "node_finished"
    status: NodeState
    from_cache: bool = False
    reason: SkipReason | None = None
    cook_id: str | None = None
    error: str | None = None
    traceback: str | None = None
    timing: Timing | None = None
    usage: TokenUsage | None = None


class RunFinished(Event):
    """A run ended. Large outputs are shown as references."""

    type: Literal["run_finished"] = "run_finished"
    status: RunState
    outputs: dict[str, Any]
    error: str | None = None
    usage: UsageReport


EVENT_TYPES: dict[str, type[Event]] = {
    cls.model_fields["type"].default: cls
    for cls in (
        RunStarted,
        NodeQueued,
        NodeStarted,
        NodeLog,
        NodeChunk,
        NodesAdded,
        NodeFinished,
        RunFinished,
    )
}


def parse_event(data: dict[str, Any]) -> Event:
    """Rebuild a stored event."""
    return EVENT_TYPES[data["type"]].model_validate(data)
