"""The clock of the computer."""

from __future__ import annotations

# system imports
import asyncio
import time
from datetime import datetime


class SystemClock:
    """Real time."""

    def now(self) -> datetime:
        """Return the current time, with the local time zone."""
        return datetime.now().astimezone()

    def monotonic(self) -> float:
        """Return seconds that never go backwards."""
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        """Wait."""
        await asyncio.sleep(seconds)
