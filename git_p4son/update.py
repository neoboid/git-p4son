"""Update command: updates an existing changelist from the git change."""

import argparse
import shlex
from dataclasses import dataclass, replace

from .changelist_store import Record, Review, find_per_commit, find_record, find_review, has_alias, \
    load_changelist_alias, record_review_tool, set_per_commit, update_record
from .common import CommandError
from .git import get_commits_since, get_head_subject, resolve_commit
from .base import resolve_base
from .included import Plan, catch_up_subject, included_count, plan_update, resolve_recorded_base
from .lib import add_review_keyword, check_at_latest_revision, check_own_pending, edit_and_shelve, has_review_keyword, \
    update_changelist
from .jobs import Job, Result, job, ok, warn, workspace
from .log import log, plural
from .words import command
from .per_commit import PerCommitJob, StepJob, message_args
from .review_tools import SWARM, push_review, review_tool_config, review_tool_to_record, runs_command, \
    shelf_delay


def _shelf_delay(review: Review | None) -> int | None:
    """Seconds to sleep between the shelves of the CL whose review an alias records as review."""
    return shelf_delay(None if review is None else review.tool)


def _dropped_warning(plan: Plan, changelist: str) -> str | None:
    """The warning about the commits the CL included that are gone from the branch, whose patches stay in the review."""
    if not plan.dropped:
        return None
    positions = ', '.join(str(position) for position in plan.dropped)
    return (f'Gone from the branch, dropped or squashed into another, of the '
            f'{plural(included_count(plan.current), "commit")} CL {changelist} included: number {positions}. '
            'The review keeps their patches. To undo a shelved commit, revert it in a new commit rather than '
            'dropping it.')


def _new_commits(plan: Plan | None, no_edit: bool) -> list[str] | None:
    """The subjects to append, none with --no-edit, or None to merge by subject without a record."""
    if plan is None:
        return None
    return [] if no_edit else plan.subjects


@dataclass(frozen=True)
class UpdateJob(Job[None]):
    """Update an existing changelist from the git change: the update command, as a job of its options.

    base_given is -b as typed, None without one, which a CL without a record takes as the nearest branch below, or for
    a per-commit run's steps the base resolved. shelve and per_commit are None unless given."""
    changelist: str
    base_given: str | None = None
    message: str | None = None
    message_file: str | None = None
    no_commit_list: bool = False
    no_edit: bool = False
    shelve: bool | None = None
    # --review, which --review-tool sets too.
    review: bool = False
    review_tool: str | None = None
    ignore_out_of_date: bool = False
    per_commit: bool | None = None
    # An update a per-commit run starts for one of its commits, which leaves the run's checks to the run.
    per_commit_step: bool = False
    dry_run: bool = False

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> 'UpdateJob':
        return cls(args.changelist, args.base_branch, args.message, args.file, args.no_commit_list,
                   args.no_edit, args.shelve, args.review or args.review_tool is not None, args.review_tool,
                   args.ignore_out_of_date, args.per_commit, dry_run=args.dry_run)

    @property
    def title(self) -> str:
        return f'Update CL {self.changelist}' if self.changelist.isdigit() else f'Update {self.changelist}'

    @property
    def checks_base(self) -> bool:
        """Whether update checks its base, as cli does for new's: once, where files are opened."""
        return not self.per_commit_step and not self.no_edit

    @property
    def skips_latest_check(self) -> bool:
        return self.ignore_out_of_date or self.per_commit_step

    def step(self, changelist: str) -> StepJob:
        """The update a per-commit run starts for each commit, with its base and message."""
        return lambda number, base, message: replace(
            self, changelist=changelist, base_given=base, message=message, message_file=None,
            review=False, review_tool=None, per_commit_step=True, dry_run=False)

    def command_line(self, changelist: str, shelf_recorded: bool) -> list[str]:
        """The update for every commit, as a command line, for the hints that resume or rerun it; it leaves out
        --shelve where shelf_recorded, as update shelves a CL whose record shows a shelf."""
        flags = [flag for flag, on in (
            ('--no-commit-list', self.no_commit_list),
            ('--no-edit', self.no_edit),
            ('--shelve', self.shelve and not shelf_recorded),
            ('--ignore-out-of-date', self.ignore_out_of_date)) if on]
        return ['update', changelist, *flags]

    def run(self) -> Result[None]:
        workspace_dir = workspace().dir
        changelist = self.changelist if self.changelist.isdigit(
        ) else resolve_alias(self.changelist, workspace_dir)
        # A per-commit run checks once, before its steps.
        if not self.per_commit_step:
            check_pending(changelist, workspace_dir)
        found = find_record(changelist, workspace_dir)
        # Before anything is recorded or asked.
        base_branch = self._base(found is None)
        if not self.per_commit_step and self.per_commit is not None and not self.dry_run:
            set_per_commit(changelist, self.per_commit, workspace_dir)
        update, new_review = self, None
        if self.review:
            if self.shelve is False:
                raise CommandError(
                    '--review shelves the changelist. Leave out --no-shelve.')
            new_review = choose_review_tool(changelist, self.review_tool)
            update = replace(self, shelve=True)
        if update.shelve is not None:
            return update._update(changelist, found, base_branch, by_default=False, new_review=new_review)
        # A CL that has a shelf is shelved again, as the record knows: --no-edit changes only the description.
        shelved = found is not None and found[1].shelved and not self.no_edit
        return replace(self, shelve=shelved)._update(changelist, found, base_branch, by_default=shelved)

    def _update(self, changelist: str, found: tuple[str, Record] | None, base_branch: str | None, by_default: bool,
                new_review: str | None = None) -> Result[None]:
        """Update changelist, with its alias and record, if any, from base_branch, None for the record's, shelving as
        self.shelve says, by_default if it shelves without being asked, and making it a review in new_review, if any,
        once the checks passed."""
        assert self.shelve is not None, 'run resolves it'
        workspace_dir, backend = workspace().dir, workspace().backend
        per_commit = self._shelves_per_commit(changelist)

        revision = backend.revision
        review = find_review(changelist, workspace_dir)
        if self.shelve and review is not None and runs_command(review.tool):
            review_tool_config(review.tool, workspace_dir)

        def check_latest(base: str | None) -> None:
            try:
                check_at_latest_revision(
                    workspace_dir, base, changelist, revision, skip=self.skips_latest_check)
            except CommandError as error:
                if by_default:
                    error.add_note(f'CL {changelist} has a shelf, so update shelves it. Pass --no-shelve to update '
                                   'it without shelving.')
                raise

        def set_up(review: Review | None) -> Review | None:
            """The CL's review once new_review is set up, right before the first shelve."""
            if new_review is None:
                return review
            set_up_review(changelist, new_review, self.dry_run)
            return review if self.dry_run else find_review(changelist, workspace_dir)

        plan = None
        given = None if self.base_given is None or base_branch is None else (
            self.base_given, base_branch)
        if found is None:
            assert base_branch is not None
            if self.shelve:
                check_latest(None if self.no_edit else base_branch)
            # As with a record: with one commit or none, one pass does what's asked.
            per_commit = per_commit and count_commits(
                base_branch, revision) > 1
        else:
            plan = PlanJob(
                self, found[1], found[0], changelist, given, revision, report_dropped=True)()
            # With one new commit or none, one pass does what's asked.
            per_commit = per_commit and len(plan.subjects) > 1
            if per_commit:
                # Recorded now: the steps, each planning on its own from the record, find a -b that replaced a lost
                # base, and neither they nor a refused run warn about dropped commits again.
                if (plan.dropped or plan.current.base != found[1].base) and not self.dry_run:
                    update_record(plan.alias, plan.kept, workspace_dir)
            if self.shelve:
                check_latest(None if self.no_edit else plan.start)
            if self.shelve and not self.no_edit:
                if CatchUpJob(self, plan)():
                    revision = backend.revision
                    alias, record = find_record(
                        changelist, workspace_dir) or found
                    plan = PlanJob(self, record, alias,
                                   changelist, given, revision)()
                if plan.catch_up is not None and not per_commit and len(plan.subjects) > 1:
                    self._shelve_twice(plan, plan.catch_up,
                                       changelist, set_up(review))
                    return ok(f'Shelved CL {changelist} at the catch-up, then at the tip')
            base_branch = plan.start
        assert base_branch is not None
        review = set_up(review)

        if per_commit:
            self._per_commit(changelist, base_branch, plan, review)()
            return ok(f'Updated CL {changelist} once per commit')

        if self.message is not None or not self.no_commit_list:
            update_description(self, changelist, base_branch, revision, plan)

        edit_and_shelve(changelist, base_branch, workspace_dir, edit=not self.no_edit, shelve=self.shelve,
                        dry_run=self.dry_run, revision=revision)
        if self.shelve and review is not None and runs_command(review.tool):
            push_review(review.alias, review.tool, changelist, first=not review.started,
                        workspace_dir=workspace_dir, dry_run=self.dry_run)
        # Without their files opened, the new commits stay uncounted, for the next update to include.
        if plan is not None and not self.dry_run and not self.no_edit:
            # base_commit is the base of the last shelve, which a catch-up is measured from.
            shelved = plan.next if self.shelve else replace(
                plan.next, base_commit=plan.current.base_commit)
            update_record(plan.alias, shelved, workspace_dir)
        if self.dry_run:
            return ok(f'Would update CL {changelist}', changelist=changelist)
        return ok(f'Updated CL {changelist}', changelist=changelist, shelved=self.shelve)

    def _shelves_per_commit(self, changelist: str) -> bool:
        """Whether the run gives each new commit a shelf: as given, else as the CL's aliases record. Only a run that
        shelves and opens files has one to give."""
        if self.per_commit_step or not self.shelve or self.no_edit:
            return False
        return self.per_commit if self.per_commit is not None else find_per_commit(changelist, workspace().dir)

    def _base(self, unrecorded: bool) -> str | None:
        """The base resolved, or None to plan from the record's."""
        if self.per_commit_step:
            return self.base_given
        if self.base_given is None and not unrecorded:
            return None
        # Planning checks a recorded base.
        base: str = resolve_base(
            self.base_given, 'nearest', check=unrecorded and self.checks_base)[0]
        return base

    def _per_commit(self, changelist: str, base_branch: str, plan: Plan | None,
                    review: Review | None) -> PerCommitJob:
        """Update the changelist once per commit it doesn't include yet, or since the base branch without a record."""
        # With a record, each step records its shelf, so the steps after the first shelve without --shelve.
        first = self.command_line(
            changelist, plan is not None and plan.current.shelved)
        rest = self.command_line(changelist, plan is not None)
        # Steps name the changelist by number, as resolved once here. With a record they get no -b, so each opens
        # files from the record's base: a diff from the last included commit would replay earlier steps' changes.
        return PerCommitJob(
            f'Updating CL {changelist} once per commit', self.step(changelist),
            base_branch if plan is None else plan.after,
            sleep=_shelf_delay(review), dry_run=self.dry_run,
            first=first, rest=rest, message=self.message, message_file=self.message_file,
            base_to='every step' if plan is None else 'no step', resume_first=first)

    def _shelve_twice(self, plan: Plan, catch_up: str, changelist: str, review: Review | None) -> None:
        """Shelve at the catch-up, then at the tip, so the catch-up is a patch of its own, before the new commits'."""
        # A catch-up is only planned for a CL with a recorded shelf.
        step = self.command_line(changelist, shelf_recorded=True)
        rerun = shlex.join(
            [*command().split(), *step, *message_args(self.message, self.message_file)])
        try:
            PerCommitJob(f'Shelving CL {changelist} twice', self.step(changelist), plan.after,
                         sleep=_shelf_delay(review), dry_run=False,
                         first=step, rest=step, resume_first=step, message=self.message, resumable=lambda: None,
                         only=[catch_up, workspace().backend.revision], base_to='no step')()
        except CommandError as error:
            # The record keeps the catch-up until it is included, so the same command finishes either step.
            error.add_note(f'After fixing the problem, run "{rerun}" again.')
            raise


@job('Choosing the review tool')
def choose_review_tool(changelist: str, tool_name: str | None) -> Result[str | None]:
    """The tool to make changelist a review in: the one named, else the default; None for a CL that is a review
    already, as an alias records or, for Swarm, a review keyword in its description says.

    Raises CommandError for a tool it can't take, changing nothing."""
    workspace_dir = workspace().dir
    review = find_review(changelist, workspace_dir)
    if review is not None:
        if tool_name is not None and tool_name != review.tool:
            raise CommandError(f'CL {changelist} is a review in {review.tool} already. To move it to {tool_name}, '
                               f'run "{command()} review-tool set {tool_name} {review.alias}" first.')
        return ok(f'A review in {review.tool} already', None)
    if has_review_keyword(changelist, workspace_dir):
        if tool_name not in (None, SWARM):
            raise CommandError(f'CL {changelist} is a Swarm review already, as its description has a review keyword. '
                               f'Leave out --review-tool {tool_name}.')
        return ok(f'A review in {SWARM} already, by its description', None)
    tool = review_tool_to_record(tool_name, workspace_dir, has_alias(changelist, workspace_dir),
                                 f'Save CL {changelist} under one with "{command()} alias new {changelist}" first.')
    return ok(tool, tool)


@job('Setting up the review in {tool}')
def set_up_review(changelist: str, tool: str, dry_run: bool) -> Result[None]:
    """Make changelist a review in tool: Swarm's keyword in the description, and the tool in the CL's aliases."""
    if dry_run:
        return ok(f'Would make CL {changelist} a review in {tool}')
    workspace_dir = workspace().dir
    if tool == SWARM:
        add_review_keyword(changelist, workspace_dir)
    record_review_tool(changelist, tool, workspace_dir)
    return ok(f'CL {changelist} is a review in {tool}', tool=tool)


@job('Counting commits')
def count_commits(base_branch: str, revision: str) -> Result[int]:
    workspace_dir = workspace().dir
    count = len(get_commits_since(resolve_commit(
        base_branch, workspace_dir), workspace_dir, revision))
    return ok(plural(count, 'commit'), count)


@job('Resolving alias')
def resolve_alias(alias: str, workspace_dir: str) -> Result[str]:
    changelist = load_changelist_alias(alias, workspace_dir)
    return ok(f'{alias} -> CL {changelist}', changelist, changelist=changelist)


@job('Checking CL {changelist}')
def check_pending(changelist: str, workspace_dir: str) -> Result[None]:
    check_own_pending(changelist, workspace_dir)
    return ok('Pending, yours and on this client')


@job('Updating description for CL {changelist}')
def update_description(update: UpdateJob, changelist: str, base_branch: str, revision: str,
                       plan: Plan | None) -> Result[None]:
    update_changelist(changelist, base_branch, workspace().dir, dry_run=update.dry_run,
                      message=update.message, commit_list=not update.no_commit_list,
                      revision=revision, new_commits=_new_commits(plan, update.no_edit))
    return ok(f'Would update CL {changelist} with this description' if update.dry_run
              else f'Updated CL {changelist}')


@dataclass(frozen=True)
class PlanJob(Job[Plan]):
    """plan_update from the record's checked base, closed by how many commits the CL still includes and how many are
    new, as a warning when some it included are gone."""
    update: UpdateJob
    record: Record
    alias: str
    changelist: str
    given: tuple[str, str] | None
    revision: str
    report_dropped: bool = False

    @property
    def title(self) -> str:
        return f'Planning the update of CL {self.changelist}'

    def run(self) -> Result[Plan]:
        update, (workspace_dir,
                 backend) = self.update, (workspace().dir, workspace().backend)
        base = resolve_recorded_base(
            self.record, self.alias, self.changelist, self.given, backend, workspace_dir)
        if update.checks_base:
            backend.check_base(
                base.commit, base.record.base, recorded=base.replaced_by is None)
        plan = plan_update(base, self.alias, self.changelist,
                           backend, workspace_dir, self.revision)
        included = plural(included_count(plan.kept), 'commit') + \
            (' still' if plan.dropped else '')
        left = ', left for an update without --no-edit' if update.no_edit and plan.subjects else ''
        summary = f'{included} included, {len(plan.subjects)} new{left}'
        dropped = _dropped_warning(
            plan, self.changelist) if self.report_dropped else None
        if dropped is not None:
            log.info(dropped)
            return warn(summary, plan, new=plan.subjects, dropped=plan.dropped)
        return ok(summary, plan, new=plan.subjects)


@dataclass(frozen=True)
class CatchUpJob(Job[bool]):
    """Insert the empty commit that gives a moved base its own patch, if the CL's shelf needs one; True if it did.

    A dry run only says what it would insert. The record then has the moved base, so the steps of a loop that shelves
    don't catch up again, and the catch-up, so a rerun after a failed shelve still shelves it alone."""
    update: UpdateJob
    plan: Plan
    title = 'Catching up with the base'

    def run(self) -> Result[bool]:
        plan, update = self.plan, self.update
        workspace_dir, backend = workspace().dir, workspace().backend
        subject = catch_up_subject(plan, workspace_dir, backend.revision)
        if subject is None:
            return ok('Not needed', False)
        after = get_head_subject(workspace_dir, plan.after)
        if update.dry_run:
            return ok(f'Would insert "{subject}" after "{after}", as the base moved since the last shelve.', False)
        commit: str = backend.insert_empty_after(plan.after, subject)
        update_record(plan.alias, replace(plan.kept, base_commit=plan.start,
                                          catch_up=backend.commit_identities([commit])[0]), workspace_dir)
        return ok(f'Inserted "{subject}" after "{after}"', True, commit=commit)


def update_command(args: argparse.Namespace) -> int:
    """Execute the update command."""
    UpdateJob.from_args(args)()
    return 0
