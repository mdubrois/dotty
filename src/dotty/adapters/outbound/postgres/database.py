"""Connections to Postgres that survive a pooler and a frozen machine.

Each statement is a transaction of its own, so nothing depends on the session.
"""

from __future__ import annotations

# system imports
import threading
import time
from collections.abc import Mapping
from typing import Any, LiteralString, cast

# third-party imports
import psycopg
from psycopg.conninfo import conninfo_to_dict

# local imports
from dotty.adapters.outbound.postgres.schema import SCHEMA_VERSION, qualified
from dotty.domain.errors import StoreError

Rows = list[tuple[Any, ...]]
_DEFAULTS = {
    # A connection that died while the machine was frozen is noticed quickly.
    "connect_timeout": 10,
    "keepalives_idle": 10,
    "keepalives_interval": 5,
    "keepalives_count": 3,
    "tcp_user_timeout": 20_000,
}
_WAITS = (0.1, 0.5, 2.0)
"""Seconds before each new attempt."""
_MISSING = ("42P01", "3F000")
_PASSING = ("08", "40001", "40P01", "53300", "57P")
"""Starts of the SQLSTATE of errors that another attempt can solve."""


def _passing(error: psycopg.Error) -> bool:
    """Tell whether another attempt can succeed."""
    if error.sqlstate is None:
        return isinstance(error, psycopg.OperationalError | psycopg.InterfaceError)
    return error.sqlstate.startswith(_PASSING)


def _described(error: psycopg.Error) -> StoreError:
    """Return an error without the message of the driver, which can quote data."""
    code = error.sqlstate or type(error).__name__
    return StoreError(
        f"The Postgres store failed ({code}). Check that the database can be reached "
        "and that its role can read and write the tables of Dotty."
    )


class Database:
    """Where the tables are."""

    def __init__(self, dsn: str, schema: str) -> None:
        """Check the settings, without connecting.

        :param dsn: Connection string. It is never shown nor logged.
        :param schema: Already checked by ``check_schema``.
        :raises StoreError: If the connection string is invalid.
        """
        self.dsn = dsn
        self.schema = schema
        self._checked = False
        try:
            given: Mapping[str, Any] | None = conninfo_to_dict(dsn)
        except psycopg.Error:
            given = None
        if given is None:
            raise StoreError("The connection string of the Postgres store is invalid.")
        self._settings = {**_DEFAULTS, **given}

    def connect(self) -> psycopg.Connection:
        """Open a connection, and check the version of the tables once.

        :raises StoreError: If the tables are missing or have another version.
        """
        connection = psycopg.connect(
            **self._settings, autocommit=True, prepare_threshold=None
        )
        if not self._checked:
            try:
                self._check(connection)
            except BaseException:
                connection.close()
                raise
            self._checked = True
        return connection

    def _check(self, connection: psycopg.Connection) -> None:
        try:
            rows = self.execute(
                connection, "SELECT max(version) FROM @schema_version", {}
            )
            found = rows[0][0] or 0
        except psycopg.Error as error:
            if error.sqlstate not in _MISSING:
                raise
            found = 0
        if found == SCHEMA_VERSION:
            return
        if found > SCHEMA_VERSION:
            raise StoreError(
                f"The tables of the schema {self.schema!r} have version {found}, and "
                f"this version of Dotty needs {SCHEMA_VERSION}. Update Dotty."
            )
        state = f"have version {found}" if found else "are missing"
        raise StoreError(
            f"The tables of Dotty {state} in the schema {self.schema!r}, and version "
            f"{SCHEMA_VERSION} is needed. Put the SQL that "
            f"dotty.postgres.schema_sql({self.schema!r}) returns in a migration."
        )

    def execute(
        self, connection: psycopg.Connection, statement: str, values: Mapping[str, Any]
    ) -> Rows:
        """Execute one statement, with ``@`` before its tables."""
        # Only the checked name of the schema is added to a constant.
        query = cast(LiteralString, qualified(statement, self.schema))
        cursor = connection.execute(query, values, binary=True)
        return cursor.fetchall() if cursor.description else []


class Link:
    """One connection, opened when needed and used by one thread at a time."""

    def __init__(self, database: Database) -> None:
        """Create the link, not connected yet."""
        self._database = database
        self._mutex = threading.Lock()
        self._connection: psycopg.Connection | None = None
        self._kept = False

    def keep(self) -> None:
        """Keep the connection open between statements, until ``close``."""
        with self._mutex:
            self._kept = True

    def close(self) -> None:
        """Close the connection. The next statement opens another one."""
        with self._mutex:
            self._kept = False
            self._drop()

    def _drop(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            connection.close()

    def run(
        self, statement: str, values: Mapping[str, Any], *, repeat: bool = True
    ) -> Rows:
        """Execute a statement in its own transaction, and return its rows.

        :param statement: With ``@`` before the name of each table.
        :param repeat: Whether it can be sent again when nobody knows if it was
            done. If not, only a failure to connect is tried again.
        :raises StoreError: Without the text of the driver, nor what was sent.
        """
        with self._mutex:
            for wait in (*_WAITS, None):
                sent = False
                try:
                    if self._connection is None:
                        self._connection = self._database.connect()
                    sent = True
                    rows = self._database.execute(self._connection, statement, values)
                except psycopg.Error as error:
                    problem = error
                except BaseException:
                    self._drop()
                    raise
                else:
                    if not self._kept:
                        self._drop()
                    return rows
                self._drop()
                if wait is None or not _passing(problem) or (sent and not repeat):
                    break
                time.sleep(wait)
            failure = _described(problem)
        # Out of the handler, so that no traceback shows the error of the driver.
        raise failure
