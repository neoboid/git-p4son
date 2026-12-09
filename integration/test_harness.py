"""Checks of the harness's own readers, which every scenario's expectations come from."""

import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from integration import harness
from integration.harness import (USER, WINDOWS, WINDOWS_KILLED, Run, Server, Workspace, _read_events, base_env,
                                 check_room_for_jj, check_released, local_text, remove_scenario, run, ztag)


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


def _events(*events: dict[str, Any]) -> list[dict[str, Any]]:
    """events as a log file holds them, each with the fields every event has."""
    return [{'parent': None, 'depth': 0, 't': 0.0, 'quiet': False, **event} for event in events]


_A_RUN = _events(
    {'kind': 'job_start', 'job': 1, 'title': 'git p4son sync', 'root': True},
    {'kind': 'job_start', 'job': 2, 'parent': 1,
        'title': 'Resuming the interrupted sync: 1 changelist left'},
    {'kind': 'command', 'job': 2, 'line': ' p4 -L en sync //ws/...@3', 'truncate': True},
    {'kind': 'command', 'job': 2, 'line': ' git add .', 'truncate': True},
    {'kind': 'item', 'job': 2, 'item': {'shape': 'files', 'label': 'Files not synced (git-ignored and writable)',
                                        'files': [{'path': 'Tools/Tool.dll', 'change': 'add'}]}, 'report': True},
    {'kind': 'job_end', 'job': 2, 'parent': 1, 'status': 'ok', 'message': 'Done',
     'report': [{'shape': 'items', 'label': 'Next steps', 'entries': ['git add .']}]},
    {'kind': 'job_end', 'job': 1, 'status': 'error', 'message': '', 'failed_in': 2,
     'failure': {'stack': [{'job': 2, 'title': 'Resuming', 'items': [
         {'shape': 'items', 'label': 'Refused', 'entries': ['src/e.c']}]}],
         'items': [], 'error': ['The folders above were made'], 'advice': ['Run "git p4son sync"']}})


def test_a_run_finds_a_job_by_the_start_of_its_title() -> None:
    done = Run(['git', 'p4son', 'sync'], 1, '', '', events=_A_RUN)

    assert done.job('Resuming the interrupted sync')['message'] == 'Done'
    with pytest.raises(AssertionError, match='0 jobs'):
        done.job('Syncing')


def test_a_run_lists_what_its_items_name_and_its_commands() -> None:
    done = Run(['git', 'p4son', 'sync'], 1, '', '', events=_A_RUN)

    assert done.listed('git-ignored and writable') == ['Tools/Tool.dll']
    assert done.listed('Next steps') == ['git add .']
    assert done.listed('Refused') == ['src/e.c']
    assert done.listed('Nothing') == []
    assert done.commands('p4') == ['p4 -L en sync //ws/...@3']
    assert done.failure is not None and done.failure['error'] == [
        'The folders above were made']
    assert Run(['git', 'p4son', 'sync'], 0, '', '',
               events=_A_RUN[:-1]).failure is None


def test_a_log_file_s_events_leave_out_a_line_a_kill_cut_short() -> None:
    text = ''.join(json.dumps(event) +
                   '\n' for event in _A_RUN) + '{"kind": "comm'

    assert _read_events(text) == _A_RUN


def test_a_run_that_records_a_violation_fails_with_its_log(tmp_path: Path) -> None:
    log = tmp_path / 'run.jsonl'
    done = Run(['git', 'p4son', 'sync'], 0, '', '', log=log,
               events=_events({'kind': 'violation', 'job': 2, 'text': 'ran a command and started a job'}))

    assert f'log {log}' in str(done)
    with pytest.raises(AssertionError, match=f'ran a command and started a job.*{re.escape(str(log))}'):
        done.check_no_violation()


def test_a_run_refuses_to_list_an_item_that_lists_nothing() -> None:
    done = Run(['git', 'p4son', 'sync'], 0, '', '', events=_events(
        {'kind': 'item', 'job': 1, 'item': {'shape': 'fact', 'label': 'Base', 'value': 'CL 1'}, 'report': False}))

    with pytest.raises(AssertionError, match="'Base' is a fact"):
        done.listed('Base')


def test_a_p4son_run_reads_the_log_file_it_wrote(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['initial'])

    done = workspace.p4son('sync', str(workspace.changes['initial']))

    assert done.log is not None and done.log.parent == workspace.dir / '.git-p4son' / 'logs'
    assert done.job('Sync')['status'] == 'ok'
    assert done.failure is None


def test_a_p4son_run_that_records_a_violation_fails_with_its_log(workspace: Workspace,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    workspace.start_at(workspace.changes['initial'])
    violation = {'kind': 'violation', 'job': 1, 'parent': None,
                 'depth': 0, 'quiet': False, 'text': 'broke a rule'}
    monkeypatch.setattr(harness, '_read_events', lambda text: [violation])

    with pytest.raises(AssertionError, match=r'broke a rule, in .*\.git-p4son.logs.*\.jsonl'):
        workspace.p4son('update', '999999')
