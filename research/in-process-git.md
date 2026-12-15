# Doing git and jj operations in process

Research for [#509](https://github.com/neoboid/git-p4son/issues/509), part of the map
[#499](https://github.com/neoboid/git-p4son/issues/499). Libraries were installed in a throwaway venv (PyPI versions
as of 2026-12-15: pygit2 1.21.0 with libgit2 1.9.7, dulwich 1.2.22, GitPython 3.2.1) and probed against git 2.53.0 and
jj 0.47.1 on an M4 Max, macOS, Python 3.13. Call sites are in `git_p4son/` at `7044558`.

## Answer

- **GitPython does not avoid starting git.** Its README says it "needs the `git` executable ... for most operations",
  and that the project is in maintenance mode and "not suited for long-running processes". Measured with a
  `Popen` spy, every read starts git: the HEAD commit starts `git cat-file --batch-check`, `is_dirty` two gits, a
  diff `git diff-tree`, a log `git rev-list` and `git cat-file --batch`. It is as slow as git or slower (6 to 14 ms per
  read). Ruled out.
- **pygit2 (libgit2)** and **dulwich** really are in process. A read costs 0.1 to 0.4 ms on a small repository, the
  open included, against 6 to 13 ms for a `git` process, so each read moved saves a whole process start.
- **Neither matches git where git-p4son is sensitive.** Probed against git:
  - libgit2 ignores `GIT_CONFIG_GLOBAL` (the tests' isolation relies on it), `GIT_CONFIG_PARAMETERS` (`git -c ...
    p4son`), `includeIf "hasconfig:..."` and `GIT_DIR`; cannot open a reftable repository; does not support sparse
    checkouts (it reports the sparse files as deleted); runs no filter drivers (such as git-lfs) and no hooks.
  - dulwich honours `GIT_CONFIG_GLOBAL`, filter drivers, reftable and sparse checkouts, but ignores
    `GIT_CONFIG_PARAMETERS` and `includeIf` in the global and system config. It is slower than git for status in a
    larger tree (31 ms against 11 ms for 2,000 files) and for rename detection (17 ms against 10 ms).
- **jj has no Python binding and no server mode.** Nothing on PyPI or GitHub binds `jj-lib`. jj's roadmap lists an
  RPC API (`jj api`, not in 0.47.1) and a better Rust API for UIs as future work, tracked on
  [jj-vcs/jj#3034](https://github.com/jj-vcs/jj/issues/3034), still open; `jj-lib` (0.48.0) has no stable API. A jj
  call stays a process.
- **What it would be worth:** only the git reads between commits (`rev-parse`, `log`, a `diff` of two commits,
  `for-each-ref`, `merge-base`, `cat-file`) are safe candidates; config, status, the index, checkout and commit are
  where the libraries differ from git. Those reads are roughly 9,000 of a default run's 22,520 git starts (`log`,
  `rev-parse` and `diff` alone are 8,810, some of them worktree diffs), part of them the tests' own helpers.
  At 4.3 to 6 ms each over 8 workers that is at most 5 to 7 s of the 65 s macOS baseline, and 45 to 70 s on Windows
  at 40 to 60 ms a start. It would split git's reads between two implementations, and it would be git-p4son's first
  dependency.
- **Recommendation for the map:** no slice to adopt a library. Reading the safe facts directly (#504) gets the
  cheapest part of this without a dependency. If Windows numbers later make git reads the bottleneck, pygit2 limited
  to commit-to-commit reads is the candidate, behind a check that falls back to `git` for reftable, `GIT_DIR` and
  similar.

## What git-p4son runs

`git.py` and `jj.py` call `run(['git', ...])` about 70 times. Grouped, with the counts of one default run from #504's
shim (22,520 starts; `log` 3,575, `rev-parse` 3,372, `diff` 1,863, `config` 1,589 the largest). In-process support
in pygit2 / dulwich, and the risk of differing from git (lines in `git.py`):

| Operation | Lines | pygit2 / dulwich | Risk |
| --- | --- | --- | --- |
| `rev-parse HEAD`, `REV^{commit}`, `symbolic-ref` | 59-83, 480-486 | yes / yes | low; libgit2 refuses reftable |
| `for-each-ref --merged/--contains/--points-at` | 508-541, 669-677 | walk in Python | medium: git's filters redone |
| `merge-base`, `rev-list --merges` | 534-561 | yes / yes | low |
| `log --format`, `--grep`, `--invert-grep` | 386, 527, 730-800 | walk in Python | medium: git's regex |
| `diff --name-status -M` of commits, `diff-tree` | 354, 603, 636 | yes / yes | medium: own rename scoring |
| `cat-file --batch`, `hash-object` | 442, 467, 653-662 | yes / yes | low |
| `config` (`core.autocrlf`, `core.ignorecase`) | 264, 585 | partly / partly | high: see the probes |
| `status`, `diff --name-only` of the worktree | 131-163 | yes / yes, slower | high: eol, sparse, filters |
| `ls-files --ignored`, `check-ignore` | 567, 618 | yes / yes | medium: matched in the probe |
| `add`, `update-index`, `read-tree`, `write-tree` | 122-218, 299-309 | yes / yes | high: filters and eol on add |
| `commit`, `commit-tree`, `update-ref` | 219-239, 323, 665 | yes / yes | high: hooks, none in libgit2 |
| `checkout`, `switch`, `reset`, `checkout-index` | 248, 282-293, 495-500 | yes / yes | high: eol, sparse, filters |
| `merge-file -p` | 844 | yes / yes | medium |

## Probes against git

Each in a scratch repository with its own `HOME`, reading `core.autocrlf` through `Repository.config` (pygit2) and
`Repo.get_config_stack()` (dulwich):

| Case | git | pygit2 | dulwich |
| --- | --- | --- | --- |
| global config with `include.path` | input | input | input |
| `GIT_CONFIG_GLOBAL` pointing elsewhere | true | input (ignored) | true |
| global `includeIf "gitdir:..."` | input | input | unset |
| global `includeIf "onbranch:main"` | input | input | unset |
| global `includeIf "hasconfig:remote.*.url:..."` | input | unset | unset |
| `GIT_CONFIG_PARAMETERS` (from `git -c`) | true | unset | unset |
| reftable repository, HEAD | commit | error: unsupported `extensions.refstorage` | commit |
| linked worktree, current branch | `refs/heads/side` | same | same |
| `core.autocrlf=true`, LF in the index, CRLF on disk, status | clean | clean | clean |
| sparse checkout of `a/`, status | clean | `b/2` deleted | clean |
| `core.ignorecase=true`, `*.TMP` against `a.tmp` | ignored | ignored | ignored |
| `filter.up.clean = tr a-z A-Z` on add | filtered | not filtered | filtered |
| `GIT_DIR` set, cwd outside the repository | found | not found | not tried |

The libgit2 gaps are open upstream issues: sparse checkout
[libgit2#2263](https://github.com/libgit2/libgit2/issues/2263), reftable
[libgit2#5352](https://github.com/libgit2/libgit2/issues/5352), `hasconfig`
[libgit2#6641](https://github.com/libgit2/libgit2/issues/6641). libgit2 keeps a
[list of differences from git](https://github.com/libgit2/libgit2/blob/main/docs/differences-from-git.md). In
dulwich, `Repo.get_config()` passes `includeIf` matchers, but `StackedConfig.default_backends()` reads the global and
system files without them (`dulwich/repo.py:1160`, `dulwich/config.py:1592-1613` in 1.2.22).

The developer's own global config sets `core.autocrlf` through an included file (#504), and git-p4son passes
`core.autocrlf` and `core.ignorecase` with `-c` on several calls, so config is not a corner case.

## Measured on macOS

Median of 200 to 300 runs per read, in-process reads opening the repository each time as a fresh command would; the
"open" columns reuse an open repository. `git` is `subprocess.run` with captured output, as `run()` does.

Small repository (3 files, 6 commits, one rename; the size of a unit test's):

| Read | git | pygit2 | pygit2 open | dulwich | dulwich open |
| --- | ---: | ---: | ---: | ---: | ---: |
| HEAD commit | 6.0 ms | 0.20 ms | 0.02 ms | 0.11 ms | 0.02 ms |
| `refs/heads/main` | 6.0 ms | 0.16 ms | 0.01 ms | 0.09 ms | 0.01 ms |
| status, dirty files | 12.7 ms | 0.43 ms | 0.11 ms | 3.7 ms | 3.6 ms |
| `diff --name-status -M` of two commits | 7.3 ms | 0.31 ms | 0.04 ms | 0.35 ms | 0.26 ms |
| `log --format='%H %s' base..tip` | 7.2 ms | 0.38 ms | 0.13 ms | 0.52 ms | 0.42 ms |

Larger repository (2,000 files, 202 commits):

| Read | git | pygit2 | pygit2 open | dulwich | dulwich open |
| --- | ---: | ---: | ---: | ---: | ---: |
| HEAD commit | 6.4 ms | 0.20 ms | 0.02 ms | 0.12 ms | 0.03 ms |
| status, dirty files | 11.2 ms | 7.3 ms | 4.8 ms | 31.7 ms | 30.9 ms |
| `diff --name-status -M` of two commits | 9.8 ms | 2.2 ms | 0.25 ms | 17.4 ms | 17.3 ms |
| `log` of 201 commits | 14.0 ms | 5.6 ms | 5.3 ms | 13.9 ms | 13.8 ms |

Importing costs once per process: pygit2 33 ms, dulwich 27 ms, GitPython 54 ms. The results agreed with git (same
201 commits, 100 changes with the one rename, the same two dirty files). A git start measured 6 ms here against
#504's 4.3 ms through `run()`, on a busier machine.

GitPython, small repository, for comparison: HEAD commit 6.2 ms (1 git process), `is_dirty` 13.4 ms (2), a diff
14.2 ms (2), `iter_commits` 12.7 ms (2).

## Libraries

- **GitPython:** runs `git`; pure Python with gitdb and smmap (2.2 MB); BSD-3-Clause; Python 3.8+; in maintenance
  mode by its README; 3.2.1 on 2026-10-14.
- **pygit2:** a C extension over libgit2 through cffi, bundling libgit2, OpenSSL and libssh2 (7.1 MB); wheels for
  macOS x86_64 and arm64 and Windows x86, x64 and arm64 on CPython 3.11 to 3.15 and PyPy, no pure fallback; GPLv2
  with linking exception; Python 3.11+; 1.21.0 on 2026-11-04, six releases in 2026.
- **dulwich:** Python with optional Rust (PyO3) extensions (8.2 MB) and urllib3; wheels for the same platforms on
  3.10 to 3.15 plus a pure `py3-none-any` fallback; Apache-2.0 or GPL-2.0-or-later; 1.2.22 on 2026-11-25, releases
  every few weeks.

Sources: each project's PyPI JSON (`https://pypi.org/pypi/<name>/json`), the installed wheels' metadata, GitPython's
README (`REQUIREMENTS`, `LIMITATIONS`), `git/cmd.py` and `git/db.py` (`GitCmdObjectDB` talks to `git cat-file`),
dulwich's README ("doesn't call out to git directly", "optional Rust bindings").

Others: the `gitoxide` package on PyPI (0.4.1) is a third-party binding to gix, first released 2026-07-12, with two
stars on GitHub and no Windows arm64 wheel; too young to depend on. The gitoxide project ships no Python binding.

## jj

- No binding: PyPI's `jj` and `jujutsu` names are unrelated projects; no `jj-lib` binding on PyPI or in a GitHub
  repository search.
- jj's [roadmap](https://github.com/jj-vcs/jj/blob/main/docs/roadmap.md) lists "Better Rust API for UIs" (UIs such as
  gg copy logic out of `jj-cli`) and "RPC API" (a `jj api` command giving tools an address to talk to, so they work
  with any build's backends). Both are unbuilt; maintainers confirm on
  [jj-vcs/jj#3034](https://github.com/jj-vcs/jj/issues/3034) ("Using `jj` as library in third party projects", open)
  that the issue tracks them. jj 0.47.1 has no `api` subcommand and no daemon or server mode
  ([#4854](https://github.com/jj-vcs/jj/issues/4854) asks for a daemon for other reasons).
- A Rust extension over `jj-lib` would have to track jj's unstable on-disk formats and API release by release, and
  match the user's installed jj. The levers for jj remain fewer, folded `jj log` calls (#502).

## What a first dependency would cost

- **Install:** `pyproject.toml` has no dependencies today; pip and pipx would pull pygit2 and cffi (or dulwich and
  urllib3). Wheels cover macOS and Windows on every supported Python, so no compiler on those platforms; a new
  CPython or an unusual platform waits for wheels (pygit2 has no pure fallback; dulwich does).
- **Two gits:** git-p4son would read with libgit2 or dulwich and still write, check out and commit with the user's
  `git`, which runs hooks, filters and the user's config. Any difference above shows up as git-p4son and git
  disagreeing about the same repository, worst on the Windows machines that are production.
- **Tests and output:** the suite isolates git through `GIT_CONFIG_GLOBAL`, which libgit2 ignores; in-process reads
  would not appear as commands in a run's log or JSON output; the job rule that a leaf runs commands would need a
  reading for in-process calls.
- **Licences:** both are compatible with git-p4son's MIT licence as separate packages.
