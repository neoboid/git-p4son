"""The Windows checks of #396, run against scratch rsh servers and daemons only.

Run from the git-p4son checkout, with git-p4son installed: python research/windows-checks.py [--hklm] [CHECK...],
where CHECK picks checks by part of their name (rsh, cost, kill, daemon, shim, isolation, case). It changes
HKCU\\Software\\Perforce\\Environment for the isolation check and restores it exactly afterwards; a backup is written
first.
"""

import json
import os
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import traceback
import winreg
from pathlib import Path

REPO = Path.cwd()
sys.path.insert(0, str(REPO))
from integration.harness import (USER, UPSTREAM_USER, DepotBuilder, Server, Workspace,  # noqa: E402
                                 base_env, run)

P4 = shutil.which('p4')
P4D = shutil.which('p4d')
SCRIPTS = Path(sys.executable).parent / 'Scripts' if (Path(sys.executable).parent / 'Scripts').is_dir() \
    else Path(sys.executable).parent
REG_PATH = r'Software\Perforce\Environment'
results: list[tuple[str, str]] = []
# p4d 2026.1+ starts a fresh root secure by default and sets security=4 at its first startup.
OPEN_SERVER = ('security=0', 'dm.user.noautocreate=0', 'dm.user.setinitialpasswd=1', 'dm.user.resetpassword=0',
               'dm.user.hideinvalid=0', 'dm.info.hide=0', 'run.users.authorize=0')
_harness_create = Server.create.__func__  # type: ignore[attr-defined]


def open_create(cls: type[Server], root: Path, env: dict[str, str]) -> Server:
    """The harness's create, then a first start, then the pre-2026.1 defaults set offline."""
    server = _harness_create(cls, root, env)
    run(['p4', '-p', server.port, 'info'], root, env)
    for setting in OPEN_SERVER:
        run([P4D, '-r', str(root), '-J', 'off', '-L',
            'log', f'-cset {setting}'], root, env)
    return server


# type: ignore[method-assign, assignment]
Server.create = classmethod(open_create)


def heading(text: str) -> None:
    print(f'\n=== {text}', flush=True)


def note(text: str) -> None:
    print(f'  {text}', flush=True)


def record(name: str, outcome: str) -> None:
    results.append((name, outcome))
    note(f'RESULT {name}: {outcome}')


def processes() -> list[dict]:
    out = subprocess.run(['powershell', '-NoProfile', '-Command',
                          'Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine'
                          ' | ConvertTo-Json -Compress'], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def p4ds_on(root: Path) -> list[dict]:
    return [p for p in processes() if (p['Name'] or '').lower() == 'p4d.exe' and str(root) in (p['CommandLine'] or '')]


def tree(pid: int, procs: list[dict]) -> list[str]:
    lines = []

    def walk(p: int, depth: int) -> None:
        for proc in procs:
            if proc['ParentProcessId'] == p and proc['ProcessId'] != p:
                lines.append(
                    f'{"  " * depth}{proc["Name"]} [{proc["ProcessId"]}] {proc["CommandLine"]}')
                walk(proc['ProcessId'], depth + 1)
    me = next((p for p in procs if p['ProcessId'] == pid), None)
    if me:
        lines.append(f'{me["Name"]} [{pid}] {me["CommandLine"]}')
    walk(pid, 1)
    return lines


def alive(pid: int) -> bool:
    return any(p['ProcessId'] == pid for p in processes())


def try_delete(path: Path) -> str:
    """Delete path at once: 'deleted', or why not; read-only files are made writable, locked ones are reported."""
    locked: list[str] = []

    def onerror(func, p, exc):  # type: ignore[no-untyped-def]
        try:
            os.chmod(p, 0o666)
            func(p)
        except OSError as e:
            locked.append(f'{p}: {e}')
    shutil.rmtree(path, onerror=onerror)
    if locked:
        return f'NOT deleted, {len(locked)} entries failed, first: {locked[0]}'
    return 'deleted' if not path.exists() else 'NOT deleted (path still there)'


def free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def build_depot(base: Path, name: str, files: int, size: int, edits: int) -> tuple[Server, dict[str, str], Path]:
    """A unicode server at base/name/root holding files files of size bytes in change 1, then edits changes."""
    home = base / name / 'home'
    env = base_env(home, [SCRIPTS])
    server = Server.create(base / name / 'root', env)
    builder = DepotBuilder(server, base / name / 'builder-ws', env, 'seeder')
    body = ('x' * 63 + '\n') * (size // 64)
    # In batches, as p4 add takes the paths on its command line, which Windows limits to 32K characters.
    for batch in range(0, files, 200):
        builder.submit(f'initial{batch}', 'initial', {f'proj/dir{i % 10}/file{i:04}.txt': f'{i}\n{body}'
                                                      for i in range(batch, min(files, batch + 200))})
    for i in range(edits):
        builder.submit(f'edit{i}', f'edit {i}', {
                       f'proj/dir0/file{i:04}.txt': f'edit {i}\n'})
    return server, builder.env, builder.ws


def check_rsh(base: Path) -> None:
    heading('#389 1. rsh through cmd.exe, from a temp dir with spaces under the profile')
    note(f'base dir: {base}')
    note(
        f'under USERPROFILE: {str(base).lower().startswith(os.environ["USERPROFILE"].lower())}')
    env = base_env(base / 'rsh' / 'home', [SCRIPTS])
    server = Server.create(base / 'rsh' / 'sp ace root', env)
    for label, port in (('harness port (p4d)', server.port),
                        ('research port (p4d.exe, -L in quotes)',
                         f'rsh:p4d.exe -r "{server.root}" -i -J off -L "{base / "rsh" / "sp ace log"}"')):
        res = run(['p4', '-p', port, '-ztag', 'info'], base, env, check=False)
        root_line = next((line for line in res.stdout.splitlines()
                         if 'serverRoot' in line), '(none)')
        note(f'{label}: P4PORT={port}')
        note(
            f'  exit {res.returncode}, {root_line.strip()}, stderr: {res.stderr.strip()!r}')
        record(f'rsh {label}', 'works' if res.returncode ==
               0 and str(server.root) in root_line else 'FAILS')
    left = p4ds_on(server.root)
    record('rsh p4d left after commands', f'{len(left)} p4d.exe')
    record('rsh root deletable after commands', try_delete(server.root))


def time_runs(args: list[str], cwd: Path, env: dict[str, str], n: int = 20) -> float:
    times = []
    for _ in range(n):
        start = time.perf_counter()
        run(args, cwd, env)
        times.append(time.perf_counter() - start)
    return statistics.mean(times) * 1000


def check_cost(base: Path) -> None:
    heading('#389 2. cost per command, rsh against a daemon (200 files, 20 edits, 20 runs each)')
    server, env, ws = build_depot(base, 'cost', 200, 1024, 20)
    rsh_env = env
    port = free_port()
    log = base / 'cost' / 'daemon.log'
    daemon = subprocess.Popen([P4D, '-r', str(server.root), '-p', f'localhost:{port}', '-L', str(log), '-J', 'off'],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    tcp_env = {**env, 'P4PORT': f'localhost:{port}'}
    start = time.perf_counter()
    while run(['p4', 'info'], ws, tcp_env, check=False).returncode != 0:
        time.sleep(0.01)
    note(f'daemon ready in {(time.perf_counter() - start) * 1000:.0f} ms')
    try:
        commands = [('p4 info', ['p4', 'info']), ('p4 changes -m1', ['p4', 'changes', '-m1']),
                    ('p4 fstat //... (200 files)', ['p4', 'fstat', '//...'])]
        note(f'{"command":34} {"rsh":>8} {"daemon":>8}')
        for label, args in commands:
            r, d = time_runs(args, ws, rsh_env), time_runs(args, ws, tcp_env)
            note(f'{label:34} {r:6.0f}ms {d:6.0f}ms')
            record(f'cost {label}', f'rsh {r:.0f} ms, daemon {d:.0f} ms')
        for label, e in (('rsh', rsh_env), ('daemon', tcp_env)):
            times = []
            for _ in range(10):
                start = time.perf_counter()
                run(['p4', '-q', 'sync', '-f'], ws, e)
                run(['p4', '-q', 'sync', '-f'], ws, e)
                times.append(time.perf_counter() - start)
            record(
                f'cost p4 sync -f twice (200 files) {label}', f'{statistics.mean(times) * 1000:.0f} ms')
    finally:
        start = time.perf_counter()
        run(['p4', 'admin', 'stop'], ws, tcp_env, check=False)
        daemon.wait(30)
        note(
            f'daemon stopped in {(time.perf_counter() - start) * 1000:.0f} ms, exit {daemon.returncode}')


def check_kill(base: Path) -> None:
    heading('#389 3. kill p4.exe mid-sync over rsh')
    server, env, ws = build_depot(base, 'kill', 1000, 64 * 1024, 0)
    start = time.perf_counter()
    run(['p4', '-q', 'sync', '-f'], ws, env)
    full = time.perf_counter() - start
    note(f'a full sync -f of 1000 files of 64 KiB takes {full * 1000:.0f} ms')
    proc = subprocess.Popen([P4, '-q', 'sync', '-f'], cwd=ws, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(full / 3)
    for line in tree(proc.pid, processes()):
        note(f'tree: {line}')
    proc.kill()
    proc.wait()
    note(f'p4.exe killed at {full / 3 * 1000:.0f} ms, exit {proc.returncode}')
    start = time.perf_counter()
    left = p4ds_on(server.root)
    while left and time.perf_counter() - start < 10:
        time.sleep(0.1)
        left = p4ds_on(server.root)
    waited = time.perf_counter() - start
    record('kill: p4d.exe after p4.exe is killed',
           f'{len(left)} still running after {waited:.1f} s' if left else f'gone (checked within {waited:.1f} s)')
    res = run(['p4', 'sync'], ws, env, check=False)
    record('kill: next p4 sync',
           f'exit {res.returncode}, {len(res.stdout.splitlines())} lines')
    res = run(['p4', 'diff', '-se'], ws, env, check=False)
    record('kill: p4 diff -se after the next sync',
           f'{len(res.stdout.splitlines())} files differ')
    for p in left:
        subprocess.run(['taskkill', '/F', '/PID',
                       str(p['ProcessId'])], capture_output=True)
    copy = server.copy(base / 'kill' / 'root-copy')
    proc = subprocess.Popen([P4, '-q', '-p', copy.port, 'sync', '-f'], cwd=ws, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(full / 3)
    proc.kill()
    proc.wait()
    record('kill: delete the root right after the kill', try_delete(copy.root))


def check_daemon_stop(base: Path) -> None:
    heading('#389 4. stop a daemon with p4 admin stop, then delete its root at once')
    server, env, ws = build_depot(base, 'daemon', 20, 1024, 0)
    port = free_port()
    daemon = subprocess.Popen([P4D, '-r', str(server.root), '-p', f'localhost:{port}', '-L', 'log', '-J', 'off'],
                              cwd=server.root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    tcp_env = {**env, 'P4PORT': f'localhost:{port}'}
    start = time.perf_counter()
    while run(['p4', 'info'], ws, tcp_env, check=False).returncode != 0:
        time.sleep(0.01)
    record('daemon ready', f'{(time.perf_counter() - start) * 1000:.0f} ms')
    run(['p4', '-q', 'sync', '-f'], ws, tcp_env)
    note(f'root files open while idle: unknown without handle.exe; trying a delete of db.counters: '
         f'{try_delete_file(server.root / "db.counters")}')
    start = time.perf_counter()
    res = run(['p4', 'admin', 'stop'], ws, tcp_env, check=False)
    stop_returned = time.perf_counter() - start
    try:
        daemon.wait(30)
        record('admin stop', f'command {stop_returned * 1000:.0f} ms (exit {res.returncode}), p4d exited after '
               f'{(time.perf_counter() - start) * 1000:.0f} ms with {daemon.returncode}')
    except subprocess.TimeoutExpired:
        record('admin stop', 'p4d did NOT exit within 30 s')
        daemon.kill()
    record('daemon root deletable right after exit', try_delete(server.root))


def try_delete_file(path: Path) -> str:
    """Rename a file away and back, which fails while another process holds it without FILE_SHARE_DELETE."""
    moved = path.with_suffix('.probe')
    try:
        path.rename(moved)
        moved.rename(path)
        return 'not locked'
    except OSError as e:
        return f'locked ({e})'


SHIM = '''import os, subprocess, sys
def main():
    real = os.environ['P4SHIM_REAL']
    args = sys.argv[1:]
    with open(os.environ['P4SHIM_LOG'], 'a') as log:
        log.write(f'{os.getpid()} {args}\\n')
    hang = os.environ.get('P4SHIM_HANG_PORT')
    if hang:
        args = ['-p', f'127.0.0.1:{hang}', *args]
    try:
        sys.exit(subprocess.call([real, *args]))
    except KeyboardInterrupt:
        with open(os.environ['P4SHIM_LOG'], 'a') as log:
            log.write(f'{os.getpid()} KeyboardInterrupt\\n')
        sys.exit(130)
'''


def build_shim(shim_dir: Path) -> Path:
    from pip._vendor.distlib.scripts import ScriptMaker
    shim_dir.mkdir(parents=True)
    (shim_dir / 'p4shim.py').write_text(SHIM, encoding='utf-8')
    maker = ScriptMaker(None, str(shim_dir))
    maker.executable = sys.executable
    maker.variants = {''}
    made = maker.make('p4 = p4shim:main')
    note(f'shim made: {made}')
    return shim_dir / 'p4.exe'


def check_shim(base: Path) -> None:
    heading('#389 5. a p4.exe launcher shim first on PATH')
    shim_dir = base / 'shim' / 'bin'
    shim = build_shim(shim_dir)
    log = base / 'shim' / 'shim.log'
    log.touch()
    server, seeder_env, _ = build_depot(base, 'shim', 20, 1024, 2)
    ws_dir = base / 'shim' / 'ws'
    env = server.open_client(ws_dir, base_env(
        base / 'shim' / 'home', [SCRIPTS]), USER, 'ws', '//depot/proj/...')
    workspace = Workspace(ws_dir, env, 'git', server,
                          '//depot/proj/...', {}, base / 'shim')
    workspace.start_at(2)
    workspace.upstream.submit('upstream', 'upstream edit', {
                              'proj/dir1/file0001.txt': 'upstream\n'})
    shim_env = {**env, 'PATH': os.pathsep.join([str(shim_dir), env['PATH']]), 'P4SHIM_REAL': P4,
                'P4SHIM_LOG': str(log), 'PYTHONPATH': str(shim_dir)}
    note(f'where p4: {shutil.which("p4", path=shim_env["PATH"])}')
    workspace.env = shim_env
    res = workspace.p4son('sync', check=False)
    calls = log.read_text().splitlines()
    record('shim: git p4son sync runs it',
           f'sync exit {res.returncode}, shim ran {len(calls)} times, sync calls: '
           f'{sum("sync" in c for c in calls)}')
    if res.returncode:
        note(f'stdout: {res.stdout}\n  stderr: {res.stderr}')

    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen(5)
    hang_env = {**shim_env, 'P4SHIM_HANG_PORT': str(listener.getsockname()[1])}
    for how in ('kill', 'ctrl-break'):
        err_file = base / 'shim' / f'{how}.stderr'
        with open(err_file, 'wb') as err:
            proc = subprocess.Popen([str(shim), 'info'], cwd=ws_dir, env=hang_env,
                                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                                    stdout=subprocess.DEVNULL, stderr=err)
        real = None
        deadline = time.perf_counter() + 10
        while real is None and time.perf_counter() < deadline:
            procs = processes()
            lines = tree(proc.pid, procs)
            real = next((p for p in procs if (p['Name'] or '').lower() == 'p4.exe' and p['ProcessId'] != proc.pid
                         and str(listener.getsockname()[1]) in (p['CommandLine'] or '')), None)
            if proc.poll() is not None:
                break
        for line in lines:
            note(f'tree: {line}')
        if real is None:
            record(
                f'shim {how}', f'real p4.exe never seen hanging; shim exit {proc.poll()}')
            continue
        pids = {p['ProcessId'] for p in procs if p['ProcessId'] == real['ProcessId']
                or p['ParentProcessId'] == proc.pid}
        if how == 'kill':
            proc.kill()
        else:
            os.kill(proc.pid, signal.CTRL_BREAK_EVENT)
        try:
            proc.wait(10)
            code = proc.returncode
        except subprocess.TimeoutExpired:
            code = 'still running after 10 s'
            proc.kill()
        survivors = []
        for _ in range(10):
            time.sleep(0.5)
            survivors = [p['Name']
                         for p in processes() if p['ProcessId'] in pids]
            if not survivors:
                break
        record(f'shim {how}', f'launcher exit {code}, still running 5 s later: {survivors or "none"}, '
               f'shim stderr {err_file.read_text(errors="replace").strip()!r}')
        for pid in pids:
            subprocess.run(['taskkill', '/F', '/PID', str(pid)],
                           capture_output=True)
    listener.close()
    note('shim log:\n    ' + '\n    '.join(log.read_text().splitlines()[-6:]))


def read_key(hive: int) -> dict[str, tuple[object, int]] | None:
    try:
        key = winreg.OpenKey(hive, REG_PATH)
    except FileNotFoundError:
        return None
    values = {}
    with key:
        i = 0
        while True:
            try:
                name, value, kind = winreg.EnumValue(key, i)
            except OSError:
                break
            values[name] = (value, kind)
            i += 1
    return values


def write_key(hive: int, values: dict[str, tuple[object, int]] | None) -> None:
    if values is None:
        try:
            current = read_key(hive) or {}
            with winreg.OpenKey(hive, REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
                for name in current:
                    winreg.DeleteValue(key, name)
            winreg.DeleteKey(hive, REG_PATH)
        except FileNotFoundError:
            pass
        return
    with winreg.CreateKeyEx(hive, REG_PATH, 0, winreg.KEY_ALL_ACCESS) as key:
        for name in list((read_key(hive) or {})):
            if name not in values:
                winreg.DeleteValue(key, name)
        for name, (value, kind) in values.items():
            winreg.SetValueEx(key, name, 0, kind, value)


def check_isolation(base: Path, hklm: bool) -> None:
    heading('#390 isolation against registry values')
    hives = [('HKCU', winreg.HKEY_CURRENT_USER, [])] + \
        ([('HKLM', winreg.HKEY_LOCAL_MACHINE, ['-s'])] if hklm else [])
    saved = {name: read_key(hive) for name, hive, _ in hives}
    backup = base.parent / f'p4son-registry-backup-{os.getpid()}.json'
    backup.write_text(json.dumps(
        {k: v for k, v in saved.items()}, indent=1), encoding='utf-8')
    note(f'registry before: {saved}')
    note(f'backup written to {backup}')
    work = base / 'iso'
    env = base_env(work / 'home', [SCRIPTS])
    server = Server.create(work / 'root', env)
    ws = work / 'ws'
    try:
        plain = {k: v for k, v in os.environ.items() if not k.startswith('P4')}
        decoys = {'P4PORT': '127.0.0.1:1', 'P4CONFIG': '.p4config-registry-decoy',
                  'P4ENVIRO': str(work / 'registry-p4enviro')}
        for name, hive, flag in hives:
            for var, value in decoys.items():
                res = subprocess.run(
                    [P4, 'set', *flag, f'{var}={value}'], env=plain, capture_output=True, text=True)
                note(
                    f'p4 set {" ".join(flag)} {var}={value}: exit {res.returncode} {res.stderr.strip()}')
            note(f'{name} now: {read_key(hive)}')
        (work / 'registry-p4enviro').write_text(
            'P4PORT=127.0.0.1:3\nP4USER=registry-enviro\n', encoding='utf-8')
        # In ws's parent, which p4's P4CONFIG search reaches from ws.
        (work / decoys['P4CONFIG']
         ).write_text('P4PORT=127.0.0.1:2\n', encoding='utf-8')
        note(f'p4 set with no P4 variables in the environment:\n    ' + '\n    '.join(
            subprocess.run([P4, 'set'], env=plain, cwd=work, capture_output=True, text=True).stdout.splitlines()))

        env = server.open_client(ws, env, USER, 'ws', '//depot/...')
        record('pre-write check (Server.check) with registry decoys',
               'passed (open_client ran it)')
        out = run(['p4', 'set'], ws, env).stdout
        note('p4 set in the harness environment:\n    ' +
             '\n    '.join(out.splitlines()))
        for var in decoys:
            line = next((line for line in out.splitlines()
                        if line.startswith(f'{var}=')), '(not listed)')
            marked = line.endswith('(set)') or line.endswith('(set -s)')
            record(f'env beats registry for {var}',
                   f'{"NO, " if marked else ""}{line}')
        registry_lines = [line for line in out.splitlines(
        ) if line.endswith(('(set)', '(set -s)'))]
        record('registry values still applying',
               ', '.join(registry_lines) or 'none')
        info = run(['p4', '-ztag', 'info'], ws, env).stdout
        root_line = next((line for line in info.splitlines()
                         if 'serverRoot' in line), '(none)')
        record('p4 -ztag info serverRoot', root_line.strip())

        before = read_key(winreg.HKEY_CURRENT_USER)
        res = run(['p4', 'set', 'P4DIFF=p4son-windows-check'],
                  ws, env, check=False)
        enviro = Path(env['P4ENVIRO'])
        in_file = enviro.exists() and 'p4son-windows-check' in enviro.read_text(errors='replace')
        in_reg = 'P4DIFF' in (read_key(winreg.HKEY_CURRENT_USER) or {
        }) and 'P4DIFF' not in (before or {})
        record('P4ENVIRO redirects p4 set', f'exit {res.returncode}, in P4ENVIRO file: {in_file}, '
               f'in HKCU: {in_reg}')
        if enviro.exists():
            note(f'P4ENVIRO file:\n    ' +
                 '\n    '.join(enviro.read_text(errors='replace').splitlines()))
    finally:
        for name, hive, _ in hives:
            write_key(hive, saved[name])
            after = read_key(hive)
            record(f'{name} restored', 'exactly' if after ==
                   saved[name] else f'DIFFERS: {after}')
        if all(read_key(hive) == saved[name] for name, hive, _ in hives):
            backup.unlink()


def check_case(base: Path) -> None:
    heading('#391 a fresh root\'s case handling, and a case-only rename')
    for label, flags in (('default', []), ('-C1', ['-C1'])):
        root = base / 'case' / label
        root.mkdir(parents=True)
        res = run([P4D, '-r', str(root), *flags, '-L', 'log', '-J', 'off', '-xi'], root, base_env(
            base / 'case' / 'home', [SCRIPTS]), check=False)
        if res.returncode:
            record(
                f'case {label} root', f'p4d -xi exit {res.returncode}: {res.stderr.strip() or res.stdout.strip()}')
            continue
        env = {**base_env(base / 'case' / f'home-{label}',
                          [SCRIPTS]), 'P4PORT': Server(root).port}
        info = run(['p4', '-ztag', 'info'], root, env).stdout
        handling = next((line for line in info.splitlines()
                        if 'caseHandling' in line), '(none)')
        record(f'case {label} root', handling.strip())
    env = base_env(base / 'case' / 'home-rename', [SCRIPTS])
    server = Server.create(base / 'case' / 'rename-root', env)
    builder = DepotBuilder(server, base / 'case' / 'rename-ws', env, 'seeder')
    builder.submit('initial', 'initial', {
                   'proj/Dir/File.txt': 'one\n', 'proj/Other.txt': 'two\n'})
    w, e = builder.ws, builder.env

    def p4(*args: str) -> str:
        res = run(['p4', *args], w, e, check=False)
        return f'exit {res.returncode}: {(res.stdout + res.stderr).strip()}'

    note(
        f'fstat in another case: {p4("-ztag", "fstat", "-T", "depotFile", "//depot/proj/dir/file.txt")}')
    note(f'p4 edit: {p4("edit", "//depot/proj/Dir/File.txt")}')
    record('case-only p4 move', p4('move',
           '//depot/proj/Dir/File.txt', '//depot/proj/Dir/file.txt'))
    note(f'opened: {p4("opened")}')
    p4('revert', '//...')
    note(f'p4 delete: {p4("delete", "//depot/proj/Other.txt")}')
    (w / 'proj' / 'other.txt').write_text('two\n', encoding='utf-8')
    record('case-only delete and add in one change',
           p4('add', str(w / 'proj' / 'other.txt')))
    note(f'opened: {p4("opened")}')
    p4('revert', '//...')
    note(f'depot after revert: {p4("files", "//depot/...")}')


def main() -> None:
    hklm = '--hklm' in sys.argv
    print(
        f'p4: {run(["p4", "-V"], REPO, dict(os.environ)).stdout.splitlines()[-1]}')
    print(
        f'p4d: {next(line for line in run(["p4d", "-V"], REPO, dict(os.environ)).stdout.splitlines() if "Rev." in line)}')
    print(f'python: {sys.version}')
    print(f'git-p4son scripts dir: {SCRIPTS}')
    base = Path(tempfile.mkdtemp(prefix='p4son windows checks '))

    def isolation(b: Path) -> None:
        check_isolation(b, hklm)
    checks = [check_rsh, check_cost, check_kill,
              check_daemon_stop, check_shim, isolation, check_case]
    only = [a for a in sys.argv[1:] if not a.startswith('--')]
    if only:
        checks = [c for c in checks if any(
            name in c.__name__ for name in only)]
    try:
        for check in checks:
            try:
                check(base)
            except Exception:
                note('FAILED:\n' + traceback.format_exc())
                results.append(
                    (getattr(check, '__name__', 'check'), 'FAILED, see above'))
    finally:
        heading('Summary')
        for name, outcome in results:
            print(f'- {name}: {outcome}')
        print(f'\nscratch dir left for inspection: {base}')


if __name__ == '__main__':
    main()
