"""Resuming an interrupted sync from its sync progress, or giving it up."""

import codecs
import contextlib
import dataclasses
import os
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from .backend import Backend
from .common import CommandError, RevisionNotFoundError, workspace_path
from .git import (
    SyncState, commit_files, delete_ref, is_sync_subject, get_files_at_commits,
    get_blob_oids, join_commits, resolve_commit, restore_files, set_ref,
)
from .jobs import Result, attach, job, ok, report, run_job, show, warn, workspace
from .log import plural
from .words import command
from .report import Fact, Items, Table
from .processes import check_no_blocking_processes
from .sync_progress import (
    INTERSYNC_COMMITS_REF, INTERSYNC_REF, AboveCommit, IntersyncFile, IntersyncSave, PassLists,
    ProgressPass, ProgressRecorder, SyncProgress, give_up, local_path, local_paths, StaleSyncProgress, remove_sync_progress,
    write_sync_progress,
)
from .sync_merge import IntersyncChange, WritableSyncFileSet
from .writable import is_user_writable, is_writable_mode, make_read_only, make_writable
from .perforce import ClobberMode, p4_off_have, p4_print_start, p4_sync_pending, p4_sync_to_have, is_p4_temp_file
from .sync_passes import (
    catch_up_passes, check_p4_workspace_clean, end_sync, find_files_changed_outside_syncs, find_sync_state,
    finish_on_branch, OnSyncBranch, run_passes, run_pre_sync_hooks, stage_again, sync_settings, SyncContext, SyncPass,
    SyncSettings,
)


@dataclass(frozen=True)
class _Intersync:
    """A file changed while the sync was interrupted: the base its change is measured from, "have" or a commit, and
    how it goes back to what the sync expects there: "have", "remove", or "restore" to the recorded tip's content."""
    path: str
    base: str
    back: str


@dataclass(frozen=True)
class _PutRight:
    """What a resume puts right before its passes, as stored paths: files to write again as their have revision,
    files p4 deleted that are back, p4's leftovers, the changes made while it was interrupted, the pass's tracked
    files made writable since without an edit, and the git-ignored files p4 won't replace, which are kept."""
    resync: list[str]
    remove: list[str]
    leftovers: list[str]
    intersync: list[_Intersync] = field(default_factory=list)
    read_only: list[str] = field(default_factory=list)
    ignore: list[str] = field(default_factory=list)


def _pass_of(progress_pass: ProgressPass) -> SyncPass:
    return SyncPass(progress_pass.changelist, progress_pass.label, progress_pass.exact)


def _p4_leftovers(interrupted: ProgressPass, lists: PassLists, workspace_dir: str) -> tuple[set[str], set[str]]:
    """What p4 left of the files the interrupted pass had not finished: temp files beside its files, and adds p4
    has not recorded that its stored lists don't account for, as an ignored file or one added on both sides, and
    whose content begins the depot revision p4 was writing; (those, and the adds on disk that are the user's).

    An abort's pass adds back the files the pass it gives up deleted, so a deleted file on disk is a candidate too.
    Raises CommandError for a symlink where an add is pending, which neither the compare nor a save can read, and for a
    folder, which p4 cannot write the add over."""
    accounted = set(lists.ignored) | {
        change.path for change in lists.changed if change.added_both}
    on_disk = [local_path(path, workspace_dir) for mode, path in lists.files
               if mode in ('add', 'del') and path not in accounted and os.path.lexists(local_path(path, workspace_dir))]
    return run_job('Finding what p4 has left to sync', lambda: _leftovers(interrupted, lists, on_disk, workspace_dir))


def _leftovers(interrupted: ProgressPass, lists: PassLists, on_disk: list[str],
               workspace_dir: str) -> Result[tuple[set[str], set[str]]]:
    revision = _pass_of(interrupted).revision
    pending = p4_sync_pending(on_disk, revision, workspace_dir)
    adds = {entry.filepath: workspace_path(entry.filepath, workspace_dir)
            for entry in pending if entry.mode == 'add'}
    _refuse_links([path for local, path in adds.items()
                  if os.path.islink(local)])
    # git lists a folder's files, or nothing for an empty one, so the sorting never sees the folder itself.
    _refuse_folders(
        [path for local, path in adds.items() if os.path.isdir(local)])
    leftovers: set[str] = set()
    users: set[str] = set()
    for local, path in adds.items():
        p4s = _begins_depot_revision(local, revision, workspace_dir)
        (leftovers if p4s else users).add(path)
    for folder in {path.rpartition('/')[0] for _, path in lists.files}:
        try:
            names = os.listdir(local_path(folder, workspace_dir)
                               if folder else workspace_dir)
        except FileNotFoundError:
            continue
        leftovers.update(
            f'{folder}/{name}' if folder else name for name in names if is_p4_temp_file(name))
    return ok(f'{plural(len(pending), "file")} on disk not synced yet', (leftovers, users))


# A user's file that matches the depot revision this far is taken as p4's: the compare reads no more of either.
_COMPARED_BYTES = 1 << 20


def _begins_depot_revision(filepath: str, revision: str, workspace_dir: str) -> bool:
    """Whether the file on disk holds the start of its depot content at revision, as p4 leaves a file it was writing
    when it was stopped, line endings aside, as p4 writes the client's; up to _COMPARED_BYTES of each."""
    depot = p4_print_start(filepath, revision, _COMPARED_BYTES, workspace_dir)
    if depot is None:
        return False
    capped = len(depot) == _COMPARED_BYTES
    depot = depot.replace(b'\r\n', b'\n')
    if capped:
        # The cap may fall between a \r and its \n.
        depot = depot.removesuffix(b'\r')
    with open(filepath, 'rb') as f:
        raw = f.read(_COMPARED_BYTES)
    # p4 print gives a utf16 file in the client's charset, UTF-8 under a utf8 one, other files as they are stored.
    for written in (raw, _utf16_as_utf8(raw)):
        if written is None:
            continue
        written = written.replace(b'\r\n', b'\n')
        if capped:
            written = written[:len(depot)]
        # A file cut between \r and \n ends in a lone \r.
        if depot.startswith(written.removesuffix(b'\r')):
            return True
    return False


def _utf16_as_utf8(raw: bytes) -> bytes | None:
    """raw, UTF-16 with a BOM, in UTF-8 up to its last whole character; None for anything else."""
    if not raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return None
    try:
        return codecs.getincrementaldecoder('utf-16')().decode(raw).encode('utf-8')
    except UnicodeDecodeError:
        return None


def _sort_files(progress: SyncProgress, backend: Backend, clobber_mode: ClobberMode, workspace_dir: str, *,
                crashed: bool, aborting: bool) -> _PutRight:
    """Sort the files against the interrupted sync: those it synced, those behind the have-list, and p4's leftovers;
    crashed when the interrupted pass's own commit counts as made, aborting when the passes left go back.

    Every other file changed since is one the user changed while the sync was interrupted."""
    interrupted = progress.passes[0] if progress.passes else None
    lists = interrupted.lists if interrupted else None
    leftovers, users_adds = _p4_leftovers(
        interrupted, lists, workspace_dir) if interrupted and lists else (set(), set())
    return _check_files(progress, backend, clobber_mode, workspace_dir, interrupted, lists, leftovers, users_adds,
                        crashed=crashed, aborting=aborting)


@job('Checking the files against the interrupted sync')
def _check_files(progress: SyncProgress, backend: Backend, clobber_mode: ClobberMode, workspace_dir: str,
                 interrupted: ProgressPass | None, lists: PassLists | None, leftovers: set[str], users_adds: set[str],
                 *, crashed: bool, aborting: bool) -> Result[_PutRight]:
    # A catch-up pass's files are uncommitted until the next commit, and the interrupted pass's entry wins.
    modes = {path: mode for mode, path in progress.uncommitted}
    if lists:
        modes.update((path, mode) for mode, path in lists.files)
    merged = {merged.path for merged in [
        *progress.merged, *progress.intersync_merged]}
    changed = backend.files_changed_since(progress.tip)
    local = {path: local_path(path, workspace_dir) for path in modes}
    # Looked up path by path: a listing reads the whole tree, and pathspecs match every entry against every path.
    tracked = {path for (_, path), oid in get_blob_oids(
        [(progress.tip, path) for path in sorted(set(modes) | changed)], workspace_dir).items() if oid}
    # Git-ignored files are left to p4's clobber rules, as in a normal sync; but an add p4 made that is gone again,
    # by a git clean or a checkout, is neither changed nor tracked, and p4 would not send it again.
    judged = [path for path in modes if path in changed or path in tracked
              or modes[path] != 'del' and not os.path.lexists(local[path])]
    differing, lacking = p4_off_have(
        [local[path] for path in judged], workspace_dir)
    off_have = lacking | differing
    synced: list[str] = []
    resync: list[str] = []
    remove: list[str] = []
    unsorted: list[str] = []
    in_pass = {path for _, path in lists.files} if lists else set()
    # noclobber refuses a writable file, and a resumed pass doesn't prepare its files again, as a fresh one would;
    # an abort's pass goes back over the files p4 synced.
    noclobber = clobber_mode is ClobberMode.NOCLOBBER
    read_only: list[str] = []
    for path in sorted(changed | set(judged)):
        if path in leftovers or path in changed and path in merged:
            continue
        on_disk = path in local and os.path.lexists(local[path])
        if path not in changed:
            # Clean in git: put back by a reset, or a local change p4 had not reached yet.
            if local[path] in differing:
                resync.append(path)
            elif modes[path] == 'del' and on_disk and local[path] in lacking:
                remove.append(path)
            elif modes[path] != 'del' and not on_disk and local[path] not in lacking:
                resync.append(path)
            elif noclobber and path in in_pass and on_disk and is_user_writable(local[path]):
                read_only.append(path)
            continue
        if path not in modes:
            unsorted.append(path)
        elif modes[path] == 'del' and not on_disk and local[path] in lacking:
            synced.append(path)
        elif modes[path] != 'del' and on_disk and local[path] not in off_have:
            synced.append(path)
            # The file holds what p4 wrote, so read-only again loses nothing.
            if aborting and noclobber and is_user_writable(local[path]):
                read_only.append(path)
        else:
            unsorted.append(path)
    # Until a resume puts the files right, a file p4 has not reached is at the recorded tip's content, which an edit
    # is made against; after, at its have revision.
    pending: set[str] = set()
    if interrupted and lists and not lists.put_right:
        pending = {workspace_path(entry.filepath, workspace_dir) for entry in p4_sync_pending(
            [local[path] for path in unsorted if path in in_pass], _pass_of(interrupted).revision, workspace_dir)}
    intersync = [_Intersync(path, progress.tip if path in pending else 'have',
                            'remove' if local[path] in lacking else 'have') if path in modes
                 else _Intersync(path, progress.tip, 'restore' if path in tracked else 'remove')
                 for path in unsorted]
    # A save holds file content, which a link would lose or, dangling, fail on.
    _refuse_links([change.path for change in intersync if os.path.islink(
        local_path(change.path, workspace_dir))])
    # git lists an untracked repository as its folder, as it does a tracked file now a folder; a save holds only files.
    _refuse_folders([change.path for change in intersync if os.path.isdir(
        local_path(change.path, workspace_dir))])
    ignore: list[str] = []
    # A pass already made has no p4 sync left to refuse them.
    if lists and noclobber and not crashed:
        # noclobber refuses a writable file. Git has no copy of a git-ignored file to tell an edit by, so one made
        # writable since is kept, as a fresh pass keeps it: its refusal is expected, and the end lists it as not synced.
        # Of the adds, only those the user made where p4 had still to add one, unless an abort's sync goes back over the
        # ones p4 made.
        stored_ignored = set(lists.ignored)
        ignore = sorted(path for mode, path in lists.files if (mode != 'add' or aborting or path in users_adds)
                        and path not in tracked and path not in changed and path not in stored_ignored
                        and is_user_writable(local[path]))
    return ok(f'{plural(len(synced), "file")} synced by the interrupted run',
              _PutRight(resync, remove, sorted(leftovers), intersync, read_only, ignore))


def _refuse_links(paths: list[str]) -> None:
    """Raise CommandError, with them in its report, for symlinks made or changed while the sync was interrupted."""
    if paths:
        raise attach(CommandError('The files above are symlinks made or changed while the sync was interrupted, which '
                                  f'git-p4son cannot keep. Remove them or put them back, then run "{command()} sync" again, '
                                  f'{give_up()}.'), Items('Symlinks', paths))


def _refuse_folders(paths: list[str]) -> None:
    """Raise CommandError, with them in its report, for folders made while the sync was interrupted."""
    if paths:
        raise attach(CommandError('The folders above were made while the sync was interrupted where git-p4son can keep only '
                                  'files: a git repository, or a folder in place of a file. Remove them or move them out of '
                                  f'the workspace, then run "{command()} sync" again, {give_up()}.'), Items('Folders', paths))


def _step(title: str, paths: list[str], done: str, act: Callable[[], None] = lambda: None, *,
          in_report: bool = False) -> None:
    """A step over paths, listed, and in the run's report if in_report, which act does something to, ending with
    done."""
    def run() -> Result[None]:
        (report if in_report else show)(Items('Files', paths))
        act()
        return ok(done)
    run_job(title, run)


def _remove(paths: list[str], workspace_dir: str) -> None:
    local = local_paths(paths, workspace_dir)
    # Windows refuses to remove a read-only file, as p4 leaves synced ones.
    make_writable([path for path in local if os.path.lexists(path)])
    for path in local:
        with contextlib.suppress(FileNotFoundError):
            os.remove(path)


def _on_disk(paths: list[str], prefix: str, workspace_dir: str) -> dict[str, str]:
    """Each of paths that is on disk, at prefix in a save's tree, to its local path."""
    local = {path: local_path(path, workspace_dir) for path in paths}
    return {prefix + path: local[path] for path in paths if os.path.lexists(local[path])}


_UNWOUND_MESSAGE = 'git-p4son: commits unwound while a sync was interrupted'
_SAVE_MESSAGE = 'git-p4son: changes made while a sync was interrupted'


def _save_intersync(changes: list[_Intersync], progress: SyncProgress, workspace_dir: str) -> None:
    """Save the changes made while the sync was interrupted under ours/, and record the save, before the files are
    put back."""
    if not changes:
        return

    def save() -> None:
        head = commit_files(_on_disk([change.path for change in changes], 'ours/', workspace_dir), _SAVE_MESSAGE,
                            workspace_dir, parent=progress.intersync[-1].commit if progress.intersync else None)
        set_ref(INTERSYNC_REF, head, workspace_dir)
        progress.intersync.append(IntersyncSave(
            head, [IntersyncFile(c.path, c.base) for c in changes]))
        write_sync_progress(progress, workspace_dir)
    _step(f'Saving {plural(len(changes), "file")} changed since the interrupted sync',
          [change.path for change in changes], f'{plural(len(changes), "file")} saved under {INTERSYNC_REF}', save,
          in_report=True)


def _complete_saves(progress: SyncProgress, workspace_dir: str) -> None:
    """Keep under have/ the have revision's content of every save not yet complete, from its files as they were put
    back, as no commit holds it; an interruption can cut a save short before this."""
    incomplete = [save for save in progress.intersync if not save.complete]
    if incomplete:
        run_job('Completing the saves an interruption cut short',
                lambda: _complete(progress, incomplete, workspace_dir))


def _complete(progress: SyncProgress, incomplete: list[IntersyncSave], workspace_dir: str) -> Result[None]:
    head = progress.intersync[-1].commit
    for save in incomplete:
        have = _on_disk(
            [file.path for file in save.files if file.base == 'have'], 'have/', workspace_dir)
        head = save.commit = commit_files(
            have, _SAVE_MESSAGE, workspace_dir, parent=head, tree_from=save.commit)
        save.complete = True
    set_ref(INTERSYNC_REF, head, workspace_dir)
    write_sync_progress(progress, workspace_dir)
    return ok(f'{plural(len(incomplete), "save")} completed')


def _saved_changes(progress: SyncProgress, workspace_dir: str) -> list[IntersyncChange]:
    """The saved changes, oldest save first, as their saves hold them."""
    if not progress.intersync:
        return []
    return _read_saved(progress, workspace_dir)


@job('Reading the changes saved while the sync was interrupted')
def _read_saved(progress: SyncProgress, workspace_dir: str) -> Result[list[IntersyncChange]]:
    keys = [(file, (save.commit, f'ours/{file.path}'),
             (save.commit, f'have/{file.path}') if file.base == 'have' else (file.base, file.path))
            for save in progress.intersync for file in save.files]
    contents = get_files_at_commits(
        [key for _, ours, base in keys for key in (ours, base)], workspace_dir)
    return ok(plural(len(keys), 'file'), [IntersyncChange(local_path(file.path, workspace_dir), contents[ours],
                                                          contents[base]) for file, ours, base in keys])


def _put_right(put: _PutRight, tip: str, workspace_dir: str, dry_run: bool = False) -> None:
    """Write the files behind the have-list again, remove those p4 deleted that are back, clear p4's leftovers, put
    the saved changes' files back as the sync expects them, the recorded tip's content outside the pass, and make the
    pass's files made writable since read-only again; with dry_run, only list them, with the changes it would save."""
    if dry_run and put.intersync:
        _step('Changes made since the interrupted sync, to save', [change.path for change in put.intersync],
              f'{plural(len(put.intersync), "file")} to save')
    behind = put.resync + put.remove
    if behind and dry_run:
        _step('Files behind the have-list to resync', behind,
              f'{plural(len(behind), "file")} to resync')
    elif behind:
        def resync() -> None:
            p4_sync_to_have(local_paths(
                put.resync, workspace_dir), workspace_dir)
            _remove(put.remove, workspace_dir)
        _step('Resyncing the files behind the have-list', behind,
              f'{plural(len(behind), "file")} resynced', resync)
    if put.intersync and not dry_run:
        def put_back() -> None:
            back = {kind: [c.path for c in put.intersync if c.back == kind]
                    for kind in ('have', 'remove', 'restore')}
            p4_sync_to_have(local_paths(
                back['have'], workspace_dir), workspace_dir)
            _remove(back['remove'], workspace_dir)
            restore_files(tip, back['restore'], workspace_dir)
        _step("Putting the saved changes' files back as the sync left them", [c.path for c in put.intersync],
              plural(len(put.intersync), 'file'), put_back)
    if put.leftovers:
        _step("p4's leftovers to clear" if dry_run else "Clearing p4's leftovers", put.leftovers,
              f'{plural(len(put.leftovers), "file")} {"to clear" if dry_run else "cleared"}',
              (lambda: None) if dry_run else lambda: _remove(put.leftovers, workspace_dir))
    if put.read_only:
        def read_only() -> None:
            make_read_only(local_paths(put.read_only, workspace_dir))
        _step('Files made writable since, to make read-only again' if dry_run
              else 'Making read-only again the files made writable since', put.read_only,
              f'{plural(len(put.read_only), "file")} {"to make read-only" if dry_run else "made read-only"}',
              (lambda: None) if dry_run else read_only)
    if put.ignore:
        _step("Git-ignored files p4 won't replace, to keep" if dry_run
              else "Keeping the git-ignored files p4 won't replace", put.ignore,
              f'{plural(len(put.ignore), "file")} {"to keep" if dry_run else "kept"}')


def _record_put_right(progress: SyncProgress, ignore: list[str], workspace_dir: str) -> None:
    """Record on the interrupted pass that its files are put right, with ignore among its stored ignored files, so
    its p4 sync expects their refusal."""
    lists = progress.passes[0].lists if progress.passes else None
    if lists is not None:
        lists.ignored = [*lists.ignored, *ignore]
        lists.put_right = True
        write_sync_progress(progress, workspace_dir)


def _unwound(label: str, commits: list[AboveCommit]) -> Table:
    """Each commit unwound with how to get it back."""
    return Table(label, [[commit.back, commit.subject] for commit in commits])


@job('Sorting the commits above the recorded tip')
def _sort_commits(progress: SyncProgress, subject: str | None,
                  backend: Backend) -> Result[tuple[str | None, list[AboveCommit], list[str]]]:
    """Sort the commits above the recorded tip: the next pass's own, made just before the interruption could record
    it, with subject, and the user's, to unwind; (the crash window's commit or None, the user's commits, the subjects
    of other sync commits, which make the sync progress stale)."""
    above = backend.commits_above(progress.tip)
    if not above:
        return ok('None', (None, [], []))
    crash = above[0].commit if subject is not None and above[0].subject == subject else None
    user = above[1:] if crash else above
    stale = [commit.subject for commit in user if is_sync_subject(
        commit.subject)]
    if stale:
        return warn(f'{plural(len(stale), "sync commit")} made since the interrupted sync', (None, [], stale),
                    report=[Items('Sync commits', stale)])
    if crash:
        show(Fact("The interrupted pass's own commit", str(subject)))
    if user:
        show(_unwound('To unwind', user))
    return ok(f'{plural(len(user), "commit")} to unwind' if user else 'The pass\'s commit counts as made',
              (crash, user, []))


def _take_crash_commit(progress: SyncProgress, commit: str, workspace_dir: str) -> None:
    """Count commit, the interrupted pass's own, as the pass made, and record it."""
    lists = progress.passes[0].lists
    assert lists is not None, 'a pass is recorded with its lists before its p4 sync'
    prep = WritableSyncFileSet(synced=local_paths(
        [path for _, path in lists.files], workspace_dir))
    ProgressRecorder(progress, workspace_dir, is_writable_mode(
        workspace_dir)).pass_made(prep, commit)


@job('Unwinding {counted} made since the interrupted sync')
def _unwind(progress: SyncProgress, commits: list[AboveCommit], at: str, backend: Backend, workspace_dir: str,
            counted: str) -> Result[None]:
    """Keep the user's commits above the tip under a ref, beside those an earlier resume of the sync unwound, record
    them, then take the sync branch back to at; counted names how many for the title."""
    unwound = list(progress.unwound)
    known = {commit.identity: at_index for at_index,
             commit in enumerate(unwound)}
    changed = False
    for commit in commits:
        if commit.identity not in known:
            unwound.append(commit)
            changed = True
        elif unwound[known[commit.identity]].commit != commit.commit:
            # jj rewrote the change since: name its latest version.
            unwound[known[commit.identity]] = commit
            changed = True
    if changed:
        top = commits[-1].commit
        if progress.unwound:
            # The ref keeps what the earlier resume unwound, so this one joins it.
            with contextlib.suppress(RevisionNotFoundError):
                top = join_commits([resolve_commit(INTERSYNC_COMMITS_REF, workspace_dir), top], _UNWOUND_MESSAGE,
                                   workspace_dir)
        set_ref(INTERSYNC_COMMITS_REF, top, workspace_dir)
    progress.unwound = unwound
    # Before the move: a rerun finds the same commits above the tip, where after it nothing would name them.
    write_sync_progress(progress, workspace_dir)
    backend.resume_at(at)
    return ok(f'Kept under {INTERSYNC_COMMITS_REF}; their changes are merged back at the end')


def _abort(progress: SyncProgress, state: SyncState, workspace_dir: str) -> None:
    """Replace the passes progress has left with the catch-up to state, uncommitted, and record them, so the resume
    that runs them, now or after an interruption, is the abort; none when no file moved since the last commit, as
    neither the interrupted pass's p4 sync nor a catch-up pass's had run.

    The first keeps the interrupted pass's lists, its modes as the pass saw them, which a later sorting reads against
    the recorded tip: every other file is at the last sync already, as each sync catches up to it first, so going back
    there moves only the files that pass changed."""
    interrupted = progress.passes[0].lists if progress.passes else None
    catch_up = catch_up_passes(
        state) if interrupted is not None or progress.uncommitted else []
    progress.passes = [ProgressPass(
        p.changelist, p.label, p.exact) for p in catch_up]
    if progress.passes:
        progress.passes[0].lists = interrupted
    progress.aborting = True
    write_sync_progress(progress, workspace_dir)


def _resume_sync_passes(progress: SyncProgress, settings: SyncSettings, workspace_dir: str, backend: Backend) -> None:
    """Run the passes progress has left, the interrupted one with its stored lists, then the end over every pass's
    lists, keeping progress on disk as they go."""
    left = len(progress.passes)
    run_job(f'Running the {plural(left, "pass", "passes")} left' if left else 'Running the end left',
            lambda: _resume_passes(progress, settings, workspace_dir, backend))


def _resume_passes(progress: SyncProgress, settings: SyncSettings, workspace_dir: str,
                   backend: Backend) -> Result[None]:
    recorder = ProgressRecorder(
        progress, workspace_dir, is_writable_mode(workspace_dir))
    pre_sync_commit = progress.pre_sync_commit
    with tempfile.TemporaryDirectory(prefix='git-p4son-sync-') as temp_root:
        ctx = SyncContext(workspace_dir, settings, pre_sync_commit, temp_root,
                          find_files_changed_outside_syncs(workspace_dir, pre_sync_commit), recorder)
        made = WritableSyncFileSet(
            changed=stage_again(progress.changed, ctx),
            ignored=local_paths(progress.ignored, workspace_dir),
            synced=local_paths(progress.synced, workspace_dir))
        merged_before = [(local_path(merged.path, workspace_dir), merged.outcome)
                         for merged in progress.merged]
        intersync_before = [(local_path(merged.path, workspace_dir), merged.outcome)
                            for merged in progress.intersync_merged]
        passes = [(_pass_of(p), p.subject) for p in progress.passes]
        resumed = progress.passes[0].lists if progress.passes else None
        intersync = _saved_changes(progress, workspace_dir)
        with ctx.ending():
            end_sync([made, *run_passes(passes, ctx, backend, resumed)],
                     ctx, merged_before, intersync, intersync_before)
    run_job("Removing the saved changes' ref",
            lambda: _delete_saved_ref(workspace_dir))
    return ctx.result()


def _delete_saved_ref(workspace_dir: str) -> Result[None]:
    delete_ref(INTERSYNC_REF, workspace_dir)
    return ok(INTERSYNC_REF)


def _check_no_plan_options(given: Sequence[str]) -> None:
    """Raise CommandError for the options given that make a sync's plan, which a resume runs as the interrupted sync
    made it, even ones that repeat it."""
    if given:
        them = 'it' if len(given) == 1 else 'them'
        raise CommandError(f'{", ".join(given)} would change the plan of the interrupted sync, which a resume runs as '
                           f'it was made. Run "{command()} sync" without {them} to finish the interrupted sync, '
                           f'or "{command()} sync --abort" without {them} to give it up.')


def _drop_stale_progress(progress: SyncProgress, workspace_dir: str, dry_run: bool) -> tuple[int, str]:
    """Remove the stale sync progress, leaving the sync branch and the files as the later syncs left them, and name the
    changes it saved, which only the intersync ref keeps then."""
    def drop() -> Result[None]:
        if not dry_run:
            remove_sync_progress(workspace_dir)
        saved = sorted(
            {file.path for save in progress.intersync for file in save.files})
        if not saved:
            return ok('The sync branch and the files stay as the later syncs left them')
        report(Items(f'Saved under {INTERSYNC_REF}', saved))
        return warn('The sync branch and the files stay as the later syncs left them; the changes above, made while '
                    f'the sync was interrupted, stay saved under {INTERSYNC_REF}, each as ours/<path>')
    run_job('The stale sync progress to remove' if dry_run else 'Removing the stale sync progress', drop)
    return 0, 'Would remove the stale sync progress' if dry_run else 'Removed the stale sync progress'


def resume_interrupted_sync(progress: SyncProgress, plan_options: Sequence[str] = (), *, abort: bool = False,
                            dry_run: bool = False, ignore_blocking_processes: bool = False,
                            rebase: bool = True) -> tuple[int, str]:
    """Finish the sync progress holds, or with abort give it up: refuse plan_options, the options given that make a
    plan, check where it left the sync branch and its files, run the pre-sync hooks, then the passes left and the
    end; the exit code and what it did."""
    _check_no_plan_options(plan_options)
    workspace_dir = workspace().dir
    backend = workspace().backend
    # [start] and the sync branch's shape are the backend's, as much a part of the plan as its passes.
    recorded = progress.start['backend']
    if recorded != backend.words.tool:
        raise CommandError(f'The interrupted sync ran with the {recorded} backend. Run "{command()} --backend '
                           f'{recorded} sync" to finish it, or "{command()} --backend {recorded} sync --abort" to give '
                           'it up.')
    subject = progress.passes[0].subject if progress.passes else None
    try:
        sync_revision = backend.resume_sync(
            progress.sync_branch, progress.tip, progress.start, subject)
        crash, unwind, stale = _sort_commits(progress, subject, backend)
        if stale:
            raise attach(StaleSyncProgress(), Items('Sync commits', stale))
    except StaleSyncProgress:
        if not abort:
            raise
        return _drop_stale_progress(progress, workspace_dir, dry_run)
    passes = progress.passes
    # The crash window's commit counts as made, so an abort goes back to it.
    abort_to = find_sync_state(
        workspace_dir, crash or progress.tip) if abort and passes else None
    if abort_to is not None:
        if abort_to.last_synced is None:
            raise CommandError('The interrupted sync is the workspace\'s first, so there is no synced changelist to '
                               f'go back to. Run "{command()} sync" to finish it.')
        title = f'Aborting the interrupted sync: back to {abort_to}'
        would, did = (f'Would abort the interrupted sync, back to {abort_to}',
                      f'Aborted the interrupted sync, back to {abort_to}')
    elif progress.aborting:
        back_to = find_sync_state(workspace_dir, progress.tip)
        title = f'Finishing the interrupted abort: back to {back_to}'
        would, did = (f'Would finish the interrupted abort, back to {back_to}',
                      f'Finished the interrupted abort, back to {back_to}')
    else:
        left = (f'{plural(len(passes), "changelist")} left, to CL {passes[-1].changelist}' if passes
                else 'only the merge-back is left')
        title = f'Resuming the interrupted sync: {left}'
        would, did = 'Would finish the interrupted sync', 'Finished the interrupted sync'
    run_job(title, lambda: ok(
        f'Started {progress.started:%Y-%m-%d %H:%M} UTC by git-p4son {progress.written_by}'))

    depot_root = progress.depot_root
    check_no_blocking_processes(workspace_dir, ignore_blocking_processes)
    check_p4_workspace_clean(depot_root, workspace_dir, sync_revision)
    # The client spec's line endings and clobber option, with the depot root as the interrupted sync planned it.
    settings = dataclasses.replace(sync_settings(
        workspace_dir), depot_root=depot_root)
    # A crash window's abort goes back over no pass's files, as the pass counts as made.
    put = _sort_files(progress, backend, settings.clobber_mode, workspace_dir, crashed=crash is not None,
                      aborting=(abort_to is not None or progress.aborting) and crash is None)
    if dry_run:
        _put_right(put, progress.tip, workspace_dir, dry_run=True)
        run_job('Where sync returns to', lambda: ok(
            backend.returns_to() or f'Stays on {progress.sync_branch}'))
        return 0, would

    last_synced = find_sync_state(
        workspace_dir, progress.pre_sync_commit).last_synced
    run_pre_sync_hooks(last_synced, depot_root,
                       workspace_dir, backend.words.tool)

    def run() -> SyncState:
        # The sync branch moves before the records: jj's next resume takes a bookmark on the pass's commit, not one
        # behind it.
        at = crash or progress.tip
        if unwind:
            _unwind(progress, unwind, at, backend,
                    workspace_dir, plural(len(unwind), 'commit'))
        else:
            def put_at_tip() -> Result[None]:
                backend.resume_at(at)
                return ok(at[:12])
            run_job(
                f"Putting {progress.sync_branch} at the interrupted sync's tip", put_at_tip)
        if crash:
            _take_crash_commit(progress, crash, workspace_dir)
        _save_intersync(put.intersync, progress, workspace_dir)
        _put_right(put, progress.tip, workspace_dir)
        _record_put_right(progress, put.ignore, workspace_dir)
        _complete_saves(progress, workspace_dir)
        if abort_to is not None:
            _abort(progress, abort_to, workspace_dir)
        _resume_sync_passes(progress, settings, workspace_dir, backend)
        if progress.unwound:
            unwound = progress.unwound

            def review() -> Result[None]:
                report(_unwound('Unwound', unwound))
                return warn(f'{plural(len(unwound), "commit")} unwound, merged back as changes to review')
            run_job('The commits unwound, now changes to review', review)
        return find_sync_state(workspace_dir, 'HEAD')

    return finish_on_branch(OnSyncBranch(rebase), depot_root, last_synced, run), did
