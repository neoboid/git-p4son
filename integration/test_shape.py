"""The seed's production shape: a unicode server, production's typemap and client, and mostly ignored content."""

import pytest

from integration.harness import Workspace, ztag


@pytest.mark.backends('git')
def test_the_seed_types_its_files_as_production_does(workspace: Workspace) -> None:
    types = workspace.types(f'//depot/proj/...@{workspace.changes["initial"]}')
    expected = {
        'Content/Maps/Map01.umap': 'binary+l', 'Content/Props/Prop001.uasset': 'binary+l',
        'Content/UI/Icon01.png': 'binary+l',
        'Binaries/Win64/Game.exe': 'binary+w', 'Binaries/Win64/Game01.dll': 'binary+w',
        'Source/Game/Game.cpp': 'text', 'Source/Game/Game.h': 'text', 'Source/Game/Game.Build.cs': 'text',
        'Config/DefaultGame.ini': 'text',
        'Source/Game/resource.h': 'text+l', 'Source/Game/Version.txt': 'text+k', 'Config/Generated.ini': 'text+w',
        'Config/Localized.txt': 'unicode', 'Config/Bom.txt': 'utf8', 'Config/Wide.txt': 'utf16',
        'Scripts/build.sh': 'text+x',
    }

    assert {path: types[f'//depot/proj/{path}']
            for path in expected} == expected
    assert sum(path.startswith('//depot/proj/Content/')
               for path in types) >= 100


@pytest.mark.backends('git')
def test_the_server_is_unicode_and_the_client_is_productions(workspace: Workspace) -> None:
    info = ztag(workspace.p4('-ztag', 'info').stdout)[0]
    client = workspace.p4('client', '-o').stdout

    assert info['unicode'] == 'enabled'
    assert 'Options:\tnoallwrite noclobber nocompress unlocked nomodtime rmdir' in client
    assert 'SubmitOptions:\tleaveunchanged\n' in client
    assert 'LineEnd:\tlocal\n' in client


def test_a_workspace_tracks_the_source_and_ignores_the_content(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['initial'])

    tracked = workspace.tracked()
    assert not any(path.startswith(('Content/', 'Binaries/'))
                   for path in tracked)
    assert {'.gitignore', '.p4ignore', 'readme.txt', 'src/main.c', 'Source/Game/Game.cpp', 'Config/Wide.txt',
            'Scripts/build.sh'} <= set(tracked)
    assert workspace.files() == workspace.depot_files(
        workspace.changes['initial'])
    workspace.assert_clean()


def test_a_sync_takes_content_and_source_together(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['deletes'])

    workspace.p4son('sync', str(workspace.changes['content_and_source']))

    assert workspace.files() == workspace.depot_files(
        workspace.changes['content_and_source'])
    assert workspace.sync_commits(
    )[0] == workspace.changes['content_and_source']
    workspace.assert_clean()
