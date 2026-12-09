"""Docker-backed acceptance suite (backlog I1-16, F1-12; SAD 17.3).

Outside the default `testpaths`; every test needs the Compose stack and is skipped unless
`E2E=1` is set:

    E2E=1 uv run pytest tests/acceptance

The stack helper of the end-to-end test (`tests/e2e/e2e_stack.py`) is reused unchanged, under
its own Compose project name so it cannot touch a developer's containers or the `e2e` project.
"""

import os
import sys
from pathlib import Path

import pytest

# The root pytest config uses importlib mode; the helper lives next to the e2e test.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e"))

import e2e_stack  # noqa: E402
from e2e_stack import Stack, free_port  # noqa: E402

e2e_stack.PROJECT = "acceptance"


def pytest_collection_modifyitems(config, items) -> None:
    if os.environ.get("E2E") == "1":
        return
    skip = pytest.mark.skip(reason="Docker-backed acceptance test: set E2E=1 to run")
    for item in items:
        item.add_marker(skip)


@pytest.fixture(scope="session")
def stack():
    s = Stack(free_port())
    try:
        s.up()
        yield s
    finally:
        s.down()
