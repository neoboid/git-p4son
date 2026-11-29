"""Tests for git_p4son.jobs: how a failure travels up the tree of jobs."""

import unittest
from unittest import mock

from git_p4son.common import CommandError
from git_p4son.events import Event, JobShapeError
from git_p4son.jobs import attach, failure_report, job, ok, report, run_job, show, warn
from git_p4son.report import Fact, Files, Items
from git_p4son.log import log
from tests.helpers import captured_output, start_patch


@job('Inner')
def inner(error: Exception):
    raise error


@job('Middle')
def middle(error: Exception):
    inner(error)
    return ok('never')


def without_ids(stack):
    return [{key: value for key, value in entry.items() if key != 'job'} for entry in stack]


class TestFailures(unittest.TestCase):
    def setUp(self):
        self.events: list[Event] = []
        sinks = log.tree.sinks
        log.tree.sinks = [*sinks, self]
        self.addCleanup(setattr, log.tree, 'sinks', sinks)
        strict = mock.patch.object(log.tree, 'strict', False)
        strict.start()
        self.addCleanup(strict.stop)

    def handle(self, event):
        self.events.append(event)

    def run_outer(self, body):
        with captured_output() as out, self.assertRaises(CommandError) as raised:
            run_job('Outer', body)
        return raised.exception, out.getvalue()

    def job_ends(self):
        titles = {event.job: event.data['title']
                  for event in self.events if event.kind == 'job_start'}
        return {titles[event.job]: event.data for event in self.events if event.kind == 'job_end'}

    def test_only_the_job_it_was_raised_in_reports_it(self):
        self.run_outer(lambda: middle(CommandError('p4 said no')))
        ends = self.job_ends()
        self.assertEqual(
            (ends['Inner']['message'], ends['Inner']['origin']), ('p4 said no', True))
        for title in ('Middle', 'Outer'):
            with self.subTest(title=title):
                self.assertEqual((ends[title]['status'], ends[title]['message'], ends[title]['origin']),
                                 ('error', '', False))

    def test_a_note_added_on_the_way_up_goes_with_it(self):
        def outer():
            try:
                middle(CommandError('p4 said no'))
            except CommandError as error:
                error.add_note('Resume with: git p4son update 1')
                raise
            return ok('never')
        error, _ = self.run_outer(outer)
        report = failure_report(error)
        self.assertEqual({**report, 'stack': without_ids(report['stack'])}, {
            'stack': [{'title': title, 'items': []} for title in ('Outer', 'Middle', 'Inner')], 'items': [],
            'error': ['p4 said no'], 'advice': ['Resume with: git p4son update 1']})

    def test_items_go_under_the_job_that_attached_them(self):
        @job('Syncing')
        def syncing():
            raise attach(CommandError('p4 said no'), Files(
                'Not on client', [('big.psd', 'add')]))

        def outer():
            try:
                syncing()
            except CommandError as error:
                raise attach(error, Fact('Synced', '1 of 3'))
            return ok('never')
        error, _ = self.run_outer(outer)
        self.assertEqual(without_ids(failure_report(error)['stack']), [
            {'title': 'Outer', 'items': [
                {'shape': 'fact', 'label': 'Synced', 'value': '1 of 3'}]},
            {'title': 'Syncing', 'items': [
                {'shape': 'files', 'label': 'Not on client', 'files': [{'path': 'big.psd', 'change': 'add'}]}]}])

    def test_a_new_error_raised_from_a_jobs_failure_is_a_violation(self):
        def outer():
            try:
                middle(CommandError('p4 said no'))
            except CommandError as error:
                raise CommandError(f'Step failed: {error}') from error
            return ok('never')
        self.run_outer(outer)
        violations = [event.data['text']
                      for event in self.events if event.kind == 'violation']
        self.assertEqual(violations, ['Job "Outer" raised a new error for a failure a job it started reported; '
                                      'add a note to it instead'])

    def test_strict_mode_refuses_it(self):
        log.tree.strict = True

        def outer():
            try:
                inner(CommandError('p4 said no'))
            except CommandError as error:
                raise CommandError(f'Step failed: {error}') from error
            return ok('never')
        with captured_output(), self.assertRaisesRegex(JobShapeError, 'add a note to it instead'):
            run_job('Outer', outer)

    def test_an_error_outside_any_job_has_no_place(self):
        self.assertEqual(failure_report(CommandError('no')), {
                         'stack': [], 'items': [], 'error': ['no'], 'advice': []})


class TestReported(unittest.TestCase):
    def test_the_failing_step_ends_with_it_and_the_report_follows_with_the_job_stack(self):
        from git_p4son.cli import main
        start_patch(self, 'git_p4son.cli.get_workspace_dir', return_value=None)
        self.addCleanup(log.set_output, 'text')
        for mode in ('text', 'tree'):
            with self.subTest(mode=mode), captured_output() as out, \
                    mock.patch('sys.argv', ['git-p4son', '--output', mode, 'update', '1']):
                self.assertEqual(main(), 1)
                self.assertRegex(out.getvalue(), r'# Finding workspace directory\n *\[failed\] No \.git directory '
                                 r'found.*\n\n# git p4son update failed\nJob stack:\n  Finding workspace directory\n'
                                 r'    \[err\] No \.git directory found[^\n]*\n$')

    def test_a_run_ends_with_what_its_command_did_and_every_warning(self):
        @job('Checking')
        def check():
            return warn('Careful')

        @job('Demo')
        def command():
            check()
            return ok('Did it')
        with captured_output() as out:
            run_job('git p4son demo', lambda: (
                command(), ok(''))[1], root=True)
        self.assertEqual(out.getvalue().lstrip('\n'), '# Demo\n\n# Checking\n[warn] Careful\n'
                         '\n# git p4son demo done\n[ok] Did it\n[warn] Checking: Careful\n')

    def test_the_reports_give_the_items_under_their_jobs_titles(self):
        @job('Splitting')
        def split():
            show(Fact('Asked', 'p4 changes'))
            return ok('Split in 2', report=[Items('Changelists', ['12001 Fix', '12010 Add'])])

        @job('Syncing CL 12010')
        def sync():
            raise attach(CommandError('p4 sync stopped'), Files(
                'Not on client', [('big.psd', 'add')]))

        @job('Sync')
        def command(fails):
            split()
            if fails:
                sync()
            return ok('Synced')
        with captured_output() as out:
            run_job('git p4son sync', lambda: (
                command(False), ok(''))[1], root=True)
        self.assertTrue(out.getvalue().endswith(
            '# Splitting\nAsked: p4 changes\nChangelists:\n  12001 Fix\n  12010 Add\n[ok] Split in 2\n'
            '\n# git p4son sync done\nSplitting\n  Changelists:\n    12001 Fix\n    12010 Add\n[ok] Synced\n'),
            out.getvalue())
        with captured_output() as out, self.assertRaises(CommandError):
            run_job('git p4son sync', lambda: (
                command(True), ok(''))[1], root=True)
        self.assertTrue(out.getvalue().endswith(
            '# Syncing CL 12010\nNot on client:\n  + big.psd\n[failed] p4 sync stopped\n'
            '\n# git p4son sync failed\nDone before it failed:\n  Splitting\n    Changelists:\n      12001 Fix\n'
            '      12010 Add\nJob stack:\n  Sync\n  Syncing CL 12010\n    Not on client:\n      + big.psd\n'
            '    [err] p4 sync stopped\n'), out.getvalue())

    def test_a_shown_item_comes_at_once_and_in_the_report_if_asked(self):
        @job('Syncing CL 12001')
        def sync(fails):
            show(Fact('Revision', '@12001'))
            log.info('p4 sync running')
            report(Items('Synced', ['a.txt']))
            if fails:
                raise CommandError('p4 sync stopped')
            return ok('Synced 1 file')
        with captured_output() as out:
            run_job('git p4son sync', lambda: (
                sync(False), ok(''))[1], root=True)
        self.assertTrue(out.getvalue().endswith(
            '# Syncing CL 12001\nRevision: @12001\np4 sync running\nSynced:\n  a.txt\n[ok] Synced 1 file\n'
            '\n# git p4son sync done\nSyncing CL 12001\n  Synced:\n    a.txt\n'), out.getvalue())
        with captured_output() as out, self.assertRaises(CommandError):
            run_job('git p4son sync', lambda: (
                sync(True), ok(''))[1], root=True)
        self.assertTrue(out.getvalue().endswith(
            '\n# git p4son sync failed\nJob stack:\n  Syncing CL 12001\n    Synced:\n      a.txt\n'
            '    [err] p4 sync stopped\n'), out.getvalue())


if __name__ == '__main__':
    unittest.main()
