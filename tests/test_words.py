import unittest

from git_p4son.words import command, naming


class TestCommand(unittest.TestCase):
    def test_messages_name_git_p4son_outside_a_backend(self):
        self.assertEqual(command(), 'git p4son')

    def test_messages_name_the_backend_s_command_while_it_runs_one(self):
        with naming('jj'):
            self.assertEqual(command(), 'jj p4son')
            with naming('git'):
                self.assertEqual(command(), 'git p4son')
            self.assertEqual(command(), 'jj p4son')
        self.assertEqual(command(), 'git p4son')

    def test_the_name_goes_back_when_the_command_fails(self):
        with self.assertRaises(RuntimeError), naming('jj'):
            raise RuntimeError
        self.assertEqual(command(), 'git p4son')
