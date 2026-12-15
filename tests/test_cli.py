"""Tests for git_p4son.cli module."""

import argparse
import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from git_p4son.changelist_store import save_changelist_alias
from git_p4son.cli import (
    _write_redirected_output_in_utf_8,
    create_parser,
    main,
    run_command,
)
from git_p4son.common import CommandError, RunError
from git_p4son.config import ConfigError, ensure_config_dir
from git_p4son.git_backend import GitBackend
from git_p4son.jobs import ok, run_job
from git_p4son.log import log
from tests.helpers import FakeP4, GitRepoTestCase, WorkspaceTestCase, captured_output, start_patch


class TestCreateParser(unittest.TestCase):
    def setUp(self):
        self.parser = create_parser()

    def test_sync_command_basic(self):
        args = self.parser.parse_args(['sync', '12345'])
        self.assertEqual(args.command, 'sync')
        self.assertEqual(args.changelist, ['12345'])
        self.assertFalse(args.force)

    def test_each_init_setting_s_help_gives_its_default(self):
        init = next(action for action in self.parser._actions
                    if isinstance(action, argparse._SubParsersAction)).choices['init']
        settings = [action for action in init._actions
                    if action.option_strings and action.dest not in ('help', 'interactive')]
        self.assertEqual(len(settings), 7)
        for action in settings:
            with self.subTest(option=action.option_strings[0]):
                self.assertIn('by default', action.help)

    def test_writable_command_without_action(self):
        args = self.parser.parse_args(['writable'])
        self.assertEqual(args.command, 'writable')
        self.assertIsNone(args.writable_action)

    def test_writable_actions(self):
        for action in ('enable', 'disable', 'apply'):
            args = self.parser.parse_args(['writable', action])
            self.assertEqual(args.writable_action, action)

    def test_sync_split_users_command_without_action(self):
        args = self.parser.parse_args(['sync-split-users'])
        self.assertEqual(args.command, 'sync-split-users')
        self.assertIsNone(args.split_users_action)

    def test_sync_split_users_list(self):
        args = self.parser.parse_args(['sync-split-users', 'list'])
        self.assertEqual(args.split_users_action, 'list')

    def test_sync_split_users_add(self):
        args = self.parser.parse_args(
            ['sync-split-users', 'add', 'alice', 'bob'])
        self.assertEqual(args.split_users_action, 'add')
        self.assertEqual(args.names, ['alice', 'bob'])
        self.assertFalse(args.me)

    def test_sync_split_users_add_me(self):
        args = self.parser.parse_args(['sync-split-users', 'add', '--me'])
        self.assertEqual(args.names, [])
        self.assertTrue(args.me)

    def test_sync_split_users_delete(self):
        args = self.parser.parse_args(
            ['sync-split-users', 'delete', '--me', 'bob'])
        self.assertEqual(args.split_users_action, 'delete')
        self.assertEqual(args.names, ['bob'])
        self.assertTrue(args.me)

    def test_sync_command_no_changelist(self):
        args = self.parser.parse_args(['sync'])
        self.assertEqual(args.changelist, [])
        self.assertFalse(args.allow_backwards)

    def test_sync_command_multiple_changelists(self):
        args = self.parser.parse_args(['sync', '123', '156', '178'])
        self.assertEqual(args.changelist, ['123', '156', '178'])

    def test_sync_command_allow_backwards(self):
        args = self.parser.parse_args(['sync', '12345', '--allow-backwards'])
        self.assertEqual(args.changelist, ['12345'])
        self.assertTrue(args.allow_backwards)

    def test_sync_force_hidden_from_help(self):
        for flag in ('--force', '-f'):
            self.assertTrue(self.parser.parse_args(
                ['sync', '100', flag]).force)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            with self.assertRaises(SystemExit):
                self.parser.parse_args(['sync', '--help'])
        self.assertNotIn('--force', out.getvalue())

    def test_sync_command_split_options(self):
        args = self.parser.parse_args(['sync'])
        self.assertIsNone(args.split_user)
        self.assertFalse(args.no_split)
        args = self.parser.parse_args(
            ['sync', '-u', 'alice', '--split-user', 'bob', '--no-split'])
        self.assertEqual(args.split_user, ['alice', 'bob'])
        self.assertTrue(args.no_split)

    def test_sync_command_dry_run(self):
        self.assertFalse(self.parser.parse_args(['sync']).dry_run)
        for flag in ('--dry-run', '-n'):
            args = self.parser.parse_args(['sync', flag])
            self.assertTrue(args.dry_run)

    def test_ignore_blocking_processes(self):
        self.assertFalse(self.parser.parse_args(
            ['sync']).ignore_blocking_processes)
        self.assertTrue(self.parser.parse_args(
            ['sync', '--ignore-blocking-processes'])
            .ignore_blocking_processes)

    def test_new_command_no_message(self):
        args = self.parser.parse_args(['new', '-b', 'main'])
        self.assertEqual(args.command, 'new')
        self.assertIsNone(args.message)

    def test_new_command(self):
        args = self.parser.parse_args(['new', '-b', 'main', '-m', 'Fix bug'])
        self.assertEqual(args.command, 'new')
        self.assertEqual(args.message, 'Fix bug')
        self.assertEqual(args.base_branch, 'main')
        self.assertFalse(args.dry_run)
        self.assertFalse(args.shelve)
        self.assertFalse(args.review)

    def test_new_and_review_leave_the_base_to_the_backend_where_update_has_a_default(self):
        """Left out, run_command takes new's and review's from the backend's implicit base."""
        for command in ('new', 'review'):
            args = self.parser.parse_args([command, '-m', 'Fix bug'])
            self.assertEqual(
                (args.base_branch, args.implicit_base), (None, True))
        args = self.parser.parse_args(['update'])
        self.assertEqual((args.base_branch, getattr(
            args, 'implicit_base', False)), (None, False))

    def test_message_file(self):
        for command in ('new', 'update', 'review'):
            args = self.parser.parse_args(
                [command, '-b', 'main', '-F', 'msg.txt'])
            self.assertEqual(args.file, 'msg.txt')
            self.assertIsNone(args.message)

    def test_no_commit_list(self):
        for command in ('new', 'update', 'review'):
            self.assertFalse(
                self.parser.parse_args([command, '-b', 'main']).no_commit_list)
            self.assertTrue(self.parser.parse_args(
                [command, '-b', 'main', '--no-commit-list']).no_commit_list)

    def test_alias_delete_all(self):
        args = self.parser.parse_args(['alias', 'delete', '--all'])
        self.assertTrue(args.all)
        self.assertFalse(
            self.parser.parse_args(['alias', 'delete', 'x']).all)
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                self.parser.parse_args(['alias', 'delete', 'x', '--all'])

    def test_per_commit(self):
        for argv in (['update'], ['new', '-b', 'main']):
            with self.subTest(argv=argv):
                self.assertFalse(self.parser.parse_args(argv).per_commit)
                self.assertTrue(self.parser.parse_args(
                    [*argv, '--per-commit']).per_commit)

    def test_review_is_new_review_per_commit(self):
        args = self.parser.parse_args(['review', '-b', 'main'])
        self.assertEqual((args.review, args.per_commit, args.shelve, args.no_alias),
                         (True, True, False, False))

    def test_review_sets_every_argument_new_has(self):
        """new_command reads them all, so one review left out would fail at runtime."""
        new = vars(self.parser.parse_args(['new', '-b', 'main']))
        review = vars(self.parser.parse_args(['review', '-b', 'main']))
        self.assertLessEqual(new.keys() - {'command'}, review.keys())

    def test_message_and_file_are_exclusive(self):
        for command in ('new', 'update', 'review'):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    self.parser.parse_args(
                        [command, '-m', 'msg', '-F', 'msg.txt'])

    def test_new_command_with_options(self):
        args = self.parser.parse_args(
            ['new', '-m', 'Fix bug', '-b', 'main', '-n', '--shelve', '--review'])
        self.assertEqual(args.message, 'Fix bug')
        self.assertEqual(args.base_branch, 'main')
        self.assertTrue(args.dry_run)
        self.assertTrue(args.shelve)
        self.assertTrue(args.review)

    def test_new_command_with_alias(self):
        args = self.parser.parse_args(
            ['new', '-b', 'main', '-m', 'Fix bug', 'myalias'])
        self.assertEqual(args.alias, 'myalias')

    def test_new_command_with_force(self):
        args = self.parser.parse_args(
            ['new', '-m', 'Fix bug', 'myalias', '-f', '-b', 'main'])
        self.assertTrue(args.force)

    def test_update_command(self):
        args = self.parser.parse_args(['update', '12345'])
        self.assertEqual(args.command, 'update')
        self.assertEqual(args.changelist, '12345')
        self.assertIsNone(args.base_branch)
        self.assertFalse(args.dry_run)
        self.assertFalse(args.no_edit)
        self.assertFalse(args.shelve)

    def test_update_command_with_options(self):
        args = self.parser.parse_args(
            ['update', '123', '-b', 'main', '-n', '--no-edit', '--shelve'])
        self.assertEqual(args.changelist, '123')
        self.assertEqual(args.base_branch, 'main')
        self.assertTrue(args.dry_run)
        self.assertTrue(args.no_edit)
        self.assertTrue(args.shelve)

    def test_update_defaults_to_branch(self):
        args = self.parser.parse_args(['update'])
        self.assertEqual(args.changelist, 'branch')

    def test_list_changes(self):
        args = self.parser.parse_args(['list-changes'])
        self.assertEqual(args.command, 'list-changes')
        self.assertIsNone(args.base_branch)

    def test_list_changes_with_base_branch(self):
        args = self.parser.parse_args(['list-changes', '-b', 'main'])
        self.assertEqual(args.base_branch, 'main')

    def test_version_flag(self):
        with self.assertRaises(SystemExit) as ctx:
            self.parser.parse_args(['--version'])
        self.assertEqual(ctx.exception.code, 0)


class TestSnapshotDefault(unittest.TestCase):
    """jj snapshots the working copy first for every command, unless its parser says it does not read the change."""

    def test_commands_that_read_the_change_snapshot(self):
        parser = create_parser()
        for argv in (['new', '-b', 'main'], ['update'], ['list-changes'], ['sync'], ['writable', 'apply'],
                     ['writable', 'enable'], ['writable', 'disable']):
            with self.subTest(argv=argv):
                self.assertTrue(
                    getattr(parser.parse_args(argv), 'snapshot', True))

    def test_commands_that_do_not_read_the_change_skip_it(self):
        parser = create_parser()
        for argv in (['writable'], ['alias', 'list'], ['alias', 'show'], ['sync-split-users']):
            with self.subTest(argv=argv):
                self.assertFalse(parser.parse_args(argv).snapshot)


class TestCleanCheckDefault(unittest.TestCase):
    """run_command checks the workspace for the commands that open files, unless --no-edit."""

    def needs_clean(self, argv):
        args = create_parser().parse_args(argv)
        return getattr(args, 'needs_clean', lambda args: False)(args)

    def test_commands_that_open_files_need_a_clean_workspace(self):
        for argv in (['new', '-b', 'main'], ['update'], ['update', '--no-edit', '--per-commit'],
                     ['new', '-b', 'main', '--per-commit'], ['review', '-b', 'main']):
            with self.subTest(argv=argv):
                self.assertTrue(self.needs_clean(argv))

    def test_no_edit_and_other_commands_do_not(self):
        for argv in (['update', '--no-edit'], ['list-changes'], ['sync']):
            with self.subTest(argv=argv):
                self.assertFalse(self.needs_clean(argv))


@mock.patch('git_p4son.cli.get_workspace_dir', return_value='/ws')
class TestRunCommand(unittest.TestCase):
    def setUp(self):
        # The workspace is fake, so its lock, git's clean check and base lookup are too.
        start_patch(self, 'git_p4son.backend.command_lock')
        self.check_clean = start_patch(
            self, 'git_p4son.git_backend.check_git_workspace_clean')
        self.check_on_sync_tip = start_patch(
            self, 'git_p4son.git_backend.GitBackend.check_on_sync_tip')
        start_patch(
            self, 'git_p4son.git_backend.GitBackend.check_base')
        start_patch(self, 'git_p4son.git_backend.resolve_commit')
        start_patch(self, 'git_p4son.git_backend.branch_exists',
                    return_value=False)

    @mock.patch('git_p4son.cli.update_command', return_value=0)
    def test_checks_the_workspace_once_before_a_command_that_edits(self, _update, _ws):
        for argv, checks in ((['update', '100'], 1), (['update', '100', '--no-edit'], 0),
                             (['update', '100', '--no-edit', '--per-commit'], 1), (['list-changes'], 0)):
            with self.subTest(argv=argv), mock.patch('git_p4son.cli.list_changes_command', return_value=0):
                self.check_clean.reset_mock()
                self.check_on_sync_tip.reset_mock()
                with captured_output():
                    run_command(create_parser().parse_args(argv))
                self.assertEqual(self.check_clean.call_count, checks)
                self.assertEqual(
                    self.check_on_sync_tip.call_count, checks)

    @mock.patch('git_p4son.cli.sync_command', return_value=0)
    def test_dispatches_sync(self, mock_sync, _ws):
        parser = create_parser()
        args = parser.parse_args(['sync', '100'])
        result = run_command(args)
        mock_sync.assert_called_once_with(args)
        self.assertEqual(result, 0)

    @mock.patch('git_p4son.cli.sync_command', return_value=0)
    def test_jj_r_naming_another_workspace_is_refused(self, mock_sync, _ws):
        with tempfile.TemporaryDirectory() as other, \
                mock.patch.dict(os.environ, {'JJ_WORKSPACE_ROOT': other}), \
                self.assertRaisesRegex(CommandError, '-R is not supported'):
            run_command(create_parser().parse_args(['sync']))
        mock_sync.assert_not_called()

    @mock.patch('git_p4son.cli.sync_command', return_value=0)
    def test_dry_run_ends_with_one_final_status_line(self, _sync, _ws):
        with captured_output() as out:
            run_command(create_parser().parse_args(['sync', '-n']))
        self.assertTrue(out.getvalue().endswith(
            '\n[ok] Dry run, nothing changed\n'))

    @mock.patch('git_p4son.cli.sync_command', return_value=0)
    def test_real_run_has_no_dry_run_line(self, _sync, _ws):
        with captured_output() as out:
            run_command(create_parser().parse_args(['sync']))
        self.assertNotIn('Dry run', out.getvalue())

    @mock.patch('git_p4son.cli.writable_command', return_value=0)
    def test_dispatches_writable(self, mock_writable, _ws):
        args = create_parser().parse_args(['writable', 'apply'])
        self.assertEqual(run_command(args), 0)
        mock_writable.assert_called_once_with(args)

    @mock.patch('git_p4son.cli.sync_split_users_command', return_value=0)
    def test_dispatches_sync_split_users(self, mock_split_users, _ws):
        args = create_parser().parse_args(['sync-split-users', 'list'])
        self.assertEqual(run_command(args), 0)
        mock_split_users.assert_called_once_with(args)

    @mock.patch('git_p4son.git_backend.get_current_branch', return_value='feat/x')
    @mock.patch('git_p4son.cli.new_command', return_value=0)
    def test_dispatches_new(self, mock_new, _branch, _ws):
        parser = create_parser()
        args = parser.parse_args(['new', '-b', 'main', '-m', 'msg'])
        result = run_command(args)
        mock_new.assert_called_once_with(args)
        self.assertEqual(result, 0)

    @mock.patch('git_p4son.git_backend.get_head_subject', return_value='Add feature')
    @mock.patch('git_p4son.git_backend.get_current_branch', return_value='feat/x')
    @mock.patch('git_p4son.cli.new_command', return_value=0)
    def test_new_defaults_message_from_head(self, mock_new, _branch, _head, _ws):
        parser = create_parser()
        args = parser.parse_args(['new', '-b', 'main'])
        result = run_command(args)
        self.assertEqual(args.message, 'Add feature')
        mock_new.assert_called_once_with(args)
        self.assertEqual(result, 0)

    @mock.patch('git_p4son.git_backend.get_head_subject', return_value='Add feature')
    @mock.patch('git_p4son.git_backend.get_current_branch', return_value='feat/x')
    @mock.patch('git_p4son.cli.new_command', return_value=0)
    def test_new_explicit_message_takes_precedence(self, mock_new, _branch, _head, _ws):
        parser = create_parser()
        args = parser.parse_args(['new', '-b', 'main', '-m', 'Explicit msg'])
        result = run_command(args)
        self.assertEqual(args.message, 'Explicit msg')
        _head.assert_not_called()
        self.assertEqual(result, 0)

    @mock.patch('git_p4son.git_backend.get_head_subject', return_value=None)
    @mock.patch('git_p4son.git_backend.get_current_branch', return_value='feat/x')
    def test_new_no_commits_returns_error(self, _branch, _head, _ws):
        parser = create_parser()
        args = parser.parse_args(['new', '-b', 'main'])
        with self.assertRaisesRegex(CommandError, 'No commits found'):
            run_command(args)

    @mock.patch('git_p4son.git_backend.get_head_subject', return_value='Review change')
    @mock.patch('git_p4son.git_backend.get_current_branch', return_value='feat/bar')
    @mock.patch('git_p4son.cli.new_command', return_value=0)
    def test_review_defaults_message_from_head(self, mock_new, _branch, _head, _ws):
        parser = create_parser()
        args = parser.parse_args(['review', '-b', 'main'])
        result = run_command(args)
        self.assertEqual(args.message, 'Review change')
        mock_new.assert_called_once_with(args)
        self.assertEqual(result, 0)

    @mock.patch('git_p4son.git_backend.get_head_subject', return_value='Add feature')
    @mock.patch('git_p4son.git_backend.get_current_branch', return_value='feat/x')
    @mock.patch('git_p4son.cli.update_command', return_value=0)
    def test_update_keeps_message_unset(self, mock_update, _branch, _head, _ws):
        args = create_parser().parse_args(['update'])
        result = run_command(args)
        self.assertIsNone(args.message)
        _head.assert_not_called()
        self.assertEqual(result, 0)

    @mock.patch('git_p4son.git_backend.get_head_subject', return_value='Add feature')
    @mock.patch('git_p4son.git_backend.get_current_branch', return_value='feat/x')
    @mock.patch('git_p4son.cli.new_command', return_value=0)
    def test_message_read_from_file(self, mock_new, _branch, _head, _ws):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, 'msg.txt'), 'w') as f:
                f.write('Title\n\nBody line\n\n')
            args = create_parser().parse_args(
                ['new', '-b', 'main', '-F', 'msg.txt'])
            with mock.patch('os.getcwd', return_value=tmp):
                result = run_command(args)
        self.assertEqual(result, 0)
        self.assertEqual(args.message, 'Title\n\nBody line')
        self.assertEqual(args.file, os.path.join(tmp, 'msg.txt'))
        _head.assert_not_called()

    @mock.patch('git_p4son.git_backend.get_current_branch', return_value='feat/x')
    @mock.patch('git_p4son.cli.new_command', return_value=0)
    def test_missing_message_file_returns_error(self, mock_new, _branch, _ws):
        with tempfile.TemporaryDirectory() as tmp:
            args = create_parser().parse_args(
                ['new', '-b', 'main', '-F', 'missing.txt'])
            with mock.patch('os.getcwd', return_value=tmp), \
                    self.assertRaisesRegex(CommandError,
                                           'Failed to read message file'):
                run_command(args)
        mock_new.assert_not_called()

    @mock.patch('git_p4son.git_backend.get_current_branch', return_value='feat/x')
    @mock.patch('git_p4son.cli.new_command', return_value=0)
    def test_empty_message_file_returns_error(self, mock_new, _branch, _ws):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, 'msg.txt'), 'w') as f:
                f.write('\n  \n')
            args = create_parser().parse_args(
                ['new', '-b', 'main', '-F', 'msg.txt'])
            with mock.patch('os.getcwd', return_value=tmp), \
                    self.assertRaisesRegex(CommandError, 'is empty'):
                run_command(args)
        mock_new.assert_not_called()

    @mock.patch('git_p4son.cli.update_command', return_value=0)
    def test_dispatches_update(self, mock_update, _ws):
        parser = create_parser()
        args = parser.parse_args(['update', '100'])
        result = run_command(args)
        mock_update.assert_called_once_with(args)
        self.assertEqual(result, 0)

    @mock.patch('git_p4son.cli.list_changes_command', return_value=0)
    def test_resolves_the_base_under_a_heading(self, _lc, _ws):
        for argv, base in ((['list-changes'], 'HEAD~1'), (['list-changes', '-b', 'main'], 'main')):
            with self.subTest(argv=argv), captured_output() as out:
                run_command(create_parser().parse_args(argv))
            self.assertIn(f'# Resolving base\n[ok] {base}\n', out.getvalue())

    @mock.patch('git_p4son.cli.list_changes_command', return_value=0)
    def test_dispatches_list_changes(self, mock_lc, _ws):
        parser = create_parser()
        args = parser.parse_args(['list-changes'])
        result = run_command(args)
        mock_lc.assert_called_once_with(args)
        self.assertEqual(result, 0)


class TestBranchKeyword(unittest.TestCase):
    def setUp(self):
        start_patch(self, 'git_p4son.backend.command_lock')
        start_patch(self, 'git_p4son.git_backend.check_git_workspace_clean')
        start_patch(
            self, 'git_p4son.git_backend.GitBackend.check_on_sync_tip')
        start_patch(
            self, 'git_p4son.git_backend.GitBackend.check_base')
        start_patch(self, 'git_p4son.git_backend.resolve_commit')
        start_patch(self, 'git_p4son.git_backend.branch_exists',
                    return_value=False)

    @mock.patch('git_p4son.git_backend.get_current_branch', return_value='feat/foo')
    def test_resolves_branch_to_alias(self, _branch):
        result = GitBackend('/ws').suggested_alias()
        self.assertEqual(result, 'feat-foo')

    @mock.patch('git_p4son.git_backend.get_current_branch', return_value='feat/bar')
    @mock.patch('git_p4son.cli.get_workspace_dir', return_value='/ws')
    @mock.patch('git_p4son.cli.new_command', return_value=0)
    def test_run_command_resolves_at_branch_for_review(
            self, mock_new, _ws, _branch):
        args = create_parser().parse_args(
            ['review', '-b', 'main', '-m', 'msg'])
        result = run_command(args)
        self.assertEqual(args.alias, 'feat-bar')
        mock_new.assert_called_once_with(args)
        self.assertEqual(result, 0)

    @mock.patch('git_p4son.git_backend.get_current_branch', return_value='feat/bar')
    @mock.patch('git_p4son.cli.get_workspace_dir', return_value='/ws')
    @mock.patch('git_p4son.alias.load_changelist_alias', return_value='100')
    def test_alias_show_prints_only_the_changelist(
            self, mock_load, _ws, _branch):
        """Resolves the branch and keeps all logging off stdout."""
        args = create_parser().parse_args(['alias', 'show'])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            result = run_command(args)
        self.assertEqual(result, 0)
        self.assertEqual(out.getvalue(), '100\n')
        mock_load.assert_called_once_with('feat-bar', '/ws')
        self.assertFalse(log.quiet_mode)

    @mock.patch('git_p4son.git_backend.get_current_branch', return_value='feat/bar')
    @mock.patch('git_p4son.cli.get_workspace_dir', return_value='/ws')
    @mock.patch('git_p4son.alias.load_changelist_alias', side_effect=CommandError('no alias'))
    def test_quiet_command_that_fails_leaves_quiet_mode_off(self, _load, _ws, _branch):
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(CommandError):
            run_command(create_parser().parse_args(['alias', 'show']))
        self.assertFalse(log.quiet_mode)

    @mock.patch('git_p4son.cli.get_workspace_dir', return_value='/ws')
    def test_alias_without_action_asks_for_one(self, _ws):
        args = create_parser().parse_args(['alias'])
        with self.assertRaisesRegex(
                CommandError,
                '^No alias action specified. Use "git-p4son alias -h" for help.$'):
            run_command(args)

    @mock.patch('git_p4son.git_backend.get_current_branch', return_value=None)
    @mock.patch('git_p4son.cli.get_workspace_dir', return_value='/ws')
    @mock.patch('git_p4son.cli.alias_delete_command', return_value=0)
    def test_alias_delete_all_skips_resolution(
            self, mock_alias, _ws, mock_branch):
        """--all names no alias, so it works on a detached HEAD."""
        args = create_parser().parse_args(['alias', 'delete', '--all'])
        self.assertEqual(run_command(args), 0)
        mock_branch.assert_not_called()
        mock_alias.assert_called_once_with(args)

    @mock.patch('git_p4son.git_backend.get_current_branch', return_value=None)
    def test_detached_head_raises(self, _branch):
        with self.assertRaisesRegex(CommandError, 'detached HEAD'):
            GitBackend('/ws').suggested_alias()

    @mock.patch('git_p4son.git_backend.get_current_branch', return_value='main')
    def test_main_branch_resolves_to_main(self, _branch):
        result = GitBackend('/ws').suggested_alias()
        self.assertEqual(result, 'main')

    def test_new_defaults_to_branch(self):
        args = create_parser().parse_args(['new', '-b', 'main', '-m', 'msg'])
        self.assertEqual(args.alias, 'branch')

    @mock.patch('git_p4son.cli.new_command', return_value=0)
    @mock.patch('git_p4son.cli.get_workspace_dir', return_value='/ws')
    @mock.patch('git_p4son.git_backend.get_current_branch', return_value='feat/xyz')
    def test_no_alias_skips_resolution(self, _branch, _ws, mock_new):
        args = create_parser().parse_args(
            ['new', '-b', 'main', '-m', 'msg', '--no-alias'])
        result = run_command(args)
        self.assertIsNone(args.alias)
        self.assertEqual(result, 0)

    @mock.patch('git_p4son.cli.new_command', return_value=0)
    @mock.patch('git_p4son.cli.get_workspace_dir', return_value='/ws')
    def test_explicit_alias_unchanged(self, _ws, mock_new):
        args = create_parser().parse_args(
            ['new', '-b', 'main', '-m', 'msg', 'myalias'])
        result = run_command(args)
        self.assertEqual(args.alias, 'myalias')
        self.assertEqual(result, 0)


class TestCommandsWithoutWorkspace(unittest.TestCase):
    """init, completion and skill run outside a git workspace."""

    @mock.patch('git_p4son.cli.get_workspace_dir')
    @mock.patch('git_p4son.cli.init_command', return_value=0)
    def test_init(self, mock_init, mock_ws):
        args = create_parser().parse_args(['init'])
        self.assertEqual(run_command(args), 0)
        mock_init.assert_called_once_with(args)
        mock_ws.assert_not_called()

    @mock.patch('git_p4son.cli.get_workspace_dir')
    @mock.patch('git_p4son.cli.completion_command', return_value=0)
    def test_completion(self, mock_completion, mock_ws):
        args = create_parser().parse_args(['completion', 'zsh'])
        self.assertEqual(run_command(args), 0)
        mock_completion.assert_called_once_with(args)
        mock_ws.assert_not_called()

    @mock.patch('git_p4son.cli.get_workspace_dir')
    @mock.patch('git_p4son.cli.skill_show_command', return_value=0)
    def test_skill(self, mock_show, mock_ws):
        args = create_parser().parse_args(['skill', 'show'])
        self.assertEqual(run_command(args), 0)
        mock_show.assert_called_once_with(args)
        mock_ws.assert_not_called()

    @mock.patch('git_p4son.cli.get_workspace_dir')
    def test_skill_without_action_asks_for_one(self, mock_ws):
        args = create_parser().parse_args(['skill'])
        with self.assertRaisesRegex(
                CommandError,
                '^No skill action specified. Use "git-p4son skill -h" for help.$'):
            run_command(args)
        mock_ws.assert_not_called()


@mock.patch('sys.argv', ['git-p4son', 'list-changes'])
class TestMain(unittest.TestCase):
    """main turns what run_command raises into error lines and an exit code."""

    def _main(self, side_effect):
        with mock.patch('git_p4son.cli.run_command', side_effect=side_effect), \
                contextlib.redirect_stderr(io.StringIO()) as err, \
                contextlib.redirect_stdout(io.StringIO()):
            rc = main()
        return rc, err.getvalue()

    def test_success_returns_the_command_exit_code(self):
        self.assertEqual(self._main([0])[0], 0)

    def test_run_error_prints_stderr_and_passes_on_the_return_code(self):
        rc, err = self._main(RunError('p4 sync', returncode=4,
                                      stderr=['p4: boom']))
        self.assertEqual(rc, 4)
        self.assertIn('p4: boom', err)
        self.assertIn('Process failed with return code 4', err)

    def test_command_error_prints_its_message_and_return_code(self):
        rc, err = self._main(CommandError('Nope', returncode=3))
        self.assertEqual(rc, 3)
        self.assertIn('Nope', err)

    def test_ctrl_c_is_reported_as_cancelled(self):
        rc, err = self._main(KeyboardInterrupt())
        self.assertEqual(rc, 1)
        self.assertIn('Operation cancelled by user', err)

    def test_unexpected_error_prints_its_message(self):
        rc, err = self._main(ValueError('weird'))
        self.assertEqual(rc, 1)
        self.assertIn('weird', err)


class TestCompletionCommand(unittest.TestCase):
    def path(self, *argv):
        with captured_output() as out:
            self.assertEqual(run_command(
                create_parser().parse_args(['completion', *argv])), 0)
        return out.getvalue().strip()

    def test_prints_each_shell_s_script_and_jj_p4son_hook(self):
        for argv, name in ((['bash'], 'git-p4son.bash'), (['zsh'], '_git-p4son'), (['powershell'], 'git-p4son.ps1'),
                           (['bash', '--jj'], 'git-p4son-jj.bash'), (['zsh',
                                                                      '--jj'], 'git-p4son-jj.zsh'),
                           (['powershell', '--jj'], 'git-p4son-jj.ps1')):
            with self.subTest(argv=argv):
                path = self.path(*argv)
                self.assertEqual(os.path.basename(path), name)
                self.assertTrue(os.path.isfile(path))


class TestJsonResult(GitRepoTestCase):
    """--output json prints only JSON lines, a command's result included, as a result event."""

    def build_workspace(self):
        super().build_workspace()
        for subject in ('Initial', 'Add feature'):
            self.commit(subject)

    def setUp(self):
        super().setUp()
        self.p4 = FakeP4(self.ws)
        self.p4.install(self)
        self.p4.pending['101'] = ['Pending']
        save_changelist_alias('feature', '101', self.ws, force=False)
        start_patch(self, 'git_p4son.skill.get_workspace_dir',
                    return_value=self.ws)
        self.addCleanup(log.set_output, 'text')
        log.set_output('json')

    def results(self, *argv):
        records = [json.loads(line) for line in self.p4son(*argv).splitlines()]
        return [record['lines'] for record in records if record['kind'] == 'result']

    def test_each_command_s_result_is_an_event(self):
        for argv, check in ((['list-changes', '-b', 'HEAD~1'], lambda lines: lines == ['1. Add feature']),
                            (['alias', 'show', 'feature'],
                             lambda lines: lines == ['101']),
                            (['alias', 'clean', '--porcelain'],
                             lambda lines: lines == ['kept feature 101']),
                            (['completion', 'bash'], lambda lines: len(
                                lines) == 1 and lines[0].endswith('git-p4son.bash')),
                            (['skill', 'show'], lambda lines: lines[0] == '# Working with git-p4son')):
            with self.subTest(argv=argv):
                [lines] = self.results(*argv)
                self.assertTrue(check(lines), lines)


_CTRL_BREAK_SCRIPT = """import time
from git_p4son.cli import _interrupt_on_ctrl_break
_interrupt_on_ctrl_break()
try:
    # The Ctrl-Break can land before print returns.
    print('ready', flush=True)
    # Short sleeps, as on Windows a Ctrl-Break, unlike a Ctrl-C, doesn't end one early.
    for _ in range(300):
        time.sleep(0.1)
except KeyboardInterrupt:
    print('interrupted')
"""


@unittest.skipUnless(sys.platform == 'win32', "Ctrl-Break is a Windows console's")
class TestCtrlBreak(unittest.TestCase):
    def test_a_ctrl_break_interrupts_a_run_as_a_ctrl_c_does(self):
        if sys.platform == 'win32':
            process = subprocess.Popen([sys.executable, '-c', _CTRL_BREAK_SCRIPT], stdout=subprocess.PIPE, text=True,
                                       creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
            assert process.stdout is not None
            self.assertEqual(process.stdout.readline().strip(), 'ready')
            process.send_signal(signal.CTRL_BREAK_EVENT)
            out, _ = process.communicate(timeout=30)
            self.assertEqual(out.strip(), 'interrupted')


class TestRedirectedOutput(GitRepoTestCase):
    """Output redirected in an encoding that lacks a character, as Windows' cp1252, is written in UTF-8."""

    def build_workspace(self):
        super().build_workspace()
        for subject in ('Initial', 'Ship it \U0001f680'):
            self.commit(subject)

    def main_into(self, *argv, **environ):
        out = io.TextIOWrapper(io.BytesIO(), encoding='cp1252')
        with mock.patch.dict(os.environ), mock.patch('sys.argv', ['git-p4son', *argv]), \
                mock.patch('sys.stdout', out), \
                mock.patch('sys.stderr', io.StringIO()), \
                mock.patch('git_p4son.cli.get_workspace_dir', return_value=self.ws):
            os.environ.pop('PYTHONIOENCODING', None)
            os.environ.update(environ)
            rc = main()
            out.flush()
        return rc, out.buffer.getvalue()

    def test_a_result_outside_the_encoding_is_written_in_utf_8(self):
        rc, written = self.main_into('list-changes', '-b', 'HEAD~1')
        self.assertEqual(rc, 0)
        self.assertIn('1. Ship it \U0001f680'.encode(), written)

    def test_pythonioencoding_keeps_its_encoding_and_gets_a_replacement_for_what_it_lacks(self):
        rc, written = self.main_into(
            'list-changes', '-b', 'HEAD~1', PYTHONIOENCODING='cp1252')
        self.assertEqual(rc, 0)
        self.assertIn(b'1. Ship it ?', written)

    def test_pythonioencoding_with_only_an_error_handler_still_writes_utf_8(self):
        rc, written = self.main_into(
            'list-changes', '-b', 'HEAD~1', PYTHONIOENCODING=':replace')
        self.assertEqual(rc, 0)
        self.assertIn('1. Ship it \U0001f680'.encode(), written)

    def test_a_terminal_keeps_its_encoding_and_gets_a_replacement_for_what_it_lacks(self):
        class Terminal(io.BytesIO):
            def isatty(self):
                return True
        out = io.TextIOWrapper(Terminal(), encoding='cp1252')
        with mock.patch('sys.stdout', out), mock.patch('sys.stderr', io.StringIO()):
            _write_redirected_output_in_utf_8()
        out.write('Ship it \U0001f680 \u00e5')
        out.flush()
        self.assertEqual(out.buffer.getvalue(),
                         'Ship it ? \u00e5'.encode('cp1252'))


class TestOutputMode(WorkspaceTestCase):
    def mode(self, *argv):
        from git_p4son.cli import _output_mode, create_parser
        with mock.patch('git_p4son.cli.get_workspace_dir', return_value=self.ws):
            return _output_mode(create_parser().parse_args(argv))

    def test_text_by_default(self):
        self.assertEqual(self.mode('sync'), 'text')

    def test_core_output_sets_the_default(self):
        self.write_config('[core]\noutput = "tree"\n')
        self.assertEqual(self.mode('sync'), 'tree')

    def test_the_option_overrides_the_setting(self):
        self.write_config('[core]\noutput = "tree"\n')
        self.assertEqual(self.mode('--output', 'json', 'sync'), 'json')

    def test_an_unknown_setting_is_refused(self):
        self.write_config('[core]\noutput = "html"\n')
        with self.assertRaisesRegex(ConfigError, 'core.output in config.toml must be one of text, tree, json, '
                                    'not "html"'):
            self.mode('sync')

    def test_a_command_outside_a_workspace_reads_no_setting(self):
        self.write_config('[core]\noutput = "html"\n')
        self.assertEqual(self.mode('skill', 'show'), 'text')


class TestLogFile(GitRepoTestCase):
    def build_workspace(self):
        super().build_workspace()
        self.commit('Initial')

    def logs(self):
        folder = os.path.join(self.ws, '.git-p4son', 'logs')
        return os.listdir(folder) if os.path.isdir(folder) else []

    def test_a_run_writes_its_events_to_a_log_file(self):
        self.write_config('')
        self.p4son('list-changes', '-b', 'HEAD')
        [name] = self.logs()
        self.assertTrue(name.endswith('-list-changes.jsonl'))
        with open(os.path.join(self.ws, '.git-p4son', 'logs', name), encoding='utf-8') as f:
            self.assertIn('"title": "Listing changes"', f.read())

    def test_core_log_false_writes_none(self):
        self.write_config('[core]\nlog = false\n')
        self.p4son('list-changes', '-b', 'HEAD')
        self.assertEqual(self.logs(), [])

    def init(self, sets_up):
        """Run init in the workspace, with a handler that sets the workspace up if sets_up and then fails; returns
        the events of the log file it wrote."""
        def handler(args):
            if sets_up:
                ensure_config_dir(self.ws)
            raise CommandError('Stopped')
        shutil.rmtree(os.path.join(self.ws, '.git-p4son'), ignore_errors=True)
        cwd = os.getcwd()
        os.chdir(self.ws)
        self.addCleanup(os.chdir, cwd)
        with mock.patch('git_p4son.cli.init_command', handler), captured_output():
            with self.assertRaises(CommandError):
                run_command(create_parser().parse_args(['init']))
        folder = os.path.join(self.ws, '.git-p4son', 'logs')
        names = self.logs()
        if not names:
            return None
        [name] = names
        self.assertTrue(name.endswith('-init.jsonl'))
        with open(os.path.join(folder, name), encoding='utf-8') as f:
            return [json.loads(line) for line in f]

    def test_init_writes_its_whole_run_to_a_log_file_once_it_has_set_the_workspace_up(self):
        events = self.init(sets_up=True)
        self.assertEqual((events[0]['kind'], events[0]
                         ['title']), ('job_start', 'git p4son init'))
        self.assertEqual((events[-1]['kind'], events[-1]
                         ['job']), ('job_end', events[0]['job']))
        self.assertEqual(events[-1]['failure']['error'], ['Stopped'])

    def test_init_with_an_invalid_config_reports_its_own_failure_and_writes_no_log_file(self):
        def handler(args):
            self.write_config('[core\n')
            raise CommandError('Stopped')
        cwd = os.getcwd()
        os.chdir(self.ws)
        self.addCleanup(os.chdir, cwd)
        with mock.patch('git_p4son.cli.init_command', handler), captured_output(), \
                self.assertRaisesRegex(CommandError, '^Stopped$'):
            run_command(create_parser().parse_args(['init']))
        self.assertEqual(self.logs(), [])

    def test_a_run_after_one_without_a_log_file_writes_its_whole_run(self):
        self.write_config('[core]\nlog = false\n')
        self.p4son('list-changes', '-b', 'HEAD')
        events = self.init(sets_up=True)
        self.assertEqual(events[0]['kind'], 'job_start')

    def test_a_run_s_log_file_holds_only_its_own_events(self):
        """Jobs run outside a run, as tests run them, don't reach the next run's log file."""
        self.p4son('list-changes', '-b', 'HEAD')
        with captured_output():
            run_job('Stray job', lambda: ok('Done'))
        events = self.init(sets_up=True)
        self.assertEqual((events[0]['kind'], events[0]
                         ['title']), ('job_start', 'git p4son init'))

    def test_init_that_stops_before_setting_the_workspace_up_writes_none(self):
        self.assertIsNone(self.init(sets_up=False))
        self.assertFalse(os.path.isdir(os.path.join(self.ws, '.git-p4son')))


if __name__ == '__main__':
    unittest.main()
