"""Scenarios for git p4son sync."""

from integration.harness import WINDOWS, WINDOWS_KILLED, Workspace, local_text


def test_sync_from_an_early_changelist_to_a_later_one(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['initial'])

    workspace.p4son('sync', str(workspace.changes['deletes']))

    assert workspace.files() == workspace.depot_files(
        workspace.changes['deletes'])
    assert workspace.sync_commits() == [
        workspace.changes['deletes'], workspace.changes['initial']]
    workspace.assert_clean()


def test_sync_takes_a_change_submitted_upstream_since(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    upstream = workspace.upstream.submit('upstream-edit', 'Edit the readme', write={
        'proj/readme.txt': 'A project, edited upstream\n',
    })

    workspace.p4son('sync')

    assert workspace.files() == workspace.depot_files(upstream)
    assert workspace.last_synced() == upstream
    assert workspace.have()['//depot/proj/readme.txt'] == 2
    workspace.assert_clean()


def test_sync_interrupted_partway_finishes_on_a_plain_sync(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['initial'])
    initial, latest = (workspace.depot_files(workspace.changes[name])
                       for name in ('initial', 'deletes'))
    progress = workspace.dir / '.git-p4son' / 'sync-progress.toml'
    workspace.interrupt_next_p4_sync(after=2)

    interrupted = workspace.p4son('sync', str(
        workspace.changes['deletes']), check=False)

    assert interrupted.returncode != 0
    assert interrupted.failure is not None
    assert interrupted.failure['stack'][-1]['title'].startswith(
        'Syncing to specified CL')
    assert f'Run "{workspace.backend} p4son sync" to finish it' in ' '.join(
        interrupted.failure['advice'])
    assert progress.exists()
    partly = workspace.files()
    assert len({path for path in initial.keys() | partly.keys()
               if initial.get(path) != partly.get(path)}) == 2
    refused = workspace.p4son('new', '-m', 'A change', check=False)
    assert refused.returncode != 0
    assert refused.failure is not None and refused.failure['stack'] == []
    assert f'partly synced, as an interrupted sync is not finished. Run "{workspace.backend} p4son sync"' in (
        ' '.join(refused.failure['error']))

    resumed = workspace.p4son('sync')

    assert resumed.job('Resuming the interrupted sync')['status'] == 'ok'
    assert workspace.files() == latest
    assert workspace.sync_commits() == [
        workspace.changes['deletes'], workspace.changes['initial']]
    assert not progress.exists()
    workspace.assert_clean()


def test_sync_interrupted_partway_is_given_up_with_abort(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['initial'])
    initial = workspace.depot_files(workspace.changes['initial'])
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
        'readme.txt': local_text('A project, edited while the sync was interrupted\n'),
        'src/main.c': local_text('<<<<<<< Perforce\nint main() { return util(); }\n=======\nint main() { return 3; }\n'
                                 '>>>>>>> local\n'),
    }
    assert workspace.sync_commits() == [
        workspace.changes['deletes'], workspace.changes['initial']]
    assert workspace.changed() == ['readme.txt', 'src/main.c']


def test_sync_interrupted_in_the_content_finishes_on_a_plain_sync(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    before, latest = (workspace.depot_files(workspace.changes[name])
                      for name in ('deletes', 'content_and_source'))
    workspace.interrupt_next_p4_sync(after=3)

    interrupted = workspace.p4son('sync', str(
        workspace.changes['content_and_source']), check=False)

    assert interrupted.returncode != 0
    partly = workspace.files()
    synced = {path for path in before.keys() | partly.keys()
              if before.get(path) != partly.get(path)}
    assert any(path.startswith('Content/') for path in synced)
    assert synced < {path for path in before.keys() | latest.keys()
                     if before.get(path) != latest.get(path)}

    workspace.p4son('sync')

    assert workspace.files() == latest
    assert workspace.sync_commits(
    )[0] == workspace.changes['content_and_source']
    workspace.assert_clean()


def test_sync_interrupted_in_the_content_is_given_up_with_abort(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    before = workspace.depot_files(workspace.changes['deletes'])
    have = workspace.have()
    workspace.interrupt_next_p4_sync(after=3)
    workspace.p4son('sync', str(
        workspace.changes['content_and_source']), check=False)
    assert workspace.files() != before

    workspace.p4son('sync', '--abort')

    assert workspace.files() == before
    assert workspace.have() == have
    assert workspace.sync_commits()[0] == workspace.changes['deletes']
    workspace.assert_clean()


def test_sync_killed_partway_finishes_on_a_plain_sync(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    before, latest = (workspace.depot_files(workspace.changes[name])
                      for name in ('deletes', 'content_and_source'))
    progress = workspace.dir / '.git-p4son' / 'sync-progress.toml'
    workspace.interrupt_next_p4_sync(after=3, kill=True)

    killed = workspace.p4son('sync', str(
        workspace.changes['content_and_source']), check=False)

    assert killed.returncode != 0
    if WINDOWS:
        assert killed.returncode == WINDOWS_KILLED, 'git or jj passes on the exit code git-p4son was killed with'
    else:
        assert 'signal' in killed.stderr, 'git or jj reports git-p4son killed by a signal'
    assert killed.commands('p4'), 'the killed run wrote its log up to the kill'
    assert killed.failure is None, 'git-p4son got to report the failure'
    assert progress.exists()
    assert workspace.files() not in (
        before, latest), 'the kill came partway through the sync'

    resumed = workspace.p4son('sync')

    assert resumed.job('Resuming the interrupted sync')['status'] == 'ok'
    assert workspace.files() == latest
    assert workspace.sync_commits(
    )[0] == workspace.changes['content_and_source']
    assert not progress.exists()
    workspace.assert_clean()
