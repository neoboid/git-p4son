"""Scenarios for update: bringing a pending changelist up to date with the commits since new made it."""

from integration.harness import Run, Workspace

DEPOT = '//depot/proj'
HELPER = {'src/helper.c': 'int helper() { return 4; }\n'}


def _new(workspace: Workspace, base: str | None = None) -> int:
    """Start at deletes, commit an edit of main.c and make a changelist of it, aliased feature; with base, a branch or
    bookmark at main made first, which new takes with -b."""
    workspace.start_at(workspace.changes['deletes'])
    if base is not None:
        if workspace.backend == 'jj':
            workspace.jj('bookmark', 'create', base, '-r', 'main')
        else:
            workspace.git('branch', base, 'main')
    workspace.commit('Make main return 3', write={
                     'src/main.c': 'int main() { return 3; }\n'})
    workspace.p4son('new', *(['-b', base] if base else []),
                    '-m', 'Rework main', 'feature')
    [change] = workspace.pending()
    return change


def _stack(refused: Run) -> list[str]:
    assert refused.failure is not None
    return [job['title'] for job in refused.failure['stack']]


def test_update_opens_a_later_commit_s_files_and_lists_it_after_a_dry_run_changes_nothing(
        workspace: Workspace) -> None:
    change = _new(workspace)
    before = workspace.description(change)
    workspace.commit('Add a helper', write=HELPER)

    workspace.p4son('update', '--dry-run', 'feature')

    assert workspace.opened(change) == {f'{DEPOT}/src/main.c': 'edit'}
    assert workspace.description(change) == before

    workspace.p4son('update', 'feature')

    assert workspace.pending() == [change]
    assert workspace.opened(change) == {
        f'{DEPOT}/src/main.c': 'edit', f'{DEPOT}/src/helper.c': 'add'}
    description = workspace.description(change)
    assert description.startswith('Rework main')
    assert description.index(
        'Make main return 3') < description.index('Add a helper')


def test_update_reverts_a_file_no_longer_changed(workspace: Workspace) -> None:
    change = _new(workspace)
    guide = (workspace.dir / 'docs' / 'guide.txt').read_text(encoding='utf-8')
    workspace.commit('Reword the guide', write={
                     'docs/guide.txt': 'Reworded\n'})
    workspace.p4son('update', 'feature')
    assert f'{DEPOT}/docs/guide.txt' in workspace.opened(change)
    workspace.commit('Put the guide back', write={'docs/guide.txt': guide})

    workspace.p4son('update', 'feature')

    assert workspace.opened(change) == {f'{DEPOT}/src/main.c': 'edit'}


def test_update_with_a_message_replaces_it_and_keeps_the_commit_list(workspace: Workspace) -> None:
    change = _new(workspace)
    workspace.commit('Add a helper', write=HELPER)

    workspace.p4son('update', '-m', 'Rework main with a helper', 'feature')

    description = workspace.description(change)
    assert description.startswith('Rework main with a helper')
    assert 'Make main return 3' in description and 'Add a helper' in description


def test_update_shelves_again_and_refuses_a_file_out_of_date_unless_told(workspace: Workspace) -> None:
    change = _new(workspace)
    workspace.upstream.submit('main_upstream', 'Make main return 9',
                              write={'proj/src/main.c': 'int main() { return 9; }\n'})
    workspace.commit('Add a helper', write=HELPER)

    refused = workspace.p4son('update', '--shelve', 'feature', check=False)

    assert refused.failure is not None
    assert [item.split(' ')[0] for item in refused.listed(
        'Not at the latest revision')] == ['src/main.c']
    assert workspace.shelved(change) == []
    assert workspace.opened(change) == {f'{DEPOT}/src/main.c': 'edit'}

    workspace.p4son('update', '--shelve', '--ignore-out-of-date', 'feature')

    assert workspace.shelved(change) == [
        f'{DEPOT}/src/helper.c', f'{DEPOT}/src/main.c']


def test_update_refuses_another_user_s_changelist_and_leaves_it(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    theirs = workspace.upstream.pending('Upstream work')

    refused = workspace.p4son('update', str(theirs), check=False)

    assert refused.failure is not None
    assert _stack(refused)[-1] == f'Checking CL {theirs}'
    assert workspace.opened(theirs) == {}
    assert workspace.description(theirs) == 'Upstream work'


def test_update_takes_a_new_base_with_b_when_the_recorded_one_is_gone(workspace: Workspace) -> None:
    change = _new(workspace, base='base')
    if workspace.backend == 'jj':
        workspace.jj('bookmark', 'delete', 'base')
    else:
        workspace.git('branch', '-D', 'base')
    workspace.commit('Add a helper', write=HELPER)

    refused = workspace.p4son('update', 'feature', check=False)
    assert refused.failure is not None
    assert _stack(refused)[-1] == f'Planning the update of CL {change}'
    workspace.p4son('update', '-b', 'main', 'feature')
    workspace.commit('Add a second helper', write={
                     'src/helper2.c': 'int helper2() { return 5; }\n'})
    workspace.p4son('update', 'feature')

    assert workspace.opened(change) == {f'{DEPOT}/src/main.c': 'edit', f'{DEPOT}/src/helper.c': 'add',
                                        f'{DEPOT}/src/helper2.c': 'add'}


def test_update_shelve_folds_in_each_commit_in_turn(workspace: Workspace) -> None:
    change = _new(workspace)
    for name in ('one', 'two'):
        workspace.commit(f'Add {name}', write={
                         f'src/{name}.c': f'int {name}() {{ return 1; }}\n'})

    run = workspace.p4son('update', '--shelve', 'feature')

    assert 'Ran 2 steps' in run.stdout

    assert workspace.opened(change) == {f'{DEPOT}/src/main.c': 'edit', f'{DEPOT}/src/one.c': 'add',
                                        f'{DEPOT}/src/two.c': 'add'}
    description = workspace.description(change)
    assert description.index('Add one') < description.index('Add two')


def test_update_refuses_a_recorded_base_left_below_the_sync_branch_s_tip(workspace: Workspace) -> None:
    change = _new(workspace, base='base')
    # Reverted with -k, leaving the changelist empty and the files as they are, so the sync can run.
    workspace.p4('revert', '-k', '-c', str(change), '//...')
    workspace.upstream.submit('readme_upstream', 'Reword the readme',
                              write={'proj/readme.txt': 'A project, reworded\n'})
    workspace.p4son('sync', str(workspace.changes['readme_upstream']))
    if workspace.backend == 'git':
        workspace.git('rebase', 'main')
    before = workspace.description(change)

    refused = workspace.p4son('update', 'feature', check=False)

    assert refused.failure is not None
    assert _stack(refused)[-1] == f'Planning the update of CL {change}'
    assert 'The base base does not contain the latest main' in ' '.join(
        refused.failure['error'])
    assert workspace.opened(change) == {}
    assert workspace.description(change) == before
