"""The words a backend's messages and completions use for its ideas."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from .common import CommandError


_COMMANDS = {'git': 'git p4son', 'jj': 'jj p4son'}
_named = ['git']


def command() -> str:
    """The command line that runs git-p4son, as messages name it: jj p4son while the jj backend runs a command."""
    return _COMMANDS[_named[-1]]


@contextmanager
def naming(backend: str) -> Iterator[None]:
    """Have messages name backend's command line while the block runs."""
    _named.append(backend)
    try:
        yield
    finally:
        _named.pop()


@dataclass(frozen=True)
class Words:
    """A backend's words: its tool, what it calls a branch, and where a change's default message comes from."""
    tool: str
    branch: str
    message_source: str


def named_base(base: str, words: Words, exists: Callable[[str], bool], names_at: Callable[[str], list[str]]) -> str:
    """The branch or bookmark base names, or the one at the commit it names; raise CommandError otherwise."""
    if exists(base):
        return base
    names = names_at(base)
    if len(names) != 1:
        at = f' Its commit has {", ".join(sorted(names))}.' if names else ''
        raise CommandError(
            f'-b {base} names no {words.branch}, and the CL records its base by name, as a commit goes stale after '
            f'a sync and rebase. Pass the {words.branch} the change is based on.{at}')
    return names[0]


def several_nearest(names: list[str], change: str, words: Words) -> CommandError:
    """The error for several branches or bookmarks on the nearest commits below change, for a base without -b."""
    kind = 'branches' if words.branch == 'branch' else f'{words.branch}s'
    return CommandError(f'-b is required, as {", ".join(names)} are the nearest {kind} below {change}. '
                        'Name the one it starts from.')


def base_below_sync_tip(base: str, sync_branch: str, words: Words, named: bool) -> CommandError:
    """The error for a base that does not contain the tip of sync_branch; named if it is a branch or bookmark."""
    fix = ''
    if named and words.tool == 'git':
        # Rebasing a stack from its top leaves the branches below where they were, unless --update-refs moves them,
        # which it no longer can once the top is rebased.
        fix = (f', or if {base} is the branch below in a stack, point it at its rebased commit, such as with '
               f'"git branch -f {base} <commit>". Rebasing a stack from its top with --update-refs keeps the '
               'branches below with it')
    elif named:
        fix = f', or if {base} is a {words.branch} left behind, rebase it onto {sync_branch}'
    return CommandError(
        f'The base {base} does not contain the latest {sync_branch}, so the commits since it take in more than the '
        f'change. Name a base on {sync_branch} or above it{fix}.')


def base_not_below(base: str, change: str, words: Words, recorded: bool) -> CommandError:
    """The error for a base that is not an ancestor of change; recorded if the alias records it, so -b can't name
    another."""
    if words.tool == 'git':
        # A plain rebase onto an amended base replays the base's old commits too.
        rebase = (f'rebase {change}\'s own commits onto {base}, such as with "git rebase --onto {base} <old base> '
                  f'{change}", <old base> being the commit {change} was built on')
    else:
        rebase = f'rebase {change} onto {base}'
    fix = rebase[:1].upper() + rebase[1:]
    if not recorded:
        fix = f'Name the base {change} starts from, or {rebase}'
    return CommandError(
        f'The base {base} is not below {change}, such as after {base} was amended or rebased, or {change} was made '
        f'from elsewhere. {fix}.')


def has_merge(change: str, merge: str, sync_branch: str, words: Words) -> CommandError:
    """The error for a change with a merge commit, merge, above sync_branch."""
    # git's rebase replays a merge's commits in a line; jj's keeps the merge.
    fix = (f'Rebase it onto {sync_branch} instead of merging.' if words.tool == 'git' else
           f'Put its changes in a line on {sync_branch} instead: move the side that isn\'t in {sync_branch}\'s '
           'history onto the other parent with "jj rebase -s", then drop the parent left over with '
           '"jj simplify-parents".')
    return CommandError(f'{change} has a merge commit, {merge[:7]}, above {sync_branch}. A changelist is made from '
                        f'a straight line of commits. {fix}')


def no_sync_branch(sync_branch: str, words: Words) -> CommandError:
    """The error for a sync branch or bookmark that doesn't exist."""
    return CommandError(
        f'There is no sync {words.branch} {sync_branch}, which {command()} sync commits onto. Set [sync] branch in '
        f'.git-p4son/config.toml to the {words.branch} you sync onto, such as after renaming it.')


def not_on_sync_tip(change: str, sync_branch: str, words: Words) -> CommandError:
    """The error for a change that does not contain the tip of sync_branch."""
    return CommandError(
        f'{change} is not based on the latest {sync_branch}, which is what Perforce last synced the workspace to. '
        f'Rebase it onto {sync_branch}, or onto a {words.branch} that is rebased on it.')
