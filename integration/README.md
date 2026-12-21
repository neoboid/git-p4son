# Integration tests

These run git-p4son from the outside, as a user does, against real git and jj repositories and a local p4d. They
are not part of the unit tests in `tests/` or CI. `scripts/bump-version.py` runs them before a
release, and refuses where they can't run. Run them by hand:

```sh
python -m pytest integration -n auto --maxprocesses 8
```

Each pytest-xdist worker builds its own venv and seed; without `pytest-xdist`, drop the `-n` options.

They need `p4d`, `p4`, `git` and `jj` on `PATH`; pytest's header lists the versions found. Install p4d and p4 from
Perforce's downloads. p4d 2026.1 and later start a new root secure, with passwords required; the harness sets each
root it creates back to the open defaults of earlier versions, so scenarios log in as any user without one.

## How a run works

- **git-p4son:** the working tree is installed into a venv of the run's own, and scenarios call `git p4son` and
  `jj p4son` through `PATH`, as a user would. pip builds it in an isolated environment, so each run needs setuptools
  from pip's cache, or the network the first time.
- **The seed:** a p4d server root built once per run from `seed.py`, one depot whose history is a series of named
  changelists, such as `workspace.changes['edits']`. Grow it as scenarios need. It has production's shape at a small
  scale:
  - a unicode server (`P4CHARSET=utf8`), case-insensitive as p4d is on macOS and Windows, with production's typemap:
    `binary+l` content (`.uasset`, `.umap`, `.png`), `+w` binaries (`.dll`, and `.exe` as `binary+w`), source forced
    to `text`, and a `+l` `resource.h`;
  - clients with `noallwrite noclobber nocompress unlocked nomodtime rmdir`, `SubmitOptions: leaveunchanged` and
    `LineEnd: local`;
  - under `//depot/proj`, the project a workspace maps: `initial` adds `src/`, `docs/` and `readme.txt` next to an
    Unreal-like layout, with tracked `Source/`, `Config/` and `Scripts/`, 120 git-ignored `Content/` files and 19
    `Binaries/` files, an allowlist `.gitignore` and a `.p4ignore` that differs from it (`P4IGNORE=.p4ignore`);
  - a tracked file of each type that matters: `text`, `unicode`, `utf8` with a BOM, `utf16`, `text+x`, `text+w`,
    `text+k` and `text+l`;
  - the history: `initial`, then the ordinary span's `edits` and `deletes`, then production-style changelists, such
    as `content_and_source`, which changes content and source together.
- **A scenario's server:** a copy of the seed's root, run in rsh mode. Each p4 command starts p4d on the root, so no
  daemon runs and no port is taken. A scenario may submit to its copy freely: `workspace.upstream.submit(...)` submits
  as a second user, and adds the changelist to `workspace.changes`; `workspace.upstream.pending(...)` makes an empty
  pending changelist of that user's, and `workspace.colleague` submits as a third. Windows uses rsh too, though a p4
  command costs about 180-200 ms there against 44-52 ms with a daemon (#396): a scenario runs about 23 p4 commands, so
  rsh costs about 20-25 s of a 3.5-minute parallel run, and a daemon per scenario would spend a fifth of that starting
  and stopping, and need a port each.
- **Isolation:** each scenario gets a home directory of its own and an environment built from a short list of the
  developer's variables (`PATH`, the temp dir, the locale). `P4CONFIG` names a file that doesn't exist, the other p4
  settings files, git's global config and jj's config live in that home, and the p4 connection is checked before
  anything writes. Your own Perforce servers, `~/.p4enviro`, git and jj config are never read or written.
- **Backends:** the `workspace` fixture runs each scenario once with git and once with jj. Mark a scenario
  `@pytest.mark.backends('git')` to run it on one only.
- **Scenario directories:** each scenario works in a short-named directory under pytest's temp dir, `sN`, which the
  failure report names. A scenario that passes is deleted after it; one that fails is kept. On Windows a p4d left
  running on a scenario's root holds its files, and the scenario errors at teardown, passing or not. There a p4
  stopped or killed mid-command leaves its rsh p4d running, so each p4 starts p4d through `p4d_watchdog.py`, run by
  `pythonw` so it opens no console, which ends the p4d once its p4 has exited. jj writes paths up to
  158 characters below a workspace, and on Windows it fails on a path over 259 characters, even with long paths
  enabled, so a scenario refuses a workspace deeper than 101 characters there; pass a shorter `--basetemp` then.

## Looking at the seed

`python -m integration.seed DIR` builds the seed the scenarios start from into `DIR`, an empty or new folder, and prints
how to reach it with `p4`: the server root, its rsh `P4PORT`, its users (`seeder`, `upstream` and `dev`, all created by
the seed), the changelists by name, and the command that creates a client for `dev` over the project. The printed
commands pass `-p` and `-C utf8`, which beat any `P4PORT` or `P4CHARSET` from a `P4CONFIG` file such as `~/.p4config`,
the environment or `p4 set`; the seed is a unicode server. They are quoted for a POSIX shell, and on Windows for
PowerShell 7 (`pwsh`); Windows PowerShell 5.1 mangles the rsh port's quotes.

P4V connects over TCP, not rsh. `python -m integration.seed DIR --serve PORT` builds the seed, then runs p4d on
`localhost:PORT` until Ctrl-C; connect P4V's dialog to `localhost:PORT`. The root stays in `DIR/root`, and both forms
print the `p4d` command that serves it again later without rebuilding.

## Writing a scenario

A scenario starts the workspace at a changelist, runs git-p4son, and checks the outcome:

```python
def test_sync_from_an_early_changelist_to_a_later_one(workspace: Workspace) -> None:
    workspace.start_at(workspace.changes['initial'])

    workspace.p4son('sync', str(workspace.changes['deletes']))

    assert workspace.files() == workspace.depot_files(workspace.changes['deletes'])
    assert workspace.sync_commits() == [workspace.changes['deletes'], workspace.changes['initial']]
    workspace.assert_clean()
```

- `start_at(change)` syncs the workspace to `change`, runs `init`, runs the git and jj commands `init` lists under
  Next steps, and syncs `change`, as the README's setup does. A scenario about `init` itself does those steps on its
  own, with `init('--jj', ...)`: its options, as `git p4son init` takes them, and the rest take their defaults.
  `run_next_steps(done)` then runs the git and jj commands an `init` listed.
- `p4son(...)` runs `git p4son` or `jj p4son`. `git(...)`, `jj(...)` and `p4(...)` run those in the workspace.
- A `p4son` or `init` run, as `Run`, carries the events of the log file it wrote in `.git-p4son/logs`. Check
  git-p4son's side of the outcome on them, never on the wording of its output: `job(title)` gives the end of the job
  whose title starts with `title`, with its status, message and data, `listed(label)` what the report items with
  `label` in their label list, `commands('p4')` the p4 command lines it ran, and `failure` its failure record, with
  its job stack, error and advice. A run that breaks a rule of the job tree, a `violation` event in its log file,
  fails its scenario.
- `commit(message, write=..., delete=..., rename=...)` commits a change as the user would, on both backends: on git
  on a branch `feature`, made from `main` when on it, and on jj as a change on top. `pending()`, `opened(change)`,
  `description(change)` and `shelved(change)` read the pending changelists `new` and `update` make from p4, and a
  run's `result` is its command's result, such as `alias show`'s changelist; a listing such as `alias list`'s is
  items, read with `listed`.
- `files()`, `depot_files(change)`, `have()`, `tracked()`, `writable()`, `sync_commits()`, `last_synced()`,
  `cherry_picks()`, `on_sync_tip()`, `changed()` and `assert_clean()` read the outcome the same way on both backends.
  `files()` gives the workspace's files and `depot_files(change)` the files a plain `p4 sync` of its view writes at
  `change`, both as bytes. Compare files against the depot, and spell out contents only where they are the point, as
  `local_text('...\n')`: a text file has the platform's line endings, as p4 writes it under `LineEnd: local` and
  `write_text` writes a scenario's edit.
- The seed's `.gitignore` is an allowlist, `GITIGNORE` in `seed.py`: a file outside its `!` lines syncs but stays
  untracked, and `files()`, `changed()` and `assert_clean()` can't tell. A scenario that adds a new top-level file or
  folder adds a `!` line for it there, or asserts on `tracked()` when being ignored is the point.
- `write_config(toml)` adds a setting no git-p4son command makes, such as a review tool's table, to
  `.git-p4son/config.toml`: keys of a table it already has, such as `[sync]`, go in under that table's header.
  `recorder(name)` gives the command line of an outside tool, such as a review tool or a hook: a script that records
  each run, its arguments, folder and, with `ask=True`, the answer it read to a question, for `recorded(name)`, prints a
  line, or `output` if given, such as a sync target's changelist, and exits with `exit_code`. Calling it again for
  `name` rewrites the script, such as to make a failing tool work, and keeps the record.
- `interrupt_next_p4_sync(after=N)` puts a stand-in `p4` ahead of the real one: the next plain `p4 sync` syncs only
  N files and fails, as a sync killed partway would, and every other command, and every later sync, goes through.
  With `skip=N` it lets N plain syncs through first, such as a catch-up pass before the one to interrupt.
  With `ctrl_c=True` it interrupts git-p4son as a user's Ctrl-C does, once the N files are synced: on macOS with
  SIGINT to the run's process group, and on Windows, where only a Ctrl-Break can go to one group, with a Ctrl-Break,
  which git-p4son takes as a Ctrl-C. Every run after it has a process group of its own, so the harness isn't hit.
  With `kill=True` it kills git-p4son instead of failing, so git-p4son's own failure handling never runs. Call it
  again to interrupt the plain `p4 sync` after that call too, such as the one an interrupted `sync --abort` runs.
  On Windows the stand-in is a launcher `p4.exe`, as pip makes for a console script, and the kill gives git-p4son
  the exit code `WINDOWS_KILLED`, as Windows has no signals for git or jj to report.

- `hold_file(path, process=...)` runs a process of that name holding the file open, as an editor holds an asset,
  until `release_files()`, which the fixture also calls when the scenario ends. On Windows it holds the file sharing
  only reads, so p4 can't replace it, and `tasklist` lists it for `[sync] blocking-processes`. On macOS an open file
  doesn't stop p4, so it stands in by making the file's folder immutable, which stops p4 writing any file there: hold
  a file whose folder the sync changes nothing else in, unless that's the point. The process is a copy of `sleep`
  there, which `ps` lists by name. Linux has no stand-in. `ps` and `tasklist` list every process on the
  machine, so a scenario expecting no blocking process can see another scenario's, such as its run on the other
  backend.

A failing scenario's report gives its directory, which pytest keeps for the last three runs, and every command it
ran, with its output and, for a `p4son` run, its log file.
