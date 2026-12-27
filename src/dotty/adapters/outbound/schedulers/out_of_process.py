"""Runs node code in worker processes."""

from __future__ import annotations

# system imports
import asyncio
from dataclasses import dataclass

# local imports
from dotty.adapters.outbound.schedulers.in_process import RUNNER, with_timeout
from dotty.adapters.outbound.schedulers.process import (
    ChildProcess,
    check_may_leave,
    finish_anyway,
    foreign_command,
    is_python,
    python_interpreter,
    run_once,
)
from dotty.application.ports.scheduler import CookOutcome, CookRequest
from dotty.domain.errors import DottyError


@dataclass(frozen=True)
class _Key:
    """What a worker cannot change once it is started."""

    interpreter: str
    env: tuple[tuple[str, str], ...]
    folder: str | None


class OutOfProcessScheduler:
    """A pool of Python workers, started when needed and reused."""

    def __init__(self, max_workers: int) -> None:
        """Create an empty pool.

        :param max_workers: How many workers can be alive at once.
        """
        self._max = max_workers
        self._idle: list[tuple[_Key, ChildProcess]] = []
        self._busy: set[ChildProcess] = set()

    async def _worker(self, key: _Key) -> ChildProcess:
        for index, (other, worker) in enumerate(self._idle):
            if other == key:
                del self._idle[index]
                if worker.alive:
                    return worker
                await worker.kill()
                return await self._worker(key)
        while self._idle and len(self._idle) + len(self._busy) >= self._max:
            _, oldest = self._idle.pop(0)
            await finish_anyway(oldest.kill())
        return await ChildProcess.start(
            [key.interpreter, *RUNNER], dict(key.env), key.folder
        )

    async def cook(self, request: CookRequest) -> CookOutcome:
        """Cook a node.

        :raises NodeCookError: If the node failed.
        """
        if is_python(request):
            work = self._cook_python(request)
        else:
            work = run_once(foreign_command(request), request)
        return await with_timeout(request, work, "")

    async def _cook_python(self, request: CookRequest) -> CookOutcome:
        check_may_leave(request)
        key = _Key(
            python_interpreter(request),
            tuple(sorted(request.env.items())),
            request.execution.working_dir,
        )
        worker = await self._worker(key)
        self._busy.add(worker)
        healthy = False
        try:
            outcome = await worker.cook(request, reuse=True)
            healthy = True
            return outcome
        except DottyError:
            healthy = worker.alive
            raise
        finally:
            self._busy.discard(worker)
            if healthy:
                self._idle.append((key, worker))
            else:
                await finish_anyway(worker.kill())

    async def close(self) -> None:
        """Stop every worker."""
        workers = [worker for _, worker in self._idle] + list(self._busy)
        self._idle, self._busy = [], set()
        await asyncio.gather(*(worker.kill() for worker in workers))
