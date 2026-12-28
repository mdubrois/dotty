"""The settings of the Postgres store."""

from __future__ import annotations

# local imports
from dotty.adapters.outbound.postgres.schema import check_schema
from dotty.application.ports.artifact_store import CookRepository
from dotty.domain.errors import DottyError

LEASE_SECONDS = 60.0


class PostgresStore:
    """Keeps cook graphs and all their data in Postgres, and nothing on the disk.

    One store can serve every engine of a process. It holds no connection: each run
    opens its own, and closes it at the end.
    """

    def __init__(
        self, dsn: str, *, schema: str = "dotty", lease_seconds: float = LEASE_SECONDS
    ) -> None:
        """Check the settings, without connecting.

        :param dsn: Connection string, for example the pooled one of Neon.
        :param schema: Where the tables of ``schema_sql`` are.
        :param lease_seconds: How long a cook graph stays locked after a crash.
        :raises DottyError: If a setting is invalid, or the driver is missing.
        """
        name = check_schema(schema)
        if lease_seconds <= 0:
            raise DottyError("lease_seconds must be more than 0.")
        try:
            # local imports
            from dotty.adapters.outbound.postgres.database import Database
        except ImportError as error:
            raise DottyError(
                "The Postgres store needs a driver: install dotty[postgres]."
            ) from error
        self._database = Database(dsn, name)
        self._lease_seconds = lease_seconds

    def repository(self, inline_limit: int) -> CookRepository:
        """Return the cook graphs of this store.

        :param inline_limit: Largest JSON size kept in cook records.
        """
        # local imports
        from dotty.adapters.outbound.postgres.repository import PostgresCookRepository

        return PostgresCookRepository(
            self._database, inline_limit=inline_limit, lease_seconds=self._lease_seconds
        )
