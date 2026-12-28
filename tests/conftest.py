"""Fixtures of every test."""

# system imports
import os
import uuid

# third-party imports
import pytest
import respx

# local imports
import helpers
from dotty.postgres import schema_sql


@pytest.fixture(autouse=True)
def clean_state(monkeypatch, tmp_path):
    helpers.CALLS.clear()
    helpers.CONTROL.clear()
    for name in ("OPENROUTER_API_KEY", "DOTTY_LIBRARY_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DOTTY_COOK_FOLDER", str(tmp_path / "default"))


@pytest.fixture
def engine():
    return helpers.make_engine()


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "cooks"


@pytest.fixture
def api():
    """The OpenRouter API, mocked. Any other request fails."""
    with respx.mock(base_url=helpers.API, assert_all_called=False) as router:
        router.get("/models").mock(return_value=helpers.models())
        yield router


def _database(variable):
    """Create the tables in a new schema, and drop it after the tests."""
    dsn = os.environ.get(variable)
    if not dsn:
        pytest.skip(f"{variable} is not set")
    psycopg = pytest.importorskip("psycopg")
    schema = f"dotty_test_{uuid.uuid4().hex}"

    def execute(statement):
        with psycopg.connect(dsn, autocommit=True, prepare_threshold=None) as opened:
            opened.execute(statement)

    execute(schema_sql(schema))
    yield dsn, schema
    execute(f'DROP SCHEMA "{schema}" CASCADE')


@pytest.fixture(scope="session")
def postgres_database():
    """Return the connection string and schema of a Postgres database."""
    yield from _database("TEST_DATABASE_URL")


@pytest.fixture(scope="session")
def pooler_database():
    """Return the same through PgBouncer, in transaction mode."""
    yield from _database("TEST_POOLER_URL")
