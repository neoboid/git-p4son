"""Changelist aliases, stored in .git-p4son/aliases/<name>.toml, still read from the old .git-p4son/changelists/."""

import os
import re
import tomllib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NamedTuple, TypeVar

from . import CONFIG_DIR
from .common import CommandError
from .config import ensure_config_dir
from .log import log
from .toml_writer import format_toml
from .words import command

_Read = TypeVar('_Read')


@dataclass(frozen=True)
class Record:
    """What an alias made by new records about its CL: the base, and the commits since it the CL includes."""
    base: str
    # What base resolved to at the last new or update.
    base_commit: str
    # The included commits' identities, in order: their jj change IDs, or with git their author dates.
    included: list[str]
    # The identity of an inserted catch-up commit the CL doesn't include yet, so a rerun still shelves it alone.
    catch_up: str = ''

    @property
    def shelved(self) -> bool:
        """Whether the CL has a shelf, as only a shelve sets base_commit."""
        return self.base_commit != ''


class Review(NamedTuple):
    """The review tool an alias records for its CL, and whether the tool has run for it yet."""
    alias: str
    tool: str
    started: bool


class _Alias(NamedTuple):
    changelist: str
    change: str | None
    record: Record | None
    review_tool: str | None = None
    review_started: bool = False
    # One shelf per commit, or one for the whole change.
    per_commit: bool = True


RESERVED_KEYWORDS = frozenset({'last-synced', 'head', 'branch'})

# ASCII letters, digits, hyphen, underscore and dot, not starting or ending with a dot.
_ALIAS_NAME_RE = re.compile(r'^[A-Za-z0-9_-]([A-Za-z0-9._-]*[A-Za-z0-9_-])?$')

# jj change IDs are written with the letters k to z.
_CHANGE_ID_RE = re.compile(r'[k-z]+')

# Windows device names: opening one hits the device instead of creating a file.
_WINDOWS_RESERVED_NAMES = frozenset(
    {'con', 'prn', 'aux', 'nul'}
    | {f'com{i}' for i in range(1, 10)}
    | {f'lpt{i}' for i in range(1, 10)})


def branch_to_alias(branch_name: str) -> str:
    """Sanitize a branch name for use as an alias filename, in lowercase."""
    return branch_name.replace('/', '-').lower()


def branch_alias(branch_name: str) -> str | None:
    """The alias a branch name maps to, or None if that is a reserved keyword."""
    alias = branch_to_alias(branch_name)
    return None if alias in RESERVED_KEYWORDS else alias


def alias_for(name: str) -> str:
    """The alias a branch or bookmark name suggests; raise CommandError if that is a reserved keyword."""
    alias = branch_alias(name)
    if alias is None:
        raise CommandError(
            f'Branch "{name}" resolves to reserved keyword "{branch_to_alias(name)}"')
    return alias


def validate_alias_name(name: str, kind: str = 'alias') -> str | None:
    """An error message if name is not valid as the name of an alias, or of kind, else None."""
    if not name:
        return f'{kind.capitalize()} name cannot be empty'
    if name in RESERVED_KEYWORDS:
        return f'{kind.capitalize()} name "{name}" is a reserved keyword'
    if not _ALIAS_NAME_RE.match(name):
        return (
            f'Invalid {kind} name "{name}": must contain only letters, digits, '
            'hyphens, underscores, and dots, and must not start or end with a dot')
    if name.isdigit():
        # Digit strings are taken as changelist numbers, so such a name could never be used.
        return (
            f'Invalid {kind} name "{name}": an all-digit name would be '
            'indistinguishable from a changelist number')
    if name.split('.', 1)[0].lower() in _WINDOWS_RESERVED_NAMES:
        return (
            f'Invalid {kind} name "{name}": reserved device name on Windows')
    return None


def _aliases_dir(workspace_dir: str) -> str:
    return os.path.join(workspace_dir, CONFIG_DIR, 'aliases')


def _old_aliases_dir(workspace_dir: str) -> str:
    return os.path.join(workspace_dir, CONFIG_DIR, 'changelists')


def _alias_paths(name: str, workspace_dir: str) -> tuple[str, str]:
    """Validate name, lowercased, and return its path in the store and in the old one; raise CommandError if invalid."""
    name = name.lower()
    error = validate_alias_name(name)
    if error:
        raise CommandError(error)
    return (os.path.join(_aliases_dir(workspace_dir), f'{name}.toml'),
            os.path.join(_old_aliases_dir(workspace_dir), name))


def _no_alias(name: str) -> CommandError:
    return CommandError(f'No changelist alias found: {name}. '
                        f'See "{command()} alias list".')


def _read_record(data: dict[str, Any]) -> Record | None:
    """The record in an alias file's data, or None unless every key holds its type."""
    base, base_commit, included, catch_up = (data.get(key)
                                             for key in ('base', 'base_commit', 'included', 'catch_up'))
    if (isinstance(base, str) and isinstance(base_commit, str) and isinstance(included, list)
            and all(isinstance(identity, str) for identity in included) and isinstance(catch_up, str | None)):
        return Record(base, base_commit, included, catch_up or '')
    return None


def _read_alias_file(path: str, name: str) -> _Alias:
    """The changelist, jj change and record an alias file holds; raise CommandError if it has no changelist."""
    with open(path, 'rb') as f:
        try:
            data = tomllib.load(f)
        except tomllib.TOMLDecodeError as error:
            raise CommandError(f'{path} is not valid TOML: {error}') from error
    changelist = data.get('changelist')
    if type(changelist) is not int:
        raise CommandError(
            f'Changelist alias "{name}" has no changelist number')
    change = data.get('change')
    valid = isinstance(change, str) and _CHANGE_ID_RE.fullmatch(change)
    review_tool = data.get('review_tool')
    return _Alias(str(changelist), change if valid else None, _read_record(data),
                  review_tool if isinstance(review_tool, str) else None,
                  review_started=data.get('review_started') is True, per_commit=data.get('per_commit') is not False)


def _read_old_alias(path: str, name: str) -> str:
    """The changelist number in an old store's alias file; raise CommandError if it is empty."""
    with open(path, 'r') as f:
        content = f.read().strip()
    if not content:
        raise CommandError(f'Changelist alias "{name}" is empty')
    return content


def _remove_old_alias(old_path: str, workspace_dir: str) -> None:
    """Remove an alias from the old store, and the old store once it is empty."""
    if os.path.exists(old_path):
        os.remove(old_path)
    try:
        os.rmdir(_old_aliases_dir(workspace_dir))
    except OSError:
        pass


def _write_alias(name: str, alias: _Alias, workspace_dir: str, remove_old: bool = True) -> None:
    """Write alias under name, and remove the old store's copy of it unless not remove_old."""
    path, old_path = _alias_paths(name, workspace_dir)
    changelist, change, record = alias.changelist, alias.change, alias.record
    if not changelist.isdigit():
        raise CommandError(f'Invalid changelist number: {changelist}')
    ensure_config_dir(workspace_dir)
    aliases_dir = _aliases_dir(workspace_dir)
    if not os.path.isdir(aliases_dir):
        log.info(f'Creating {aliases_dir}')
        os.makedirs(aliases_dir, exist_ok=True)
    data: dict[str, int | str | bool | list[str]] = {
        'changelist': int(changelist)}
    if change is not None:
        data['change'] = change
    if record is not None:
        data |= {'base': record.base, 'base_commit': record.base_commit,
                 'included': record.included}
        if record.catch_up:
            data['catch_up'] = record.catch_up
    if alias.review_tool is not None:
        data['review_tool'] = alias.review_tool
        data['review_started'] = alias.review_started
    if not alias.per_commit:
        data['per_commit'] = False
    with open(path, 'w', encoding='utf-8') as f:
        f.write(format_toml(data))
    if remove_old:
        _remove_old_alias(old_path, workspace_dir)


def _listed(directory: str, suffix: str, read: Callable[[str, str], _Read], as_stored: bool = False
            ) -> dict[str, _Read]:
    """The readable aliases in a store directory, by name; files that hold none are left out.

    Unless as_stored, a file that its lowercased name doesn't reach, as an older version saved it, is left out too,
    until alias clean renames it."""
    if not os.path.isdir(directory):
        return {}
    aliases = {}
    for entry in os.listdir(directory):
        path = os.path.join(directory, entry)
        name = entry.removesuffix(suffix)
        if not as_stored:
            name = name.lower()
        reached = os.path.join(directory, name + suffix)
        # A case-insensitive file system reaches Feat.toml as feat.toml; HEAD.toml lowercases to a reserved name.
        if (not entry.endswith(suffix) or not os.path.isfile(path) or validate_alias_name(name)
                or not (as_stored or os.path.exists(reached) and os.path.samefile(reached, path))):
            continue
        try:
            aliases[name] = read(path, name)
        except CommandError:
            continue
    return aliases


def _records(workspace_dir: str) -> dict[str, _Alias]:
    return _listed(_aliases_dir(workspace_dir), '.toml', _read_alias_file)


def _listed_new(workspace_dir: str) -> dict[str, str]:
    return {name: alias.changelist for name, alias in _records(workspace_dir).items()}


def _listed_old(workspace_dir: str) -> dict[str, str]:
    return _listed(_old_aliases_dir(workspace_dir), '', _read_old_alias)


def check_alias_usable(name: str, workspace_dir: str, force: bool) -> None:
    """Raise CommandError unless name is a valid alias that is free, or force is set."""
    path, old_path = _alias_paths(name, workspace_dir)
    if not force and (os.path.exists(path) or os.path.exists(old_path)):
        raise CommandError(
            f'Alias "{name}" already exists (use -f/--force to overwrite)')


def save_changelist_alias(name: str, changelist: str, workspace_dir: str, force: bool,
                          change: str | None = None, record: Record | None = None,
                          review_tool: str | None = None, per_commit: bool = True) -> None:
    """Save a changelist under an alias, moving the record of change to it; raise CommandError if not usable."""
    check_alias_usable(name, workspace_dir, force)
    if change is not None:
        for other, alias in _records(workspace_dir).items():
            if alias.change == change and other != name.lower():
                _write_alias(other, alias._replace(change=None), workspace_dir)
    _write_alias(name, _Alias(changelist, change, record,
                 review_tool, per_commit=per_commit), workspace_dir)


def find_record(changelist: str, workspace_dir: str) -> tuple[str, Record] | None:
    """The alias of changelist that holds a record, with the record, or None."""
    return next(((name, alias.record) for name, alias in sorted(_records(workspace_dir).items())
                 if alias.changelist == changelist and alias.record is not None), None)


def update_record(name: str, record: Record, workspace_dir: str) -> None:
    """Replace the record an alias holds, keeping its changelist and jj change; raise CommandError if there is none."""
    path, _ = _alias_paths(name, workspace_dir)
    if not os.path.exists(path):
        raise _no_alias(name)
    _write_alias(name, _read_alias_file(
        path, name)._replace(record=record), workspace_dir)


def find_review(changelist: str, workspace_dir: str) -> Review | None:
    """The review an alias of changelist records, or None for a CL no alias records as a review."""
    return next((Review(name, alias.review_tool, alias.review_started)
                 for name, alias in sorted(_records(workspace_dir).items())
                 if alias.changelist == changelist and alias.review_tool is not None), None)


def alias_review(name: str, workspace_dir: str) -> Review | None:
    """The review alias name records, or None if it records no review tool; raise CommandError if there is no alias."""
    alias = _load_alias(name, workspace_dir)
    return None if alias.review_tool is None else Review(name, alias.review_tool, alias.review_started)


def set_review_tool(name: str, tool: str, workspace_dir: str) -> None:
    """Record tool in alias name as the tool of a review that exists; raise CommandError if there is no alias."""
    _write_alias(name, _load_alias(name, workspace_dir)._replace(
        review_tool=tool, review_started=True), workspace_dir)


def find_per_commit(changelist: str, workspace_dir: str) -> bool:
    """Whether the CL is shelved once per commit: unless an alias of it records one shelf for the whole change."""
    return all(alias.per_commit for alias in _records(workspace_dir).values() if alias.changelist == changelist)


def set_per_commit(changelist: str, per_commit: bool, workspace_dir: str) -> None:
    """Record in every alias of changelist whether it is shelved once per commit."""
    for name, alias in _records(workspace_dir).items():
        if alias.changelist == changelist and alias.per_commit != per_commit:
            _write_alias(name, alias._replace(
                per_commit=per_commit), workspace_dir)


def record_review_tool(changelist: str, tool: str, workspace_dir: str) -> None:
    """Record tool in every alias of changelist as the tool of a review it hasn't run for yet."""
    for name, alias in _records(workspace_dir).items():
        if alias.changelist == changelist:
            _write_alias(name, alias._replace(
                review_tool=tool, review_started=False), workspace_dir)


def has_alias(changelist: str, workspace_dir: str) -> bool:
    """Whether an alias in the store records changelist."""
    return changelist in _listed_new(workspace_dir).values()


def mark_review_started(name: str, workspace_dir: str) -> None:
    """Record that the review tool has run for the CL of alias name."""
    path, _ = _alias_paths(name, workspace_dir)
    _write_alias(name, _read_alias_file(path, name)._replace(
        review_started=True), workspace_dir)


def alias_changes(workspace_dir: str) -> dict[str, str]:
    """The jj change each alias records, by alias name, for the aliases that record one."""
    return {name: alias.change for name, alias in _records(workspace_dir).items() if alias.change is not None}


def aliases_by_change(workspace_dir: str) -> dict[str, str]:
    """The alias that records each jj change, the first by name where several do."""
    by_change: dict[str, str] = {}
    for name, change in sorted(alias_changes(workspace_dir).items()):
        by_change.setdefault(change, name)
    return by_change


def alias_for_change(change: str, workspace_dir: str) -> str | None:
    """The alias that records change, or None."""
    return aliases_by_change(workspace_dir).get(change)


def _load_alias(name: str, workspace_dir: str) -> _Alias:
    """Everything a named alias holds, from the new store before the old; raise CommandError if there is none."""
    path, old_path = _alias_paths(name, workspace_dir)
    if os.path.exists(path):
        return _read_alias_file(path, name)
    if os.path.exists(old_path):
        return _Alias(_read_old_alias(old_path, name), None, None)
    raise _no_alias(name)


def load_changelist_alias(name: str, workspace_dir: str) -> str:
    """Load a changelist number from a named alias; raise CommandError if there is none."""
    return _load_alias(name, workspace_dir).changelist


def changelist_alias_exists(name: str, workspace_dir: str) -> bool:
    """Whether an alias of that name is in either store; raise CommandError if the name is invalid."""
    return any(os.path.exists(path) for path in _alias_paths(name, workspace_dir))


def list_changelist_aliases(workspace_dir: str) -> list[tuple[str, str]]:
    """Return all changelist aliases as sorted (name, changelist) tuples."""
    aliases = _listed_old(workspace_dir) | _listed_new(workspace_dir)
    return sorted(aliases.items())


def delete_changelist_alias(name: str, workspace_dir: str) -> None:
    """Delete a changelist alias from both stores; raise CommandError if there is none."""
    path, old_path = _alias_paths(name, workspace_dir)
    if not os.path.exists(path) and not os.path.exists(old_path):
        raise _no_alias(name)
    if os.path.exists(path):
        os.remove(path)
    _remove_old_alias(old_path, workspace_dir)


def rename_changelist_alias(old: str, new: str, workspace_dir: str, force: bool) -> str:
    """Move alias old, with all it records, to new, and return its changelist.

    Raises CommandError if old doesn't exist, new is old, or new is invalid or, without force, taken."""
    alias = _load_alias(old, workspace_dir)
    if new.lower() == old.lower():
        raise CommandError(
            f'Alias "{old}" is already named {new.lower()}, as alias names ignore case')
    check_alias_usable(new, workspace_dir, force)
    _write_alias(new, alias, workspace_dir)
    delete_changelist_alias(old, workspace_dir)
    return alias.changelist


def _free_name(name: str, taken: Callable[[str], bool]) -> str:
    """name lowercased, or with -1, -2 and so on appended, the first that is a valid alias name and not taken."""
    base = candidate = name.lower()
    number = 0
    while validate_alias_name(candidate) is not None or taken(candidate):
        number += 1
        candidate = f'{base}-{number}'
    return candidate


def unreadable_aliases(workspace_dir: str) -> list[str]:
    """The aliases in the store whose file holds no changelist, by name."""
    directory = _aliases_dir(workspace_dir)
    if not os.path.isdir(directory):
        return []
    unreadable = []
    for entry in sorted(os.listdir(directory)):
        name = entry.removesuffix('.toml')
        path = os.path.join(directory, entry)
        if not entry.endswith('.toml') or not os.path.isfile(path) or validate_alias_name(name) is not None:
            continue
        try:
            _read_alias_file(path, name)
        except CommandError:
            unreadable.append(name)
    return unreadable


def lowercase_aliases(workspace_dir: str) -> list[tuple[str, str]]:
    """Rename each alias in the store whose name an older version allowed but isn't lowercase, or is reserved once
    lowercased, to a free lowercase name, and return (old, new) for each.

    Raises CommandError if a rename fails."""
    directory = _aliases_dir(workspace_dir)
    if not os.path.isdir(directory):
        return []
    entries = sorted(entry for entry in os.listdir(directory)
                     if entry.endswith('.toml') and os.path.isfile(os.path.join(directory, entry)))
    # Every file counts, as a case-insensitive file system takes Head-1.toml for head-1.toml.
    taken = Counter(entry.removesuffix('.toml').lower() for entry in entries)
    renamed: list[tuple[str, str]] = []
    for entry in entries:
        name = entry.removesuffix('.toml')
        # Never an alias name, or already lowercase and valid.
        if validate_alias_name(name) is not None or (name == name.lower() and validate_alias_name(name) is None):
            continue
        taken[name.lower()] -= 1
        new = _free_name(name, lambda candidate: taken[candidate] > 0)
        try:
            os.replace(os.path.join(directory, entry),
                       os.path.join(directory, f'{new}.toml'))
        except OSError as error:
            done = ', '.join(f'{old} -> {to}' for old, to in renamed)
            before = f'. Renamed before it: {done}' if renamed else ''
            raise CommandError(
                f'Could not rename alias {name} to {new}: {error}{before}') from error
        taken[new] += 1
        renamed.append((name, new))
    return renamed


def migrate_changelist_aliases(workspace_dir: str) -> list[tuple[str, str]]:
    """Move the aliases in the old store to the new one, and return (old, new) name for each moved.

    An alias in both stores under the same name keeps the new one, as reads do; any other name the store holds gets
    a free one."""
    old_dir = _old_aliases_dir(workspace_dir)
    current = {name.lower() for name in _listed_new(workspace_dir)}
    old = sorted(_listed(old_dir, '', _read_old_alias, as_stored=True).items())
    # The old aliases still to move keep their own names free.
    waiting = Counter(name.lower() for name, _ in old)
    taken = set(current)
    moved = []
    for name, changelist in old:
        waiting[name.lower()] -= 1
        if name not in current:
            new = _free_name(
                name, lambda candidate: candidate in taken or waiting[candidate] > 0)
            # Not removing the old store's copy of new, which may be another alias still to move.
            _write_alias(new, _Alias(changelist, None, None),
                         workspace_dir, remove_old=False)
            taken.add(new)
            moved.append((name, new))
        os.remove(os.path.join(old_dir, name))
    try:
        os.rmdir(old_dir)
    except OSError:
        pass
    return moved
