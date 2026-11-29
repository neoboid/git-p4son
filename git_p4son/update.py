"""Update command: updates an existing changelist from the git change."""

import argparse
import shlex
from dataclasses import replace
from .changelist_store import Record, Review, find_record, find_review, load_changelist_alias, update_record
from .common import CommandError
from .git import get_head_subject
from .included import Plan, catch_up_subject, included_count, plan_update, resolve_recorded_base
from .lib import check_at_latest_revision, check_own_pending, edit_and_shelve, update_changelist
from .log import log, plural
from .words import command
from .per_commit import message_args, run_per_commit
from .review_tools import push_review, review_tool_config, runs_command, shelf_delay


def _step(changelist: str, args: argparse.Namespace) -> list[str]:
    """The update step for every commit; run_per_commit gives the first one the message."""
    flags = [flag for flag, on in (
        ('--no-commit-list', args.no_commit_list),
        ('--no-edit', args.no_edit),
        ('--shelve', args.shelve),
        ('--ignore-out-of-date', args.ignore_out_of_date)) if on]
    return ['update', changelist, *flags]


def _shelf_delay(review: Review | None) -> int | None:
    """Seconds to sleep between the shelves of the CL whose review an alias records as review."""
    return shelf_delay(None if review is None else review.tool)


def _update_per_commit(changelist: str, plan: Plan | None, review: Review | None, args: argparse.Namespace) -> None:
    """Update the changelist once per commit it doesn't include yet, or since the base branch without a record."""
    # Steps name the changelist by number, as resolved once here. With a record they get no -b, so each opens files
    # from the record's base: a diff from the last included commit would replay earlier steps' changes against p4.
    run_per_commit(_step(changelist, args), None, args.base_branch if plan is None else plan.after,
                   args.workspace_dir, args.backend, sleep=_shelf_delay(
                       review) if args.shelve else None,
                   dry_run=args.dry_run, message=args.message, message_file=args.file,
                   base_to='every step' if plan is None else 'no step')


def _check_per_commit(changelist: str, no_edit: bool) -> None:
    """Raise CommandError if the per-commit loop can't run, as with --no-edit."""
    if no_edit:
        raise CommandError(f'--no-edit opens no files, so CL {changelist} can\'t include its new commits, and '
                           '--per-commit has nothing to do. Leave out --no-edit, or --per-commit to change only the '
                           'description.')


def _check_anything_new(plan: Plan, changelist: str) -> None:
    """Raise CommandError if the per-commit loop would have no commit to run on."""
    if not plan.subjects:
        raise CommandError(f'CL {changelist} already includes the {plural(included_count(plan.kept), "commit")} '
                           f'since {plan.current.base}.')


def _warn_dropped(plan: Plan, changelist: str) -> None:
    """Warn about the commits the CL included that are gone from the branch, whose patches stay in the review."""
    if not plan.dropped:
        return
    positions = ', '.join(str(position) for position in plan.dropped)
    log.warning(f'Gone from the branch, dropped or squashed into another, of the '
                f'{plural(included_count(plan.current), "commit")} CL {changelist} included: number {positions}. '
                'The review keeps their patches. To undo a shelved commit, revert it in a new commit rather than '
                'dropping it.')


def _catch_up(plan: Plan, args: argparse.Namespace, workspace_dir: str) -> bool:
    """Insert the empty commit that gives a moved base its own patch, if the CL's shelf needs one; True if it did.

    A dry run only says what it would insert. The record then has the moved base, so the steps of a loop that shelves
    don't catch up again, and the catch-up, so a rerun after a failed shelve still shelves it alone."""
    log.heading('Catching up with the base')
    subject = catch_up_subject(plan, workspace_dir, args.backend.revision)
    if subject is None:
        log.success('Not needed')
        return False
    after = get_head_subject(workspace_dir, plan.after)
    if args.dry_run:
        log.success(
            f'Would insert "{subject}" after "{after}", as the base moved since the last shelve.')
        return False
    commit: str = args.backend.insert_empty_after(plan.after, subject)
    update_record(plan.alias, replace(plan.kept, base_commit=plan.start,
                                      catch_up=args.backend.commit_identities([commit])[0]), workspace_dir)
    log.success(f'Inserted "{subject}" after "{after}"')
    return True


def _shelve_twice(plan: Plan, catch_up: str, changelist: str, review: Review | None, args: argparse.Namespace,
                  workspace_dir: str) -> None:
    """Shelve at the catch-up, then at the tip, so the catch-up is a patch of its own, before the new commits'."""
    rerun = shlex.join([*command().split(), *_step(changelist, args),
                       *message_args(args.message, args.file)])
    try:
        run_per_commit(_step(changelist, args), None, plan.after, workspace_dir, args.backend,
                       sleep=_shelf_delay(review), dry_run=False, message=args.message,
                       message_file=args.file,
                       resumable=lambda: None,
                       only=[catch_up, args.backend.revision],
                       base_to='no step')
    except CommandError as error:
        # The record keeps the catch-up until it is included, so the same command finishes either step.
        error.add_note(f'After fixing the problem, run "{rerun}" again.')
        raise


def _new_commits(plan: Plan | None, no_edit: bool) -> list[str] | None:
    """The subjects to append, none with --no-edit, or None to merge by subject without a record."""
    if plan is None:
        return None
    return [] if no_edit else plan.subjects


def _plan(record: Record, alias: str, changelist: str, given: tuple[str, str] | None, args: argparse.Namespace,
          revision: str) -> Plan:
    """plan_update from the record's checked base, under a heading closed by how many commits the CL still includes and
    how many are new."""
    log.heading(f'Planning the update of CL {changelist}')
    base = resolve_recorded_base(
        record, alias, changelist, given, args.backend, args.workspace_dir)
    if _checks_base(args):
        args.backend.check_base(
            base.commit, base.record.base, recorded=base.replaced_by is None)
    plan = plan_update(base, alias, changelist,
                       args.backend, args.workspace_dir, revision)
    included = plural(included_count(plan.kept), 'commit') + \
        (' still' if plan.dropped else '')
    left = ', left for an update without --no-edit' if args.no_edit and plan.subjects else ''
    log.success(f'{included} included, {len(plan.subjects)} new{left}')
    return plan


def _checks_base(args: argparse.Namespace) -> bool:
    """Whether update checks its base, as cli does for new's: once, where files are opened."""
    return not args.per_commit_step and args.needs_clean(args)


def update_command(args: argparse.Namespace) -> int:
    """Execute the update command."""
    workspace_dir = args.workspace_dir

    if args.changelist.isdigit():
        changelist = args.changelist
    else:
        log.heading('Resolving alias')
        changelist = load_changelist_alias(args.changelist, workspace_dir)
        log.success(f'{args.changelist} -> CL {changelist}')
    # A per-commit run checks once, before its steps.
    if not args.per_commit_step:
        log.heading(f'Checking CL {changelist}')
        check_own_pending(changelist, workspace_dir)
        log.success('Pending, yours and on this client')

    revision = args.backend.revision
    review = find_review(changelist, workspace_dir)
    if args.shelve and review is not None and runs_command(review.tool):
        review_tool_config(review.tool, workspace_dir)
    found = find_record(changelist, workspace_dir)
    plan = None
    # As typed for messages, and resolved by the backend, as a jj revision means nothing to git.
    given = None if args.base_given is None else (
        args.base_given, args.base_branch)
    if found is None:
        if _checks_base(args):
            name = args.base_given or args.base_branch
            log.heading(f'Checking the base {name}')
            args.backend.check_base(args.base_branch, name)
            log.success('Below the change, and on the sync branch or above it')
        if args.shelve:
            check_at_latest_revision(
                args.workspace_dir, None if args.no_edit else args.base_branch, changelist, revision,
                skip=args.ignore_out_of_date or args.per_commit_step)
    else:
        plan = _plan(found[1], found[0], changelist, given, args, revision)
        _warn_dropped(plan, changelist)
        if args.per_commit:
            # Recorded now: the steps, each planning on its own from the record, find a -b that replaced a lost base,
            # and neither they nor a refused run warn about dropped commits again.
            if (plan.dropped or plan.current.base != found[1].base) and not args.dry_run:
                update_record(plan.alias, plan.kept, workspace_dir)
            _check_per_commit(changelist, args.no_edit)
        if args.shelve:
            check_at_latest_revision(
                args.workspace_dir, None if args.no_edit else plan.start, changelist, revision,
                skip=args.ignore_out_of_date or args.per_commit_step)
        if args.shelve and not args.no_edit:
            if _catch_up(plan, args, workspace_dir):
                revision = args.backend.revision
                alias, record = find_record(changelist, workspace_dir) or found
                plan = _plan(record, alias, changelist,
                             given, args, revision)
            if plan.catch_up is not None and not args.per_commit and len(plan.subjects) > 1:
                _shelve_twice(plan, plan.catch_up, changelist,
                              review, args, workspace_dir)
                return 0
        if args.per_commit:
            _check_anything_new(plan, changelist)
        args.base_branch = plan.start

    if args.per_commit:
        _update_per_commit(changelist, plan, review, args)
        return 0

    if args.message is not None or not args.no_commit_list:
        log.heading(f'Updating description for CL {changelist}')
        update_changelist(
            changelist, args.base_branch, workspace_dir, dry_run=args.dry_run,
            message=args.message, commit_list=not args.no_commit_list,
            revision=revision, new_commits=_new_commits(plan, args.no_edit))
        log.success(f'Would update CL {changelist} with this description'
                    if args.dry_run else f'Updated CL {changelist}')

    edit_and_shelve(changelist, args.base_branch, workspace_dir,
                    edit=not args.no_edit, shelve=args.shelve,
                    dry_run=args.dry_run, revision=revision)
    if args.shelve and review is not None and runs_command(review.tool):
        push_review(review.alias, review.tool, changelist, first=not review.started, workspace_dir=workspace_dir,
                    dry_run=args.dry_run)
    # Without their files opened, the new commits stay uncounted, for the next update to include.
    if plan is not None and not args.dry_run and not args.no_edit:
        # base_commit is the base of the last shelve, which a catch-up is measured from.
        shelved = plan.next if args.shelve else replace(
            plan.next, base_commit=plan.current.base_commit)
        update_record(plan.alias, shelved, workspace_dir)
    return 0
