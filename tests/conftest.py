"""Fixtures of every test."""

# third-party imports
import pytest
import respx

# local imports
import helpers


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
