"""Scenarios for git p4son sync."""

from integration.harness import Workspace


def test_sync_from_an_early_changelist_to_a_later_one(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['initial'])

    workspace.p4son('sync', str(workspace.changes['deletes']))

    assert workspace.files() == workspace.depot_files(
        workspace.changes['deletes']) | {'.gitignore': ''}
    assert workspace.sync_commits() == [
        workspace.changes['deletes'], workspace.changes['initial']]
    workspace.assert_clean()


def test_sync_takes_a_change_submitted_upstream_since(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    upstream = workspace.upstream.submit('upstream-edit', 'Edit the readme', write={
        'proj/readme.txt': 'A project, edited upstream\n',
    })

    workspace.p4son('sync')

    assert workspace.files()['readme.txt'] == 'A project, edited upstream\n'
    assert workspace.last_synced() == upstream
    assert workspace.have()['//depot/proj/readme.txt'] == 2
    workspace.assert_clean()
