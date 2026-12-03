"""The seed every scenario starts from: one depot, its history in named changelists, grown as scenarios need."""

from pathlib import Path

from integration.harness import SEED_USER, DepotBuilder, Seed, Server, base_env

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
