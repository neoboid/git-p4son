# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

git-p4son is a Python CLI tool that bridges Perforce (P4) and Git. It maintains a local git repository within a
Perforce workspace, keeping a `main` branch in sync with the Perforce depot while supporting feature branches for
local development.

## Development Commands

```bash
# Install in development mode, with the test, format and type-check tools
pip install -e . pytest pytest-xdist autopep8 mypy==2.4.0

# Point git at the repo's hooks: pre-commit checks autopep8
scripts/setup-hooks.sh

# Run the tool
git p4son [command] [options]
python -m git_p4son [command] [options]
```

The project has zero external dependencies (standard library only). Python 3.11+ is required.

Run tests with:
```bash
# The default run, for iterating: a smoke set of a few seconds
python -m pytest tests/ -n auto --maxprocesses 8

# The full suite, as CI and the bump script run it: run it before asking for a review
python -m pytest tests/ -n auto --maxprocesses 8 --full
```

The default run leaves out the tests that need jj or a shell (the classes `requires` marks, the `on_jj` twins among
them) and the command tests (`P4RepoTestCase`) not marked `@pytest.mark.smoke`; `in_default_run` in `tests/helpers.py`
decides, and pytest's header and summary say when it ran. A run that names a test file or a test (`tests/test_new.py`,
or `...::TestNew::test_shelve`), or chooses tests with `-k`, `-m` or `--lf`, runs all it chooses. A new command test is
full-suite only unless marked `smoke`; mark one only for a command or flow the smoke set has no happy path for yet.

The tests run the jobs in strict mode (`tests/__init__.py`), which raises on a job that breaks a rule of the job
tree, where a real run only records it (see Code Style), and fail a test that ends with a job still running
(`tests/conftest.py`).

The tests are isolated in temporary directories, so they run in parallel with `pytest-xdist`; without it, drop the `-n`
options. The jj tests are skipped when `jj` is not on `PATH`, and the completion tests when their shell is not, unless
the run requires it with `--require TOOL` (`jj`, `bash`, `zsh` or `pwsh`, repeated for each, in `tests/conftest.py`), as
CI does, to make them fail instead. `scripts/install-jj.py VERSION DEST` downloads jj's official binary, as CI does.
`on_jj(TestClass)` in `tests/helpers.py` runs a command test class again on the jj backend, as a `JjTestCase`.
`tests/__init__.py` points `GIT_CONFIG_GLOBAL` at an empty config of the tests' own, with no global ignore or
attributes file, so a developer's global git settings don't reach git or jj in the tests. The system config still
applies, as Git for Windows sets `core.autocrlf` there. It also drops the variables that tie git to a repository
(`git rev-parse --local-env-vars`), as a hook in a linked worktree passes its `GIT_DIR` down to the tests it runs.

The integration tests in `integration/` run git-p4son from the outside, installed in a venv, against real git, jj and
a local p4d in rsh mode; see `integration/README.md`. They need `p4d` and `p4` on `PATH`, run on macOS and Windows
(Linux untested), and are not part of the unit tests or CI. The bump script runs them before a release:
```bash
python -m pytest integration
```

Format code with `autopep8`:
```bash
autopep8 -i -r git_p4son/ tests/ integration/
```

**Important:** Before committing, always run `autopep8 -i -r git_p4son/ tests/ integration/` to format all changed code.
The project must stay PEP 8 compliant at all times.

Type-check `git_p4son/`, `tests/` and `integration/` with mypy in strict mode, once for Linux and once for Windows. Test
functions may leave out annotations, but their bodies are still checked, and the shared `tests/helpers.py` is held to
full strict:
```bash
scripts/typecheck.sh
```

The settings are under `[tool.mypy]` in `pyproject.toml`. mypy is pinned to 2.4.0; bump it in a commit of its own.
Code that only type-checks on one platform, such as platform-only imports, goes under `sys.platform == 'win32'`
checks, which mypy narrows on; it does not narrow on `os.name`.

## Architecture

**`cli.py`** builds the argparse parser (`create_parser`), where each command registers its handler with
`set_defaults(func=...)` (and `needs_workspace=False` for commands that run outside a repo). `main` writes output to a
pipe or file in UTF-8, makes a Ctrl-Break on Windows stop a run as a Ctrl-C does, sets the output mode (`--output`, else
`core.output`), and `run_command` runs the command as the root job, `git p4son <command>`, whose result is the exit
code. In it, much of it as jobs of their own, it does the shared setup before calling `args.func`: finding the
workspace, opening the run's log file in `.git-p4son/logs`, running the rest in the workspace context
(`jobs.in_workspace`), checking no interrupted sync waits to be finished (`check_no_interrupted_sync`) and the change
contains the sync branch's tip when the parser's `needs_clean` says so (the backend's `check_on_sync_tip`), resolving
the `branch` keyword to an alias, reading `-F` message files, taking `new`'s and `review`'s base from the backend's
`implicit_base` when `-b` is left out (their parsers set `implicit_base`; `update`, with `defers_base`, takes it itself
without a record) and checking it contains the sync branch's tip
and is below the change (`check_base`, which `update` calls itself for the base its alias records), deriving a message
from HEAD, checking the workspace is clean once when the parser's `needs_clean` says so (`check_clean_workspace`), and
ending a dry run with "Dry run, nothing changed". The root job reports a failure, and `main` turns it into an exit code,
reporting only one raised before the root job started. `cli.py` also holds `completion_command` and sends `complete` to
`complete.py` before argparse runs.

The module-by-module map is in `ARCHITECTURE.md`. Read the part you are changing first, and update it with the
code.

## Python Version

When bumping the minimum Python version, update all of these locations:
- `pyproject.toml` (`requires-python`, classifiers and `[tool.mypy] python_version`)
- `README.md` (install requirements)
- `CLAUDE.md` (this file, development commands section)
- `.github/workflows/test.yml` (CI test matrix, which `publish.yml` requires to pass before releasing): the
  oldest-Python jobs, `test (3.11, windows)` and `test (3.11, jj floor)`, and the required checks of `main`'s
  ruleset of those names

CI tests the oldest and the newest supported Python, not those between. When a Python releases, move the newest
jobs to it, with the ruleset's required checks and `pyproject.toml`'s classifiers.

## jj Version

CI runs the tests on the newest jj release and the oldest supported one, pinned as `JJ_LATEST` and `JJ_FLOOR` in
`.github/workflows/test.yml`. Bump `JJ_LATEST` when jj releases. When raising the minimum jj version, update all of
these together, with a CHANGELOG note:
- `git_p4son/jj.py` (`_MIN_VERSION`)
- `.github/workflows/test.yml` (`JJ_FLOOR`)
- `README.md` (the Jujutsu section)
- Once the floor reaches 0.42, `add_p4son_alias`'s plain-form branch (`_ALIAS_DOC_VERSION`), its test and the
  README's 0.41 alias sentence go

## Code Style

- Comments and docstrings must not obscure the code. Keep the commentary sparse; the code should carry the meaning.
- Docstrings are one line. Add a second short paragraph only for a contract the caller can't see from the signature,
  such as an exception raised or a special return value. No Args/Returns sections, no implementation walkthroughs.
- Write a `#` comment only for what the code cannot show: a data format, a platform quirk, or a non-obvious reason.
  Keep it to one line, two at most. Never restate the code or the `log.error` next to it.
- Design rationale, history and the reasoning behind a fix belong in the commit message, not in comments.
- Every step is a job (`jobs.py`): `@job('Title {arg}')` on a function, a `Job` class, often a dataclass of typed
  options with `from_args`, or `run_job(title, body)`. It returns `ok(message, value)` or `warn(...)`, whose message
  is its status line. A job either runs commands (a leaf) or starts jobs (a composite), never both: split a step that
  would. Jobs read the workspace from `workspace()`, not from `argparse`.
- What a step found, such as a file list, is a report item (`Fact`, `Items`, `Files`, `Table` in `report.py`), given
  in its result's `report`, which the run's report repeats, or shown while it runs with `show()`, or `report()` to
  repeat it too. Don't print it with `log.info`. Advice to act on is a `warn` result, or a note on the error.
- A fatal failure raises `CommandError` (from `common.py`), with its detail items attached: `raise attach(
  CommandError(...), Files(...))`. The job it is raised in reports it, once; a job it passes through adds to it with
  `error.add_note(...)`, such as how to resume, and never raises a new error for it. So functions do not log an error
  and return `None`/`False`/`1` for their callers to pass on. `log.error` is only for failures the command reports and
  carries on past, such as a failing hook.
- A question is a `Question` (`questions.py`) with a key, asked with `ask()`, never with `input()`, so it can be
  answered up front, as `init`'s options do, and in JSON output.
- Only status lines follow a step's last command, and a command's result, such as `alias show`'s, goes through
  `log.result`, which quiet output still prints, so `--porcelain` keeps it. The command test helpers fail on a line
  after a step's status (`stray_lines`).

## Git Conventions

- Version bump commits should use the format: `Release git-p4son vX.Y.Z`. Releases go through a pull request, as `main`
  requires one. From an up-to-date `main`, `scripts/bump-version.py` (`patch|minor|major`) runs the unit tests and the
  integration scenarios, refusing where they can't run, such as without `p4d`, `p4` or `jj`, and bumps the version and
  the changelog; `--finalize` commits them on a `release-vX.Y.Z` branch and opens the pull request; once it
  is merged, `--publish` tags the merged commit on `main`, which starts the PyPI publish, and creates the GitHub
  release.
- Never commit plan/analysis markdown files (e.g. `release-notes.md`, `default-message.md`) together with the
  implementation changes. These files are a communication tool between the user and Claude, not part of the codebase.
