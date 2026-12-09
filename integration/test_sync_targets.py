"""Scenarios for sync targets: a command of the team's naming the changelist to sync to."""

import json

from integration.harness import Workspace


def _target(workspace: Workspace, change: int, exit_code: int = 0) -> None:
    """Configure the sync target safe, a recorder given the values the README lists, printing change with whitespace
    around it, which the README allows."""
    command = [*workspace.recorder('safe', exit_code, output=f' {change}\n'), '--after', '$(last-synced)',
               '--path', '$(depot-root)/...']
    workspace.write_config(f'[sync.targets]\nsafe = {json.dumps(command)}\n')


def test_sync_goes_to_the_changelist_a_target_prints_and_a_bare_sync_to_the_default_target(
        workspace: Workspace) -> None:
    deletes = workspace.changes['deletes']
    workspace.start_at(deletes)
    safe = workspace.upstream.submit('safe', 'Reword the readme', write={
                                     'proj/readme.txt': 'A project, reworded\n'})
    latest = workspace.upstream.submit('latest', 'Reword the guide', write={
                                       'proj/docs/guide.txt': 'Guided\n'})
    _target(workspace, safe)

    workspace.p4son('sync', 'safe')

    assert workspace.last_synced() == safe
    assert [run['argv'] for run in workspace.recorded(
        'safe')] == [['--after', str(deletes), '--path', '//ws/...']]

    workspace.write_config('[sync]\ndefault-target = "safe"\n')
    workspace.recorder('safe', output=f' {latest}\n')
    workspace.p4son('sync')

    assert workspace.last_synced() == latest
    assert workspace.files() == workspace.depot_files(latest)
    assert [run['argv'][1] for run in workspace.recorded('safe')] == [
        str(deletes), str(safe)]
    workspace.assert_clean()


def test_a_failing_target_stops_the_sync_before_anything_is_synced(workspace: Workspace) -> None:
    deletes = workspace.changes['deletes']
    workspace.start_at(deletes)
    upstream = workspace.upstream.submit('readme', 'Reword the readme', write={
        'proj/readme.txt': 'A project, reworded\n'})
    _target(workspace, upstream, exit_code=1)
    before = workspace.files()

    refused = workspace.p4son('sync', 'safe', check=False)

    assert workspace.files() == before
    assert workspace.last_synced() == deletes
    workspace.assert_clean()
    assert refused.failure is not None
    assert refused.failure['stack'][-1]['title'] == 'Resolving sync target safe'
