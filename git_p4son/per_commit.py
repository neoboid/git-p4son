"""Runs a git p4son step on each commit since a base branch, with that commit checked out."""

import shlex
import time
from dataclasses import dataclass
from collections.abc import Callable
from typing import Literal

from .common import CommandError
from .git import branch_name, get_commits_since, resolve_commit
from .jobs import Job, Result, attach, job, ok, workspace
from .report import Fact, Items
from .log import log, plural
from .words import command


def _title(name: str, label: str) -> str:
    """A step's heading, which the dry run's plan lists too."""
    return f'Step {name}: {label}'


def message_args(message: str | None, message_file: str | None) -> list[str]:
    """The arguments that give a command line the message, from its file if it came from one."""
    if message is None:
        return []
    return ['-F', message_file] if message_file else [f'--message={message}']


def _resume_hint(line: list[str], resume_after: str | None, message: str | None, message_file: str | None,
                 resumable: Callable[[], str | None] | None) -> str | None:
    """How to resume after resume_after, or without -b if None, or None when resumable says there is nothing to
    resume."""
    note = resumable() if resumable else ''
    if note is None:
        return None
    base = [] if resume_after is None else ['-b', resume_after]
    resume = shlex.join([*command().split(), *line, '--per-commit',
                         *message_args(message, message_file), *base])
    return f'{note} After fixing the problem, resume with: {resume}'.lstrip()


# A step's job, any callable that runs one, from its number, the -b it gets (None leaves it to the record) and the
# message it gets.
StepJob = Callable[[int, str | None, str | None], Callable[[], None]]


@dataclass(frozen=True)
class PerCommitJob(Job[None]):
    """Run a job on each commit since base_branch, oldest first, with that commit checked out.

    A failing step raises CommandError naming it, with how to resume after the commit it resumes after, unless
    resumable says there is nothing to resume."""
    title: str
    make_step: StepJob
    base_branch: str
    sleep: int | None
    dry_run: bool
    # What the first step and the later ones run, as git p4son arguments, for the plan and the result.
    first: list[str]
    rest: list[str]
    # What resumes the run when its first step fails; rest resumes it after a later one.
    resume_first: list[str]
    message: str | None = None
    message_file: str | None = None
    resumable: Callable[[], str | None] | None = None
    only: list[str] | None = None
    base_to: Literal['every step', 'the first step', 'no step'] = 'every step'

    @property
    def ran(self) -> str:
        steps = [self.first] if self.rest == self.first else [
            self.first, self.rest]
        return ', then '.join(f'{command()} {shlex.join(step)}' for step in steps)

    def run(self) -> Result[None]:
        base, commits = find_commits(self)
        total = plural(len(commits), 'step')
        names = [(f'{number} of {len(commits)}', f'{commit[:7]} {subject}')
                 for number, (commit, subject) in enumerate(commits, 1)]
        if self.dry_run:
            if self.message is not None:
                _plan_note('Changelist description', self.message,
                           f'For step 1, {command()} {shlex.join(self.first)}')
            _plan_note(f'Planning {total}', '\n'.join(_title(name, label) for name, label in names),
                       f'Would run {total}, {self.ran}')
            return ok(f'Planned {total}')

        resume_after = base
        with workspace().backend.checkouts() as checkout:
            for number, ((commit, _), (name, label)) in enumerate(zip(commits, names), 1):
                message = self.message if number == 1 else None
                step = self.make_step(
                    number, base if self.base_to == 'every step' or (
                        self.base_to == 'the first step' and number == 1) else None, message)
                try:
                    run_step(_title(name, label), label,
                             commit, checkout, step)
                except CommandError as error:
                    line = self.resume_first if number == 1 else self.rest
                    hint = _resume_hint(line, resume_after if self.base_to == 'every step' else None,
                                        message, self.message_file, self.resumable)
                    if hint:
                        error.add_note(hint)
                    raise attach(error, Fact(
                        'Steps done', f'{number - 1} of {len(commits)}'))
                resume_after = commit
                if self.sleep is not None and number < len(commits):
                    sleep(self.sleep)
        return ok(f'Ran {total}, {self.ran}', report=[Items('Commits', [label for _, label in names])])


@job('Finding commits')
def find_commits(loop: PerCommitJob) -> Result[tuple[str, list[tuple[str, str]]]]:
    workspace_dir = workspace().dir
    base = resolve_commit(loop.base_branch, workspace_dir)
    commits = get_commits_since(
        base, workspace_dir, workspace().backend.revision)
    if loop.only is not None:
        wanted = {resolve_commit(revision, workspace_dir)
                  for revision in loop.only}
        commits = [(commit, subject)
                   for commit, subject in commits if commit in wanted]
    if not commits:
        raise CommandError(
            f'No commits found since {branch_name(loop.base_branch)}')
    return ok(f'{plural(len(commits), "commit")} since {branch_name(loop.base_branch)}', (base, commits),
              commits=[commit for commit, _ in commits])


@job('{title}')
def run_step(title: str, label: str, commit: str, checkout: Callable[[str], None],
             step: Callable[[], None]) -> Result[None]:
    """Check out commit, then run the step's job on it."""
    check_out(commit, checkout)
    step()
    return ok(label, commit=commit)


@job('Checking out')
def check_out(commit: str, checkout: Callable[[str], None]) -> Result[None]:
    checkout(commit)
    return ok(commit[:7])


@job('{title}')
def _plan_note(title: str, text: str, status: str) -> Result[None]:
    log.info(text)
    return ok(status)


@job('Sleeping for {seconds} seconds')
def sleep(seconds: int) -> Result[None]:
    time.sleep(seconds)
    return ok(f'Slept {seconds} seconds')
