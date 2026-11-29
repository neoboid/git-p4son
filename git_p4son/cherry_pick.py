"""Cherry-pick command implementation: sync the files of submitted changelists alone onto the sync branch."""

import argparse
from collections.abc import Sequence
from dataclasses import dataclass

from .common import CommandError
from .git import SyncState
from .hooks import check_hooks
from .jobs import Job, Result, job, ok, workspace
from .log import log
from .perforce import describe_changelist
from .sync_progress import check_no_interrupted_sync
from .sync_passes import (
    OnSyncBranch, SyncPass, SyncSettings, catch_up_passes, check_p4_workspace_clean, find_sync_state,
    run_sync_passes, sync_on_branch, sync_preflight, sync_result, sync_settings,
)


@dataclass(frozen=True)
class _CherryPickPlan:
    """The passes that bring the workspace to the sync branch's state, and the cherry-picks after them."""
    settings: SyncSettings
    catch_up: list[SyncPass]
    targets: list[SyncPass]
    after: SyncState


def _parse_changelist(raw: str) -> int:
    """The changelist number raw gives; raise CommandError if it isn't one."""
    try:
        return int(raw)
    except ValueError:
        raise CommandError(f'Invalid changelist number: {raw}') from None


def _parse_changelists(given: Sequence[str]) -> list[int]:
    """The changelist numbers given; raise CommandError for one that isn't a number or is given twice."""
    changelists = [_parse_changelist(c) for c in given]
    for changelist in changelists:
        if changelists.count(changelist) > 1:
            raise CommandError(f'CL {changelist} is given twice')
    return changelists


@job('Checking cherry-pick targets')
def _check_targets(changelists: list[int], state: SyncState) -> Result[list[int]]:
    """changelists, after checking they come after the last sync; raise CommandError for one at or before it."""
    if not state.last_synced:
        raise CommandError(
            'No previous sync found. Sync first, then cherry-pick onto it.')
    # The last sync bounds a cherry-pick; before it, files would go back to revisions git already moved past.
    for changelist in changelists:
        if changelist <= state.last_synced:
            raise CommandError(f'Cannot cherry-pick CL {changelist}, at or before the last synced CL '
                               f'{state.last_synced}')
    newest = max(state.cherry_picks, default=0)
    for changelist in changelists:
        if changelist < newest:
            log.warning(f'CL {changelist} is older than the cherry-picked CL {newest}: a file both changed goes to its '
                        f'revision in CL {changelist}')
        newest = max(newest, changelist)
    return ok(f'After CL {state.last_synced}', changelists)


@job('Checking the changelists are submitted')
def _check_submitted(changelists: list[int], workspace_dir: str) -> Result[None]:
    """Raise CommandError for a changelist that doesn't exist or isn't submitted."""
    for changelist in changelists:
        record, _ = describe_changelist(str(changelist), workspace_dir)
        if record is None:
            raise CommandError(f'CL {changelist} does not exist')
        if record.get('status') != 'submitted':
            raise CommandError(f'CL {changelist} is not submitted. Cherry-pick takes submitted changelists; unshelve '
                               'a shelved one with p4 instead.')
    return ok('Submitted')


def _plan_cherry_pick(changelists: list[int], sync_revision: str) -> _CherryPickPlan:
    """Resolve the cherry-picks against the sync branch at sync_revision; raise CommandError for one going backwards."""
    workspace_dir = workspace().dir
    settings = sync_settings(workspace_dir)
    state = find_sync_state(workspace_dir, sync_revision)
    changelists = _check_targets(changelists, state)
    _check_submitted(changelists, workspace_dir)
    targets = [SyncPass(cl, 'cherry-pick', exact=True) for cl in changelists]
    return _CherryPickPlan(settings, catch_up_passes(state), targets,
                           SyncState(state.last_synced, (*state.cherry_picks, *changelists)))


def _changelists(plan: _CherryPickPlan) -> str:
    return ' '.join(str(target.changelist) for target in plan.targets)


def cherry_pick_command(args: argparse.Namespace) -> int:
    """Execute the cherry-pick command."""
    return CherryPickJob.from_args(args)()


@dataclass(frozen=True)
class CherryPickJob(Job[int]):
    """The cherry-pick command as a job of its options: plan the cherry-picks of changelists, as given, and run them on
    the sync branch; the exit code."""
    changelists: tuple[str, ...]
    dry_run: bool = False
    ignore_blocking_processes: bool = False
    rebase: bool = True

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> 'CherryPickJob':
        return cls(tuple(args.changelist), args.dry_run, args.ignore_blocking_processes, not args.no_rebase)

    @property
    def title(self) -> str:
        return f'Cherry-pick CL {" ".join(self.changelists)}'

    def run(self) -> Result[int]:
        changelists = _parse_changelists(self.changelists)
        workspace_dir = workspace().dir
        backend = workspace().backend
        check_no_interrupted_sync(workspace_dir)
        check_hooks(workspace_dir)
        sync_revision = backend.prepare_sync(None)
        # Before the first p4 command, as sync.
        sync_preflight(workspace_dir, self.ignore_blocking_processes, backend)
        plan = _plan_cherry_pick(changelists, sync_revision)
        check_p4_workspace_clean(plan.settings.depot_root,
                                 workspace_dir, sync_revision)
        if self.dry_run:
            return ok(f'Would cherry-pick CL {_changelists(plan)}', 0)

        def run() -> SyncState:
            run_sync_passes(plan.catch_up, plan.targets,
                            plan.settings, workspace_dir, backend)
            return plan.after

        code = sync_on_branch(OnSyncBranch(self.rebase),
                              plan.settings.depot_root, plan.after.last_synced, run)
        return sync_result(code, f'Cherry-picked CL {_changelists(plan)} onto CL {plan.after.last_synced}')
