"""List-changes command implementation for git-p4son."""

import argparse
from .backend import Backend
from .description import number_commits
from .git import get_commit_subjects_since
from .jobs import Result, job, ok
from .log import plural


@job('Listing changes')
def _list_changes(base_branch: str, workspace_dir: str, backend: Backend) -> Result[None]:
    subjects = get_commit_subjects_since(
        base_branch, workspace_dir, backend.revision)
    if not subjects:
        return ok('No changes found')
    # The list is the command's result, which --porcelain leaves alone.
    print('\n'.join(number_commits(subjects)))
    return ok(f'Found {plural(len(subjects), "change")}')


def list_changes_command(args: argparse.Namespace) -> int:
    """Execute the list-changes command."""
    _list_changes(args.base_branch, args.workspace_dir, args.backend)
    return 0
