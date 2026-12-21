"""Run git-p4son from the outside: a seed p4d built once, a server of its own per scenario, and workspaces in it."""

import contextlib
import ctypes
import importlib
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

WINDOWS = sys.platform == 'win32'
# A P4CONFIG name no file has, so no config file anywhere can point p4 at another server.
_NO_P4CONFIG = '.p4config-git-p4son-integration-none'
# What a scenario keeps of the developer's environment: finding programs, the temp dir, the locale, Windows itself.
_KEPT_ENV = ('PATH', 'PATHEXT', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP', 'TMPDIR', 'LANG', 'LC_ALL',
             'LC_CTYPE')
# How every p4d on a server root runs: its log in the root, and no journal.
_P4D_FLAGS = ('-L', 'log', '-J', 'off')
_P4D_WATCHDOG = Path(__file__).with_name('p4d_watchdog.py')
# pythonw, as a console program p4 starts gets a console of its own, which opens a terminal window or tab.
_WATCHDOG_PYTHON = Path(sys.executable).with_name('pythonw.exe')
# p4d's defaults before 2026.1, which let any user in without a password and show p4 info's serverRoot.
_OPEN_CONFIGURABLES = ('security=0', 'dm.user.noautocreate=0', 'dm.user.setinitialpasswd=1',
                       'dm.user.resetpassword=0', 'dm.user.hideinvalid=0', 'dm.info.hide=0', 'run.users.authorize=0')
# The deepest path jj writes below a workspace, \.jj\repo\op_store\operations\<128 hex digits>, and the longest path
# jj can write on Windows, long paths enabled or not.
_JJ_DEPTH = 158
_WINDOWS_MAX_PATH = 259
# The fields every client's spec sets beyond its name, owner, root and view: production's.
CLIENT_FIELDS = {'Options': 'noallwrite noclobber nocompress unlocked nomodtime rmdir',
                 'SubmitOptions': 'leaveunchanged', 'LineEnd': 'local'}
SEED_USER = 'seeder'
UPSTREAM_USER = 'upstream'
COLLEAGUE_USER = 'colleague'
USER = 'dev'
# The folders under the workspace that hold git's, jj's and git-p4son's own files, not the workspace's.
_TOOL_FOLDERS = ('.git', '.jj', '.git-p4son')
_SYNC_SUBJECT = re.compile(r'^git-p4son: p4 sync //\S+@(\d+)$')
_CHERRY_PICK_SUBJECT = re.compile(r'^git-p4son: p4 sync //\S+@=(\d+)$')
# The exit code the interrupting p4 kills git-p4son with on Windows, which has no signals: 128 + SIGKILL, as in sh.
WINDOWS_KILLED = 137
# Popen creation flags for a process group of its own, and the interrupt a test can send such a process: on Windows
# a Ctrl-C can't be sent to one group, only a Ctrl-Break.
if sys.platform == 'win32':
    NEW_GROUP = subprocess.CREATE_NEW_PROCESS_GROUP
    INTERRUPT = signal.CTRL_BREAK_EVENT
else:
    NEW_GROUP = 0
    INTERRUPT = signal.SIGINT
# A p4 that runs the real one, except that the first plain p4 sync stops after AFTER files and fails, as a killed p4
# would, or with KILL kills git-p4son; its marker file makes it pass everything through from then on.
_INTERRUPTING_P4 = '''import os, signal, subprocess, sys, time
WINDOWS = sys.platform == 'win32'


def windows_processes():
    """Each process's parent and executable, lowercased, by process id."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('usage', wintypes.DWORD), ('pid', wintypes.DWORD),
                    ('heap', ctypes.c_size_t), ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
                    ('ppid', wintypes.DWORD), ('priority', ctypes.c_long), ('flags', wintypes.DWORD),
                    ('exe', ctypes.c_wchar * 260)]
    kernel32 = ctypes.WinDLL('kernel32')
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel32.CreateToolhelp32Snapshot(2, 0)
    entry = Entry(size=ctypes.sizeof(Entry))
    processes = dict()
    found = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
    while found:
        processes[entry.pid] = (entry.ppid, entry.exe.lower())
        found = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    kernel32.CloseHandle(snapshot)
    return processes


def caller_of_launcher():
    processes = windows_processes()
    # The launcher runs a Python, maybe a venv's, which may start the interpreter in turn.
    launcher = os.path.basename(sys.argv[0]).lower()
    pid = os.getppid()
    while processes[pid][1] != launcher:
        pid = processes[pid][0]
    return processes[pid][0]


def run_group():
    """The process group of the run the harness started: the process it started, the group's first."""
    processes = windows_processes()
    pid = os.getpid()
    while processes[pid][0] != {harness}:
        pid = processes[pid][0]
    return pid


args = sys.argv[1:]
at = args.index('sync') if 'sync' in args else -1
plain = at >= 0 and '-x' not in args and not any(arg.startswith('-') for arg in args[at + 1:])
passed = {marker!r} + '.passed'
if plain and not os.path.exists({marker!r}):
    count = int(open(passed).read()) if os.path.exists(passed) else 0
    if count < {skip}:
        open(passed, 'w').write(str(count + 1))
        plain = False
if not plain or os.path.exists({marker!r}):
    # On Windows a launcher p4.exe runs this script, and would return as soon as execv started p4.
    if WINDOWS:
        sys.exit(subprocess.run([{real!r}, *args]).returncode)
    os.execv({real!r}, [{real!r}, *args])
open({marker!r}, 'w').close()
subprocess.run([{real!r}, *args[:at + 1], '-m', '{after}', *args[at + 1:]])
if {ctrl_c} and WINDOWS:
    # Only a Ctrl-Break can go to one process group, the run's, and git-p4son takes it as a Ctrl-C. git-p4son runs p4
    # in a group of its own, which the Ctrl-Break doesn't reach, and then stops it, as it would the real p4.
    os.kill(run_group(), signal.CTRL_BREAK_EVENT)
    time.sleep(60)
elif {ctrl_c}:
    # As the terminal's Ctrl-C does, to the whole process group, which the run has to itself.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    os.killpg(0, signal.SIGINT)
if {kill}:
    os.kill(caller_of_launcher() if WINDOWS else os.getppid(), {killed})
sys.exit(1)
'''


@dataclass
class Run:
    """A finished command: its arguments, exit code and output, and for a git-p4son run the events of the log file
    it wrote."""
    args: list[str]
    returncode: int
    stdout: str
    stderr: str
    log: Path | None = None
    events: list[dict[str, Any]] = field(default_factory=list)

    def __str__(self) -> str:
        return (f'$ {" ".join(self.args)}\nexit {self.returncode}\n' + (f'log {self.log}\n' if self.log else '') +
                f'--- stdout\n{self.stdout}--- stderr\n{self.stderr}')

    def job(self, title: str) -> dict[str, Any]:
        """The end of the one job whose title starts with title: its status, message and data."""
        ids = [event['job'] for event in self.events
               if event['kind'] == 'job_start' and event['title'].startswith(title)]
        assert len(
            ids) == 1, f'{len(ids)} jobs titled {title!r} in {self.log or self.args}'
        end = next(
            (event for event in self.events if event['kind'] == 'job_end' and event['job'] == ids[0]), None)
        assert end is not None, f'the job {title!r} never ended in {self.log or self.args}'
        return end

    def listed(self, label: str) -> list[str]:
        """What the report items whose label holds label list, shown as the run went or in a result or failure."""
        items = []
        for event in self.events:
            if event['kind'] == 'item':
                items.append(event['item'])
            elif event['kind'] == 'job_end':
                items += event.get('report', [])
                failure = event.get('failure')
                if failure:
                    items += failure['items'] + [item for job in failure['stack']
                                                 for item in job['items']]
        listed: list[str] = []
        for item in (item for item in items if label in item['label']):
            assert item['shape'] in (
                'items', 'files'), f'{item["label"]!r} is a {item["shape"]}, which lists nothing'
            listed += item.get('entries') or [file['path']
                                              for file in item.get('files', [])]
        return listed

    @property
    def result(self) -> list[str]:
        """The lines of the command's result, such as alias show's changelist."""
        return [line for event in self.events if event['kind'] == 'result' for line in event['lines']]

    def commands(self, program: str) -> list[str]:
        """The command lines the run ran program with."""
        lines = [event['line'].strip()
                 for event in self.events if event['kind'] == 'command']
        return [line for line in lines if line.split()[0] == program]

    @property
    def failure(self) -> dict[str, Any] | None:
        """The run's failure record, from its root job's end: its job stack, items, error and advice."""
        root = next((event['job'] for event in self.events if event['kind']
                    == 'job_start' and event.get('root')), None)
        return next((event.get('failure') for event in self.events
                     if event['kind'] == 'job_end' and event['job'] == root), None)

    def check_no_violation(self) -> None:
        """Fail on a rule of the job tree the run broke."""
        broken = [event['text']
                  for event in self.events if event['kind'] == 'violation']
        assert not broken, f'git-p4son broke the job tree: {"; ".join(broken)}, in {self.log or self.args}'


def _read_events(text: str) -> list[dict[str, Any]]:
    """The events of a log file, leaving out a last line a kill cut short."""
    lines = text.splitlines()
    events = [json.loads(line) for line in lines[:-1]]
    if lines:
        with contextlib.suppress(json.JSONDecodeError):
            events.append(json.loads(lines[-1]))
    return events


class CommandFailed(AssertionError):
    """A harness command that had to succeed exited non-zero."""


def run(args: list[str], cwd: Path, env: dict[str, str], input: str | None = None, check: bool = True,
        own_group: bool = False) -> Run:
    """Run args in cwd with env; raises CommandFailed if check and it exits non-zero."""
    # Windows looks a program up on the harness's own PATH, not env's.
    program = shutil.which(args[0], path=env.get('PATH')) or args[0]
    result = subprocess.run([program, *args[1:]], cwd=cwd, env={**env, 'PWD': str(cwd)}, input=input or '',
                            capture_output=True, text=True, encoding='utf-8', errors='replace',
                            start_new_session=own_group, creationflags=NEW_GROUP if own_group else 0)
    done = Run(args, result.returncode, result.stdout, result.stderr)
    if check and done.returncode != 0:
        raise CommandFailed(str(done))
    return done


# A review tool, hook or sync target that records each run as a JSON line: its arguments, folder and, when asked, an
# answer it read; it prints output, or a line naming its arguments.
_RECORDER = """import json, os, sys
answer = None
if {ask}:
    try:
        answer = input('Reviewer? ')
    except EOFError:
        answer = 'end of input'
with open({record!r}, 'a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': sys.argv[1:], 'cwd': os.getcwd(), 'answer': answer}}) + '\\n')
output = {output!r}
print(output if output is not None else ' '.join(['recorded', *sys.argv[1:]]))
sys.exit({exit_code})
"""


# Holds a file open sharing only reads, as an editor holds an asset, so that nothing can replace or delete it on
# Windows; it writes its process id to ready once it holds the file.
_HOLDER = """import ctypes, os, sys, time
from ctypes import wintypes
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                 wintypes.DWORD, wintypes.HANDLE]
GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL = 0x80000000, 1, 3, 0x80
handle = kernel32.CreateFileW({path!r}, GENERIC_READ, FILE_SHARE_READ, None, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL,
                              None)
if handle == wintypes.HANDLE(-1).value:
    sys.exit(ctypes.get_last_error())
with open({ready!r} + '.tmp', 'w') as f:
    f.write(str(os.getpid()))
os.replace({ready!r} + '.tmp', {ready!r})
time.sleep(3600)
"""


def _end(pid: int) -> None:
    """Terminate the process pid and wait for it to end, as TerminateProcess only starts its end."""
    if sys.platform == 'win32':
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [
            ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel32.WaitForSingleObject.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        synchronize, terminate = 0x00100000, 0x0001
        process = kernel32.OpenProcess(synchronize | terminate, False, pid)
        if process:
            kernel32.TerminateProcess(process, 1)
            kernel32.WaitForSingleObject(process, 10_000)
            kernel32.CloseHandle(process)


def local_text(text: str) -> bytes:
    """text with this platform's line endings, as p4 (LineEnd: local) and Path.write_text write it."""
    return text.replace('\n', os.linesep).encode('utf-8')


def _write_launcher(folder: Path, name: str, script: str) -> None:
    """Write folder/name.exe, which runs the Python script, as pip's launchers for console scripts do."""
    scripts: Any = importlib.import_module('pip._vendor.distlib.scripts')
    source = folder / 'source'
    source.mkdir(exist_ok=True)
    (source / name).write_text(f'#!python\n{script}', encoding='utf-8')
    maker = scripts.ScriptMaker(str(source), str(folder))
    maker.executable = sys.executable
    maker.variants = {''}
    maker.force = True
    maker.make(name)


def check_room_for_jj(ws: Path) -> None:
    """Fail unless jj's paths below the workspace ws fit Windows' path limit, past which jj fails there."""
    if WINDOWS and len(str(ws)) + _JJ_DEPTH > _WINDOWS_MAX_PATH:
        raise RuntimeError(
            f'{ws} is too deep for jj on Windows: run pytest with a shorter --basetemp')


def _remove_read_only(func: Callable[[str], object], path: str, _: object) -> None:
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _retry(action: Callable[[], None], wait: float, failure: Callable[[], str]) -> None:
    """Run action, again while it fails with an OSError, for up to wait seconds.

    Raises AssertionError with failure's text if it still fails then."""
    deadline = time.monotonic() + wait
    while True:
        try:
            action()
            return
        except OSError as e:
            if time.monotonic() > deadline:
                raise AssertionError(f'{failure()}\n{e}') from e
            time.sleep(0.2)


def _held(path: Path) -> str:
    return f'{path} is still held by a process left running, such as a p4d?'


def _remove_tree(path: Path) -> None:
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_remove_read_only)
    else:
        shutil.rmtree(path, onerror=_remove_read_only)


def check_released(root: Path, wait: float = 5.0) -> None:
    """Check no process holds a file under a server root, by moving it away and back, which Windows refuses then.

    Raises AssertionError if one still does after wait seconds, which on Windows means a p4d left running on it."""
    moved = root.with_name(root.name + '-released')

    def move_and_back() -> None:
        if not moved.exists():
            root.rename(moved)
        moved.rename(root)
    _retry(move_and_back, wait,
           lambda: f'{root} is stuck at {moved}' if moved.exists() else _held(root))


def remove_scenario(scenario: Path, wait: float = 5.0) -> None:
    """Delete a scenario's directory, read-only files too.

    Raises AssertionError if a process still holds a file in it after wait seconds."""
    _retry(lambda: _remove_tree(scenario), wait, lambda: _held(scenario))


def base_env(home: Path, path_prefix: list[Path]) -> dict[str, str]:
    """An environment with the developer's kept, and home, git, jj and p4's settings files all in home."""
    home.mkdir(parents=True, exist_ok=True)
    empty = home / 'empty'
    empty.write_text('', encoding='utf-8')
    gitconfig = home / 'gitconfig'
    gitconfig.write_text('[user]\n\tname = Integration\n\temail = integration@example.com\n'
                         '[init]\n\tdefaultBranch = main\n'
                         f'[core]\n\texcludesFile = {empty.as_posix()}\n\tattributesFile = {empty.as_posix()}\n',
                         encoding='utf-8')
    jjconfig = home / 'jjconfig.toml'
    jjconfig.write_text(
        '[user]\nname = "Integration"\nemail = "integration@example.com"\n', encoding='utf-8')
    env = {key: os.environ[key] for key in _KEPT_ENV if key in os.environ}
    env.update({
        'HOME': str(home),
        'USERPROFILE': str(home),
        'XDG_CONFIG_HOME': str(home / '.config'),
        'CLAUDE_CONFIG_DIR': str(home / '.claude'),
        'GIT_CONFIG_GLOBAL': str(gitconfig),
        'JJ_CONFIG': str(jjconfig),
        'P4CONFIG': _NO_P4CONFIG,
        'P4ENVIRO': str(home / 'p4enviro'),
        'P4TICKETS': str(home / 'p4tickets'),
        'P4TRUST': str(home / 'p4trust'),
        'P4ALIASES': str(home / 'p4aliases-none'),
        'P4CHARSET': 'utf8',
        'P4IGNORE': '.p4ignore',
        # A command that opens an editor fails at once, rather than waiting on one.
        'GIT_EDITOR': 'false',
        'JJ_EDITOR': 'false',
        'PATH': os.pathsep.join([*map(str, path_prefix), os.environ.get('PATH', '')]),
    })
    return env


@dataclass
class Server:
    """A p4d server root, run in rsh mode: each p4 command starts p4d on the root, which ends with the command."""
    root: Path

    @property
    def port(self) -> str:
        p4d = f'p4d -r "{self.root}" {" ".join(_P4D_FLAGS)} -i'
        if WINDOWS:
            # There p4d outlives a p4 that is stopped, holding the root, so a watchdog ends it with its p4.
            return f'rsh:"{_WATCHDOG_PYTHON}" -I -S "{_P4D_WATCHDOG}" {p4d}'
        return f'rsh:{p4d}'

    @classmethod
    def create(cls, root: Path, env: dict[str, str]) -> 'Server':
        """A new unicode server at root, a folder not yet there, as p4d switches a root to unicode only before its
        first use, with p4d's open defaults from before 2026.1."""
        root.mkdir()
        run(['p4d', '-r', str(root), '-xi', *_P4D_FLAGS], root, env)
        server = cls(root)
        # p4d 2026.1+ sets security=4 at a root's first start, so the open defaults go in after one.
        run(['p4', '-p', server.port, 'info'], root, env)
        for setting in _OPEN_CONFIGURABLES:
            run(['p4d', '-r', str(root), *_P4D_FLAGS,
                f'-cset {setting}'], root, env)
        return server

    def daemon(self, port: str) -> list[str]:
        """The p4d command that serves this root on port, over TCP."""
        return ['p4d', '-r', str(self.root), '-p', port, *_P4D_FLAGS]

    def check(self, env: dict[str, str], cwd: Path) -> None:
        """Fail unless p4, run with env in cwd, talks to this server: before anything writes to it."""
        port = run(['p4', 'set', '-q', 'P4PORT'], cwd, env).stdout.strip()
        if port != f'P4PORT={self.port}':
            raise RuntimeError(
                f'p4 resolves P4PORT to {port!r}, not the scenario server')
        info = run(['p4', '-ztag', 'info'], cwd, env).stdout
        if f'... serverRoot {self.root}\n' not in info:
            raise RuntimeError(f'p4 info names another server root:\n{info}')

    def copy(self, root: Path) -> 'Server':
        """A copy of this idle server root at root."""
        shutil.copytree(self.root, root)
        return Server(root)

    def open_client(self, ws: Path, base: dict[str, str], user: str, client: str, view: str) -> dict[str, str]:
        """Create client, owned by user and rooted at the new directory ws, mapping view (a depot path ending in
        /...) to its root; returns base with p4 pointed at this server as user on client."""
        ws.mkdir(parents=True)
        env = {**base, 'P4PORT': self.port, 'P4USER': user, 'P4CLIENT': client}
        self.check(env, ws)
        spec = (f'Client:\t{client}\nOwner:\t{user}\nRoot:\t{ws}\n'
                + ''.join(f'{name}:\t{value}\n' for name, value in CLIENT_FIELDS.items()) +
                f'View:\n\t{view} //{client}/...\n')
        run(['p4', 'client', '-i'], ws, env, input=spec)
        return env


def ztag(output: str) -> list[dict[str, str]]:
    """The records of p4 -ztag output, each a field: value dict."""
    records: list[dict[str, str]] = []
    for block in output.split('\n\n'):
        record = {}
        for line in block.splitlines():
            if line.startswith('... '):
                key, _, value = line[4:].partition(' ')
                record[key] = value
        if record:
            records.append(record)
    return records


class DepotBuilder:
    """Submits files as one user, through a client of its own, recording each changelist in changes by name."""

    def __init__(self, server: Server, ws: Path, base: dict[str, str], user: str,
                 changes: dict[str, int] | None = None) -> None:
        self.ws = ws
        self.env = server.open_client(
            ws, base, user, f'{user}-ws', '//depot/...')
        run(['p4', 'sync', '-q'], ws, self.env)
        self.changes = {} if changes is None else changes

    def _p4_files(self, command: list[str], files: list[str]) -> None:
        """Run the p4 command on files, given on stdin, as a command line has room for only so many."""
        if files:
            run(['p4', '-x', '-', *command], self.ws, self.env,
                input=''.join(f'{file}\n' for file in files))

    def submit(self, name: str, description: str, write: Mapping[str, str | bytes] | None = None,
               delete: list[str] | None = None, types: dict[str, str] | None = None) -> int:
        """Submit write (depot-relative path: content, added or edited) and delete as changelist name; types gives an
        added file a type of its own over the typemap's; an edited file keeps its type."""
        write = write or {}
        files = {path: self.ws / path for path in write}
        added: dict[str, list[str]] = {}
        for path, file in files.items():
            if not file.exists():
                added.setdefault((types or {}).get(
                    path, ''), []).append(str(file))
        edited = [str(file) for file in files.values() if file.exists()]
        self._p4_files(['edit'], edited)
        _write_files(self.ws, write)
        for filetype, paths in added.items():
            self._p4_files(
                ['add', *(['-t', filetype] if filetype else [])], paths)
        self._p4_files(['delete'], [str(self.ws / path)
                       for path in delete or []])
        out = run(['p4', '-ztag', 'submit', '-d', description],
                  self.ws, self.env).stdout
        self.changes[name] = int(next(r['submittedChange']
                                 for r in ztag(out) if 'submittedChange' in r))
        return self.changes[name]

    def pending(self, description: str) -> int:
        """Create an empty pending changelist with description, one line, on this builder's client; its number."""
        return create_pending(self.ws, self.env, description)


def create_pending(cwd: Path, env: dict[str, str], description: str) -> int:
    """Create an empty pending changelist with description, one line, on env's client; its number."""
    spec = run(['p4', 'change', '-o'], cwd,
               env).stdout.replace('<enter description here>', description)
    out = run(['p4', 'change', '-i'], cwd, env, input=spec).stdout
    created = re.search(r'Change (\d+) created', out)
    assert created, out
    return int(created[1])


@dataclass
class Seed:
    """The seed server and the changelists it holds, by name."""
    server: Server
    changes: dict[str, int]


@dataclass
class Workspace:
    """A Perforce workspace of its own on a scenario server, driven through git-p4son with one backend.

    changes starts as the seed's changelists and gains the ones upstream submits; view is the depot path its client
    maps; scratch holds upstream's files and the expected ones."""
    dir: Path
    env: dict[str, str]
    backend: str
    server: Server
    view: str
    changes: dict[str, int]
    scratch: Path
    runs: list[Run] = field(default_factory=list)
    interrupts: int = 0
    real_p4: str = ''
    held: contextlib.ExitStack = field(default_factory=contextlib.ExitStack)
    ctrl_c_armed: bool = False

    @cached_property
    def upstream(self) -> DepotBuilder:
        """A second user, submitting to the scenario's server, as someone else would while the workspace works."""
        return self._builder('upstream', UPSTREAM_USER)

    @cached_property
    def colleague(self) -> DepotBuilder:
        """A third user, submitting beside upstream, as a team would."""
        return self._builder('colleague', COLLEAGUE_USER)

    def _builder(self, name: str, user: str) -> DepotBuilder:
        return DepotBuilder(self.server, self.scratch / f'{name}-ws', base_env(self.scratch / f'{name}-home', []), user,
                            self.changes)

    def empty_pending(self, description: str) -> int:
        """Create an empty pending changelist of the workspace's own, with description, one line; its number."""
        return create_pending(self.dir, self.env, description)

    def run(self, *args: str, input: str | None = None, check: bool = True) -> Run:
        done = run(list(args), self.dir, self.env, input=input,
                   check=check, own_group=self.ctrl_c_armed)
        self.runs.append(done)
        return done

    def p4son(self, *args: str, input: str | None = None, check: bool = True) -> Run:
        """Run git-p4son as the backend's user would: git p4son, or jj p4son through init's alias, with the events of
        the log file it wrote; fails on a rule of the job tree it broke."""
        return self._logged(self.backend, *args, input=input, check=check)

    def _logged(self, backend: str, *args: str, input: str | None = None, check: bool = True) -> Run:
        """Run backend p4son with args, with the events of the log file it wrote; fails on a rule it broke."""
        logs = self.dir / '.git-p4son' / 'logs'
        before = set(logs.glob('*.jsonl'))
        done = self.run(backend, 'p4son', *args, input=input, check=False)
        new = set(logs.glob('*.jsonl')) - before
        assert len(new) <= 1, f'one run wrote {len(new)} log files'
        if new:
            done.log = new.pop()
            done.events = _read_events(done.log.read_text(encoding='utf-8'))
        done.check_no_violation()
        if check and done.returncode != 0:
            raise CommandFailed(str(done))
        return done

    def p4(self, *args: str) -> Run:
        return self.run('p4', *args)

    def git(self, *args: str) -> Run:
        return self.run('git', *args)

    def jj(self, *args: str) -> Run:
        return self.run('jj', *args)

    def write_config(self, toml: str) -> None:
        """Add toml's tables to the workspace's .git-p4son/config.toml, for a setting no git-p4son command makes: the
        keys of a table the file has go in under its header, and other tables at the end."""
        config = self.dir / '.git-p4son' / 'config.toml'
        lines = config.read_text(encoding='utf-8').splitlines()
        for table in re.split(r'\n(?=\[)', toml.strip()):
            header, *keys = table.splitlines()
            if header in lines:
                at = lines.index(header) + 1
                lines[at:at] = keys
            else:
                lines += ['', header, *keys]
        config.write_text('\n'.join(lines) + '\n', encoding='utf-8')

    def recorder(self, name: str, exit_code: int = 0, ask: bool = False, output: str | None = None) -> list[str]:
        """The command line of a _RECORDER script for recorded(name), printing output if given; called again, it
        rewrites it, keeping the runs."""
        script = self.scratch / f'{name}.py'
        script.write_text(_RECORDER.format(record=str(self.scratch / f'{name}.jsonl'), exit_code=exit_code, ask=ask,
                                           output=output), encoding='utf-8')
        return [sys.executable, str(script)]

    def recorded(self, name: str) -> list[dict[str, Any]]:
        """Each run of recorder(name), in order."""
        record = self.scratch / f'{name}.jsonl'
        if not record.exists():
            return []
        return [json.loads(line) for line in record.read_text(encoding='utf-8').splitlines()]

    def hold_file(self, path: str, process: str = 'FileHolder') -> None:
        """Run a process named process, as a running editor would, holding the file at path open until release_files.

        On Windows it holds the file sharing only reads, so p4 can't replace it. On macOS an open file is replaced
        anyway, so it stands in by making the file's folder immutable, which stops p4 writing any file there."""
        held = self.dir / path
        root = self.scratch / 'holders'
        root.mkdir(exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix=process, dir=root))
        if sys.platform == 'win32':
            ready = folder / 'ready'
            _write_launcher(folder, process, _HOLDER.format(
                path=str(held), ready=str(ready)))
            holder = subprocess.Popen([str(folder / f'{process}.exe')])
            self.held.callback(holder.wait)
            self.held.callback(holder.kill)

            def end_child() -> None:
                # The launcher's Python child holds the file, and may outlive the launcher.
                self.held.callback(_end, int(ready.read_text()))
            _retry(end_child, 10,
                   lambda: f'{process} never held {path}, exit {holder.poll()}')
        elif sys.platform == 'darwin':
            program = folder / process
            shutil.copy('/bin/sleep', program)
            with held.open('rb') as stdin:
                holder = subprocess.Popen([str(program), '3600'], stdin=stdin)
            self.held.callback(holder.wait)
            self.held.callback(holder.kill)
            os.chflags(held.parent, stat.UF_IMMUTABLE)
            self.held.callback(os.chflags, held.parent, 0)
        else:
            raise NotImplementedError(
                f'hold_file has no stand-in on {sys.platform}')

    def release_files(self) -> None:
        """End the processes hold_file started, and undo its stand-in."""
        self.held.close()

    def interrupt_next_p4_sync(self, after: int, kill: bool = False, skip: int = 0, ctrl_c: bool = False) -> None:
        """Make the next plain p4 sync, not a preview or a file list, sync only after files and then fail, or with
        kill, kill git-p4son, as a crash would, or with ctrl_c, interrupt it as a user's Ctrl-C does (a Ctrl-Break on
        Windows); with skip, the one after skip more; called again, it does so for the plain p4 sync after that call.

        With ctrl_c, every later run has a process group of its own, which the interrupt goes to."""
        shim_dir = self.scratch / 'interrupting-p4'
        if not self.interrupts:
            shim_dir.mkdir()
            self.real_p4 = shutil.which('p4', path=self.env['PATH']) or ''
            assert self.real_p4, 'p4 is not on PATH'
            self.env['PATH'] = os.pathsep.join(
                [str(shim_dir), self.env['PATH']])
        self.interrupts += 1
        self.ctrl_c_armed |= ctrl_c
        script = _INTERRUPTING_P4.format(real=self.real_p4, after=after, kill=kill, skip=skip, ctrl_c=ctrl_c,
                                         harness=os.getpid(),
                                         killed=WINDOWS_KILLED if WINDOWS else 'signal.SIGKILL',
                                         marker=str(shim_dir / f'interrupted-{self.interrupts}'))
        if WINDOWS:
            _write_launcher(shim_dir, 'p4', script)
        else:
            shim = shim_dir / 'p4'
            shim.write_text(f'#!{sys.executable}\n{script}', encoding='utf-8')
            shim.chmod(0o755)

    def init(self, *options: str) -> Run:
        """Run git p4son init with options, with the events of the log file it wrote; fails on a rule of the job tree
        it broke."""
        return self._logged('git', 'init', *options)

    def start_at(self, change: int) -> None:
        """Set the workspace up at change as the README does: sync it, init, the commands init lists, sync change."""
        self.p4('sync', f'//...@{change}')
        self.run_next_steps(self.init(*self.jj_options()))
        self.p4son('sync', str(change))

    def jj_options(self) -> tuple[str, ...]:
        """The init option that colocates jj on the jj backend."""
        return ('--jj',) if self.backend == 'jj' else ()

    def run_next_steps(self, init: Run) -> None:
        """Run the git and jj commands init listed under Next steps, as the user would, leaving out git-p4son's."""
        for step in init.listed('Next steps'):
            if step.startswith(('git ', 'jj ')) and not step.startswith(('git p4son', 'jj p4son')):
                self.run(*shlex.split(step, posix=not WINDOWS))

    def commit(self, message: str, write: Mapping[str, str | bytes] | None = None, delete: list[str] | None = None,
               rename: dict[str, str] | None = None, branch: str = 'feature') -> None:
        """Commit a change as the user would, with files written, deleted and renamed by path in the workspace: on
        git on branch, made from main when on it, and on jj as a change on top."""
        if self.backend == 'git' and self.git('branch', '--show-current').stdout.strip() == 'main':
            self.git('switch', '-c', branch)
        for path in [*(write or {}), *(delete or [])]:
            if (self.dir / path).exists():
                make_writable(self.dir / path)
        _write_files(self.dir, write or {})
        for path in delete or []:
            (self.dir / path).unlink()
        for old, new in (rename or {}).items():
            (self.dir / new).parent.mkdir(parents=True, exist_ok=True)
            (self.dir / old).rename(self.dir / new)
        if self.backend == 'jj':
            self.jj('commit', '-m', message)
        else:
            self.git('add', '-A')
            self.git('commit', '-m', message)

    def pending(self) -> list[int]:
        """The workspace's pending changelists, newest first."""
        return [int(record['change']) for record in ztag(
            self.p4('-ztag', 'changes', '-s', 'pending', '-c', self.env['P4CLIENT']).stdout)]

    def opened(self, change: int) -> dict[str, str]:
        """The depot files open in the pending changelist, each with its action."""
        return {record['depotFile']: record['action']
                for record in ztag(self.p4('-ztag', 'opened', '-c', str(change)).stdout)}

    def description(self, change: int) -> str:
        """The changelist's description, its lines as the spec holds them, without their tab."""
        # A spec field's lines follow its name, each indented with a tab, until a blank line.
        lines = self.p4('change', '-o', str(change)).stdout.splitlines()
        start = lines.index('Description:') + 1
        end = next((i for i in range(start, len(lines))
                   if not lines[i].startswith('\t')), len(lines))
        return '\n'.join(line[1:] for line in lines[start:end])

    def shelved(self, change: int) -> list[str]:
        """The depot files shelved in the pending changelist, sorted."""
        return sorted(record['depotFile'] for record in ztag(
            self.p4('-ztag', 'files', f'//...@={change}').stdout))

    def types(self, path: str) -> dict[str, str]:
        """The head type of each depot file under path, such as //depot/proj/...@3."""
        return {record['depotFile']: record['headType']
                for record in ztag(self.p4('-ztag', 'fstat', '-T', 'depotFile,headType', path).stdout)}

    def have(self) -> dict[str, int]:
        """The depot files the workspace has, each with its revision."""
        return {record['depotFile']: int(record['haveRev']) for record in ztag(self.p4('-ztag', 'have').stdout)}

    def files(self) -> dict[str, bytes]:
        """The files on disk outside .git, .jj and .git-p4son, by path relative to the workspace, with content."""
        return _read_tree(self.dir, skip=_TOOL_FOLDERS)

    def writable(self) -> list[str]:
        """The files on disk outside .git, .jj and .git-p4son that are writable, as files() names them, sorted."""
        return sorted(path for path, file in _tree(self.dir, skip=_TOOL_FOLDERS).items()
                      if os.access(file, os.W_OK))

    def depot_files(self, change: int) -> dict[str, bytes]:
        """The files a plain p4 sync of the workspace's view writes at change, by path relative to its root."""
        client = f'expected-{change}'
        root = self.scratch / client
        if not root.exists():
            env = self.server.open_client(root, base_env(
                self.scratch / 'expected-home', []), USER, client, self.view)
            self.runs.append(
                run(['p4', 'sync', '-q', f'//{client}/...@{change}'], root, env))
        return _read_tree(root)

    def sync_commits(self) -> list[int]:
        """The changelists of the sync commits on the sync branch, newest first."""
        return self._sync_branch_changes(_SYNC_SUBJECT)

    def cherry_picks(self) -> list[int]:
        """The changelists of the cherry-pick commits on the sync branch, newest first."""
        return self._sync_branch_changes(_CHERRY_PICK_SUBJECT)

    def _sync_branch_changes(self, subject: re.Pattern[str]) -> list[int]:
        if self.backend == 'jj':
            out = self.jj('log', '--no-graph', '-r', '::main',
                          '-T', 'description.first_line() ++ "\\n"').stdout
        else:
            out = self.git('log', '--format=%s', 'main').stdout
        return [int(match[1]) for line in out.splitlines() if (match := subject.match(line))]

    def on_sync_tip(self) -> bool:
        """Whether the change being worked on, HEAD on git and @ on jj, contains the sync branch's tip."""
        if self.backend == 'jj':
            return self.jj('log', '--no-graph', '-r', 'main & ::@', '-T', 'commit_id').stdout != ''
        return self.run('git', 'merge-base', '--is-ancestor', 'main', 'HEAD', check=False).returncode == 0

    def last_synced(self) -> int:
        """The changelist of the newest sync commit."""
        return self.sync_commits()[0]

    def changed(self) -> list[str]:
        """The paths with uncommitted changes, in git's index and tree or jj's working change, sorted."""
        if self.backend == 'jj':
            return self._jj_paths('diff', '--name-only')
        status = self.git('status', '--porcelain',
                          '--untracked-files=all').stdout
        return sorted(line[3:] for line in status.splitlines())

    def tracked(self) -> list[str]:
        """The paths the backend tracks, sorted."""
        if self.backend == 'jj':
            return self._jj_paths('file', 'list')
        return sorted(self.git('ls-files').stdout.splitlines())

    def _jj_paths(self, *args: str) -> list[str]:
        """The paths a jj command lists, one a line, with forward slashes, sorted."""
        # jj lists paths with the platform's separator.
        return sorted(path.replace('\\', '/') for path in self.jj(*args).stdout.splitlines())

    def assert_clean(self) -> None:
        """Fail unless git, and with jj its working change, holds no changes."""
        assert self.git(
            'status', '--porcelain').stdout == '', 'git status shows changes'
        if self.backend == 'jj':
            assert self.jj(
                'diff', '--summary').stdout == '', "jj's working change has changes"


def _write_files(root: Path, write: Mapping[str, str | bytes]) -> None:
    """Write each file under root by relative path, text with LF line endings, making its folders."""
    for path, content in write.items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            file.write_bytes(content)
        else:
            file.write_text(content, encoding='utf-8', newline='\n')


def make_writable(file: Path) -> None:
    """Make file writable, as p4 syncs files read-only."""
    file.chmod(file.stat().st_mode | stat.S_IWUSR)


def _tree(root: Path, skip: tuple[str, ...] = ()) -> dict[str, Path]:
    """The files under root, outside its top-level folders named in skip, by relative path."""
    return {file.relative_to(root).as_posix(): file for file in root.rglob('*')
            if file.is_file() and file.relative_to(root).parts[0] not in skip}


def _read_tree(root: Path, skip: tuple[str, ...] = ()) -> dict[str, bytes]:
    """The files under root, outside its top-level folders named in skip, by relative path, with content."""
    return {path: file.read_bytes() for path, file in _tree(root, skip).items()}
