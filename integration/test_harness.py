"""Checks of the harness's own readers, which every scenario's expectations come from."""

import pytest

from integration.harness import Workspace


@pytest.mark.backends('git')
def test_depot_files_holds_each_file_exactly_and_only_the_view(workspace: Workspace) -> None:
    change = workspace.upstream.submit('edges', 'A file without a last newline, and one outside the view', write={
        'proj/no-newline.txt': 'no newline at end',
        'other/outside.txt': 'outside the view\n',
    })

    files = workspace.depot_files(change)

    assert files['no-newline.txt'] == b'no newline at end'
    assert 'outside.txt' not in files and not any(
        path.startswith('..') for path in files)
