"""The events of a run: numbered, stored, then followed."""

from __future__ import annotations

# system imports
import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import UTC

# local imports
from dotty.application.ports.artifact_store import ArtifactStore
from dotty.application.ports.clock import Clock
from dotty.domain.events import Event
from dotty.domain.messages import Json

KEPT_EVENTS = 1000
"""Stored events that stay in memory, for the followers of a run."""


def utc_text(clock: Clock) -> str:
    """Return the current time in UTC, in ISO 8601."""
    return clock.now().astimezone(UTC).isoformat()


class EventLog:
    """Writes events in order, without making the caller wait.

    Followers get the last events from memory, as soon as they happen, and older ones
    from the store. A slow follower never makes the run wait.
    """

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
        self._recent: list[Event] = []
        """The events that are not stored yet, after the last ones that are."""
        self._stored = 0
        """Number of the last event that is stored."""
        self._news = asyncio.Event()
        self._closing = asyncio.Event()
        self._closed = False

    def emit(self, cls: type[Event], uid: str, path: str, **data: Json) -> None:
        """Add an event."""
        self._seq += 1
        self._recent.append(
            cls(
                run_id=self._run_id,
                seq=self._seq,
                time=utc_text(self._clock),
                node_uid=uid,
                node_path=path,
                **data,
            )
        )
        self._announce()

    def close(self) -> None:
        """Let ``write`` finish once everything is stored."""
        self._closing.set()
        self._announce()

    async def write(self) -> None:
        """Store the events as they come, until the log is closed."""
        try:
            while True:
                news, closing = self._news, self._closing.is_set()
                if self._stored == self._seq:
                    if closing:
                        return
                    await news.wait()
                    continue
                await self._group()
                await self._store_new()
        finally:
            self._closed = True
            self._announce()

    async def _store_new(self) -> None:
        events = [event for event in self._recent if event.seq > self._stored]
        await asyncio.to_thread(self._store.append_events, self._run_id, events)
        self._stored = events[-1].seq
        extra = self._stored - self._first + 1 - KEPT_EVENTS
        del self._recent[: max(0, extra)]

    async def _group(self) -> None:
        """Let more events come, if each write is slow."""
        if self._store.event_interval:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self._store.event_interval):
                    await self._closing.wait()

    def _announce(self) -> None:
        self._news.set()
        self._news = asyncio.Event()

    async def follow(self, after: int = 0) -> AsyncIterator[Event]:
        """Yield the events, then the new ones until the run ends.

        :param after: Skip the events up to this number.
        """
        cursor = 0
        while True:
            news, closed = self._news, self._closed
            if self._recent and self._recent[0].seq > after + 1:
                events, cursor = await asyncio.to_thread(
                    self._store.read_events, self._run_id, cursor
                )
                found = [event for event in events if event.seq > after]
            else:
                found = self._recent[max(0, after + 1 - self._first) :]
            for event in found:
                after = event.seq
                yield event
            if found:
                continue
            if closed:
                return
            await news.wait()

    @property
    def _first(self) -> int:
        return self._recent[0].seq if self._recent else self._seq + 1
