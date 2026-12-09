import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))  # the root pytest config uses importlib mode

from e2e_stack import Stack, free_port  # noqa: E402


@pytest.fixture(scope="session")
def stack():
    s = Stack(free_port())
    try:
        s.up()
        yield s
    finally:
        s.down()
