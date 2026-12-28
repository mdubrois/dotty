"""The Postgres store. It needs ``dotty[postgres]``."""

from __future__ import annotations

# local imports
from dotty.adapters.outbound.postgres.schema import SCHEMA_VERSION, schema_sql
from dotty.adapters.outbound.postgres.store import PostgresStore

__all__ = ["SCHEMA_VERSION", "PostgresStore", "schema_sql"]
