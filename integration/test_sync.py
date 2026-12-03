"""Scenarios for git p4son sync."""

from integration.harness import Workspace


def test_sync_from_an_early_changelist_to_a_later_one(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['initial'])

    workspace.p4son('sync', str(workspace.changes['deletes']))

    assert workspace.files() == workspace.depot_files(
        workspace.changes['deletes']) | {'.gitignore': b''}
    assert workspace.sync_commits() == [
        workspace.changes['deletes'], workspace.changes['initial']]
    workspace.assert_clean()


def test_sync_takes_a_change_submitted_upstream_since(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    upstream = workspace.upstream.submit('upstream-edit', 'Edit the readme', write={
        'proj/readme.txt': 'A project, edited upstream\n',
    })

    workspace.p4son('sync')

    assert workspace.files()['readme.txt'] == b'A project, edited upstream\n'
    assert workspace.last_synced() == upstream
    assert workspace.have()['//depot/proj/readme.txt'] == 2
    workspace.assert_clean()


def test_sync_interrupted_partway_finishes_on_a_plain_sync(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['initial'])
    initial, latest = (workspace.depot_files(workspace.changes[name]) | {'.gitignore': b''}
                       for name in ('initial', 'deletes'))
    progress = workspace.dir / '.git-p4son' / 'sync-progress.toml'
    workspace.interrupt_next_p4_sync(after=2)

    interrupted = workspace.p4son('sync', str(
        workspace.changes['deletes']), check=False)

    assert interrupted.returncode != 0
    assert 'git p4son sync' in interrupted.stdout + interrupted.stderr
    assert progress.exists()
    partly = workspace.files()
    assert len({path for path in initial.keys() | partly.keys()
               if initial.get(path) != partly.get(path)}) == 2
    refused = workspace.p4son('new', '-m', 'A change', check=False)
    assert refused.returncode != 0
    assert 'The files on disk are partly synced' in refused.stdout + refused.stderr

    resumed = workspace.p4son('sync')

    assert 'Resuming the interrupted sync' in resumed.stdout
    assert workspace.files() == latest
    assert workspace.sync_commits() == [
        workspace.changes['deletes'], workspace.changes['initial']]
    assert not progress.exists()
    workspace.assert_clean()


def test_sync_interrupted_partway_is_given_up_with_abort(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['initial'])
    initial = workspace.depot_files(workspace.changes['initial']) | {
        '.gitignore': b''}
    have = workspace.have()
    workspace.interrupt_next_p4_sync(after=2)
    workspace.p4son('sync', str(workspace.changes['deletes']), check=False)

    workspace.p4son('sync', '--abort')

    assert workspace.files() == initial
    assert workspace.have() == have
    assert workspace.sync_commits() == [workspace.changes['initial']]
    assert not (workspace.dir / '.git-p4son' / 'sync-progress.toml').exists()
    workspace.assert_clean()


def test_sync_interrupted_partway_keeps_the_local_edits_made_before_the_resume(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['initial'])
    workspace.interrupt_next_p4_sync(after=2)
    workspace.p4son('sync', str(workspace.changes['deletes']), check=False)
    assert workspace.have()[
        '//depot/proj/src/main.c'] == 1, 'the resume has main.c left to update'
    edits = {'readme.txt': 'A project, edited while the sync was interrupted\n',
             'src/main.c': 'int main() { return 3; }\n'}
    for path, content in edits.items():
        (workspace.dir / path).chmod(0o644)
        (workspace.dir / path).write_text(content, encoding='utf-8')

    workspace.p4son('sync')

    assert workspace.files() == workspace.depot_files(workspace.changes['deletes']) | {
        '.gitignore': b'',
        'readme.txt': b'A project, edited while the sync was interrupted\n',
        'src/main.c': (b'<<<<<<< Perforce\nint main() { return util(); }\n=======\nint main() { return 3; }\n'
                       b'>>>>>>> local\n'),
    }
    assert workspace.sync_commits() == [
        workspace.changes['deletes'], workspace.changes['initial']]
    assert workspace.changed() == ['readme.txt', 'src/main.c']
