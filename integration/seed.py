"""The seed every scenario starts from: one depot, its history in named changelists, grown as scenarios need."""

import argparse
import shlex
import subprocess
import sys
from pathlib import Path

from integration.harness import (CLIENT_LINE_END, CLIENT_OPTIONS, SEED_USER, UPSTREAM_USER, USER, DepotBuilder, Seed,
                                 Server, base_env)

# The depot path a scenario's workspace maps.
PROJECT = '//depot/proj/...'


def build(depot: DepotBuilder) -> None:
    """Submit the seed's history."""
    depot.submit('initial', 'Add the project', write={
        'proj/readme.txt': 'A project\n',
        'proj/src/main.c': 'int main() { return 0; }\n',
        'proj/src/util.c': 'int util() { return 1; }\n',
        'proj/docs/guide.txt': 'Read me first\n',
    })
    depot.submit('edits', 'Edit main and add new', write={
        'proj/src/main.c': 'int main() { return util(); }\n',
        'proj/src/new.c': 'int new() { return 2; }\n',
    })
    depot.submit('deletes', 'Delete util and edit the guide', write={
        'proj/docs/guide.txt': 'Read me first, then the source\n',
    }, delete=['proj/src/util.c'])


def build_into(folder: Path) -> Seed:
    """Build the seed's server root in folder/root, submitting through the seeder's workspace and home beside it."""
    server = Server(folder / 'root')
    server.root.mkdir()
    depot = DepotBuilder(server, folder / 'ws',
                         base_env(folder / 'home', []), SEED_USER)
    build(depot)
    return Seed(server, depot.changes)


def describe(seed: Seed, port: str) -> str:
    """How to reach seed's server on port with p4, for a developer to look at it."""
    p4 = f'p4 -p {shlex.quote(port)} -u {USER} -C none'
    client = f'{USER}-ws'
    fields = ' '.join(f'--field {shlex.quote(field)}' for field in (
        f'Root={seed.server.root.parent / client}', f'Options={CLIENT_OPTIONS}', f'LineEnd={CLIENT_LINE_END}',
        f'View={PROJECT} //{client}/...'))
    return '\n'.join([
        f'Server root: {seed.server.root}',
        f'P4PORT: {port}',
        f'Users: {SEED_USER} submitted the history; scenarios use {UPSTREAM_USER} and {USER}, '
        'and any user name connects',
        'Changelists:',
        *(f'  {number}  {name}' for name, number in seed.changes.items()),
        '',
        'List the changelists:',
        f'  {p4} changes',
        'Create a client for dev over the project:',
        f'  {p4} {fields} client -o {client} | {p4} client -i',
        '',
        'The commands pass -p and -C none, which beat any P4PORT or P4CHARSET from a P4CONFIG file, the environment',
        "or p4 set. The seed isn't a unicode server.",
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
    daemon = shlex.join(seed.server.daemon(
        port if serving else 'localhost:PORT'))
    print(describe(seed, port))
    if not serving:
        print(f'P4V connects over TCP, not rsh: serve the root with {daemon}')
        return 0
    print(
        f'Serving until Ctrl-C. To serve it again later: {daemon}', flush=True)
    p4d = subprocess.Popen(seed.server.daemon(port),
                           env=base_env(folder / 'home', []))
    try:
        return p4d.wait()
    except KeyboardInterrupt:
        p4d.terminate()
        p4d.wait()
    return 0


if __name__ == '__main__':
    sys.exit(main())
