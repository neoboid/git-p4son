"""Scenarios for the edge cases of resuming or giving up an interrupted sync."""

import os
from pathlib import Path

import pytest

from integration.harness import Run, Workspace, local_text


def _writable(file: Path) -> bool:
    return os.access(file, os.W_OK)


def _start_at_the_newest(workspace: Workspace) -> int:
    """Start the workspace at the seed's newest changelist, so a sync to one submitted since syncs its files only."""
    newest = max(workspace.changes.values())
    workspace.start_at(newest)
    return newest


def _interrupt_after_first(workspace: Workspace, change: int) -> None:
    """Sync change, interrupted once p4 has synced the first of its files."""
    workspace.interrupt_next_p4_sync(after=1)
    assert workspace.p4son('sync', str(change), check=False).returncode != 0


def test_an_add_removed_while_interrupted_is_synced_again(workspace: Workspace) -> None:
    _start_at_the_newest(workspace)
    adds = workspace.upstream.submit('adds', 'Add three sources', write={
        f'proj/src/{name}.c': f'int {name}() {{ return 0; }}\n' for name in ('d', 'e', 'f')})
    _interrupt_after_first(workspace, adds)
    assert (workspace.dir / 'src/d.c').exists()

    workspace.git('clean', '-fdq', '--', 'src')
    assert not (workspace.dir / 'src/d.c').exists()

    workspace.p4son('sync')

    assert workspace.files() == workspace.depot_files(adds)
    assert workspace.last_synced() == adds
    assert workspace.p4(
        'diff', '-se', str(workspace.dir / 'src' / '...')).stdout == ''
    workspace.assert_clean()


@pytest.mark.backends('jj')
def test_adds_left_behind_by_a_jj_new_on_the_recorded_tip_are_synced_again(workspace: Workspace) -> None:
    _start_at_the_newest(workspace)
    adds = workspace.upstream.submit('adds', 'Add three sources', write={
        f'proj/src/{name}.c': f'int {name}() {{ return 0; }}\n' for name in ('d', 'e', 'f')})
    _interrupt_after_first(workspace, adds)

    workspace.jj('new', 'main')
    assert not (workspace.dir / 'src/d.c').exists()

    workspace.p4son('sync')

    assert workspace.files() == workspace.depot_files(adds)
    assert workspace.last_synced() == adds
    workspace.assert_clean()


def test_a_file_made_writable_before_p4_reached_it_resumes_in_one_run(workspace: Workspace) -> None:
    _start_at_the_newest(workspace)
    change = workspace.upstream.submit('edit_main', 'Add a and edit main', write={
        'proj/src/a.c': 'int a() { return 0; }\n',
        'proj/src/main.c': 'int main() { return a(); }\n',
    })
    _interrupt_after_first(workspace, change)
    assert workspace.have()[
        '//depot/proj/src/main.c'] == 2, 'the resume has main.c left to update'
    (workspace.dir / 'src/main.c').chmod(0o644)

    workspace.p4son('sync')

    assert workspace.files() == workspace.depot_files(change)
    assert workspace.last_synced() == change
    assert not _writable(workspace.dir / 'src/main.c')
    workspace.assert_clean()


def _tool_over_a_writable_ignored_file(workspace: Workspace) -> tuple[Path, int]:
    """Write Tools/Tool.dll, git-ignored and writable, then submit a changelist upstream that adds it as a +w file,
    after Config/Added.ini; the local file and the changelist."""
    _start_at_the_newest(workspace)
    tool = workspace.dir / 'Tools/Tool.dll'
    tool.parent.mkdir()
    tool.write_bytes(b'built here')
    change = workspace.upstream.submit('tool', 'Add a setting and a tool', write={
        'proj/Config/Added.ini': '[Added]\n',
        'proj/Tools/Tool.dll': b'\0built upstream\0',
    })
    assert workspace.types(
        '//depot/proj/Tools/...')['//depot/proj/Tools/Tool.dll'] == 'binary+w'
    return tool, change


def _assert_tool_kept(workspace: Workspace, tool: Path, change: int, done: Run) -> None:
    assert tool.read_bytes() == b'built here'
    assert done.job(
        'Files not synced (git-ignored and writable)')['status'] == 'warn'
    assert done.listed('Not synced') == ['Tools/Tool.dll']
    assert workspace.files() == workspace.depot_files(
        change) | {'Tools/Tool.dll': b'built here'}
    assert workspace.last_synced() == change
    workspace.assert_clean()


def test_a_w_add_over_a_writable_ignored_file_is_kept_and_listed_as_not_synced(workspace: Workspace) -> None:
    tool, change = _tool_over_a_writable_ignored_file(workspace)

    synced = workspace.p4son('sync', str(change))

    _assert_tool_kept(workspace, tool, change, synced)


def test_a_resume_keeps_a_writable_ignored_file_where_p4_adds_a_w_file(workspace: Workspace) -> None:
    tool, change = _tool_over_a_writable_ignored_file(workspace)
    _interrupt_after_first(workspace, change)
    assert '//depot/proj/Tools/Tool.dll' not in workspace.have(), 'the resume has Tool.dll left to add'

    resumed = workspace.p4son('sync')

    _assert_tool_kept(workspace, tool, change, resumed)


_LISTED = {'folder': 'Folders', 'symlink': 'Symlinks'}
_REFUSALS = {'folder': 'The folders above were made while the sync was interrupted',
             'symlink': 'The files above are symlinks made or changed while the sync was interrupted'}


@pytest.mark.parametrize('kind', ['folder', 'symlink'])
@pytest.mark.parametrize('command', [('sync',), ('sync', '--abort')])
def test_a_folder_or_symlink_where_p4_adds_a_file_is_refused_by_name(
        workspace: Workspace, kind: str, command: tuple[str, ...]) -> None:
    _start_at_the_newest(workspace)
    adds = workspace.upstream.submit('adds', 'Add three sources', write={
        f'proj/src/{name}.c': f'int {name}() {{ return 0; }}\n' for name in ('d', 'e', 'f')})
    _interrupt_after_first(workspace, adds)
    in_the_way = workspace.dir / 'src/e.c'
    if kind == 'folder':
        in_the_way.mkdir()
        (in_the_way / 'inside.txt').write_text('mine\n', encoding='utf-8')
    else:
        in_the_way.symlink_to('nowhere')
    progress = workspace.dir / '.git-p4son' / 'sync-progress.toml'

    refused = workspace.p4son(*command, check=False)

    assert refused.returncode != 0
    assert refused.failure is not None
    assert ' '.join(refused.failure['error']).startswith(_REFUSALS[kind])
    assert refused.listed(_LISTED[kind]) == ['src/e.c']
    assert progress.exists()
    if kind == 'folder':
        assert (in_the_way / 'inside.txt').read_text(encoding='utf-8') == 'mine\n'
    else:
        assert os.readlink(in_the_way) == 'nowhere'


def _give_up_after_writable(workspace: Workspace, path: str) -> tuple[dict[str, bytes], dict[str, int], int, Run]:
    """Interrupt a sync once p4 has synced path, its pass's first file, make path writable, then give the sync up; the
    files and have-list before, the changelist started at, and the abort's run."""
    newest = _start_at_the_newest(workspace)
    before, have = workspace.depot_files(newest), workspace.have()
    change = workspace.upstream.submit('pass', 'A pass to give up', write={
        f'proj/{path}': 'synced first\n', 'proj/src/main.c': 'int main() { return 4; }\n',
        'proj/src/z.c': 'int z() { return 0; }\n'})
    _interrupt_after_first(workspace, change)
    assert workspace.have().get(f'//depot/proj/{path}') == have.get(f'//depot/proj/{path}', 0) + 1, \
        f'p4 synced {path} before the interruption'
    (workspace.dir / path).chmod(0o644)
    return before, have, newest, workspace.p4son('sync', '--abort')


@pytest.mark.parametrize('path', ['src/a0.c', 'src/main.c'])
def test_an_abort_replaces_a_synced_file_made_writable_since(workspace: Workspace, path: str) -> None:
    before, have, newest, _ = _give_up_after_writable(workspace, path)

    assert workspace.files() == before
    assert workspace.have() == have
    assert workspace.last_synced() == newest
    workspace.assert_clean()


def test_an_abort_keeps_a_git_ignored_add_made_writable_since(workspace: Workspace) -> None:
    before, have, newest, aborted = _give_up_after_writable(
        workspace, 'Logs/x.log')

    assert aborted.job(
        'Files not synced (git-ignored and writable)')['status'] == 'warn'
    assert aborted.listed('Not synced') == ['Logs/x.log']
    assert workspace.files() == before | {
        'Logs/x.log': local_text('synced first\n')}
    assert workspace.have() == have | {'//depot/proj/Logs/x.log': 1}
    assert workspace.last_synced() == newest
    workspace.assert_clean()


def test_a_resume_through_a_later_pass_reports_no_change_for_a_synced_file_made_writable(
        workspace: Workspace) -> None:
    _start_at_the_newest(workspace)
    first = workspace.upstream.submit('first', 'Add a0 and z', write={
        'proj/src/a0.c': 'int a0() { return 1; }\n', 'proj/src/z.c': 'int z() { return 0; }\n'})
    second = workspace.upstream.submit('second', 'Change a0', write={
        'proj/src/a0.c': 'int a0() { return 2; }\n'})
    workspace.interrupt_next_p4_sync(after=1)
    assert workspace.p4son('sync', str(first), str(
        second), check=False).returncode != 0
    have = workspace.have()
    assert have.get(
        '//depot/proj/src/a0.c') == 1, 'p4 synced a0.c before the interruption'
    assert '//depot/proj/src/z.c' not in have, "the interruption came in the first changelist's pass"
    (workspace.dir / 'src/a0.c').chmod(0o644)

    resumed = workspace.p4son('sync')

    assert resumed.listed('local changes, will merge after sync') == []
    assert resumed.listed('deleted locally') == []
    assert workspace.files() == workspace.depot_files(second)
    assert workspace.sync_commits()[:2] == [second, first]
    workspace.assert_clean()


def test_an_edit_during_an_interrupted_abort_comes_back_as_only_the_edit(workspace: Workspace) -> None:
    _start_at_the_newest(workspace)
    base = workspace.upstream.submit(
        'base', 'Add z', write={'proj/src/z.c': 'top\n1\n2\n3\nbottom\n'})
    workspace.p4son('sync', str(base))
    before, have = workspace.depot_files(base), workspace.have()
    given_up = workspace.upstream.submit('given_up', 'Add a and b, and change z', write={
        'proj/src/a.c': 'a\n', 'proj/src/b.c': 'b\n', 'proj/src/z.c': 'top\n1\n2\n3\nbottom, given up\n'})
    workspace.interrupt_next_p4_sync(after=3)
    assert workspace.p4son('sync', str(given_up), check=False).returncode != 0
    assert workspace.have()[
        '//depot/proj/src/z.c'] == 2, 'p4 synced every file of the pass before the interruption'
    workspace.interrupt_next_p4_sync(after=1)
    assert workspace.p4son('sync', '--abort', check=False).returncode != 0
    assert workspace.have()[
        '//depot/proj/src/z.c'] == 2, 'the interrupted abort had still to take z.c back'
    z = workspace.dir / 'src/z.c'
    z.chmod(0o644)
    z.write_text('top, mine\n1\n2\n3\nbottom, given up\n', encoding='utf-8')

    finished = workspace.p4son('sync')

    assert finished.job(f'Finishing the interrupted abort: back to CL {base}')[
        'status'] == 'ok'
    assert workspace.files() == before | {
        'src/z.c': local_text('top, mine\n1\n2\n3\nbottom\n')}
    assert workspace.have() == have
    assert workspace.last_synced() == base
    assert workspace.changed() == ['src/z.c']


def _interrupt_before_adds(workspace: Workspace, write: dict[str, str | bytes],
                           types: dict[str, str] | None = None) -> tuple[int, dict[str, bytes]]:
    """Submit write upstream after src/a.txt and sync it, interrupted once p4 has synced a.txt; the changelist and
    the files a plain p4 sync writes at it."""
    _start_at_the_newest(workspace)
    adds = workspace.upstream.submit('adds', 'Add files', write={
                                     'proj/src/a.txt': 'a\n', **write}, types=types)
    _interrupt_after_first(workspace, adds)
    for path in write:
        assert not (workspace.dir / path.removeprefix('proj/')
                    ).exists(), f'the resume has {path} left to add'
    return adds, workspace.depot_files(adds)


@pytest.mark.parametrize('filetype', ['text', 'text+k'])
def test_a_half_written_add_is_cleared_and_a_file_of_the_users_is_kept(workspace: Workspace, filetype: str) -> None:
    content = '$Id$\none\ntwo\nthree\n'
    adds, expected = _interrupt_before_adds(
        workspace, {'proj/src/half.txt': content,
                    'proj/src/mine.txt': content},
        types={'proj/src/half.txt': filetype, 'proj/src/mine.txt': filetype})
    p4s = expected['src/half.txt']
    # Cut before the last \n: on Windows the file then holds CRLFs and ends in a lone \r.
    (workspace.dir / 'src/half.txt').write_bytes(p4s[:p4s.rindex(b'\n')])
    (workspace.dir / 'src/mine.txt').write_bytes(b'mine\n')

    workspace.p4son('sync')

    files = workspace.files()
    mine = files['src/mine.txt']
    assert b'mine' in mine and expected['src/mine.txt'].splitlines()[0] in mine
    assert files == expected | {'src/mine.txt': mine}
    assert workspace.last_synced() == adds
    assert workspace.changed() == ['src/mine.txt']


def test_a_half_written_add_longer_than_the_compared_start_is_cleared(workspace: Workspace) -> None:
    adds, expected = _interrupt_before_adds(
        workspace, {'proj/src/big.txt': ''.join(f'line {i:07}\n' for i in range(120_000))})
    # 1.25 MiB, past the 1 MiB of each that the resume compares.
    (workspace.dir /
     'src/big.txt').write_bytes(expected['src/big.txt'][:5 << 18])

    workspace.p4son('sync')

    assert workspace.files() == expected
    assert workspace.last_synced() == adds
    workspace.assert_clean()


def test_a_file_of_the_users_where_the_pass_adds_a_utf16_file_is_kept(workspace: Workspace) -> None:
    adds, expected = _interrupt_before_adds(
        workspace, {'proj/src/mine.txt': 'p4\n'.encode('utf-16')}, types={'proj/src/mine.txt': 'utf16'})
    (workspace.dir / 'src/mine.txt').write_bytes(b'mine\n')

    workspace.p4son('sync')

    assert workspace.files() == expected | {
        'src/mine.txt': local_text('mine\n')}
    assert workspace.last_synced() == adds
    assert workspace.changed() == ['src/mine.txt']


def test_a_half_written_utf16_add_is_cleared(workspace: Workspace) -> None:
    adds, expected = _interrupt_before_adds(
        workspace, {
            'proj/src/half.txt': 'one é\ntwo\nthree\n'.encode('utf-16')},
        types={'proj/src/half.txt': 'utf16'})
    p4s = expected['src/half.txt']
    (workspace.dir / 'src/half.txt').write_bytes(p4s[:len(p4s) // 2 + 1])

    workspace.p4son('sync')

    assert workspace.files() == expected
    assert workspace.last_synced() == adds
    workspace.assert_clean()
