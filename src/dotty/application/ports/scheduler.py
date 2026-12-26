"""Where the code of leaf nodes runs."""

from __future__ import annotations

# system imports
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

# local imports
from dotty.application.registry import NodeType
from dotty.domain.models import ExecutionSpec
from dotty.domain.node import CookSink, InputSource
from dotty.domain.services import Services


@dataclass(frozen=True)
class CookRequest:
    """One leaf node to cook. Inputs are JSON, with secrets in clear.

    ``output_dir`` does not exist yet: it is created if a program needs it.
    When ``encrypted``, nothing readable may reach the disk, so no other program
    may be given the inputs.
    """

    node_type: NodeType
    inputs: dict[str, Any] = field(repr=False)
    node_uid: str
    parent_uid: str
    node_path: str
    run_id: str
    category: str
    idempotency_key: str
    context_options: Mapping[str, Any]
    env: Mapping[str, str] = field(repr=False)
    sources: Mapping[str, InputSource]
    execution: ExecutionSpec
    output_dir: Path
    inline_limit: int
    sink: CookSink
    services: Services
    encrypted: bool = False


@dataclass(frozen=True)
class CookOutcome:
    """What the code of a node returned, as JSON."""

    outputs: dict[str, Any]
    inactive_outputs: tuple[str, ...] = ()
    patch: dict[str, Any] | None = None


class Scheduler(Protocol):
    """Runs the code of one leaf node somewhere."""

    async def cook(self, request: CookRequest) -> CookOutcome:
        """Run the node, and stop it if this call is cancelled.

        :raises NodeCookError: If the node failed.
        """
        ...

    async def close(self) -> None:
        """Stop every process that is still alive."""
        ...
