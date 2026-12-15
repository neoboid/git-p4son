# Working with git-p4son

This git repository is also a Perforce workspace. git-p4son keeps the `main` branch in sync with the Perforce depot.
Work happens on git feature branches, which git-p4son turns into Perforce changelists (CLs) and Swarm reviews.

Run commands from anywhere inside the workspace as `git p4son <command>`. Use `-h` for help: git swallows `--help`.

## Ground rules

- **The git repository is local only.** It has no remotes: Perforce is where changes are shared. Don't push, pull,
  fetch or open pull requests. Changes reach others as CLs and Swarm reviews, and other people's changes arrive
  through `git p4son sync`.
- **`main` mirrors Perforce.** `git p4son sync` adds a commit to it for each changelist it syncs. Do your work on
  a branch off `main`. The user may keep small local changes committed on `main`, such as local configuration. When
  a sync touches those files, it merges the local changes on top of the new Perforce content and leaves the result
  as unstaged changes, with conflict markers if they clash. Leave reviewing, resolving and re-committing them to the
  user.
- **Only touch Perforce when asked.** Run `sync`, `cherry-pick`, `new`, `update` and `review` only when the user asks
  for exactly that. Otherwise draft the commits and the CL description, and let the user drive Perforce. Reviews and
  shelves (`review`, `new --review`, `update --review`, `--shelve`, and `update` of a CL that has a shelf) are seen
  by reviewers in Swarm, or the workspace's review tool.
  Read-only commands are always fine: `alias list`, `alias show`, `list-changes`, `review-tool list` and `review-tool
  show`, `review-tool`, `writable` and `sync-split-users` without an action, and any command with `--dry-run`.
- **Let git-p4son talk to Perforce.** Don't run `p4 sync`, `p4 edit`, `p4 add`, `p4 delete`, `p4 revert`, `p4 shelve`
  or `p4 change` on files git-p4son manages, except to recover as described under "When something refuses".
  Read-only commands such as `p4 describe`, `p4 opened` and `p4 changes` are fine.
- **Writable mode.** When it is on (`git p4son writable` shows it), git-tracked files stay writable, so you edit and
  commit them without `p4 edit`. git-p4son opens the changed files in the CL when it creates or updates one.
- **Git-ignored files belong to Perforce.** Files ignored by git, typically binary assets, are never opened in a CL
  by git-p4son. The user checks them out, locks and submits them in P4V as usual, and opens them in a review CL by
  hand when needed (see "Binary assets in a review").
- **Never submit.** git-p4son has no submit command on purpose: submitting is left to the user, usually in P4V.
- **Keep the workspace clean.** `sync`, `cherry-pick`, `new`, `update` and `review` refuse to run with uncommitted
  changes, untracked files included (`update` doesn't check with `--no-edit`). They check even on a dry run, and
  `sync` and `cherry-pick` dry runs also check for blocking processes and git-tracked files opened in Perforce, so a
  clean `sync --dry-run` means the sync will start. Commit or stash first, and keep scratch files, like a description
  file, outside the workspace.
- **Preview first.** `sync`, `cherry-pick`, `new`, `update`, `review` and `alias clean` take `-n/--dry-run`, which
  prints what would happen without touching Perforce, git or jj. With jj, a dry run of `new`, `update`, `review`,
  `sync` or `cherry-pick` refuses files jj hasn't snapshotted yet, and git changes jj hasn't imported, such as after
  `git commit`: run `jj status` first, then track or ignore any file it leaves out.
- **Avoid `init`.** Setup is the user's job. When the user asks you to run it anyway, pass their choices as options
  (they are in `git p4son init -h`); the rest take their defaults. Never `--interactive`. Never use
  `alias delete --all`, which deletes every alias without asking, unless the user asks for it.

## jj workspaces

Before running commands in a workspace, check for a `.jj` folder at its root, next to `.git`, in each workspace you
work in. Without `.jj`, follow the skill as written.

With `.jj`, git-p4son works on the jj change, unless `.git-p4son/config.toml` sets `backend = "git"` under `[core]`;
check it first. On the git backend, use git as in any other workspace. On the jj backend, read the rest of the skill
with these translations:

- **Run commands as `jj p4son ...`** when jj has the alias, which `init` offers to add: check once with
  `jj config get aliases.p4son`. It runs the same `git-p4son`, but keeps the commands you show the user in jj's
  terms. Without the alias, run `git p4son ...`. Read `git p4son` in the rest of the skill and in git-p4son's
  messages as either.
- **A branch is a bookmark, and a commit is a change.** Where the skill says to commit, describe the change with
  `jj describe` and start the next one with `jj new`. A git commit leaves the jj change behind, so don't run one.
- **The change git-p4son works on** is the working change `@`, or its parent when `@` is empty, undescribed and new.
  jj snapshots files by itself, so there is nothing to stage or stash. Files jj leaves untracked, usually ones over
  its `snapshot.max-new-file-size`, make commands refuse: tell the user, who either ignores them in `.gitignore` or
  has jj track them. Don't use `git stash`, which moves files behind jj's back.
- **Aliases follow the change.** `new` names the alias after the change's one bookmark, or the first 8 letters of
  its change ID, and records the change, so `update` finds it after rewording or moving bookmarks, and from changes
  stacked on top of it, up to the first bookmark below them. jj doesn't move bookmarks on `jj new`: after adding
  changes above a bookmarked change with a CL, suggest moving the bookmark to the tip (`jj bookmark move <name>
  --to @-`) so `update` finds the alias.
- **`-b` takes a jj revision**, such as `main` or a change ID, and defaults to the change's parent, or for `new` and
  `review` to the nearest bookmark below the change. A change without a bookmark, such as a local-only change kept under
  the stack, is recorded by its change ID. If `update` says the recorded base no longer resolves, `update -b <base>`
  records a new one.
- **Branching off `main`** is `jj new main -m "..."` and `jj bookmark create <name>`. **Switching to a change**, as
  `git checkout feature-a` does in the stacks walkthrough, is `jj edit <bookmark>` to amend that change, or
  `jj new <bookmark>` to add a change on top.
- **`sync`** works from any change: it rebases the branch you started from onto the sync bookmark, as
  `jj rebase -b <change> -d main` does, and returns you, so don't rebase that branch after it. A stack moves as one,
  whichever of its changes you sync from. Bookmarks on other branches off `main` stay where they were; bring each up
  to date with `jj rebase -b <bookmark> -d main`. Resolve any conflicts the sync lists with jj.
- **Stacks:** jj rebases the changes above one you edit, so `--update-refs` is not needed. Once A is submitted,
  before syncing, abandoning its changes moves B and the rest of the stack onto A's parent, so there is nothing to
  replay with `--onto`: sync from B, which rebases the stack onto the new `main`.
- **After a submit,** abandon the submitted changes before you sync: `jj abandon main..<bookmark>` drops the
  branch's changes and its bookmark, then `git p4son alias delete` as usual. Ask first, as with git. Synced first,
  the submitted changes are rebased onto their own sync commit and come back empty, or conflicted where a later
  changelist edited the same lines; abandoning them then clears both.
- **Don't add `--backend` yourself.** It switches between the git and jj workflows; ask the user if a command seems
  to need it.

## Where things stand

- `git log --oneline main` shows the sync history. A sync commit has a subject like
  `git-p4son: p4 sync //workspace/...@12345`, where 12345 is the synced CL. A cherry-pick commit,
  `git-p4son: p4 sync //workspace/...@=12346`, holds only CL 12346's files, from `git p4son cherry-pick 12346`.
- `git p4son alias list` lists the aliases: names for the CLs that `new` and `review` created.
- `git p4son alias show [alias]` prints only the CL number of an alias. It defaults to the current branch.
- `p4 describe -s <CL>` and `p4 opened -c <CL>` show a CL's description and files.

## Aliases and the branch name

`new` and `review` save the CL they create under an alias, by default the current branch name with `/` replaced by
`-` (`feature/login` becomes `feature-login`). `update` and `alias show` default to the same alias, so on the branch
that created a CL you rarely need to name it. On a detached HEAD, pass the alias or CL number explicitly. Since the
branch name becomes the alias, name the branch after the bug or feature, and keep it unique. After renaming a branch
(`git branch -m`), `git p4son alias rename <old alias> branch` renames its alias to match; with jj,
`git p4son alias rename <new name>` renames the alias of the current change.

## Branches and commits

Use one branch per bug or feature, off `main`. Commits are what reviewers read: their subjects are copied into the
CL's commit list, and with `review` each commit becomes its own patch in Swarm. So shape them for reviewers:

- Put small, behaviour-preserving refactors first and the actual fix on top, as small as possible. An unrelated fix
  found on the way gets a commit of its own.
- Write the subject as one short sentence saying what the commit does.
- Move or rename files with `git mv`, or any rename git detects, ideally in a commit of their own with few edits:
  git-p4son opens a rename as `p4 move`, so Perforce keeps the file's history and reviewers see only what changed.
- Rewriting history (amend, squash, reorder) is fine until the review is posted. After that, leave the reviewed
  commits as they are: reviewers' comments belong to the posted patches, and `update` matches commit list entries by
  subject. Put every fix in a new commit on top. Rebasing the branch onto a newer `main` is still fine.

### Stacked branches

A big feature can be split into parts that are easier for reviewers to digest, even when the parts change the same
files. Suggest stacking them: part A on a branch off `main`, B on a branch off A, C off B. A goes up for review, and
while it waits, work continues on B locally.

```sh
git checkout -b feature-a main      # commit part A
git p4son review -F /tmp/a.txt -b main
git checkout -b feature-b           # on top of feature-a, commit part B while A is in review
```

- Only the bottom branch is up for review. A review always diffs against what is submitted in Perforce, so posting
  B before A is submitted would show A's changes in B's review too.
- When A gets review feedback, commit the fixes on A and update its CL, then rebase the rest of the stack onto it.
  `--update-refs` (git 2.38 or later) moves every branch in the stack in one go:
  ```sh
  git checkout feature-a              # commit the fixes
  git p4son update
  git checkout feature-c && git rebase --update-refs feature-a
  ```
- After a sync, rebase the whole stack onto `main` the same way, from the top:
  `git checkout feature-c && git rebase --update-refs main`.
- Once A is submitted and synced, its commits are on `main` as a sync commit with a different history, so replay only
  the branches above it onto `main`. Then clean up A as after any submit, and B is next up for review:
  ```sh
  git checkout feature-c && git rebase --update-refs --onto main feature-a
  git branch -D feature-a && git p4son alias delete feature-a
  git checkout feature-b && git p4son review -F /tmp/b.txt -b main
  ```

## Syncing

```sh
git p4son sync              # sync main to the latest CL (or [sync] default-target), from any branch
git rebase main             # then bring the current branch up to date
```

`sync` commits onto the sync branch, `[sync] branch` in `.git-p4son/config.toml` (usually `main`), and returns to
the branch it started from, unless it merged local changes back: then it stays on the sync branch with them.

- `sync 12345` syncs to a specific CL. Syncing backwards needs `--allow-backwards`; only do that when the user asks.
- A workspace may name sync targets in `.git-p4son/config.toml` (`[sync.targets]`), such as `latest-safe`:
  `sync latest-safe` runs its command, which prints a CL, such as the newest one CI has marked good, and syncs to it.
  With `[sync] default-target` set, a plain `sync` goes to that target rather than the latest CL; `sync head` goes
  to the latest CL. When the user asks to sync to a good or safe CL, use the target they mean. If its command fails,
  report its output: don't fall back to `head` or a number of your own.
- Changelists submitted by the split users each get a sync commit of their own, so they stand apart on `main`
  (`git p4son sync-split-users` lists them). When the user asks to split out someone else's changelists too, pass
  `-u <p4 user>` for that sync, and preview the resulting sync sequence with `--dry-run`. Add them for good with
  `sync-split-users add` only when the user asks for that.
- If the workspace was synced by another tool, run `git p4son sync <that CL>` so git records the same state before
  you branch.
- Every sync first re-syncs to the last synced CL, so Perforce's have revisions match the files git has on disk
  before it syncs forward. When the two disagree, for example after `p4 revert -k` left older content on disk than
  the revision Perforce says you have, a plain `sync` fixes it: don't force-sync or flush files by hand.
  `sync last-synced` runs only that first step.
- A sync can take a long time on a big workspace. Allow for it rather than giving up early.
- If the user has listed blocking processes in `.git-p4son/config.toml` (`[sync] blocking-processes`), `sync`
  refuses to start while one of them, such as the Unreal editor, is running. Ask the user to close it. The error
  mentions `--ignore-blocking-processes`; don't pass it unless the user tells you to.
- Read the summary at the end. Local changes committed on `main` come back as unstaged changes, possibly with
  conflict markers (see the ground rules). Report them to the user rather than resolving them yourself.

### An interrupted sync

A sync stopped partway, by a Ctrl-C, a file p4 couldn't replace, a crash or a kill, leaves the files partly synced
and its progress in `.git-p4son/sync-progress.toml`, and stays on the sync branch.

- A plain `git p4son sync` finishes it ("Resuming the interrupted sync: ..."), and is the only way to: never sync,
  revert or reset files by hand to finish it. Run it only when the user asks, as for any sync. Pass no changelist,
  `--branch`, `-u`, `--no-split` or `--allow-backwards`: the resume refuses them, as it runs the sync as planned.
  `--dry-run` shows what it would do.
- `new`, `update`, `review` and `cherry-pick` refuse while a sync is interrupted ("The files on disk are partly
  synced, ..."). Tell the user, and offer to finish the sync.
- Changes and commits made since the interruption are kept: the resume saves them aside, puts the files back, and
  merges the changes back at the end. Commits on the sync branch come back as uncommitted changes, each named with
  `git commit -c <sha>` (`jj show <commit>` with jj); report those to the user rather than committing them yourself.
- `git p4son sync --abort` gives the sync up instead: the commits made stay, and the files go back to the last
  committed changelist. Use it only when the user asks, such as after a changelist was obliterated or the sync was to
  the wrong changelist. When the sync progress is stale, as a later sync is already on the branch, the refusal says
  to run it, and it only removes the progress.
- When the resume refuses because the sync branch isn't where the sync left it, its message names the way back, such as
  `git switch main`; ask the user before running it. With jj, after a `jj edit` elsewhere, the user's own changes
  included, `jj edit` back to the working change on the sync bookmark first: a resume refuses to run from the changes
  the sync started from.
- If the resume refuses as having run with the other backend ("... ran with the jj backend. Run "git p4son --backend
  jj sync" ..."), ask the user before adding `--backend`, as "jj workspaces" says.

## Creating a review

The usual way to put a branch up for review is `review`. It checks out the branch's commits one at a time, oldest
first, creates or updates the CL on each and shelves it, then returns to the branch. Each shelf becomes a patch in
the Swarm review, so every git commit shows up as its own patch and reviewers can step through the commits in order.
`review` is short for `new --review`, which shelves once per commit unless `--no-per-commit` says to shelve once
for the whole change. The alias records which, and later updates follow it.

1. Write the CL description to a file outside the workspace: the title on the first line, then a short description
   of the change. Everything above `Changes included:` is yours, and `update` keeps it; git-p4son writes the commit
   list below it. `git p4son list-changes -b main --porcelain` prints only that list, numbered as the CL will hold
   it, which helps when summarising the branch.
2. Preview the full description and the files the CL would get, then the steps, one per commit:
   ```sh
   git p4son new -F /tmp/my-feature.txt -b main --dry-run
   git p4son review -F /tmp/my-feature.txt -b main --dry-run
   ```
   The `new` preview lacks the `#review` line the real review ends the description with, and fails if the branch's
   alias already exists.
3. Run it:
   ```sh
   git p4son review -F /tmp/my-feature.txt -b main
   ```
4. Report the CL to the user: `git p4son alias show`. Within seconds Swarm replaces `#review` in the description
   with `#review-<id>`, so `p4 describe -s <CL>` shows the review id too.

Notes:

- `-b` is the base the change starts from: `main`, or the branch below in a stack. It can be left out: it then
  defaults to the nearest branch below the git branch, or with jj the nearest bookmark below the change. The
  `Resolving base` step names the base it took, so check that line, and pass `-b` when it is not the one you mean.
  The alias records it, with the commits the CL includes, so later updates know which commits are new.
- By default the description ends with a numbered list of the commit subjects under `Changes included:`.
  `--no-commit-list` leaves it out, so the description holds exactly the text from the file, plus `#review`. Use it
  for a single-commit change, where a one-entry list would just repeat the title.
- If a step fails, `review` returns to the branch and names the step and commit that failed. Tell the user what
  failed. Once the CL exists, the error gives the `git p4son update ... --shelve --per-commit` command that finishes
  the review after the fix; when the first step (`new`) failed, there is no CL yet, so run `review` again.

To create a CL without the per-commit steps, use `new` without shelving, or with `--no-per-commit`:

```sh
git p4son new -F /tmp/my-feature.txt -b main            # CL with all files changed since main, not shelved
git p4son new -F /tmp/my-feature.txt -b main --review --no-per-commit   # one shelf, and a Swarm review
```

To put a CL made without `--review` up for review later, run `git p4son update --review` on it: it adds the
`#review` keyword for Swarm, or records another review tool in the alias, and shelves the CL, once per commit unless
it was made with `--no-per-commit`.

## Updating a CL after feedback

Commit the fixes as new commits on top of the branch, without rewriting the reviewed ones, then update the CL. A CL
that has a shelf, as a review does, is shelved again by default, once per new commit, so each one becomes its own
patch, as `review` does, unless the CL was made with `--no-per-commit`:

```sh
git p4son update --dry-run   # check the steps
git p4son update
```

The alias of a CL that `new` or `review` made records which commits the CL includes, so `update` works out the
new ones by itself; don't pass `-b`. Each step opens the changed files in the CL, reverts files that are no longer
part of the change, and appends the commit to the commit list; the shelve replaces the shelf, which adds a new
patch to the Swarm review. `--no-shelve` updates the CL without touching the review, such as to build and test
first. The entries the commit list already has are left as they are, so the user may reword them in
the CL. If a step fails, `update` returns to the branch and names the step that failed: tell the user what failed;
after fixing it, run the same command again, which skips the commits that worked.

- **"... is gone from the branch"** is a warning: a commit the CL includes was dropped or squashed, and its patch
  stays in the review. The update goes on. Tell the user, and next time undo a shelved commit by reverting it in a
  new commit.
- **"... sits below commits CL N already includes"** means a new commit was moved under reviewed ones. Ask the user
  before moving it after them with a rebase.
- **After amending or squashing into an included commit**, such as `jj squash` into a reviewed change, `update` sees
  nothing new there, but it opens every file since the base, so the amend's files are opened.
- **After a sync**, `update --shelve` may insert an empty commit, "Rebase onto CL N", after the included commits, so
  the sync's changes get a patch of their own. That's expected: leave it on the branch.
- **A CL whose alias records nothing**, made by `alias new` or an older git-p4son, needs the range: count the new
  commits by comparing the commit list in `p4 describe -s <CL>` with `git log --oneline main..`, then run
  `git p4son update -b HEAD~2 --shelve`, replacing 2 with the number: without a record, `update` shelves only
  with `--shelve`.

To reword the description, `-F FILE` or `-m MESSAGE` replaces everything above the commit list. Add `--no-edit` to
change only the description and leave the files alone. `--no-commit-list` leaves the commit list as it is.

## Binary assets in a review

Git-ignored files never travel with a commit, but the user can open them in the CL by hand, for example a string
table that goes with a code change. Two things decide which patch they land in:

- **A placeholder commit gives the asset its own entry.** An empty commit whose subject describes the asset change,
  `git commit --allow-empty -m "Add the Other string to the quests string table"`, puts a line in the commit list.
  `review` and `update` handle it like any other commit. Its step adds no patch until the asset is in
  the CL: shelving files that have not changed is a no-op in Swarm.
- **Every shelve takes everything open in the CL.** git-p4son replays git-tracked files commit by commit, but an
  asset already open in the CL goes up with the first shelve of a run, whichever commit it belongs to.

So keep the asset out of the review CL while the commits before it are shelved, for example in the default
changelist. Put the placeholder commit last, run `review` or `update` as usual, then move the
asset into the CL and shelve once more. The asset then arrives as its own patch, right after the code:

```sh
p4 reopen -c $(git p4son alias show) <asset>
git p4son update --shelve
```

Moving the asset is a P4V step for the user if they prefer; it is not a file git-p4son manages.

## After the CL is submitted

Once the user says the CL is submitted:

```sh
git checkout main
git p4son sync
git branch -D my-feature            # -D: the submitted change has a different history than the branch
git p4son alias delete my-feature
```

Ask before deleting a branch or alias if you are not sure the CL was submitted. `git p4son alias clean` deletes
only the aliases whose CL is no longer pending, submitted or deleted, so it is safe to run for leftover aliases.
Run it with `--porcelain`, which prints `<action> <alias> <CL>` per alias (`kept`, `deleted` or `failed`, and with
`--dry-run` `would-keep` or `would-delete`), and with `--dry-run` first to see what would go.

## Reading the output

Each step prints a `# Title` heading, the git and p4 commands it runs, and a status line, `[ok]`, `[warn]` or
`[failed]`. The run ends with a report: on success, `# git p4son <command> done`, with the lists worth a second look,
such as conflicted files, the result, and every `[warn]` with its step; report the warnings to the user. On failure the
report goes to stderr: `Job stack:` lists the steps it failed in, then comes the error, and `Next:` says what to do,
such as the command that resumes. Follow `Next:` rather than guessing a fix, and ask the user before anything that
touches Perforce.

`--output json` (before the command) prints a JSON object per event instead, for when you parse the output: each
step's `job_start` and `job_end`, its status and message, and the failure in the last `job_end`. A command's result
is a `result` event, its `lines` as `--porcelain` prints them, and a review tool's own output comes as `output`
events. Prefer `--porcelain` alone where a command has it.

## When something refuses

- **The workspace is not clean.** Commit or stash first; untracked files count. Park something unrelated, like a
  scratch file, with `git stash push -u -- <path>`, and restore it with `git stash pop` once git-p4son is done.
- **The branch is not based on the latest sync** ("... is not based on the latest main, which is what Perforce
  last synced the workspace to."). `new`, `update` and `review` open files only from a change that contains the
  sync branch's latest commit, as the files of an older fork would undo what the sync brought in. Rebase the branch
  onto `main`, or the whole stack from the top, and run the command again. No option skips it; `update --no-edit`,
  which opens no files, runs without it.
- **There is no sync branch** ("There is no sync branch main, ..."). The same commands need the branch that
  `[sync] branch` names, which sync commits onto. Ask the user which branch that is, such as after renaming it, and
  set `[sync] branch` in `.git-p4son/config.toml` to it.
- **The branch has a merge commit** ("... has a merge commit, abc1234, above main."). The same commands refuse a
  merge anywhere above the sync branch, of `main` or of another branch, as a changelist is made from a straight line
  of commits. Rebase the branch onto `main` instead of merging, which replays its commits in a line, and run the
  command again. With jj a rebase keeps the merge: move the side that isn't in `main`'s history onto the other
  parent (`jj rebase -s <the change's side> -d <other parent>`), never `main`'s own side, then
  `jj simplify-parents -r <merge>`. Never merge `main` into a feature branch here; rebase after every sync.
- **The base is below the latest sync** ("The base ... does not contain the latest main, ..."). The commits since
  it would take in sync commits. For `new` and `review`, pass `-b main`, or the branch below in a stack. `update`
  takes the base from the alias and refuses a `-b` while the recorded base exists: there the name is the branch
  below that the alias records, and the stack was rebased from its top without `--update-refs`, so that branch
  stayed behind. Point it at its rebased commit in the stack (`git branch -f <branch> <commit>`). A plain
  `git rebase main <branch>` makes a second copy of its commits, which `update` then refuses.
- **The base is not below the change** ("The base ... is not below ..."). The change isn't built on that base: it
  is a branch beside the change, or the branch below was amended or rebased and the change wasn't. For a branch
  beside, pass the base the change starts from. For an amended branch below, which `update` meets as the alias
  records it, rebase only the change's own commits onto it: `git rebase --onto <below> <old base> <change>`, with
  `<old base>` the commit the change was built on. A plain `git rebase <below>` replays the old commits too, and
  stops on conflicts with their amended copies.
- **`-b` is required** ("-b is required, as ..."). The history gave no one base, for the reason the message names.
  Pass `-b` with the branch the change starts from.
- **`sync` refuses because of p4-opened files** ("Workspace has p4-opened files tracked by git. Revert them
  first: ..."). Files that git
  tracks and that are opened in Perforce would collide with the commit a sync makes. When they are unchanged, for
  example checked out but never edited, revert just those with `p4 revert -a <files>`: `-a` only reverts files
  whose content is unchanged, so edited files stay opened for the user to deal with. Ask the user first. Files in a
  CL made by `new` or `review` are opened too, and usually unchanged while `main` is checked out; reverting them
  keeps the shelf and the Swarm review. `git p4son update --no-shelve` opens them again later; leave out
  `--no-shelve` only when the user asks to re-shelve, as `update` shelves a CL that has a shelf.
- **A shelve refuses because files are not at the latest revision** ("Files in the change are not at the latest
  revision. ..."). Someone submitted the listed files since the last sync, so the review would show them against an
  older revision. Tell the user, and offer to sync (`git p4son sync`) and rebase the branch onto it, which they may
  want to drive themselves. Pass `--ignore-out-of-date` only when the user says to shelve anyway. When the user
  didn't ask to shelve, and `update` shelved only because the CL has a shelf, `--no-shelve` updates it without the
  check.
- **p4 did not open files of the change** ("p4 did not open N of M files in CL ..."). Nothing was shelved. When p4
  said a file is ignored, it matches `.p4ignore`: tell the user, who either leaves it out of the commits or changes
  `.p4ignore` first. Otherwise report what p4 said, such as a file opened in another CL or locked by someone else.
- **The alias already exists.** An earlier attempt saved it. `-f` overwrites it, or `git p4son alias delete` removes
  it; ask the user first if the old CL may still be in use.
- **A tracked file turned read-only**, for example after a manual `p4 revert`. With writable mode on,
  `git p4son writable apply` restores the mode for all tracked files.
- **`.git-p4son/config.toml` is invalid** ("... in config.toml must be ..." or "... is not valid TOML"). Report
  the message to the user; don't edit the file yourself.
- **"Another git-p4son command is running in this workspace."** git-p4son runs one command at a time in a
  workspace, and another one, such as a long sync in the user's terminal, is still running. Try again once it has
  finished, and don't start git-p4son commands side by side.
- **In a jj workspace**, "The jj working copy is busy" means a jj command is running; try again once it finishes.
  "Run jj p4son from inside the workspace; -R is not supported" means `jj -R` named another workspace: `cd` into it
  instead. See "jj workspaces" for the rest.
- **Something else fails.** The output shows every git and p4 command git-p4son runs, and a command that fails ends the
  run with its error output and exit code: report those. Every run also writes a log to `.git-p4son/logs/`, the newest
  file last by name: JSON lines with every step and command, the end of each command's output included, which the
  terminal doesn't show. Read it to see why, and quote what you find to the user.
