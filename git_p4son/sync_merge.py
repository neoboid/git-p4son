"""Saving local changes to the files a sync overwrites, and merging them back afterwards."""

import dataclasses
import os
import re
from collections.abc import Callable, Sequence, Set as AbstractSet
from dataclasses import dataclass, field

from .common import RunError, normalize_workspace_path, workspace_path
from .git import (
    find_base_commits, get_blob_oids, get_files_at_commits, get_tracked_files,
    merge_file,
)
from .jobs import Result, job, ok, report, run_job, show, warn
from .log import log, plural
from .report import Items
from .perforce import (
    ClobberMode,
    P4SyncPreviewFile,
    is_always_writable_file_type,
    is_binary_file_type,
    p4_head_types,
)
from .writable import is_user_writable, make_read_only, make_writable

_MERGE_LABELS = ('Perforce', 'base', 'local')
_CONFLICT_MARKER_LF = re.compile(
    rb'^(<{7} ' + re.escape(_MERGE_LABELS[0].encode()) + rb'|={7}|>{7} '
    + re.escape(_MERGE_LABELS[2].encode()) + rb')\n', re.MULTILINE)
# Told each file's path and the outcome it is reported under, once it is merged back.
OnMerged = Callable[[str, str | None], None]


@dataclass
class ChangedFile:
    """A writable file to merge after sync; a None staged path means git had no version."""
    filepath: str
    base_commit: str | None
    ours_path: str | None
    base_path: str | None
    is_binary: bool = False
    added_both: bool = False


@dataclass(frozen=True)
class ChangedFileRef:
    """A local change to stage: filepath at the pre-sync commit, and at base_commit; added_both means p4 adds it over
    local content."""
    filepath: str
    base_commit: str | None
    is_binary: bool = False
    added_both: bool = False


@dataclass
class WritableSyncFileSet:
    """Writable files found during sync preview, classified."""
    changed: list[ChangedFile] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    always_writable: list[str] = field(default_factory=list)
    # Every file the preview said p4 would update, writable or not.
    synced: list[str] = field(default_factory=list)


def _stage_temp_content(temp_root: str, rel_path: str, suffix: str,
                        content: bytes) -> str:
    """Write content to temp_root/rel_path + suffix and return that path."""
    rel_norm = rel_path.replace('\\', '/')
    temp_path = os.path.join(temp_root, rel_norm + suffix)
    os.makedirs(os.path.dirname(temp_path), exist_ok=True)
    with open(temp_path, 'wb') as f:
        f.write(content)
    return temp_path


def _to_crlf(content: bytes) -> bytes:
    """Convert content to CRLF line endings without doubling existing \\r."""
    return content.replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')


def _workspace_endings(content: bytes | None, uses_crlf: bool, binary: bool) -> bytes | None:
    """content, as git holds it, in the workspace's line endings; binary content as it is."""
    return _to_crlf(content) if content is not None and uses_crlf and not binary else content


def _holds_nul(*contents: bytes | None) -> bool:
    """Whether any of contents holds a NUL byte, as content git takes for binary does, such as UTF-16."""
    return any(b'\0' in content for content in contents if content)


def _write_file(filepath: str, content: bytes) -> None:
    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    make_writable([filepath])
    with open(filepath, 'wb') as f:
        f.write(content)


def _stage_changed_file(ref: ChangedFileRef, rel_path: str,
                        ours: bytes | None, base: bytes | None,
                        temp_root: str, uses_crlf: bool) -> ChangedFile:
    """Stage HEAD and baseline content of a changed file, text in the workspace line ending."""
    binary = ref.is_binary or _holds_nul(ours, base)
    ours = _workspace_endings(ours, uses_crlf, binary)
    base = _workspace_endings(base, uses_crlf, binary)

    ours_path = (_stage_temp_content(temp_root, rel_path, '.ours', ours)
                 if ours is not None else None)
    base_path = (_stage_temp_content(temp_root, rel_path, '.base', base)
                 if base is not None else None)
    return ChangedFile(filepath=ref.filepath, base_commit=ref.base_commit,
                       ours_path=ours_path, base_path=base_path,
                       is_binary=binary, added_both=ref.added_both)


def stage_changed_files(refs: list[ChangedFileRef], pre_sync_head_commit: str, workspace_dir: str, temp_root: str,
                        uses_crlf: bool) -> list[ChangedFile]:
    """Stage each local change's content at pre_sync_head_commit and at its base commit, for the merge-back."""
    rel_paths = {ref.filepath: os.path.relpath(ref.filepath, workspace_dir)
                 for ref in refs}
    queries = []
    for ref in refs:
        queries.append((pre_sync_head_commit, rel_paths[ref.filepath]))
        if ref.base_commit is not None:
            queries.append((ref.base_commit, rel_paths[ref.filepath]))
    contents = get_files_at_commits(queries, workspace_dir)
    staged = []
    for ref in refs:
        rel = rel_paths[ref.filepath]
        ours = contents[(pre_sync_head_commit, rel)]
        base = None if ref.base_commit is None else contents.get(
            (ref.base_commit, rel))
        staged.append(_stage_changed_file(
            ref, rel, ours, base, temp_root, uses_crlf))
    return staged


def _paths(label: str, files: Sequence[str], workspace_dir: str) -> Items:
    return Items(label, [workspace_path(f, workspace_dir) for f in files])


def _prepare_summary(result: WritableSyncFileSet, workspace_dir: str, clobber_mode: ClobberMode,
                     unchanged_count: int = 0) -> None:
    """Show what the writable-file classification found: the files to merge, and those p4 won't sync."""
    run_job('Sync preparation', lambda: _summary(
        result, workspace_dir, clobber_mode, unchanged_count))


def _summary(result: WritableSyncFileSet, workspace_dir: str, clobber_mode: ClobberMode,
             unchanged_count: int) -> Result[None]:
    found = []
    if unchanged_count:
        found.append(f'{unchanged_count} writable {"file" if unchanged_count == 1 else "files"} unchanged, '
                     'skipping merge')
    if result.always_writable:
        found.append(f'{plural(len(result.always_writable), "git-ignored file is", "git-ignored files are")} '
                     'always writable (+w), p4 syncs them normally')
    changed = [cf.filepath for cf in result.changed]
    if changed:
        label = f'{plural(len(changed), "file has", "files have")} local changes, will merge after sync'
        show(_paths(label, changed, workspace_dir))
        found.append(label)
    if result.ignored:
        outcome = ('will be overwritten by p4 (clobber is enabled on the workspace)'
                   if clobber_mode is ClobberMode.CLOBBER else 'will not be synced')
        label = (f'{plural(len(result.ignored), "git-ignored writable file", "git-ignored writable files")} '
                 f'{outcome}')
        show(_paths(label, result.ignored, workspace_dir))
        found.append(label)
    # A plan, not a problem: the merge and the files not synced are reported, and warned of, once they are done.
    return ok('; '.join(found) or 'Nothing to merge')


def prepare_writable_files(preview_files: list[P4SyncPreviewFile],
                           workspace_dir: str,
                           pre_sync_head_commit: str,
                           temp_root: str,
                           uses_crlf: bool,
                           clobber_mode: ClobberMode,
                           changed_locally: AbstractSet[str] = frozenset()
                           ) -> WritableSyncFileSet:
    """Classify the preview's writable files and stage the modified ones for post-sync merge.

    changed_locally holds the repo-relative paths commits other than syncs changed, checked whatever their write bit."""
    result = WritableSyncFileSet()
    writable, added_upstream = _detect_writable(
        preview_files, workspace_dir, changed_locally)
    if not writable:
        return result
    tracked, result.ignored = _split_tracked(writable, workspace_dir)
    if result.ignored:
        result.always_writable, result.ignored = _check_always_writable(result.ignored, added_upstream,
                                                                        workspace_dir)
    if not tracked:
        _prepare_summary(result, workspace_dir, clobber_mode)
        return result
    metas, unchanged_count = _detect_modified(tracked, added_upstream, pre_sync_head_commit, workspace_dir,
                                              clobber_mode)
    # Pass 2: file types of the changed files. Pass 3: stage their content.
    if metas:
        binary = _find_file_types(metas, workspace_dir)
        result.changed = _stage_for_merge(
            metas, binary, pre_sync_head_commit, workspace_dir, temp_root, uses_crlf)
    _prepare_summary(result, workspace_dir, clobber_mode, unchanged_count)
    return result


@job('Detecting writable files')
def _detect_writable(preview_files: list[P4SyncPreviewFile], workspace_dir: str,
                     changed_locally: AbstractSet[str]) -> Result[tuple[list[str], set[str]]]:
    """The preview's files that are writable or changed locally, and those of them p4 adds."""
    writable = []
    added_upstream = set()
    for entry in preview_files:
        if (is_user_writable(entry.filepath) or changed_locally
                and normalize_workspace_path(entry.filepath, workspace_dir) in changed_locally):
            writable.append(entry.filepath)
            if entry.mode == 'add':
                added_upstream.add(entry.filepath)
    return ok(f'{len(writable)} of {plural(len(preview_files), "file")} writable or changed locally',
              (writable, added_upstream))


@job('Splitting writable files into tracked and ignored')
def _split_tracked(writable: list[str], workspace_dir: str) -> Result[tuple[list[str], list[str]]]:
    # Split on tracking, not ignore patterns: a tracked file matching .gitignore must still sync.
    tracked_set = get_tracked_files(writable, workspace_dir)
    tracked = [f for f in writable if f in tracked_set]
    ignored = [f for f in writable if f not in tracked_set]
    return ok(f'{len(tracked)} tracked, {len(ignored)} ignored', (tracked, ignored))


@job('Checking ignored files for the +w (always writable) type')
def _check_always_writable(ignored: list[str], added_upstream: set[str],
                           workspace_dir: str) -> Result[tuple[list[str], list[str]]]:
    """The ignored files p4 updates though writable, and the rest."""
    ignored_types = p4_head_types(ignored, workspace_dir)
    always_writable = []
    rest = []
    for f in ignored:
        head_type = ignored_types.get(f)
        # p4 updates a +w file it has, writable or not, but adds none over a writable file on disk.
        if head_type and is_always_writable_file_type(head_type) and f not in added_upstream:
            always_writable.append(f)
        else:
            rest.append(f)
    return ok(f'{len(always_writable)} always writable (+w)', (always_writable, rest))


@job('Detecting modified tracked writable files')
def _detect_modified(tracked: list[str], added_upstream: set[str], pre_sync_head_commit: str, workspace_dir: str,
                     clobber_mode: ClobberMode) -> Result[tuple[list[ChangedFileRef], int]]:
    """The tracked writable files with local changes, by comparing blob OIDs in batched git calls, and how many
    are unchanged."""
    if clobber_mode is ClobberMode.NOCLOBBER:
        # noclobber refuses any writable file; the merge restores the modified ones.
        make_read_only(tracked)

    rel_paths = {f: os.path.relpath(f, workspace_dir) for f in tracked}
    candidates = [f for f in tracked if f not in added_upstream]
    base_commits = find_base_commits(
        [rel_paths[f] for f in candidates], pre_sync_head_commit,
        workspace_dir)

    oid_queries = []
    for f in candidates:
        base = base_commits.get(rel_paths[f])
        if base != pre_sync_head_commit:
            oid_queries.append((pre_sync_head_commit, rel_paths[f]))
            if base is not None:
                oid_queries.append((base, rel_paths[f]))
    oids = get_blob_oids(oid_queries, workspace_dir)

    unchanged_count = 0
    metas: list[ChangedFileRef] = []
    for f in tracked:
        if f in added_upstream:
            # p4 adds a file the client never had: always merge, against an empty base.
            metas.append(ChangedFileRef(
                filepath=f, base_commit=None, added_both=True))
            continue

        # The workspace is clean, so HEAD content is the on-disk content.
        rel = rel_paths[f]
        base = base_commits.get(rel)
        if base == pre_sync_head_commit:
            unchanged_count += 1
            continue
        if base is not None:
            ours_oid = oids.get((pre_sync_head_commit, rel))
            if ours_oid is not None and ours_oid == oids.get((base, rel)):
                unchanged_count += 1
                continue
        elif oids.get((pre_sync_head_commit, rel)) is None:
            # Every local change is in the pre-sync commit: a file it lacks is one an earlier pass of this sync added.
            unchanged_count += 1
            continue

        metas.append(ChangedFileRef(filepath=f, base_commit=base))
    return ok(f'{len(metas)} changed, {unchanged_count} unchanged', (metas, unchanged_count))


@job('Finding file types (text/binary)')
def _find_file_types(metas: list[ChangedFileRef], workspace_dir: str) -> Result[set[str]]:
    """The changed files Perforce types as binary."""
    head_types = p4_head_types([m.filepath for m in metas], workspace_dir)
    binary = {m.filepath for m in metas if is_binary_file_type(
        head_types.get(m.filepath) or '')}
    return ok(f'{len(metas) - len(binary)} text, {len(binary)} binary', binary)


@job('Staging tracked changed files for post-sync merge')
def _stage_for_merge(metas: list[ChangedFileRef], binary: set[str], pre_sync_head_commit: str, workspace_dir: str,
                     temp_root: str, uses_crlf: bool) -> Result[list[ChangedFile]]:
    staged = stage_changed_files(
        [dataclasses.replace(m, is_binary=m.filepath in binary)
         for m in metas],
        pre_sync_head_commit, workspace_dir, temp_root, uses_crlf)
    return ok(f'{plural(len(metas), "file")} staged', staged)


def _empty_base(temp_root: str) -> str:
    """A shared empty file, the base when no baseline commit exists."""
    path = os.path.join(temp_root, '.empty_base')
    if not os.path.exists(path):
        open(path, 'wb').close()
    return path


def _merged_or_refused(filepath: str, base_path: str, ours_path: str,
                       uses_crlf: bool) -> tuple[bool, bytes] | None:
    """merge_file's result, or None where git refuses the merge, with git's reason logged."""
    try:
        clean, merged = merge_file(
            filepath, base_path, ours_path, _MERGE_LABELS)
    except RunError as error:
        for line in error.stderr:
            log.info(line)
        return None
    if uses_crlf and not clean:
        # git writes its conflict markers with LF unless all three versions use CRLF, as an empty base doesn't.
        merged = _CONFLICT_MARKER_LF.sub(rb'\1\r\n', merged)
    return clean, merged


def _merge_back(cf: ChangedFile, workspace_dir: str, temp_root: str, uses_crlf: bool) -> str | None:
    """Merge cf's local change back into the workspace; the outcome it is reported under, None for none."""
    filepath = cf.filepath
    log.info(
        f'{workspace_path(filepath, workspace_dir)}: base = {cf.base_commit or "(none)"}')

    # Deleted upstream: let the delete stand, local edits stay in git history.
    if not os.path.exists(filepath):
        return 'deleted-upstream' if cf.ours_path is not None else None

    if cf.ours_path is None:
        return 'deleted-locally'

    result = None if cf.is_binary else _merged_or_refused(
        filepath, cf.base_path or _empty_base(temp_root), cf.ours_path, uses_crlf)
    if result is None:
        with open(cf.ours_path, 'rb') as f:
            _write_file(filepath, f.read())
        return 'binary' if cf.is_binary else 'unmerged'
    clean, merged = result
    _write_file(filepath, merged)

    if clean:
        return 'clean'
    return 'added-both' if cf.added_both else 'conflicts'


def merge_changed_files(changed_files: list[ChangedFile], workspace_dir: str, temp_root: str, uses_crlf: bool,
                        on_merged: OnMerged | None = None,
                        merged_before: list[tuple[str, str]] | None = None) -> None:
    """Merge local changes back into the workspace after syncing, calling on_merged with each file's path and the
    outcome it is reported under after it.

    merged_before holds the (path, outcome) of files an interrupted run merged back, reported with these."""
    if not changed_files and not merged_before:
        return

    def merge() -> Result[None]:
        merged: list[tuple[str, str | None]] = [*(merged_before or [])]
        for cf in changed_files:
            outcome = _merge_back(cf, workspace_dir, temp_root, uses_crlf)
            merged.append((cf.filepath, outcome))
            if on_merged is not None:
                on_merged(cf.filepath, outcome)
        return _report_outcomes(_by_outcome(merged, workspace_dir), workspace_dir)
    run_job('Merging local changes', merge)


def _by_outcome(merged: Sequence[tuple[str, str | None]], workspace_dir: str) -> dict[str | None, list[str]]:
    """The merged files under their outcomes, each file once: under its last outcome that leaves something to look at,
    else its last, as a later clean merge carries an earlier one's conflict markers along."""
    quiet = ('clean', None)
    last: dict[str, tuple[str, str | None]] = {}
    for path, outcome in merged:
        key = workspace_path(path, workspace_dir)
        if outcome not in quiet or key not in last or last[key][1] in quiet:
            last[key] = (last[key][0] if key in last else path, outcome)
    outcomes: dict[str | None, list[str]] = {}
    for path, outcome in last.values():
        outcomes.setdefault(outcome, []).append(path)
    return outcomes


# Each merge-back outcome, with how its files are logged: at warning unless clean, under a count and a sentence.
_OUTCOMES = {
    'clean': ('file', 'files', 'merged successfully'),
    'conflicts': ('file', 'files', 'merged with conflicts'),
    'added-both': ('file was', 'files were',
                   'added both locally and in Perforce - no common baseline, conflict markers show both full versions'),
    'binary': ('binary file has', 'binary files have', 'local changes, local version restored'),
    'unmerged': ('file', 'files', 'could not be merged by git, local version restored'),
    'deleted-upstream': ('file', 'files',
                         'deleted in Perforce but modified locally, local edits available via git history'),
    'deleted-locally': ('file', 'files', 'deleted locally but modified in Perforce'),
    'restored': ('file', 'files', 'deleted in Perforce but changed while the sync was interrupted, that version '
                 'restored'),
    'deleted-changed': ('file', 'files', 'deleted while the sync was interrupted but changed since, kept'),
}


def _report_outcomes(outcomes: dict[str | None, list[str]], workspace_dir: str) -> Result[None]:
    """Show the merged files under their outcomes, those to look at again in the run's report, and end with what to
    do next."""
    for outcome, (singular, plural_noun, text) in _OUTCOMES.items():
        files = outcomes.get(outcome, [])
        if files:
            (show if outcome == 'clean' else report)(
                _paths(f'{plural(len(files), singular, plural_noun)} {text}', files, workspace_dir))
    if not any(outcomes.get(outcome) for outcome in _OUTCOMES):
        return ok('Nothing to merge')
    if outcomes.get('conflicts') or outcomes.get('added-both'):
        return warn('Manually review changes, resolve conflicts and commit when ready')
    return warn('Manually review changes and commit when ready')


@dataclass(frozen=True)
class IntersyncChange:
    """A change made while a sync was interrupted: filepath as the user left it (ours) and what they edited (base),
    in git's line endings, None where there was no file."""
    filepath: str
    ours: bytes | None
    base: bytes | None


def _read(filepath: str) -> bytes | None:
    try:
        with open(filepath, 'rb') as f:
            return f.read()
    except FileNotFoundError:
        return None


def _merge_intersync(change: IntersyncChange, workspace_dir: str, temp_root: str, uses_crlf: bool) -> str | None:
    """Apply change onto the file as it now stands; the outcome it is reported under, None for no change."""
    # Sniffed, as a file the user added has no Perforce file type to tell.
    binary = _holds_nul(change.ours, change.base)
    ours = _workspace_endings(change.ours, uses_crlf, binary)
    base = _workspace_endings(change.base, uses_crlf, binary)
    if ours == base:
        return None
    filepath = change.filepath
    current = _read(filepath)
    if ours is None:
        if current is None:
            return 'clean'
        if current != base:
            return 'deleted-changed'
        make_writable([filepath])
        os.remove(filepath)
        return 'clean'
    if current is None:
        _write_file(filepath, ours)
        return 'clean' if base is None else 'restored'
    result = None
    if not binary:
        rel_path = os.path.relpath(filepath, workspace_dir)
        ours_path = _stage_temp_content(
            temp_root, rel_path, '.intersync.ours', ours)
        base_path = (_empty_base(temp_root) if base is None
                     else _stage_temp_content(temp_root, rel_path, '.intersync.base', base))
        result = _merged_or_refused(filepath, base_path, ours_path, uses_crlf)
    if result is None:
        _write_file(filepath, ours)
        return 'binary' if binary else 'unmerged'
    clean, merged = result
    _write_file(filepath, merged)
    return 'clean' if clean else 'conflicts'


def merge_intersync_changes(changes: Sequence[IntersyncChange], workspace_dir: str, temp_root: str, uses_crlf: bool,
                            on_merged: OnMerged, merged_before: list[tuple[str, str]] | None = None) -> None:
    """Merge the changes made while a sync was interrupted back onto the files as they now stand, in order, calling
    on_merged with each file's path after it.

    merged_before holds the (path, outcome) of the changes an interrupted run merged back, reported with these."""
    if not changes and not merged_before:
        return

    def merge() -> Result[None]:
        merged: list[tuple[str, str | None]] = [*(merged_before or [])]
        for change in changes:
            outcome = _merge_intersync(
                change, workspace_dir, temp_root, uses_crlf)
            merged.append((change.filepath, outcome))
            on_merged(change.filepath, outcome)
        return _report_outcomes(_by_outcome(merged, workspace_dir), workspace_dir)
    run_job('Merging the changes made while the sync was interrupted', merge)


def report_not_synced(preps: list[WritableSyncFileSet],
                      clobber_mode: ClobberMode, workspace_dir: str) -> None:
    """Log the git-ignored writable files p4 refused or overwrote."""
    files = sorted({f for p in preps for f in p.ignored})
    if not files:
        return
    if clobber_mode is ClobberMode.CLOBBER:
        heading, outcome = 'Git-ignored writable files overwritten by p4 (clobber enabled)', 'overwritten'
    else:
        heading, outcome = 'Files not synced (git-ignored and writable)', 'not synced'

    def body() -> Result[None]:
        report(
            _paths(f'{outcome[0].upper()}{outcome[1:]}', files, workspace_dir))
        return warn(f'{plural(len(files), "file")} {outcome}')
    run_job(heading, body)
