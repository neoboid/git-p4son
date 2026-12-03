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


@pytest.mark.backends('git')
def test_submit_writes_bytes_as_they_are_and_adds_with_the_types_given(workspace: Workspace) -> None:
    wide = 'wide \u00e9\n'.encode('utf-16')
    change = workspace.upstream.submit('typed', 'Typed and binary files', write={
        'proj/blob.bin': b'\0\x01\xff',
        'proj/run.sh': '#!/bin/sh\n',
        'proj/wide.txt': wide,
    }, types={'proj/run.sh': 'text+x', 'proj/wide.txt': 'binary'})

    types = workspace.types(f'//depot/proj/...@{change}')
    assert types['//depot/proj/run.sh'] == 'text+x'
    assert types['//depot/proj/wide.txt'] == 'binary'
    files = workspace.depot_files(change)
    assert files['blob.bin'] == b'\0\x01\xff'
    assert files['wide.txt'] == wide
