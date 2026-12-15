"""Main CLI entry point for git-p4son."""

import argparse
import io
import os
import signal
import sys
from importlib.resources import files
from typing import cast
from . import CONFIG_DIR, __version__, jj
from .backend import BACKENDS, open_backend, resolve_branch_keyword
from .cherry_pick import cherry_pick_command
from .sync import sync_command
from .review_tools import review_tool_command
from .sync_split_users import sync_split_users_command
from .new import new_command
from .update import update_command
from .list_changes import list_changes_command
from .alias import (
    alias_clean_command,
    alias_delete_command,
    alias_list_command,
    alias_new_command,
    alias_rename_command,
    alias_show_command,
)
from .init import init_command
from .common import CommandError
from .git import branch_name, get_workspace_dir
from .jobs import Result, Workspace, failure_report, in_workspace, reported, job, ok, run_job, warn, workspace
from .config import ConfigError, ensure_config_dir, get_choice, get_setting, is_set_up
from .log import OUTPUT_MODES, OutputMode, log
from .complete import run_complete
from .skill import skill_install_command, skill_show_command
from .sync_progress import check_no_interrupted_sync
from .writable import writable_command


def _add_base_branch(parser: argparse.ArgumentParser, help: str, default_help: str | None = None) -> None:
    """Add -b/--base-branch, defaulting to None, which run_command resolves to the backend's default.

    Without default_help, the backend's implicit_base is the default, which run_command takes."""
    if default_help is None:
        parser.add_argument('-b', '--base-branch',
                            help=f'{help}: a branch or bookmark, or a commit one points at, which the alias records. '
                            'Defaults to the nearest branch below the current one, or with the jj backend the nearest '
                            'bookmark below the change. Where that gives no one base, the command says so and asks '
                            'for -b')
        parser.set_defaults(implicit_base=True)
        return
    parser.add_argument('-b', '--base-branch', help=f'{help}. {default_help}')


def _add_branch_keyword_arg(parser: argparse.ArgumentParser, dest: str, help: str,
                            group: argparse._MutuallyExclusiveGroup | None = None) -> None:
    """Add an optional positional that defaults to the branch keyword, which run_command resolves."""
    (group or parser).add_argument(
        dest, nargs='?', default='branch',
        help=f'{help}. Defaults to the current branch name, or with the jj backend the alias recorded for the jj '
        'change or the nearest one below it, else its bookmark or the start of its change ID')
    parser.set_defaults(branch_keyword_arg=dest)


def _add_dry_run(parser: argparse.ArgumentParser, help: str) -> None:
    """Add -n/--dry-run."""
    parser.add_argument('-n', '--dry-run', action='store_true', help=help)


def _add_sync_branch_args(parser: argparse.ArgumentParser, verb: str) -> None:
    """Add --no-rebase and --ignore-blocking-processes, which sync and cherry-pick read."""
    parser.add_argument(
        '--no-rebase', action='store_true',
        help='With the jj backend, leave the changes you started from where they are, instead of rebasing them '
        'onto the sync bookmark'
    )
    parser.add_argument(
        '--ignore-blocking-processes',
        action='store_true',
        help=f'{verb} even while a configured blocking process is running'
    )


def _add_ignore_out_of_date(parser: argparse.ArgumentParser) -> None:
    """Add --ignore-out-of-date, which skips checking the files are at the latest revision before shelving."""
    parser.add_argument('--ignore-out-of-date', action='store_true',
                        help='Shelve even if files in the change are not synced to the latest revision')


def _add_new_args(parser: argparse.ArgumentParser) -> None:
    """Add the arguments new and review share."""
    _add_message_args(
        parser,
        'Changelist description message. Defaults to the HEAD commit subject, '
        'or with the jj backend the jj change description',
        'Read the changelist description message from the given file',
        from_head=True)
    parser.add_argument(
        '--no-commit-list',
        action='store_true',
        help='Leave the enumerated commit list out of the changelist description'
    )
    parser.add_argument(
        '--review-tool',
        metavar='NAME',
        help='The review tool to push the review to, instead of the default one: swarm, or a [review-tool.NAME] '
             'in .git-p4son/config.toml. Implies --review'
    )
    _add_base_branch(
        parser, 'The base the change starts from, for enumerating commits and finding changed files')
    _add_branch_keyword_arg(parser, 'alias',
                            'Alias name to save the new changelist number under')
    parser.add_argument(
        '-f', '--force',
        action='store_true',
        help='Overwrite an existing alias'
    )
    _add_ignore_out_of_date(parser)


def _add_message_args(parser: argparse.ArgumentParser, message_help: str,
                      file_help: str, from_head: bool = False) -> None:
    """Add -m/--message and -F/--file; with from_head, run_command defaults to the HEAD subject."""
    message = parser.add_mutually_exclusive_group()
    message.add_argument('-m', '--message', help=message_help)
    message.add_argument('-F', '--file', help=file_help)
    parser.set_defaults(message_from_head=from_head)


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='git-p4son',
        description='Keep a local git repository in sync with a Perforce workspace.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  git-p4son sync                # Sync to the latest changelist
  git-p4son sync head           # Sync to the latest changelist (explicit)
  git-p4son sync 12345          # Sync to changelist 12345
  git-p4son sync 123 156 178    # Sync each changelist in sequence, one commit each
  git-p4son sync 123 156 head   # Sync 123, 156, then the latest changelist
  git-p4son sync last-synced    # Re-sync the last synced changelist
  git-p4son sync --dry-run      # Show the changelists a sync would visit
  git-p4son sync -u alice       # Also split alice's changelists into commits of their own
  git-p4son sync --no-split     # Sync without splitting out the configured split users
  git-p4son sync --branch p4    # Commit onto the p4 branch instead of [sync] branch
  git-p4son sync-split-users    # List the users whose changelists sync splits out
  git-p4son sync-split-users add --me alice  # Split out your own and alice's changelists
  git-p4son new -m "Fix bug"    # Create changelist, alias defaults to branch name
  git-p4son new -m "Fix bug" --review  # Create changelist, create Swarm review
  git-p4son new -m "Fix bug" --no-alias # Create changelist without saving an alias
  git-p4son update --shelve     # Update changelist for current branch and re-shelve
  git-p4son update 12345        # Update changelist 12345
  git-p4son list-changes --base-branch main # List commit subjects since main branch
  git-p4son writable            # Show whether writable mode is on
  git-p4son writable enable     # Keep git-tracked files writable
  git-p4son writable apply      # Make tracked files match the writable mode
  git-p4son skill install       # Install the Claude Code skill for git-p4son
        """
    )

    parser.add_argument(
        '--version',
        action='version',
        version=f'git-p4son {__version__}'
    )

    parser.add_argument(
        '-v', '--verbose',
        action='store_true',
        help='Also show the input sent to a command, such as the file list given to p4'
    )
    parser.add_argument(
        '--output', choices=OUTPUT_MODES,
        help='Show the steps as flat text, as a tree indented by depth, or as JSON lines for agents; overrides '
        'core.output, which defaults to text'
    )
    parser.add_argument(
        '--backend', choices=BACKENDS, dest='backend_choice',
        help='Follow git or jj for the change, the base and the branch, overriding core.backend; '
        'git in a jj workspace still holds jj\'s working-copy lock'
    )

    subparsers = parser.add_subparsers(
        dest='command',
        help='Available commands',
        metavar='COMMAND'
    )

    init_parser = subparsers.add_parser(
        'init',
        help='Initialize a git repository inside a Perforce workspace',
        description='Set up a new git repository inside a Perforce workspace. '
        'Checks that it runs in a Perforce workspace, settles the depot root, '
        'writable mode, split users, the Claude Code skill and jj, then sets up '
        '.gitignore, initializes git and creates a first commit. Each option below '
        'settles one of them; the others take their defaults, or --interactive asks them.'
    )
    init_parser.add_argument(
        '-i', '--interactive', action='store_true',
        help='Ask the questions no option answers, rather than take their defaults')
    init_parser.add_argument(
        '--depot-root', choices=('workspace', 'subdir'),
        help='Sync the whole workspace, or only the subdirectory init runs in; by default the subdirectory, if init '
        'runs in one. A depot root already set must match it')
    init_parser.add_argument(
        '--writable', action=argparse.BooleanOptionalAction,
        help='Turn writable mode on or off: keep git-tracked files writable without p4 edit; by default as it is')
    init_parser.add_argument(
        '--split-self', action=argparse.BooleanOptionalAction,
        help='Sync your own changelists one by one, as a split user, or not; by default as it is')
    init_parser.add_argument(
        '--claude-skill', action=argparse.BooleanOptionalAction,
        help='Install or refresh the Claude Code skill, if Claude Code is found, or leave it as it is; by default '
        'an installed skill is refreshed, and a missing one is not installed')
    init_parser.add_argument(
        '--jj', action=argparse.BooleanOptionalAction,
        help='Colocate jj in the workspace, with jj 0.41 or newer, or not; by default not')
    init_parser.add_argument(
        '--jj-alias', action=argparse.BooleanOptionalAction,
        help='Add the jj p4son alias to your jj config, or not; by default only when colocating jj')
    init_parser.add_argument(
        '--sync-branch', metavar='BRANCH',
        help='Record this local branch as the one sync commits onto; by default a branch already set is kept, '
        'else init picks main or the one HEAD is on')
    init_parser.set_defaults(
        func=init_command, needs_workspace=False, log_once_set_up=True)

    sync_parser = subparsers.add_parser(
        'sync',
        help='Sync the git repository with Perforce',
        description='Sync the Perforce workspace to one or more changelists, '
        'with a git commit for each on the sync branch, [sync] branch in .git-p4son/config.toml or main. '
        'From another branch, it checks the sync branch out and returns afterwards. Local changes to synced '
        'files are merged back afterwards, staying on the sync branch. After an interrupted sync, it finishes that '
        'sync from .git-p4son/sync-progress.toml instead, or with --abort gives it up.'
    )
    sync_parser.set_defaults(func=sync_command)
    sync_parser.add_argument(
        '--branch',
        help='The sync branch to commit onto, overriding [sync] branch, which defaults to main. With the jj '
        'backend, the bookmark to move to each sync commit'
    )
    _add_sync_branch_args(sync_parser, 'Sync')
    sync_parser.add_argument(
        'changelist',
        nargs='*',
        metavar='CHANGELIST',
        help='Changelist number(s) to sync, "last-synced" to re-sync the last synced changelist, '
             '"head" to sync to the latest changelist, or the name of a sync target in '
             '[sync.targets] in .git-p4son/config.toml, to sync to the changelist its command prints. '
             'Give several strictly increasing changelists to sync each in sequence, one commit per '
             'changelist; "head" may close out such a sequence as a trailing target. Omit to sync to '
             '[sync] default-target, else the latest changelist affecting the workspace'
    )
    sync_parser.add_argument(
        '--abort',
        action='store_true',
        help='Give up an interrupted sync: keep the commits it made, take the files back to the last one, and merge '
             'the local changes back'
    )
    sync_parser.add_argument(
        '--allow-backwards',
        action='store_true',
        help='Allow syncing to changelists older than the last synced one'
    )
    # Deprecated in favour of --allow-backwards
    sync_parser.add_argument(
        '-f', '--force',
        action='store_true',
        help=argparse.SUPPRESS
    )
    _add_dry_run(
        sync_parser, 'Print the resolved sync sequence without syncing')
    sync_parser.add_argument(
        '-u', '--split-user',
        action='append',
        metavar='NAME',
        help='Also split out this Perforce user\'s changelists into commits '
             'of their own, on top of the configured split users. Repeat to '
             'give several users'
    )
    sync_parser.add_argument(
        '--no-split',
        action='store_true',
        help='Ignore the configured split users for this sync. Users given '
             'with --split-user are still split out'
    )

    cherry_pick_parser = subparsers.add_parser(
        'cherry-pick',
        help='Sync the files of submitted changelists alone onto the sync branch',
        description='Sync only the files of one or more submitted changelists, at the revisions they submitted, as '
        'p4 sync //...@=CHANGELIST does, with a git commit for each on the sync branch, [sync] branch in '
        '.git-p4son/config.toml or main. From another branch, it checks the sync branch out and returns afterwards, '
        'as sync does. The next sync takes the files to the revisions it syncs to.'
    )
    cherry_pick_parser.set_defaults(func=cherry_pick_command)
    cherry_pick_parser.add_argument(
        'changelist',
        nargs='+',
        metavar='CHANGELIST',
        help='Submitted changelist number(s), cherry-picked in the order given, each after the last synced '
             'changelist'
    )
    _add_sync_branch_args(cherry_pick_parser, 'Cherry-pick')
    _add_dry_run(
        cherry_pick_parser, 'Print the changelists to cherry-pick without syncing')

    split_users_parser = subparsers.add_parser(
        'sync-split-users',
        help='Show or edit the users whose changelists sync splits out',
        description='Split users are the Perforce users whose submitted '
        'changelists sync gives a git commit each, holding nothing but that '
        'change. Without an action, lists them.'
    )
    split_users_parser.set_defaults(
        func=sync_split_users_command, snapshot=False)
    split_users_subparsers = split_users_parser.add_subparsers(
        dest='split_users_action',
        help='Available split user actions',
        metavar='ACTION'
    )
    split_users_subparsers.add_parser(
        'list',
        help='List the split users',
        description='List the split users. $(user) stands for the current '
        'Perforce user and is shown with the name it resolves to.'
    )
    split_users_add_parser = split_users_subparsers.add_parser(
        'add',
        help='Add split users',
        description='Add users to the split users. Each name must be a '
        'Perforce user; if any is not, nothing is added.'
    )
    split_users_add_parser.add_argument(
        'names',
        nargs='*',
        metavar='NAME',
        help='Perforce user name. A quoted "$(user)" adds the current user, '
             'like --me'
    )
    split_users_add_parser.add_argument(
        '--me',
        action='store_true',
        help='Add the current Perforce user, stored as $(user) so it follows '
             'whoever is logged in'
    )
    split_users_delete_parser = split_users_subparsers.add_parser(
        'delete',
        help='Remove split users',
        description='Remove users from the split users. If any name is not '
        'a split user, nothing is removed.'
    )
    split_users_delete_parser.add_argument(
        'names',
        nargs='*',
        metavar='NAME',
        help='Split user to remove. A quoted "$(user)" removes the current '
             'user entry, like --me'
    )
    split_users_delete_parser.add_argument(
        '--me',
        action='store_true',
        help='Remove the $(user) entry for the current Perforce user'
    )

    new_parser = subparsers.add_parser(
        'new',
        help='Create a changelist, open files for edit, and optionally create a review',
        description='Create a Perforce changelist with a description and the '
        'enumerated git commits since the base branch, and save its number '
        'under an alias. By default also opens the changed files for edit in '
        'the changelist.'
    )
    new_parser.set_defaults(func=new_command, new_alias=True,
                            needs_clean=_always)
    _add_new_args(new_parser)
    new_parser.add_argument(
        '--no-alias',
        action='store_true',
        help='Skip saving a changelist alias'
    )
    _add_dry_run(
        new_parser, 'Pretend and print what would be done, but do not execute')
    new_parser.add_argument(
        '--shelve',
        action='store_true',
        help='Shelve the changelist after creating it'
    )
    new_parser.add_argument(
        '--review',
        action='store_true',
        help='Shelve and create a review with the default review tool, review-tool.default or swarm. '
             'For Swarm, adds the #review keyword'
    )
    new_parser.add_argument(
        '--per-commit',
        action=argparse.BooleanOptionalAction,
        help='When shelving, give each commit a shelf of its own, or shelve once for the whole change; the alias '
             'records the choice for update. By default per commit, unless --no-alias'
    )

    update_parser = subparsers.add_parser(
        'update',
        help='Update an existing changelist description and open files for edit',
        description='Update an existing Perforce changelist description: '
        'commits since the base branch replace their existing entries in '
        'the enumerated commit list and new ones are appended; entries '
        'outside the range are kept. The message above the list is kept '
        'unless -m or -F replaces it. By default also opens changed files '
        'for edit, and shelves the changelist again if it has a shelf.'
    )
    update_parser.set_defaults(
        func=update_command, needs_clean=_needs_clean_to_edit)
    _add_branch_keyword_arg(update_parser, 'changelist',
                            'Changelist number or named alias to update')
    _add_message_args(
        update_parser,
        'Replace the changelist description message above the commit list',
        'Replace the changelist description message above the commit list '
        'with the contents of the given file')
    _add_base_branch(
        update_parser, 'Without a record, where the commits to fold in and the files to open start; with one, only '
        'a new base when the one the CL\'s alias records no longer resolves',
        'Without a record it defaults to HEAD~1, or with the jj backend the parent of the jj change')
    _add_dry_run(
        update_parser, 'Pretend and print what would be done, but do not execute')
    update_parser.add_argument(
        '--no-commit-list',
        action='store_true',
        help='Leave the enumerated commit list in the changelist description as it is'
    )
    update_parser.add_argument('--no-edit', action='store_true',
                               help='Skip opening changed files for edit in Perforce')
    update_parser.add_argument(
        '--review',
        action='store_true',
        help='Make the changelist a review with the default review tool, review-tool.default or swarm, and shelve '
             'it. For Swarm, adds the #review keyword. A changelist that is a review already is shelved'
    )
    update_parser.add_argument(
        '--review-tool',
        metavar='NAME',
        help='The review tool to make the changelist a review in, instead of the default one: swarm, or a '
             '[review-tool.NAME] in .git-p4son/config.toml. Implies --review'
    )
    update_parser.add_argument(
        '--shelve',
        action=argparse.BooleanOptionalAction,
        help='Re-shelve the changelist after updating, or not. By default when the CL has a shelf, as its alias '
             'records, unless --no-edit'
    )
    _add_ignore_out_of_date(update_parser)
    update_parser.add_argument(
        '--per-commit',
        action=argparse.BooleanOptionalAction,
        help='When shelving, give each new commit a shelf of its own, or shelve them once; the CL\'s alias records '
             'the choice for later updates. By default as the alias records, else per commit'
    )

    list_changes_parser = subparsers.add_parser(
        'list-changes',
        help='List the commit subjects since the base branch',
        description='List the commit subjects since the base branch as a '
        'numbered list, oldest first, as new puts them in a changelist '
        'description.'
    )
    list_changes_parser.set_defaults(func=list_changes_command)
    _add_base_branch(list_changes_parser, 'Base branch to compare against',
                     'Defaults to HEAD~1, or with the jj backend the parent of the jj change')
    list_changes_parser.add_argument(
        '--porcelain', dest='quiet', action='store_true',
        help='Print only the numbered list, nothing without changes, for scripts and agents')

    alias_parser = subparsers.add_parser(
        'alias',
        help='Manage changelist aliases',
        description='Manage changelist aliases: names for changelist numbers, '
        'stored in .git-p4son/aliases/.'
    )
    # alias reads no file of the change, at most the tip's bookmark, so jj need not snapshot.
    alias_parser.set_defaults(snapshot=False)
    alias_subparsers = alias_parser.add_subparsers(
        dest='alias_action',
        help='Available alias actions',
        metavar='ACTION'
    )

    alias_subparsers.add_parser(
        'list',
        help='List all aliases and their changelist numbers',
        description='List all changelist aliases with their changelist '
        'numbers.'
    ).set_defaults(func=alias_list_command)

    alias_show_parser = alias_subparsers.add_parser(
        'show',
        help='Print the changelist number of an alias',
        description='Print only the changelist number saved under an alias, '
        'for use in scripts.'
    )
    # It prints only the changelist number on stdout, so scripts can capture it.
    alias_show_parser.set_defaults(func=alias_show_command, quiet=True)
    _add_branch_keyword_arg(alias_show_parser, 'alias',
                            'Alias name to show')

    alias_new_parser = alias_subparsers.add_parser(
        'new',
        help='Save a changelist number under a named alias',
        description='Save a changelist number under a named alias in '
        '.git-p4son/aliases/<alias>.toml.'
    )
    alias_new_parser.set_defaults(func=alias_new_command, new_alias=True)
    alias_new_parser.add_argument(
        'changelist',
        help='Changelist number to save'
    )
    _add_branch_keyword_arg(alias_new_parser, 'alias',
                            'Alias name to save the changelist number under')
    alias_new_parser.add_argument(
        '-f', '--force',
        action='store_true',
        help='Overwrite an existing alias'
    )

    alias_rename_parser = alias_subparsers.add_parser(
        'rename',
        help='Rename an alias, the current one by default',
        description='Rename an alias, keeping the changelist and everything it records. With one name, renames the '
        'current alias, the one the branch keyword names, to it. The branch keyword works for either name; as the '
        'new name it is the current branch or bookmark name, for after renaming the branch.',
        usage='%(prog)s [-h] [-f] [OLD] NEW'
    )
    alias_rename_parser.set_defaults(func=alias_rename_command)
    alias_rename_parser.add_argument(
        'old', metavar='OLD', help='The alias to rename. Defaults to the current alias')
    alias_rename_parser.add_argument(
        'new', metavar='NEW', nargs='?', help='The new alias name')
    alias_rename_parser.add_argument(
        '-f', '--force',
        action='store_true',
        help='Overwrite an existing alias of the new name'
    )

    alias_delete_parser = alias_subparsers.add_parser(
        'delete',
        help='Delete a changelist alias',
        description='Delete a changelist alias, or all of them with --all.'
    )
    alias_delete_parser.set_defaults(func=alias_delete_command)
    alias_delete_target = alias_delete_parser.add_mutually_exclusive_group()
    _add_branch_keyword_arg(alias_delete_parser, 'alias',
                            'Alias name to delete', group=alias_delete_target)
    alias_delete_target.add_argument(
        '--all',
        action='store_true',
        help='Delete all aliases without prompting'
    )

    alias_clean_parser = alias_subparsers.add_parser(
        'clean',
        help='Delete the aliases whose changelist is no longer pending',
        description='Delete the changelist aliases whose changelist is no '
        'longer pending, as it was submitted or deleted. Aliases in the old '
        '.git-p4son/changelists/ store move to .git-p4son/aliases/ first.'
    )
    alias_clean_parser.set_defaults(func=alias_clean_command)
    _add_dry_run(alias_clean_parser,
                 'List the aliases that would be deleted, without deleting them')
    alias_clean_parser.add_argument(
        '--porcelain', dest='quiet', action='store_true',
        help='Print only "<action> <alias> <CL>" per alias, the action being kept, deleted, '
        'failed, or with -n would-keep or would-delete, for scripts and agents')

    review_parser = subparsers.add_parser(
        'review',
        help='Create a review, one shelf per commit',
        description='Create a review from the commits since the base '
        'branch, oldest first, as git p4son new --review --per-commit does: '
        'check out the first and run git p4son new --review on it, then check '
        'out each later one and run git p4son update --shelve, before '
        'returning to where you started.'
    )
    review_parser.set_defaults(
        func=new_command, new_alias=True, needs_clean=_always,
        review=True, per_commit=None, shelve=False, no_alias=False)
    _add_new_args(review_parser)
    _add_dry_run(
        review_parser, 'Print the steps, one per commit, without running them')

    review_tool_parser = subparsers.add_parser(
        'review-tool',
        help='Show or set the review tools: the default, and the one an alias records',
        description='Review tools take a changelist\'s shelves for review: swarm, built in, and the tools '
        'configured under [review-tool] in .git-p4son/config.toml. new --review records the tool in the alias, '
        'and update runs the tool its alias records. Without an action, lists the tools and shows the current '
        'alias\'s tool.'
    )
    review_tool_parser.set_defaults(func=review_tool_command, snapshot=False)
    review_tool_subparsers = review_tool_parser.add_subparsers(
        dest='review_tool_action',
        help='Available review tool actions',
        metavar='ACTION'
    )
    review_tool_subparsers.add_parser(
        'list',
        help='List the review tools, marking the default',
        description='List swarm and the configured review tools, marking the default.'
    )
    review_tool_default_parser = review_tool_subparsers.add_parser(
        'default',
        help='Show or set the default review tool',
        description='Show the review tool new --review uses, or set it as [review-tool] default in '
        '.git-p4son/config.toml, swarm without a setting. A review keeps the tool it was created with.'
    )
    review_tool_default_parser.add_argument(
        'tool', metavar='TOOL', nargs='?', help='The review tool to make the default')
    review_tool_set_parser = review_tool_subparsers.add_parser(
        'set',
        help='Record the review tool of an alias\'s review',
        description='Record the tool of the review of an alias\'s changelist, for update --shelve to run after '
        'each shelve. The review is taken to exist, so update runs the tool\'s update arguments.'
    )
    review_tool_set_parser.add_argument(
        'tool', metavar='TOOL', help='The review tool: swarm, or one configured under [review-tool]')
    _add_branch_keyword_arg(review_tool_set_parser,
                            'alias', 'Alias to record the tool in')
    review_tool_show_parser = review_tool_subparsers.add_parser(
        'show',
        help='Show the review tool an alias records',
        description='Show the review tool an alias records, and whether the tool has run for the review.'
    )
    _add_branch_keyword_arg(review_tool_show_parser,
                            'alias', 'Alias to show the tool of')

    writable_parser = subparsers.add_parser(
        'writable',
        help='Show or apply writable mode for git-tracked files',
        description='Writable mode keeps git-tracked files writable so they '
        'can be edited without a manual p4 edit. Git-ignored files are left '
        'to Perforce. Without an action, shows whether the mode is on.'
    )
    # Without an action, writable only shows the setting; the actions read the change.
    writable_parser.set_defaults(func=writable_command, snapshot=False)
    writable_subparsers = writable_parser.add_subparsers(
        dest='writable_action',
        help='Available writable actions',
        metavar='ACTION'
    )
    writable_subparsers.add_parser(
        'enable',
        help='Turn writable mode on and make git-tracked files writable',
        description='Turn writable mode on, then make every git-tracked file '
        'writable. Sync keeps the files it syncs writable from then on.'
    ).set_defaults(snapshot=True)
    writable_subparsers.add_parser(
        'disable',
        help='Turn writable mode off and make git-tracked files read-only',
        description='Turn writable mode off, then make git-tracked files '
        'read-only, except files opened in Perforce.'
    ).set_defaults(snapshot=True)
    writable_subparsers.add_parser(
        'apply',
        help='Make git-tracked files match the writable mode',
        description='With writable mode on, make every git-tracked file '
        'writable. With it off, make them read-only, except files opened in '
        'Perforce. Use it to fix files made read-only outside git-p4son, '
        'for example by a submit.'
    ).set_defaults(snapshot=True)

    completion_parser = subparsers.add_parser(
        'completion',
        help='Print the path to a shell completion script',
        description='Print the path to a shell completion script '
        'for bash, zsh, or powershell.'
    )
    completion_parser.set_defaults(
        func=completion_command, needs_workspace=False)
    completion_parser.add_argument(
        'shell',
        choices=['bash', 'zsh', 'powershell'],
        help='Shell to print the completion script path for'
    )
    completion_parser.add_argument(
        '-d', '--dirname',
        action='store_true',
        help='Print the directory instead of the full file path'
    )
    completion_parser.add_argument(
        '--jj',
        action='store_true',
        help='Print the script that completes jj p4son instead, to load after jj\'s own completion'
    )

    skill_parser = subparsers.add_parser(
        'skill',
        help='Install or show the Claude Code skill for git-p4son',
        description='Manage the Claude Code skill that teaches AI agents how '
        'to use git-p4son. The installed skill only tells the agent to run '
        '"git p4son skill show", so it stays current when git-p4son is '
        'upgraded.'
    )
    skill_parser.set_defaults(needs_workspace=False)
    skill_subparsers = skill_parser.add_subparsers(
        dest='skill_action',
        help='Available skill actions',
        metavar='ACTION'
    )
    skill_subparsers.add_parser(
        'install',
        help='Install the skill for Claude Code',
        description='Write the skill to ~/.claude/skills/git-p4son/SKILL.md '
        '(or under $CLAUDE_CONFIG_DIR), replacing any existing one.'
    ).set_defaults(func=skill_install_command)
    skill_subparsers.add_parser(
        'show',
        help='Print the instructions the skill gives to AI agents',
        description='Print the instructions for AI agents that ship with '
        'this version of git-p4son, followed by the workspace\'s own '
        'overrides in .git-p4son/skill-override.md, if it has any.'
    ).set_defaults(func=skill_show_command)

    return parser


# Each shell's git p4son completion script, then its jj p4son hook.
_COMPLETION_FILES = {
    'bash': ('git-p4son.bash', 'git-p4son-jj.bash'),
    'zsh': ('_git-p4son', 'git-p4son-jj.zsh'),
    'powershell': ('git-p4son.ps1', 'git-p4son-jj.ps1'),
}


def completion_command(args: argparse.Namespace) -> int:
    filename = _COMPLETION_FILES[args.shell][args.jj]
    completions_dir = files('git_p4son') / 'completions'

    log.result(
        [str(completions_dir if args.dirname else completions_dir / filename)])

    return 0


def run_command(args: argparse.Namespace) -> int:
    """Run the command as the root job, whose result is the exit code, then end the log file it opened."""
    # The run's log file starts with its own events, not ones kept from jobs run before it in the process.
    log.file_log.close()
    from .common import proto_clear
    proto_clear()
    try:
        with log.quiet(getattr(args, 'quiet', False)):
            return run_job(f'git p4son {args.command}', lambda: _result(args), root=True)
    finally:
        log.file_log.close()


def _result(args: argparse.Namespace) -> Result[int]:
    exit_code = _run_command(args)
    if exit_code != 0:
        return warn(f'Exit code {exit_code}', exit_code, exit_code=exit_code)
    if getattr(args, 'dry_run', False):
        return ok('Dry run, nothing changed', 0, exit_code=0)
    return ok('', 0, exit_code=0)


def _run_command(args: argparse.Namespace) -> int:
    """run_command's body, inside its quiet scope: find the workspace, open the backend and run the command."""
    args.invocation_dir = os.getcwd()
    jj.check_invoked_inside_workspace(args.invocation_dir)

    if not hasattr(args, 'func'):
        # Only a command whose actions name the handlers, given no action, gets here.
        raise CommandError(f'No {args.command} action specified. '
                           f'Use "git-p4son {args.command} -h" for help.')

    if not getattr(args, 'needs_workspace', True):
        if not getattr(args, 'log_once_set_up', False):
            log.file_log.discard()
            return _run_handler(args)
        try:
            return _run_handler(args)
        finally:
            # The events kept so far go in, and the rest follow, the root job's end included. A config init left
            # invalid leaves the run without a log file, rather than hiding init's own outcome.
            try:
                _open_log_file(args.invocation_dir, args.command)
            except ConfigError:
                log.file_log.discard()

    args.workspace_dir = find_workspace()
    _open_log_file(args.workspace_dir, args.command)

    dry_run = getattr(args, 'dry_run', False)
    snapshots = getattr(args, 'snapshot', True)
    # A jj snapshot rewrites the working change and adds an operation, which a dry run promises not to do.
    with open_backend(args.workspace_dir, args.backend_choice, snapshot=snapshots and not dry_run,
                      dry_run=snapshots and dry_run) as backend:
        args.backend = backend
        with in_workspace(Workspace(args.workspace_dir, backend)):
            return _run_in_workspace(args)


def _open_log_file(workspace_dir: str, command: str) -> None:
    """Write the run's events to .git-p4son/logs in a set-up workspace, unless core.log is false.

    One that can't be written leaves the run without a log file."""
    # init's workspace_lock reads the folder as the workspace being set up, so a command doesn't make it.
    if not is_set_up(workspace_dir) or not get_setting(workspace_dir, 'core', 'log', bool, True):
        log.file_log.discard()
        return
    try:
        ensure_config_dir(workspace_dir)
        log.file_log.open(os.path.join(
            workspace_dir, CONFIG_DIR, 'logs'), command)
    except OSError:
        log.file_log.discard()


def _run_in_workspace(args: argparse.Namespace) -> int:
    """Resolve the arguments that depend on the workspace, then run the command."""
    backend = args.backend
    if _needs_clean(args):
        check_no_interrupted_sync(args.workspace_dir)
        backend.check_on_sync_tip()
    if hasattr(args, 'base_branch'):
        args.base_branch, args.base_given = resolve_base(
            args.base_branch, getattr(args, 'implicit_base', False))

    if getattr(args, 'no_alias', False):
        args.alias = None

    branch_attr = getattr(args, 'branch_keyword_arg', None)
    if branch_attr and getattr(args, branch_attr) is not None:
        # Alias names ignore case, and the store writes them in lowercase.
        setattr(args, branch_attr, getattr(args, branch_attr).lower())
    if (branch_attr and getattr(args, branch_attr) == 'branch'
            and not getattr(args, 'all', False)):
        setattr(args, branch_attr, resolve_branch_keyword(
            backend, args.workspace_dir, getattr(args, 'new_alias', False)))

    if getattr(args, 'file', None) is not None:
        args.file = os.path.join(args.invocation_dir, args.file)
        args.message = read_message(args.file)

    if getattr(args, 'message_from_head', False) and args.message is None:
        args.message = message_from_head(backend.words.message_source)

    check_clean_workspace(args)
    return _run_handler(args)


@job('Finding workspace directory')
def find_workspace() -> Result[str]:
    workspace_dir = get_workspace_dir()
    if not workspace_dir:
        raise CommandError(
            'No .git directory found in the current or parent directories. '
            'Run "git p4son init" first.')
    return ok(workspace_dir, workspace_dir, workspace=workspace_dir)


@job('Resolving base')
def resolve_base(given: str | None, implicit: bool) -> Result[tuple[str, str | None]]:
    """The base as the backend resolves it, jj to a commit and git a branch to its full ref, and as given, which new
    records and update checks for; an implicit base is the backend's, below the change, and checked here."""
    backend = workspace().backend
    note = ''
    if given is None and implicit:
        given = backend.implicit_base()
        note = f' (nearest {backend.words.branch} below)'
    base: str = backend.resolve_base(given)
    # update checks the base it takes from the alias's record, once it has read it.
    if implicit:
        assert given is not None
        backend.check_base(base, given)
    resolved = branch_name(base)
    shown = resolved if given in (None, resolved) else f'{given} -> {resolved}'
    return ok(f'{shown}{note}', (base, given), base=base, given=given)


@job('Reading message from file')
def read_message(path: str) -> Result[str]:
    try:
        with open(path, encoding='utf-8') as f:
            message = f.read().strip()
    except OSError as e:
        raise CommandError(f'Failed to read message file: {e}') from e
    if not message:
        raise CommandError(f'Message file {path} is empty')
    return ok(path, message)


@job('Resolving message from {source}')
def message_from_head(source: str) -> Result[str]:
    message: str = workspace().backend.subject()
    return ok(message, message)


def _always(args: argparse.Namespace) -> bool:
    """For new and review, which always open files."""
    return True


def _needs_clean_to_edit(args: argparse.Namespace) -> bool:
    """Unless --no-edit, as opening and reverting files relies on every tracked file matching the change."""
    return not args.no_edit


def _needs_clean(args: argparse.Namespace) -> bool:
    """Whether the command's parser has a needs_clean, which says so for args."""
    needs_clean = getattr(args, 'needs_clean', None)
    return needs_clean is not None and needs_clean(args)


def check_clean_workspace(args: argparse.Namespace) -> None:
    """Check the workspace once, before the command runs, when its parser's needs_clean says so for args.

    Raises CommandError if it isn't clean. The steps of a per-commit run don't come through here."""
    if _needs_clean(args):
        args.backend.check_clean()


def _run_handler(args: argparse.Namespace) -> int:
    """Run the command's handler."""
    # set_defaults(func=...) leaves the handler untyped; every handler returns an exit code.
    return cast(int, args.func(args))


def _output_mode(args: argparse.Namespace) -> OutputMode:
    """--output, else core.output in the workspace a command that needs one runs in, else text.

    Raises ConfigError for an unknown setting."""
    if args.output is not None:
        return cast(OutputMode, args.output)
    if not getattr(args, 'needs_workspace', True):
        return 'text'
    workspace_dir = get_workspace_dir()
    if not workspace_dir:
        return 'text'
    return cast(OutputMode, get_choice(workspace_dir, 'core', 'output', OUTPUT_MODES, 'text'))


def _report(error: BaseException) -> None:
    """Report a failure the root job hasn't, as one raised before it started."""
    if not reported(error):
        report = failure_report(error)
        log.error('\n'.join([*report['error'], *report['advice']]))


def _write_redirected_output_in_utf_8() -> None:
    """Write output to a pipe or file in UTF-8, unless PYTHONIOENCODING names another, replacing what it lacks."""
    keep_encoding = bool(os.environ.get(
        'PYTHONIOENCODING', '').partition(':')[0])
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(
                encoding=None if keep_encoding or stream.isatty() else 'utf-8', errors='replace')


def _interrupt_on_ctrl_break() -> None:
    """Make a Ctrl-Break stop a run as a Ctrl-C does, where it would otherwise end Python at once."""
    if sys.platform == 'win32':
        signal.signal(signal.SIGBREAK, signal.default_int_handler)


def main() -> int:
    _write_redirected_output_in_utf_8()
    _interrupt_on_ctrl_break()
    # Handle 'complete' before argparse to avoid flag/word conflicts
    if len(sys.argv) >= 2 and sys.argv[1] == 'complete':
        words = sys.argv[2:]
        if words and words[0] == '--':
            words = words[1:]
        return run_complete(words)

    parser = create_parser()
    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        return 1

    try:
        log.set_output(_output_mode(args))
        log.verbose_mode = args.verbose

        return run_command(args)
    except KeyboardInterrupt as e:
        _report(e)
        return 1
    except CommandError as e:
        _report(e)
        return e.returncode
    except Exception as e:
        _report(e)
        return 1
    finally:
        log.file_log.close()


if __name__ == '__main__':
    sys.exit(main())
