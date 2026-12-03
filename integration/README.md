# Integration tests

These run git-p4son from the outside, as a user does, against real git and jj repositories and a local p4d. They
are not part of the unit tests in `tests/` or the pre-push hook. Run them by hand:

```sh
python -m pytest integration -n auto --maxprocesses 8
```

Each pytest-xdist worker builds its own venv and seed; without `pytest-xdist`, drop the `-n` options.

They need `p4d`, `p4`, `git` and `jj` on `PATH`; pytest's header lists the versions found. Install p4d and p4 from
Perforce's downloads.

## How a run works

- **git-p4son:** the working tree is installed into a venv of the run's own, and scenarios call `git p4son` and
  `jj p4son` through `PATH`, as a user would. pip builds it in an isolated environment, so each run needs setuptools
  from pip's cache, or the network the first time.
- **The seed:** a p4d server root built once per run from `seed.py`, one depot whose history is a series of named
  changelists, such as `workspace.changes['edits']`. Grow it as scenarios need.
- **A scenario's server:** a copy of the seed's root, run in rsh mode. Each p4 command starts p4d on the root, so no
  daemon runs and no port is taken. A scenario may submit to its copy freely: `workspace.upstream.submit(...)`
  submits as a second user, and adds the changelist to `workspace.changes`.
- **Isolation:** each scenario gets a home directory of its own and an environment built from a short list of the
  developer's variables (`PATH`, the temp dir, the locale). `P4CONFIG` names a file that doesn't exist, the other p4
  settings files, git's global config and jj's config live in that home, and the p4 connection is checked before
  anything writes. Your own Perforce servers, `~/.p4enviro`, git and jj config are never read or written.
- **Backends:** the `workspace` fixture runs each scenario once with git and once with jj. Mark a scenario
  `@pytest.mark.backends('git')` to run it on one only.

## Looking at the seed

`python -m integration.seed DIR` builds the seed the scenarios start from into `DIR`, an empty or new folder, and
prints how to reach it with `p4`: the server root, its rsh `P4PORT`, the users, the changelists by name, and the
command that creates a client for `dev` over the project. The printed commands pass `-p` and `-C none`, which beat
any `P4PORT` or `P4CHARSET` from a `P4CONFIG` file such as `~/.p4config`, the environment or `p4 set`; the seed isn't
a unicode server. They are quoted for a POSIX shell; Windows is untested (#389).

P4V connects over TCP, not rsh. `python -m integration.seed DIR --serve PORT` builds the seed, then runs p4d on
`localhost:PORT` until Ctrl-C; connect P4V's dialog to `localhost:PORT`. The root stays in `DIR/root`, and both forms
print the `p4d` command that serves it again later without rebuilding.

## Writing a scenario

A scenario starts the workspace at a changelist, runs git-p4son, and checks the outcome:

```python
def test_sync_from_an_early_changelist_to_a_later_one(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['initial'])

    workspace.p4son('sync', str(workspace.changes['deletes']))

    assert workspace.files() == workspace.depot_files(workspace.changes['deletes']) | {'.gitignore': b''}
    assert workspace.sync_commits() == [workspace.changes['deletes'], workspace.changes['initial']]
    workspace.assert_clean()
```

- `start_at(change)` syncs the workspace to `change`, runs `init`, runs the git and jj commands `init` lists under
  Next steps, and syncs `change`, as the README's setup does. A scenario about `init` itself does those steps on its
  own, answering with `init(colocate='yes', ...)`: each answer is named, and the rest take their defaults.
- `p4son(...)` runs `git p4son` or `jj p4son`. `git(...)`, `jj(...)` and `p4(...)` run those in the workspace.
- `files()`, `depot_files(change)`, `have()`, `sync_commits()`, `last_synced()`, `changed()` and `assert_clean()`
  read the outcome the same way on both backends. `files()` gives the workspace's files and `depot_files(change)` the
  files a plain `p4 sync` of its view writes at `change`, both as bytes. Compare files against the depot, and spell
  out contents only where they are the point.
- `interrupt_next_p4_sync(after=N)` puts a stand-in `p4` ahead of the real one: the next plain `p4 sync` syncs only
  N files and fails, as a sync killed partway would, and every other command, and every later sync, goes through.
  It is a Python script, so it works on macOS and Linux only for now.

A failing scenario's report gives its directory, which pytest keeps for the last three runs, and every command it
ran, with its output.
