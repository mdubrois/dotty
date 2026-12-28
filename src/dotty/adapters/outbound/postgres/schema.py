"""The tables of the Postgres store. Dotty never creates them by itself."""

from __future__ import annotations

# system imports
import re

# local imports
from dotty.domain.errors import DottyError

SCHEMA_VERSION = 1
"""Version of the tables that this version of Dotty needs."""
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")
_TABLES = """\
-- Tables of Dotty, version 1. Contents are JSON or Parquet, encrypted with a cipher.
CREATE SCHEMA IF NOT EXISTS "<schema>";

CREATE TABLE @schema_version (version integer PRIMARY KEY);

-- "id" and "owner" are stable: other tables can refer to them. Deleting a row
-- deletes everything of this cook graph.
CREATE TABLE @cooks (
    id uuid PRIMARY KEY,
    owner text,
    revision bigint NOT NULL DEFAULT 0,
    lease_token uuid,
    lease_expires_at timestamptz,
    graph bytea NOT NULL
);
CREATE INDEX cooks_owner ON @cooks (owner);

CREATE TABLE @records (
    cook uuid NOT NULL REFERENCES @cooks ON DELETE CASCADE,
    cook_id text NOT NULL,
    data bytea NOT NULL,
    PRIMARY KEY (cook, cook_id)
);
CREATE TABLE @cache (
    cook uuid NOT NULL REFERENCES @cooks ON DELETE CASCADE,
    cook_key text NOT NULL,
    cook_id text NOT NULL,
    PRIMARY KEY (cook, cook_key)
);
CREATE TABLE @started (
    cook uuid NOT NULL REFERENCES @cooks ON DELETE CASCADE,
    cook_key text NOT NULL,
    cook_id text NOT NULL,
    PRIMARY KEY (cook, cook_key)
);
CREATE TABLE @insertions (
    cook uuid NOT NULL REFERENCES @cooks ON DELETE CASCADE,
    cook_key text NOT NULL,
    data bytea NOT NULL,
    PRIMARY KEY (cook, cook_key)
);
CREATE TABLE @logs (
    cook uuid NOT NULL REFERENCES @cooks ON DELETE CASCADE,
    cook_id text NOT NULL,
    data bytea NOT NULL,
    PRIMARY KEY (cook, cook_id)
);
CREATE TABLE @messages (
    cook uuid NOT NULL REFERENCES @cooks ON DELETE CASCADE,
    name text NOT NULL,
    data bytea NOT NULL,
    PRIMARY KEY (cook, name)
);
CREATE TABLE @large_values (
    cook uuid NOT NULL REFERENCES @cooks ON DELETE CASCADE,
    name text NOT NULL,
    data bytea NOT NULL,
    PRIMARY KEY (cook, name)
);
CREATE TABLE @runs (
    cook uuid NOT NULL REFERENCES @cooks ON DELETE CASCADE,
    run_id text NOT NULL,
    data bytea NOT NULL,
    PRIMARY KEY (cook, run_id)
);
-- One row holds the events that were written together.
CREATE TABLE @events (
    cook uuid NOT NULL REFERENCES @cooks ON DELETE CASCADE,
    run_id text NOT NULL,
    first_seq bigint NOT NULL,
    last_seq bigint NOT NULL,
    data bytea NOT NULL,
    PRIMARY KEY (cook, run_id, first_seq)
);

INSERT INTO @schema_version VALUES (1);
"""


def qualified(statement: str, schema: str) -> str:
    """Return a statement with the schema before each table, written ``@table``.

    :param schema: Already checked by ``check_schema``.
    """
    return statement.replace("@", f'"{schema}".')


def check_schema(schema: str) -> str:
    """Return the name of a schema, if it is a plain identifier.

    :raises DottyError: If it is not.
    """
    if not _NAME.fullmatch(schema):
        raise DottyError(
            f"{schema!r} cannot be the name of a schema. Use up to 63 letters, "
            "digits and '_', starting with a letter or '_'."
        )
    return schema


def schema_sql(schema: str = "dotty") -> str:
    """Return the SQL that creates the tables, to put in your own migrations.

    :param schema: Name of the schema that holds them.
    :raises DottyError: If it is not a plain identifier.
    """
    name = check_schema(schema)
    return qualified(_TABLES.replace("<schema>", name), name)
