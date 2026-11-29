"""Checks of the harness's own readers, which every scenario's expectations come from."""

import pytest

from integration.harness import CommandFailed, Workspace


@pytest.mark.backends('git')
def test_depot_files_holds_each_file_exactly_and_only_the_view(workspace: Workspace) -> None:
    change = workspace.upstream.submit('awkward', 'Files that look like print headers', write={
        'proj/no-newline.txt': 'no newline at end',
        'proj/after.txt': 'after\n',
        'proj/header-like.txt': 'line\n//depot/fake.txt#1 - add change 1 (text)\nmore\n',
        'other/outside.txt': 'outside the view\n',
    })

    files = workspace.depot_files(change)

    assert files['no-newline.txt'] == 'no newline at end'
    assert files['after.txt'] == 'after\n'
    assert files[
        'header-like.txt'] == 'line\n//depot/fake.txt#1 - add change 1 (text)\nmore\n'
    assert 'outside.txt' not in files and not any(
        path.startswith('..') for path in files)


@pytest.mark.backends('git')
def test_p4_records_raise_p4s_error(workspace: Workspace) -> None:
    with pytest.raises(CommandFailed, match='no such file'):
        workspace._p4_records('print', '//depot/nope/...@1')
    assert 'no such file' in str(workspace.runs[-1])
