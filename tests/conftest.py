import pytest
from ipycore import Shell


@pytest.fixture
def ip(): return Shell()
