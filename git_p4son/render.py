"""The sinks that render the event stream: the terminal as flat text or an indented tree, JSON lines, a log file."""

import contextlib
import json
import os
import shutil
import sys
import threading
from datetime import datetime
from typing import Any, Protocol, TextIO

from .events import Event
from .prompt import prompt_choice, prompt_menu, prompt_numbered
from .questions import Question

_HEADING_PREFIX = '#'

_GREEN = '\033[32m'
_YELLOW = '\033[33m'
_CYAN = '\033[36m'
_MAGENTA = '\033[35m'
_RED = '\033[31m'
_ORANGE = '\033[38;5;208m'
_RESET = '\033[0m'
_CLEAR_TO_EOL = '\033[K'


class Color:
    """Semantic color assignments."""
    HEADING = _MAGENTA
    COMMAND = _CYAN
    SUCCESS = _GREEN
    ERROR = _RED
    WARNING = _ORANGE
    ADD = _GREEN
    DELETE = _RED
    MODIFY = _YELLOW
    UNTRACKED = _ORANGE


def _is_tty(stream: TextIO) -> bool:
    """Return True if the stream is an interactive terminal."""
    return hasattr(stream, 'isatty') and stream.isatty()


def _color(text: str, color: str, stream: TextIO) -> str:
    """Wrap text in ANSI color codes if the stream supports color."""
    if _is_tty(stream):
        return f'{color}{text}{_RESET}'
    return text


def _color_status(status: str, color: str, stream: TextIO) -> str:
    """Format status, colored if the stream supports color."""
    return f'[{_color(status, color, stream)}]'


def truncate_to_terminal_width(line: str) -> str:
    """Return line shortened to one terminal row if needed."""
    width = shutil.get_terminal_size(fallback=(120, 20)).columns
    # Leave room for the spinner character appended by _spin.
    max_len = max(20, width - 2)
    if len(line) <= max_len:
        return line

    placeholder = ' ... '
    keep = max_len - len(placeholder)
    prefix_len = keep // 2
    suffix_len = keep - prefix_len
    return f'{line[:prefix_len]}{placeholder}{line[-suffix_len:]}'


_SPINNER_CHARS = '|/-\\'
_SPINNER_INTERVAL = 0.1  # seconds between frames

_STATUS_COLORS = {'ok': Color.SUCCESS, 'warn': Color.WARNING}
_FILE_PREFIXES = {
    'add': ('+', Color.ADD),
    'delete': ('-', Color.DELETE),
    'modify': ('~', Color.MODIFY),
    'move': ('>', Color.MODIFY),
    'untracked': ('?', Color.UNTRACKED),
}


class TerminalRenderer:
    """Draws the events for a person: flat, as git-p4son always has, or as a tree indented by depth.

    Flat output shows no root job, and a job that started others gets a heading of its own for its result."""

    def __init__(self, tree: bool = False) -> None:
        self.tree = tree
        self.verbose = False
        self.child_output_as_events = False
        self._heading_count = 0
        self._command_line_open = False
        self._spinner_thread: threading.Thread | None = None
        self._spinner_stop = threading.Event()
        self._spinner_line = ''
        self._spinner_final_line = ''
        self._jobs: dict[int, str] = {}
        self._parents: set[int] = set()
        # The jobs whose next line follows the lines of a job they started, set apart in a tree.
        self._after_child: set[int] = set()
        self._last_was_heading = False
        self._root: int | None = None
        self._root_title = ''
        # The command's own job's result, and the run's warnings with their jobs' titles, for the run's report.
        self._result: tuple[str, str] | None = None
        self._warnings: list[tuple[str, str]] = []
        self._done: list[tuple[str, list[dict[str, Any]]]] = []
        # The items jobs still running showed for the run's report, by job.
        self._shown: dict[int, list[dict[str, Any]]] = {}

    def handle(self, event: Event) -> None:
        if event.kind != 'job_start':
            self._last_was_heading = False
        if event.kind == 'error':
            self._error(event.data['text'], event.quiet)
            return
        if event.kind == 'job_end' and 'failure' in event.data:
            # The failure that ended the run, which goes to stderr even in quiet mode.
            if not event.quiet:
                self.close_command_line()
            self._jobs.pop(event.job, None)
            self._failure_report(event.data['failure'], event.quiet)
            return
        if event.quiet or event.kind in ('command_end', 'violation', 'workspace'):
            return
        self.close_command_line()
        pad = self._pad(event.depth)
        data = event.data
        if event.kind == 'job_start':
            self._job_start(event)
        elif event.kind == 'job_end':
            self._job_end(event, pad)
            self._after_child.discard(event.job)
            if event.parent is not None:
                self._after_child.add(event.parent)
        elif event.kind == 'item':
            if data['report']:
                self._shown.setdefault(event.job, []).append(data['item'])
            self._apart(event.job)
            self._items([data['item']], pad, sys.stdout)
        elif event.kind == 'status':
            if data['status'] == 'warn':
                self._warnings.append(
                    (self._jobs.get(event.job, ''), data['text']))
            self._apart(event.job)
            self._status(data['status'], data['text'], pad)
        elif event.kind == 'command':
            self._command(pad + f'> {data["line"]}', data['truncate'])
        elif event.kind == 'info':
            self._apart(event.job)
            for line in data['text'].splitlines() or ['']:
                print(pad + line)
        elif event.kind == 'result':
            for line in data['lines']:
                print(line)
        elif event.kind == 'output':
            if data['stderr']:
                sys.stdout.flush()
            print(pad + data['line'],
                  file=sys.stderr if data['stderr'] else sys.stdout)
        elif event.kind == 'stdin':
            if self.verbose:
                print(pad + 'stdin:')
                for line in data['text'].splitlines():
                    print(f'{pad}  {line}')
        elif event.kind == 'elapsed':
            print(f'{pad}elapsed: {data["duration"]}')
        elif event.kind == 'answer' and data['source'] in ('given', 'default'):
            print(f'{pad}{data["text"]} {data["answer"]} ({data["source"]})')

    def answer(self, question: Question, depth: int) -> str | None:
        """Ask question on the terminal, under what it is about; None at the end of input."""
        self.close_command_line()
        self._last_was_heading = False
        pad = self._pad(depth)
        if question.about or question.descriptions:
            print()
        for line in question.about:
            print(pad + line)
        if question.descriptions:
            return prompt_menu(question.text, list(zip(question.options, question.descriptions)), question.default,
                               pad)
        if question.numbered:
            return prompt_numbered(question.text, list(question.options), pad)
        return prompt_choice(question.text, list(question.options), question.default, pad)

    def _job_start(self, event: Event) -> None:
        root = bool(event.data.get('root'))
        self._jobs[event.job] = event.data['title']
        if root:
            self._root, self._root_title = event.job, event.data['title']
            self._result, self._warnings, self._done, self._shown = None, [], [], {}
        if event.parent is not None:
            self._parents.add(event.parent)
            self._after_child.discard(event.parent)
        if self.tree or not root:
            self._heading(event.data['title'], event.depth)

    def _job_end(self, event: Event, pad: str) -> None:
        title, root = self._jobs.pop(event.job, ''), event.job == self._root
        parent = event.job in self._parents
        status, message = event.data['status'], event.data['message']
        reported = [*self._shown.get(event.job, []),
                    *event.data.get('report', [])]
        if reported and status != 'error':
            self._shown.pop(event.job, None)
            self._done.append((title, reported))
        if status == 'error' and event.data.get('origin') and not root:
            # The failing step's status line; the run's report of it follows at the end, with how to go on.
            first = (message.splitlines() or [''])[0]
            self._closing(event, f'{title} failed')
            self._items(event.data.get('items', []), pad, sys.stdout)
            print(f'{pad}{_color_status("failed", Color.ERROR, sys.stdout)} {first}')
        if status not in _STATUS_COLORS:
            return
        if root:
            self._success_report(title, status, message)
            return
        items = event.data.get('report', [])
        # The command's own job, such as Update feat, whose result the run's report gives in flat mode.
        command = self._root is not None and event.parent == self._root and parent
        if command:
            self._result = (status, message)
        elif status == 'warn':
            self._warnings.append((title, message))
        if self.tree or not command:
            self._closing(event, f'{title} done')
            self._items(items, pad, sys.stdout)
            self._status(status, (message or 'Done')
                         if self.tree else message, pad)
        self._parents.discard(event.job)

    def _items(self, items: list[dict[str, Any]], pad: str, stream: TextIO) -> None:
        for item in items:
            for line in _item_lines(item, stream):
                print(pad + line, file=stream)

    def _success_report(self, title: str, status: str, message: str) -> None:
        """What the run did, from the command's own job and the root's result, every warning it gave and the jobs'
        report items, under their titles."""
        results = [result for result in (
            self._result, (status, message)) if result and result[1]]
        if not results and not self._warnings and not self._done:
            return
        self._heading(f'{title} done', 0)
        # The details first, then the status lines that sum the run up, as in any step.
        for job_title, items in self._done:
            print(job_title)
            self._items(items, '  ', sys.stdout)
        for result_status, text in results:
            self._status(result_status, text, '')
        for job_title, text in self._warnings:
            self._status(
                'warn', f'{job_title}: {text}' if job_title else text, '')

    def _failure_report(self, report: dict[str, Any], quiet: bool) -> None:
        """The failure that ended the run: what the jobs that succeeded reported, the job stack down to where it was
        raised, each with the items it attached, the error under the last, and what to do next; quiet, only the
        error and the advice."""
        sys.stdout.flush()
        err = sys.stderr
        status = _color_status('err', Color.ERROR, err)
        first, *rest = report['error'] or ['']
        if quiet:
            for line in [f'{status} {first}', *rest, *report['advice']]:
                print(line, file=err)
            return
        if self._heading_count > 0:
            print(file=err)
        self._heading_count += 1
        print(_color(f'{_HEADING_PREFIX} {self._root_title} failed',
              Color.HEADING, err), file=err)
        if self._done:
            print('Done before it failed:', file=err)
            for job_title, items in self._done:
                print(f'  {job_title}', file=err)
                self._items(items, '    ', err)
        self._items(report['items'], '', err)
        pad = ''
        if report['stack']:
            print('Job stack:', file=err)
            for entry in report['stack']:
                print(f'  {entry["title"]}', file=err)
                self._items([*self._shown.get(entry['job'], []),
                            *entry['items']], '    ', err)
            pad = '    '
        print(f'{pad}{status} {first}', file=err)
        for line in rest:
            print(f'{pad}{line}', file=err)
        if report['advice']:
            print('Next:', file=err)
            for note in report['advice']:
                for line in note.splitlines():
                    print(f'  {line}', file=err)

    def _pad(self, depth: int) -> str:
        # The root only repeats the command line, so its own steps start at the left edge with it.
        return '  ' * max(depth - 1, 0) if self.tree else ''

    def _closing(self, event: Event, heading: str) -> None:
        """Set the closing lines of a job that started others apart from theirs: flat, under a heading of its own."""
        if self.tree:
            self._apart(event.job)
        elif event.job in self._parents:
            self._heading(heading, event.depth)

    def _apart(self, job: int) -> None:
        if self.tree and job in self._after_child:
            self._after_child.discard(job)
            print()

    def _heading(self, text: str, depth: int) -> None:
        # In a tree the indent alone ties a step's heading to its parent's right above it.
        if self._heading_count > 0 and not (self.tree and self._last_was_heading and depth > 1):
            print()
        self._heading_count += 1
        self._last_was_heading = True
        level = min(depth + 1, 3) if self.tree else 1
        print(self._pad(depth) + _color(f'{_HEADING_PREFIX * level} {text}',
              Color.HEADING, sys.stdout))

    def _status(self, status: str, text: str, pad: str) -> None:
        print(
            f'{pad}{_color_status(status, _STATUS_COLORS[status], sys.stdout)} {text}')

    def _error(self, text: str, quiet: bool) -> None:
        if not quiet:
            self.close_command_line()
        # A piped stdout is block-buffered; flush it so merged output keeps its order.
        sys.stdout.flush()
        print(f'{_color_status("err", Color.ERROR, sys.stderr)} {text}',
              file=sys.stderr)

    def _command(self, full_line: str, truncate: bool) -> None:
        if not _is_tty(sys.stdout):
            # No terminal: print the full line once, without a spinner.
            print(self._format_command_line(full_line))
            return
        line = truncate_to_terminal_width(full_line) if truncate else full_line
        print(self._format_command_line(line), end='', flush=True)
        self._command_line_open = True
        self._spinner_line = line
        self._spinner_final_line = full_line

    def start_spinner(self) -> None:
        """Start the spinner at the end of the open command line."""
        if not self._command_line_open:
            return
        self._spinner_stop.clear()
        self._spinner_thread = threading.Thread(target=self._spin, daemon=True)
        self._spinner_thread.start()

    def close_command_line(self) -> None:
        """Stop the spinner and reprint the clean command line, or end a command line left open without one."""
        if self._spinner_thread is None:
            if self._command_line_open:
                print()
                self._command_line_open = False
            return
        self._spinner_stop.set()
        self._spinner_thread.join()
        self._spinner_thread = None
        sys.stdout.write(f'\r{_CLEAR_TO_EOL}')
        line = self._format_command_line(self._spinner_final_line)
        sys.stdout.write(f'{line}{_CLEAR_TO_EOL}\n')
        sys.stdout.flush()
        self._command_line_open = False

    def _format_command_line(self, line: str) -> str:
        """Return a command line with a colored prompt when supported."""
        stripped = line.lstrip(' ')
        if _is_tty(sys.stdout) and stripped.startswith('> '):
            pad = line[:len(line) - len(stripped)]
            return f'{pad}{Color.COMMAND}>{_RESET} {stripped[2:]}'
        return line

    def _spin(self) -> None:
        """Background thread: animate the spinner."""
        idx = 0
        line = self._spinner_line
        while not self._spinner_stop.wait(_SPINNER_INTERVAL):
            char = _SPINNER_CHARS[idx % len(_SPINNER_CHARS)]
            sys.stdout.write(f'\r{line} {char}')
            sys.stdout.flush()
            idx += 1


def _item_lines(item: dict[str, Any], stream: TextIO) -> list[str]:
    """A report item's lines, by its shape alone."""
    shape, label = item['shape'], item['label']
    if shape == 'fact':
        return [f'{label}: {item["value"]}']
    if shape == 'items':
        return [f'{label}:', *(f'  {entry}' for entry in item['entries'])]
    if shape == 'files':
        lines = [f'{label}:']
        for file in item['files']:
            symbol, color = _FILE_PREFIXES.get(file['change'], ('?', _RESET))
            lines.append(f'  {_color(symbol, color, stream)} {file["path"]}')
        return lines
    rows: list[list[str]] = item['rows']
    widths = [max(len(row[column]) for row in rows if column < len(row))
              for column in range(max((len(row) for row in rows), default=0))]
    return [f'{label}:', *('  ' + '  '.join(cell.ljust(widths[column]) for column, cell in enumerate(row)).rstrip()
                           for row in rows)]


def _record(event: Event) -> dict[str, Any]:
    return {'kind': event.kind, 'job': event.job, 'parent': event.parent, 'depth': event.depth,
            't': event.time, **event.data}


class Frontend(Protocol):
    """What the log needs of the terminal's renderer, beside handling events."""
    verbose: bool
    _spinner_thread: threading.Thread | None
    # Whether a command run on the terminal logs its output as events, rather than writing to the terminal.
    child_output_as_events: bool

    def handle(self, event: Event) -> None: ...
    def answer(self, question: Question, depth: int) -> str | None: ...
    def start_spinner(self) -> None: ...
    def close_command_line(self) -> None: ...


class JsonLinesRenderer:
    """Writes one JSON object per event to stdout, for agents, leaving out what the terminal does and command output."""

    def __init__(self) -> None:
        self.verbose = False
        self._spinner_thread: threading.Thread | None = None
        self.child_output_as_events = True

    def handle(self, event: Event) -> None:
        if event.quiet or event.kind == 'violation' or event.kind == 'stdin' and not self.verbose:
            return
        record = {key: value for key, value in _record(event).items()
                  if event.kind != 'command_end' or key not in ('stdout', 'stderr')}
        print(json.dumps(record, default=str), flush=True)

    def answer(self, question: Question, depth: int) -> str | None:
        """None: an agent answers up front."""
        return None

    def start_spinner(self) -> None:
        pass

    def close_command_line(self) -> None:
        pass


# Log files kept in a workspace's log folder; older ones are deleted when a run starts.
_KEPT_LOGS = 50
# Events kept for a log file not yet open, until the run opens or discards it.
_MAX_PENDING = 10000
# Lines of a command's output, or of what it was sent, a log file keeps.
_KEPT_LINES = 500


def _kept(text: str | list[str] | bytes) -> list[str] | dict[str, int]:
    if isinstance(text, bytes):
        return {'bytes': len(text)}
    lines = text.splitlines() if isinstance(text, str) else text
    return lines[-_KEPT_LINES:]


class FileLog:
    """Writes every event, quiet ones and the end of each command's output included, as JSON lines to a file."""

    def __init__(self) -> None:
        # None once the run opened or discarded the log file.
        self._pending: list[Event] | None = []
        self._file: TextIO | None = None

    def handle(self, event: Event) -> None:
        if self._file is not None:
            self._write(event)
            # Before a command runs or once a step ends, so a kill loses no more than the step's last lines.
            if event.kind in ('command', 'job_end'):
                self._file.flush()
        elif self._pending is not None and len(self._pending) < _MAX_PENDING:
            self._pending.append(event)

    def _write(self, event: Event) -> None:
        assert self._file is not None
        record = {**_record(event), 'quiet': event.quiet}
        for key in ('stdout', 'stderr', 'text') if event.kind in ('command_end', 'stdin') else ():
            if key in record:
                record[key] = _kept(record[key])
        self._file.write(json.dumps(record, default=str) + '\n')

    def discard(self) -> None:
        """Drop the events kept for a log file this run won't open."""
        self._pending = None

    def open(self, folder: str, command: str) -> None:
        """Start writing to a new file in folder, with the events so far, deleting the oldest past the ones kept."""
        if self._file is not None:
            return
        os.makedirs(folder, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        path = os.path.join(folder, f'{stamp}-{os.getpid()}-{command}.jsonl')
        self._file = open(path, 'w', encoding='utf-8')
        for event in self._pending or []:
            self._write(event)
        self._file.flush()
        self._pending = None
        logs = sorted(name for name in os.listdir(
            folder) if name.endswith('.jsonl'))
        for name in logs[:-_KEPT_LOGS]:
            # Another run may hold one open, on Windows.
            with contextlib.suppress(OSError):
                os.remove(os.path.join(folder, name))

    def close(self) -> None:
        """End the run's log file, keeping events again for the next run's."""
        if self._file is not None:
            self._file.close()
            self._file = None
        self._pending = []
