"""Split users: the Perforce users whose changelists sync commits separately."""

import argparse

from .common import CommandError
from .config import get_setting, set_setting_in_place
from .jobs import Result, attach, job, ok, show
from .log import plural
from .words import command
from .report import Items
from .perforce import get_existing_p4_users, get_p4_user

# Substituted with the current p4 user on each use, so the list can be shared.
USER_PLACEHOLDER = '$(user)'


def get_split_users(workspace_dir: str) -> list[str]:
    """The configured split users in order; raise ConfigError if malformed."""
    return get_setting(workspace_dir, 'sync', 'split-users', list[str], [])


def set_split_users(workspace_dir: str, users: list[str]) -> None:
    """Replace the configured split users."""
    set_setting_in_place(workspace_dir, 'sync', 'split-users', users)


def is_self_split(workspace_dir: str) -> bool:
    """Whether the split users include $(user)."""
    return USER_PLACEHOLDER in get_split_users(workspace_dir)


def set_self_split(workspace_dir: str, enabled: bool) -> None:
    """Add $(user) after the other split users, or remove it."""
    users = [user for user in get_split_users(workspace_dir)
             if user != USER_PLACEHOLDER]
    if enabled:
        users.append(USER_PLACEHOLDER)
    set_split_users(workspace_dir, users)


def current_p4_user(workspace_dir: str) -> str | None:
    """The current Perforce user, or None when p4 cannot tell."""
    try:
        return get_p4_user(workspace_dir)
    except (CommandError, OSError):
        return None


def _unique(names: list[str]) -> list[str]:
    """The names in order, dropping later ones that differ only in case."""
    unique: list[str] = []
    seen: set[str] = set()
    for name in names:
        if name.lower() not in seen:
            seen.add(name.lower())
            unique.append(name)
    return unique


def resolve_split_users(users: list[str], workspace_dir: str) -> list[str]:
    """Substitute the current Perforce user for $(user) and drop repeats.

    Raises CommandError, after p4's own message if any, when $(user) cannot be resolved."""
    if USER_PLACEHOLDER not in users:
        return _unique(users)
    current = None
    said: list[str] = []
    try:
        current = get_p4_user(workspace_dir)
    except (CommandError, OSError) as error:
        said = getattr(error, 'stderr', None) or [str(error)]
    if not current:
        refusal = CommandError(
            f'Cannot determine the current Perforce user for '
            f'{USER_PLACEHOLDER} in the split users. Check the p4 '
            'connection, or pass --no-split to sync without the '
            'configured split users.')
        raise attach(refusal, Items('p4 said', said)) if said else refusal
    return _unique([current if user == USER_PLACEHOLDER else user
                    for user in users])


@job('Split users')
def _list(workspace_dir: str) -> Result[int]:
    """Show the configured split users."""
    users = get_split_users(workspace_dir)
    if not users:
        return ok(f'None configured. Add yourself with: {command()} sync-split-users add --me', 0)
    # If the p4 user lookup fails, show the placeholder bare.
    current = (current_p4_user(workspace_dir)
               if USER_PLACEHOLDER in users else None)
    show(Items('Configured', [f'{user} ({current})' if user == USER_PLACEHOLDER and current else user
                              for user in users]))
    return ok(plural(len(users), 'split user'), 0)


def _requested(names: list[str], me: bool) -> list[str]:
    """The names given on the command line, --me as $(user) first, without repeats.

    Raises CommandError if there are none."""
    requested = _unique(([USER_PLACEHOLDER] if me else []) + names)
    if not requested:
        raise CommandError('Give one or more user names, or --me for yourself')
    return requested


@job('Checking Perforce users')
def check_p4_users(names: list[str], workspace_dir: str) -> Result[dict[str, str]]:
    """Map names to their server spelling; raise CommandError if any is unknown."""
    existing = {user.lower(): user
                for user in get_existing_p4_users(names, workspace_dir)}
    unknown = [name for name in names if name.lower() not in existing]
    if len(unknown) == 1:
        raise CommandError(f'No such Perforce user: {unknown[0]}')
    if unknown:
        raise CommandError(f'No such Perforce users: {", ".join(unknown)}')
    canonical = {name: existing[name.lower()] for name in names}
    return ok(', '.join(canonical.values()), canonical)


def canonical_split_users(names: list[str], workspace_dir: str) -> list[str]:
    """Return names as the server spells them; raise CommandError if any is unknown."""
    # $(user) is resolved on use, so it is not checked.
    real = [name for name in names if name != USER_PLACEHOLDER]
    if not real:
        return names
    checked = check_p4_users(real, workspace_dir)
    return [checked.get(name, name) for name in names]


@job('Adding split users')
def _add(workspace_dir: str, names: list[str], me: bool) -> Result[int]:
    """Add users to the split users, all or none of them."""
    # Check every name before writing.
    requested = canonical_split_users(_requested(names, me), workspace_dir)
    users = get_split_users(workspace_dir)
    present = {user.lower() for user in users}
    added = [name for name in requested if name.lower() not in present]
    already = [name for name in requested if name.lower() in present]
    report = [Items('Already split users', already)] if already else []
    if not added:
        return ok('Nothing to add', 0, report=report)
    set_split_users(workspace_dir, users + added)
    return ok(f'Added {", ".join(added)}', 0, report=report)


@job('Removing split users')
def _delete(workspace_dir: str, names: list[str], me: bool) -> Result[int]:
    """Remove users from the split users, all or none of them."""
    requested = _requested(names, me)
    users = get_split_users(workspace_dir)
    present = {user.lower() for user in users}
    missing = [name for name in requested if name.lower() not in present]
    if missing:
        error = CommandError(f'Not a split user: {missing[0]}' if len(missing) == 1 else
                             f'Not split users: {", ".join(missing)}')
        # An easy slip, since list shows your name next to $(user).
        current = (current_p4_user(workspace_dir)
                   if USER_PLACEHOLDER in users else None)
        if current and current.lower() in {name.lower() for name in missing}:
            error.add_note(
                f'{USER_PLACEHOLDER} stands for {current}, remove it with --me')
        raise error
    removed = {name.lower() for name in requested}
    set_split_users(workspace_dir,
                    [user for user in users if user.lower() not in removed])
    return ok(f'Removed {", ".join(user for user in users if user.lower() in removed)}', 0)


def sync_split_users_command(args: argparse.Namespace) -> int:
    """Execute the sync-split-users command."""
    if args.split_users_action == 'add':
        return _add(args.workspace_dir, args.names, args.me)
    if args.split_users_action == 'delete':
        return _delete(args.workspace_dir, args.names, args.me)
    return _list(args.workspace_dir)
