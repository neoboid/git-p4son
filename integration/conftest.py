"""The integration fixtures: git-p4son installed in a venv, the seed, and a workspace per scenario and backend."""

import shutil
import subprocess
import sys
import venv
from collections.abc import Generator
from pathlib import Path

import pytest

from integration import seed as seed_history
from integration.harness import (USER, WINDOWS, Seed, Workspace, base_env, check_released, check_room_for_jj,
                                 remove_scenario)

REPO = Path(__file__).resolve().parent.parent
BACKENDS = ('git', 'jj')
_PASSED = pytest.StashKey[bool]()


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        'markers', 'backends(*names): run the scenario on these backends only')


def pytest_report_header() -> list[str]:
    versions = []
    for name, args in (('p4d', ['-V']), ('p4', ['-V']), ('git', ['--version']), ('jj', ['--version'])):
        path = shutil.which(name)
        out = subprocess.run([path, *args], capture_output=True,
                             text=True).stdout if path else 'not found'
        line = next((line for line in out.splitlines()
                    if line.startswith('Rev.')), out.strip().splitlines()[0])
        versions.append(f'{name}: {line}')
    return versions


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Leave out a scenario's runs on the backends its backends marker doesn't name."""
    kept: list[pytest.Item] = []
    left_out: list[pytest.Item] = []
    for item in items:
        marker = item.get_closest_marker('backends')
        callspec = getattr(item, 'callspec', None)
        backend = callspec.params.get('workspace') if callspec else None
        (left_out if marker and backend and backend not in marker.args else kept).append(item)
    if left_out:
        config.hook.pytest_deselected(items=left_out)
        items[:] = kept


@pytest.fixture(scope='session')
def bin_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A venv's scripts directory with the working tree's git-p4son installed, as a user installs it."""
    root = tmp_path_factory.mktemp('venv')
    venv.create(root)
    scripts = root / ('Scripts' if WINDOWS else 'bin')
    # A copy, so building the wheel leaves no build/ or egg-info in the working tree.
    source = tmp_path_factory.mktemp('source')
    for name in ('pyproject.toml', 'README.md', 'LICENSE', 'git_p4son'):
        copy = shutil.copytree if (REPO / name).is_dir() else shutil.copy2
        copy(REPO / name, source / name)
    python = scripts / ('python.exe' if WINDOWS else 'python')
    subprocess.run([sys.executable, '-m', 'pip', '--python', str(python), 'install', '-q',
                    '--disable-pip-version-check', str(source)], check=True)
    return scripts


@pytest.fixture(scope='session')
def seed(tmp_path_factory: pytest.TempPathFactory) -> Seed:
    """The seed server, built once per run."""
    return seed_history.build_into(tmp_path_factory.mktemp('seed'))


@pytest.fixture(params=BACKENDS)
def workspace(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory, seed: Seed,
              bin_dir: Path) -> Generator[Workspace, None, None]:
    """An empty workspace of the project on a copy of the seed, driven with the backend the parameter names.

    Its server root must be free after it, which fails on Windows while a p4d holds it; it is deleted if it passed."""
    # A short name rather than tmp_path's, which holds the test's, to leave room for jj's paths on Windows.
    scenario = tmp_path_factory.mktemp('s')
    ws = scenario / 'ws'
    check_room_for_jj(ws)
    server = seed.server.copy(scenario / 'root')
    env = server.open_client(ws, base_env(
        scenario / 'home', [bin_dir]), USER, 'ws', seed_history.PROJECT)
    workspace = Workspace(ws, env, request.param, server,
                          seed_history.PROJECT, dict(seed.changes), scenario)
    yield workspace
    workspace.release_files()
    check_released(server.root)
    if request.node.stash.get(_PASSED, False):
        remove_scenario(scenario)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Generator[None, pytest.TestReport,
                                                                                           pytest.TestReport]:
    report = yield
    if report.when == 'call':
        item.stash[_PASSED] = report.passed
    workspace = getattr(item, 'funcargs', {}).get('workspace')
    if report.failed and isinstance(workspace, Workspace):
        report.sections.append(
            ('scenario directory', str(workspace.dir.parent)))
        report.sections.append(
            ('commands run', '\n\n'.join(map(str, workspace.runs))))
    return report
