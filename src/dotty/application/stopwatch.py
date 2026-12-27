"""Measures how long nodes wait and cook."""

from __future__ import annotations

# local imports
from dotty.application.event_log import utc_text
from dotty.application.ports.clock import Clock
from dotty.domain.events import Timing


class Stopwatch:
    """Times one node. Until ``start`` is called again, it did not wait."""

    def __init__(self, clock: Clock) -> None:
        """Start measuring now.

        :param clock: Gives the time.
        """
        self._clock = clock
        self._queued_at, self._queued = utc_text(clock), clock.monotonic()
        self._started_at, self._started = self._queued_at, self._queued

    def start(self) -> None:
        """Note that the wait is over."""
        self._started_at = utc_text(self._clock)
        self._started = self._clock.monotonic()

    def timing(self, children_ms: float | None = None) -> Timing:
        """Return the times until now.

        :param children_ms: What the nodes inside took together.
        """
        now = self._clock.monotonic()
        return Timing(
            queued_at=self._queued_at,
            started_at=self._started_at,
            finished_at=utc_text(self._clock),
            wait_ms=round((self._started - self._queued) * 1000, 3),
            cook_ms=round((now - self._started) * 1000, 3),
            children_ms=children_ms,
        )
