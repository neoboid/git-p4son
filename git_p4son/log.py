"""Structured output: all user-facing output goes through the `log` singleton, but for a command's result.

Each call becomes an event in the tree of jobs (events.py), which the sinks render (render.py): the terminal, as text,
a tree or JSON lines, and the log file. A result, such as `alias show`'s changelist or `list-changes`' list, is
printed directly, so `log.quiet` leaves it."""

import contextlib
import threading
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, Literal

from .events import Tree
from .questions import Question
from .render import Color, FileLog, JsonLinesRenderer, TerminalRenderer, truncate_to_terminal_width

__all__ = ['Color', 'Log', 'log', 'plural']

_truncate_to_terminal_width = truncate_to_terminal_width

OutputMode = Literal['text', 'tree', 'json']
OUTPUT_MODES: tuple[OutputMode, ...] = ('text', 'tree', 'json')

# Lines of a command's captured output the log file keeps.
_KEPT_OUTPUT_LINES = 500


def plural(count: int, noun: str, plural_noun: str | None = None) -> str:
    """Return count with noun, pluralized unless count is one, e.g. "1 file" or "3 files"."""
    if count == 1:
        return f'{count} {noun}'
    return f'{count} {plural_noun or noun + "s"}'


def _kept(output: str | list[str] | bytes) -> list[str] | dict[str, int]:
    if isinstance(output, bytes):
        return {'bytes': len(output)}
    lines = output.splitlines() if isinstance(output, str) else output
    return lines[-_KEPT_OUTPUT_LINES:]


class Log:
    """The calls that turn into events, and the terminal and log file they go to."""

    def __init__(self) -> None:
        # Silences stdout, which shell completion reserves for candidates.
        self.quiet_mode: bool = False
        self.terminal: TerminalRenderer | JsonLinesRenderer = TerminalRenderer()
        self.file_log = FileLog()
        self.tree = Tree([self.terminal, self.file_log])

    @property
    def verbose_mode(self) -> bool:
        return isinstance(self.terminal, TerminalRenderer) and self.terminal.verbose

    @verbose_mode.setter
    def verbose_mode(self, verbose: bool) -> None:
        if isinstance(self.terminal, TerminalRenderer):
            self.terminal.verbose = verbose

    @property
    def _spinner_thread(self) -> threading.Thread | None:
        return self.terminal._spinner_thread if isinstance(self.terminal, TerminalRenderer) else None

    def set_output(self, mode: OutputMode) -> None:
        """Render the terminal's events as flat text, an indented tree or JSON lines."""
        verbose = self.verbose_mode
        self.terminal = JsonLinesRenderer(
        ) if mode == 'json' else TerminalRenderer(tree=mode == 'tree')
        self.verbose_mode = verbose
        self.tree.sinks = [self.terminal, self.file_log]

    def open_log_file(self, folder: str, command: str) -> None:
        """Write this run's events to a file in folder."""
        self.file_log.open(folder, command)

    def answer(self, question: Question) -> str | None:
        """The terminal's answer to question, at the current job's depth; None if it cannot ask, or input ended."""
        return self.terminal.answer(question, self.tree.depth())

    @contextlib.contextmanager
    def quiet(self, enabled: bool = True) -> Iterator[None]:
        """Silence the output in the block if enabled, then put back the mode it had."""
        previous = self.quiet_mode
        self.quiet_mode = previous or enabled
        try:
            yield
        finally:
            self.quiet_mode = previous

    def warning(self, text: str) -> None:
        """Log a [warn] status line."""
        self.tree.emit('status', self.quiet_mode, status='warn', text=text)

    def error(self, text: str, **data: Any) -> None:
        """Log an error, which goes to stderr even in quiet mode; data is for the frontends that read it."""
        self.tree.emit('error', self.quiet_mode, text=text, **data)

    def command(self, cmd: str, truncate_for_spinner: bool = False) -> None:
        """Log a subprocess command line, which stays open on a terminal for the spinner."""
        self.tree.emit('command', self.quiet_mode, line=cmd,
                       truncate=truncate_for_spinner)

    def command_result(self, returncode: int | None, stdout: str | list[str] | bytes, stderr: str | list[str] | bytes,
                       elapsed: timedelta | None = None) -> None:
        """Log what a command returned and printed, for the log file; the terminal shows none of it."""
        self.tree.emit('command_end', self.quiet_mode, returncode=returncode, stdout=_kept(stdout),
                       stderr=_kept(stderr), elapsed=None if elapsed is None else elapsed.total_seconds())

    def end_command(self) -> None:
        """Finish the command line (print newline)."""
        if not self.quiet_mode:
            self.terminal.close_command_line()

    def start_spinner(self) -> None:
        """Start the spinner at the end of the current command line."""
        if not self.quiet_mode:
            self.terminal.start_spinner()

    def stop_spinner(self) -> None:
        """Stop the spinner and reprint the clean command line, or end a command line left open without one."""
        self.terminal.close_command_line()

    def info(self, text: str) -> None:
        """Log an informational line."""
        self.tree.emit('info', self.quiet_mode, text=text)

    def output(self, line: str, stderr: bool = False) -> None:
        """Log a line of a child process's output as is."""
        self.tree.emit('output', self.quiet_mode, line=line, stderr=stderr)

    def stdin(self, text: str) -> None:
        """Log stdin input sent to a command, which the terminal shows only when verbose."""
        self.tree.emit('stdin', self.quiet_mode, text=text)

    def elapsed(self, duration: timedelta) -> None:
        """Log elapsed time."""
        self.tree.emit('elapsed', self.quiet_mode, duration=str(duration))

    def file_change(self, filename: str, change: str) -> None:
        """Log a file change ('add', 'delete', 'modify', 'move', 'untracked')."""
        self.tree.emit('file', self.quiet_mode, path=filename, change=change)


log = Log()
