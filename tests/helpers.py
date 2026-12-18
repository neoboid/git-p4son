"""Shared test helpers for git_p4son tests."""

import argparse
import atexit
import contextlib
import copy
import io
import itertools
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from collections.abc import Callable, Iterable, Iterator
from datetime import timedelta
from typing import IO, Any, TypeVar, cast, overload
from unittest import mock

from git_p4son import CONFIG_DIR
from git_p4son.backend import open_backend
from git_p4son.changelist_store import find_record, Record
from git_p4son.common import CommandError, RunError, RunResult
from git_p4son.config import config_path, ensure_config_dir, load_config
from git_p4son.toml_writer import format_toml
from git_p4son.jobs import Workspace, failure_report, in_workspace
from git_p4son.events import Sink
from git_p4son.log import log
from git_p4son.git import EOL_FOR_AUTOCRLF, format_sync_subject, get_autocrlf
from git_p4son.perforce import P4SyncPreviewFile


# Logs each run's arguments and cwd as a line of JSON next to the script, for _script_runs to read.
_LOGGING_SCRIPT = """import json, os, sys
log = os.path.splitext(os.path.abspath(__file__))[0] + '.jsonl'
with open(log, 'a', encoding='utf-8') as f:
    f.write(json.dumps({{'args': sys.argv[1:], 'cwd': os.getcwd()}}) + '\\n')
"""

# A review tool for the tests: it logs the run next to itself, then fails if it is run number fail_at.
_REVIEW_TOOL_SCRIPT = _LOGGING_SCRIPT + """with open(log, encoding='utf-8') as f:
    runs = len(f.readlines())
sys.exit(3 if runs == {fail_at} else 0)
"""

_SYNC_TARGET_SCRIPT = _LOGGING_SCRIPT + """sys.stdout.write({prints!r})
sys.stderr.write({stderr!r})
sys.exit({exit_code})
"""


@contextlib.contextmanager
def captured_output() -> Iterator[io.StringIO]:
    """Capture what is printed to stdout and stderr together; yields the StringIO it goes to."""
    with contextlib.redirect_stdout(io.StringIO()) as out, \
            contextlib.redirect_stderr(out):
        yield out


def stray_lines(output: str) -> list[str]:
    """The lines of output outside a step: a command after the step's [ok], or any line after its last status."""
    stray: list[str] = []
    steps: list[list[str]] = []
    for line in output.splitlines():
        if line.startswith('# '):
            steps.append([])
        elif steps:
            steps[-1].append(line)
    for lines in steps:
        last = max((i for i, line in enumerate(lines) if line.startswith(('[ok] ', '[warn] '))),
                   default=len(lines))
        first_ok = next((i for i, line in enumerate(lines)
                        if line.startswith('[ok] ')), len(lines))
        stray += [line for line in lines[first_ok + 1:last]
                  if line.startswith('> ')]
        stray += [line for line in lines[last + 1:] if line.strip()]
    return stray


@overload
def make_run_result(returncode: int = 0, stdout: list[str] | None = None,
                    stderr: list[str] | None = None,
                    elapsed: timedelta | None = None) -> RunResult[list[str]]: ...


@overload
def make_run_result(returncode: int = 0, *, stdout: bytes,
                    stderr: bytes | None = None,
                    elapsed: timedelta | None = None) -> RunResult[bytes]: ...


def make_run_result(returncode: int = 0, stdout: list[str] | bytes | None = None,
                    stderr: list[str] | bytes | None = None,
                    elapsed: timedelta | None = None) -> RunResult[Any]:
    """Build a RunResult for mocking run(), with lines or, like run(text=False), bytes."""
    empty: list[str] | bytes = b'' if isinstance(stdout, bytes) else []
    return RunResult(
        returncode=returncode,
        stdout=stdout if stdout is not None else empty,
        stderr=stderr if stderr is not None else empty,
        elapsed=elapsed,
    )


def preview_update(path: str) -> P4SyncPreviewFile:
    """Preview entry for a file p4 would update."""
    return P4SyncPreviewFile(mode='upd', filepath=path)


def cli_args(argv: list[str], **overrides: Any) -> argparse.Namespace:
    """Parse argv with the real parser, then set the workspace and overrides as run_command would.

    An override the command has no argument for raises AttributeError, so tests follow renames."""
    from git_p4son.git_backend import GitBackend
    from git_p4son.cli import create_parser, resolves_base
    args = create_parser().parse_args(argv)
    args.workspace_dir = '/ws'
    args.invocation_dir = None
    args.backend = None
    for name, value in overrides.items():
        if name not in ('workspace_dir', 'invocation_dir', 'backend') and not hasattr(args, name):
            raise AttributeError(f'{argv[0]} has no argument {name!r}')
        setattr(args, name, value)
    if args.invocation_dir is None:
        args.invocation_dir = args.workspace_dir
    if args.backend is None:
        args.backend = GitBackend(args.workspace_dir)
    if resolves_base(args):
        args.base_given = args.base_branch
        # The workspace may be fake, so git doesn't look the base up, as a commit or as a branch. Quiet, as the
        # command line resolves it under a heading of its own.
        with mock.patch('git_p4son.git_backend.resolve_commit'), \
                mock.patch.object(GitBackend, '_is_branch', return_value=False), log.quiet():
            args.base_branch = args.backend.resolve_base(args.base_branch)
    return args


def add_sink(test: unittest.TestCase, sink: Sink) -> None:
    """Send the run's events to sink too, until test ends."""
    log.tree.sinks.append(sink)
    # set_output swaps the list, so remove from the one in use then.
    test.addCleanup(lambda: log.tree.sinks.remove(sink))


def start_patch(test: unittest.TestCase, target: str, **kwargs: Any) -> Any:
    """Patch target until test ends; returns the mock."""
    patcher = mock.patch(target, **kwargs)
    mocked = patcher.start()
    test.addCleanup(patcher.stop)
    return mocked


def report(error: BaseException) -> str:
    """The failure's message and the notes the jobs it passed through added, as the run reports them, without the job
    stack, which job_stack gives."""
    return '\n'.join([str(error), *getattr(error, '__notes__', [])])


def job_stack(error: BaseException) -> list[str]:
    """The job stack the run reports for the failure: the titles of the jobs, outermost first, down to where it was
    raised."""
    return [entry['title'] for entry in failure_report(error)['stack']]


def patch_steps(test: unittest.TestCase, job_class: type[Any], on_step: Callable[[Any], None]) -> None:
    """Call on_step with each per-commit step of job_class before it runs, until test ends; it may raise to fail it."""
    real = job_class.run

    def run(job: Any) -> Any:
        if job.per_commit_step:
            on_step(job)
        return real(job)
    patcher = mock.patch.object(
        job_class, 'run', autospec=True, side_effect=run)
    patcher.start()
    test.addCleanup(patcher.stop)


def fail_steps(error: Exception, at: int | None = None) -> Callable[[Any], None]:
    """An on_step for patch_steps that raises error at step number at, counting from 1, or at every step."""
    calls: list[Any] = []

    def on_step(job: Any) -> None:
        calls.append(job)
        if at is None or len(calls) == at:
            raise error
    return on_step


_TestClass = TypeVar('_TestClass', bound=type[unittest.TestCase])

# Author dates a second apart, as git-p4son tells commits apart by them and tests commit faster than that.
_COMMIT_SECONDS = itertools.count(1_760_000_000)
_GitRepoTest = TypeVar('_GitRepoTest', bound='GitRepoTestCase')


# The programs some tests need, and the ones this run requires, which pytest's --require names (conftest.py).
TOOLS = ('jj', 'bash', 'zsh', 'pwsh')
REQUIRED: set[str] = set()


def requires(name: str) -> Callable[[_TestClass], _TestClass]:
    """Skip a test class when the program name is not installed, unless the run requires it, to fail instead.

    The class's required_tools attribute names the programs it needs, which in_default_run reads.
    """
    assert name in TOOLS

    def decorate(test_class: _TestClass) -> _TestClass:
        setattr(test_class, 'required_tools', frozenset(
            {*getattr(test_class, 'required_tools', ()), name}))
        if shutil.which(name) or name in REQUIRED:
            return test_class
        return unittest.skip(f'{name} is not installed')(test_class)
    return decorate


requires_jj = requires('jj')


def recorded(changelist: str, workspace_dir: str) -> Record:
    """The record an alias of changelist holds, failing the test if none does."""
    found = find_record(changelist, workspace_dir)
    assert found is not None, f'no alias of CL {changelist} holds a record'
    return found[1]


# A whitelist .gitignore with CRLF line endings, as Git for Windows checks it out, where git's check-ignore calls any
# folder ignored, also when matching with case.
CRLF_WHITELIST_GITIGNORE = (b'*\r\n!/Some/\r\n!/Some/Plugins/\r\n!/Some/Plugins/**/\r\n!/Some/Other/\r\n'
                            b'!/Some/Other/**/\r\n!*.txt\r\n!*.c\r\n!.gitignore\r\nThirdParty/\r\n\r\n')


def isolate_jj(test: unittest.TestCase, workspace_dir: str) -> None:
    """Give jj a fixed user and no user config for the rest of the test."""
    config = os.path.join(
        workspace_dir, '..', f'{os.path.basename(workspace_dir)}-jj.toml')
    open(config, 'w').close()
    test.addCleanup(os.remove, config)
    patcher = mock.patch.dict(os.environ, {'JJ_USER': 'Test', 'JJ_EMAIL': 'test@example.com',
                                           'JJ_CONFIG': config})
    patcher.start()
    test.addCleanup(patcher.stop)


def run_jj(workspace_dir: str, *args: str) -> str:
    """Run jj in workspace_dir and return its stripped stdout."""
    return subprocess.run(['jj', '--no-pager', '--color', 'never', *args], cwd=workspace_dir,
                          capture_output=True, text=True, check=True).stdout.strip()


def jj_tracked(workspace_dir: str) -> list[str]:
    """The files jj tracks in the working change, as slash paths, as jj prints native ones."""
    return [path.replace('\\', '/') for path in run_jj(workspace_dir, 'file', 'list').splitlines()]


def init_git_repo(path: str) -> None:
    """Make path a git repository on branch main, with a committer configured and no automatic maintenance."""
    subprocess.run(['git', 'init', '-q', '-b', 'main'], cwd=path, capture_output=True,
                   check=True)
    # No background maintenance after commits: it races with copying a built workspace.
    with open(os.path.join(path, '.git', 'config'), 'a', encoding='utf-8') as f:
        f.write('[user]\n\temail = test@example.com\n\tname = Test\n'
                '[maintenance]\n\tauto = false\n'
                '[gc]\n\tauto = 0\n')


# The workspaces build_workspace built, by the class defining it: (directory, the attributes it set).
_built_workspaces: dict[type, tuple[str, dict[str, Any]]] = {}


def save_config(workspace_dir: str, config: dict[str, dict[str, Any]]) -> None:
    """Merge config into the workspace's config.toml, rewriting the file, as a test's setup."""
    merged = load_config(workspace_dir)
    for section, values in config.items():
        merged.setdefault(section, {}).update(values)
    ensure_config_dir(workspace_dir)
    with open(config_path(workspace_dir), 'w', encoding='utf-8') as f:
        f.write(format_toml(merged))


class WorkspaceTestCase(unittest.TestCase):
    """A temporary workspace directory for each test, at self.ws.

    A subclass fills it in build_workspace, which runs once per class; each test starts from a copy."""

    # The backend run_command opens, as --backend would choose it; None follows core.backend.
    backend_name: str | None = None
    # The command line the backend's messages name.
    p4son_command = 'git p4son'

    def setUp(self) -> None:
        super().setUp()
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        # A command run's log file is in the workspace, which Windows can't delete while it is open.
        self.addCleanup(log.file_log.close)
        self.ws = tempdir.name
        built = self._built_workspace()
        if built is not None:
            built_dir, attributes = built
            shutil.copytree(built_dir, self.ws, symlinks=True,
                            dirs_exist_ok=True)
            for name, value in copy.deepcopy(attributes).items():
                setattr(self, name, value)
            self.adopt_workspace()

    def build_workspace(self) -> None:
        """Fill self.ws with what each test starts from; each test gets a copy of the attributes it sets."""

    def adopt_workspace(self) -> None:
        """Point what build_workspace set up at this test's copy of the workspace."""

    def _built_workspace(self) -> tuple[str, dict[str, Any]] | None:
        owner = next(c for c in type(self).__mro__
                     if 'build_workspace' in vars(c))
        if owner is WorkspaceTestCase:
            return None
        if owner not in _built_workspaces:
            tempdir = tempfile.TemporaryDirectory()
            atexit.register(tempdir.cleanup)
            # A test of its own, so the patches build_workspace starts end with the build.
            builder = type(self)(self._testMethodName)
            builder.ws = tempdir.name
            before = set(vars(builder))
            try:
                builder.build_workspace()
            finally:
                builder.doCleanups()
            _built_workspaces[owner] = (tempdir.name, {
                name: value for name, value in vars(builder).items()
                if name not in before})
        return _built_workspaces[owner]

    def write_file(self, rel_path: str, content: str = '') -> str:
        """Write a file under the workspace, creating its directories; returns its path."""
        path = os.path.join(self.ws, rel_path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write(content)
        return path

    def write_config(self, text: str) -> None:
        """Write the workspace's .git-p4son/config.toml, with the folder's .gitignore as git-p4son writes it."""
        ensure_config_dir(self.ws)
        self.write_file(os.path.join(CONFIG_DIR, 'config.toml'), text)

    def write_review_tool(self, name: str, fail_at: int | None = None, **keys: Any) -> None:
        """Configure review tool name, a script that logs each run's arguments and cwd, with new and update.

        keys replace the tool's command, new or update, or with None leave them out. With fail_at, the run with
        that number, from 1, exits with 3."""
        script = os.path.join(CONFIG_DIR, f'{name}.py')
        self.write_file(
            script, _REVIEW_TOOL_SCRIPT.format(fail_at=fail_at or 0))
        config = {'command': [sys.executable, script], 'new': ['create', '$(changelist)'],
                  'update': ['update', '$(changelist)'], **keys}
        save_config(self.ws, {'review-tool': {name: {key: value for key, value in config.items()
                                                     if value is not None}}})

    def review_tool_runs(self, name: str) -> list[dict[str, Any]]:
        """The arguments and cwd of each run of review tool name, in order."""
        return self._script_runs(name)

    def write_sync_target(self, name: str, prints: str, exit_code: int = 0, stderr: str = '',
                          command: list[str] | None = None) -> None:
        """Configure sync target name, a script that logs each run's arguments and cwd, prints and exits so.

        command replaces the command that runs the script."""
        script = os.path.join(CONFIG_DIR, f'target-{name}.py')
        self.write_file(script, _SYNC_TARGET_SCRIPT.format(
            prints=prints, stderr=stderr, exit_code=exit_code))
        targets = load_config(self.ws).get('sync', {}).get('targets', {})
        targets[name] = command or [sys.executable, script]
        save_config(self.ws, {'sync': {'targets': targets}})

    def sync_target_runs(self, name: str) -> list[dict[str, Any]]:
        """The arguments and cwd of each run of sync target name, in order."""
        return self._script_runs(f'target-{name}')

    def _script_runs(self, name: str) -> list[dict[str, Any]]:
        path = os.path.join(self.ws, CONFIG_DIR, f'{name}.jsonl')
        if not os.path.exists(path):
            return []
        with open(path, encoding='utf-8') as f:
            return [cast(dict[str, Any], json.loads(line)) for line in f]

    @contextlib.contextmanager
    def command_args(self, argv: list[str], **overrides: Any) -> Iterator[argparse.Namespace]:
        """Yield cli_args(argv, **overrides) for this workspace, with the backend open as run_command opens it."""
        from git_p4son.cli import create_parser
        snapshot = getattr(create_parser().parse_args(argv), 'snapshot', True)
        with open_backend(self.ws, self.backend_name, snapshot=snapshot) as backend, \
                in_workspace(Workspace(self.ws, backend)):
            yield cli_args(argv, workspace_dir=self.ws, backend=backend, **overrides)

    def run_command(self, command: Callable[[argparse.Namespace], int], argv: list[str],
                    **overrides: Any) -> str:
        """Run command with command_args(argv, **overrides); returns everything it printed."""
        from git_p4son.cli import check_clean_workspace
        with captured_output() as out, self.command_args(argv, **overrides) as args:
            check_clean_workspace(args)
            self.assertEqual(command(args), 0)
        return self.checked_steps(out.getvalue())

    def p4son(self, *argv: str, exit_code: int = 0) -> str:
        """Run git-p4son with argv as the command line would, expecting exit_code; returns everything it printed.

        If the command fails, what it printed is added to the failure."""
        from git_p4son.cli import create_parser, run_command
        try:
            with captured_output() as out, \
                    mock.patch('git_p4son.cli.get_workspace_dir', return_value=self.ws):
                self.assertEqual(run_command(
                    create_parser().parse_args(argv)), exit_code)
        except Exception as error:
            error.add_note(
                f'git p4son {" ".join(argv)} printed:\n{out.getvalue()}')
            raise
        return self.checked_steps(out.getvalue())

    def p4son_fails(self, *argv: str, message: str) -> str:
        """Run git-p4son with argv, expecting a CommandError matching message; returns everything it printed."""
        from git_p4son.cli import create_parser, run_command
        with captured_output() as out, \
                mock.patch('git_p4son.cli.get_workspace_dir', return_value=self.ws), \
                self.assertRaises(CommandError) as raised:
            run_command(create_parser().parse_args(argv))
        self.assertRegex(report(raised.exception), message)
        return self.checked_steps(out.getvalue())

    def command_fails(self, command: Callable[[argparse.Namespace], int], argv: list[str],
                      message: str) -> str:
        """Run command with command_args(argv), expecting a CommandError matching message; returns what it printed."""
        from git_p4son.cli import check_clean_workspace
        with captured_output() as out, self.assertRaises(CommandError) as raised, \
                self.command_args(argv) as args:
            check_clean_workspace(args)
            command(args)
        self.assertRegex(report(raised.exception), message)
        return self.checked_steps(out.getvalue())

    def checked_steps(self, output: str) -> str:
        """Fail if output logs a line outside a step, after its [ok] or its last status; returns output."""
        self.assertEqual(stray_lines(output), [],
                         f'lines logged outside a step in:\n{output}')
        return output


class GitRepoTestCase(WorkspaceTestCase):
    """A temporary git repository on branch main for each test, at self.ws."""

    def build_workspace(self) -> None:
        self.init_repo()

    def init_repo(self) -> None:
        """Make self.ws a git repository."""
        init_git_repo(self.ws)

    def git(self, *args: str, check: bool = True) -> str:
        """Run git in the repository and return its stripped stdout."""
        return subprocess.run(['git', *args], cwd=self.ws, capture_output=True,
                              text=True, check=check).stdout.strip()

    def commit_history(self, *commits: tuple[str, dict[str, str | None]]) -> list[str]:
        """Commit each (message, {path: content, or None to delete}) on top of HEAD; returns the new commits.

        One git fast-import writes them all, then the index and working tree are reset to the last. Their author dates
        are their positions, so two calls in one repository share dates, which a record takes for the same commit."""
        with open(os.path.join(self.ws, '.git', 'HEAD')) as f:
            ref = f.read().split()[-1]
        parent = self.git('rev-parse', '-q', '--verify', 'HEAD', check=False)
        stream: list[bytes] = []

        def data(text: str) -> None:
            encoded = text.encode()
            stream.append(b'data %d\n' % len(encoded) + encoded + b'\n')

        for mark, (message, files) in enumerate(commits, 1):
            stream.append(f'commit {ref}\nmark :{mark}\n'
                          f'committer Test <test@example.com> {mark} +0000\n'.encode())
            data(message)
            if mark == 1 and parent:
                stream.append(f'from {parent}\n'.encode())
            for path, content in files.items():
                # fast-import reads C-style quoted paths.
                quoted = '"' + path.replace('\\', '\\\\').replace('"', '\\"').replace(
                    '\t', '\\t').replace('\n', '\\n') + '"'
                if content is None:
                    stream.append(f'D {quoted}\n'.encode())
                else:
                    stream.append(f'M 100644 inline {quoted}\n'.encode())
                    data(content)
        with tempfile.TemporaryDirectory() as tempdir:
            marks = os.path.join(tempdir, 'marks')
            subprocess.run(['git', 'fast-import', '--quiet', f'--export-marks={marks}'],
                           cwd=self.ws, input=b''.join(stream), check=True)
            with open(marks) as f:
                commit_by_mark = dict(line.split() for line in f)
        self.git('reset', '-q', '--hard')
        return [commit_by_mark[f':{mark}'] for mark in range(1, len(commits) + 1)]

    def commit(self, message: str = 'test commit', date: str | None = None) -> None:
        """Stage everything and commit it, with date as the author date, else a second after the last one."""
        self.git('add', '-A')
        self.git('commit', '-q', '--allow-empty', '-m', message,
                 f'--date={date or f"@{next(_COMMIT_SECONDS)} +0000"}')

    def assert_at(self, branch: str, commit: str) -> None:
        """Assert HEAD is commit, on branch, or detached for an empty branch."""
        self.assertEqual(self.git('branch', '--show-current'), branch)
        self.assertEqual(self.git('rev-parse', 'HEAD'), commit)


# The refusal and the heading of the check that shelved files are at the latest revision.
OUT_OF_DATE = 'not at the latest revision'
CHECK_REVISIONS = '# Checking files are at the latest revision'

# What new makes of P4RepoTestCase.commit_feature: the description of its changelist 101 and the files it opens.
FEATURE_DESCRIPTION = ['Feature', '', 'Changes included:',
                       '1. Change a', '2. Replace b with c']
FEATURE_OPENED = {'a.txt': ('101', 'edit'), 'b.txt': (
    '101', 'delete'), 'c.txt': ('101', 'add')}


# p4's wildcard characters and their escapes, % first; kept apart from git-p4son's, as the fake checks those.
_P4_ESCAPES = (('%', '%25'), ('@', '%40'), ('#', '%23'), ('*', '%2A'))


def _p4_escape(path: str) -> str:
    """path with p4's wildcard characters escaped, as p4 prints depot paths."""
    for char, code in _P4_ESCAPES:
        path = path.replace(char, code)
    return path


def _p4_unescape(path: str) -> str:
    return re.sub('%([0-9A-Fa-f]{2})', lambda match: chr(int(match.group(1), 16)), path)


class _SyncStopped(Exception):
    """FakeP4's sync stopped partway, after printing lines, before next_path, whether it adds it, and its content."""

    def __init__(self, lines: list[str], next_path: str | None, adds_next: bool, next_content: str = '') -> None:
        super().__init__()
        self.lines = lines
        self.next_path = next_path
        self.adds_next = adds_next
        self.next_content = next_content


class FakeP4:
    """A scripted Perforce server for the p4 commands git-p4son runs.

    install() puts it in place of perforce.run and run_with_stream_output; an unscripted command fails the test.
    Depot paths are //<client>/<path>, mapped to <workspace>/<path>; a submitted change without files touched
    nothing in the client's view. opened maps paths to (changelist, action), moved each end of an opened move to the
    other,
    pending changelist numbers to their description lines, owners and clients those of another user or client to it,
    and shelved changelist numbers to {path: content}.
    Like run(), it carries out nothing on a dry run."""

    def __init__(self, workspace_dir: str, client: str = 'myclient', user: str = 'me',
                 options: str = 'noallwrite noclobber') -> None:
        self.ws = workspace_dir
        self.client = client
        self.user = user
        self.options = options
        self.port = 'ssl:perforce.example.com:1666'
        self.changes: dict[int, tuple[str, dict[str, str | None]]] = {}
        self.have = 0
        # Files synced to a change on their own, as by p4 sync @=change, ahead of have.
        self.picked: dict[str, int] = {}
        # Files an interrupted sync wrote, ahead of have and picked, with their new content or None for deleted.
        self.landed: dict[str, str | None] = {}
        # The files real syncs wrote or deleted, in order.
        self.transferred: list[str] = []
        # Set by interrupt_sync: the revision whose real sync stops, after how many files, what it raises then, and
        # whether it leaves p4's leftovers.
        self._interrupt: tuple[str, int, BaseException, bool] | None = None
        self.opened: dict[str, tuple[str, str]] = {}
        self.moved: dict[str, str] = {}
        self.moves_made: list[tuple[str, str]] = []
        self.pending: dict[str, list[str]] = {}
        self.owners: dict[str, str] = {}
        self.clients: dict[str, str] = {}
        # Paths p4 refuses to add, as for a .p4ignore match.
        self.ignored: set[str] = set()
        # Files p4 refused to replace under noclobber, which the have-list keeps at their earlier content.
        self.held: dict[str, str | None] = {}
        self.shelved: dict[str, dict[str, str | None]] = {}
        self.binary: set[str] = set()
        # Files of a +w type: p4 updates one it has even while it is writable, under noclobber, but adds none over a
        # writable file on disk.
        self.always_writable: set[str] = set()
        self.in_workspace = True
        self.calls: list[list[str]] = []

    def install(self, test: unittest.TestCase) -> None:
        start_patch(test, 'git_p4son.perforce.run', side_effect=self.run)
        start_patch(test, 'git_p4son.perforce.run_with_stream_output',
                    side_effect=self.stream)
        start_patch(test, 'git_p4son.perforce.run_output_start',
                    side_effect=self.output_start)

    def output_start(self, command: list[str], size: int, cwd: str = '.', input: str | None = None) -> RunResult[bytes]:
        """As run_output_start: run's bytes, cut to size."""
        result = cast(RunResult[bytes], self.run(
            command, cwd, input=input, text=False, fail_on_returncode=False))
        return RunResult(result.returncode, result.stdout[:size], result.stderr)

    def submit(self, change: int, files: dict[str, str | None], user: str = 'other') -> None:
        """Submit files ({path: content, or None to delete}) as change."""
        self.changes[change] = (user, files)

    def files_at(self, change: int) -> dict[str, str]:
        """The depot's {path: content} at change."""
        files: dict[str, str] = {}
        for number in sorted(c for c in self.changes if c <= change):
            for path, content in self.changes[number][1].items():
                if content is None:
                    files.pop(path, None)
                else:
                    files[path] = content
        return files

    def interrupt_sync(self, revision: str, after: int, error: BaseException | None = None,
                       leftovers: bool = False) -> None:
        """Stop the real sync to revision, such as @101 or @=101, once it has written after files, the have-list at
        exactly those, raising error, a Ctrl-C unless given.

        With leftovers, it leaves what a killed p4 does beside the next file: a tmp.<pid>.<hex>.<n> file, and the
        next file itself, partly written and not in the have-list, when the sync adds it."""
        self._interrupt = (
            revision, after, error or KeyboardInterrupt(), leftovers)

    def had(self) -> dict[str, str]:
        """The workspace's {path: content} as the have-list holds it."""
        files = self.files_at(self.have)
        overlay = {path: self.changes[change][1][path]
                   for path, change in self.picked.items()} | self.landed
        for path, content in (overlay | self.held).items():
            if content is None:
                files.pop(path, None)
            else:
                files[path] = content
        return files

    def sync_to(self, change: int) -> None:
        """Sync the workspace to change outside git-p4son, as the setup of a test."""
        self._apply(change, preview=False)

    def synced(self) -> list[str]:
        """The revisions synced for real, in order, such as @100 or @=101."""
        return ['@' + args[-1].rsplit('@', 1)[1] for args in self.calls
                if args[0] == 'sync' and '-n' not in args]

    def _local(self, path: str) -> str:
        return os.path.join(self.ws, *path.split('/'))

    def _noclobber(self) -> bool:
        return 'noclobber' in self.options.split()

    def _write(self, path: str, content: str) -> None:
        """Write a synced file, read-only unless of a +w type."""
        local = self._local(path)
        os.makedirs(os.path.dirname(local), exist_ok=True)
        if os.path.exists(local):
            os.chmod(local, stat.S_IRUSR | stat.S_IWUSR)
        with open(local, 'w') as f:
            f.write(content)
        if path not in self.always_writable:
            os.chmod(local, stat.S_IRUSR)

    def _leave_leftovers(self, path: str, adds: bool, content: str) -> None:
        """Leave a p4 temp file beside path, and path itself partly written, the first half of content, if the sync
        adds it."""
        local = self._local(path)
        os.makedirs(os.path.dirname(local), exist_ok=True)
        with open(os.path.join(os.path.dirname(local), 'tmp.4242.0x1f2e3d.1'), 'w') as f:
            f.write('part')
        if adds:
            with open(local, 'w') as f:
                f.write(content[:len(content) // 2])

    def _sync_have(self, paths: list[str], arguments: list[str]) -> tuple[list[str], list[str]]:
        """Write each file as its have revision holds it, as sync -f <file>#have does."""
        had = self.had()
        out: list[str] = []
        errors: list[str] = []
        for path, argument in zip(paths, arguments):
            if path not in had:
                errors.append(f'{argument} - file(s) not on client.')
                continue
            self._write(path, had[path])
            out.append(
                f'{self._depot(path)}#1 - refreshing {self._local(path)}')
        return out, errors

    def _depot(self, path: str) -> str:
        return f'//{self.client}/{_p4_escape(path)}'

    def run(self, command: list[str], cwd: str = '.', dry_run: bool = False,
            input: str | None = None, env: dict[str, str] | None = None,
            text: bool = True, fail_on_returncode: bool = True) -> RunResult[list[str]]:
        args = command[3:]
        if dry_run:
            return RunResult(0, [], [])
        self.calls.append(args)
        # A file list comes as -x -; the batched changes query sends depot paths, which aren't workspace files.
        file_list = next((i + 2 for i in range(len(args) - 1)
                         if args[i:i + 2] == ['-x', '-']), None)
        if file_list is not None and args[file_list] == 'changes':
            # Its lines are depot paths with revision ranges, which the changes query reads itself.
            file_list = None
        files, arg_errors = ([], []) if file_list is None else self._file_args(
            (input or '').splitlines(), raw=args[file_list] == 'add' and '-f' in args[file_list:])
        if arg_errors and fail_on_returncode:
            raise RunError(' '.join(command), returncode=1, stderr=arg_errors)
        stderr: list[str] = []
        if args[:3] == ['-ztag', 'client', '-o']:
            out = [f'... Client {self.client}', f'... Root {self.ws}',
                   f'... Options {self.options}', '... LineEnd local']
            if self.in_workspace:
                out.append('... Update 2026/01/01 00:00:00')
        elif args[:2] == ['-ztag', 'info']:
            out = [f'... userName {self.user}',
                   f'... clientName {self.client}']
        elif args == ['set', '-q', 'P4PORT']:
            out = [f'P4PORT={self.port}'] if self.port else []
        elif args[:2] == ['-ztag', 'users']:
            known = {u.lower(): u for u, _ in self.changes.values()}
            known[self.user.lower()] = self.user
            out = [f'... User {known[n.lower()]}' for n in args[2:]
                   if n.lower() in known]
        elif args[:5] == ['-ztag', 'changes', '-s', 'submitted', '-u']:
            start, end = (int(n.lstrip('@')) for n in args[6].split(','))
            out = self._changes(sorted((c for c in self.changes if start <= c <= end
                                        and self.changes[c][0] == args[5]), reverse=True))
        elif args[:4] == ['-ztag', '-x', '-', 'changes'] and args[4].startswith('-m'):
            out = []
            for line in (input or '').splitlines():
                at = line.rsplit('@', 1)[1] if '@' in line else None
                in_view = sorted((c for c, (_, files) in self.changes.items()
                                  if files and (at is None or c <= int(at))), reverse=True)
                out += self._changes(in_view[:int(args[4][2:])])
        elif args[:4] == ['-ztag', 'describe', '-s', '-m1']:
            out, stderr = self._describe(args[4])
        elif args[:2] == ['change', '-o']:
            out = self._spec(args[2])
        elif args[:2] == ['change', '-i']:
            out = [self._save_spec(input or '')]
        elif args[:4] == ['-ztag', 'fstat', '-Ro', '-e']:
            out = self._fstat_opened(
                p for p, (change, _) in self.opened.items() if change == args[4])
        elif args[:4] == ['-ztag', 'fstat', '-Ro', '-Op']:
            out = self._fstat_opened(self.opened)
        elif args[:5] == ['-x', '-', '-ztag', 'fstat', '-Ro']:
            out = self._fstat_opened(p for p in files if p in self.opened)
        elif args[:5] == ['-x', '-', '-ztag', 'fstat', '-Op']:
            out, stderr = self._fstat_revisions(files)
        elif args[:4] == ['-x', '-', '-ztag', 'fstat']:
            out = []
            for path in files:
                kind = ('binary' if path in self.binary else 'text') + \
                    ('+w' if path in self.always_writable else '')
                out += [f'... clientFile {self._local(path)}',
                        f'... headType {kind}', '']
        elif args[:4] == ['-x', '-', 'sync', '-f'] and (input or '').endswith('#have'):
            out, stderr = self._sync_have(files, (input or '').splitlines())
        elif args[:4] == ['-x', '-', 'print', '-q']:
            # p4 print -q of one file at a revision: its content, or an error for a file the revision lacks.
            line = (input or '').splitlines()[0]
            content = self.files_at(
                int(line.rsplit('@', 1)[1].lstrip('='))).get(files[0])
            # git-p4son runs it with text=False, so its output is bytes.
            printed = (RunResult(0, b'', f'{line} - no such file(s).\n'.encode()) if content is None
                       else RunResult(0, content.encode(), b''))
            return cast(RunResult[list[str]], printed)
        elif args[:4] == ['-x', '-', 'sync', '-n']:
            # Each line names a file and the revision to preview it at, which is the same for all.
            revision = (input or '').splitlines()[0].rsplit('@', 1)[1]
            lines, _ = self._apply(
                int(revision.lstrip('=')), preview=True, exact=revision.startswith('='))
            wanted = {self._local(path) for path in files}
            out = [line for line in lines if line.rsplit(' ', 1)[-1] in wanted]
        elif args[:4] == ['-x', '-', 'diff', '-se']:
            out, stderr = self._diff_have(files, (input or '').splitlines())
        elif args[:2] == ['-x', '-'] and args[2] in ('add', 'edit', 'delete'):
            out, stderr = self._open(files, args[2], args[-1])
        elif args[:3] == ['-x', '-', 'reopen']:
            out = []
            for path in files:
                self.opened[path] = (args[4], self.opened[path][1])
                out.append(
                    f'{self._depot(path)}#1 - reopened; change {args[4]}')
        elif args[:4] == ['-x', '-', 'revert', '-a']:
            out = self._revert_unchanged(files, args[-1], preview='-n' in args)
        elif args[:3] == ['-x', '-', 'revert']:
            out, stderr = self._revert(files, keep='-k' in args)
        elif args[:5] == ['-b', '2', '-x', '-', 'move']:
            out = []
            for old, new in zip(files[::2], files[1::2]):
                moved, refused = self._move(args[6], old, new)
                out += moved
                stderr += refused
        elif args[0] == 'shelve':
            change = args[-1]
            self.shelved[change] = {
                path: self._content(path) for path, (c, _) in self.opened.items()
                if c == change}
            out = [f'Change {change} files shelved.']
        else:
            raise AssertionError(f'unscripted p4 command: {args}')
        return RunResult(1 if arg_errors else 0, out, arg_errors + stderr)

    def _file_args(self, lines: list[str], raw: bool) -> tuple[list[str], list[str]]:
        """The files -x - names, and p4's errors for the lines it can't read; raw for add -f, which escapes itself."""
        files: list[str] = []
        errors: list[str] = []
        wildcards = '[' + ''.join(re.escape(char)
                                  for char, _ in _P4_ESCAPES[1:]) + ']|%(?![0-9A-Fa-f]{2})'
        for line in lines:
            if raw:
                files.append(self._rel(line))
                continue
            # A trailing @N, @=N or #N is the revision the argument asks for.
            path = re.sub('(@=?[0-9]+|#[0-9]+|#have)$', '', line)
            if re.search(wildcards, path):
                errors.append(
                    f'{line} - @, #, % and * in a file argument are revision and wildcard syntax.')
            else:
                # _rel decodes a depot path; a local one is decoded here.
                files.append(self._rel(path if path.startswith(
                    '//') else _p4_unescape(path)))
        return files, errors

    def _diff_have(self, files: list[str], arguments: list[str]) -> tuple[list[str], list[str]]:
        """As p4 diff -se: the files whose content isn't their have revision's, by local path, and an error naming
        the argument of each file the have-list lacks."""
        had = self.had()
        out: list[str] = []
        errors: list[str] = []
        for path, argument in zip(files, arguments):
            if path not in had:
                errors.append(f'{argument} - file(s) not on client.')
            elif os.path.exists(self._local(path)) and self._content(path) != had[path]:
                out.append(self._local(path))
        return out, errors

    def _changes(self, numbers: list[int]) -> list[str]:
        """The changes as p4 -ztag changes lists them."""
        return [line for number in numbers
                for line in (f'... change {number}', f'... user {self.changes[number][0]}', '')]

    def _rel(self, path: str) -> str:
        depot = f'//{self.client}/'
        if path.startswith(depot):
            return _p4_unescape(path[len(depot):])
        return os.path.relpath(os.path.join(self.ws, path),
                               self.ws).replace(os.sep, '/')

    def _content(self, path: str) -> str | None:
        local = self._local(path)
        if not os.path.exists(local):
            return None
        with open(local) as f:
            return f.read()

    def _fstat_opened(self, paths: Iterable[str]) -> list[str]:
        out = []
        for path in paths:
            change, action = self.opened[path]
            out += [f'... path {self._local(path)}', f'... depotFile {self._depot(path)}',
                    f'... action {action}', f'... change {change}']
            if path in self.moved:
                out.append(f'... movedFile {self._depot(self.moved[path])}')
            out.append('')
        return out

    def _move(self, change: str, old: str, new: str) -> tuple[list[str], list[str]]:
        """Move old, opened for edit, add or move/add, to new, as p4 move -k does: the client files stay as they are."""
        state = self.opened.get(old)
        if state is None or state[1] not in ('edit', 'add', 'move/add'):
            return [], [f'{self._depot(old)} - not opened for edit']
        if new in self.opened or new in self.had():
            return [], [f'{self._depot(new)} - can\'t move to an existing file']
        del self.opened[old]
        if state[1] == 'add':
            self.opened[new] = (change, 'add')
        else:
            # Moving the target of a move again moves the original file.
            source = self.moved.pop(old) if state[1] == 'move/add' else old
            self.opened[source] = (change, 'move/delete')
            self.opened[new] = (change, 'move/add')
            self.moved[source], self.moved[new] = new, source
        self.moves_made.append((old, new))
        return [f'{self._depot(new)}#1 - moved from {self._depot(old)}#1'], []

    def _revisions(self, path: str, change: int | None = None) -> list[int]:
        """The changes up to change, or all of them, that touched path, one per revision."""
        return sorted(c for c in self.changes
                      if (change is None or c <= change) and path in self.changes[c][1])

    def _fstat_revisions(self, paths: list[str]) -> tuple[list[str], list[str]]:
        """The have and head revisions of paths, as fstat -T haveRev,headRev,headAction prints them."""
        out: list[str] = []
        stderr: list[str] = []
        in_depot = self.had()
        for path in paths:
            head = self._revisions(path)
            if not head:
                if path in self.opened:
                    out += [f'... path {self._local(path)}', '']
                else:
                    stderr.append(f'{self._local(path)} - no such file(s).')
                continue
            deleted = self.changes[head[-1]][1][path] is None
            out += [f'... path {self._local(path)}', f'... headRev {len(head)}',
                    f'... headAction {"delete" if deleted else "edit"}']
            if path in in_depot:
                out.append(
                    f'... haveRev {len(self._revisions(path, self.picked.get(path, self.have)))}')
            out.append('')
        return out, stderr

    def _describe(self, change: str) -> tuple[list[str], list[str]]:
        """A changelist as p4 -ztag describe -s -m1 prints it, or the warning for one that doesn't exist."""
        if change in self.pending:
            return [f'... change {change}', f'... user {self.owners.get(change, self.user)}',
                    f'... client {self.clients.get(change, self.client)}', '... status pending'], []
        if int(change) in self.changes:
            return [f'... change {change}', f'... user {self.changes[int(change)][0]}',
                    '... status submitted'], []
        return [], [f'{change} - no such changelist.']

    def _spec(self, change: str) -> list[str]:
        """A pending changelist's spec, as p4 change -o prints it."""
        return ([f'Change:\t{change}', '', f'Client:\t{self.client}', '',
                 f'User:\t{self.user}', '', 'Status:\tpending', '',
                 'Description:']
                + [f'\t{line}' for line in self.pending[change]]
                + ['', 'Files:']
                + [f'\t{self._depot(p)}\t# {a}' for p, (c, a) in self.opened.items()
                   if c == change])

    def _save_spec(self, spec: str) -> str:
        """Create or update a pending changelist from a spec; returns p4's message."""
        lines = spec.splitlines()
        change = next(line.split()[-1] for line in lines
                      if line.startswith('Change:'))
        start = lines.index('Description:') + 1
        description = []
        for line in lines[start:]:
            if not line.startswith('\t'):
                break
            description.append(line[1:])
        if change == 'new':
            change = str(max([*self.changes, *map(int, self.pending), 0]) + 1)
            self.pending[change] = description
            return f'Change {change} created.'
        self.pending[change] = description
        return f'Change {change} updated.'

    def _open(self, paths: list[str], action: str, change: str) -> tuple[list[str], list[str]]:
        """Open paths for action in change; returns (stdout, stderr) as p4 prints them."""
        out: list[str] = []
        stderr: list[str] = []
        in_depot = self.had()
        for path in paths:
            if action == 'add' and path in self.ignored:
                # p4 prints "opened for add" before refusing the file.
                out.append(f'{self._depot(path)}#1 - opened for add')
                stderr.append(
                    f"{self._local(path)} - ignored file can't be added.")
                continue
            if (action == 'add') == (path in in_depot):
                stderr.append(f'{self._depot(path)} - can\'t {action} '
                              + ('existing file' if action == 'add' else '(not in depot)'))
                continue
            self.opened[path] = (change, action)
            local = self._local(path)
            if action in ('edit', 'delete') and os.path.exists(local):
                os.chmod(local, stat.S_IRUSR | stat.S_IWUSR)
                if action == 'delete':
                    os.remove(local)
            out.append(f'{self._depot(path)}#1 - opened for {action}')
        return out, stderr

    def _revert(self, paths: list[str], keep: bool = False) -> tuple[list[str], list[str]]:
        """Revert paths, writing the have revision to disk for the ones in the depot unless keep; returns (stdout,
        stderr) as p4 prints them.

        Reverting the target of a move reverts its source too, and without keep removes the target from disk, as an add
        it was. The source of a move is refused unless its target is reverted with it."""
        out: list[str] = []
        stderr: list[str] = []
        in_depot = self.had()
        refused = [p for p in paths if self.opened.get(p, ('', ''))[1] == 'move/delete'
                   and self.moved[p] not in paths]
        stderr += [f'{self._depot(p)}#1 - has been moved, not reverted' for p in refused]
        paths = list(dict.fromkeys(
            [*(p for p in paths if p not in refused),
             *(self.moved[p] for p in paths if p in self.moved and p not in refused)]))
        for path in paths:
            _, action = self.opened.pop(path)
            self.moved.pop(path, None)
            local = self._local(path)
            if not keep and action == 'move/add' and os.path.exists(local):
                os.chmod(local, stat.S_IRUSR | stat.S_IWUSR)
                os.remove(local)
            elif not keep and path in in_depot:
                if os.path.exists(local):
                    os.chmod(local, stat.S_IRUSR | stat.S_IWUSR)
                with open(local, 'w') as f:
                    f.write(in_depot[path])
                os.chmod(local, stat.S_IRUSR)
            out.append(f'{self._depot(path)}#1 - was {action}, reverted')
        return out, stderr

    def _revert_unchanged(self, paths: list[str], change: str, preview: bool) -> list[str]:
        """Revert the edits matching the depot and the adds missing on disk, as revert -a does."""
        in_depot = self.had()
        unchanged = []
        for path in paths:
            opened_change, action = self.opened.get(path, (None, None))
            if opened_change != change:
                continue
            if (action == 'edit' and self._content(path) == in_depot[path]
                    or action == 'add' and self._content(path) is None):
                unchanged.append(path)
        if preview:
            return [f'{self._depot(p)}#1 - was {self.opened[p][1]}, reverted'
                    for p in unchanged]
        return self._revert(unchanged)[0]

    def stream(self, command: list[str], on_output: Callable[[str, IO[str]], None],
               cwd: str = '.', keep_stdout: bool = True) -> RunResult[list[str]]:
        args = command[3:]
        self.calls.append(args)
        if args[0] != 'sync':
            raise AssertionError(f'unscripted streamed p4 command: {args}')
        revision = args[-1].rsplit('@', 1)[1]
        interrupt = self._interrupt
        if '-n' in args or interrupt is None or interrupt[0] != '@' + revision:
            interrupt = None
        try:
            lines, refused = self._apply(int(revision.lstrip('=')), preview='-n' in args,
                                         exact=revision.startswith('='),
                                         stop_after=interrupt[1] if interrupt else None)
        except _SyncStopped as stopped:
            assert interrupt is not None
            self._interrupt = None
            for line in stopped.lines:
                on_output(line, sys.stdout)
            if interrupt[3] and stopped.next_path is not None:
                self._leave_leftovers(
                    stopped.next_path, stopped.adds_next, stopped.next_content)
            raise interrupt[2] from None
        # As p4 prints them: progress on stdout, clobber refusals on stderr.
        for line in lines:
            on_output(line, sys.stdout)
        for line in refused:
            on_output(line, sys.stderr)
        if refused:
            raise RunError(' '.join(command), returncode=1, stderr=refused)
        return RunResult(0, lines if keep_stdout else [], [])

    def _apply(self, change: int, preview: bool, exact: bool = False,
               stop_after: int | None = None) -> tuple[list[str], list[str]]:
        """Sync the workspace from the have-list to change, or with exact only change's own files to it; returns
        (output lines, clobber refusals).

        With stop_after, raises _SyncStopped once that many files are written, which the have-list then holds."""
        before = self.had()
        written: list[str] = []
        if exact:
            after = dict(before)
            for path, content in self.changes[change][1].items():
                if content is None:
                    after.pop(path, None)
                else:
                    after[path] = content
        else:
            after = self.files_at(change)
        lines: list[str] = []
        refused: list[str] = []
        for path in sorted(set(before) | set(after)):
            if before.get(path) == after.get(path):
                continue
            local = self._local(path)
            if path not in after:
                what = 'deleted as'
            elif path in before:
                what = 'updating'
            else:
                what = 'added as'
            writable = os.path.exists(local) and os.stat(
                local).st_mode & stat.S_IWUSR
            if (not preview and writable and self._noclobber()
                    and not (path in self.always_writable and path in before)):
                refused.append(f"Can't clobber writable file {local}")
                # p4 keeps the refused file at its have revision, so a later sync refuses it again.
                self.held[path] = before.get(path)
                continue
            lines.append(f'{self._depot(path)}#1 - {what} {local}')
            if preview:
                continue
            self.held.pop(path, None)
            if path not in after:
                if os.path.exists(local):
                    os.chmod(local, stat.S_IRUSR | stat.S_IWUSR)
                    os.remove(local)
            else:
                self._write(path, after[path])
            written.append(path)
            self.transferred.append(path)
            if len(written) == stop_after:
                self.landed.update((path, after.get(path)) for path in written)
                next_path = next((p for p in sorted(set(before) | set(after))
                                  if p > path and before.get(p) != after.get(p)), None)
                raise _SyncStopped(lines, next_path, next_path is not None and next_path not in before,
                                   after.get(next_path) or '' if next_path is not None else '')
        if not preview and exact:
            self.picked.update(dict.fromkeys(self.changes[change][1], change))
            for path in self.changes[change][1]:
                self.landed.pop(path, None)
        elif not preview:
            self.have = change
            self.picked.clear()
            self.landed.clear()
        if exact and not self.changes[change][1]:
            # p4 says so, with exit code 0, for a changelist with no files in the client view.
            lines.append(f'//{self.client}/...@={change} - no such file(s).')
        elif not lines and not refused:
            at = '@=' if exact else '@'
            lines.append(
                f'//{self.client}/...{at}{change} - file(s) up-to-date.')
        return lines, refused


class P4RepoTestCase(GitRepoTestCase):
    """A git repository in the workspace of a scripted Perforce depot, at self.p4.

    The depot has CL 100 (a.txt, b.txt), which the workspace is synced to and main has committed."""

    def build_workspace(self) -> None:
        super().build_workspace()
        self.p4 = FakeP4(self.ws)
        self.p4.install(self)
        self.commit_sync(100, {'a.txt': 'a1\n', 'b.txt': 'b1\n'})

    def commit_sync(self, change: int, files: dict[str, str | None]) -> None:
        """Submit files as change, sync the workspace to it and commit the sync, as sync would."""
        self.p4.submit(change, files)
        self.p4.sync_to(change)
        self.commit(format_sync_subject('//myclient', change))

    def commit_sync_on_main(self, change: int, files: dict[str, str | None]) -> None:
        """commit_sync on main, then return to the branch it was run from."""
        branch = self.git('branch', '--show-current')
        self.git('switch', '-q', 'main')
        self.commit_sync(change, files)
        self.git('switch', '-q', branch)

    def sync_progress_file(self) -> dict[str, Any] | None:
        """The sync progress file as its TOML reads, None when there is none."""
        path = os.path.join(self.ws, CONFIG_DIR, 'sync-progress.toml')
        if not os.path.exists(path):
            return None
        with open(path, 'rb') as f:
            return tomllib.load(f)

    def interrupted_sync(self, *argv: str) -> dict[str, Any]:
        """Run git p4son sync with argv, a Ctrl-C expected to stop it; the sync progress file it left."""
        from git_p4son.sync import sync_command
        with self.assertRaises(KeyboardInterrupt):
            self.run_command(sync_command, ['sync', *argv])
        progress = self.sync_progress_file()
        assert progress is not None, 'the interrupted sync left no sync progress'
        return progress

    def shelves(self) -> list[list[str]]:
        """The p4 shelve calls made so far."""
        return [call for call in self.p4.calls if call[0] == 'shelve']

    def adopt_workspace(self) -> None:
        super().adopt_workspace()
        self.p4.ws = self.ws
        self.p4.calls.clear()
        self.p4.install(self)

    def commit_feature(self) -> None:
        """On branch feature, commit an edit of a.txt, then the delete of b.txt and the add of c.txt."""
        self.git('switch', '-q', '-c', 'feature')
        self.edit('a.txt', 'a2\n')
        self.commit('Change a')
        self.replace_b_with_c()
        self.commit('Replace b with c')

    def move(self, old: str, new: str, content: str | None = None) -> None:
        """Rename old to new as the user would, with new content if given."""
        local = os.path.join(self.ws, *old.split('/'))
        # Synced files are read-only, which some file systems won't rename.
        os.chmod(local, stat.S_IRUSR | stat.S_IWUSR)
        target = os.path.join(self.ws, *new.split('/'))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        os.rename(local, target)
        if content is not None:
            self.edit(new, content)

    def replace_b_with_c(self) -> None:
        """Delete b.txt and add c.txt."""
        # Synced files are read-only, and Windows refuses to delete a read-only file.
        os.chmod(os.path.join(self.ws, 'b.txt'), stat.S_IRUSR | stat.S_IWUSR)
        os.remove(os.path.join(self.ws, 'b.txt'))
        self.write_file('c.txt', 'c1\n')

    def hook(self, name: str, body: str, *arguments: str) -> None:
        """Add a Python script with body, given arguments, to hook name's commands in [hooks]."""
        commands = load_config(self.ws).get('hooks', {}).get(name, [])
        path = os.path.join(CONFIG_DIR, f'{name}-{len(commands) + 1}.py')
        self.write_file(path, body)
        save_config(self.ws, {'hooks': {
                    name: [*commands, [sys.executable, path, *arguments]]}})

    def p4son_stopped_in_post_sync_hooks(self, *argv: str, error: BaseException = KeyboardInterrupt(),
                                         message: str = 'post-sync hooks interrupted') -> str:
        """Run git-p4son with two post-sync hooks and error raised in the first, which ends them; what it printed."""
        for _ in range(2):
            self.hook('post-sync', 'pass\n')
        with mock.patch('git_p4son.hooks.command_line', side_effect=error) as first_hook:
            out = self.p4son(*argv, exit_code=1)
        first_hook.assert_called_once()
        self.assertIn(message, out)
        self.assertNotIn('as Perforce left them', out)
        return out

    def read(self, path: str) -> str:
        with open(os.path.join(self.ws, path)) as f:
            return f.read()

    def edit(self, path: str, content: str) -> None:
        """Change a file as the user would, making it writable first."""
        local = os.path.join(self.ws, path)
        if os.path.exists(local):
            os.chmod(local, stat.S_IRUSR | stat.S_IWUSR)
        self.write_file(path, content)


# A pending changelist spec as p4 change -o prints it.
SAMPLE_SPEC = """\
# A Perforce Change Specification.
Change:\t12345

Client:\tmyclient

User:\tmyuser

Status:\tpending

Description:
\tFix the login bug
\t1. Add validation
\t2. Fix redirect

Files:
\t//depot/src/login.py\t# edit
"""

SAMPLE_SPEC_NO_COMMITS = """\
Change:\tnew

Description:
\tJust a message

Files:
"""


class JjTestCase(GitRepoTestCase):
    """A git repository that is also a colocated jj workspace, with its commands run on jj; mixed in before tests.

    Skipped without jj, once requires_jj or on_jj applies."""

    backend_name = 'jj'
    p4son_command = 'jj p4son'

    def init_repo(self) -> None:
        super().init_repo()
        isolate_jj(self, self.ws)
        run_jj(self.ws, 'git', 'init', '--colocate')
        # Git for Windows sets core.autocrlf, so jj has to convert line endings as git does to agree with its commits.
        eol_conversion = EOL_FOR_AUTOCRLF[get_autocrlf(self.ws)]
        if eol_conversion != 'none':
            run_jj(self.ws, 'config', 'set', '--repo',
                   'working-copy.eol-conversion', eol_conversion)

    def setUp(self) -> None:
        super().setUp()
        isolate_jj(self, self.ws)

    def jj(self, *args: str) -> str:
        """Run jj in the workspace and return its stripped stdout."""
        return run_jj(self.ws, *args)

    def assert_at(self, branch: str, commit: str) -> None:
        """Assert git's HEAD is commit, where jj keeps it detached at the working change's parent, as branch is."""
        self.assertEqual(self.git('rev-parse', 'HEAD'), commit)
        if branch:
            self.assertEqual(self.git('rev-parse', branch), commit)


def on_jj(test_class: type[_GitRepoTest], skip: dict[str, str] | None = None) -> type[_GitRepoTest]:
    """A copy of test_class run as a JjTestCase, skipped without jj; skip maps git-only tests to the reason."""

    def build_workspace(self: _GitRepoTest) -> None:
        # Defined here, so the copy builds and caches a workspace of its own.
        test_class.build_workspace(self)

    def skipped(reason: str) -> Callable[[_GitRepoTest], None]:
        return unittest.skip(reason)(lambda self: None)

    # type() builds the class, as a class statement can't take test_class as its base for mypy.
    copy = cast(type[_GitRepoTest], type(f'{test_class.__name__}OnJj', (JjTestCase, test_class), {
        'build_workspace': build_workspace, '__module__': test_class.__module__,
        **{name: skipped(reason) for name, reason in (skip or {}).items()}}))
    return requires_jj(copy)


def in_default_run(test_class: type | None, smoke: bool) -> bool:
    """Whether a test runs without --full: none that needs jj or a shell, a command test only when marked smoke."""
    if test_class is None:
        return True
    if getattr(test_class, 'required_tools', ()):
        return False
    return smoke or not issubclass(test_class, P4RepoTestCase)


def names_tests(args: list[str]) -> bool:
    """Whether a pytest run names a test file or a test, which it then runs whatever the default run leaves out."""
    return any('::' in arg or os.path.isfile(arg) for arg in args)
