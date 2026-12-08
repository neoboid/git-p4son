"""Alias command implementation for git-p4son."""

import argparse

from .backend import Backend, resolve_branch_keyword
from .changelist_store import (
    alias_changes,
    changelist_alias_exists,
    check_alias_usable,
    load_changelist_alias,
    save_changelist_alias,
    list_changelist_aliases,
    lowercase_aliases,
    unreadable_aliases,
    delete_changelist_alias,
    migrate_changelist_aliases,
    rename_changelist_alias,
)
from .common import CommandError
from .jobs import Result, attach, job, ok, run_job, show, warn
from .log import log, plural
from .words import command
from .report import Fact, Items
from .lib import check_own_pending
from .perforce import is_changelist_gone


def _alias_lines(aliases: list[tuple[str, str]], workspace_dir: str, backend: Backend) -> list[str]:
    """The aliases, each with the jj change it records, marked gone when jj no longer has it."""
    changes = alias_changes(workspace_dir)
    existing = backend.existing_changes(list(changes.values()))
    lines = []
    for name, changelist in aliases:
        line = f'{name} -> CL {changelist}'
        change = changes.get(name)
        if change is not None:
            line += f', jj change {change[:8]}' + \
                ('' if change in existing else ' (gone)')
        lines.append(line)
    return lines


@job('Listing aliases')
def _list(workspace_dir: str, backend: Backend) -> Result[None]:
    aliases = list_changelist_aliases(workspace_dir)
    if not aliases:
        return ok('No aliases defined')
    show(Items('Aliases', _alias_lines(aliases, workspace_dir, backend)))
    return ok(f'Found {plural(len(aliases), "alias", "aliases")}')


def alias_list_command(args: argparse.Namespace) -> int:
    """Execute the 'alias list' command."""
    _list(args.workspace_dir, args.backend)
    return 0


def alias_show_command(args: argparse.Namespace) -> int:
    """Execute the 'alias show' command."""
    log.result([load_changelist_alias(args.alias, args.workspace_dir)])
    return 0


@job('Saving alias {alias}')
def _new(alias: str, changelist: str, workspace_dir: str, force: bool) -> Result[None]:
    check_alias_usable(alias, workspace_dir, force)
    check_own_pending(changelist, workspace_dir)
    save_changelist_alias(alias, changelist, workspace_dir, force=force)
    return ok(f'{alias} -> CL {changelist}')


def alias_new_command(args: argparse.Namespace) -> int:
    """Execute the 'alias new' command."""
    if not args.changelist.isdigit():
        raise CommandError(f'Invalid changelist number: {args.changelist}')
    _new(args.alias, args.changelist, args.workspace_dir, args.force)
    return 0


def alias_rename_command(args: argparse.Namespace) -> int:
    """Execute the 'alias rename' command."""
    workspace_dir = args.workspace_dir
    backend: Backend = args.backend
    # Like git branch -m [old] new: a single name is the new one, for the current alias.
    old, new = (args.old.lower(), args.new.lower()) if args.new is not None else (
        'branch', args.old.lower())

    def rename() -> Result[None]:
        nonlocal old, new
        if new == 'branch':
            new = resolve_branch_keyword(
                backend, workspace_dir, new_alias=True)
        if old == 'branch':
            old = resolve_branch_keyword(
                backend, workspace_dir, new_alias=False)
            if not changelist_alias_exists(old, workspace_dir):
                raise CommandError(f'Found no alias to rename: the current one would be "{old}", which doesn\'t '
                                   f'exist. Name the old alias: {command()} alias rename OLD {new}')
        changelist = rename_changelist_alias(
            old, new, workspace_dir, args.force)
        return ok(f'{old} -> {new} (CL {changelist})')
    run_job('Renaming the current alias' if old ==
            'branch' else f'Renaming alias {old}', rename)
    return 0


@job('Deleting alias {alias}')
def _delete(alias: str, workspace_dir: str) -> Result[None]:
    delete_changelist_alias(alias, workspace_dir)
    return ok(f'Deleted alias "{alias}"')


@job('Deleting all aliases')
def _delete_all(workspace_dir: str) -> Result[None]:
    """Delete every alias, going on past one that fails; raise CommandError if any did."""
    aliases = list_changelist_aliases(workspace_dir)
    if not aliases:
        return ok('No changelist aliases to delete')
    deleted = [name for name,
               _changelist in aliases if _delete_listed(name, workspace_dir)]
    report = [Items('Deleted', deleted)] if deleted else []
    failed = len(aliases) - len(deleted)
    if failed:
        raise attach(_failed_deletes(failed), *report)
    return ok(f'Deleted {plural(len(deleted), "alias", "aliases")}', report=report)


def alias_delete_command(args: argparse.Namespace) -> int:
    """Execute the 'alias delete' command."""
    if args.all:
        _delete_all(args.workspace_dir)
    else:
        _delete(args.alias, args.workspace_dir)
    return 0


def _failed_deletes(failed: int) -> CommandError:
    """The error that ends a run that failed to delete some aliases."""
    return CommandError(f'Failed to delete {plural(failed, "alias", "aliases")}')


def _delete_listed(name: str, workspace_dir: str) -> bool:
    """Delete an alias found in the store; a failure is reported and the caller goes on."""
    try:
        delete_changelist_alias(name, workspace_dir)
    except (CommandError, OSError) as error:
        log.error(str(error))
        return False
    return True


def _report_renames(title: str, renames: list[tuple[str, str]], verb: str, where: str) -> None:
    """List the aliases alias clean renamed or moved, with their new names where they changed."""
    if not renames:
        return
    changed = [f'{old} -> {new}' for old, new in renames if old != new]
    run_job(title, lambda: ok(f'{verb} {plural(len(renames), "alias", "aliases")} {where}',
                              report=[Items(verb, changed)] if changed else []))


def alias_clean_command(args: argparse.Namespace) -> int:
    """Execute the 'alias clean' command."""
    _clean(args.workspace_dir, args.dry_run, args.quiet)
    return 0


@job('Alias clean')
def _clean(workspace_dir: str, dry_run: bool, porcelain: bool) -> Result[None]:
    """Delete the aliases of changelists no longer pending, and the ones holding none, listing each as porcelain
    if asked; raise CommandError if a delete failed."""
    if not dry_run:
        _report_renames('Lowercasing alias names', lowercase_aliases(
            workspace_dir), 'Renamed', 'to lowercase')
        _report_renames('Moving old aliases', migrate_changelist_aliases(workspace_dir), 'Moved',
                        'to .git-p4son/aliases/')

    aliases = list_changelist_aliases(workspace_dir)
    unreadable = unreadable_aliases(workspace_dir)
    if not aliases and not unreadable:
        return ok('No changelist aliases to clean')

    gone: dict[str, bool] = {}
    actions: list[str] = []

    def clean_one(name: str, changelist: str | None) -> None:
        def body() -> Result[None]:
            if changelist is None:
                pending, why = False, 'it holds no changelist'
            else:
                if changelist not in gone:
                    gone[changelist] = is_changelist_gone(
                        changelist, workspace_dir)
                pending = not gone[changelist]
                why = f'CL {changelist} is {"pending" if pending else "not pending"}'
            if pending:
                action, message = (
                    'would-keep', 'Would keep') if dry_run else ('kept', 'Kept')
            elif dry_run:
                action, message = 'would-delete', 'Would delete'
            elif _delete_listed(name, workspace_dir):
                action, message = 'deleted', 'Deleted'
            else:
                action, message = 'failed', ''
            actions.append(action)
            if porcelain:
                log.result([f'{action} {name} {changelist or "-"}'])
            if action == 'failed':
                return warn(f'Not deleted, {why}')
            return ok(f'{message}, {why}')
        run_job(
            name if changelist is None else f'{name} -> CL {changelist}', body)

    for name in unreadable:
        clean_one(name, None)
    for name, changelist in aliases:
        clean_one(name, changelist)
    return _clean_result(actions, dry_run)


def _clean_result(actions: list[str], dry_run: bool) -> Result[None]:
    """How many aliases alias clean deleted, kept and failed to delete.

    Raises CommandError if any delete failed."""
    if dry_run:
        return ok(f'Would delete {plural(actions.count("would-delete"), "alias", "aliases")}, '
                  f'would keep {actions.count("would-keep")}')
    summary = (f'Deleted {plural(actions.count("deleted"), "alias", "aliases")}, '
               f'kept {actions.count("kept")}')
    failed = actions.count('failed')
    if failed:
        raise attach(_failed_deletes(failed), Fact('Done', summary))
    return ok(summary)
