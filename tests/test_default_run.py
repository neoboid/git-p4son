"""Tests for which tests the default run keeps, without --full."""

import unittest

from tests.helpers import GitRepoTestCase, P4RepoTestCase, in_default_run, names_tests, on_jj, requires


class CommandTest(P4RepoTestCase):
    pass


class TestInDefaultRun(unittest.TestCase):

    def test_a_test_without_a_class_is_kept(self):
        self.assertTrue(in_default_run(None, smoke=False))

    def test_a_git_test_that_runs_no_command_is_kept(self):
        self.assertTrue(in_default_run(GitRepoTestCase, smoke=False))

    def test_a_command_test_is_left_out(self):
        self.assertFalse(in_default_run(CommandTest, smoke=False))

    def test_a_smoke_command_test_is_kept(self):
        self.assertTrue(in_default_run(CommandTest, smoke=True))

    def test_a_jj_twin_is_left_out_even_as_a_smoke_test(self):
        self.assertFalse(in_default_run(on_jj(CommandTest), smoke=True))

    def test_a_test_that_needs_a_shell_is_left_out(self):
        @requires('bash')
        class ShellTest(unittest.TestCase):
            pass
        self.assertFalse(in_default_run(ShellTest, smoke=False))

    def test_a_subclass_needs_the_tools_of_its_base(self):
        @requires('zsh')
        class ShellTest(unittest.TestCase):
            pass

        class Subclass(ShellTest):
            pass
        self.assertFalse(in_default_run(Subclass, smoke=False))


class TestNamesTests(unittest.TestCase):

    def test_the_tests_directory_or_no_argument_names_none(self):
        self.assertFalse(names_tests([]))
        self.assertFalse(names_tests(['tests']))
        self.assertFalse(names_tests(['tests/']))

    def test_a_test_file_is_named(self):
        self.assertTrue(names_tests([__file__]))

    def test_a_node_id_is_named(self):
        self.assertTrue(names_tests(
            ['tests/test_new.py::TestNew::test_shelve']))
        self.assertTrue(names_tests(['tests', 'tests/test_new.py::TestNew']))
