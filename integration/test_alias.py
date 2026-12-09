"""Scenarios for alias: the names that stand for pending changelists."""

from integration.harness import Workspace

MAIN = {'src/main.c': 'int main() { return 3; }\n'}


def _new(workspace: Workspace) -> int:
    """Start at deletes, commit an edit of main.c and make a changelist of it, aliased feature; its number."""
    workspace.start_at(workspace.changes['deletes'])
    workspace.commit('Make main return 3', write=MAIN)
    workspace.p4son('new', '-m', 'Rework main', 'feature')
    [change] = workspace.pending()
    return change


def _shows(workspace: Workspace, alias: str) -> bool:
    """Whether alias show finds the alias."""
    return workspace.p4son('alias', 'show', alias, check=False).returncode == 0


def test_a_renamed_alias_keeps_its_changelist_and_what_update_goes_on_from(workspace: Workspace) -> None:
    change = _new(workspace)

    workspace.p4son('alias', 'rename', 'feature', 'renamed')

    assert workspace.p4son('alias', 'show', 'renamed').result == [str(change)]
    assert not _shows(workspace, 'feature')
    workspace.commit('Add a helper', write={
                     'src/helper.c': 'int helper() { return 4; }\n'})
    workspace.p4son('update', 'renamed')
    assert workspace.opened(change) == {
        '//depot/proj/src/helper.c': 'add', '//depot/proj/src/main.c': 'edit'}


def test_alias_new_saves_an_own_pending_changelist_and_refuses_another_user_s(workspace: Workspace) -> None:
    change = _new(workspace)
    workspace.p4son('alias', 'delete', 'feature')
    theirs = workspace.upstream.pending('Their change')

    workspace.p4son('alias', 'new', str(change), 'again')
    refused = workspace.p4son(
        'alias', 'new', str(theirs), 'theirs', check=False)

    assert workspace.p4son('alias', 'show', 'again').result == [str(change)]
    assert not _shows(workspace, 'theirs')
    assert refused.failure is not None
    assert refused.failure['stack'][-1]['title'] == 'Saving alias theirs'


def test_alias_clean_deletes_the_aliases_of_submitted_changelists_and_keeps_pending_ones(
        workspace: Workspace) -> None:
    submitted = _new(workspace)
    kept = workspace.empty_pending('Kept')
    workspace.p4son('alias', 'new', str(kept), 'kept')
    workspace.p4('submit', '-c', str(submitted))

    workspace.p4son('alias', 'clean')

    assert not _shows(workspace, 'feature')
    assert workspace.p4son('alias', 'show', 'kept').result == [str(kept)]
