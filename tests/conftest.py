"""pytest's options and checks for the tests."""

from collections.abc import Iterator

import pytest

from git_p4son import events
from tests import helpers


def pytest_addoption(parser):
    parser.addoption('--require', action='append', choices=helpers.TOOLS, metavar='TOOL',
                     help='Fail the tests that need TOOL when it is not installed, rather than skip them, as CI '
                     f'does; repeat for each. TOOL is one of {", ".join(helpers.TOOLS)}')


def pytest_configure(config):
    # Before collection imports the test modules, whose classes ask helpers what is required.
    helpers.REQUIRED.update(config.getoption('require') or ())


@pytest.fixture(autouse=True)
def no_job_left_running() -> Iterator[None]:
    """Fail a test that ends with a job still running, which the next test's jobs would start under."""
    yield
    node = events.current.get()
    events.current.set(None)
    if node is not None:
        pytest.fail(
            f'The test ended with the job "{node.title}" still running')


@pytest.fixture(autouse=True)
def _prototype_clear_jj_version_cache():
    # PROTOTYPE: a test may fake jj --version.
    from git_p4son import jj
    jj._VERSIONS.clear()
    yield
