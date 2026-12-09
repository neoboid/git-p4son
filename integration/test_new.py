"""Scenarios for new: a pending changelist from the commits since the base."""

import pytest

from integration.harness import Workspace, make_writable

DEPOT = '//depot/proj'


def test_new_opens_a_commit_s_files_in_a_changelist_and_records_its_alias(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    workspace.commit('Make main return 3', write={
                     'src/main.c': 'int main() { return 3; }\n'})

    workspace.p4son('new', 'feature')

    [change] = workspace.pending()
    assert workspace.opened(change) == {f'{DEPOT}/src/main.c': 'edit'}
    assert workspace.description(change).startswith('Make main return 3')
    assert workspace.p4son('alias', 'show', 'feature').result == [str(change)]
    [alias] = workspace.p4son('alias', 'list').listed('Aliases')
    assert alias.startswith(f'feature -> CL {change}')


def test_new_from_several_commits_opens_adds_edits_deletes_and_moves_and_shelves_them(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    workspace.commit('Add a helper', write={
                     'src/helper.c': 'int helper() { return 4; }\n'})
    workspace.commit('Use the helper and drop new', write={'src/main.c': 'int main() { return helper(); }\n'},
                     delete=['src/new.c'])
    workspace.commit('Move the guide', rename={
                     'docs/guide.txt': 'docs/manual.txt'})
    message = workspace.scratch / 'message.txt'
    message.write_text(
        'Rework the sources\n\nWith a helper.\n', encoding='utf-8')

    workspace.p4son('new', '-F', str(message),
                    '--no-commit-list', '--shelve', 'feature')

    [change] = workspace.pending()
    assert workspace.opened(change) == {
        f'{DEPOT}/src/helper.c': 'add', f'{DEPOT}/src/main.c': 'edit', f'{DEPOT}/src/new.c': 'delete',
        f'{DEPOT}/docs/guide.txt': 'move/delete', f'{DEPOT}/docs/manual.txt': 'move/add'}
    assert workspace.description(
        change) == 'Rework the sources\n\nWith a helper.'
    assert workspace.shelved(change) == sorted(workspace.opened(change))


def test_new_lists_each_commit_in_the_description(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    for subject in ('First step', 'Second step'):
        workspace.commit(
            subject, write={'src/main.c': f'int main() {{ return 0; }} // {subject}\n'})

    workspace.p4son('new', '-m', 'Two steps', 'feature')

    [change] = workspace.pending()
    description = workspace.description(change)
    assert description.startswith('Two steps')
    assert description.index('First step') < description.index('Second step')


# On jj, an edit is part of the working change, so there is nothing uncommitted.
@pytest.mark.backends('git')
def test_new_refuses_uncommitted_changes_and_creates_nothing(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    workspace.commit('Make main return 3', write={
                     'src/main.c': 'int main() { return 3; }\n'})
    guide = workspace.dir / 'docs' / 'guide.txt'
    make_writable(guide)
    guide.write_text('Not committed\n', encoding='utf-8')

    refused = workspace.p4son('new', 'feature', check=False)

    assert refused.returncode != 0
    assert refused.failure is not None
    assert [job['title']
            for job in refused.failure['stack']] == ['Checking git workspace']
    assert workspace.pending() == []
    assert workspace.p4son('alias', 'list').listed('Aliases') == []


def test_a_dry_run_of_new_creates_no_changelist_and_records_no_alias(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    workspace.commit('Make main return 3', write={
                     'src/main.c': 'int main() { return 3; }\n'})

    workspace.p4son('new', '--dry-run', 'feature')

    assert workspace.pending() == []
    assert workspace.p4son('alias', 'list').listed('Aliases') == []


# On jj, sync rebases the change onto the new tip, so it is never left below it.
@pytest.mark.backends('git')
def test_new_refuses_a_change_below_the_sync_branch_s_tip(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['initial'])
    workspace.commit('Reword the readme', write={
                     'readme.txt': 'A project, reworded\n'})
    workspace.p4son('sync', str(workspace.changes['deletes']))

    refused = workspace.p4son('new', 'feature', check=False)

    assert refused.failure is not None
    assert [job['title'] for job in refused.failure['stack']] == [
        'Checking for the latest main']
    assert workspace.pending() == []
