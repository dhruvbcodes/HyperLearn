import pytest

from tutor.config import PROJECT_ROOT
from tutor.questions.catalog import Catalog


@pytest.fixture(scope="session")
def catalog() -> Catalog:
    return Catalog.load(PROJECT_ROOT / "fixtures")
