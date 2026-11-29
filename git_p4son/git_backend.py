"""The git adapter for the backend interface."""

import contextlib
import functools
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from .changelist_store import alias_for
from .common import CommandError, RunError, restoring
from .git import (
    author_dates, branch_exists, branches_at, commit_all, commits_above, files_changed_since, get_current_branch,
    reset_branch_keeping_files,
    get_dirty_files, get_head_commit, get_head_subject, insert_empty_commit, is_ancestor, merges_above,
    nearest_branches_below, resolve_commit, switch_branch, switch_detached,
)
from .lib import check_git_workspace_clean
from .sync_branch import choose_sync_branch, sync_branch_name
from .sync_progress import AboveCommit, give_up
from .jobs import Result, ok, run_job, show, warn
from .report import Fact
from .log import log
from .words import (
    Words, base_below_sync_tip, base_not_below, command, has_merge, named_base, no_sync_branch, not_on_sync_tip,
    several_nearest,
)

DEFAULT_BASE = 'HEAD~1'


@dataclass(frozen=True)
class _Position:
    """Where HEAD is: on branch, or detached at commit when branch is None."""
    branch: str | None
    commit: str

    @classmethod
    def current(cls, workspace_dir: str) -> '_Position':
        return cls(get_current_branch(workspace_dir), get_head_commit(workspace_dir))

    @property
    def name(self) -> str:
        return self.branch or self.commit[:7]

    def restore(self, workspace_dir: str) -> None:
        """Check the branch out again, or the commit detached."""
        if self.branch:
            switch_branch(self.branch, workspace_dir)
        else:
            switch_detached(self.commit, workspace_dir)


@dataclass(frozen=True)
class _Sync:
    """A sync onto branch, started at start."""
    branch: str
    start: _Position

    @property
    def on_sync_branch(self) -> bool:
        return self.start.branch == self.branch


class GitBackend:
    """The git backend."""

    words = Words(tool='git', branch='branch', message_source='HEAD commit')
    # HEAD, not its commit, so the per-commit loop's checkouts move it.
    revision = 'HEAD'

    def __init__(self, workspace_dir: str) -> None:
        self.workspace_dir = workspace_dir
        self._sync: _Sync | None = None
        self._branches: dict[str, bool] = {}

    def _is_branch(self, name: str) -> bool:
        """Whether name is a local branch, asked of git once per name."""
        if name not in self._branches:
            self._branches[name] = branch_exists(name, self.workspace_dir)
        return self._branches[name]

    @functools.cached_property
    def _sync_branch(self) -> str:
        """The sync branch's name, read from the config once."""
        return sync_branch_name(self.workspace_dir)

    @property
    def _sync_ref(self) -> str:
        """The sync branch's full ref."""
        return f'refs/heads/{self._sync_branch}'

    def resolve_base(self, base: str | None) -> str:
        """The base as given, a branch by its full ref, or HEAD~1; raise CommandError if it names no commit."""
        base = DEFAULT_BASE if base is None else base
        # git resolves a bare name to a tag before a branch. No branch is called HEAD~1.
        if base != DEFAULT_BASE and self._is_branch(base):
            return f'refs/heads/{base}'
        resolve_commit(base, self.workspace_dir)
        return base

    def implicit_base(self) -> str:
        """The nearest branch below HEAD, down to the sync branch.

        Raises CommandError, saying -b is required, for several."""
        sync_branch = self._sync_branch
        names = nearest_branches_below(
            self.revision, self._sync_ref, self.workspace_dir)
        if len(names) > 1:
            raise several_nearest(names, self._change(), self.words)
        return names[0] if names else sync_branch

    def suggested_alias(self) -> str:
        """The alias the current branch suggests; raise CommandError on a detached HEAD."""
        branch = get_current_branch(self.workspace_dir)
        if not branch:
            raise CommandError('Cannot resolve the branch keyword on a detached '
                               'HEAD. Name the alias or changelist explicitly.')
        return alias_for(branch)

    def change_id(self) -> None:
        return None

    def base_name(self, base: str) -> str:
        """The branch base names, or the one branch at the commit it names; raise CommandError otherwise."""
        workspace_dir = self.workspace_dir
        return named_base(base, self.words, self._is_branch,
                          lambda base: branches_at(resolve_commit(base, workspace_dir), workspace_dir))

    def commit_identities(self, commits: list[str]) -> list[str]:
        """The author dates, which git keeps through rebases, amends and squashes."""
        return author_dates(commits, self.workspace_dir)

    def insert_empty_after(self, commit: str, message: str) -> str:
        """Insert it with git's plumbing, recreating the commits after it and moving the branch."""
        inserted, old_head, stale = insert_empty_commit(
            commit, message, self.workspace_dir)
        for branch in stale:
            log.warning(f'{branch} still builds on the commits before "{message}". Rebase it onto them with '
                        f'"git rebase --onto HEAD {old_head[:12]} {branch}".')
        return inserted

    def existing_changes(self, change_ids: list[str]) -> set[str]:
        return set(change_ids)

    def nearest_change(self, change_ids: list[str]) -> None:
        return None

    def subject(self) -> str:
        """The HEAD commit's subject; raise CommandError if there is no commit."""
        subject = get_head_subject(self.workspace_dir)
        if subject is None:
            raise CommandError('No commits found to derive message from')
        return subject

    def check_clean(self) -> None:
        """Raise CommandError, after listing them, if the workspace has uncommitted changes."""
        check_git_workspace_clean(self.workspace_dir)

    def check_on_sync_tip(self) -> None:
        """Raise CommandError unless the sync branch exists and HEAD contains its tip, with no merge above it."""
        workspace_dir = self.workspace_dir
        sync_branch, sync_ref = self._sync_branch, self._sync_ref

        def check() -> Result[None]:
            if not self._is_branch(sync_branch):
                raise no_sync_branch(sync_branch, self.words)
            if not is_ancestor(sync_ref, 'HEAD', workspace_dir):
                raise not_on_sync_tip(self._change(), sync_branch, self.words)
            merges = merges_above(sync_ref, 'HEAD', workspace_dir)
            if merges:
                raise has_merge(
                    self._change(), merges[0], sync_branch, self.words)
            return ok('Based on it')
        run_job(f'Checking for the latest {sync_branch}', check)

    def check_base(self, base: str, name: str, recorded: bool = False) -> None:
        """Raise CommandError, calling it name, unless base is below HEAD and contains the sync branch's tip."""
        # The sync branch is below HEAD once check_on_sync_tip passed, and contains its own tip.
        if name == self._sync_branch:
            return
        if not is_ancestor(self._sync_ref, base, self.workspace_dir):
            raise base_below_sync_tip(
                name, self._sync_branch, self.words, self._is_branch(name))
        if not is_ancestor(base, self.revision, self.workspace_dir):
            raise base_not_below(name, self._change(), self.words, recorded)

    def _change(self) -> str:
        """The name of the change in a refusal: the current branch, or HEAD when detached."""
        return get_current_branch(self.workspace_dir) or 'HEAD'

    def base_candidates(self) -> list[tuple[str, str]]:
        """The __branch__ marker, which the completion scripts expand to git's branches."""
        return [('__branch__', '')]

    @contextlib.contextmanager
    def checkouts(self) -> Iterator[Callable[[str], None]]:
        """Yield a function that checks out a commit detached, returning to the starting branch or commit on exit."""
        def find() -> Result[_Position]:
            start = _Position.current(self.workspace_dir)
            return ok(start.name, start, branch=start.branch, commit=start.commit)
        start = run_job('Finding where to return', find)

        def back() -> Result[None]:
            start.restore(self.workspace_dir)
            return ok(f'On {start.name}')

        def restore() -> None:
            run_job(f'Returning to {start.name}', back)
        with restoring(restore,
                       lambda error: log.error(f'Could not return to {start.name}: {error}')):
            yield lambda commit: switch_detached(commit, self.workspace_dir)

    def prepare_sync(self, branch: str | None) -> str:
        """The sync branch: branch, else [sync] branch, else main; raise CommandError if none exists."""
        def find() -> Result[str]:
            name = choose_sync_branch(self.workspace_dir, branch,
                                      lambda name: branch_exists(name, self.workspace_dir), 'branch')
            self._sync = _Sync(name, _Position.current(self.workspace_dir))
            # In full, so a tag of the same name, which git would read first, is not read instead.
            return ok(name, f'refs/heads/{name}', branch=name)
        return run_job('Finding sync branch', find)

    def start_sync(self) -> None:
        """Check out the sync branch, unless sync started on it."""
        sync = self._prepared()
        if sync.on_sync_branch:
            return

        def check_out() -> Result[None]:
            switch_branch(sync.branch, self.workspace_dir)
            return ok(f'From {sync.start.name}')
        run_job(f'Checking out sync branch {sync.branch}', check_out)

    def resume_sync(self, sync_branch: str, tip: str, start: dict[str, str | bool], pass_subject: str | None) -> str:
        """Check sync_branch is checked out with tip in it, where the interrupted sync left it, and take its start from
        start; commits above tip are for the caller to sort.

        Raises CommandError, naming the way out, where it isn't."""
        workspace_dir = self.workspace_dir

        def check() -> Result[str]:
            if not branch_exists(sync_branch, workspace_dir):
                raise no_sync_branch(sync_branch, self.words)
            current = get_current_branch(workspace_dir)
            if current != sync_branch:
                where = 'HEAD is detached' if current is None else f'{current} is checked out'
                raise CommandError(f'The interrupted sync left its files on {sync_branch}, but {where}. Return to it with '
                                   f'"git switch {sync_branch}", which carries the files back, then run "{command()} sync" '
                                   f'again, {give_up()}.')
            head = get_head_commit(workspace_dir)
            if not is_ancestor(tip, head, workspace_dir):
                raise CommandError(f'{sync_branch} no longer holds {tip[:7]}, where the interrupted sync left it. Put it '
                                   f'back with "git reset --keep {tip}", then run "{command()} sync" again, {give_up()}.')
            branch = start.get('branch')
            commit = start.get('commit', tip)
            self._sync = _Sync(sync_branch, _Position(
                branch if isinstance(branch, str) else None, str(commit)))
            return ok(f'At {tip[:7]}' if head == tip else f'Above {tip[:7]}', f'refs/heads/{sync_branch}')
        return run_job(f'Checking sync branch {sync_branch}', check)

    def commits_above(self, tip: str) -> list[AboveCommit]:
        """The commits on the sync branch above tip, oldest first, with the git commit -c that gets each back."""
        return [AboveCommit(commit, f'git commit -c {commit[:7]}', subject)
                for commit, subject in commits_above(tip, 'HEAD', self.workspace_dir)]

    def resume_at(self, commit: str) -> None:
        """Move the sync branch back to commit, the files as they are, where commits above it are unwound."""
        if get_head_commit(self.workspace_dir) != commit:
            reset_branch_keeping_files(commit, self.workspace_dir)

    def returns_to(self) -> str | None:
        sync = self._prepared()
        return None if sync.on_sync_branch else sync.start.name

    def files_changed_since(self, commit: str) -> set[str]:
        return files_changed_since(commit, self.workspace_dir)

    def progress_start(self) -> tuple[str, dict[str, str | bool]]:
        """The branch sync started on, or the commit for a detached HEAD."""
        sync = self._prepared()
        start = sync.start
        where: dict[str, str | bool] = {
            'branch': start.branch} if start.branch else {'commit': start.commit}
        return sync.branch, {'backend': 'git', **where, 'on-sync-branch': sync.on_sync_branch}

    def commit_sync(self, subject: str) -> int:
        return commit_all(subject, self.workspace_dir)

    def abandon_sync(self) -> None:
        """A failure to return is logged, so the error that stopped the sync propagates."""
        sync = self._prepared()
        if sync.on_sync_branch:
            return

        def back() -> Result[None]:
            try:
                return ok(self._restore(sync))
            except RunError as error:
                return warn(f'Could not return to {sync.start.name}: {error}')
        run_job(f'Returning to {sync.start.name}', back)

    def fail_sync(self, resumable: bool) -> str | None:
        sync = self._prepared()
        if resumable:
            back = '' if sync.on_sync_branch else f', which returns to {sync.start.name}'
            return (f'Staying on {sync.branch}, with the files as Perforce left them. Run "{command()} sync" to '
                    f'finish it{back}, {give_up()}.')
        if not sync.on_sync_branch:
            return (f'Staying on {sync.branch}, with the files as Perforce left them. '
                    f'Return to {sync.start.name} once it is sorted out.')
        return None

    def finish_sync(self, state: str, rebase: bool) -> None:
        """Return with the git rebase to run, as sync does not rebase; stay while merged local changes are left."""
        sync = self._prepared()
        if sync.on_sync_branch:
            return

        def back() -> Result[None]:
            if any(kind != 'untracked' for _, kind in get_dirty_files(self.workspace_dir)):
                return warn(f'Staying on {sync.branch}, with the local changes above to review and commit. '
                            f'Then return to {sync.start.name}.')
            if sync.start.branch and not branch_exists(sync.start.branch, self.workspace_dir):
                return warn(f'Staying on {sync.branch}, as {sync.start.branch}, where sync started, no longer exists.')
            show(Fact('Back on', self._restore(sync)))
            return warn(f'{sync.branch} is now at {state}. Run "git rebase {sync.branch}" to bring '
                        f'{sync.start.name} up to date.')
        run_job(f'Returning to {sync.start.name}', back)

    def after_lock(self) -> None:
        """Nothing to do: git's sync returns under the lock."""

    def _prepared(self) -> _Sync:
        assert self._sync is not None, 'prepare_sync comes first'
        return self._sync

    def _restore(self, sync: _Sync) -> str:
        """Return to where sync started; its name."""
        sync.start.restore(self.workspace_dir)
        return sync.start.name
