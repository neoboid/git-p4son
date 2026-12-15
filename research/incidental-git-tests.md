# Which unit tests use git or jj only incidentally

Research for [#505](https://github.com/neoboid/git-p4son/issues/505), part of the map
[#499](https://github.com/neoboid/git-p4son/issues/499). Code read at `main` `7044558`; times from the macOS junit run
the map's baseline comes from (2,159 tests, 11 skipped, 514 s summed over 8 xdist workers, 65 s wall).

## Answer

Every test in `tests/` sorted, per test, into three groups:

- **No git or jj:** the test runs neither (plain `unittest.TestCase`, or a `WorkspaceTestCase` without a repository,
  with git functions mocked where it needs them). Already backend-free.
- **(a) Incidental:** the test runs real git or jj, but what it checks is git-p4son's own logic: option handling,
  refusals, messages, the alias store and its records, changelist descriptions, the p4 calls made, sync sequences,
  sync targets, split users, hooks, review tools, per-commit plans and resume hints. Its outcome would be the same
  against a fake that keeps commits, branches and the working tree as git-p4son reads them.
- **(b) Real:** the outcome depends on what git or jj does: snapshots, eol conversion, case-only ignores, ignore rules,
  rename detection, `git merge-file`, working-copy state after an interruption (resume, abort, put-right, intersync
  merges), the commit graph (nearest branch or bookmark below, merges above, rebased and amended stacks, revisions
  such as `HEAD~2`, tags named like branches), colocation, and the adapters themselves (`test_git.py`,
  `test_git_backend.py`, `test_jj.py`).

| Group | Tests | Summed time (s) | Of which jj twins (`on_jj`) |
|---|--:|--:|--:|
| No git or jj | 1,060 | 20.2 | - |
| (a) Incidental | 481 | 165.4 | 142 tests, 109.5 s |
| (b) Real | 607 | 327.9 | 112 tests, 139.5 s (plus `test_jj.py`'s 148 tests, 108.0 s) |
| Skipped | 11 | - | - |
| **All** | **2,159** | **513.6** | 254 tests, 249.1 s |

So (a) is 22% of the tests and 32% of the summed time; (b) is 28% of the tests and 64% of the time. Two thirds of
(a)'s time (109.5 of 165.4 s) is the jj twins of incidental classes: the same test on jj, where each test costs about
0.77 s against 0.16 s on git. Against a fake those twins would be the git run again, so the saving there is the same
as dropping them from the default run, which the map lists as a separate question ("Cutting jj twins"). The git half
of (a) is 339 tests and 55.9 s summed, about 7 s of wall time on 8 workers.

The split is a judgment per test, made from the class's fixture, its docstring and its test names, reading the code
where they left it unclear. A test sits in (b) when a fake would have to reimplement the git or jj behaviour it
checks to give the same answer; it sits in (a) when a fake only has to store and give back what git-p4son wrote.

### Biggest incidental families

A class and its jj twin together, summed seconds (git + jj):

| Family | git tests / s | jj twin tests / s | Sum (s) |
|---|--:|--:|--:|
| `test_sync.TestSync` (sequences, `head`, `--allow-backwards`, preflight refusals) | 20 / 3.1 | 18 / 12.8 | 15.9 |
| `test_update.TestUpdateIncluded` (the alias's record of included commits) | 11 / 2.6 | 11 / 12.2 | 14.8 |
| `test_sync.TestSyncTargets` | 13 / 2.0 | 13 / 9.6 | 11.6 |
| `test_update.TestUpdatePerCommit` (steps, resume hints, messages, sleeps) | 10 / 2.3 | 10 / 9.1 | 11.4 |
| `test_sync.TestSyncSplitting` (split users) | 11 / 2.5 | 11 / 8.1 | 10.6 |
| `test_update.TestUpdateOutOfDate` | 7 / 1.9 | 7 / 8.2 | 10.1 |
| `test_sync.TestWhileInterrupted` (what refuses while a sync waits) | 6 / 1.1 | 6 / 8.0 | 9.0 |
| `test_sync.TestSyncHooks` | 8 / 1.4 | 8 / 6.9 | 8.3 |
| `test_update.TestUpdate` | 7 / 1.8 | 7 / 5.9 | 7.7 |
| `test_new.TestNewPerCommit` | 10 / 1.8 | 9 / 4.7 | 6.4 |
| `test_sync.TestSyncProgress` (the progress file's contents) | 5 / 1.0 | 5 / 4.1 | 5.2 |
| `test_new.TestNewAlias` | 9 / 0.7 | 8 / 4.2 | 4.9 |
| `test_new.TestNewOutOfDate` | 6 / 0.9 | 6 / 3.0 | 3.8 |
| `test_update.TestUpdateReview`, `test_new.TestNewReviewTool`, `TestNewPerCommitReviewTool` | 35 / 7.5 | - | 7.5 |
| `test_per_commit.TestPerCommitJob` (15 of its 19) | 15 / 2.5 | - | 2.5 |

The biggest (b) families, for contrast: `test_sync`'s resume, abort, put-right and intersync classes (65 tests, 29.5
s on git; 65 twins, 95.9 s on jj), `test_jj.py` (148 tests, 108.0 s; `TestJjSyncFromAnywhere` alone 26.0 s),
`test_renames.py` (36 tests, 23.1 s), and `test_sync.TestSyncBranch`'s 21 tests on unwinding commits above the tip and
returning to a branch or detached start.

## What a fake would have to provide

The `Backend` protocol (`git_p4son/backend.py`, lines 23-131, 29 members) is not the only seam. Command modules call
`git.py` directly, and on the jj backend those calls read the colocated git repository, so a fake has to stand in
for these too (imports read from each module at `7044558`):

| Module | `git.py` functions it imports |
|---|---|
| `included.py` | `changed_paths`, `commit_subject`, `get_commits_since`, `resolve_commit`, `sync_state` |
| `lib.py` | `get_commit_subjects_since`, `get_dirty_files`, `get_local_changes`, `get_tracked_files` |
| `new.py`, `update.py`, `per_commit.py` | `resolve_commit`, `get_commits_since`, `get_head_subject`, `branch_name` |
| `sync_passes.py` | `files_changed_outside_syncs`, `get_head_commit`, `get_tracked_files`, `sync_state` |
| `writable.py`, `list_changes.py` | `list_tracked_files`, `get_commit_subjects_since` |
| `sync_merge.py`, `sync_resume.py` | blob ids, `merge_file`, `commit_files`, `restore_files`, refs; mostly (b) |

For the (a) tests a fake would need:

- **A commit store:** commits with a subject, an author-date identity (`commit_identities`, which `update`'s record
  compares) and a file snapshot; branches pointing at them; HEAD on a branch or detached. Enough graph for "commits
  since base", the sync branch's tip and `sync_state`, which reads the last synced changelist from sync subjects.
- **A working tree on disk:** FakeP4 reads and writes the real files (`tests/helpers.py`, `FakeP4._write`,
  `_content`), so the fake's checkouts (the per-commit loop's `checkouts`, sync's switch to the sync branch) must write
  each commit's files to disk, and its clean check, tracked files and local changes must compare the disk with the
  last commit. Ignore rules can stay out only as long as the (a) fixtures don't write a `.gitignore` that matters.
- **Per-commit change lists:** the add, edit and delete of each file per commit, without rename detection, which is
  (b) (`test_renames.py`).
- **Test helpers on the fake:** the fixtures build state with real git. `GitRepoTestCase.commit` runs `git add -A` and
  `git commit`, `commit_history` runs `git fast-import`, `P4RepoTestCase.commit_sync` and `commit_feature` commit and
  switch branches, and assertions read git back (`assert_at`, `test_sync`'s `synced_commits` reads `git log`). Of the
  339 (a) tests on git, 43 also call `self.git(...)` or `subprocess` in their own body (for example
  `TestUpdateIncluded.test_a_base_other_than_the_recorded_one_is_refused` runs `git rev-list`); those need a rewrite,
  the rest need only the fixture layer swapped.

The jj twins of (a) classes add nothing a fake could check beyond the git run: what they cover is that `JjBackend` and
jj's snapshots give the same outcome, which is exactly what a fake leaves out.

## Mixed classes

Classes split between (a) and (b), with the tests sorted the other way from the class's majority:

- `test_sync.TestSyncBranch` (31 tests, 8.7 s): 10 (a), the post-sync hook errors and Ctrl-C, hooks seeing the sync
  branch, the failing pre-sync hook, the "run sync again" message, `--branch` over `[sync] branch`, and the missing
  or unset sync branch. 21 (b): unwinding commits above the tip, returning to a branch, a detached start or a deleted
  start branch, a tag named like the sync branch, untracked files left by a hook.
- `test_sync.TestSyncLocalChanges` (12, 2.9 s; twin 10.2 s): 4 (a), the `--last-synced` resyncs and the allwrite
  refusal; 8 (b), merging back local changes and git-ignored writable files.
- `test_sync.TestSyncProgress` (7, 1.6 s; twin 5.5 s): 5 (a); 2 (b), the local changes kept by a later pass and the
  ignored files kept for the report.
- `test_cherry_pick.TestCherryPick` (15, 2.6 s): 11 (a); 4 (b), returning from another branch, a deleted file, an
  earlier cherry-pick kept, and writable mode finding no local changes.
- `test_cherry_pick.TestSyncAfterCherryPick` (6, 1.5 s): 4 (a); 2 (b), the writable-mode ones.
- `test_per_commit.TestPerCommitJob` (19, 3.2 s): 15 (a); 4 (b), checking out each commit, returning to a detached
  start, and a relative base resolved once.
- `test_alias.TestAliasRename` (7 tests and a twin, each skipping the other backend's rename test): 5 (a); 2 (b),
  finding the alias after a git branch or a jj bookmark rename.
- `test_update.TestUpdateUnopened` (2): 1 (a); 1 (b), an ignored file stopping the shelve.
- `test_command_lock.TestCommandsTakeTheLock` (4): 3 (a); 1 (b), the lock file out of git's sight.
- `test_config.TestEnsureConfigDir` (4): 3 without git; 1 (b), git ignoring the config folder.

Whole classes that are (b) though their file is mostly (a): `test_new`'s `TestNewImplicitBase`, `TestNewOnAnOldSync`
and `TestNewPerCommitRelativeBase`; `test_update`'s `TestUpdateOnAnOldSync`, `TestUpdateBaseBelowTheSyncTip`,
`TestUpdateStackRebasedFromItsTop`, `TestUpdateAmendedBranchBelow`, `TestUpdateTagNamedLikeTheBase`,
`TestUpdateLostBase`, `TestUpdatePerCommitRelativeBase` and `TestUpdateIncludedGitRewrites` (amends, squashes and
drops, whose identities git's rewrites decide); `test_catch_up.TestCatchUp`, which inserts an empty commit below the
branch and recreates its commits with git's plumbing. Classes without a repository that still run git:
`test_git.TestMergeFile` and `test_sync_merge.TestMergeIntersyncChanges` run `git merge-file` (13 tests, 0.1 s).

## Per file

Tests / summed seconds. "On jj" columns are the `on_jj` twins inside the group before them; `test_jj.py`'s own
classes are counted as (b) and not as twins.

| File | No git/jj | (a) incidental | (a) of it on jj | (b) real | (b) of it on jj | Total |
|---|--:|--:|--:|--:|--:|--:|
| `test_sync.py` | 32 / 0.1 | 153 / 69.1 | 70 / 55.1 | 171 / 143.4 | 75 / 104.2 | 356 / 212.6 |
| `test_jj.py` | 6 / 0.0 | 0 / 0.0 | 0 / 0.0 | 148 / 108.0 | 0 / 0.0 | 154 / 108.0 |
| `test_update.py` | 2 / 0.0 | 115 / 57.0 | 38 / 38.1 | 32 / 17.8 | 8 / 10.1 | 149 / 74.8 |
| `test_new.py` | 7 / 0.0 | 96 / 26.2 | 29 / 14.6 | 28 / 13.0 | 10 / 8.3 | 131 / 39.3 |
| `test_renames.py` | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 36 / 23.1 | 18 / 16.7 | 36 / 23.1 |
| `test_completion_scripts.py` | 17 / 12.8 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 17 / 12.8 |
| `test_catch_up.py` | 0 / 0.0 | 1 / 0.5 | 0 / 0.0 | 15 / 6.2 | 0 / 0.0 | 16 / 6.7 |
| `test_git.py` | 48 / 0.0 | 0 / 0.0 | 0 / 0.0 | 90 / 6.5 | 0 / 0.0 | 138 / 6.5 |
| `test_cherry_pick.py` | 0 / 0.0 | 30 / 4.3 | 0 / 0.0 | 6 / 1.7 | 0 / 0.0 | 36 / 6.0 |
| `test_init.py` | 68 / 0.2 | 11 / 0.7 | 0 / 0.0 | 14 / 3.2 | 0 / 0.0 | 93 / 4.0 |
| `test_git_backend.py` | 0 / 0.0 | 4 / 0.0 | 0 / 0.0 | 46 / 3.6 | 0 / 0.0 | 50 / 3.7 |
| `test_per_commit.py` | 0 / 0.0 | 15 / 2.5 | 0 / 0.0 | 4 / 0.7 | 0 / 0.0 | 19 / 3.2 |
| `test_common.py` | 41 / 2.8 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 41 / 2.8 |
| `test_alias.py` | 36 / 0.2 | 10 / 2.0 | 5 / 1.7 | 2 / 0.2 | 1 / 0.2 | 48 / 2.4 |
| `test_review_tools.py` | 32 / 0.5 | 18 / 1.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 50 / 1.5 |
| `test_writable.py` | 14 / 0.0 | 10 / 0.8 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 24 / 0.9 |
| `test_cli.py` | 84 / 0.3 | 12 / 0.5 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 96 / 0.8 |
| `test_log.py` | 34 / 0.6 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 34 / 0.6 |
| `test_sync_targets.py` | 23 / 0.5 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 23 / 0.5 |
| `test_command_lock.py` | 10 / 0.2 | 3 / 0.3 | 0 / 0.0 | 1 / 0.0 | 0 / 0.0 | 14 / 0.5 |
| `test_complete.py` | 72 / 0.3 | 1 / 0.1 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 73 / 0.4 |
| `test_sync_progress.py` | 19 / 0.4 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 19 / 0.4 |
| `test_list_changes.py` | 2 / 0.0 | 2 / 0.3 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 4 / 0.3 |
| `test_isolation.py` | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 3 / 0.3 | 0 / 0.0 | 3 / 0.3 |
| `test_sync_split_users.py` | 42 / 0.3 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 42 / 0.3 |
| `test_sync_merge.py` | 39 / 0.1 | 0 / 0.0 | 0 / 0.0 | 10 / 0.1 | 0 / 0.0 | 49 / 0.2 |
| `test_lib.py` | 70 / 0.2 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 70 / 0.2 |
| `test_skill.py` | 10 / 0.2 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 10 / 0.2 |
| `test_config.py` | 36 / 0.1 | 0 / 0.0 | 0 / 0.0 | 1 / 0.1 | 0 / 0.0 | 37 / 0.2 |
| `test_perforce.py` | 121 / 0.1 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 121 / 0.1 |
| `test_hooks.py` | 18 / 0.1 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 18 / 0.1 |
| `test_changelist_store.py` | 87 / 0.1 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 87 / 0.1 |
| `test_processes.py` | 20 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 20 / 0.0 |
| `test_jobs.py` | 10 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 10 / 0.0 |
| `test_depot.py` | 13 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 13 / 0.0 |
| `test_toml_writer.py` | 7 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 7 / 0.0 |
| `test_words.py` | 3 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 3 / 0.0 |
| `test_questions.py` | 13 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 13 / 0.0 |
| `test_prompt.py` | 8 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 8 / 0.0 |
| `test_description.py` | 16 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 0 / 0.0 | 16 / 0.0 |

## Per class

Every class that runs git or jj, tests / summed seconds. Classes not listed run neither.

| Class | Group | Tests | Time (s) |
|---|---|--:|--:|
| `test_alias.TestAliasRename` | mixed: (a) 5, (b) 1 | 6 | 0.33 |
| `test_alias.TestAliasRenameOnJj` | mixed: (a) 5, (b) 1 | 6 | 1.90 |
| `test_catch_up.TestCatchUp` | (b) | 14 | 6.00 |
| `test_catch_up.TestCatchUpNeverShelved` | (a) | 1 | 0.47 |
| `test_catch_up.TestInsertEmptyCommit` | (b) | 1 | 0.21 |
| `test_cherry_pick.TestCherryPick` | mixed: (a) 11, (b) 4 | 15 | 2.56 |
| `test_cherry_pick.TestCherryPickBeforeAnEarlierOne` | (a) | 4 | 1.11 |
| `test_cherry_pick.TestCherryPickRefused` | (a) | 11 | 0.80 |
| `test_cherry_pick.TestSyncAfterCherryPick` | mixed: (a) 4, (b) 2 | 6 | 1.51 |
| `test_cli.TestJsonResult` | (a) | 1 | 0.10 |
| `test_cli.TestLogFile` | (a) | 7 | 0.22 |
| `test_cli.TestRedirectedOutput` | (a) | 4 | 0.15 |
| `test_command_lock.TestCommandsTakeTheLock` | mixed: (a) 3, (b) 1 | 4 | 0.29 |
| `test_complete.TestRunCompleteOutput` | (a) | 1 | 0.09 |
| `test_config.TestEnsureConfigDir` | mixed: (b) 1, none 3 | 4 | 0.10 |
| `test_git.TestBranchExists` | (b) | 1 | 0.13 |
| `test_git.TestCaseOnlyIgnored` | (b) | 2 | 0.11 |
| `test_git.TestCaseOnlyIgnoredWhitelist` | (b) | 1 | 0.09 |
| `test_git.TestChangesSince` | (b) | 2 | 0.24 |
| `test_git.TestCommitFiles` | (b) | 3 | 0.41 |
| `test_git.TestControlCharactersInPaths` | (b) | 1 | 0.12 |
| `test_git.TestFilesChangedOutsideSyncs` | (b) | 4 | 0.35 |
| `test_git.TestFindBaseCommits` | (b) | 17 | 0.95 |
| `test_git.TestGetAutocrlf` | (b) | 2 | 0.15 |
| `test_git.TestGetBlobOids` | (b) | 5 | 0.32 |
| `test_git.TestGetChangedFiles` | (b) | 4 | 0.40 |
| `test_git.TestGetCurrentBranch` | (b) | 4 | 0.19 |
| `test_git.TestGetCurrentBranchDuringRebase` | (b) | 2 | 0.23 |
| `test_git.TestGetFilesAtCommits` | (b) | 3 | 0.30 |
| `test_git.TestGetHeadCommit` | (b) | 1 | 0.03 |
| `test_git.TestGetLocalChangesInRepo` | (b) | 3 | 0.20 |
| `test_git.TestGetStagedFiles` | (b) | 2 | 0.07 |
| `test_git.TestGetTrackedFiles` | (b) | 6 | 0.16 |
| `test_git.TestGitLastSyncedChangelistInRepo` | (b) | 2 | 0.12 |
| `test_git.TestListTrackedFiles` | (b) | 3 | 0.12 |
| `test_git.TestMergeFile` | (b) | 3 | 0.02 |
| `test_git.TestMergesAbove` | (b) | 3 | 0.44 |
| `test_git.TestNearestBranchesBelow` | (b) | 7 | 0.77 |
| `test_git.TestRepoSetup` | (b) | 2 | 0.05 |
| `test_git.TestRevision` | (b) | 4 | 0.34 |
| `test_git.TestSyncState` | (b) | 3 | 0.21 |
| `test_git_backend.TestChoosingTheBackend` | (a) | 4 | 0.05 |
| `test_git_backend.TestGitBackend` | (b) | 23 | 1.72 |
| `test_git_backend.TestGitBackendBase` | (b) | 7 | 0.57 |
| `test_git_backend.TestGitBackendImplicitBase` | (b) | 8 | 0.63 |
| `test_git_backend.TestGitBackendSync` | (b) | 7 | 0.62 |
| `test_git_backend.TestGitBackendWithoutCommits` | (b) | 1 | 0.07 |
| `test_init.TestConfigureJj` | (b) | 14 | 3.17 |
| `test_init.TestConfigureSyncBranch` | (a) | 11 | 0.65 |
| `test_isolation.TestGlobalGitConfig` | (b) | 2 | 0.06 |
| `test_isolation.TestRunFromAHook` | (b) | 1 | 0.21 |
| `test_jj.TestIgnoredCheck` | (b) | 11 | 4.30 |
| `test_jj.TestJjAliasInChain` | (b) | 9 | 10.94 |
| `test_jj.TestJjBackend` | (b) | 22 | 5.58 |
| `test_jj.TestJjBaseFromBookmarkBelow` | (b) | 8 | 8.79 |
| `test_jj.TestJjCatchUp` | (b) | 2 | 4.14 |
| `test_jj.TestJjChangeBase` | (b) | 9 | 8.64 |
| `test_jj.TestJjCherryPick` | (b) | 1 | 1.43 |
| `test_jj.TestJjDryRun` | (b) | 4 | 6.29 |
| `test_jj.TestJjNew` | (b) | 13 | 8.71 |
| `test_jj.TestJjPerCommit` | (b) | 10 | 10.39 |
| `test_jj.TestJjSync` | (b) | 11 | 7.41 |
| `test_jj.TestJjSyncFromAnywhere` | (b) | 27 | 25.99 |
| `test_jj.TestLineEndingCheck` | (b) | 3 | 0.54 |
| `test_jj.TestWorkspace` | (b) | 18 | 4.85 |
| `test_list_changes.TestListChangesPorcelain` | (a) | 2 | 0.31 |
| `test_new.TestNew` | (a) | 6 | 0.69 |
| `test_new.TestNewAlias` | (a) | 9 | 0.73 |
| `test_new.TestNewAliasOnJj` | (a) | 8 | 4.18 |
| `test_new.TestNewCleanWorkspace` | (a) | 2 | 0.07 |
| `test_new.TestNewFilesWithP4Wildcards` | (a) | 1 | 0.26 |
| `test_new.TestNewImplicitBase` | (b) | 7 | 1.19 |
| `test_new.TestNewOnAnOldSync` | (b) | 10 | 3.05 |
| `test_new.TestNewOnAnOldSyncOnJj` | (b) | 10 | 8.31 |
| `test_new.TestNewOnJj` | (a) | 6 | 2.79 |
| `test_new.TestNewOutOfDate` | (a) | 6 | 0.88 |
| `test_new.TestNewOutOfDateOnJj` | (a) | 6 | 2.96 |
| `test_new.TestNewPerCommit` | (a) | 10 | 1.77 |
| `test_new.TestNewPerCommitByDefault` | (a) | 6 | 1.02 |
| `test_new.TestNewPerCommitOnJj` | (a) | 9 | 4.65 |
| `test_new.TestNewPerCommitOutOfDate` | (a) | 3 | 0.61 |
| `test_new.TestNewPerCommitRelativeBase` | (b) | 1 | 0.45 |
| `test_new.TestNewPerCommitReviewTool` | (a) | 6 | 2.32 |
| `test_new.TestNewPerCommitWithoutReview` | (a) | 2 | 0.73 |
| `test_new.TestNewReviewTool` | (a) | 14 | 2.34 |
| `test_new.TestNewUnopened` | (a) | 2 | 0.26 |
| `test_per_commit.TestPerCommitJob` | mixed: (a) 15, (b) 4 | 19 | 3.21 |
| `test_renames.TestRenames` | (b) | 18 | 6.36 |
| `test_renames.TestRenamesOnJj` | (b) | 18 | 16.73 |
| `test_review_tools.TestReviewToolCommand` | (a) | 18 | 1.00 |
| `test_sync.TestSync` | (a) | 20 | 3.09 |
| `test_sync.TestSyncAbort` | (b) | 17 | 8.95 |
| `test_sync.TestSyncAbortOnJj` | (b) | 17 | 25.49 |
| `test_sync.TestSyncBranch` | mixed: (a) 10, (b) 21 | 31 | 8.74 |
| `test_sync.TestSyncDryRun` | (a) | 6 | 0.47 |
| `test_sync.TestSyncDryRunOnJj` | (a) | 5 | 2.48 |
| `test_sync.TestSyncHooks` | (a) | 8 | 1.41 |
| `test_sync.TestSyncHooksOnJj` | (a) | 8 | 6.89 |
| `test_sync.TestSyncIntersync` | (b) | 12 | 6.12 |
| `test_sync.TestSyncIntersyncOnJj` | (b) | 12 | 19.52 |
| `test_sync.TestSyncLocalChanges` | mixed: (a) 4, (b) 8 | 12 | 2.85 |
| `test_sync.TestSyncLocalChangesOnJj` | mixed: (a) 4, (b) 8 | 12 | 10.19 |
| `test_sync.TestSyncOnJj` | (a) | 18 | 12.82 |
| `test_sync.TestSyncProgress` | mixed: (a) 5, (b) 2 | 7 | 1.57 |
| `test_sync.TestSyncProgressOnJj` | mixed: (a) 5, (b) 2 | 7 | 5.46 |
| `test_sync.TestSyncPutsRight` | (b) | 25 | 9.00 |
| `test_sync.TestSyncPutsRightOnJj` | (b) | 25 | 32.57 |
| `test_sync.TestSyncResume` | (b) | 11 | 5.47 |
| `test_sync.TestSyncResumeOnJj` | (b) | 11 | 18.29 |
| `test_sync.TestSyncSplitting` | (a) | 11 | 2.47 |
| `test_sync.TestSyncSplittingOnJj` | (a) | 11 | 8.09 |
| `test_sync.TestSyncTargets` | (a) | 13 | 1.98 |
| `test_sync.TestSyncTargetsOnJj` | (a) | 13 | 9.59 |
| `test_sync.TestWhileInterrupted` | (a) | 6 | 1.09 |
| `test_sync.TestWhileInterruptedOnJj` | (a) | 6 | 7.95 |
| `test_sync_merge.TestMergeIntersyncChanges` | (b) | 10 | 0.12 |
| `test_update.TestUpdate` | (a) | 7 | 1.79 |
| `test_update.TestUpdateAmendedBranchBelow` | (b) | 1 | 0.57 |
| `test_update.TestUpdateBaseBelowTheSyncTip` | (b) | 4 | 1.73 |
| `test_update.TestUpdateBaseBelowTheSyncTipOnJj` | (b) | 4 | 5.96 |
| `test_update.TestUpdateChecksOnce` | (a) | 3 | 0.80 |
| `test_update.TestUpdateChecksOnceOnJj` | (a) | 3 | 2.75 |
| `test_update.TestUpdateCleanWorkspace` | (a) | 4 | 1.21 |
| `test_update.TestUpdateIncluded` | (a) | 11 | 2.60 |
| `test_update.TestUpdateIncludedGitRewrites` | (b) | 7 | 1.70 |
| `test_update.TestUpdateIncludedOnJj` | (a) | 11 | 12.21 |
| `test_update.TestUpdateLostBase` | (b) | 4 | 0.90 |
| `test_update.TestUpdateOnAnOldSync` | (b) | 4 | 1.38 |
| `test_update.TestUpdateOnAnOldSyncOnJj` | (b) | 4 | 4.10 |
| `test_update.TestUpdateOnJj` | (a) | 7 | 5.89 |
| `test_update.TestUpdateOutOfDate` | (a) | 7 | 1.88 |
| `test_update.TestUpdateOutOfDateOnJj` | (a) | 7 | 8.18 |
| `test_update.TestUpdateOutOfDateWithoutRecord` | (a) | 1 | 0.18 |
| `test_update.TestUpdateOwnPending` | (a) | 5 | 0.91 |
| `test_update.TestUpdatePerCommit` | (a) | 10 | 2.30 |
| `test_update.TestUpdatePerCommitByDefault` | (a) | 5 | 1.94 |
| `test_update.TestUpdatePerCommitOnJj` | (a) | 10 | 9.11 |
| `test_update.TestUpdatePerCommitRelativeBase` | (b) | 1 | 0.45 |
| `test_update.TestUpdatePerCommitWithNothingNew` | (a) | 1 | 0.11 |
| `test_update.TestUpdateReview` | (a) | 15 | 2.87 |
| `test_update.TestUpdateShelvesAShelvedCL` | (a) | 7 | 2.06 |
| `test_update.TestUpdateStackRebasedFromItsTop` | (b) | 1 | 0.62 |
| `test_update.TestUpdateTagNamedLikeTheBase` | (b) | 1 | 0.20 |
| `test_update.TestUpdateUnopened` | mixed: (a) 1, (b) 1 | 2 | 0.42 |
| `test_writable.TestWritableCommand` | (a) | 10 | 0.84 |

## Sources

- Times: the macOS junit run behind the map's 65 s baseline, per `testcase` element, summed by class and group.
- Fixtures: `tests/helpers.py` (`WorkspaceTestCase`, `GitRepoTestCase`, `P4RepoTestCase`, `FakeP4`, `JjTestCase`,
  `on_jj`).
- The backend seam: `git_p4son/backend.py` (`Backend`), `git_p4son/git_backend.py`, `git_p4son/jj_backend.py`, and
  the `from .git import ...` lines of the command modules listed above; `ARCHITECTURE.md`'s `backend.py` entry says no
  command branches on jj outside the backend modules and `jj.py`.
- The classification: each class's fixture and test names, with the code read for the mixed ones.
