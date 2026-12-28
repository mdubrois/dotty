"""The lock of a cook graph: a lease, that expires if its holder dies."""

from __future__ import annotations

# system imports
import logging
import threading
from collections.abc import Callable
from uuid import UUID, uuid4

# local imports
from dotty.adapters.outbound.postgres.database import Database, Link
from dotty.application.ports.artifact_store import no_cook
from dotty.domain.errors import (
    CookChangedError,
    CookLockedError,
    LeaseLostError,
    StoreError,
)

_logger = logging.getLogger(__name__)
_TAKE = """
WITH taken AS (
    UPDATE @cooks SET lease_token = %(token)s, lease_expires_at =
        clock_timestamp() + make_interval(secs => %(seconds)s)
    WHERE id = %(cook)s AND revision = %(revision)s AND (lease_token IS NULL
        OR lease_token = %(token)s OR lease_expires_at <= clock_timestamp())
    RETURNING id
)
SELECT EXISTS (SELECT FROM taken), revision, coalesce(
    lease_token IS NOT NULL AND lease_expires_at > clock_timestamp(), false)
FROM @cooks WHERE id = %(cook)s
"""
_RENEW = """
UPDATE @cooks SET lease_expires_at =
    clock_timestamp() + make_interval(secs => %(seconds)s)
WHERE id = %(cook)s AND lease_token = %(token)s RETURNING 1
"""
_RELEASE = """
UPDATE @cooks SET lease_token = NULL, lease_expires_at = NULL
WHERE id = %(cook)s AND lease_token = %(token)s
"""


class Lease:
    """The right to write one cook graph, renewed by a thread.

    The thread has its own connection: a long write does not delay it, and neither
    does code that blocks the event loop.
    """

    def __init__(self, database: Database, cook: UUID, seconds: float) -> None:
        """Create the lease, not taken yet.

        :param cook: Uid of the cook graph.
        :param seconds: How long it lasts, without being renewed.
        """
        self._database = database
        self._cook = cook
        self._seconds = seconds
        self._mutex = threading.Lock()
        self._token: UUID | None = None
        self._on_lost: Callable[[], None] | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def token(self) -> UUID:
        """What proves that the lease is held.

        :raises LeaseLostError: If it is not.
        """
        token = self._token
        if token is None:
            raise self._error()
        return token

    def _error(self) -> LeaseLostError:
        return LeaseLostError(
            f"This run does not hold the cook graph {self._cook} any more: another "
            "one took it over, or it was deleted. Nothing was written."
        )

    def take(
        self, link: Link, revision: int, on_lost: Callable[[], None] | None
    ) -> None:
        """Take the lease and start renewing it.

        :param revision: The one of the graph that was read.
        :raises CookLockedError: If another run holds it.
        :raises CookChangedError: If the graph has another revision.
        """
        token = uuid4()
        values = {
            "token": token,
            "seconds": self._seconds,
            "cook": self._cook,
            "revision": revision,
        }
        rows = link.run(_TAKE, values)
        if not rows:
            raise no_cook(self._cook)
        taken, current, held = rows[0]
        if not taken:
            if current != revision and not held:
                raise CookChangedError(
                    f"The cook graph {self._cook} was changed elsewhere since it was "
                    "opened. Open it again, then repeat your changes."
                )
            raise CookLockedError(
                f"Another run is using the cook graph {self._cook}. Wait for it, or "
                f"up to {self._seconds:g} seconds if its process died."
            )
        with self._mutex:
            self._token, self._on_lost = token, on_lost
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._renew, args=(token, self._stop), daemon=True, name="lease"
        )
        self._thread.start()

    def _renew(self, token: UUID, stop: threading.Event) -> None:
        link = Link(self._database)
        link.keep()
        values = {"token": token, "seconds": self._seconds, "cook": self._cook}
        try:
            while not stop.wait(self._seconds / 3):
                try:
                    held = bool(link.run(_RENEW, values))
                except StoreError as error:
                    # Every write checks the token anyway: try again later.
                    _logger.warning("Cannot renew the lock of a cook: %s", error)
                    continue
                if not held and not stop.is_set():
                    self.lose(token)
                    return
        finally:
            link.close()

    def lose(self, token: UUID) -> LeaseLostError:
        """Note that another run has the lease, and return the error to raise."""
        with self._mutex:
            lost, on_lost = self._token == token, self._on_lost
            if lost:
                self._token = self._on_lost = None
        self._stop.set()
        if lost and on_lost is not None:
            on_lost()
        return self._error()

    def release(self, link: Link) -> None:
        """Stop renewing the lease, and let another run take it."""
        self._stop.set()
        with self._mutex:
            token, self._token = self._token, None
            self._on_lost = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        if token is None:
            return
        try:
            link.run(_RELEASE, {"cook": self._cook, "token": token})
        except StoreError as error:
            # What the run wrote is safe, and the lease expires by itself.
            _logger.warning("The lock of a cook stays until it expires: %s", error)
