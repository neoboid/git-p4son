"""Tests for git_p4son.sync_split_users module."""

import tempfile
import unittest
from unittest import mock

from git_p4son.common import CommandError, RunError
from git_p4son.config import ConfigError, config_path, load_config
from git_p4son.sync_split_users import (
    get_split_users,
    is_self_split,
    resolve_split_users,
    set_self_split,
    set_split_users,
    sync_split_users_command,
    USER_PLACEHOLDER,
)
from git_p4son.jobs import failure_report
from tests.helpers import (
    captured_output,
    report,
    save_config,
    cli_args,
    start_patch,
    WorkspaceTestCase,
)


class TestSplitUsersConfig(unittest.TestCase):
    def test_empty_when_not_configured(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            self.assertEqual(get_split_users(tmpdir), [])

    def test_empty_when_sync_section_lacks_key(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            save_config(tmpdir, {'sync': {'other': 'value'}})
            self.assertEqual(get_split_users(tmpdir), [])

    def test_set_and_read_back_in_order(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            users = ['bob', USER_PLACEHOLDER, 'alice']
            set_split_users(tmpdir, users)
            self.assertEqual(get_split_users(tmpdir), users)

    def test_set_empty_list(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            set_split_users(tmpdir, ['alice'])
            set_split_users(tmpdir, [])
            self.assertEqual(get_split_users(tmpdir), [])
            self.assertEqual(load_config(tmpdir)['sync']['split-users'], [])

    def test_set_preserves_other_settings(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            save_config(tmpdir, {'depot': {'root': '//ws'},
                                 'sync': {'other': 'value'}})
            set_split_users(tmpdir, ['alice'])
            config = load_config(tmpdir)
            self.assertEqual(config['depot'], {'root': '//ws'})
            self.assertEqual(config['sync']['other'], 'value')

    def test_non_list_value_is_an_error(self):
        """A hand-edited single string is refused, not silently ignored."""
        with tempfile.TemporaryDirectory() as tmpdir:
            save_config(tmpdir, {'sync': {'split-users': 'alice'}})
            with self.assertRaises(ConfigError):
                get_split_users(tmpdir)

    def test_non_string_entries_are_an_error(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            save_config(tmpdir, {'sync': {'split-users': ['alice', 1]}})
            with self.assertRaises(ConfigError):
                get_split_users(tmpdir)


class TestSelfSplit(unittest.TestCase):
    def test_enabling_appends_the_placeholder(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            set_split_users(tmpdir, ['bob'])
            set_self_split(tmpdir, True)
            self.assertEqual(get_split_users(tmpdir), [
                             'bob', USER_PLACEHOLDER])
            self.assertTrue(is_self_split(tmpdir))

    def test_disabling_removes_only_the_placeholder(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            set_split_users(tmpdir, ['bob', USER_PLACEHOLDER, 'carol'])
            set_self_split(tmpdir, False)
            self.assertEqual(get_split_users(tmpdir), ['bob', 'carol'])
            self.assertFalse(is_self_split(tmpdir))


@mock.patch('git_p4son.sync_split_users.get_p4_user')
class TestResolveSplitUsers(unittest.TestCase):
    def test_placeholder_becomes_the_current_user(self, mock_user):
        mock_user.return_value = 'carol'
        self.assertEqual(resolve_split_users(['bob', USER_PLACEHOLDER], '/ws'),
                         ['bob', 'carol'])

    def test_p4_failure_is_shown_before_the_error(self, mock_user):
        mock_user.side_effect = RunError(
            'p4 info failed', stderr=['Connect to server failed'])
        with self.assertRaisesRegex(CommandError, '--no-split') as raised:
            resolve_split_users([USER_PLACEHOLDER], '/ws')
        self.assertEqual(failure_report(raised.exception)['items'], [
                         {'shape': 'items', 'label': 'p4 said', 'entries': ['Connect to server failed']}])

    def test_unknown_user_is_an_error(self, mock_user):
        mock_user.return_value = None
        with self.assertRaisesRegex(CommandError, 'Cannot determine'):
            resolve_split_users([USER_PLACEHOLDER], '/ws')


class TestSyncSplitUsersList(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        self.mock_user = start_patch(self, 'git_p4son.sync_split_users.get_p4_user',
                                     return_value='alice')

    def _run(self, action):
        args = cli_args(['sync-split-users'] + ([action] if action else []),
                        workspace_dir=self.ws)
        with captured_output() as out:
            code = sync_split_users_command(args)
        self.out = out.getvalue()
        return code

    def _printed(self):
        lines = self.out.splitlines()
        return [line.strip() for line in lines[lines.index('Configured:') + 1:] if line.startswith('  ')]

    def test_lists_users_in_order(self):
        set_split_users(self.ws, ['bob', 'carol'])
        self.assertEqual(self._run('list'), 0)
        self.assertEqual(self._printed(), ['bob', 'carol'])
        self.mock_user.assert_not_called()

    def test_bare_command_lists(self):
        set_split_users(self.ws, ['bob'])
        self.assertEqual(self._run(None), 0)
        self.assertEqual(self._printed(), ['bob'])

    def test_placeholder_shown_with_resolved_name(self):
        set_split_users(self.ws, [USER_PLACEHOLDER, 'bob'])
        self.assertEqual(self._run('list'), 0)
        self.assertEqual(self._printed(), ['$(user) (alice)', 'bob'])

    def test_placeholder_shown_bare_when_p4_fails(self):
        self.mock_user.side_effect = RunError('p4 info failed')
        set_split_users(self.ws, [USER_PLACEHOLDER, 'bob'])
        self.assertEqual(self._run('list'), 0)
        self.assertEqual(self._printed(), ['$(user)', 'bob'])

    def test_placeholder_shown_bare_without_p4_installed(self):
        self.mock_user.side_effect = FileNotFoundError('p4')
        set_split_users(self.ws, [USER_PLACEHOLDER])
        self.assertEqual(self._run('list'), 0)
        self.assertEqual(self._printed(), ['$(user)'])

    def test_empty_list_prints_a_hint(self):
        self.assertEqual(self._run('list'), 0)
        self.assertIn(
            '[ok] None configured. Add yourself with: git p4son sync-split-users add --me', self.out)
        self.mock_user.assert_not_called()


class TestSyncSplitUsersAdd(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        # The server knows alice (spelled "Alice") and bob.
        self.mock_existing = start_patch(self, 'git_p4son.sync_split_users.get_existing_p4_users',
                                         side_effect=lambda names, _ws: [
                                             {'alice': 'Alice', 'bob': 'bob'}[n.lower()] for n in names
                                             if n.lower() in ('alice', 'bob')])

    def _run(self, *names, me=False):
        args = cli_args(['sync-split-users', 'add', *names]
                        + (['--me'] if me else []), workspace_dir=self.ws)
        with captured_output() as out:
            code = sync_split_users_command(args)
        self.out = out.getvalue()
        return code

    def test_keeps_the_comments_in_config_toml(self):
        self.write_config('# Team settings.\n[sync]\nsplit-users = []\n')
        self._run('bob')
        with open(config_path(self.ws), encoding='utf-8') as f:
            self.assertEqual(
                f.read(), '# Team settings.\n[sync]\nsplit-users = ["bob"]\n')

    def test_adds_users_in_order(self):
        self.assertEqual(self._run('bob', 'Alice'), 0)
        self.assertEqual(get_split_users(self.ws), ['bob', 'Alice'])
        self.mock_existing.assert_called_once_with(['bob', 'Alice'], self.ws)

    def test_appends_to_existing_users(self):
        set_split_users(self.ws, ['bob'])
        self.assertEqual(self._run('Alice'), 0)
        self.assertEqual(get_split_users(self.ws), ['bob', 'Alice'])

    def test_stores_the_server_spelling(self):
        self.assertEqual(self._run('ALICE'), 0)
        self.assertEqual(get_split_users(self.ws), ['Alice'])

    def test_already_present_is_not_an_error(self):
        set_split_users(self.ws, ['Alice'])
        self.assertEqual(self._run('alice', 'bob'), 0)
        self.assertEqual(get_split_users(self.ws), ['Alice', 'bob'])
        self.assertIn(
            'Already split users:\n  Alice\n[ok] Added bob\n', self.out)

    def test_repeated_names_are_added_once(self):
        self.assertEqual(self._run('bob', 'BOB', 'bob'), 0)
        self.assertEqual(get_split_users(self.ws), ['bob'])

    def test_unknown_user_adds_nothing(self):
        set_split_users(self.ws, ['bob'])
        with self.assertRaisesRegex(CommandError,
                                    '^No such Perforce user: nobody$'):
            self._run('Alice', 'nobody')
        self.assertEqual(get_split_users(self.ws), ['bob'])

    def test_several_unknown_users_in_one_error(self):
        with self.assertRaisesRegex(CommandError,
                                    '^No such Perforce users: nobody, typo$'):
            self._run('nobody', 'Alice', 'typo')

    def test_me_adds_the_placeholder_without_checking(self):
        self.assertEqual(self._run(me=True), 0)
        self.assertEqual(get_split_users(self.ws), [USER_PLACEHOLDER])
        self.mock_existing.assert_not_called()

    def test_quoted_placeholder_is_the_same_as_me(self):
        self.assertEqual(self._run(USER_PLACEHOLDER), 0)
        self.assertEqual(self._run(me=True), 0)
        self.assertEqual(get_split_users(self.ws), [USER_PLACEHOLDER])
        self.mock_existing.assert_not_called()

    def test_me_combined_with_names(self):
        self.assertEqual(self._run('bob', me=True), 0)
        self.assertEqual(get_split_users(self.ws), [USER_PLACEHOLDER, 'bob'])
        self.mock_existing.assert_called_once_with(['bob'], self.ws)

    def test_nothing_given_is_an_error(self):
        with self.assertRaisesRegex(CommandError, 'Give one or more'):
            self._run()
        self.assertEqual(get_split_users(self.ws), [])

    def test_nothing_written_when_all_already_present(self):
        set_split_users(self.ws, ['bob'])
        with mock.patch(
                'git_p4son.sync_split_users.set_split_users') as mock_set:
            self.assertEqual(self._run('bob'), 0)
        mock_set.assert_not_called()


class TestSyncSplitUsersDelete(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        self.mock_user = start_patch(self, 'git_p4son.sync_split_users.get_p4_user',
                                     return_value='Carol')
        set_split_users(self.ws, [USER_PLACEHOLDER, 'Alice', 'bob'])

    def _run(self, *names, me=False):
        args = cli_args(['sync-split-users', 'delete', *names]
                        + (['--me'] if me else []), workspace_dir=self.ws)
        with captured_output() as out:
            code = sync_split_users_command(args)
        self.out = out.getvalue()
        return code

    def test_removes_users_keeping_the_rest_in_order(self):
        self.assertEqual(self._run('Alice'), 0)
        self.assertEqual(get_split_users(self.ws), [USER_PLACEHOLDER, 'bob'])

    def test_match_is_case_insensitive(self):
        self.assertEqual(self._run('ALICE', 'Bob'), 0)
        self.assertEqual(get_split_users(self.ws), [USER_PLACEHOLDER])
        self.assertIn('[ok] Removed Alice, bob\n', self.out)

    def test_me_removes_the_placeholder(self):
        self.assertEqual(self._run(me=True), 0)
        self.assertEqual(get_split_users(self.ws), ['Alice', 'bob'])
        self.mock_user.assert_not_called()

    def test_quoted_placeholder_is_the_same_as_me(self):
        self.assertEqual(self._run(USER_PLACEHOLDER), 0)
        self.assertEqual(get_split_users(self.ws), ['Alice', 'bob'])

    def test_removing_the_last_user_leaves_an_empty_list(self):
        self.assertEqual(self._run('Alice', 'bob', me=True), 0)
        self.assertEqual(get_split_users(self.ws), [])

    def test_unknown_name_removes_nothing(self):
        with self.assertRaisesRegex(CommandError, '^Not a split user: dave$'):
            self._run('bob', 'dave')
        self.assertEqual(get_split_users(self.ws),
                         [USER_PLACEHOLDER, 'Alice', 'bob'])

    def test_several_unknown_names_in_one_error(self):
        with self.assertRaisesRegex(CommandError,
                                    '^Not split users: dave, erin$'):
            self._run('dave', 'erin')

    def test_hints_at_me_when_naming_yourself(self):
        """The list holds $(user), not the name it resolves to."""
        with self.assertRaisesRegex(CommandError, 'Not a split user: carol') as raised:
            self._run('carol')
        self.assertEqual(report(raised.exception),
                         'Not a split user: carol\n$(user) stands for Carol, remove it with --me')

    def test_no_hint_without_the_placeholder(self):
        set_split_users(self.ws, ['Alice'])
        with self.assertRaises(CommandError) as raised:
            self._run('carol')
        self.assertEqual(report(raised.exception), 'Not a split user: carol')
        self.mock_user.assert_not_called()

    def test_no_hint_when_p4_fails(self):
        self.mock_user.side_effect = RunError('p4 info failed')
        with self.assertRaises(CommandError) as raised:
            self._run('carol')
        self.assertEqual(report(raised.exception), 'Not a split user: carol')

    def test_nothing_given_is_an_error(self):
        with self.assertRaisesRegex(CommandError, 'Give one or more'):
            self._run()
        self.assertEqual(get_split_users(self.ws),
                         [USER_PLACEHOLDER, 'Alice', 'bob'])


if __name__ == '__main__':
    unittest.main()
