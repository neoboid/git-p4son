"""Checks of the harness's own readers, which every scenario's expectations come from."""

import os
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from integration.harness import (USER, WINDOWS, WINDOWS_KILLED, Server, Workspace, base_env, check_room_for_jj,
                                 check_released, local_text, remove_scenario, run, ztag)


def test_a_new_server_lets_anyone_in_and_shows_its_root(tmp_path: Path) -> None:
    env = base_env(tmp_path / 'home', [])
    server = Server.create(tmp_path / 'root', env)
    env = {**env, 'P4PORT': server.port, 'P4USER': 'newcomer'}

    server.check(env, tmp_path)
    assert run(['p4', 'depots'], tmp_path,
               env).stdout.startswith('Depot depot ')


@pytest.mark.skipif(not WINDOWS, reason="jj's path limit is Windows' 260 characters")
def test_a_workspace_too_deep_for_jj_on_windows_is_refused() -> None:
    check_room_for_jj(Path('C:/' + 'x' * 95, 'ws'))
    with pytest.raises(RuntimeError, match='too deep for jj'):
        check_room_for_jj(Path('C:/' + 'x' * 96, 'ws'))


@pytest.mark.backends('git')
def test_depot_files_holds_each_file_exactly_and_only_the_view(workspace: Workspace) -> None:
    change = workspace.upstream.submit('edges', 'A file without a last newline, and one outside the view', write={
        'proj/no-newline.txt': 'no newline at end',
        'other/outside.txt': 'outside the view\n',
    })

    files = workspace.depot_files(change)

    assert files['no-newline.txt'] == b'no newline at end'
    assert 'outside.txt' not in files and not any(
        path.startswith('..') for path in files)


@pytest.mark.backends('git')
def test_local_text_is_how_p4_and_write_text_write_text_here(workspace: Workspace, tmp_path: Path) -> None:
    written = tmp_path / 'written.txt'
    written.write_text('one\ntwo\n', encoding='utf-8')

    synced = workspace.depot_files(workspace.changes['initial'])

    assert synced['readme.txt'] == local_text('A project\n')
    assert written.read_bytes() == local_text('one\ntwo\n')


@pytest.mark.backends('git')
def test_submit_writes_bytes_as_they_are_and_adds_with_the_types_given(workspace: Workspace) -> None:
    wide = 'wide \u00e9\n'.encode('utf-16')
    change = workspace.upstream.submit('typed', 'Typed and binary files', write={
        'proj/blob.bin': b'\0\x01\xff',
        'proj/run.sh': '#!/bin/sh\n',
        'proj/wide.txt': wide,
    }, types={'proj/run.sh': 'text+x', 'proj/wide.txt': 'binary'})

    types = workspace.types(f'//depot/proj/...@{change}')
    assert types['//depot/proj/run.sh'] == 'text+x'
    assert types['//depot/proj/wide.txt'] == 'binary'
    files = workspace.depot_files(change)
    assert files['blob.bin'] == b'\0\x01\xff'
    assert files['wide.txt'] == wide


@pytest.mark.backends('git')
def test_submit_adds_edits_and_deletes_more_paths_than_a_command_line_holds(workspace: Workspace) -> None:
    upstream = workspace.upstream
    name = 'proj/many/' + 'x' * 100 + '{:05}.txt'
    if sys.platform == 'win32':
        limit = 32_767
    else:
        limit = os.sysconf('SC_ARG_MAX')
    paths = [name.format(i) for i in range(
        limit // len(str(upstream.ws / name)) + 1)]

    added = upstream.submit('many', 'Add many files',
                            write=dict.fromkeys(paths, 'one\n'))
    edited = upstream.submit('many-edit', 'Edit them',
                             write=dict.fromkeys(paths, 'two\n'))
    deleted = upstream.submit('many-delete', 'Delete them', delete=paths)

    for change, action in ((added, 'add'), (edited, 'edit'), (deleted, 'delete')):
        revisions = ztag(workspace.p4('-ztag', 'files',
                         f'//depot/proj/many/...@={change}').stdout)
        assert [revision['action']
                for revision in revisions] == [action] * len(paths)


@pytest.mark.backends('git')
def test_an_interrupt_set_again_stops_the_next_plain_sync_after_it(workspace: Workspace) -> None:
    change = workspace.upstream.submit('three', 'Three files', write={
        f'proj/three/{name}.txt': f'{name}\n' for name in ('a', 'b', 'c')})
    three = f'//depot/proj/three/...@{change}'
    synced = []
    for _ in range(2):
        workspace.interrupt_next_p4_sync(after=1)
        assert workspace.run('p4', 'sync', three, check=False).returncode != 0
        synced.append(sorted(workspace.have()))

    workspace.p4('sync', three)

    assert synced == [['//depot/proj/three/a.txt'],
                      ['//depot/proj/three/a.txt', '//depot/proj/three/b.txt']]
    assert sorted(workspace.have()) == [
        f'//depot/proj/three/{name}.txt' for name in ('a', 'b', 'c')]


@pytest.mark.backends('git')
def test_a_kill_from_a_venv_python_kills_what_ran_p4(workspace: Workspace, tmp_path: Path,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    caller = sys.executable
    venv = tmp_path / 'venv'
    run([caller, '-m', 'venv', '--without-pip', str(venv)], tmp_path, workspace.env)
    monkeypatch.setattr(sys, 'executable', str(
        venv / ('Scripts/python.exe' if WINDOWS else 'bin/python')))
    workspace.interrupt_next_p4_sync(after=1, kill=True)

    done = workspace.run(caller, '-c', 'import subprocess; subprocess.run(["p4", "sync"]); print("survived")',
                         check=False)

    assert 'survived' not in done.stdout
    if sys.platform == 'win32':
        assert done.returncode == WINDOWS_KILLED
    else:
        assert done.returncode == -signal.SIGKILL


@pytest.mark.backends('jj')
def test_changed_lists_a_nested_path_with_forward_slashes(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['initial'])
    main = workspace.dir / 'src/main.c'
    main.chmod(0o644)
    main.write_text('int main() { return 5; }\n', encoding='utf-8')

    assert workspace.changed() == ['src/main.c']


def test_a_scenario_is_removed_with_all_it_holds_read_only_files_too(tmp_path: Path) -> None:
    scenario = tmp_path / 's'
    (scenario / 'ws' / 'src').mkdir(parents=True)
    main = scenario / 'ws' / 'src' / 'main.c'
    main.write_text('int main;\n', encoding='utf-8')
    main.chmod(stat.S_IREAD)

    remove_scenario(scenario)

    assert not scenario.exists()


def test_a_released_root_stays_where_it_is(tmp_path: Path) -> None:
    root = tmp_path / 'root'
    root.mkdir()
    (root / 'db.have').write_text('', encoding='utf-8')

    check_released(root)

    assert (root / 'db.have').exists()


def test_a_root_that_moves_back_only_on_a_second_try_is_released(tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / 'root'
    root.mkdir()
    rename = Path.rename
    failed: list[Path] = []

    def rename_back_failing_once(self: Path, target: Path) -> Path:
        if self.name == 'root-released' and not failed:
            failed.append(self)
            raise PermissionError(13, 'scanned')
        return rename(self, target)
    monkeypatch.setattr(Path, 'rename', rename_back_failing_once)

    check_released(root, wait=2.0)

    assert failed and root.exists() and not (tmp_path / 'root-released').exists()


@pytest.mark.skipif(not WINDOWS, reason='only Windows refuses to move a folder a process holds a file in')
def test_a_root_a_p4d_still_holds_is_refused_by_name(tmp_path: Path) -> None:
    env = base_env(tmp_path / 'home', [])
    server = Server.create(tmp_path / 'root', env)
    with socket.socket() as probe:
        probe.bind(('localhost', 0))
        port = f'localhost:{probe.getsockname()[1]}'
    p4d = subprocess.Popen(server.daemon(port), env=env,
                           stdout=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 30
        while run(['p4', '-p', port, '-u', USER, 'info'], tmp_path, env, check=False).returncode != 0:
            assert p4d.poll() is None and time.monotonic() < deadline, 'p4d did not start'
            time.sleep(0.1)
        with pytest.raises(AssertionError, match='p4d'):
            check_released(tmp_path / 'root', wait=0.5)
        assert (tmp_path / 'root' / 'db.have').exists()
    finally:
        p4d.kill()
        p4d.wait()
