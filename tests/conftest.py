import pytest
from fakes import make_cfg

from sigbot.memory import MemoryStore
from sigbot.store import Store


@pytest.fixture
def cfg(store):
    return make_cfg(store)


@pytest.fixture
def store():
    return Store(":memory:")


@pytest.fixture
def memory(store, tmp_path):
    return MemoryStore(tmp_path / "memory", store)
