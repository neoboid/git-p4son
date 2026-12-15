"""Tests for questions a job asks: git_p4son.questions and jobs.ask."""

import json
import unittest
from unittest import mock

from git_p4son.common import CommandError
from git_p4son.events import Event
from git_p4son.jobs import answer_given, ask, given_answers, job, ok, run_job, taking_defaults
from git_p4son.log import log
from git_p4son.questions import Question, yes_no
from tests.helpers import add_sink, captured_output

_DEPOT = Question('depot-root', 'Select the depot path:', ('entire workspace', 'current directory', 'quit'),
                  'entire workspace', ('//ws/...', '//ws/sub/...', ''))
_BRANCH = Question('sync-branch', 'Select the branch:',
                   ('p4', 'Trunk'), numbered=True)


class TestMatch(unittest.TestCase):
    def test_an_option_by_name_or_first_letter_in_any_case(self):
        self.assertEqual(_DEPOT.match('current directory'),
                         'current directory')
        self.assertEqual(_DEPOT.match('C'), 'current directory')

    def test_empty_picks_the_default(self):
        self.assertEqual(_DEPOT.match(' '), 'entire workspace')
        self.assertIsNone(_BRANCH.match(''))

    def test_a_numbered_option_by_number_or_name_but_not_letter(self):
        self.assertEqual(_BRANCH.match('2'), 'Trunk')
        self.assertEqual(_BRANCH.match('trunk'), 'Trunk')
        self.assertIsNone(_BRANCH.match('t'))

    def test_anything_else_is_no_option(self):
        self.assertIsNone(_DEPOT.match('x'))
        self.assertIsNone(_DEPOT.match('3'))


@job('Asking')
def asking(question):
    return ok('Asked', ask(question))


class TestAsk(unittest.TestCase):
    def setUp(self):
        self.events: list[Event] = []
        add_sink(self, self)

    def handle(self, event):
        self.events.append(event)

    def recorded(self, kind):
        return [event.data for event in self.events if event.kind == kind]

    def test_the_terminal_answers_by_typing(self):
        with mock.patch('builtins.input', return_value='n') as mock_input, captured_output() as out:
            self.assertEqual(
                asking(yes_no('keep', 'Keep it?', True, ('It is kept.',))), 'no')
        mock_input.assert_called_once_with('Keep it? [Y]es / [n]o: ')
        self.assertEqual(out.getvalue().lstrip(
            '\n'), '# Asking\n\nIt is kept.\n[ok] Asked\n')
        self.assertEqual(self.recorded('answer'), [
            {'key': 'keep', 'text': 'Keep it?', 'answer': 'no', 'source': 'frontend'}])

    def test_an_answer_given_up_front_is_not_asked_and_says_so(self):
        with mock.patch('builtins.input') as mock_input, captured_output() as out, \
                given_answers({'keep': 'n'}):
            self.assertEqual(asking(yes_no('keep', 'Keep it?', True)), 'no')
            self.assertTrue(answer_given('keep'))
        mock_input.assert_not_called()
        self.assertEqual(out.getvalue().lstrip(
            '\n'), '# Asking\nKeep it? no (given)\n[ok] Asked\n')
        self.assertFalse(answer_given('keep'))

    def test_taking_defaults_answers_with_the_default_and_says_so(self):
        with mock.patch('builtins.input') as mock_input, captured_output() as out, taking_defaults():
            self.assertEqual(asking(yes_no('keep', 'Keep it?', True)), 'yes')
        mock_input.assert_not_called()
        self.assertEqual(out.getvalue().lstrip(
            '\n'), '# Asking\nKeep it? yes (default)\n[ok] Asked\n')
        self.assertEqual(self.recorded('answer'), [
            {'key': 'keep', 'text': 'Keep it?', 'answer': 'yes', 'source': 'default'}])

    def test_taking_defaults_still_takes_an_answer_given(self):
        with captured_output(), taking_defaults(), given_answers({'keep': 'n'}):
            self.assertEqual(asking(yes_no('keep', 'Keep it?', True)), 'no')

    def test_taking_defaults_answers_none_without_a_default(self):
        with mock.patch('builtins.input') as mock_input, captured_output() as out, taking_defaults():
            self.assertIsNone(asking(_BRANCH))
        mock_input.assert_not_called()
        self.assertNotIn('(default)', out.getvalue())
        self.assertEqual(self.recorded('answer')[0]['source'], 'none')

    def test_a_given_answer_that_is_no_option_is_refused(self):
        with given_answers({'depot-root': 'everything'}), captured_output(), \
                self.assertRaisesRegex(CommandError, 'depot-root=everything is not an answer to "Select the '
                                       'depot path:". Answer one of: entire workspace, current directory, quit'):
            asking(_DEPOT)

    def test_the_end_of_input_answers_none(self):
        with mock.patch('builtins.input', side_effect=EOFError), captured_output():
            self.assertIsNone(asking(_DEPOT))
        self.assertEqual(self.recorded('answer')[0]['source'], 'none')

    def test_json_output_asks_nothing_and_streams_the_question_for_an_agent(self):
        self.addCleanup(log.set_output, 'text')
        log.set_output('json')
        with mock.patch('builtins.input') as mock_input, captured_output() as out:
            self.assertIsNone(asking(_DEPOT))
        mock_input.assert_not_called()
        records = [json.loads(line) for line in out.getvalue().splitlines()]
        question = next(
            record for record in records if record['kind'] == 'question')
        self.assertEqual((question['key'], question['options'], question['default']),
                         ('depot-root', ['entire workspace', 'current directory', 'quit'], 'entire workspace'))


class TestTree(unittest.TestCase):
    def test_a_tree_puts_the_question_under_its_step(self):
        self.addCleanup(log.set_output, 'text')
        log.set_output('tree')

        def command():
            asking(yes_no('keep', 'Keep it?', True, ('It is kept.',)))
            return ok('Done')

        def root():
            run_job('Demo', command)
            return ok('')
        with mock.patch('builtins.input', return_value='n') as mock_input, captured_output() as out:
            run_job('git p4son demo', root, root=True)
        mock_input.assert_called_once_with('  Keep it? [Y]es / [n]o: ')
        self.assertIn(
            '\n  ### Asking\n\n  It is kept.\n  [ok] Asked\n', out.getvalue())


if __name__ == '__main__':
    unittest.main()
