"""Scenarios for cherry-pick: syncing only the files of submitted changelists onto the sync branch."""

from integration.harness import Workspace, local_text

README: dict[str, str | bytes] = {'proj/readme.txt': 'A project, reworded\n'}


def _start(workspace: Workspace) -> tuple[int, int]:
    """Start at deletes, then submit upstream a changelist of the readme and, after it, a fix of main.c."""
    workspace.start_at(workspace.changes['deletes'])
    readme = workspace.upstream.submit(
        'readme', 'Reword the readme', write=README)
    fix = workspace.upstream.submit('fix', 'Fix main', write={
                                    'proj/src/main.c': 'int main() { return 7; }\n'})
    return readme, fix


def _with(workspace: Workspace, change: int, *paths: str) -> dict[str, bytes]:
    """The files of the last synced changelist, with paths at their content in change."""
    files = workspace.depot_files(workspace.last_synced())
    picked = workspace.depot_files(change)
    for path in paths:
        files[path] = picked[path]
    return files


def test_cherry_pick_syncs_only_the_changelist_s_files_onto_the_sync_branch(workspace: Workspace) -> None:
    _, fix = _start(workspace)

    workspace.p4son('cherry-pick', str(fix))

    assert workspace.files() == _with(workspace, fix, 'src/main.c')
    assert workspace.sync_commits()[0] == workspace.changes['deletes']
    assert workspace.cherry_picks() == [fix]
    workspace.assert_clean()


def test_cherry_pick_takes_several_in_the_order_given_the_last_one_s_file_winning(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    first = workspace.upstream.submit('first', 'Main returns 5', write={
                                      'proj/src/main.c': 'int main() { return 5; }\n'})
    second = workspace.upstream.submit('second', 'Main returns 6, reword the readme',
                                       write={**README, 'proj/src/main.c': 'int main() { return 6; }\n'})

    workspace.p4son('cherry-pick', str(second), str(first))

    assert workspace.files() == {**_with(workspace, second, 'readme.txt'),
                                 'src/main.c': workspace.depot_files(first)['src/main.c']}
    assert workspace.cherry_picks() == [first, second]
    workspace.assert_clean()


def test_a_sync_before_a_cherry_pick_takes_its_files_back_and_one_past_it_keeps_them(workspace: Workspace) -> None:
    readme, fix = _start(workspace)
    workspace.p4son('cherry-pick', str(fix))

    workspace.p4son('sync', str(readme))

    assert workspace.files() == workspace.depot_files(readme)
    assert workspace.last_synced() == readme
    workspace.assert_clean()

    workspace.p4son('sync')

    assert workspace.files() == workspace.depot_files(fix)
    assert workspace.sync_commits()[:2] == [fix, readme]
    assert workspace.cherry_picks() == [fix]
    workspace.assert_clean()


def test_cherry_pick_rebases_the_working_change_on_jj_unless_told_not_to(workspace: Workspace) -> None:
    readme, fix = _start(workspace)
    workspace.commit('Add a note', write={'docs/note.txt': 'A note\n'})

    workspace.p4son('cherry-pick', '--no-rebase', str(readme))

    assert not workspace.on_sync_tip()
    assert workspace.cherry_picks() == [readme]

    workspace.p4son('cherry-pick', str(fix))

    # git returns to the branch and leaves the rebase to the user, as sync does.
    assert workspace.on_sync_tip() == (workspace.backend == 'jj')
    if workspace.backend == 'git':
        workspace.git('rebase', 'main')
    assert workspace.files() == {**_with(workspace, readme, 'readme.txt'),
                                 'src/main.c': workspace.depot_files(fix)['src/main.c'],
                                 'docs/note.txt': local_text('A note\n')}
    workspace.assert_clean()


def test_cherry_pick_refuses_a_changelist_not_after_the_last_synced_one(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    before = workspace.files()

    refused = workspace.p4son(
        'cherry-pick', str(workspace.changes['initial']), check=False)

    assert refused.failure is not None
    assert workspace.files() == before
    assert workspace.cherry_picks() == []


def test_cherry_pick_refuses_while_an_interrupted_sync_is_not_finished(workspace: Workspace) -> None:
    _, fix = _start(workspace)
    workspace.upstream.submit('more', 'Edit the guide too', write={
                              **README, 'proj/docs/guide.txt': 'Guided\n'})
    workspace.interrupt_next_p4_sync(after=1)
    workspace.p4son('sync', check=False)
    partly = workspace.files()
    progress = (workspace.dir / '.git-p4son' /
                'sync-progress.toml').read_bytes()

    refused = workspace.p4son('cherry-pick', str(fix), check=False)

    assert refused.failure is not None
    assert workspace.files() == partly
    assert (workspace.dir / '.git-p4son' /
            'sync-progress.toml').read_bytes() == progress
    assert workspace.cherry_picks() == []


def test_an_abort_after_a_catch_up_pass_puts_back_the_cherry_pick_it_took_back(workspace: Workspace) -> None:
    deletes = workspace.changes['deletes']
    workspace.start_at(deletes)
    target = workspace.upstream.submit('target', 'Edit the readme and the guide',
                                       write={**README, 'proj/docs/guide.txt': 'Guided\n'})
    picked = workspace.upstream.submit('picked', 'Add a fix', write={
                                       'proj/src/fix.c': 'int fix() { return 1; }\n'})
    workspace.p4son('cherry-pick', str(picked))
    # The first plain sync is the catch-up pass back to the last synced changelist, which takes fix.c back.
    workspace.interrupt_next_p4_sync(after=1, skip=1)

    interrupted = workspace.p4son('sync', str(target), check=False)

    assert interrupted.failure is not None
    assert any(job['title'].startswith('Pass 2 of 2')
               for job in interrupted.failure['stack'])
    assert 'src/fix.c' not in workspace.files()

    workspace.p4son('sync', '--abort')

    assert workspace.files() == _with(workspace, picked, 'src/fix.c')
    assert workspace.last_synced() == deletes
    assert workspace.cherry_picks() == [picked]
    assert not (workspace.dir / '.git-p4son' / 'sync-progress.toml').exists()
    workspace.assert_clean()
