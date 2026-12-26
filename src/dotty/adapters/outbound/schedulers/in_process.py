"""Runs node code in the process of the engine."""

from __future__ import annotations

# system imports
import asyncio
import sys

# local imports
from dotty.adapters.outbound.schedulers.process import (
    foreign_command,
    is_python,
    python_interpreter,
    run_once,
)
from dotty.adapters.outbound.schedulers.python_node import call_node
from dotty.application.ports.scheduler import CookOutcome, CookRequest
from dotty.domain.errors import NodeCookError, NodeTimeoutError
from dotty.domain.node import CookContext

RUNNER = ("-P", "-m", "dotty.runner")


async def with_timeout(
    request: CookRequest, work: asyncio.Future[CookOutcome], advice: str
) -> CookOutcome:
    """Wait for a cook, for at most the timeout of the node.

    :raises NodeTimeoutError: If it takes longer.
    """
    seconds = request.execution.timeout_seconds
    try:
        async with asyncio.timeout(seconds) as limit:
            return await work
    except TimeoutError as error:
        if not limit.expired():
            raise
        raise NodeTimeoutError(
            f"Timed out after {seconds} seconds. Raise "
            f"execution.timeout_seconds{advice}."
        ) from error


class InProcessScheduler:
    """Runs Python nodes here, and only starts a program when it must."""

    async def cook(self, request: CookRequest) -> CookOutcome:
        """Cook a node.

        :raises NodeCookError: If the node failed.
        """
        cls = request.node_type.cls
        interpreter = python_interpreter(request)
        if not is_python(request):
            work = run_once(foreign_command(request), request)
            return await with_timeout(request, work, "")
        if interpreter != sys.executable:
            work = run_once([interpreter, *RUNNER], request)
            return await with_timeout(request, work, "")
        if cls is None:
            raise NodeCookError(f"{request.node_type.type_id} has no code.")
        stopped = False
        context = CookContext(
            services=request.services,
            sink=request.sink,
            node_uid=request.node_uid,
            parent_uid=request.parent_uid,
            node_path=request.node_path,
            run_id=request.run_id,
            category=request.category,
            idempotency_key=request.idempotency_key,
            env=request.env,
            context_options=request.context_options,
            sources=request.sources,
            cancelled=lambda: stopped,
        )
        try:
            return await with_timeout(
                request,
                call_node(cls, request.inputs, context),
                ", or use the out-of-process scheduler, which can stop "
                "synchronous code",
            )
        except (asyncio.CancelledError, NodeTimeoutError):
            stopped = True
            raise

    async def close(self) -> None:
        """Do nothing: no process outlives its node."""
