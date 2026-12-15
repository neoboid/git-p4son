"""Init command: sets up a git repository inside a Perforce workspace."""

import argparse
import os
import shutil
from dataclasses import dataclass

from . import jj
from .backend import workspace_lock
from .common import CommandError
from .config import set_setting_in_place
from .depot import (
    WORKSPACE_DEPOT_ROOT,
    check_depot_root,
    expand_depot_root,
    get_depot_root,
    subdirectory_depot_root,
)
from .jobs import Job, Result, ask, asks_frontend, given_answers, job, ok, taking_defaults, warn
from .log import log, plural
from .words import command, naming
from .perforce import find_client_spec
from .questions import Question, yes_no
from .render import JsonLinesRenderer
from .report import Items
from .skill import install_skill, is_claude_code_installed, is_skill_installed
from .git import (
    add_files,
    branch_exists,
    commit,
    get_current_branch,
    has_commits,
    init_repo,
    is_workspace_dir,
    list_branches,
)
from .sync_branch import DEFAULT_SYNC_BRANCH, get_sync_branch_setting
from .sync_split_users import current_p4_user, is_self_split, set_self_split
from .writable import is_writable_mode, set_writable_mode


def _select_depot_root(client_name: str, cwd: str,
                       p4_workspace_root: str) -> str | None:
    """Ask for a depot root template to store until p4 accepts one, or None to abort.

    Raises CommandError for a depot root given or defaulted that p4 does not accept, as taking it again would get the
    same."""
    roots = {'workspace': WORKSPACE_DEPOT_ROOT}
    cwd_root = subdirectory_depot_root(cwd, p4_workspace_root)
    if cwd_root:
        roots['subdir'] = cwd_root
    question = Question('depot-root', 'Select the depot path that git-p4son should sync:',
                        (*roots, 'quit'), 'subdir' if cwd_root else 'workspace',
                        tuple(f'{expand_depot_root(root, client_name)}/...' for root in roots.values()) + ('',))
    while True:
        choice = ask(question)
        if choice is None or choice == 'quit':
            return None
        if check_depot_root(roots[choice], client_name, cwd):
            return roots[choice]
        if not asks_frontend(question.key):
            raise CommandError(f'The depot root {choice} is not valid')


@job('Finding depot root')
def _find_depot_root(client_name: str, cwd: str) -> Result[str | None]:
    depot_root = get_depot_root(cwd)
    if depot_root:
        return ok(f'{expand_depot_root(depot_root, client_name)}/...', depot_root)
    return ok('None configured')


def _given_depot_root(given: str, cwd: str, p4_workspace_root: str) -> str:
    """The depot root template --depot-root names.

    Raises CommandError for subdir at the workspace root."""
    if given == 'workspace':
        return WORKSPACE_DEPOT_ROOT
    root = subdirectory_depot_root(cwd, p4_workspace_root)
    if root is None:
        raise CommandError(
            f'--depot-root {given}: init runs at the workspace root, which has no subdirectory to sync')
    return root


@job('Validating depot root')
def _validate_depot_root(depot_root: str, client_name: str, cwd: str,
                         given: tuple[str, str] | None = None) -> Result[bool]:
    """Whether p4 accepts the depot root set.

    Raises CommandError when it does and the root given, as (option value, template), differs from it."""
    if not check_depot_root(depot_root, client_name, cwd):
        return ok('Not valid, choose another', False)
    if given is not None and expand_depot_root(given[1], client_name) != expand_depot_root(depot_root, client_name):
        error = CommandError(f'--depot-root {given[0]}: the depot root is already '
                             f'{expand_depot_root(depot_root, client_name)}/..., not '
                             f'{expand_depot_root(given[1], client_name)}/...')
        error.add_note(
            'To sync another part of the workspace, change [depot] root in .git-p4son/config.toml')
        raise error
    return ok('Valid', True)


@job('Configuring depot root')
def _choose_depot_root(client_name: str, cwd: str, p4_workspace_root: str) -> Result[None]:
    depot_root = _select_depot_root(client_name, cwd, p4_workspace_root)
    if not depot_root:
        error = CommandError('No depot root selected, aborting')
        error.add_note(
            'Give it up front with --depot-root workspace or --depot-root subdir')
        raise error
    set_setting_in_place(cwd, 'depot', 'root', depot_root)
    return ok(f'{expand_depot_root(depot_root, client_name)}/...')


def _configure_depot_root(client_name: str, cwd: str, p4_workspace_root: str, given: str | None = None) -> None:
    """Configure depot root: validate existing or prompt for new; raise CommandError if none is chosen."""
    wanted = None if given is None else (
        given, _given_depot_root(given, cwd, p4_workspace_root))
    depot_root = _find_depot_root(client_name, cwd)
    if depot_root and _validate_depot_root(depot_root, client_name, cwd, wanted):
        return
    _choose_depot_root(client_name, cwd, p4_workspace_root)


def _ask_yes_no(question: Question) -> bool | None:
    """The answer to a yes or no question; None when none answers it."""
    answer = ask(question)
    return None if answer is None else answer == 'yes'


def _setting(current: bool, enabled: bool | None) -> str:
    return f'{"on" if current else "off"} (unchanged)' if enabled is None or enabled == current else \
        'on' if enabled else 'off'


@job('Configuring writable mode')
def _configure_writable_mode(cwd: str) -> Result[tuple[bool, bool]]:
    """Ask for the writable mode setting and save it; returns (enabled, changed)."""
    current = is_writable_mode(cwd)
    enabled = _ask_yes_no(yes_no('writable-mode', 'Keep git-tracked files writable?', current, (
        'Writable mode keeps git-tracked files writable, so they can be',
        'edited without p4 edit. Git-ignored files stay read-only.')))
    message = _setting(current, enabled)
    if enabled is None or enabled == current:
        return ok(message, (current, False))
    set_writable_mode(cwd, enabled)
    return ok(message, (enabled, True))


@job('Configuring split users')
def _configure_split_users(cwd: str) -> Result[None]:
    """Ask whether to split out the current user's changelists and save it."""
    user = current_p4_user(cwd)
    if not user:
        return warn('Cannot determine the current Perforce user, skipping')
    current = is_self_split(cwd)
    enabled = _ask_yes_no(yes_no('split-self', f'Sync your own changelists ({user}) individually?', current, (
        'Split users have each of their submitted changelists synced into',
        'its own commit, so your own submits show up in git as separate',
        f'commits. Split out other users with: {command()} sync-split-users add NAME')))
    if enabled is not None and enabled != current:
        set_self_split(cwd, enabled)
    return ok(_setting(current, enabled))


@job('Finding sync branch')
def _configure_sync_branch(cwd: str, new_repo: bool, given: str | None = None) -> Result[None]:
    """Record [sync] branch: the one given, else unless set, the one _pick_sync_branch picks."""
    branch: str | None = given
    if given is not None:
        if not branch_exists(given, cwd):
            raise CommandError(
                f'--sync-branch {given}: there is no local branch of that name')
    elif (setting := get_sync_branch_setting(cwd)) is not None:
        return ok(setting)
    else:
        branch = _pick_sync_branch(cwd, new_repo)
    if branch is None:
        return warn('No sync branch chosen. Set [sync] branch in .git-p4son/config.toml before syncing.')
    set_setting_in_place(cwd, 'sync', 'branch', branch)
    return ok(f'{branch}, saved as [sync] branch in .git-p4son/config.toml, where you can change it')


def _pick_sync_branch(cwd: str, new_repo: bool) -> str | None:
    """HEAD's branch in a new repo, else main, else HEAD's, else one picked; None if none is."""
    head = get_current_branch(cwd)
    # In an existing repo, HEAD may be on a feature branch, so main comes first there.
    if new_repo and head is not None:
        return head
    if branch_exists(DEFAULT_SYNC_BRANCH, cwd):
        return DEFAULT_SYNC_BRANCH
    if head is not None:
        return head
    branches = list_branches(cwd)
    return ask(Question('sync-branch', 'Select the branch sync commits onto:', tuple(branches),
                        numbered=True)) if branches else None


@job('Configuring Claude Code skill')
def _configure_claude_skill(given: bool | None = None) -> Result[None]:
    """Offer to install or refresh the Claude Code skill, if Claude Code is present, unless given says not to."""
    if not is_claude_code_installed():
        return ok('Claude Code not found, skipping')
    if is_skill_installed():
        if given is False:
            return ok('Installed, not refreshed')
        install_skill()
        return ok('Installed (refreshed)')
    if _ask_yes_no(yes_no('claude-skill', 'Install the Claude Code skill?', False, (
            'The Claude Code skill teaches AI agents how to use git-p4son.',
            'It is installed for your user, not in the workspace.'))):
        return ok(f'Installed to {install_skill()}')
    return ok('Not installed')


def _configure_jj(cwd: str) -> bool:
    """Offer to colocate jj and to add the jj p4son alias, with a supported jj; returns whether to colocate."""
    colocate = _offer_jj(cwd)
    if colocate is not None:
        _configure_jj_alias(cwd, colocate)
    return bool(colocate)


@job('Configuring jj')
def _offer_jj(cwd: str) -> Result[bool | None]:
    """Offer to colocate jj, with a supported jj; returns whether to colocate, or None to leave jj out."""
    if not jj.is_supported(cwd):
        return ok(f'jj {jj.MIN_VERSION} or newer not found, skipping')
    if jj.is_workspace(cwd):
        return ok('Colocated jj workspace', False)
    if not _ask_yes_no(yes_no('jj-colocate', 'Use jj in this workspace too (colocated)?', False, (
            'jj can work in this git repository alongside git, colocated.',))):
        return ok('Not colocated')
    return ok('Will colocate', True)


@job('Configuring the jj p4son alias')
def _configure_jj_alias(cwd: str, colocating: bool) -> Result[None]:
    """Offer the jj p4son alias, by default when colocating jj in this run."""
    if jj.has_p4son_alias(cwd):
        return ok('jj p4son alias found')
    if _ask_yes_no(yes_no('jj-alias', 'Add the jj p4son alias to your jj config, to run git-p4son as jj p4son?',
                          colocating)):
        jj.add_p4son_alias(cwd)
        return ok('Added the jj p4son alias')
    return ok('jj p4son alias not added')


def _setup_gitignore(cwd: str) -> str:
    """Set up .gitignore file. Returns a description of what was done."""
    gitignore_path = os.path.join(cwd, '.gitignore')
    p4ignore_path = os.path.join(cwd, '.p4ignore')

    if os.path.exists(gitignore_path):
        return '.gitignore already exists'

    if os.path.exists(p4ignore_path):
        shutil.copy2(p4ignore_path, gitignore_path)
        return 'Copied .p4ignore to a new .gitignore'

    open(gitignore_path, 'w').close()
    return 'Created an empty .gitignore'


@job('Checking .gitignore')
def _check_gitignore(cwd: str) -> Result[None]:
    return ok(_setup_gitignore(cwd))


@job('Checking git repo')
def _check_git_repo(cwd: str) -> Result[None]:
    if is_workspace_dir(cwd):
        return ok('.git/ already exists')
    init_repo(cwd)
    return ok('Created a new git repository')


@job('Checking for an initial commit')
def _make_initial_commit(cwd: str) -> Result[bool]:
    """Commit .gitignore in a repo without commits; whether it did."""
    # Also covers a repo left without commits by an init that failed to commit.
    if has_commits(cwd):
        return ok('Found', False)
    add_files(['.gitignore'], cwd)
    commit('Initialize git-p4son repository', cwd)
    return ok('Committed .gitignore', True)


@job('Working out the commands that colocate jj')
def _colocate_steps(cwd: str) -> Result[list[str]]:
    steps = jj.colocate_steps(cwd)
    return ok(plural(len(steps), 'command'), steps)


@job('Colocating jj')
def _colocate(cwd: str) -> Result[None]:
    jj.colocate(cwd)
    return ok('Colocated')


def init_command(args: argparse.Namespace) -> int:
    """Execute the init command."""
    if isinstance(log.terminal, JsonLinesRenderer) and args.interactive:
        raise CommandError(
            '--interactive asks questions, which --output json cannot')
    return InitJob.from_args(args)()


@dataclass(frozen=True)
class InitJob(Job[int]):
    """The init command as a job of its options: set up git-p4son in the Perforce workspace at folder as the options
    given say, taking the defaults of the rest, or asking them when interactive."""
    folder: str
    depot_root: str | None = None
    writable: bool | None = None
    split_self: bool | None = None
    claude_skill: bool | None = None
    jj: bool | None = None
    jj_alias: bool | None = None
    sync_branch: str | None = None
    interactive: bool = False
    title = 'Setting up git-p4son'

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> 'InitJob':
        return cls(os.getcwd(), args.depot_root, args.writable, args.split_self, args.claude_skill, args.jj,
                   args.jj_alias, args.sync_branch, args.interactive)

    def answers(self) -> dict[str, str]:
        """The answers the options give init's questions, by question key."""
        given = {'depot-root': self.depot_root, 'writable-mode': self.writable, 'split-self': self.split_self,
                 'claude-skill': self.claude_skill, 'jj-colocate': self.jj, 'jj-alias': self.jj_alias}
        return {key: value if isinstance(value, str) else 'yes' if value else 'no'
                for key, value in given.items() if value is not None}

    def run(self) -> Result[int]:
        with workspace_lock(self.folder), given_answers(self.answers()), taking_defaults(not self.interactive), \
                naming('jj' if jj.is_workspace(self.folder) else 'git'):
            steps = _init_workspace(self)
        return ok('Set up', 0, report=[Items('Next steps', steps)] if steps else [])


def _init_workspace(options: InitJob) -> list[str]:
    """Set up git-p4son in the Perforce workspace at the options' folder; the next steps for the user to take."""
    cwd = options.folder
    spec = find_client_spec(cwd)
    _configure_depot_root(spec.name, cwd, spec.root, options.depot_root)
    writable, writable_changed = _configure_writable_mode(cwd)
    _configure_split_users(cwd)
    _configure_claude_skill(options.claude_skill)
    colocate = _configure_jj(cwd)
    _check_gitignore(cwd)
    _check_git_repo(cwd)
    created = _make_initial_commit(cwd)

    # After the first commit, so HEAD is on a branch.
    _configure_sync_branch(cwd, created, options.sync_branch)

    # A new repo's files are untracked until the user's first commit, and jj would snapshot them all.
    if colocate and not created:
        # Last, so jj imports the branch as a bookmark.
        _colocate(cwd)

    with naming('jj' if colocate or jj.is_workspace(cwd) else 'git'):
        return _next_steps(cwd, created, colocate, writable, writable_changed)


def _next_steps(cwd: str, created: bool, colocate: bool, writable: bool, writable_changed: bool) -> list[str]:
    if created:
        return ['Review and edit .gitignore', 'git add .', 'git commit -m "Initial commit"',
                *(_colocate_steps(cwd) if colocate else []
                  ), f'{command()} sync',
                *([f'{command()} writable apply'] if writable else [])]
    if writable_changed:
        return [f'{command()} writable apply, to update the tracked files']
    return []
