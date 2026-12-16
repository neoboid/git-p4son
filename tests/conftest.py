"""pytest's options and checks for the tests."""

from collections.abc import Iterator

import pytest

from git_p4son import events
from tests import helpers


def pytest_addoption(parser):
    parser.addoption('--require', action='append', choices=helpers.TOOLS, metavar='TOOL',
                     help='Fail the tests that need TOOL when it is not installed, rather than skip them, as CI '
                     f'does; repeat for each. TOOL is one of {", ".join(helpers.TOOLS)}')
    parser.addoption('--full', action='store_true',
                     help='Run the full suite, as CI does, rather than the default run, a smoke set')


def pytest_configure(config):
    # Before collection imports the test modules, whose classes ask helpers what is required.
    helpers.REQUIRED.update(config.getoption('require') or ())


def smoke_set_only(config: pytest.Config) -> bool:
    """Whether this run is the default run: no --full, and no test file, test, -k, -m or --lf choosing the tests."""
    # --lf is gone where the cache plugin is off (-p no:cacheprovider).
    chosen = config.option.keyword or config.option.markexpr or config.getoption(
        'lf', False)
    return not (config.getoption('full') or chosen or helpers.names_tests(config.args))


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if not smoke_set_only(config):
        return
    kept: list[pytest.Item] = []
    left_out: list[pytest.Item] = []
    for item in items:
        smoke = item.get_closest_marker('smoke') is not None
        keep = helpers.in_default_run(getattr(item, 'cls', None), smoke)
        (kept if keep else left_out).append(item)
    config.hook.pytest_deselected(items=left_out)
    items[:] = kept


def pytest_report_header(config):
    return _MODE if smoke_set_only(config) else None


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    # Also under -q and xdist, which show neither the header nor a deselected count.
    if smoke_set_only(config):
        terminalreporter.write_line(_MODE)


_MODE = 'The default run, a smoke set: --full runs every test, and naming or choosing tests runs all it chooses'


@pytest.fixture(autouse=True)
def no_job_left_running() -> Iterator[None]:
    """Fail a test that ends with a job still running, which the next test's jobs would start under."""
    yield
    node = events.current.get()
    events.current.set(None)
    if node is not None:
        pytest.fail(
            f'The test ended with the job "{node.title}" still running')
