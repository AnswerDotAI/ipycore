import pytest
from ipycore.interactiveshell import InteractiveShell


@pytest.fixture
def ip(): return InteractiveShell()
