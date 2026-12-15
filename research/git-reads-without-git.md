# Reading git facts without starting git

Research for [#504](https://github.com/neoboid/git-p4son/issues/504), part of the map
[#499](https://github.com/neoboid/git-p4son/issues/499). Sources are git's own documentation and source at
`v2.53.0` (the git on the measuring Mac), linked as `git/<path>:<line>` to
`https://github.com/git/git/blob/v2.53.0/<path>`. Measurements are from an M4 Max, macOS, git 2.53.0, Python 3.13.

## Answer

- **Safe to read directly**, with a fallback to git for anything outside the cases below:
  - **The git dir** (`rev-parse --absolute-git-dir`): `.git` as a directory, or a gitfile `gitdir: <path>`.
  - **The current branch** (`symbolic-ref -q HEAD`, and the rebase `head-name` lookup): `HEAD` as `ref: <name>`.
  - **The commit of HEAD or of a full ref name** (`rev-parse HEAD`): a loose ref file, else `packed-refs`.

  Each falls back to git when `GIT_DIR`, `GIT_COMMON_DIR` or `GIT_WORK_TREE` is set, when the repository uses
  reftable (`HEAD` reads `ref: refs/heads/.invalid`), when `HEAD` is a symlink, or when a file is not in the shape
  below. A prototype agreed with git on loose, packed, unborn, detached, linked-worktree (absolute and relative
  paths), sha256 and mid-rebase repositories, and fell back on reftable and `GIT_DIR`.
- **Not safe to read directly: config values** (`core.autocrlf`, `core.ignorecase`). Agreeing with git needs the
  system file, whose path is compiled into git; the global files and their environment overrides; `-c` values that
  `git -c ... p4son` passes down in `GIT_CONFIG_PARAMETERS`; `include` and `includeIf` (`gitdir`, `gitdir/i`,
  `onbranch`, `hasconfig:remote.*.url`); `config.worktree`; and git's value syntax. The developer's own global config
  sets `core.autocrlf` through an included file, so includes are not a corner case.
- **Not direct either:** revision expressions (`rev-parse --verify REV^{commit}`) and ref listings
  (`for-each-ref --merged/--contains/--points-at`). These need git's object and revision code.
- **A long-lived `git cat-file --batch-command`** answers the commit of any revision (`info HEAD`,
  `info main^{commit}`) in about 40 us, and sees refs and objects that change while it runs, on both ref backends.
  It cannot answer the branch name, the git dir, config values or ref listings. Its start costs one git process
  (4.5 ms), so it saves only from a command's second query on.

Saving per call, measured: a git call through git-p4son's `run()` costs **4.3 to 4.4 ms**; a direct read costs
**9 to 17 us** for refs and HEAD (about 29 us for a naive config read of three files); a query to a running
`cat-file --batch-command` costs **38 to 45 us**. Either saves about 4.3 ms per call on macOS, and on Windows the
whole process start, 40 to 60 ms, per call.

What it is worth to the suite: a default run starts git **22,520** times; about **5,600** of those (25 %) read one of
these facts, and about **3,000** are the ones that are safe to read directly. At 4.4 ms each over 8 workers that is
roughly **1.7 s** of the 65 s baseline for the safe subset and **3 s** for all fact reads, more where a process start
costs more under load (the ticket's 7 ms gives about 2.6 s and 5 s). It is a lever worth having on Windows and a
small one on macOS; it does not reach 10x alone.

## Where git-p4son reads these facts

All in `git_p4son/` at `7044558`:

| Call site | Command | Fact |
| --- | --- | --- |
| `git.py:59` `has_commits` | `rev-parse --verify --quiet HEAD` | HEAD resolves |
| `git.py:70` `get_current_branch` | `symbolic-ref -q HEAD` | current branch |
| `git.py:83` `_get_rebase_branch` | `rev-parse --git-path rebase-merge/head-name ...` | branch under a rebase |
| `git.py:264` `get_autocrlf` | `config -z --get-regexp ^core\.autocrlf$` | `core.autocrlf` |
| `git.py:480` `get_head_commit` | `rev-parse HEAD` | commit of HEAD |
| `git.py:486` `resolve_commit` | `rev-parse --verify --quiet REV^{commit}` | commit of a revision |
| `git.py:508` `branch_exists` | `for-each-ref --format=%(refname) refs/heads/<name>` | a branch exists |
| `git.py:520` `branches_at` | `for-each-ref --points-at=<commit>` | branches at a commit |
| `git.py:541` `nearest_branches_below` | `for-each-ref --merged --no-merged --no-contains` | branches below |
| `git.py:585` `case_only_ignored` | `config --type=bool --get core.ignorecase` | `core.ignorecase` |
| `git.py:669` | `for-each-ref --contains=<commit> refs/heads/` | branches containing |
| `git.py:677` | `for-each-ref --format=%(refname:short) refs/heads/` | all branches |
| `jj.py:80` `_validate_workspace` | `rev-parse --absolute-git-dir` | git dir |
| `jj.py:511` `check_git_imported` | `rev-parse --verify --quiet HEAD` | commit of HEAD |
| `jj.py:519` `check_git_imported` | `for-each-ref --format=%(refname:lstrip=2) %(objectname)` | all branch tips |

`git.py:442`, `:467` and `:653` already use `cat-file` (`--batch`, `--batch-check`, `cat-file commit`), one process
per call.

Counted in one default run (a `git` shim on `PATH` that logs its arguments; it includes the tests' own git calls,
such as the helpers' `rev-parse HEAD` asserts):

| Calls | Command |
| ---: | --- |
| 1,796 | `rev-parse HEAD` |
| 756 | `rev-parse --verify --quiet REV^{commit}` |
| 751 | `config -z --get-regexp ^core\.autocrlf$` |
| 714 | `for-each-ref` for one branch (`branch_exists`) |
| 670 | `rev-parse --absolute-git-dir` |
| 498 | `symbolic-ref -q HEAD` |
| 245 | `config --type=bool --get core.ignorecase` |
| 117 | other fact reads (`rev-parse --verify --quiet HEAD`, `--git-path`, other `for-each-ref`) |
| 22,520 | all git starts; the most are `log` (3,575), `rev-parse` (3,372), `diff` (1,863) and `config` (1,589) |

## What a direct read must handle

### Finding the git dir

- `.git` is a directory, or a gitfile whose content is `gitdir: <path>`, used by linked worktrees and submodules
  (`git/Documentation/gitrepository-layout.adoc:26`). The path may be relative to the gitfile's directory: git reads
  it in `read_gitfile_gently` (`git/setup.c:929`, the prefix check at `:966`), and `extensions.relativeWorktrees`
  (`git/Documentation/config/extensions.adoc`) marks repositories that use relative links.
- A linked worktree's git dir holds `HEAD`, `index` and per-worktree refs, and a `commondir` file pointing, maybe
  relatively to the git dir, at the shared repository (`git/Documentation/gitrepository-layout.adoc:268`). `refs/`,
  `packed-refs` and `config` are read from the common dir (same file, lines 96, 122, 145).
- `GIT_DIR` replaces discovery and `GIT_COMMON_DIR` replaces `commondir` (`git/Documentation/git.adoc:526`, `:566`).
  git-p4son runs git with `cwd` set to the workspace and the inherited environment (`common.py:22`), so a hook that
  runs git-p4son with `GIT_DIR` set changes what git reads. A direct reader falls back to git when any is set.
- `core.worktree` and `core.bare` can move the work tree; git-p4son finds the workspace by walking up to a `.git`
  (`git.py:36`), so it never relies on them, and a direct reader needn't either.
- A direct read skips git's `safe.directory` ownership check (`git/setup.c:1307`). The read is harmless, but a
  repository git refuses would be read without the error a git call gives.

### HEAD and the current branch

- `HEAD` is either `ref: refs/heads/<name>` or an object name (detached), and in legacy setups a symlink
  (`git/Documentation/gitrepository-layout.adoc:128`). git strips trailing whitespace, takes `ref:` followed by any
  whitespace as a symref, and otherwise wants a full hex object name followed by nothing or whitespace
  (`parse_loose_ref_contents`, `git/refs/files-backend.c:608`; the read and the trim in `read_ref_internal`, `:454`).
  Symlinks are followed by hand when they point into `refs/` (same function, line 508). The prototype falls back on
  a symlinked `HEAD`.
- The named branch may not exist yet (an unborn branch), which is legal (layout doc, same entry).
- sha256 repositories (`extensions.objectFormat`, `git/Documentation/config/extensions.adoc`) have 64-digit names.
- During a rebase `HEAD` is detached; the original branch is in `rebase-merge/head-name` or `rebase-apply/head-name`
  in the per-worktree git dir, as `_get_rebase_branch` already reads them.

### Refs

- A loose ref is a file under `refs/` in the common dir, except `refs/bisect/`, `refs/worktree/` and
  `refs/rewritten/`, which are per worktree (`is_per_worktree_ref`, `git/refs.c:896`).
- A ref with no loose file is looked up in `packed-refs` (`read_ref_internal`, `git/refs/files-backend.c:494`). The
  file starts with `# pack-refs with: peeled fully-peeled sorted ` (`git/refs/packed-backend.c:1319`); each line is
  `<oid> <refname>`, and a line starting with `^` gives the peeled object of the tag above it (traits at
  `git/refs/packed-backend.c:676`). A loose file wins over a packed entry.
- On a case-insensitive file system, a loose lookup of `refs/heads/Main` opens `refs/heads/main`. git has the same
  behaviour, which is why `branch_exists` lists refs instead (`git.py:508`). A ref name taken from `HEAD` is exact, so
  the direct read of HEAD's commit is not affected; a direct `branch_exists` would be.
- `GIT_REF_PARANOIA`, reflogs and ref locks do not change what a read returns.

### Reftable

- `extensions.refStorage = reftable` in the repository config marks it (`git/Documentation/config/extensions.adoc:59`,
  parsed at `git/setup.c:675`); refs then live in `reftable/` as binary tables (`git/Documentation/
  ref-storage-format.adoc`). It is opt-in today, but git plans to make it the default for new repositories
  (`git/Documentation/BreakingChanges.adoc:121`).
- To keep older tools from misreading the repository, git writes `HEAD` as `ref: refs/heads/.invalid` and
  `refs/heads` as a file (`git/refs/reftable-backend.c:495`; seen in a probe: `refs/heads` reads "this repository
  uses the reftable format"). A naive reader would report the branch `.invalid`. Checking for that exact `HEAD` is
  the cheapest detection, as it needs no config parse.

### Config

- Files and order (`git/Documentation/git-config.adoc:366`): `$(prefix)/etc/gitconfig`, then
  `$XDG_CONFIG_HOME/git/config` and `~/.gitconfig`, then the repository's `config`, then `config.worktree` when
  `extensions.worktreeConfig` is set (`git/Documentation/config/extensions.adoc:76`); the last value wins.
- The system file's path is compiled in (`git_system_config`, `git/config.c:1467`, `ETC_GITCONFIG`), relative to the
  executable on builds with `RUNTIME_PREFIX` (`git/Makefile:375`), as Git for Windows is. Git for Windows sets
  `core.autocrlf` there, so it cannot be skipped (`CLAUDE.md` notes the same for the tests). Finding it means asking
  git, for example `git config --system --show-origin --list`, which is the process a direct read wants to avoid.
- Environment (`git/Documentation/git-config.adoc:465`): `GIT_CONFIG_GLOBAL`, `GIT_CONFIG_SYSTEM`,
  `GIT_CONFIG_NOSYSTEM`, `GIT_CONFIG_COUNT` with `GIT_CONFIG_KEY_<n>` and `GIT_CONFIG_VALUE_<n>`, and
  `GIT_CONFIG_PARAMETERS` (`git/environment.h:19`). A probe confirmed that `git -c core.autocrlf=true p4son` hands
  `GIT_CONFIG_PARAMETERS='core.autocrlf'='true'` to the subcommand, so a user's `-c` reaches git-p4son's git calls
  today and a direct read would drop it.
- `include.path` and `includeIf.<condition>.path` insert other files in place, relative to the including file, with
  `~` expansion; conditions are `gitdir:` and `gitdir/i:` globs over the git dir (with symlinked and real paths both
  matched), `onbranch:` globs over the current branch, and `hasconfig:remote.*.url:`, which scans ahead in all
  files (`git/Documentation/config.adoc:85` to `:230`).
- Syntax (`git/Documentation/config.adoc:22`): case-insensitive section and key names, case-sensitive subsections,
  the deprecated `[section.subsection]` form, quoting, escapes, `#` and `;` comments, backslash continuation, and a
  bare key meaning true. Booleans accept `yes/on/true/1` and `no/off/false/0/""`.
- `core.ignorecase` is probed and written to the repository config by `git init` and `git clone`
  (`git/Documentation/config/core.adoc:29`), so it is usually in the repository file, but nothing stops a global or
  included setting, and git uses whichever comes last.

### Windows paths

- Gitfiles and `commondir` written by git use forward slashes and may be absolute (`C:/...`) or relative; Python's
  `os.path.join` and `normpath` handle both, and `os.path.isabs` treats a drive path as absolute.
- Git for Windows may print the git dir with forward slashes where a direct read gives backslashes; the one caller,
  `jj.py:80`, compares with `Path.resolve()` on both sides, so either form compares the same. Not probed on Windows.

## A long-lived `git cat-file --batch-command`

- `--batch-command` reads `info <object>` and `contents <object>` lines, one answer per line unless `--buffer` and
  `flush` are used (`git/Documentation/git-cat-file.adoc:143`, `:168`). It arrived in git 2.36
  (`git/Documentation/RelNotes/2.36.0.adoc:75`). An object name that does not resolve answers `<name> missing`.
- `<object>` takes any revision, so `info HEAD` and `info <rev>^{commit}` replace `rev-parse HEAD` and
  `resolve_commit`. It honours every case above (worktrees, packed refs, reftable, `GIT_DIR`, config), because it
  is git.
- A probe kept one process running while another git made a commit, created a branch, packed refs, detached `HEAD`
  and ran `gc --prune=now`. Every later `info` agreed with `git rev-parse`, on the files backend and on reftable, so
  a process per command does not go stale.
- It cannot replace `symbolic-ref` (branch name), `--absolute-git-dir`, `config`, or `for-each-ref` listings. A
  lookup of `refs/heads/<name>` has the same case-insensitive file system problem as a loose read.
- Costs that the measurements leave out: the run log records every git command (`log.command` in `run()`), and the
  process must be shut down with its command, including on Ctrl-C, and kept out of the tests' "job still running"
  check. On Windows a running git that holds pack files open may stop a test's temporary directory from being
  deleted until it exits; this was not probed.

## Measurements

One small repository (one commit, two branches, `core.autocrlf = input`), `GIT_CONFIG_GLOBAL=/dev/null`, medians of
150 to 300 runs after a warm-up:

| Read | Median | p90 |
| --- | ---: | ---: |
| Direct: `HEAD`, then its loose ref | 17.2 us | 18.3 us |
| Direct: `refs/heads/feature` | 8.5 us | 8.6 us |
| Direct: `core.autocrlf`, repository config only | 9.9 us | 10.1 us |
| Direct: `core.autocrlf`, system, global and repository files, no includes | 28.8 us | 32.1 us |
| `cat-file --batch-command`: `info HEAD` | 44.7 us | 46.6 us |
| `cat-file --batch-command`: `info feature^{commit}` | 38.3 us | 40.1 us |
| `cat-file --batch-command`: start and first query | 4.5 ms | |
| `subprocess.run`: `git rev-parse HEAD` | 3.77 ms | 4.03 ms |
| `subprocess.run`: `git symbolic-ref -q HEAD` | 3.74 ms | 3.91 ms |
| `subprocess.run`: `git config core.autocrlf` | 3.66 ms | 3.82 ms |
| `subprocess.run`: `git rev-parse --absolute-git-dir` | 3.72 ms | 3.99 ms |
| `subprocess.run`: `git for-each-ref refs/heads/feature` | 4.18 ms | 4.34 ms |
| `subprocess.run`: `/usr/bin/true` | 1.35 ms | 1.45 ms |
| git-p4son `run(['git', 'rev-parse', 'HEAD'])` | 4.33 ms | |
| git-p4son `get_current_branch` | 4.41 ms | |
| git-p4son `get_autocrlf` | 4.38 ms | |

A git start is about 2.4 ms more than starting `/usr/bin/true`, and `run()` adds about 0.6 ms of logging and
environment work on top. These are single-process numbers; the suite runs 8 workers at once, which the ticket puts
at about 7 ms per start.

The direct-read prototype, checked against git (`rev-parse --verify -q HEAD`, `symbolic-ref -q HEAD`,
`rev-parse --absolute-git-dir`):

| Repository | Result |
| --- | --- |
| Loose `main` | agrees |
| Packed `main` (`pack-refs --all`) | agrees |
| Unborn `main` | agrees |
| Detached `HEAD` | agrees |
| Linked worktree, absolute and relative (`--relative-paths`) | agrees |
| sha256 | agrees |
| Stopped interactive rebase (branch from `head-name`) | agrees |
| reftable | falls back |
| `GIT_DIR` set | falls back |

The measuring and probe scripts were scratch files and are not committed.
