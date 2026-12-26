"""The events of a run: numbered, stored, then followed."""

from __future__ import annotations

# system imports
import asyncio
from collections.abc import AsyncIterator
from datetime import UTC

# local imports
from dotty.application.ports.artifact_store import ArtifactStore
from dotty.application.ports.clock import Clock
from dotty.domain.events import Event
from dotty.domain.messages import Json


def utc_text(clock: Clock) -> str:
    """Return the current time in UTC, in ISO 8601."""
    return clock.now().astimezone(UTC).isoformat()


class EventLog:
    """Writes events in order, without making the caller wait."""

    def __init__(self, store: ArtifactStore, run_id: str, clock: Clock) -> None:
        """Create an empty log.

        :param store: Where events are stored.
        :param run_id: The run they belong to.
        :param clock: Gives their time.
        """
        self._store = store
        self._run_id = run_id
        self._clock = clock
        self._seq = 0
        self._queue: asyncio.Queue[Event | None] = asyncio.Queue()
        self._news = asyncio.Event()
        self._closed = False

    def emit(self, cls: type[Event], uid: str, path: str, **data: Json) -> None:
        """Add an event."""
        self._seq += 1
        self._queue.put_nowait(
            cls(
                run_id=self._run_id,
                seq=self._seq,
                time=utc_text(self._clock),
                node_uid=uid,
                node_path=path,
                **data,
            )
        )

    def close(self) -> None:
        """Let ``write`` finish once everything is stored."""
        self._queue.put_nowait(None)

    async def write(self) -> None:
        """Store the events as they come, until the log is closed."""
        try:
            while not self._closed:
                batch = [await self._queue.get()]
                while not self._queue.empty():
                    batch.append(self._queue.get_nowait())
                events = [event for event in batch if event is not None]
                if events:
                    await asyncio.to_thread(
                        self._store.append_events, self._run_id, events
                    )
                self._closed = None in batch
                self._announce()
        finally:
            self._closed = True
            self._announce()

    def _announce(self) -> None:
        self._news.set()
        self._news = asyncio.Event()

    async def follow(self, after: int = 0) -> AsyncIterator[Event]:
        """Yield the stored events, then the new ones until the run ends.

        :param after: Skip the events up to this number.
        """
        cursor = 0
        while True:
            news, closed = self._news, self._closed
            events, cursor = await asyncio.to_thread(
                self._store.read_events, self._run_id, cursor
            )
            for event in events:
                if event.seq > after:
                    yield event
            if events:
                continue
            if closed:
                return
            await news.wait()
