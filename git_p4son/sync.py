"""The sync command: plans a sync from its arguments, or hands an interrupted one to its resume, and runs it."""

import argparse
from collections.abc import Sequence
from dataclasses import dataclass, replace

from .common import CommandError
from .git import SyncState
from .hooks import check_hooks
from .jobs import Job, Result, job, ok, run_job, warn, workspace
from .log import log, plural
from .report import Table
from .sync_progress import read_sync_progress
from .sync_targets import default_sync_target, resolve_sync_target
from .sync_split_users import canonical_split_users, get_split_users, resolve_split_users
from .perforce import get_latest_changelist, get_latest_changes, get_user_changes
from .sync_passes import (
    catch_up_passes, check_p4_workspace_clean, find_sync_state, LAST_SYNCED_LABEL, OnSyncBranch, run_sync_passes,
    sync_on_branch, sync_preflight, sync_result, sync_settings, SyncPass, SyncSettings,
)
from .sync_resume import resume_interrupted_sync


_SPLIT_LABEL = 'split'
_SPECIFIED_LABEL = 'specified'


def _check_increasing(changelists: list[tuple[int, str]]) -> None:
    """Raise CommandError unless the changelists, each with how the error names it, are strictly increasing."""
    for (prev, prev_named), (curr, curr_named) in zip(changelists, changelists[1:]):
        if curr <= prev:
            raise CommandError('Changelists must be strictly increasing, '
                               f'got {prev_named} then {curr_named}')


def build_sync_targets(splits: list[tuple[int, int]], last_synced: int, required: list[int]) -> list[int]:
    """Build the sync sequence that gives each split changelist a commit of its own.

    splits pairs each changelist with the one submitted to the depot root just before it, or 0 for none, which is
    synced first when newer than last_synced."""
    targets = set(required)
    for change, before in splits:
        targets.add(change)
        if before > last_synced:
            targets.add(before)
    return sorted(targets)


def _collect_split_users(extra: Sequence[str], no_split: bool, workspace_dir: str) -> list[str]:
    """Return the configured split users (unless no_split) followed by the extra ones.

    Raises CommandError if an extra user is unknown.
    """
    checked = canonical_split_users(
        list(extra), workspace_dir) if extra else []
    configured = [] if no_split else get_split_users(workspace_dir)
    return configured + checked


def _should_split(split_users: list[str], last_synced: int | None,
                  targets: list[tuple[int, str]]) -> bool:
    """Whether to split out the split users' changelists before the targets."""
    if not split_users or not targets:
        return False
    if not last_synced:
        log.warning('Not splitting out changelists: '
                    'no previous sync to start from')
        return False
    if targets[0][0] < last_synced:
        log.warning('Not splitting out changelists: '
                    'syncing to an older changelist')
        return False
    return True


def _split_targets(targets: list[tuple[int, str]], users: list[str],
                   last_synced: int, depot_root: str,
                   workspace_dir: str) -> list[tuple[int, str]]:
    """Add the targets that give each of users' changelists its own commit."""
    upper = targets[-1][0]

    def find_candidates() -> Result[dict[int, str]]:
        found = {change: user for user in users
                 for change in get_user_changes(user, last_synced, upper, workspace_dir)
                 if change > last_synced}
        return ok(plural(len(found), 'changelist'), found)
    candidates = run_job(
        f'Finding split users\' changelists in CL {last_synced}..{upper}', find_candidates)

    def find_splits() -> Result[list[tuple[int, int]]]:
        changes = sorted(candidates)
        found = []
        for change, latest in zip(changes, get_latest_changes(
                depot_root, [f'@{change}' for change in changes], 2, workspace_dir)):
            # A changelist that touched nothing under the depot root isn't the newest there.
            if not latest or latest[0] != change:
                continue
            found.append((change, latest[1] if len(latest) > 1 else 0))
        if not found:
            return ok('None found', found)
        return ok(f'{plural(len(found), "changelist")} to split out', found,
                  report=[Table('Split out', [[f'CL {change}', candidates[change]] for change, _ in found])])
    splits = run_job(
        'Finding changelists to split into their own commits', find_splits)

    labels = dict(targets)
    return [(cl, labels.get(cl, _SPLIT_LABEL))
            for cl in build_sync_targets(splits, last_synced, list(labels))]


@job('Finding latest changelist')
def _latest_target(depot_root: str, workspace_dir: str) -> Result[tuple[int, str]]:
    """Look up the latest submitted changelist as a sync target."""
    latest = get_latest_changelist(depot_root, workspace_dir)
    return ok(f'CL {latest}', (latest, 'latest'), changelist=latest)


def _resolve_sync_targets(
        raw: list[str], last_synced: int | None, depot_root: str,
        workspace_dir: str, allow_backwards: bool) -> list[tuple[int, str]]:
    """Resolve the ordered (changelist, label) targets a sync will visit, as given; raises CommandError for invalid
    arguments."""
    lowered = [c.lower() for c in raw]

    if 'head' in lowered and lowered.index('head') != len(lowered) - 1:
        raise CommandError('The "head" keyword must come last')

    targets = []
    resolved: dict[str, int] = {}
    for c in raw or [default_sync_target(workspace_dir) or 'head']:
        name = c.lower()
        if name == 'head':
            targets.append(_latest_target(depot_root, workspace_dir))
            continue
        try:
            targets.append((int(c), _SPECIFIED_LABEL))
        except ValueError:
            if name not in resolved:
                resolved[name] = resolve_sync_target(
                    c, last_synced, depot_root, workspace_dir)
            targets.append((resolved[name], name))
    return targets


@job('Checking sync targets')
def _check_targets(targets: list[tuple[int, str]], state: SyncState, split_users: list[str],
                   allow_backwards: bool) -> Result[tuple[list[tuple[int, str]], bool]]:
    """The targets left to visit, without the one already synced, and whether to split out the split users'
    changelists before them; raises CommandError for targets out of order, or backwards without allow_backwards."""
    _check_increasing([(cl, str(cl) if label == _SPECIFIED_LABEL else f'{cl} ({label})')
                      for cl, label in targets])
    numbers = [cl for cl, _ in targets]
    last_synced = state.last_synced

    if last_synced and numbers[0] < last_synced:
        if not allow_backwards:
            raise CommandError(
                f'Cannot sync to CL {numbers[0]} '
                f'(currently at CL {last_synced}) without --allow-backwards')
        log.warning(
            f'Syncing to older CL {numbers[0]} '
            f'(currently at CL {last_synced})')

    if last_synced in numbers:
        log.warning(f'Skipping CL {last_synced} (already synced)')
        targets = [(cl, lbl) for cl, lbl in targets
                   if cl != last_synced]
    if not targets:
        return ok(f'Already at {state}, nothing to sync', (targets, False))

    final = targets[-1][0]
    taken_back = [
        changelist for changelist in state.cherry_picks if changelist > final]
    if taken_back:
        log.warning(f'Syncing to CL {final} takes back the cherry-picks of CL '
                    f'{", ".join(map(str, taken_back))}')
    split = _should_split(split_users, last_synced, targets)
    return ok(f'To CL {final}', (targets, split), changelist=final)


@dataclass
class _SyncPlan:
    """A resolved sync: the targets to visit after the catch-up pass to last_synced."""
    settings: SyncSettings
    state: SyncState
    targets: list[tuple[int, str]]
    # Re-sync only the state, the cherry-picks included; targets is empty.
    resync_last_synced: bool
    split_users: list[str]
    split: bool

    @property
    def last_synced(self) -> int | None:
        return self.state.last_synced


def _check_changelist_args(changelists: Sequence[str]) -> None:
    """Raise CommandError for changelist arguments no plan could take, before anything is checked or asked."""
    lowered = [c.lower() for c in changelists]
    if 'last-synced' in lowered and lowered != ['last-synced']:
        raise CommandError('The "last-synced" keyword cannot be combined '
                           'with other changelists')


def _plan_sync(options: 'SyncJob', sync_revision: str) -> _SyncPlan | None:
    """Resolve what to sync from the arguments and the sync branch at sync_revision, or None when already synced.

    Raises CommandError for an invalid argument.
    """
    workspace_dir = workspace().dir

    settings = sync_settings(workspace_dir)
    depot_root = settings.depot_root
    state = find_sync_state(workspace_dir, sync_revision)
    last_synced = state.last_synced

    split_users = _collect_split_users(
        options.split_users, options.no_split, workspace_dir)

    lowered = [c.lower() for c in options.changelists]

    # "last-synced" re-syncs the current changelist: no targets, only the catch-up pass.
    resync_last_synced = 'last-synced' in lowered
    if resync_last_synced:
        if not last_synced:
            raise CommandError(
                'No previous sync found, cannot use "last-synced"')
        targets: list[tuple[int, str]] = []
        split = False
    else:
        targets, split = _check_targets(_resolve_sync_targets(
            list(options.changelists), last_synced, depot_root, workspace_dir, options.allow_backwards),
            state, split_users, options.allow_backwards)
        if not targets:
            return None
    return _SyncPlan(
        settings=settings, state=state, targets=targets,
        resync_last_synced=resync_last_synced, split_users=split_users, split=split)


def _add_split_targets(plan: _SyncPlan, workspace_dir: str) -> None:
    """Add the targets that give each split user's changelist a commit of its own, when plan splits."""
    # _should_split only splits after a sync, so last_synced is set.
    if plan.split and plan.last_synced is not None:
        users = run_job('Finding split users', lambda: _users(
            plan.split_users, workspace_dir))
        plan.targets = _split_targets(plan.targets, users, plan.last_synced,
                                      plan.settings.depot_root, workspace_dir)


def _users(split_users: list[str], workspace_dir: str) -> Result[list[str]]:
    users = resolve_split_users(split_users, workspace_dir)
    return ok(', '.join(users), users)


@job('Sync sequence')
def _log_sequence(plan: _SyncPlan) -> Result[None]:
    if plan.resync_last_synced:
        return ok(f'{plan.last_synced} ({LAST_SYNCED_LABEL})')
    return ok(' '.join(str(cl) for cl, _ in plan.targets), targets=[cl for cl, _ in plan.targets])


def sync_command(args: argparse.Namespace) -> int:
    """Execute the sync command."""
    return SyncJob.from_args(args)()


@dataclass(frozen=True)
class SyncJob(Job[int]):
    """The sync command as a job of its options: plan the sync, or finish an interrupted one, and run it; the exit
    code.

    changelists are the targets as given, numbers or names; force is the deprecated spelling of allow_backwards."""
    changelists: tuple[str, ...] = ()
    branch: str | None = None
    split_users: tuple[str, ...] = ()
    no_split: bool = False
    allow_backwards: bool = False
    force: bool = False
    abort: bool = False
    dry_run: bool = False
    ignore_blocking_processes: bool = False
    rebase: bool = True

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> 'SyncJob':
        return cls(tuple(args.changelist), args.branch, tuple(args.split_user or ()), args.no_split,
                   args.allow_backwards, args.force, args.abort, args.dry_run, args.ignore_blocking_processes,
                   not args.no_rebase)

    @property
    def title(self) -> str:
        return f'Sync to {" ".join(self.changelists)}' if self.changelists else 'Sync'

    def plan_options(self) -> list[str]:
        """The options given that make a sync's plan, as typed."""
        return [option for option, given in (
            (' '.join(self.changelists),
             self.changelists), ('--branch', self.branch is not None),
            ('-u', self.split_users), ('--no-split', self.no_split),
            ('--allow-backwards', self.allow_backwards), ('--force', self.force)) if given]

    def on_branch(self) -> OnSyncBranch:
        return OnSyncBranch(self.rebase)

    def run(self) -> Result[int]:
        workspace_dir = workspace().dir
        check_hooks(workspace_dir)
        progress = read_sync_progress(workspace_dir)
        if progress is None and self.abort:
            raise CommandError('There is no interrupted sync to abort.')
        if progress is not None:
            code = resume_interrupted_sync(progress, self.plan_options(), abort=self.abort, dry_run=self.dry_run,
                                           ignore_blocking_processes=self.ignore_blocking_processes,
                                           rebase=self.rebase)
            return sync_result(code, 'Finished the interrupted sync')
        options = self
        if self.force:
            log.warning('--force is deprecated, use --allow-backwards instead')
            options = replace(self, allow_backwards=True, force=False)
        _check_changelist_args(options.changelists)
        backend = workspace().backend
        sync_revision = backend.prepare_sync(options.branch)
        # Before the first p4 command, so a workspace it refuses anyway costs no server round, nor a login.
        sync_preflight(
            workspace_dir, options.ignore_blocking_processes, backend)
        plan = _plan_sync(options, sync_revision)
        if plan is None:
            return ok('Nothing to sync', 0)
        check_p4_workspace_clean(plan.settings.depot_root,
                                 workspace_dir, sync_revision)
        if options.dry_run:
            _add_split_targets(plan, workspace_dir)
            _log_sequence(plan)
            return ok(f'Would sync to CL {plan.targets[-1][0]}' if plan.targets else
                      f'Would sync {LAST_SYNCED_LABEL} again', 0)
        ended: list[SyncState] = []
        code = _sync(options, plan, sync_revision, ended)
        return sync_result(code, f'Synced to {ended[0]}' if ended else 'Synced')


def _sync(options: SyncJob, plan: _SyncPlan, sync_revision: str, ended: list[SyncState]) -> int:
    """Run plan on the sync branch; the exit code, with the state it ended at in ended."""
    workspace_dir = workspace().dir
    backend = workspace().backend

    def split() -> None:
        _add_split_targets(plan, workspace_dir)
        if plan.split:
            _log_sequence(plan)

    def run() -> SyncState:
        # A sync forward catches up to the last sync alone: its targets decide the cherry-picked files' revisions.
        catch_up = catch_up_passes(
            plan.state if plan.resync_last_synced else SyncState(plan.last_synced))
        run_sync_passes(catch_up, [SyncPass(cl, label) for cl, label in plan.targets], plan.settings,
                        workspace_dir, backend, record_progress=True)
        ended.append(
            SyncState(plan.targets[-1][0]) if plan.targets else plan.state)
        return ended[-1]

    return sync_on_branch(options.on_branch(),
                          plan.settings.depot_root, plan.last_synced, run, split)
