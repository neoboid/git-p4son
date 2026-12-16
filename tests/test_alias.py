"""Tests for git_p4son.alias module."""

import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

import pytest

from git_p4son.alias import (
    alias_clean_command,
    alias_delete_command,
    alias_list_command,
    alias_new_command,
    alias_show_command,
)
from git_p4son.changelist_store import (
    find_record,
    delete_changelist_alias,
    list_changelist_aliases,
    save_changelist_alias,
)
from git_p4son.common import CommandError, RunError
from tests.helpers import (
    captured_output,
    cli_args,
    FakeP4,
    JjTestCase,
    make_run_result,
    on_jj,
    P4RepoTestCase,
    WorkspaceTestCase,
)


ALIASES = [('feature-a', '100'), ('feature-b', '200'), ('feature-c', '300')]


class TestAliasShowCommand(unittest.TestCase):
    @mock.patch('git_p4son.alias.load_changelist_alias', return_value='100')
    def test_prints_only_the_changelist(self, mock_load):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = alias_show_command(
                cli_args(['alias', 'show', 'feature-a']))
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), '100\n')
        mock_load.assert_called_once_with('feature-a', '/ws')

    def test_missing_alias_fails(self):
        with tempfile.TemporaryDirectory() as ws, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            with self.assertRaisesRegex(CommandError, 'No changelist alias found'):
                alias_show_command(
                    cli_args(['alias', 'show', 'nope'], workspace_dir=ws))
        self.assertEqual(out.getvalue(), '')


@mock.patch('git_p4son.alias.delete_changelist_alias', return_value=True)
@mock.patch('git_p4son.alias.list_changelist_aliases', return_value=ALIASES)
class TestAliasDeleteCommand(unittest.TestCase):
    def test_deletes_named_alias(self, mock_list, mock_delete):
        rc = alias_delete_command(
            cli_args(['alias', 'delete', 'feature-b']))
        self.assertEqual(rc, 0)
        mock_delete.assert_called_once_with('feature-b', '/ws')
        mock_list.assert_not_called()

    def test_all_deletes_everything_without_prompting(
            self, _list, mock_delete):
        with mock.patch('builtins.input') as mock_input:
            rc = alias_delete_command(
                cli_args(['alias', 'delete', '--all']))
        self.assertEqual(rc, 0)
        mock_input.assert_not_called()
        self.assertEqual(
            [c.args[0] for c in mock_delete.call_args_list],
            ['feature-a', 'feature-b', 'feature-c'])

    def test_all_goes_on_past_a_failed_delete(self, _list, mock_delete):
        mock_delete.side_effect = [None, PermissionError('boom'), None]
        with captured_output() as out, \
                self.assertRaisesRegex(CommandError, '^Failed to delete 1 alias$'):
            alias_delete_command(cli_args(['alias', 'delete', '--all']))
        self.assertEqual(mock_delete.call_count, 3)
        self.assertIn('[err] boom\n', out.getvalue())

    def test_all_without_aliases(self, mock_list, mock_delete):
        mock_list.return_value = []
        rc = alias_delete_command(
            cli_args(['alias', 'delete', '--all']))
        self.assertEqual(rc, 0)
        mock_delete.assert_not_called()


class TestAliasNewAndList(WorkspaceTestCase):
    """alias new and alias list against a real alias store and a scripted Perforce server, where CLs 100 and 200 are
    pending and the current user's."""

    def setUp(self):
        super().setUp()
        self.p4 = FakeP4(self.ws)
        self.p4.install(self)
        self.p4.pending.update({'100': ['A'], '200': ['B']})

    def _new(self, changelist, alias, force=False):
        return alias_new_command(cli_args(
            ['alias', 'new', changelist, alias] + (['-f'] if force else []),
            workspace_dir=self.ws))

    def _list(self):
        with captured_output() as out:
            alias_list_command(
                cli_args(['alias', 'list'], workspace_dir=self.ws))
        heading, *lines, status = out.getvalue().lstrip('\n').splitlines()
        self.assertEqual(heading, '# Listing aliases')
        # The result first, then the aliases the Aliases item lists.
        return [status.removeprefix('[ok] '), *(line.strip() for line in lines if line != 'Aliases:')]

    def test_new_aliases_are_listed_in_name_order(self):
        self.assertEqual(self._new('200', 'feature-b'), 0)
        self.assertEqual(self._new('100', 'feature-a'), 0)
        self.assertEqual(self._list(), ['Found 2 aliases',
                                        'feature-a -> CL 100',
                                        'feature-b -> CL 200'])

    def test_no_aliases(self):
        self.assertEqual(self._list(), ['No aliases defined'])

    def test_empty_alias_files_are_left_out(self):
        self._new('100', 'feature-a')
        open(os.path.join(self.ws, '.git-p4son', 'aliases', 'empty.toml'),
             'w').close()
        os.makedirs(os.path.join(self.ws, '.git-p4son', 'changelists'))
        open(os.path.join(self.ws, '.git-p4son', 'changelists', 'old-empty'),
             'w').close()
        self.assertEqual(self._list(), ['Found 1 alias',
                                        'feature-a -> CL 100'])

    def test_new_refuses_another_users_changelist_even_with_force(self):
        self._new('100', 'feature-a')
        self.p4.pending['201'] = ['Swarm\'s copy of 200']
        self.p4.owners['201'] = 'swarm'
        with self.assertRaisesRegex(CommandError, "^CL 201 belongs to swarm, not me. If it is a Swarm review's copy, "
                                    'use your own CL instead, often the number just before it.$'):
            self._new('201', 'feature-a', force=True)
        self.assertEqual(
            self._list(), ['Found 1 alias', 'feature-a -> CL 100'])

    def test_new_checks_the_alias_is_free_before_asking_perforce(self):
        self._new('100', 'feature-a')
        calls = len(self.p4.calls)
        with self.assertRaisesRegex(CommandError, 'Alias "feature-a" already exists'):
            self._new('200', 'feature-a')
        self.assertEqual(len(self.p4.calls), calls)

    def test_new_takes_the_owner_in_another_case(self):
        self.p4.owners['200'] = 'ME'
        self.assertEqual(self._new('200', 'feature-a'), 0)

    def test_new_refuses_when_perforce_does_not_know_the_current_user(self):
        self.p4.owners['200'] = 'me'
        self.p4.user = '*unknown*'
        with self.assertRaisesRegex(CommandError, "^Perforce doesn't know the current user, so CL 200 can't be "
                                    'checked as yours.$'):
            self._new('200', 'feature-a')

    def test_new_refuses_a_changelist_of_another_client(self):
        self.p4.clients['200'] = 'otherws'
        with self.assertRaisesRegex(CommandError, "^CL 200 belongs to client otherws, not myclient, so update can't "
                                    'open files in it.$'):
            self._new('200', 'feature-a')
        self.assertEqual(self._list(), ['No aliases defined'])

    def test_new_takes_the_client_in_another_case(self):
        self.p4.clients['200'] = 'MyClient'
        self.assertEqual(self._new('200', 'feature-a'), 0)

    def test_new_refuses_a_changelist_that_does_not_exist(self):
        with self.assertRaisesRegex(CommandError, '^CL 300 does not exist.$'):
            self._new('300', 'feature-a')
        self.assertEqual(self._list(), ['No aliases defined'])

    def test_new_refuses_a_submitted_changelist(self):
        self.p4.submit(300, {}, user='me')
        with self.assertRaisesRegex(CommandError, '^CL 300 is submitted, not pending.$'):
            self._new('300', 'feature-a')
        self.assertEqual(self._list(), ['No aliases defined'])

    def test_new_refuses_a_non_numeric_changelist(self):
        with self.assertRaisesRegex(CommandError,
                                    'Invalid changelist number: abc'):
            self._new('abc', 'feature-a')
        self.assertEqual(self._list(), ['No aliases defined'])


class TestAliasClean(WorkspaceTestCase):
    """alias clean against a real alias store and a scripted Perforce server.

    CL 101 is pending, 102 was submitted and 103 doesn't exist, as after a delete or a submit that renumbered it."""

    def setUp(self):
        super().setUp()
        self.p4 = FakeP4(self.ws)
        self.p4.install(self)
        self.p4.pending['101'] = ['Pending']
        self.p4.submit(102, {})
        for name, changelist in (('pending', '101'), ('submitted', '102'),
                                 ('deleted', '103')):
            save_changelist_alias(name, changelist, self.ws, force=False)

    def _aliases(self):
        return list_changelist_aliases(self.ws)

    def _report(self, out):
        """What alias clean printed from its first alias on."""
        return out.partition('# Alias clean\n\n')[2]

    def test_deletes_the_aliases_whose_changelist_is_not_pending(self):
        out = self.run_command(alias_clean_command, ['alias', 'clean'])
        self.assertEqual(self._aliases(), [('pending', '101')])
        self.assertEqual(self._report(out), '# deleted -> CL 103\n[ok] Deleted, CL 103 is not pending\n'
                         '\n# pending -> CL 101\n[ok] Kept, CL 101 is pending\n'
                         '\n# submitted -> CL 102\n[ok] Deleted, CL 102 is not pending\n'
                         '\n# Alias clean done\n[ok] Deleted 2 aliases, kept 1\n')

    def test_dry_run_deletes_nothing(self):
        out = self.run_command(alias_clean_command, [
                               'alias', 'clean', '--dry-run'])
        self.assertEqual(len(self._aliases()), 3)
        self.assertEqual(self._report(out), '# deleted -> CL 103\n[ok] Would delete, CL 103 is not pending\n'
                         '\n# pending -> CL 101\n[ok] Would keep, CL 101 is pending\n'
                         '\n# submitted -> CL 102\n[ok] Would delete, CL 102 is not pending\n'
                         '\n# Alias clean done\n[ok] Would delete 2 aliases, would keep 1\n')

    def test_porcelain_prints_one_line_per_alias(self):
        self.assertEqual(self.p4son('alias', 'clean', '--porcelain'),
                         'deleted deleted 103\nkept pending 101\ndeleted submitted 102\n')

    def test_porcelain_dry_run(self):
        self.assertEqual(self.p4son('alias', 'clean', '--porcelain', '-n'),
                         'would-delete deleted 103\nwould-keep pending 101\nwould-delete submitted 102\n')
        self.assertEqual(len(self._aliases()), 3)

    def test_porcelain_failed_delete(self):
        with mock.patch('git_p4son.alias.delete_changelist_alias',
                        side_effect=[PermissionError('boom'), None]):
            out = self.p4son_fails('alias', 'clean', '--porcelain',
                                   message='^Failed to delete 1 alias$')
        # captured_output takes stderr too, where the error goes.
        self.assertEqual(
            out, '[err] boom\nfailed deleted 103\nkept pending 101\ndeleted submitted 102\n[err] Failed to delete 1 alias\n')

    def test_porcelain_unclear_answer_reaches_the_error(self):
        fake_run = self.p4.run

        def run(command, **kwargs):
            if command[-1] == '101':
                return make_run_result(stderr=['101 - something unexpected.'])
            return fake_run(command, **kwargs)
        with mock.patch('git_p4son.perforce.run', side_effect=run):
            out = self.p4son_fails('alias', 'clean', '--porcelain',
                                   message='CL 101 is pending\n101 - something unexpected.')
        self.assertEqual(
            out, 'deleted deleted 103\n[err] Cannot tell whether CL 101 is pending\n101 - something unexpected.\n')

    def test_goes_on_past_a_failed_delete(self):
        with mock.patch('git_p4son.alias.delete_changelist_alias',
                        side_effect=[PermissionError('boom'), None]) as mock_delete:
            out = self.p4son_fails('alias', 'clean',
                                   message='^Failed to delete 1 alias$')
        self.assertEqual([c.args[0] for c in mock_delete.call_args_list],
                         ['deleted', 'submitted'])
        self.assertIn(
            '# deleted -> CL 103\n[err] boom\n[warn] Not deleted, CL 103 is not pending\n', out)
        self.assertIn(
            '# submitted -> CL 102\n[ok] Deleted, CL 102 is not pending\n', out)
        self.assertTrue(out.endswith('\n# git p4son alias failed\nJob stack:\n  Alias clean\n'
                                     '    Done: Deleted 1 alias, kept 1\n    [err] Failed to delete 1 alias\n'), out)

    def test_a_failed_lookup_stops_at_its_alias(self):
        fake_run = self.p4.run

        def run(command, **kwargs):
            if command[-1] == '101':
                raise RunError('p4 describe failed', 1, [])
            return fake_run(command, **kwargs)
        with mock.patch('git_p4son.perforce.run', side_effect=run):
            with self.assertRaises(RunError):
                self.run_command(alias_clean_command, ['alias', 'clean'])
        self.assertEqual(self._aliases(), [
                         ('pending', '101'), ('submitted', '102')])

    def test_looks_up_a_changelist_shared_by_aliases_once(self):
        save_changelist_alias('submitted-too', '102', self.ws, force=False)
        out = self.run_command(alias_clean_command, ['alias', 'clean'])
        self.assertEqual([call[-1]
                         for call in self.p4.calls], ['103', '101', '102'])
        self.assertIn(
            '# submitted-too -> CL 102\n[ok] Deleted, CL 102 is not pending\n', out)
        self.assertEqual(self._aliases(), [('pending', '101')])

    def test_all_pending_deletes_nothing(self):
        delete_changelist_alias('submitted', self.ws)
        delete_changelist_alias('deleted', self.ws)
        out = self.run_command(alias_clean_command, ['alias', 'clean'])
        self.assertEqual(self._aliases(), [('pending', '101')])
        self.assertNotIn('Deleted,', out)
        self.assertIn(
            '# Alias clean done\n[ok] Deleted 0 aliases, kept 1\n', out)

    def test_no_aliases_asks_perforce_nothing(self):
        for name, _changelist in self._aliases():
            delete_changelist_alias(name, self.ws)
        out = self.run_command(alias_clean_command, ['alias', 'clean'])
        self.assertIn(
            '# Alias clean\n[ok] No changelist aliases to clean\n', out)
        self.assertEqual(self.p4.calls, [])


class TestAliasCleanMigrates(WorkspaceTestCase):
    """alias clean against a real alias store with aliases in the old one, CL 100 pending and CL 200 gone."""

    def setUp(self):
        super().setUp()
        self.p4 = FakeP4(self.ws)
        self.p4.install(self)
        self.p4.pending['100'] = ['Pending']
        self.old_dir = os.path.join(self.ws, '.git-p4son', 'changelists')
        os.makedirs(self.old_dir)
        for name, changelist in (('feature-a', '100'), ('feature-b', '200')):
            with open(os.path.join(self.old_dir, name), 'w') as f:
                f.write(changelist + '\n')

    def _new_store(self):
        return sorted(os.listdir(
            os.path.join(self.ws, '.git-p4son', 'aliases')))

    def test_clean_moves_the_old_aliases_then_deletes_from_the_new_store(self):
        out = self.run_command(alias_clean_command, ['alias', 'clean'])
        self.assertIn(
            '# Moving old aliases\n[ok] Moved 2 aliases to .git-p4son/aliases/\n', out)
        self.assertLess(out.index('Moved 2 aliases'),
                        out.index('# feature-a -> CL 100'))
        self.assertFalse(os.path.exists(self.old_dir))
        self.assertEqual(self._new_store(), ['feature-a.toml'])

    def test_dry_run_moves_nothing(self):
        out = self.run_command(alias_clean_command, [
                               'alias', 'clean', '--dry-run'])
        self.assertNotIn('Moved', out)
        self.assertEqual(sorted(os.listdir(self.old_dir)),
                         ['feature-a', 'feature-b'])


class TestAliasCleanNormalizesNames(WorkspaceTestCase):
    """alias clean with aliases an older version saved under names that aren't lowercase or are reserved lowercased.

    CL 101 is pending and CL 102 is gone. The store holds Feat.toml (CL 101), HEAD.toml (CL 101), Branch.toml (CL 102)
    and Last-Synced.toml, which holds no changelist; the old store holds HEAD (CL 101). .DS_Store, feat~ and
    .hidden.toml were never alias names."""

    def setUp(self):
        super().setUp()
        self.p4 = FakeP4(self.ws)
        self.p4.install(self)
        self.p4.pending['101'] = ['Pending']
        self.p4.submit(102, {})
        self.store = os.path.join(self.ws, '.git-p4son', 'aliases')
        self.old_store = os.path.join(self.ws, '.git-p4son', 'changelists')
        for directory, name, content in (
                (self.store, 'Feat.toml', 'changelist = 101\n'), (self.store,
                                                                  'HEAD.toml', 'changelist = 101\n'),
                (self.store, 'Branch.toml', 'changelist = 102\n'), (self.store,
                                                                    'Last-Synced.toml', 'not toml'),
                (self.store, '.hidden.toml',
                 'changelist = 104\n'), (self.old_store, 'HEAD', '101\n'),
                (self.old_store, '.DS_Store', '104\n'), (self.old_store, 'feat~', '104\n')):
            os.makedirs(directory, exist_ok=True)
            with open(os.path.join(directory, name), 'w') as f:
                f.write(content)

    def test_renames_to_free_lowercase_names_then_cleans_as_usual(self):
        out = self.run_command(alias_clean_command, ['alias', 'clean'])
        self.assertEqual(sorted(os.listdir(self.store)), [
                         '.hidden.toml', 'feat.toml', 'head-1.toml', 'head-2.toml'])
        self.assertEqual(sorted(os.listdir(self.old_store)),
                         ['.DS_Store', 'feat~'])
        self.assertIn('# Lowercasing alias names\nRenamed:\n  Branch -> branch-1\n  Feat -> feat\n  HEAD -> head-1\n'
                      '  Last-Synced -> last-synced-1\n[ok] Renamed 4 aliases to lowercase\n', out)
        self.assertIn(
            '# Moving old aliases\nMoved:\n  HEAD -> head-2\n[ok] Moved 1 alias to .git-p4son/aliases/\n', out)
        self.assertIn(
            '# last-synced-1\n[ok] Deleted, it holds no changelist\n', out)
        self.assertIn(
            '# branch-1 -> CL 102\n[ok] Deleted, CL 102 is not pending\n', out)
        self.assertIn(
            '# head-2 -> CL 101\n[ok] Kept, CL 101 is pending\n', out)
        self.assertNotIn('104', out)
        self.assertTrue(out.endswith(
            '# Alias clean done\n[ok] Deleted 2 aliases, kept 3\n'), out)

    def test_dry_run_renames_nothing(self):
        out = self.run_command(alias_clean_command, [
                               'alias', 'clean', '--dry-run'])
        self.assertEqual(sorted(os.listdir(self.store)), [
                         '.hidden.toml', 'Branch.toml', 'Feat.toml', 'HEAD.toml', 'Last-Synced.toml'])
        self.assertNotIn('Lowercasing', out)
        self.assertIn(
            '# Last-Synced\n[ok] Would delete, it holds no changelist\n', out)

    def test_porcelain_lists_the_aliases_under_their_new_names(self):
        self.assertEqual(self.p4son('alias', 'clean', '--porcelain'),
                         'deleted last-synced-1 -\ndeleted branch-1 102\nkept feat 101\nkept head-1 101\n'
                         'kept head-2 101\n')

    def test_a_failed_rename_stops_with_an_error(self):
        with mock.patch('git_p4son.changelist_store.os.replace', side_effect=PermissionError('locked')):
            self.p4son_fails('alias', 'clean',
                             message='^Could not rename alias Branch to branch-1: locked$')
        self.assertIn('Branch.toml', os.listdir(self.store))

    def test_a_failed_rename_names_the_renames_before_it(self):
        replace = os.replace

        def fail_on_head(source, target):
            if source.endswith('HEAD.toml'):
                raise PermissionError('locked')
            replace(source, target)
        with mock.patch('git_p4son.changelist_store.os.replace', side_effect=fail_on_head):
            self.p4son_fails('alias', 'clean', message=r'^Could not rename alias HEAD to head-1: locked\. '
                             'Renamed before it: Branch -> branch-1, Feat -> feat$')
        self.assertIn('HEAD.toml', os.listdir(self.store))


class TestAliasRename(P4RepoTestCase):
    """alias rename of the alias feature, which new made for CL 101 on branch feature."""

    def build_workspace(self):
        super().build_workspace()
        self.commit_feature()
        self.p4son('new', '-m', 'Feature', '-b', 'main')

    def rename_branch(self, name):
        """Rename branch feature to name, as the user would before renaming its alias."""
        if isinstance(self, JjTestCase):
            self.jj('bookmark', 'rename', 'feature', name)
        else:
            self.git('branch', '-m', name)

    def test_one_name_renames_the_current_alias(self):
        found = find_record('101', self.ws)
        assert found is not None
        out = self.p4son('alias', 'rename', 'feature-v2')
        self.assertIn('feature -> feature-v2 (CL 101)', out)
        self.assertEqual(list_changelist_aliases(
            self.ws), [('feature-v2', '101')])
        self.assertEqual(find_record('101', self.ws), ('feature-v2', found[1]))

    def test_one_name_after_a_git_branch_rename_asks_for_the_old_alias(self):
        self.rename_branch('feature-v2')
        self.p4son_fails('alias', 'rename', 'feature-v2',
                         message=r'the current one would be "feature-v2", which doesn\'t exist.*'
                                 r'git p4son alias rename OLD feature-v2')
        self.assertEqual(list_changelist_aliases(
            self.ws), [('feature', '101')])

    def test_one_name_after_a_jj_bookmark_rename_finds_the_alias_by_its_change(self):
        if not isinstance(self, JjTestCase):
            self.skipTest('git records no change for the alias')
        self.rename_branch('feature-v2')
        self.p4son('alias', 'rename', 'feature-v2')
        self.assertEqual(list_changelist_aliases(
            self.ws), [('feature-v2', '101')])

    @pytest.mark.smoke
    def test_two_names_rename_old_to_new(self):
        self.p4son('alias', 'rename', 'feature', 'other')
        self.assertEqual(list_changelist_aliases(self.ws), [('other', '101')])

    def test_the_branch_keyword_as_the_new_name_is_the_renamed_branch(self):
        self.rename_branch('feature-v2')
        out = self.p4son('alias', 'rename', 'feature', 'branch')
        self.assertIn('feature -> feature-v2 (CL 101)', out)
        self.assertEqual(list_changelist_aliases(
            self.ws), [('feature-v2', '101')])
        self.assertEqual(self.p4son('alias', 'show'), '101\n')

    def test_the_branch_keyword_as_the_old_name_is_the_current_alias(self):
        self.p4son('alias', 'rename', 'branch', 'other')
        self.assertEqual(list_changelist_aliases(self.ws), [('other', '101')])

    def test_an_existing_new_name_needs_force(self):
        save_changelist_alias('other', '200', self.ws, force=False)
        self.p4son_fails('alias', 'rename', 'feature', 'other',
                         message='Alias "other" already exists')
        self.p4son('alias', 'rename', '-f', 'feature', 'other')
        self.assertEqual(list_changelist_aliases(self.ws), [('other', '101')])


TestAliasRenameOnJj = on_jj(TestAliasRename, skip={
    'test_one_name_after_a_git_branch_rename_asks_for_the_old_alias': 'the alias records the jj change'})


if __name__ == '__main__':
    unittest.main()
