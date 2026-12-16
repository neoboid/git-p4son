"""Tests for git_p4son.per_commit module."""

import unittest

from git_p4son.git_backend import GitBackend
from git_p4son.common import CommandError, RunError
from git_p4son.jobs import Workspace, in_workspace, job, ok
from git_p4son.per_commit import PerCommitJob
from tests.helpers import captured_output, GitRepoTestCase, job_stack, report, start_patch


class TestPerCommitJob(GitRepoTestCase):
    """PerCommitJob of a step named first, then steps named rest, over the two commits on branch feature."""

    def build_workspace(self):
        super().build_workspace()
        self.commit('Base')
        self.git('switch', '-q', '-c', 'feature')
        self.commit('First commit')
        self.commit('Second commit')
        self.feature_head = self.git('rev-parse', 'HEAD')

    def setUp(self):
        super().setUp()
        self.ran = []
        self.errors = {}
        self.sleep = start_patch(self, 'git_p4son.per_commit.time.sleep')

    def make_step(self, number, base, message):
        """The step job: record (name, commit subject, base, message), then raise the error set for the name."""
        name = 'first' if number == 1 else 'rest'

        @job('Running {name}')
        def step(name):
            self.ran.append(
                (name, self.git('log', '-1', '--format=%s'), base, message))
            if name in self.errors:
                raise self.errors[name]
            return ok(name)
        return lambda: step(name)

    def run_steps(self, base_branch='main', rest=('update', 'rest'), message_file=None, resumable=None,
                  **kwargs):
        """Run first, then rest, with kwargs; returns everything it printed."""
        kwargs.setdefault('sleep', None)
        kwargs.setdefault('dry_run', False)
        rest = list(rest)
        with captured_output() as out, in_workspace(Workspace(self.ws, GitBackend(self.ws))):
            try:
                kwargs.setdefault('resume_first', rest)
                PerCommitJob('Running per commit', self.make_step, base_branch, first=['update', 'first'],
                             rest=rest, message_file=message_file, resumable=resumable, **kwargs)()
            finally:
                self.out = out.getvalue()
        return self.out

    def step_fails(self, **kwargs):
        """Run the steps, expecting a CommandError; returns it."""
        with self.assertRaises(CommandError) as raised:
            self.run_steps(**kwargs)
        return raised.exception

    def test_runs_first_then_rest_with_each_commit_checked_out(self):
        self.run_steps()
        main = self.git('rev-parse', 'main')
        self.assertEqual(self.ran, [('first', 'First commit', main, None),
                                    ('rest', 'Second commit', main, None)])
        self.assert_at('feature', self.feature_head)

    def test_the_result_names_one_command_when_every_step_runs_it(self):
        out = self.run_steps(rest=('update', 'first'))
        self.assertTrue(out.endswith(
            '[ok] Ran 2 steps, git p4son update first\n'), out)

    def test_each_step_and_the_run_end_with_an_ok_line(self):
        out = self.run_steps(sleep=5)
        first, second = (self.git('log', '-1', '--format=%h %s', commit)
                         for commit in ('HEAD~1', 'HEAD'))
        self.assertIn(
            f'# Step 1 of 2: {first} done\n[ok] {first}\n\n# Sleeping for 5 seconds', out)
        self.assertIn(
            f'# Step 2 of 2: {second} done\n[ok] {second}\n\n# Returning to feature\n', out)
        self.assertTrue(out.endswith(
            '[ok] Ran 2 steps, git p4son update first, then git p4son update rest\n'), out)

    def test_where_to_return_is_found_before_the_first_step(self):
        self.assertRegex(self.run_steps(), r'\[ok\] 2 commits since main\n\n# Finding where to return\n'
                         r'>  git symbolic-ref -q HEAD\n(>  .*\n)*\[ok\] feature\n\n# Step 1 of 2: ')

    def test_a_failing_step_is_not_closed(self):
        self.errors['rest'] = CommandError('no')
        self.step_fails()
        self.assertRegex(self.out, r'# Step 1 of 2: .* done\n')
        self.assertNotRegex(self.out, r'# Step 2 of 2: .* done\n')
        self.assertIn('# Returning to feature', self.out)
        self.assertNotIn('Ran 2 steps', self.out)

    def test_message_goes_to_the_first_step_only(self):
        self.run_steps(message='One\nTwo')
        self.assertEqual(
            [message for *_, message in self.ran], ['One\nTwo', None])

    def test_relative_base_means_the_same_commit_for_every_step(self):
        self.run_steps(base_branch='HEAD~2')
        main = self.git('rev-parse', 'main')
        self.assertEqual([base for _, _, base, _ in self.ran], [main, main])

    def test_steps_get_no_base_unless_given_one(self):
        main = self.git('rev-parse', 'main')
        for base_to, bases in (('the first step', [main, None]), ('no step', [None, None])):
            with self.subTest(base_to=base_to):
                self.ran.clear()
                self.run_steps(base_to=base_to)
                self.assertEqual([base for _, _, base, _ in self.ran], bases)

    def test_sleeps_between_steps_but_not_after_the_last(self):
        self.run_steps(sleep=5)
        self.sleep.assert_called_once_with(5)

    def test_no_sleep_without_a_delay(self):
        self.run_steps()
        self.sleep.assert_not_called()

    def test_failing_first_step_resumes_from_the_base_with_the_message(self):
        self.errors['first'] = CommandError('p4 said no', returncode=3)
        error = self.step_fails(message='M')
        first = f"{self.git('rev-parse', '--short=7', 'HEAD~1')} First commit"
        main = self.git('rev-parse', 'main')
        self.assertEqual(report(error), 'p4 said no\nAfter fixing the problem, resume with: '
                         f'git p4son update rest --per-commit --message=M -b {main}')
        self.assertEqual(job_stack(error), [
                         'Running per commit', f'Step 1 of 2: {first}', 'Running first'])
        self.assertEqual(error.returncode, 3)
        self.assertEqual([name for name, *_ in self.ran], ['first'])
        self.assert_at('feature', self.feature_head)

    def test_failing_first_step_resumes_with_the_message_file(self):
        self.errors['first'] = CommandError('no')
        error = self.step_fails(message='M', message_file='/tmp/msg.txt')
        main = self.git('rev-parse', 'main')
        self.assertTrue(report(error).endswith(
            f'git p4son update rest --per-commit -F /tmp/msg.txt -b {main}'), error)

    def test_failing_later_step_resumes_after_the_last_commit_that_worked(self):
        self.errors['rest'] = CommandError('no')
        error = self.step_fails(message='M')
        first = self.git('rev-parse', 'HEAD~1')
        self.assertTrue(report(error).endswith(
            f'resume with: git p4son update rest --per-commit -b {first}'), error)
        self.assert_at('feature', self.feature_head)

    def test_a_failing_first_step_resumes_with_resume_first_when_given(self):
        self.errors['first'] = CommandError('no')
        main = self.git('rev-parse', 'main')
        self.assertTrue(report(self.step_fails(resume_first=['update', 'rest', '--shelve'])).endswith(
            f'resume with: git p4son update rest --shelve --per-commit -b {main}'))
        self.errors.clear()
        self.ran.clear()
        self.errors['rest'] = CommandError('no')
        first = self.git('rev-parse', 'HEAD~1')
        self.assertTrue(report(self.step_fails(resume_first=['update', 'rest', '--shelve'])).endswith(
            f'resume with: git p4son update rest --per-commit -b {first}'))

    def test_resumable_adds_a_note_or_stops_the_hint(self):
        self.errors['rest'] = CommandError('no')
        self.assertIn('\nCL 9 exists. After fixing the problem, resume with:',
                      report(self.step_fails(resumable=lambda: 'CL 9 exists.')))
        self.errors['rest'] = CommandError('no')
        self.assertEqual(report(self.step_fails(resumable=lambda: None)), 'no')

    def test_dry_run_prints_the_plan_without_checking_out(self):
        out = self.run_steps(dry_run=True, message='Line one\nLine two')
        first, second = (self.git('log', '-1', '--format=%h %s', commit)
                         for commit in ('HEAD~1', 'HEAD'))
        self.assertEqual(self.ran, [])
        self.assertIn(
            '# Changelist description\nLine one\nLine two\n[ok] For step 1, git p4son update first\n', out)
        self.assertIn(f'# Planning 2 steps\nStep 1 of 2: {first}\nStep 2 of 2: {second}\n'
                      '[ok] Would run 2 steps, git p4son update first, then git p4son update rest\n', out)
        self.assert_at('feature', self.feature_head)

    def test_no_commits(self):
        with self.assertRaisesRegex(CommandError, 'No commits found since feature'):
            self.run_steps(base_branch='feature')

    def test_failing_return_keeps_the_step_error(self):
        start_patch(self, 'git_p4son.git_backend.switch_branch',
                    side_effect=RunError('git switch failed'))
        self.errors['first'] = CommandError('p4 said no')
        self.assertRegex(str(self.step_fails()),
                         'p4 said no')
        self.assertIn('git switch failed', self.out)

    def test_failing_return_after_success_raises(self):
        start_patch(self, 'git_p4son.git_backend.switch_branch',
                    side_effect=RunError('git switch failed'))
        with self.assertRaisesRegex(RunError, 'git switch failed'):
            self.run_steps()

    def test_returns_to_a_detached_start(self):
        self.git('switch', '-q', '--detach')
        self.assertIn(
            f'# Returning to {self.feature_head[:7]}\n', self.run_steps())
        self.assert_at('', self.feature_head)


if __name__ == '__main__':
    unittest.main()
