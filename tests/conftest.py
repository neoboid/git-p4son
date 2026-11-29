"""pytest's options for the tests."""

from tests import helpers


def pytest_addoption(parser):
    parser.addoption('--require', action='append', choices=helpers.TOOLS, metavar='TOOL',
                     help='Fail the tests that need TOOL when it is not installed, rather than skip them, as CI '
                     f'does; repeat for each. TOOL is one of {", ".join(helpers.TOOLS)}')


def pytest_configure(config):
    # Before collection imports the test modules, whose classes ask helpers what is required.
    helpers.REQUIRED.update(config.getoption('require') or ())
