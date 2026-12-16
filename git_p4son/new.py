"""New command: creates a Perforce changelist from the git change, at once or commit by commit."""

import argparse
import shlex
from collections.abc import Callable
from dataclasses import dataclass, replace

from .changelist_store import (
    Record,
    alias_for_change,
    check_alias_usable,
    changelist_alias_exists,
    load_changelist_alias,
    save_changelist_alias,
    update_record,
)
from .common import CommandError
from .git import resolve_commit
from .included import new_record
from .lib import check_at_latest_revision, create_changelist, edit_and_shelve
from .jobs import Job, Result, job, ok, workspace
from .log import log
from .words import command
from .per_commit import PerCommitJob, StepJob
from .review_tools import SWARM, push_review, review_tool_to_record, runs_command, shelf_delay
from .update import UpdateJob


@dataclass(frozen=True)
class NewJob(Job[None]):
    """Create a changelist from the git change, at once or commit by commit: the new command, as a job of its options.

    base_branch is resolved, by the backend, and base_given as typed, for the record. review is set by --review-tool
    too. per_commit is None unless given."""
    alias: str | None
    base_branch: str
    base_given: str
    message: str
    message_file: str | None = None
    no_commit_list: bool = False
    review: bool = False
    review_tool: str | None = None
    shelve: bool = False
    force: bool = False
    ignore_out_of_date: bool = False
    per_commit: bool | None = None
    # The new a per-commit run starts for its first commit, which leaves the run's checks and hints to the run.
    per_commit_step: bool = False
    dry_run: bool = False
    no_alias: bool = False

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> 'NewJob':
        return cls(args.alias, args.base_branch, args.base_given, args.message, args.file, args.no_commit_list,
                   args.review or args.review_tool is not None, args.review_tool, args.shelve, args.force,
                   args.ignore_out_of_date, args.per_commit, dry_run=args.dry_run, no_alias=args.no_alias)

    @property
    def title(self) -> str:
        return f'New {self.alias}' if self.alias else 'New changelist'

    @property
    def shelves(self) -> bool:
        return self.shelve or self.review

    @property
    def runs_per_commit(self) -> bool:
        """Whether new builds the changelist commit by commit: when it shelves, by default if it has the alias that
        names the changelist in the later steps."""
        if self.per_commit_step or not self.shelves:
            return False
        if self.per_commit is None:
            return self.alias is not None and not self.no_alias
        return self.per_commit

    def command_lines(self) -> tuple[list[str], list[str]]:
        """The new for the first commit and the update for the others, as git p4son arguments for the plan and the
        resume hint; the update shelves without --shelve, as the first step's shelf is recorded."""
        assert self.alias is not None
        shelve = (['--review-tool', self.review_tool] if self.review_tool is not None
                  else ['--review'] if self.review else ['--shelve'] if self.shelve else [])
        commit_list = ['--no-commit-list'] if self.no_commit_list else []
        force = ['--force'] if self.force else []
        return (['new', self.alias, *shelve, *force, *commit_list, *self._ignore_out_of_date()],
                self._update().command_line(self.alias, shelf_recorded=True))

    def _update(self) -> UpdateJob:
        """The update a per-commit run starts on each commit after the first."""
        assert self.alias is not None
        return UpdateJob(self.alias, no_commit_list=self.no_commit_list, shelve=self.shelves,
                         ignore_out_of_date=self.ignore_out_of_date, per_commit_step=True)

    def step(self, base_name: str) -> StepJob:
        """The new a per-commit run starts on its first commit, and the update on each later one."""
        def make(number: int, base: str | None, message: str | None) -> Callable[[], None]:
            assert self.alias is not None
            if number == 1:
                assert base is not None
                return replace(self, base_branch=base, base_given=base_name, message=message or self.message,
                               message_file=None, per_commit_step=True, dry_run=False)
            return self._update()
        return make

    def _ignore_out_of_date(self) -> list[str]:
        """--ignore-out-of-date if given, for the commands that carry on this run."""
        return ['--ignore-out-of-date'] if self.ignore_out_of_date else []

    def run(self) -> Result[None]:
        workspace_dir, backend = workspace().dir, workspace().backend
        tool = _review_tool(self.review, self.review_tool, self.no_alias)
        if self.shelves:
            check_at_latest_revision(workspace_dir, self.base_branch, None, backend.revision,
                                     skip=self.ignore_out_of_date or self.per_commit_step)
        if self.runs_per_commit:
            return self._per_commit(tool)
        revision = backend.revision

        changelist, record = create(self, tool, revision)

        try:
            edit_and_shelve(changelist, self.base_branch, workspace_dir,
                            edit=True, shelve=self.shelves,
                            dry_run=self.dry_run, revision=revision)
        except CommandError as error:
            # A per-commit run gives its own resume hint, which shelves the commits one by one.
            if self.per_commit_step or self.dry_run:
                raise
            target = [self.alias] if self.alias else [
                changelist, '-b', self.base_given]
            rerun = shlex.join([*command().split(), 'update', *target, *(['--shelve'] if self.shelves else []),
                                *self._ignore_out_of_date()])
            error.add_note(
                f'CL {changelist} is created. Once fixed, run: {rerun}')
            raise
        if runs_command(tool):
            assert self.alias is not None, '_review_tool refuses a tool that runs a command without the alias'
            try:
                push_review(self.alias, tool, changelist, first=True,
                            workspace_dir=workspace_dir, dry_run=self.dry_run)
            except CommandError as error:
                # A per-commit run gives its own resume hint, which shelves the commits one by one.
                if self.per_commit_step:
                    raise
                rerun = shlex.join(
                    [*command().split(), 'update', self.alias, '--shelve', *self._ignore_out_of_date()])
                error.add_note(
                    f'CL {changelist} is created and shelved. Once the tool works, run: {rerun}')
                raise
        if record is not None:
            assert self.alias is not None
            update_record(self.alias, record, workspace_dir)
        done = ['opened'] + (['shelved'] if self.shelves else []) + \
            ([f'pushed to {tool}'] if runs_command(tool) else [])
        summary = ', '.join(done[:-1]) + \
            (' and ' if len(done) > 1 else '') + done[-1]
        if self.dry_run:
            return ok(f'Would have the new CL {summary}')
        return ok(f'CL {changelist} {summary}', changelist=changelist)

    def _per_commit(self, tool: str | None) -> Result[None]:
        """Create the changelist on the first commit since the base, then update it once per later commit."""
        workspace_dir = workspace().dir
        if self.no_alias or self.alias is None:
            raise CommandError('--per-commit names the changelist by its alias in the steps after the first. '
                               'Leave out --no-alias.')
        alias = self.alias
        check_alias(alias, workspace_dir, self.force)
        base_name = resolve_base_name(self.base_given)

        def saved() -> str | None:
            if not changelist_alias_exists(alias, workspace_dir):
                return None
            return load_changelist_alias(alias, workspace_dir)

        before = saved()

        def resumable() -> str | None:
            # Once the first step has saved the alias, its changelist exists.
            changelist = saved()
            if changelist is None or changelist == before:
                return None
            return f'CL {changelist} exists.'

        first, rest = self.command_lines()
        # A first step that failed saved the alias before any shelf, so the update that resumes it has to shelve.
        resume_first = self._update().command_line(alias, shelf_recorded=False)
        PerCommitJob(
            f'Creating {alias} once per commit', self.step(
                base_name), self.base_branch,
            sleep=shelf_delay(tool) if self.shelves else None, dry_run=self.dry_run,
            first=first, rest=rest, message=self.message, message_file=self.message_file, resumable=resumable,
            base_to='the first step', resume_first=resume_first)()
        if self.dry_run:
            return ok('Would create a changelist once per commit')
        changelist = saved()
        return ok(f'Created CL {changelist} once per commit', changelist=changelist)


def new_command(args: argparse.Namespace) -> int:
    """Execute the new command."""
    NewJob.from_args(args)()
    return 0


def _review_tool(review: bool, review_tool: str | None, no_alias: bool) -> str | None:
    """The review tool of the review new creates, None without --review; raise CommandError if refused."""
    if not review:
        return None
    return review_tool_to_record(review_tool, workspace().dir, not no_alias, 'Leave out --no-alias.')


@job('Creating changelist')
def create(new: NewJob, tool: str | None, revision: str) -> Result[tuple[str, Record | None]]:
    """Create the changelist, with the alias recording the change, if any, and its base; returns the changelist and
    the record to save once its files are open, None without an alias."""
    workspace_dir, backend = workspace().dir, workspace().backend
    change = backend.change_id()
    if new.alias:
        check_alias_usable(new.alias, workspace_dir, new.force)
        _check_one_alias_per_change(
            new.alias, change, workspace_dir, new.force)
    base = backend.base_name(new.base_given) if new.alias else None
    changelist = create_changelist(
        new.message, new.base_branch, workspace_dir, dry_run=new.dry_run,
        commit_list=not new.no_commit_list, review=tool == SWARM, revision=revision)
    alias_note = f' (alias={new.alias})' if new.alias else ''
    if new.dry_run:
        return ok(f'Would create a changelist with this description{alias_note}', (changelist, None))
    record = None
    if new.alias and base is not None:
        record = new_record(base, resolve_commit(new.base_branch, workspace_dir), revision,
                            new.shelves, backend, workspace_dir)
        save_changelist_alias(new.alias, changelist, workspace_dir, force=new.force, change=change,
                              record=replace(record, base_commit='', included=[]), review_tool=tool,
                              per_commit=new.per_commit is not False)
    return ok(f'Created CL {changelist}{alias_note}', (changelist, record), changelist=changelist, alias=new.alias)


@job('Checking alias "{alias}"')
def check_alias(alias: str, workspace_dir: str, force: bool) -> Result[None]:
    check_alias_usable(alias, workspace_dir, force)
    return ok(f'Alias "{alias}" is usable')


@job('Resolving base name from {given}')
def resolve_base_name(given: str) -> Result[str]:
    name: str = workspace().backend.base_name(given)
    return ok(name, name)


def _check_one_alias_per_change(alias: str, change: str | None, workspace_dir: str, force: bool) -> None:
    """Raise CommandError if another alias records change, unless force moves the record to alias."""
    name = None if change is None else alias_for_change(change, workspace_dir)
    if name is None or name == alias or force:
        return
    changelist = load_changelist_alias(name, workspace_dir)
    raise CommandError(f'Alias "{name}" already records this jj change, for CL {changelist}. Run '
                       f'"{command()} update {name}" to update it, or pass --force to move the record to "{alias}".')
