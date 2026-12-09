"""Scenarios for init: setting git-p4son up in a Perforce workspace, answered up front, and run again."""

import os

import pytest

from integration.harness import Workspace, _read_events


def _sync_to(workspace: Workspace, name: str) -> int:
    change = workspace.changes[name]
    workspace.p4('sync', f'//...@{change}')
    return change


@pytest.mark.backends('git')
def test_a_first_init_makes_the_repository_and_lists_the_steps_to_finish(workspace: Workspace) -> None:
    change = _sync_to(workspace, 'initial')

    done = workspace.init()

    assert done.log is not None and done.events[0]['title'] == 'git p4son init'
    assert done.job('git p4son init')['status'] == 'ok'
    assert len(workspace.git('rev-list', 'HEAD').stdout.splitlines()) == 1
    assert workspace.tracked() == ['.gitignore']

    workspace.run_next_steps(done)
    workspace.p4son('sync', str(change))

    assert workspace.files() == workspace.depot_files(change)
    assert workspace.last_synced() == change
    workspace.assert_clean()


@pytest.mark.backends('jj')
def test_a_first_init_on_jj_colocates_through_its_steps(workspace: Workspace) -> None:
    change = _sync_to(workspace, 'initial')

    done = workspace.init(jj_colocate='yes')
    workspace.run_next_steps(done)
    # Through the p4son alias init added to jj's config.
    workspace.p4son('sync', str(change))

    assert (workspace.dir / '.jj').is_dir()
    assert workspace.files() == workspace.depot_files(change)
    assert workspace.last_synced() == change
    workspace.assert_clean()


def test_answers_given_up_front_set_writable_mode_and_split_users(workspace: Workspace) -> None:
    change = _sync_to(workspace, 'initial')

    done = workspace.init(writable_mode='yes', split_self='yes',
                          jj_colocate='yes' if workspace.backend == 'jj' else '')
    workspace.run_next_steps(done)
    workspace.p4son('sync', str(change))
    assert done.listed(
        'Next steps')[-1] == f'{workspace.backend} p4son writable apply'
    workspace.p4son('writable', 'apply')

    assert all(os.access(workspace.dir / path, os.W_OK)
               for path in workspace.tracked())
    assert workspace.p4son(
        'sync-split-users', 'list').listed('Configured') == ['$(user) (dev)']
    workspace.assert_clean()


def test_init_run_again_keeps_the_repository_and_changes_only_what_it_is_told(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['initial'])
    commits = workspace.git('rev-list', '--all').stdout

    again = workspace.init(writable_mode='yes')

    [step] = again.listed('Next steps')
    assert step.startswith(f'{workspace.backend} p4son writable apply')
    assert workspace.p4son('writable').job('Writable mode')['message'] == 'on'
    assert workspace.git('rev-list', '--all').stdout == commits
    workspace.assert_clean()


@pytest.mark.backends('git')
def test_a_wrong_answer_is_refused_before_anything_is_set_up(workspace: Workspace) -> None:
    _sync_to(workspace, 'initial')

    # Refused before init's log file can open, so its record is in its JSON output.
    refused = workspace.run('git', 'p4son', '--output', 'json',
                            'init', '--answer=writable-mode=maybe', check=False)
    refused.events = _read_events(refused.stdout)

    assert refused.returncode != 0
    assert refused.failure is not None and refused.failure['stack'] == []
    assert 'writable-mode=maybe' in ' '.join(refused.failure['error'])
    assert not (workspace.dir / '.git-p4son').exists()
    assert not (workspace.dir / '.git').exists()
