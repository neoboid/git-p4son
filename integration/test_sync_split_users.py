"""Scenarios for split users: a commit of its own for each changelist a split user submitted."""

from integration.harness import UPSTREAM_USER, Workspace


def test_sync_gives_each_changelist_of_a_split_user_a_commit_of_its_own(workspace: Workspace) -> None:
    deletes = workspace.changes['deletes']
    workspace.start_at(deletes)
    workspace.p4son('sync-split-users', 'add', UPSTREAM_USER)
    before = workspace.colleague.submit('before', 'Reword the guide', write={
                                        'proj/docs/guide.txt': 'Guided\n'})
    split = workspace.upstream.submit('split', 'Make main return 3', write={
        'proj/src/main.c': 'int main() { return 3; }\n'})
    after = workspace.colleague.submit('after', 'Reword the readme', write={
        'proj/readme.txt': 'A project, reworded\n'})

    workspace.p4son('sync')

    assert workspace.sync_commits() == [after, split, before, deletes]
    assert workspace.files() == workspace.depot_files(after)
    workspace.assert_clean()


def test_sync_split_users_refuses_a_name_that_is_not_a_perforce_user(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])
    config = workspace.dir / '.git-p4son' / 'config.toml'
    before = config.read_bytes()

    refused = workspace.p4son(
        'sync-split-users', 'add', UPSTREAM_USER, 'nobody', check=False)

    assert config.read_bytes() == before
    assert refused.failure is not None
    assert refused.failure['stack'][-1]['title'] == 'Checking Perforce users'
