"""Runs a git p4son step on each commit since a base branch, with that commit checked out."""

import argparse
import contextlib
import shlex
import time
from collections.abc import Callable
from typing import Literal

from .backend import Backend
from .common import CommandError
from .git import branch_name, get_commits_since, resolve_commit
from .log import log, plural
from .words import command


def _parse(step: list[str], base: str | None, message: str | None, workspace_dir: str,
           backend: Backend, base_name: str | None) -> argparse.Namespace:
    """Parse a step's arguments with base, if any, and message, set up as run_command would, base_name as the base
    given."""
    # Imported here: cli imports the commands that import this module.
    from .cli import create_parser
    argv = [*step, *(['-b', base] if base is not None else [])]
    if message is not None:
        # One argument: argparse would read a message starting with - after -m as an option.
        argv.append(f'--message={message}')
    args = create_parser().parse_args(argv)
    args.workspace_dir = workspace_dir
    args.invocation_dir = workspace_dir
    args.backend = backend
    args.base_given = None if base is None else base_name or base
    args.per_commit_step = True
    return args


def _title(name: str, label: str) -> str:
    """A step's heading, which the dry run's plan lists too."""
    return f'Step {name}: {label}'


def message_args(message: str | None, message_file: str | None) -> list[str]:
    """The arguments that give a command line the message, from its file if it came from one."""
    if message is None:
        return []
    return ['-F', message_file] if message_file else [f'--message={message}']


def _resume_hint(rest: list[str], resume_after: str | None, message: str | None, message_file: str | None,
                 resumable: Callable[[], str | None] | None) -> str | None:
    """How to resume after resume_after, or without -b if None, or None when resumable says there is nothing to
    resume."""
    note = resumable() if resumable else ''
    if note is None:
        return None
    base = [] if resume_after is None else ['-b', resume_after]
    line = shlex.join([*command().split(), *rest, '--per-commit',
                      *message_args(message, message_file), *base])
    return f'{note} After fixing the problem, resume with: {line}'.lstrip()


def run_per_commit(first: list[str], rest: list[str] | None, base_branch: str, workspace_dir: str,
                   backend: Backend, *, sleep: int | None, dry_run: bool,
                   message: str | None = None, message_file: str | None = None,
                   resumable: Callable[[], str | None] | None = None, base_name: str | None = None,
                   only: list[str] | None = None,
                   base_to: Literal['every step', 'the first step', 'no step'] = 'every step') -> None:
    """Run the git p4son arguments first on the oldest commit since base_branch, rest (or first) on each later one,
    with -b at base_branch for the steps base_to names. Steps without -b, and the resume hint unless every step gets
    it, leave it to a record to say where to start.

    A failing step raises CommandError naming it and the command that resumes after the last commit that worked,
    unless resumable returns None; any text it returns goes before that command."""
    rest = rest or first

    log.heading('Finding commits')
    base = resolve_commit(base_branch, workspace_dir)
    commits = get_commits_since(base, workspace_dir, backend.revision)
    if only is not None:
        wanted = {resolve_commit(revision, workspace_dir) for revision in only}
        commits = [(commit, subject)
                   for commit, subject in commits if commit in wanted]
    if not commits:
        raise CommandError(
            f'No commits found since {branch_name(base_branch)}')
    log.success(
        f'{plural(len(commits), "commit")} since {branch_name(base_branch)}')

    total = plural(len(commits), 'step')
    steps = [first] + [rest] * (len(commits) - 1)
    names = [(f'{number} of {len(commits)}', f'{commit[:7]} {subject}')
             for number, (commit, subject) in enumerate(commits, 1)]
    ran = ', then '.join(f'{command()} {shlex.join(step)}' for step in (
        [first] if rest == first else steps[:2]))
    if dry_run:
        if message is not None:
            log.heading('Changelist description')
            log.info(message)
            log.success(f'For step 1, {command()} {shlex.join(first)}')
        log.heading(f'Planning {total}')
        for name, label in names:
            log.info(_title(name, label))
        log.success(f'Would run {total}, {ran}')
        return

    resume_after = base
    with contextlib.ExitStack() as stack:
        for number, ((commit, _), step, (name, label)) in enumerate(zip(commits, steps, names), 1):
            log.heading(_title(name, label))
            if number == 1:
                # Entered here, so finding where to return reads as part of the first checkout.
                checkout = stack.enter_context(backend.checkouts())
            checkout(commit)
            log.success(f'Checked out, running {command()} {shlex.join(step)}')
            step_message = message if number == 1 else None
            with_base = base_to == 'every step' or (
                base_to == 'the first step' and number == 1)
            args = _parse(step, base if with_base else None, step_message,
                          workspace_dir, backend, base_name)
            try:
                args.func(args)
            except CommandError as error:
                hint = _resume_hint(rest, resume_after if base_to == 'every step' else None, step_message,
                                    message_file, resumable)
                raise CommandError(f'Step {name} failed at {label}: {error}'
                                   + (f'\n{hint}' if hint else ''), error.returncode) from error
            log.heading(f'Step {name} done')
            log.success(label)
            resume_after = commit
            if sleep is not None and number < len(steps):
                log.heading(f'Sleeping for {sleep} seconds')
                time.sleep(sleep)
                log.success(f'Slept {sleep} seconds')
    log.success(f'Ran {total}, {ran}')
