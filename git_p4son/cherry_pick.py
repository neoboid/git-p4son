"""Cherry-pick command implementation: sync the files of submitted changelists alone onto the sync branch."""

import argparse
from dataclasses import dataclass

from .common import CommandError
from .git import SyncState
from .hooks import check_hooks
from .log import log
from .perforce import describe_changelist
from .sync_progress import check_no_interrupted_sync
from .sync_passes import (
    OnSyncBranch, SyncPass, SyncSettings, catch_up_passes, check_p4_workspace_clean, find_sync_state,
    run_sync_passes, sync_on_branch, sync_preflight, sync_settings,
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


def _check_submitted(changelists: list[int], workspace_dir: str) -> None:
    """Raise CommandError for a changelist that doesn't exist or isn't submitted."""
    log.heading('Checking the changelists are submitted')
    for changelist in changelists:
        record, _ = describe_changelist(str(changelist), workspace_dir)
        if record is None:
            raise CommandError(f'CL {changelist} does not exist')
        if record.get('status') != 'submitted':
            raise CommandError(f'CL {changelist} is not submitted. Cherry-pick takes submitted changelists; unshelve '
                               'a shelved one with p4 instead.')
    log.success('Submitted')


def _parse_changelists(given: list[str]) -> list[int]:
    """The changelist numbers given; raise CommandError for one that isn't a number or is given twice."""
    changelists = [_parse_changelist(c) for c in given]
    for changelist in changelists:
        if changelists.count(changelist) > 1:
            raise CommandError(f'CL {changelist} is given twice')
    return changelists


def _plan_cherry_pick(args: argparse.Namespace, changelists: list[int], sync_revision: str) -> _CherryPickPlan:
    """Resolve the cherry-picks against the sync branch at sync_revision; raise CommandError for one going backwards."""
    workspace_dir = args.workspace_dir
    settings = sync_settings(workspace_dir)
    state = find_sync_state(workspace_dir, sync_revision)
    if not state.last_synced:
        raise CommandError(
            'No previous sync found. Sync first, then cherry-pick onto it.')
    # The last sync bounds a cherry-pick; before it, files would go back to revisions git already moved past.
    for changelist in changelists:
        if changelist <= state.last_synced:
            raise CommandError(f'Cannot cherry-pick CL {changelist}, at or before the last synced CL '
                               f'{state.last_synced}')
    _check_submitted(changelists, workspace_dir)
    newest = max(state.cherry_picks, default=0)
    for changelist in changelists:
        if changelist < newest:
            log.warning(f'CL {changelist} is older than the cherry-picked CL {newest}: a file both changed goes to its '
                        f'revision in CL {changelist}')
        newest = max(newest, changelist)
    targets = [SyncPass(cl, 'cherry-pick', exact=True) for cl in changelists]
    return _CherryPickPlan(settings, catch_up_passes(state), targets,
                           SyncState(state.last_synced, (*state.cherry_picks, *changelists)))


def cherry_pick_command(args: argparse.Namespace) -> int:
    """Execute the cherry-pick command."""
    changelists = _parse_changelists(args.changelist)
    check_no_interrupted_sync(args.workspace_dir)
    check_hooks(args.workspace_dir)
    backend = args.backend
    sync_revision = backend.prepare_sync(None)
    # Before the first p4 command, as sync.
    sync_preflight(args.workspace_dir, args.ignore_blocking_processes, backend)
    plan = _plan_cherry_pick(args, changelists, sync_revision)
    check_p4_workspace_clean(plan.settings.depot_root,
                             args.workspace_dir, sync_revision)

    log.heading('Cherry-pick sequence')
    log.success(' '.join(str(target.changelist) for target in plan.targets))
    if args.dry_run:
        return 0

    def run() -> SyncState:
        run_sync_passes(plan.catch_up, plan.targets,
                        plan.settings, args.workspace_dir, backend)
        return plan.after

    return sync_on_branch(OnSyncBranch(not args.no_rebase),
                          plan.settings.depot_root, plan.after.last_synced, run)
