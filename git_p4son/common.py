"""Common utilities shared between git-p4son commands."""

import contextlib
import ntpath
import os
import posixpath
import queue
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import IO, Callable, Generic, Literal, Protocol, TypeVar, overload

from .log import log


def _command_env(cwd: str, extra: dict[str, str] | None) -> dict[str, str]:
    """Return os.environ plus extra, with PWD set to abspath(cwd), which 'p4 add' resolves paths against."""
    return {**os.environ, 'PWD': os.path.abspath(cwd), **(extra or {})}


class _PathModule(Protocol):
    """The parts of ntpath and posixpath that normalize_workspace_path uses."""

    sep: str

    def normpath(self, path: str) -> str: ...
    def normcase(self, s: str) -> str: ...
    def isabs(self, s: str) -> bool: ...
    def commonpath(self, paths: list[str]) -> str: ...
    def relpath(self, path: str, start: str) -> str: ...


def _path_module_for(*paths: str) -> _PathModule:
    """Choose a path module that matches the given path strings."""
    if any('\\' in path or re.match(r'^[A-Za-z]:', path) for path in paths):
        return ntpath
    return posixpath


def normalize_workspace_path(filename: str, workspace_dir: str,
                             allow_outside: bool = False) -> str | None:
    """Return filename as a workspace-relative slash path.

    Returns None for a path outside the workspace, unless allow_outside."""
    pathmod = _path_module_for(filename, workspace_dir)
    normalized_workspace = pathmod.normpath(workspace_dir)
    workspace_case = pathmod.normcase(normalized_workspace)
    normalized_filename = pathmod.normpath(filename)

    if pathmod.isabs(normalized_filename):
        try:
            common = pathmod.commonpath(
                [workspace_case, pathmod.normcase(normalized_filename)])
        except ValueError:
            common = None

        if common == workspace_case:
            normalized_filename = pathmod.relpath(
                normalized_filename, normalized_workspace)
        elif not allow_outside:
            return None

    if not allow_outside and normalized_filename.split(pathmod.sep)[0] == '..':
        return None

    return normalized_filename.replace('\\', '/')


def workspace_path(filepath: str, workspace_dir: str) -> str:
    """filepath as a slash path from the workspace root, which tells the same file however it is spelled."""
    return normalize_workspace_path(filepath, workspace_dir, allow_outside=True) or filepath


class CommandError(Exception):
    """Raised for logic/validation errors in commands."""

    def __init__(self, message: str, returncode: int = 1) -> None:
        super().__init__(message)
        self.returncode = returncode


class RevisionNotFoundError(CommandError):
    """Raised when a revision names no commit, or several."""


class RunError(CommandError):
    """Raised when a subprocess command fails."""

    def __init__(self, message: str, returncode: int = 1, stderr: list[str] | None = None) -> None:
        super().__init__(message, returncode)
        self.stderr = stderr or []


@contextlib.contextmanager
def restoring(restore: Callable[[], None], advice: Callable[['RunError'], str]) -> Iterator[None]:
    """Run restore after the body; a RunError from it adds advice's text as a note to the exception that propagates.

    The body's exception propagates; after a body that succeeded, the RunError does."""
    try:
        yield
    except BaseException as failure:
        try:
            restore()
        except RunError as error:
            failure.add_note(advice(error))
        raise
    try:
        restore()
    except RunError as error:
        error.add_note(advice(error))
        raise


Output = TypeVar('Output', list[str], bytes)


@dataclass
class RunResult(Generic[Output]):
    """A finished command's exit code and output, lines or bytes; elapsed is set by run_with_stream_output."""

    returncode: int
    stdout: Output
    stderr: Output
    elapsed: timedelta | None = None


def join_command_line(command: list[str]) -> str:
    return ''.join(f' "{c}"' if ' ' in c else f' {c}' for c in command)


@overload
def run(command: list[str], cwd: str = '.', dry_run: bool = False,
        input: str | None = None, env: dict[str, str] | None = None,
        text: Literal[True] = True, fail_on_returncode: bool = True
        ) -> RunResult[list[str]]: ...


@overload
def run(command: list[str], cwd: str = '.', dry_run: bool = False,
        input: str | bytes | None = None, env: dict[str, str] | None = None, *,
        text: Literal[False], fail_on_returncode: bool = True
        ) -> RunResult[bytes]: ...


# PROTOTYPE: per-command cache of git reads.
_PROTO_GIT = set(os.environ.get('PROTO_GIT', '').split(','))
_REF_CACHE: dict[object, object] = {}
_IMMUTABLE_CACHE: dict[object, object] = {}
PROTO_STATS = {'refs': 0, 'immutable': 0}
_HEX40 = re.compile(r'[0-9a-f]{40}(\.\.\.?[0-9a-f]{40})?')
_REF_READS = [
    ['git', 'rev-parse', 'HEAD'],
    ['git', 'config', '-z', '--get-regexp', r'^core\.autocrlf$'],
    ['git', 'rev-parse', '--absolute-git-dir'],
    ['git', 'symbolic-ref', '-q', 'HEAD'],
]


def proto_clear() -> None:
    _REF_CACHE.clear()
    _IMMUTABLE_CACHE.clear()


def _proto_kind(command: list[str]) -> str | None:
    if not command or command[0] != 'git' or len(command) < 2:
        return None
    if command in _REF_READS or command[1] == 'for-each-ref' or command[1:4] == ['rev-parse', '--verify', '--quiet']:
        return 'refs'
    if command[1] in ('log', 'merge-base', 'ls-tree', 'rev-list', 'diff'):
        revs = []
        for arg in command[2:]:
            if arg == '--':
                break
            if not arg.startswith('-'):
                revs.append(arg)
        if revs and all(_HEX40.fullmatch(r) for r in revs):
            return 'immutable'
    return None


_GIT_READS = {'rev-parse', 'log', 'diff', 'ls-files', 'ls-tree', 'cat-file', 'status', 'for-each-ref', 'merge-base',
              'rev-list', 'show', 'check-ignore', 'diff-index', 'diff-tree', 'var', 'version', '--version'}


def _proto_writes(command: list[str]) -> bool:
    if 'narrow' not in _PROTO_GIT:
        return True
    if command[0] == 'jj':
        return '--ignore-working-copy' not in command
    words = [w for w in command[1:] if not w.startswith('-')]
    # git -c key=value sub ...
    i = 1
    while i < len(command) and command[i] in ('-c', '-C'):
        i += 2
    sub = command[i] if i < len(command) else ''
    if sub == 'config':
        return not any(w.startswith('--get') for w in command)
    if sub == 'symbolic-ref':
        return len(words) > 2
    return sub not in _GIT_READS


def run(command: list[str], cwd: str = '.', dry_run: bool = False,
        input: str | bytes | None = None,
        env: dict[str, str] | None = None,
        text: bool = True,
        fail_on_returncode: bool = True
        ) -> RunResult[list[str]] | RunResult[bytes]:
    """Run a command and return a RunResult, raising on failure unless fail_on_returncode is False.

    Bytes input, only with text=False, goes to the command as it is."""
    kind = _proto_kind(
        command) if not dry_run and input is None and env is None else None
    if kind is not None and kind in _PROTO_GIT:
        cache = _REF_CACHE if kind == 'refs' else _IMMUTABLE_CACHE
        key = (tuple(command), os.path.realpath(cwd), text, fail_on_returncode)
        if key in cache:
            PROTO_STATS[kind] += 1
            return cache[key]  # type: ignore[return-value]
        result = _run(command, cwd, dry_run, input,
                      env, text, fail_on_returncode)
        cache[key] = result
        return result
    if command and command[0] in ('git', 'jj') and not dry_run and _proto_writes(command):
        _REF_CACHE.clear()
    return _run(command, cwd, dry_run, input, env, text, fail_on_returncode)


def _run(command: list[str], cwd: str, dry_run: bool,
         input: str | bytes | None,
         env: dict[str, str] | None,
         text: bool,
         fail_on_returncode: bool
         ) -> RunResult[list[str]] | RunResult[bytes]:
    use_spinner = input is None and not dry_run
    log.command(join_command_line(command),
                truncate_for_spinner=use_spinner)

    if dry_run:
        log.end_command()
        return RunResult(0, [], []) if text else RunResult(0, b'', b'')

    if input is not None:
        log.end_command()
        log.stdin(input if isinstance(input, str)
                  else input.decode('utf-8', 'replace'))
    else:
        log.start_spinner()

    command_env = _command_env(cwd, env)

    # Decode as UTF-8: git emits it, but Windows would decode with cp1252.
    try:
        result = subprocess.run(command,
                                cwd=cwd,
                                env=command_env,
                                capture_output=True,
                                text=text,
                                encoding='utf-8' if text else None,
                                errors='replace' if text else None,
                                input=input if text or not isinstance(input, str)
                                else input.encode('utf-8'))
    except OSError:
        # E.g. a missing executable: stop the spinner overwriting the error.
        log.stop_spinner()
        raise

    log.stop_spinner()
    log.command_result(result.returncode, result.stdout, result.stderr)

    if fail_on_returncode and result.returncode != 0:
        if text:
            stderr = result.stderr.splitlines()
        else:
            # Bytes mode: decode so the error still carries the reason.
            stderr = result.stderr.decode('utf-8', 'replace').splitlines()
        raise RunError(
            join_command_line(command),
            returncode=result.returncode,
            stderr=stderr,
        )

    if text:
        return RunResult(result.returncode, result.stdout.splitlines(),
                         result.stderr.splitlines())
    return RunResult(result.returncode, result.stdout, result.stderr)


def _read_lines(pipe: IO[str], index: int,
                output_queue: queue.SimpleQueue[tuple[int, str | None]]) -> None:
    """Queue (index, line) for each line of pipe, then (index, None) at its end."""
    for line in iter(pipe.readline, ''):
        output_queue.put((index, line.rstrip()))
    output_queue.put((index, None))


# Seconds a subprocess asked to stop gets to clean up before it is killed.
_STOP_TIMEOUT = 10.0
# Seconds a subprocess gets to act on the terminal's own Ctrl-C before git-p4son interrupts it too.
_INTERRUPT_GRACE = 2.0

if sys.platform == 'win32':
    # Only a Ctrl-Break can be sent to one process group, so the subprocess gets a group of its own. The console's
    # Ctrl-C no longer reaches it there.
    _STREAMED_CREATION_FLAGS = subprocess.CREATE_NEW_PROCESS_GROUP
    _INTERRUPT_SIGNAL = signal.CTRL_BREAK_EVENT
    _TERMINAL_INTERRUPTS_TOO = False
else:
    _STREAMED_CREATION_FLAGS = 0
    _INTERRUPT_SIGNAL = signal.SIGINT
    _TERMINAL_INTERRUPTS_TOO = True


def _exits_within(process: subprocess.Popen[str], seconds: float) -> bool:
    """Whether process exits within seconds."""
    deadline = time.monotonic() + seconds
    # Polled, as a Ctrl-C does not interrupt a wait on Windows, and on Python 3.11 one that lands in a timed wait
    # waits for the process to exit.
    while process.poll() is None:
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def _stop(process: subprocess.Popen[str], by_ctrl_c: bool) -> None:
    """Interrupt a subprocess so it cleans up, killing it if it does not exit in time, or at once on another Ctrl-C.

    by_ctrl_c says a Ctrl-C stops it, which the terminal sends the subprocess as well, except on Windows."""
    grace = _INTERRUPT_GRACE if by_ctrl_c and _TERMINAL_INTERRUPTS_TOO else 0.0
    try:
        if grace and _exits_within(process, grace):
            return
        process.send_signal(_INTERRUPT_SIGNAL)
        if _exits_within(process, _STOP_TIMEOUT - grace):
            return
        log.error('Subprocess did not stop in time. Killing it...')
    except OSError as error:
        log.error(
            f'Could not interrupt the subprocess ({error}). Killing it...')
    except KeyboardInterrupt:
        process.kill()
        raise
    process.kill()


def run_output_start(command: list[str], size: int, cwd: str = '.', input: str | None = None) -> RunResult[bytes]:
    """Run a command for at most the first size bytes of its output, ending it once they're read; its stderr comes
    with them, and its return code, 0 when it was ended."""
    _show_command(command)
    if input is not None:
        log.stdin(input)
    process = subprocess.Popen(command, cwd=cwd, env=_command_env(cwd, None), stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert process.stdin and process.stdout and process.stderr
    output: bytes | None = None
    try:
        process.stdin.write((input or '').encode('utf-8'))
        process.stdin.close()
        output = process.stdout.read(size)
    finally:
        # A short read means the command closed its output, and it ends on its own, maybe a moment later.
        ended = (output is None or len(output) ==
                 size) and process.poll() is None
        if ended:
            process.kill()
        process.stdout.close()
        stderr = process.stderr.read()
        process.wait()
    log.command_result(process.returncode, output or b'', stderr)
    return RunResult(0 if ended else process.returncode, output or b'', stderr)


def _show_command(command: list[str]) -> None:
    """Print command on a line of its own, before it writes to the terminal."""
    log.command(join_command_line(command))
    log.end_command()
    sys.stdout.flush()


def run_interactive(command: list[str], cwd: str = '.', env: dict[str, str] | None = None) -> RunResult[list[str]]:
    """Run a command on the terminal, its output shown as written and its prompts answered there, or logged as events.

    The result holds no output, only the return code."""
    _show_command(command)
    start = time.monotonic()
    if log.terminal.child_output_as_events:
        # No stdin, as nobody answers a question here: a tool that asks gets the end of input rather than waiting.
        with subprocess.Popen(command, cwd=cwd, env=_command_env(cwd, env), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, text=True, encoding='utf-8', errors='replace') as process:
            assert process.stdout is not None
            try:
                for line in process.stdout:
                    log.output(line.rstrip('\r\n'))
            except BaseException:
                process.kill()
                raise
        returncode = process.returncode
    else:
        returncode = subprocess.run(
            command, cwd=cwd, env=_command_env(cwd, env)).returncode
    elapsed = timedelta(seconds=time.monotonic() - start)
    log.command_result(returncode, [], [], elapsed)
    return RunResult(returncode, [], [], elapsed=elapsed)


def run_for_output(command: list[str], cwd: str) -> RunResult[list[str]]:
    """Run a command with its stderr on the terminal, returning its stdout lines; it may not prompt."""
    _show_command(command)
    result = subprocess.run(command, cwd=cwd, env=_command_env(cwd, None), stdout=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, text=True, encoding='utf-8', errors='replace')
    log.command_result(result.returncode, result.stdout.splitlines(), [])
    return RunResult(result.returncode, result.stdout.splitlines(), [])


def run_with_stream_output(command: list[str],
                           on_output: Callable[[str, IO[str]], None],
                           cwd: str = '.',
                           keep_stdout: bool = True) -> RunResult[list[str]]:
    """Run a command, passing each output line and its stream to on_output as it is written.

    An exception raised from on_output interrupts the command and propagates. Without keep_stdout,
    the result's stdout is empty; on_output still sees every line."""
    log.command(join_command_line(command),
                truncate_for_spinner=True)
    log.start_spinner()

    start = time.monotonic()

    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    collected = (stdout_lines if keep_stdout else None, stderr_lines)
    streams = (sys.stdout, sys.stderr)

    # UTF-8 as in run(); a decode error would silently kill the reader threads.
    try:
        process = subprocess.Popen(command,
                                   cwd=cwd,
                                   env=_command_env(cwd, None),
                                   stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE,
                                   text=True,
                                   encoding='utf-8',
                                   errors='replace',
                                   creationflags=_STREAMED_CREATION_FLAGS)
    except OSError:
        # E.g. a missing executable: stop the spinner overwriting the error.
        log.stop_spinner()
        raise

    with process:
        # Everything after Popen is in the try: on Windows only the handler below stops the subprocess on a Ctrl-C.
        try:
            # SimpleQueue, as a Ctrl-C in Queue.get's wait can leave it releasing a lock it no longer holds.
            output_queue = queue.SimpleQueue[tuple[int, str | None]]()
            for index, pipe in enumerate((process.stdout, process.stderr)):
                threading.Thread(target=_read_lines, args=(pipe, index, output_queue),
                                 daemon=True).start()

            # on_output runs here, not in the readers, so its exceptions and Ctrl-C reach the handlers below.
            open_pipes = 2
            while open_pipes:
                try:
                    # A timeout keeps Ctrl-C responsive on Windows.
                    index, line = output_queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                if line is None:
                    open_pipes -= 1
                    continue
                lines = collected[index]
                if lines is not None:
                    lines.append(line)
                on_output(line, streams[index])

            returncode = process.wait()

        except BaseException as error:
            # Ctrl-C or on_output raised: stop the subprocess rather than leave it running unobserved.
            log.stop_spinner()
            _stop(process, isinstance(error, KeyboardInterrupt))
            raise

    log.stop_spinner()

    elapsed = timedelta(seconds=time.monotonic() - start)
    log.command_result(returncode, stdout_lines, stderr_lines, elapsed)

    if returncode != 0:
        raise RunError(
            join_command_line(command),
            returncode=returncode,
            stderr=stderr_lines,
        )

    return RunResult(returncode, stdout_lines, stderr_lines, elapsed=elapsed)
