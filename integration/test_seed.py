"""The manual entry point that builds the seed into a folder, to look at with P4V or p4."""

import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from integration.harness import (CLIENT_FIELDS, COLLEAGUE_USER, INTERRUPT, NEW_GROUP, SEED_USER, UPSTREAM_USER, USER,
                                 WINDOWS, Run, base_env, run, ztag)
from integration.seed import PROJECT, _join

REPO = Path(__file__).resolve().parent.parent


def entry_point(*args: str) -> list[str]:
    return [sys.executable, '-m', 'integration.seed', *args]


def entry_env(home: Path) -> dict[str, str]:
    return {**base_env(home, []), 'PYTHONPATH': str(REPO)}


def seed(*args: str, home: Path, check: bool = True) -> Run:
    return run(entry_point(*args), REPO, entry_env(home), check=check)


def printed(output: str, label: str) -> str:
    """The value on output's line that starts with label and a colon."""
    return next(line.split(':', 1)[1].strip() for line in output.splitlines() if line.startswith(f'{label}:'))


def printed_changes(output: str) -> dict[str, int]:
    return {name: int(number) for number, name in re.findall(r'^ {2}(\d+) {2}(\w+)$', output, re.MULTILINE)}


def printed_command(output: str, after: str) -> str:
    lines = output.splitlines()
    return lines[lines.index(after) + 1].strip()


def run_as_pasted(command: str, cwd: Path) -> str:
    """Run a printed command through the platform's shell, as a developer whose p4 settings set no charset."""
    shell = ['pwsh', '-NoProfile', '-NonInteractive', '-Command',
             command] if WINDOWS else ['sh', '-c', command]
    return run(shell, cwd, {**base_env(cwd / 'home', []), 'P4CHARSET': 'none'}).stdout


@pytest.fixture(scope='module')
def built(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    """A seed built by the entry point, and what it printed; the tests that use it only read the depot."""
    work = tmp_path_factory.mktemp('built')
    return work, seed(str(work / "the dev's seed"), home=work / 'home').stdout


def test_seed_prints_a_port_that_lists_the_seeds_changelists(built: tuple[Path, str]) -> None:
    work, out = built

    assert printed(out, 'Server root') == str(work / "the dev's seed" / 'root')
    changes = printed_changes(out)
    listed = run_as_pasted(printed_command(
        out, 'List the changelists:'), work)
    assert {int(number) for number in re.findall(
        r'^Change (\d+) ', listed, re.MULTILINE)} == set(changes.values())
    assert {'initial', 'edits', 'deletes'} <= set(changes)


def test_seed_has_the_users_scenarios_use(tmp_path: Path) -> None:
    out = seed(str(tmp_path / 'seed'), home=tmp_path / 'home').stdout

    users = ztag(run(['p4', '-p', printed(out, 'P4PORT'), '-u', SEED_USER, '-ztag', 'users'], tmp_path,
                     base_env(tmp_path / 'home', [])).stdout)

    assert {user['User'] for user in users} == {
        SEED_USER, UPSTREAM_USER, COLLEAGUE_USER, USER}


def test_seed_prints_a_command_that_creates_a_client_for_dev(built: tuple[Path, str]) -> None:
    work, out = built
    env = base_env(work / 'home', [])

    run_as_pasted(printed_command(
        out, 'Create a client for dev over the project:'), work)

    p4 = ['p4', '-p', printed(out, 'P4PORT'), '-u', USER]
    spec = run([*p4, 'client', '-o', f'{USER}-ws'], work, env).stdout
    assert f'\t{PROJECT} //{USER}-ws/...\n' in spec
    assert f'Owner:\t{USER}\n' in spec
    for name, value in CLIENT_FIELDS.items():
        assert f'\n{name}:\t{value}' in spec
    run([*p4, '-c', f'{USER}-ws', 'sync', '-n'], work, env)


def test_seed_quotes_each_word_so_the_shell_passes_it_whole(tmp_path: Path) -> None:
    words = ['-foo.bar', '-p', "it's", 'a b',
             '$x', '@x', 'x;y', 'a&b', '`x', 'é/ü', '']

    # PowerShell runs a quoted program path only after its call operator.
    call = '& ' if WINDOWS else ''
    out = run_as_pasted(call + _join([sys.executable, '-c', 'import sys; print(ascii(sys.argv[1:]))', *words]),
                        tmp_path)

    assert out.strip() == ascii(words)


def test_seed_refuses_a_folder_that_is_not_empty(tmp_path: Path) -> None:
    folder = tmp_path / 'seed'
    folder.mkdir()
    (folder / 'mine.txt').write_text('keep me\n', encoding='utf-8')

    refused = seed(str(folder), home=tmp_path / 'home', check=False)

    assert refused.returncode != 0
    assert 'is not an empty folder' in refused.stderr
    assert [path.name for path in folder.iterdir()] == ['mine.txt']


def test_seed_serve_fails_when_p4d_cannot_listen(tmp_path: Path) -> None:
    with socket.socket() as taken:
        taken.bind(('localhost', 0))
        taken.listen()

        refused = seed(str(tmp_path / 'seed'), '--serve', str(taken.getsockname()[1]), home=tmp_path / 'home',
                       check=False)

    assert refused.returncode != 0
    assert re.search(r'Address already in use|WSAEADDRINUSE',
                     refused.stdout + refused.stderr)


def test_seed_serves_the_root_on_localhost_until_interrupted(tmp_path: Path) -> None:
    with socket.socket() as probe:
        probe.bind(('localhost', 0))
        port = probe.getsockname()[1]
    env = base_env(tmp_path / 'home', [])
    info = ['p4', '-p', f'localhost:{port}', '-u', USER, '-ztag', 'info']
    server = subprocess.Popen(entry_point(str(tmp_path / 'seed'), '--serve', str(port)), cwd=REPO,
                              env=entry_env(tmp_path / 'home'), stdout=subprocess.PIPE, text=True,
                              creationflags=NEW_GROUP)
    try:
        deadline = time.monotonic() + 30
        while (answered := run(info, tmp_path, env, check=False)).returncode != 0 and time.monotonic() < deadline:
            time.sleep(0.2)
        assert ztag(answered.stdout)[0]['serverRoot'] == str(
            tmp_path / 'seed' / 'root')
    finally:
        server.send_signal(INTERRUPT)
        try:
            out, _ = server.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            server.kill()
            run(['p4', '-p', f'localhost:{port}', '-u', USER,
                'admin', 'stop'], tmp_path, env, check=False)
            raise

    assert server.returncode == 0
    assert printed(out, 'P4PORT') == f'localhost:{port}'
    assert run(info, tmp_path, env, check=False).returncode != 0
    log = (tmp_path / 'seed' / 'root' /
           'log').read_text(encoding='utf-8', errors='replace')
    assert 'Perforce Server shutdown' in log, 'p4d shut down rather than being killed'
