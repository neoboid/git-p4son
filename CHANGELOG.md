# Changelog

## Unreleased

## 0.17.0

- `new` and `update` shelve once per commit by default; `--no-per-commit` shelves once, and the alias remembers it
- `update` shelves a changelist that already has a shelf, unless given `--no-shelve`, and `--review` or
  `--review-tool` puts an existing changelist up for review
- `update` of a changelist without a record takes the commits since the nearest branch or bookmark below, not only
  the newest one
- jj commands start faster, most on Windows, as each runs jj fewer times
- On Windows, resuming an interrupted sync also clears the temporary files p4 left beside the files it was writing

## 0.16.0

- `--output tree` shows the steps nested, `--output json` as JSON lines for agents; `core.output` sets the default
- Each run writes its steps and commands to a log file in `.git-p4son/logs`
- A run ends with a report of its result and warnings, and a failure is reported once, at the step it stopped
- `init` takes its settings as options, such as `--depot-root` and `--jj`, and their defaults without asking;
  `--interactive` asks
- On Windows, Ctrl-Break stops a run as Ctrl-C does, so an interrupted sync can be resumed
- A Ctrl-C while p4 runs no longer fails with "release unlocked lock"
- Output to a pipe or a file is UTF-8, so an emoji in a commit subject no longer fails on Windows
- Completion handles PowerShell branch names outside ASCII and jj aliases such as `p4.son`
- With jj, `update` refuses a changelist whose base bookmark was deleted, as on git

## 0.15.2

- Python 3.14 is supported
- With jj, `sync --abort` no longer leaves an empty file staged for each file the sync had added
- `sync` keeps your version of a file git can't merge back, such as a `utf16` one, rather than leaving it empty
- Resuming an interrupted sync clears a half-written `utf16` file, as it does a text one
- In a CRLF workspace, conflict markers in a merged-back file use CRLF too
- `sync` lists the files p4 refused to replace from the workspace root
- On Windows:
  - `sync` lists files with forward slashes, as git and jj do
  - a merged-back `utf16` file no longer gets a stray byte at each line ending
  - with Python 3.11, a second Ctrl-C stops p4 at once

## 0.15.1

- `sync` and `cherry-pick` refuse a dirty workspace before contacting the Perforce server, and their dry runs now run
  every check
- With jj, a dry run no longer changes anything in jj
- With jj, messages suggest `jj p4son` commands

## 0.15.0

- An interrupted sync is now resumed on the next `git p4son sync`, or given up with `git p4son sync --abort`. It
  covers a sync stopped partway by a Ctrl-C, a file p4 couldn't replace, a crash or a kill, and changes and commits
  made while it was interrupted come back at the end. See "Resuming an interrupted sync" in the README
- `new`, `update`, `review` and `cherry-pick` refuse while a sync is interrupted
- Every command line sits under its step's heading, and nothing prints after a step's last `[ok]` or `[warn]`
- The `jj p4son` completion works after any jj alias that runs git-p4son. `GIT_P4SON_JJ_ALIAS` is no longer read

## 0.14.0

- **Breaking:** `sync`, `cherry-pick`, and `writable apply` and `disable` refuse a workspace whose client spec has the
  `allwrite` option, which git-p4son no longer supports. Change it to `noallwrite` with `p4 client`; the README's
  `allwrite` section has the one-time step after the switch

## 0.13.2

- A Ctrl-C or an error during the post-sync hooks of `sync` or `cherry-pick` stops the hooks but still finishes the
  command: it returns to where it started and exits with code 1, where it used to stay on the sync branch
- In a git workspace, git-p4son runs one command at a time, as in a jj workspace: a second one stops with "Another
  git-p4son command is running in this workspace". A hook that runs git-p4son runs under the lock of the command that
  started it
- In a jj workspace, a program a hook starts and leaves running, such as an editor, no longer runs git-p4son without the
  workspace's lock
- `sync` and `cherry-pick` stop p4 with an interrupt it cleans up after (SIGINT, or Ctrl-Break on Windows) instead of
  killing it, so a failed rename or a Ctrl-C no longer leaves half-written files. A second Ctrl-C kills it at once
- A `sync` of several changelists no longer warns that a file an earlier changelist of it added was "deleted locally but
  modified in Perforce", on `allwrite` workspaces and for files of a `+w` type
- `sync` no longer stops with "p4 unexpectedly refused to replace the files above" when Perforce adds a git-ignored `+w`
  file where a writable one is already on disk: the file is kept and listed as not synced

## 0.13.1

- `sync`, `cherry-pick`, `new`, `review` and `update` handle files whose names hold `@`, `#`, `%` or `*`, which p4
  read as revision and wildcard syntax, stopping the command. Local paths are now escaped for p4, and `add` runs
  with `-f`
- `sync` merges back a committed local change in a read-only file, as `git p4son writable off` leaves it, where
  Perforce used to overwrite it without a merge-back
- On `allwrite` workspaces, `sync` left files with local changes out of the sync commit, as Perforce refuses to
  replace or delete them whatever their write bit, and files added on both sides too. It now syncs them with
  `p4 sync -f` and merges the local changes back, and lists the git-ignored files Perforce skipped as not synced

## 0.13.0

- Sync targets: name a command in `[sync.targets]` in `.git-p4son/config.toml` that prints a changelist, such as
  the newest one your CI has marked good, and `sync <name>` syncs to it. `[sync] default-target` makes a bare
  `sync` go there, while `sync head` still goes to the latest changelist
- A review tool's `$(name)` may hold a hyphen, as `$(depot-root)` does in a sync target's command
- Hooks are commands in `[hooks]` in `.git-p4son/config.toml`, `pre-sync` and `post-sync` each a list of them,
  replacing the executable files in `.git-p4son/hooks/<hook>/`:
  - They run from the workspace root, not the directory sync was run from
  - `$(backend)`, `$(last-synced)`, `$(depot-root)` and, in `post-sync`, `$(synced)` fill in their arguments.
    `GIT_P4SON_BACKEND` and `GIT_P4SON_REPO_ROOT_DIR` are no longer set
  - A hook file in `.git-p4son/hooks/` stops `sync` and `cherry-pick` until a command names it, and they print the
    `[hooks]` lines that run it
  - `[core.script-runners]` is no longer read: a command names its interpreter

## 0.12.0

- With git, `new` and `review` take the nearest branch below yours as the base, down to the sync branch, as jj
  takes the nearest bookmark. The branch's upstream no longer picks it: pass `-b` for another base
- `new`, `update` and `review` refuse:
  - a branch that isn't rebased onto the latest sync, where its files would undo what the sync brought in
  - a branch with a merge commit above the sync branch: rebase instead of merging
  - a base below the latest sync, such as a miscounted `-b HEAD~3`
  - a base the change isn't built on, such as a branch beside it
  - a workspace without the sync branch, such as after renaming it: set `[sync] branch` to the one you sync onto
- With git, a base that names a branch is that branch, also when a tag has the same name
- `new` no longer takes `--no-edit`, which created a changelist without opening its files. `update --no-edit` stays
- A message printed while a command runs, such as "All files up to date" during a sync, goes below its command
  line instead of onto it

## 0.11.0

- New `cherry-pick` command: sync only a submitted changelist's files onto the sync branch, as
  `p4 sync @=CL` does, with a commit of its own
- You no longer type a base at all: `new` and `review` take it from the branch's upstream (git) or the bookmark
  below (jj), and `update` already used the one the alias records

## 0.10.0

- New `review-tool` command: list the review tools, and show or set the default and the tool an alias records, such
  as after recreating an alias with `alias new`
- An alias records its review tool even when it's Swarm, so a review stays on its tool when the default changes.
  Older versions refuse to `update --shelve` such an alias
- `alias new` and `update` refuse a changelist that isn't your own pending one on this workspace, such as Swarm's
  copy of a review
- `new` and `update` stop before shelving when p4 doesn't open a file, and say why, where they shelved without it. A
  file `.p4ignore` matches stops them too: leave it out of the commits, or change `.p4ignore`
- `update` and `review` keep every file in the shelf when a later commit renames, moves, deletes or restores a file
  an earlier one changed
- git-p4son now edits `config.toml` in place, leaving your hand edits and comments alone
- Alias names ignore case everywhere. `alias clean` renames aliases saved in another case, and deletes empty ones
- `update -b` is refused when the alias already records a base, unless that base no longer exists
- A base or sync branch written unusually, such as `main~1` or `MAIN`, is no longer recorded in a form that breaks
  later

## 0.9.3

- With jj on Windows, an edit that keeps a file's size, made within a second of git writing it, no longer makes
  commands refuse to run on every retry, or makes `sync` copy the edit into a new change and move away from yours
- 0.9.2 was never published to PyPI; its fix is part of this release

## 0.9.1

- `writable apply`, `enable` and `disable` say whether files were made writable or read-only
- `sync --force` is renamed to `sync --allow-backwards`. `-f` and `--force` still work for now, with a warning

## 0.9.0

- Renamed files open as `p4 move`, keeping their Perforce history; existing changelists switch on their next update
- `new`, `update` and `review` refuse to shelve files not at the latest revision, unless `--ignore-out-of-date`
- `alias rename [OLD] NEW` renames an alias, the current one by default
- `sync` lists the p4-opened files it ignores, not just how many
- `update -b` records a new base when the recorded one no longer resolves
- With jj, the current alias is found from changes stacked on top of the one it records
- With jj, `-b` takes a change without a bookmark, recorded by its change ID

## 0.8.0

- Review tools other than Swarm, configured under `[review-tool.<name>]` in `.git-p4son/config.toml` and chosen with
  `--review-tool` on `new` and `review`. Swarm is still the default
- `alias clean` no longer prompts: it deletes the aliases whose changelist was submitted or deleted and keeps the rest
- `alias clean` and `alias delete --all` exit with 1 if an alias couldn't be deleted
- Errors no longer come out ahead of earlier output when stdout and stderr go to the same pipe, as with `2>&1`
- On Windows, `[hooks.extension-associations]` is renamed `[core.script-runners]`; the old name still works. `.nu`
  hooks need `".nu" = "nu.exe"` added to run

## 0.7.0

- `sync` commits onto the sync branch, `[sync] branch` or `main`, instead of the current branch, then returns you
  with the `git rebase` to run
- `new` and `review` require `-b`, and the alias records the commits the changelist includes. `update` appends only
  new commits, keeping reworded entries, and after a sync that touched the changelist's files, `update --shelve`
  first adds an empty "Rebase onto CL N" commit
- `review` and `update --per-commit` check out each commit in turn instead of running `git rebase -i`, so commits are
  reviewed where they are; `review --no-edit-todo` is gone. `review` is now `new --review --per-commit`
- Add support for colocated jj workspaces (jj 0.41 or newer): `new`, `update`, `review` and `list-changes` work on
  the jj change, and `sync` rebases your changes onto the moved sync bookmark. `sync`, `new`, `update` and `review`
  refuse files changed since jj's snapshot. `init` offers to colocate jj and add a `jj p4son` alias, completed by the
  hook `git p4son completion <shell> --jj` prints, and `--backend` or `core.backend` choose git or jj
- `new` and `update` leave the working files as they are around Perforce reverts
- `sync` with split users no longer fails with p4's `Too many rows scanned` on a large range
- `list-changes --porcelain` prints only the list. The Claude Code skill uses it and covers jj; run `skill install`
  again to update it
- Changelist aliases move to `.git-p4son/aliases/<alias>.toml`; old ones keep working
- Every step of a command's output runs under a heading of its own

## 0.6.0

- `skill show` appends the workspace's own overrides from `.git-p4son/skill-override.md` after the shipped
  instructions, so workspace-specific guidance for agents survives reinstalling the skill
- A malformed value in `.git-p4son/config.toml` now stops the command with a message naming the setting.
  Before, a `sync.split-users` or `core.writable` of the wrong type was silently ignored, turning splitting or
  writable mode off
- `update --per-commit` only pauses between steps with `--shelve`, when Swarm has a shelf to process
- `review` and `update --per-commit` accept a multi-line `-m` message, and `review` refuses to start with
  uncommitted changes
- `new`, `update` and `review` make far fewer p4 calls: opening files for edit takes a fixed number of calls instead
  of about two per file, and `new --review` adds `#review` as it creates the changelist
- `sync`, `new` and `update` check which files git tracks with a single listing of the index instead of one git
  call per few hundred files. A large sync in writable mode no longer spends tens of seconds on it
- Output reads the same across commands: each step ends with what it did ("Opened 3 files", "Shelved CL 123")
  instead of "Done", every dry run ends with "Dry run, nothing changed", counts read "1 file" and "3 files", and
  errors say what to do next. Errors take one line: unknown users are named together ("No such Perforce users:
  nobody, typo"), and a failed `review` rebase or a file p4 could not replace no longer prints two error lines
- git-p4son asks p4 for English messages, so it works when `P4LANGUAGE` is set to another language
- `sync` finds the last sync commit even when a later commit, such as a revert, mentions one, and `sync last-synced`
  merges local changes back like any other sync
- `sync` no longer warns about the clobber workspace option. A leftover `.git-p4son/state.toml` can be deleted
- `new` and `update` open files with a double quote, backslash or tab in their name in p4, and `sync` no longer
  turns local changes to files with a quote or tab in their name into a whole-file conflict
- `new --review` adds `#review` unless the message has one on a line of its own; a mention of `#reviewer` no
  longer counts
- When the server has no user named by `P4USER`, `sync`, `init` and `sync-split-users` no longer take `*unknown*` for
  your Perforce user, and `sync` with `$(user)` in the split users stops and says so, showing p4's own message when
  p4 itself fails
- `init` run from outside the workspace root no longer offers a `../..` depot root, and `writable disable` keeps
  files opened in Perforce writable on case-insensitive volumes when p4 spells their path in another case

## 0.5.1

- Remove `sync-split`, deprecated in 0.5.0. `sync` splits out the configured split users; see `sync-split-users`
- Remove `update --no-desc`, deprecated in 0.5.0. Use `update --no-commit-list` instead
- `sync` only recognizes sync commits with the `git-p4son:` subject prefix. Subjects from older versions are no
  longer read as the last sync

## 0.5.0

- Add split users: Perforce users whose submitted changelists `sync` always gives a commit each, holding nothing
  but that change. List them in `[sync] split-users` in `.git-p4son/config.toml`, where `$(user)` stands for the
  current Perforce user. Edit the list with the new `sync-split-users` command (`list`, `add`, `delete`), or answer
  yes when `init` asks whether to sync your own changelists individually
- `sync -u NAME` splits out more users for one sync, and `sync --no-split` ignores the configured ones
- `sync-split` has been folded into `sync`. It no longer syncs, and instead prints the `sync` and
  `sync-split-users` commands that do the same
- `new -F FILE` and `review -F FILE` read the changelist description from a file instead of `-m`, so it can span
  multiple lines. `review` passes the file on to `new` in its rebase todo, so keep the file in place until the rebase
  has finished
- `review --no-edit-todo` accepts the generated rebase todo without opening an editor, so scripts and AI agents
  can run a review without one configured
- `update -m MESSAGE` and `update -F FILE` replace the changelist description message above the commit list,
  which is kept and updated as usual. The Swarm `#review` keyword is kept too, also when there is no commit list
- `update --no-desc` is renamed to `update --no-commit-list`, which leaves the enumerated commit list as it is.
  Combined with `-m` or `-F` it replaces only the message. `--no-desc` still works for now, with a warning
- `new --no-commit-list` leaves the enumerated commit list out of the changelist description, so it holds only the
  message. `review --no-commit-list` passes it on to `new` and each `update` in its rebase todo
- `alias delete --all` deletes all aliases without prompting
- Add `alias show`, which prints only the changelist number saved under an alias (the current branch's by default),
  for use in scripts
- Add a Claude Code skill that teaches AI agents how to use git-p4son. Install it with `git p4son skill install`, or
  let `init` offer it. The installed skill only tells Claude to run `git p4son skill show`, which prints the
  instructions from the installed git-p4son, so it stays current across upgrades
- `update --per-commit` updates the changelist once per commit since the base branch, through an interactive rebase
  without an editor, so `update -b HEAD~2 --per-commit --shelve` gives each of the last two commits its own shelf
  and Swarm patch

## 0.4.2

- Add blocking processes: list process names under `[sync] blocking-processes` in `.git-p4son/config.toml` and
  `sync` (and `sync-split`) refuses to start while any of them is running. `--ignore-blocking-processes` skips the
  check for one sync
- Remove the `block-while-running` example hook, which blocking processes replaces. To migrate, move the names from
  `[hooks.block-while-running] processes` to `[sync] blocking-processes`, delete the hook from
  `.git-p4son/hooks/pre-sync/`. If you use use `GIT_P4SON_SKIP_PROCESS_CHECK=1` today you will
  need to pass `--ignore-blocking-processes` to each `sync` command (or remove the `blocking-processes` config entry).

## 0.4.1

- `sync` aborts as soon as p4 fails to replace a synced file, which happens on Windows when another process has it
  open. Previously the failure was logged as an unparsable line and the sync carried on. The workspace is left
  partially synced
- `.git-p4son/` now ignores everything in it through its own `.gitignore`, created whenever git-p4son writes to the
  folder. Previously only `state.toml` was ignored, so aliases, review files and `config.toml` showed up in git
  unless the workspace `.gitignore` listed the folder
- Add `sync --dry-run` (`-n`), which prints the changelists a sync would visit without syncing anything,
  checking the workspaces, running hooks or prompting

## 0.4.0

- Commands that pass many files to git, such as the tracked-file and local-change checks in `sync`, now print
  the file list as a count (`-- <2381 paths>`) instead of every path, and a list split into several batches to fit
  the command-line limit is logged as a single line (`-- <12500 paths in 71 batches>`). `-v` still prints it all
- Add writable mode, which keeps git-tracked files writable so they can be edited without a manual `p4 edit`.
  Git-ignored files stay read-only. Turn it on with `git p4son writable enable` or when asked by `init`. With the
  mode on, `sync` makes the tracked files it synced writable again, and `git p4son writable apply` makes every
  tracked file match the current mode
- `new` and `update` now revert files that are no longer part of the git change, such as an edit undone by a later
  commit, a file added and then deleted, or a file deleted and then restored. Only files tracked by git, and files
  opened for add that are missing from disk, are touched; p4-only files opened by hand are left alone
- Shelving (`--shelve`, `--review`) now replaces the whole shelf in one step and leaves unchanged files out of it,
  so no-op edits no longer show up in Swarm reviews
- `new` and `update` now refuse to run when the git workspace has uncommitted or untracked files, like `sync`.
  Pass `--no-edit` to skip the check

## 0.3.4

- `sync` no longer warns that a git-ignored writable file "will not be synced" when the file's Perforce type
  carries the `+w` (always writable) modifier. Such files are meant to be writable in the workspace and p4
  overwrites them on sync regardless of the clobber option, so they are reported as synced normally
- `sync` now respects the `allwrite` workspace option: files it finds unchanged keep their write bit instead of
  being made read-only for the sync. Only files with local changes are made read-only, since those are the ones
  Perforce refuses to overwrite.
- On `allwrite` workspaces, `sync` no longer warns that every git-ignored file in the sync "will not be synced".
  Perforce only skips the ones modified locally, so the post-sync report lists exactly the files it skipped.

## 0.3.3

- `sync-split` now checks that the git and Perforce workspaces are clean and runs the `pre-sync` hooks
  before it queries Perforce for the changelists to sync, instead of afterwards.
- Document how to create symlink in Powershell for example hooks

## 0.3.2

- Add an examples/hooks directory with a process-blocking pre-sync hook
- Add `sync-split` command that splits selected users' changelists into their own commits

## 0.3.1

- Add support for $(workspace) placeholder in the depot root that resolves to current workspace for folder
- Add pre-sync hooks that can abort a sync
- Sync multiple changelists in sequence, one commit each
- Add explicit "head" keyword to sync for the latest changelist
- The depot root in `config.toml` may use a `$(workspace)` placeholder (e.g. `root = "//$(workspace)/Engine"`),
  substituted with the live workspace name on each run so renaming the Perforce workspace no longer breaks the
  config. `init` now writes this form by default; existing concrete roots keep working
- Add support for `pre-sync` hooks in `.git-p4son/hooks/pre-sync/`, run before any changelist is
  synced; a non-zero exit code aborts the sync. When a sequence of changelists is synced, the hooks
  run once, before the first sync
- `sync` accepts an explicit `head` keyword (`git p4son sync head`), equivalent to omitting the
  changelist argument
- `sync` accepts multiple strictly increasing changelist numbers (`git p4son sync 123 156 178`), syncing
  each in sequence with its own commit; a trailing `head` (`git p4son sync 123 156 head`) closes out the
  sequence at the latest changelist

## 0.3.0

- `new`/`update`/`review` no longer abort when p4 refuses to open a file, e.g. git-tracked files matching
  `.p4ignore` ("ignored file can't be added"); the file is skipped with a warning showing p4's reason
- Remove the clobber workspace requirement from `init`
- Sync command now handles writable files automatically without `--force`:
  - Unchanged files (read-only flag removed by git) are detected via git blob comparison and synced normally
  - Changed files (local edits not submitted to Perforce) are three-way merged after syncing
  - Files added both locally and in Perforce are merged against an empty baseline, surfacing both versions
  - Binary files with local changes have their local version restored to disk
  - Git-ignored files are skipped with a warning
  - Add/delete asymmetry between git and Perforce is detected and reported
- The `--force` flag on `sync` now only controls syncing to older changelists
- `sync` warns interactively when the workspace still has the clobber option enabled (no longer needed),
  offering to continue or abort. Continuing dismisses the warning permanently, stored per-user in a
  gitignored `.git-p4son/state.toml`; the prompt is skipped in non-interactive runs

## 0.2.11

- `alias clean` now lists all aliases first and asks whether to delete all of them, review each one
  interactively (the previous flow), or quit
- Fix commands occasionally losing the tail of subprocess output, e.g. sync missing writable-file errors
  from `p4 sync` or opened files from `p4 fstat`
- Fix shell completion offering command echo and spinner control characters as completion candidates
- Fix `new --dry-run` crashing when opening files for edit or combined with `--review`/`--shelve`; dry run
  no longer queries the server for the review keyword and now reports alias problems
- Decode subprocess output as UTF-8 on all platforms; Windows previously used the ANSI code page, garbling
  non-ASCII filenames and commit subjects
- Fix `new`/`update` mangling non-ASCII filenames into quoted escape sequences before passing them to p4
- Alias names are now validated on lookup and delete, not only on save; `alias delete ../../somefile` could
  previously delete a file outside the alias store
- Fix workspace detection walking past git worktree and submodule roots, where `.git` is a file rather than
  a directory
- Re-running `init` no longer deletes unrelated sections (e.g. `[hooks]`) from config.toml, and config
  values containing quotes or backslashes are now written as valid TOML
- `update` no longer duplicates the enumerated commit list: commits in the base branch range replace their
  existing entries (matched by subject), entries outside the range are kept, and the list is renumbered
- `new`/`update` now warn when p4 declines to open a file (e.g. "can't add existing file" or "file(s) not
  in client view") instead of silently leaving it out of the changelist
- `review` no longer fails the rebase when the branch contains merge commits (they are skipped; the merged
  commits themselves are still included), and a multiline `-m` message is rejected up front instead of
  producing a broken rebase todo
- Re-shelving now clears the previous shelf first, so files no longer open (e.g. added in one commit and
  deleted in a later one) do not linger in the review as stale shelved entries
- `new`/`update` no longer abort on typechanges (treated as edits) or copies (treated as adds of the
  destination) in the git diff
- Fix branch detection during an interactive rebase when the command is run from a subdirectory of the
  workspace
- A failing post-sync hook no longer prevents the remaining hooks from running; hook stderr is now printed,
  and the default Windows association for `.nu` hooks points at `nu.exe` (Nushell's actual binary)
- Re-running `init` now recovers a repo whose initial commit failed (e.g. missing `user.email`) instead of
  treating it as already initialized; Ctrl-D at the depot root prompt aborts cleanly
- Redirected output (e.g. `git p4son sync > log.txt`) no longer contains spinner frames, carriage returns,
  and ANSI escape sequences; the spinner only runs on an interactive terminal
- An invalid `--sleep` value is now rejected by argument parsing instead of erroring after the command
  already did its work
- Alias validation now rejects all-digit names (they always parse as changelist numbers, so such an alias
  could never be referenced) and Windows reserved device names (`CON`, `NUL`, `COM1`, ...)
- A `log.decorate` git config no longer leaks branch decorations into changelist descriptions and review
  rebase todos
- `update` no longer mistakes a numbered list inside the user's own message for the commit list; the list
  is anchored on the "Changes included:" heading
- The spinner no longer garbles the error message when an executable (e.g. `p4`) is not on PATH

## 0.2.10

- Add support for git style post-sync hooks
Could be used with [git-p4son-chmod](https://github.com/fu5ha/git-p4son-chmod) to remove read-only flag set by p4
of git managed files.
- Allow p4 opened files if they're not tracked by git repository during sync

## 0.2.9

- Set PWD env var for subprocesses to match the requested cwd
- Validate alias names to ensure they are usable as filenames
- Remove p4 sync -n dry run to speed up sync

## 0.2.8

- Fix bug when a commit first added a file and then edited it in a later commit when creating a review

## 0.2.7

- Fix files not reopened when p4 action mismatches git status
For instance, if a file was opened for edit in perforce and a commit deletes the file.

## 0.2.6

- Rename `alias set` command to `alias new`
- Clean up output of alias commands

## 0.2.5

- Use -ztag style perforce commands
- Polish output of commands
- Add --no-desc option to `update` command to skip updating changelist description
- Add a expanded section to `README.md` explaining why clobber is needed

## 0.2.4

- Scope p4 opened check to depot root in sync command
- Improve docs on depot root

## 0.2.3

- Enable syncing just a sub-directory of your perforce workspace
- Bump minimum Python to 3.11 to gain access to tomllib

## 0.2.2

- Improve output for editor validation on init
- Add git editor setup step to README

## 0.2.1

- Verify that git editor is set in init subcommand
- Validate that editor can be resolved before running sequence editor in review subcommand
- Improve setup section suggesting that the first sync needs to committed manually
- Add bash shell completion

## 0.2.0

- Link to shell completions from install section
- Update readme with section on big workspaces
- Remove 'latest' from sync suggestion
- Fix some format log strings
- Include workspace name in init clobber error message

## 0.1.9

- Add CHANGELOG with release notes since 0.1.0

## 0.1.8

- Make -m/--message optional for new and review commands
- Improve output of all commands
- Ensure that alias do not exist even in dry-run mode for review command
- Show label of changelist in heading when syncing

## 0.1.7

- Use magenta color for headings
- Improve output of p4_sync command
- Add success, warning and consolidate output with pre-existing error
- Log opened files before error message on clean check

## 0.1.5

- Use orange for untracked file prefix
- Show dirty file list when workspace is not clean
- Fix files not ending up in the correct changelist
- Add upgrade instructions to README
- Resolve branch name during interactive rebase detached HEAD

## 0.1.4

- Update README and help text for new defaults
- Default alias option to current branch, add --no-alias flag
- Make sync changelist arg optional, remove `latest` keyword
- Update Setup section to foreground the init subcommand

## 0.1.3

- Add init command to set up git repo inside a Perforce workspace
- Fail with clear error when using last-synced without prior sync
- Rewrite first-time setup instructions in README
- Document all commands, flags, and branch keyword in README

## 0.1.1

- Update README with pip install and completion subcommand instructions

## 0.1.0

- Initial release
