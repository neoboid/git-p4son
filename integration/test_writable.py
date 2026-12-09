"""Scenarios for writable mode: git-tracked files kept writable, so they can be edited without p4 edit."""

from integration.harness import Workspace


def test_writable_mode_keeps_tracked_files_writable_through_a_sync_and_new_opens_an_edit(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    tracked, writable = set(workspace.tracked()), set(workspace.writable())
    assert not tracked <= writable
    # Ignored files keep their mode, such as the binaries typed always writable.
    ignored = writable - tracked

    workspace.p4son('writable', 'enable')

    assert workspace.writable() == sorted(tracked | ignored)

    upstream = workspace.upstream.submit('readme', 'Reword the readme', write={
        'proj/readme.txt': 'A project, reworded\n'})
    workspace.p4son('sync')

    assert workspace.last_synced() == upstream
    assert workspace.writable() == sorted({*workspace.tracked(), *ignored})

    # Written in place, as commit would make the file writable first.
    (workspace.dir / 'src' /
     'main.c').write_text('int main() { return 3; }\n', encoding='utf-8')
    workspace.commit('Make main return 3')
    workspace.p4son('new', '-m', 'Rework main', 'feature')

    [change] = workspace.pending()
    assert workspace.opened(change) == {'//depot/proj/src/main.c': 'edit'}


def test_writable_disable_makes_tracked_files_read_only_but_those_opened_in_a_changelist(
        workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    workspace.p4son('writable', 'enable')
    workspace.commit('Make main return 3', write={
                     'src/main.c': 'int main() { return 3; }\n'})
    workspace.p4son('new', '-m', 'Rework main', 'feature')

    workspace.p4son('writable', 'disable')

    tracked = set(workspace.tracked())
    assert [path for path in workspace.writable() if path in tracked] == [
        'src/main.c']
