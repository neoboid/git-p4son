"""Scenarios for the pre-sync and post-sync hooks: commands git-p4son runs around a sync."""

import json

from integration.harness import Workspace

README = {'proj/readme.txt': 'A project, reworded\n'}


def _hooks(workspace: Workspace, pre_exit: int = 0, post_exit: int = 0) -> None:
    """Configure a pre-sync and a post-sync recorder, each given the values the README lists for it."""
    pre = [*workspace.recorder('pre', pre_exit),
           '$(backend)', '$(last-synced)', '$(depot-root)']
    post = [*workspace.recorder('post', post_exit), '$(backend)',
            '$(last-synced)', '$(depot-root)', '$(synced)']
    workspace.write_config(
        f'[hooks]\npre-sync = {json.dumps([pre])}\npost-sync = {json.dumps([post])}\n')


def _runs(workspace: Workspace, hook: str) -> list[list[str]]:
    return [run['argv'] for run in workspace.recorded(hook)]


def test_sync_runs_the_pre_sync_and_post_sync_hooks_with_their_values(workspace: Workspace) -> None:
    deletes = workspace.changes['deletes']
    workspace.start_at(deletes)
    _hooks(workspace)
    upstream = workspace.upstream.submit(
        'readme', 'Reword the readme', write=README)

    workspace.p4son('sync')

    assert workspace.last_synced() == upstream
    assert _runs(workspace, 'pre') == [
        [workspace.backend, str(deletes), '//ws']]
    assert _runs(workspace, 'post') == [
        [workspace.backend, str(deletes), '//ws', str(upstream)]]
    assert {run['cwd'] for hook in ('pre', 'post') for run in workspace.recorded(
        hook)} == {str(workspace.dir)}


def test_a_failing_pre_sync_hook_stops_the_sync_before_anything_is_synced(workspace: Workspace) -> None:
    deletes = workspace.changes['deletes']
    workspace.start_at(deletes)
    _hooks(workspace, pre_exit=1)
    workspace.upstream.submit('readme', 'Reword the readme', write=README)
    before = workspace.files()

    refused = workspace.p4son('sync', check=False)

    assert workspace.files() == before
    assert workspace.last_synced() == deletes
    workspace.assert_clean()
    assert len(_runs(workspace, 'pre')) == 1
    assert _runs(workspace, 'post') == []
    assert refused.failure is not None
    assert refused.job('Running pre-sync hooks')['status'] == 'warn'


def test_a_failing_post_sync_hook_is_reported_and_leaves_the_sync_done(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    _hooks(workspace, post_exit=1)
    upstream = workspace.upstream.submit(
        'readme', 'Reword the readme', write=README)

    synced = workspace.p4son('sync')

    assert workspace.last_synced() == upstream
    assert workspace.files() == workspace.depot_files(upstream)
    assert len(_runs(workspace, 'post')) == 1
    workspace.assert_clean()
    assert synced.job('Running post-sync hooks')['status'] == 'warn'
