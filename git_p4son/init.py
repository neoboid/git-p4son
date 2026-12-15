"""Init command: sets up a git repository inside a Perforce workspace."""

import argparse
import os
import shutil
from dataclasses import dataclass, field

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
from .jobs import Job, Result, answer_given, ask, given_answers, job, ok, warn
from .log import plural
from .words import command, naming
from .perforce import find_client_spec
from .questions import Question, yes_no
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

    Raises CommandError for a depot root given up front that p4 does not accept, as asking again would get the same."""
    roots = {'entire workspace': WORKSPACE_DEPOT_ROOT}
    cwd_root = subdirectory_depot_root(cwd, p4_workspace_root)
    if cwd_root:
        roots['current directory'] = cwd_root
    question = Question('depot-root', 'Select the depot path that git-p4son should sync:',
                        (*roots, 'quit'), 'entire workspace',
                        tuple(f'{expand_depot_root(root, client_name)}/...' for root in roots.values()) + ('',))
    while True:
        choice = ask(question)
        if choice is None or choice == 'quit':
            return None
        if check_depot_root(roots[choice], client_name, cwd):
            return roots[choice]
        if answer_given(question.key):
            raise CommandError(f'The depot root given, {choice}, is not valid')


@job('Finding depot root')
def _find_depot_root(client_name: str, cwd: str) -> Result[str | None]:
    depot_root = get_depot_root(cwd)
    if depot_root:
        return ok(f'{expand_depot_root(depot_root, client_name)}/...', depot_root)
    return ok('None configured')


@job('Validating depot root')
def _validate_depot_root(depot_root: str, client_name: str, cwd: str) -> Result[bool]:
    if check_depot_root(depot_root, client_name, cwd):
        return ok('Valid', True)
    return ok('Not valid, choose another', False)


@job('Configuring depot root')
def _choose_depot_root(client_name: str, cwd: str, p4_workspace_root: str) -> Result[None]:
    depot_root = _select_depot_root(client_name, cwd, p4_workspace_root)
    if not depot_root:
        error = CommandError('No depot root selected, aborting')
        if not answer_given('depot-root'):
            error.add_note('Answer it up front with --answer depot-root=OPTION, OPTION being "entire workspace" or '
                           '"current directory"')
        raise error
    set_setting_in_place(cwd, 'depot', 'root', depot_root)
    return ok(f'{expand_depot_root(depot_root, client_name)}/...')


def _configure_depot_root(client_name: str, cwd: str,
                          p4_workspace_root: str) -> None:
    """Configure depot root: validate existing or prompt for new; raise CommandError if none is chosen."""
    depot_root = _find_depot_root(client_name, cwd)
    if depot_root and _validate_depot_root(depot_root, client_name, cwd):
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
def _configure_sync_branch(cwd: str, new_repo: bool) -> Result[None]:
    """Record [sync] branch, unless set, the one _pick_sync_branch picks."""
    branch = get_sync_branch_setting(cwd)
    if branch is not None:
        return ok(branch)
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
def _configure_claude_skill() -> Result[None]:
    """Offer to install or refresh the Claude Code skill, if Claude Code is present."""
    if not is_claude_code_installed():
        return ok('Claude Code not found, skipping')
    if is_skill_installed():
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
        _configure_jj_alias(cwd)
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
def _configure_jj_alias(cwd: str) -> Result[None]:
    if jj.has_p4son_alias(cwd):
        return ok('jj p4son alias found')
    if _ask_yes_no(yes_no('jj-alias', 'Add the jj p4son alias to your jj config, to run git-p4son as jj p4son?',
                          True)):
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
    return InitJob(os.getcwd(), _answers(args.answer or []))()


# The keys of init's questions, in the order it asks them, and those of its yes or no questions.
_KEYS = ('depot-root', 'writable-mode', 'split-self',
         'claude-skill', 'jj-colocate', 'jj-alias', 'sync-branch')
_YES_NO_KEYS = frozenset(_KEYS) - {'depot-root', 'sync-branch'}


def _answers(given: list[str]) -> dict[str, str]:
    """The answers given as KEY=VALUE, by key.

    Raises CommandError for one without a key, for a key init does not ask, and for a yes or no answer that is
    neither, as the others' options depend on the workspace."""
    answers = {}
    for answer in given:
        key, sep, value = answer.partition('=')
        key = key.strip()
        if not sep or not key:
            raise CommandError(f'--answer takes KEY=VALUE, not {answer}')
        if key not in _KEYS:
            raise CommandError(f'--answer {key}: init asks no such question. Answer '
                               f'{", ".join(_KEYS[:-1])} or {_KEYS[-1]}.')
        if key in _YES_NO_KEYS and yes_no(key, '', False).match(value) is None:
            raise CommandError(
                f'{key}={value} is not an answer to a yes or no question. Answer one of: yes, no')
        answers[key] = value
    return answers


@dataclass(frozen=True)
class InitJob(Job[int]):
    """The init command as a job of its options: set up git-p4son in the Perforce workspace at folder, asking what to
    set up, unless answers, by question key, answer it."""
    folder: str
    answers: dict[str, str] = field(default_factory=dict)
    title = 'Setting up git-p4son'

    def run(self) -> Result[int]:
        with workspace_lock(self.folder), given_answers(self.answers), \
                naming('jj' if jj.is_workspace(self.folder) else 'git'):
            steps = _init_workspace(self.folder)
        return ok('Set up', 0, report=[Items('Next steps', steps)] if steps else [])


def _init_workspace(cwd: str) -> list[str]:
    """Set up git-p4son in the Perforce workspace at cwd; the next steps for the user to take."""
    spec = find_client_spec(cwd)
    _configure_depot_root(spec.name, cwd, spec.root)
    writable, writable_changed = _configure_writable_mode(cwd)
    _configure_split_users(cwd)
    _configure_claude_skill()
    colocate = _configure_jj(cwd)
    _check_gitignore(cwd)
    _check_git_repo(cwd)
    created = _make_initial_commit(cwd)

    # After the first commit, so HEAD is on a branch.
    _configure_sync_branch(cwd, created)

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
