import pytest

from tutor.config import PROJECT_ROOT
from tutor.questions.catalog import Catalog


@pytest.fixture(scope="session")
def catalog() -> Catalog:
    return Catalog.load(PROJECT_ROOT / "fixtures")


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch):
    """A developer's real database or secrets must never leak into tests."""
    for name in ("DATABASE_URL", "DATABASE_URL_UNPOOLED", "TUTOR_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
