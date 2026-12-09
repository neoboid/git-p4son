"""The seed every scenario starts from: one depot, its history in named changelists, grown as scenarios need."""

import argparse
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

from integration.harness import (CLIENT_FIELDS, COLLEAGUE_USER, SEED_USER, UPSTREAM_USER, USER, WINDOWS, NEW_GROUP,
                                 DepotBuilder, Seed, Server, base_env, run)

# The depot path a scenario's workspace maps.
PROJECT = '//depot/proj/...'


# Production's typemap, with public Unreal extensions only and .exe typed in full, as p4 on Windows adds +x to a
# .exe by its name; a later line wins.
TYPEMAP = """TypeMap:
\tbinary+l //....uasset
\tbinary+l //....umap
\tbinary+l //....png
\t+w //....dll
\tbinary+w //....exe
\ttext+D //....cpp
\ttext+D //....h
\ttext+D //....cs
\ttext+D //....ini
\t+l //.../resource.h
"""
# An allowlist: git tracks only what a line re-includes, so Content/ and Binaries/ stay out.
GITIGNORE = """/*
!/.gitignore
!/.p4ignore
!/readme.txt
!/src/
!/docs/
!/Source/
!/Config/
!/Scripts/
"""
P4IGNORE = """Intermediate/
Saved/
DerivedDataCache/
*.tmp
"""


def _binary(name: str) -> bytes:
    return b'\0' + name.encode() + b'\0\xff'


# p4d without a licence serves at most 1000 files, which the seed's file counts must leave room under.
def _layout() -> tuple[dict[str, str | bytes], dict[str, str]]:
    """An Unreal-like project's files under proj/, and the types those the typemap doesn't name are added with."""
    files: dict[str, str | bytes] = {
        'proj/.gitignore': GITIGNORE,
        'proj/.p4ignore': P4IGNORE,
        'proj/Source/Game/Game.cpp': '#include "Game.h"\n',
        'proj/Source/Game/Game.h': '#pragma once\n',
        'proj/Source/Game/Game.Build.cs': 'public class Game {}\n',
        'proj/Source/Game/resource.h': '#define IDI_ICON 101\n',
        'proj/Source/Game/Version.txt': '$Id$\n$Change$\n',
        'proj/Config/DefaultGame.ini': '[/Script/Game]\nProjectName=Game\n',
        'proj/Config/DefaultEngine.ini': '[/Script/Engine]\n',
        'proj/Config/Generated.ini': '[Generated]\n',
        'proj/Config/Localized.txt': 'Spelet \u00e4r ig\u00e5ng\n',
        'proj/Config/Bom.txt': '\ufeffWith a byte order mark \u00e9\n'.encode(),
        'proj/Config/Wide.txt': 'Wide text \u00e9\n'.encode('utf-16'),
        'proj/Scripts/build.sh': '#!/bin/sh\necho build\n',
    }
    files |= {
        f'proj/Content/Maps/Map{i:02}.umap': _binary(f'map {i}') for i in range(1, 11)}
    files |= {
        f'proj/Content/Props/Prop{i:03}.uasset': _binary(f'prop {i}') for i in range(1, 101)}
    files |= {
        f'proj/Content/UI/Icon{i:02}.png': _binary(f'icon {i}') for i in range(1, 11)}
    files |= {
        f'proj/Binaries/Win64/Game{i:02}.dll': _binary(f'dll {i}') for i in range(1, 19)}
    files['proj/Binaries/Win64/Game.exe'] = _binary('game')
    types = {'proj/Source/Game/Version.txt': 'text+k', 'proj/Config/Generated.ini': 'text+w',
             'proj/Config/Localized.txt': 'unicode', 'proj/Config/Bom.txt': 'utf8', 'proj/Config/Wide.txt': 'utf16',
             'proj/Scripts/build.sh': 'text+x'}
    return files, types


def build(depot: DepotBuilder) -> None:
    """Submit the seed's history: the project in its production shape, an ordinary span, then production-style
    changelists."""
    layout, types = _layout()
    depot.submit('initial', 'Add the project', write={
        'proj/readme.txt': 'A project\n',
        'proj/src/main.c': 'int main() { return 0; }\n',
        'proj/src/util.c': 'int util() { return 1; }\n',
        'proj/docs/guide.txt': 'Read me first\n',
        **layout,
    }, types=types)
    depot.submit('edits', 'Edit main and add new', write={
        'proj/src/main.c': 'int main() { return util(); }\n',
        'proj/src/new.c': 'int new() { return 2; }\n',
    })
    depot.submit('deletes', 'Delete util and edit the guide', write={
        'proj/docs/guide.txt': 'Read me first, then the source\n',
    }, delete=['proj/src/util.c'])
    depot.submit('content_and_source', 'Rework the props and the game code', write={
        'proj/Source/Game/Game.cpp': '#include "Game.h"\n\nvoid Rework() {}\n',
        **{f'proj/Content/Props/Prop{i:03}.uasset': _binary(f'prop {i}, reworked') for i in range(1, 6)},
        'proj/Content/Props/Prop101.uasset': _binary('prop 101'),
        'proj/Binaries/Win64/Game01.dll': _binary('dll 1, rebuilt'),
    }, delete=['proj/Content/UI/Icon10.png'])


def build_into(folder: Path) -> Seed:
    """Build the seed's server root in folder/root, submitting through the seeder's workspace and home beside it."""
    env = base_env(folder / 'home', [])
    server = Server.create(folder / 'root', env)
    depot = DepotBuilder(server, folder / 'ws', env, SEED_USER)
    run(['p4', 'typemap', '-i'], depot.ws, depot.env, input=TYPEMAP)
    for user in (UPSTREAM_USER, COLLEAGUE_USER, USER):
        run(['p4', 'user', '-f', '-i'], depot.ws, depot.env,
            input=f'User:\t{user}\nEmail:\t{user}@example.com\nFullName:\t{user}\n')
    build(depot)
    return Seed(server, depot.changes)


def _quote(arg: str) -> str:
    """arg quoted for the shell a developer pastes into: PowerShell 7 on Windows, a POSIX shell elsewhere."""
    if not WINDOWS:
        return shlex.quote(arg)
    # PowerShell splits a bare -word at a dot.
    if re.fullmatch(r'[\w./:\\-]+', arg) and not (arg.startswith('-') and '.' in arg):
        return arg
    return "'" + arg.replace("'", "''") + "'"


def _join(args: list[str]) -> str:
    return ' '.join(map(_quote, args))


def describe(seed: Seed, port: str) -> str:
    """How to reach seed's server on port with p4, for a developer to look at it."""
    p4 = f'p4 -p {_quote(port)} -u {USER} -C utf8'
    client = f'{USER}-ws'
    fields = ' '.join(f'--field {_quote(f"{name}={value}")}' for name, value in {
        'Root': seed.server.root.parent / client, **CLIENT_FIELDS, 'View': f'{PROJECT} //{client}/...'}.items())
    return '\n'.join([
        f'Server root: {seed.server.root}',
        f'P4PORT: {port}',
        f'Users: {SEED_USER} submitted the history; {UPSTREAM_USER} and {COLLEAGUE_USER} submit in scenarios, and '
        f"{USER} owns the scenarios' workspaces",
        'Changelists:',
        *(f'  {number}  {name}' for name, number in seed.changes.items()),
        '',
        'List the changelists:',
        f'  {p4} changes',
        'Create a client for dev over the project:',
        f'  {p4} {fields} client -o {client} | {p4} client -i',
        '',
        'The commands pass -p and -C utf8, which beat any P4PORT or P4CHARSET from a P4CONFIG file, the environment',
        'or p4 set. The seed is a unicode server.',
    ])


def main() -> int:
    parser = argparse.ArgumentParser(prog='python -m integration.seed',
                                     description='Build the seed the integration scenarios start from, to look at '
                                     'with P4V or p4.')
    parser.add_argument('dir', type=Path,
                        help='an empty or new folder to build it in')
    parser.add_argument('--serve', type=int, metavar='PORT',
                        help='then run p4d on localhost:PORT until Ctrl-C, for P4V')
    args = parser.parse_args()
    folder = args.dir.resolve()
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        parser.error(f'{folder} is not an empty folder')
    folder.mkdir(parents=True, exist_ok=True)
    seed = build_into(folder)
    serving = args.serve is not None
    port = f'localhost:{args.serve}' if serving else seed.server.port
    daemon = _join(seed.server.daemon(
        port if serving else 'localhost:PORT'))
    print(describe(seed, port))
    if not serving:
        print(f'P4V connects over TCP, not rsh: serve the root with {daemon}')
        return 0
    print(
        f'Serving until Ctrl-C. To serve it again later: {daemon}', flush=True)
    if sys.platform == 'win32':
        signal.signal(signal.SIGBREAK, signal.default_int_handler)
    # p4d, in a group of its own, gets no Ctrl-C or Ctrl-Break: the seed stops it.
    env = base_env(folder / 'home', [])
    p4d = subprocess.Popen(seed.server.daemon(
        port), env=env, creationflags=NEW_GROUP)
    try:
        # A wait without a timeout can't be interrupted on Windows.
        while (code := p4d.poll()) is None:
            time.sleep(0.2)
        return code
    except KeyboardInterrupt:
        # A p4d killed mid-write may break the root, which has no journal to recover from.
        try:
            run(['p4', '-p', port, '-u', USER, '-C', 'utf8',
                'admin', 'stop'], folder, env, check=False)
            p4d.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass
        finally:
            if p4d.poll() is None:
                p4d.terminate()
                p4d.wait()
    return 0


if __name__ == '__main__':
    sys.exit(main())
