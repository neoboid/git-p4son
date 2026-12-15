"""Tests for git_p4son.log module."""

import contextlib
import io
import json
import os
import re
import subprocess
import tempfile
import sys
import time
import unittest
from unittest import mock

from typing import cast

from git_p4son.common import CommandError
from git_p4son.jobs import ok, run_job, show
from git_p4son.report import Items
from git_p4son.log import Log, _truncate_to_terminal_width, log, plural
from git_p4son.events import Event
from git_p4son.render import FileLog, TerminalRenderer
from tests.helpers import stray_lines


class TestNonTtyOutput(unittest.TestCase):
    def test_command_output_is_clean_when_redirected(self):
        """Redirected output has no spinner frames, carriage returns or escape sequences."""
        log = Log()
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            log.command('git status', truncate_for_spinner=True)
            log.start_spinner()
            log.stop_spinner()
        self.assertEqual(buffer.getvalue(), '> git status\n')

    def test_spinner_not_started_without_tty(self):
        log = Log()
        with contextlib.redirect_stdout(io.StringIO()):
            log.start_spinner()
            self.assertIsNone(log._spinner_thread)
            log.stop_spinner()

    def test_input_command_line_not_doubled(self):
        """The input command line is not terminated twice in non-TTY mode."""
        log = Log()
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            log.command('p4 change -i')
            log.end_command()
        self.assertEqual(buffer.getvalue(), '> p4 change -i\n')


class _Terminal(io.StringIO):
    """A stdout that reports itself as a terminal."""

    def isatty(self):
        return True


def _rendered(text):
    """The lines a terminal shows for text: carriage returns rewrite the line, colors and clear-to-end vanish."""
    lines = ['']
    for part in re.split(r'(\r|\n|\x1b\[K)', re.sub(r'\x1b\[[0-9;]*m', '', text)):
        if part == '\n':
            lines.append('')
        elif part == '\r':
            lines[-1] = ''
        elif part and part != '\x1b[K':
            lines[-1] += part
    return [line for line in lines if line]


class TestMessageDuringCommand(unittest.TestCase):
    """A message logged while a command line is open ends the line first, so it doesn't land on it."""

    def run_command(self, log_message, spin=True):
        log = Log()
        terminal = _Terminal()
        with contextlib.redirect_stdout(terminal):
            log.command('p4 sync -n //ws/...@100', truncate_for_spinner=spin)
            if spin:
                log.start_spinner()
                # Long enough for the spinner to draw a frame.
                time.sleep(0.25)
            log_message(log)
            log.stop_spinner()
            log.info('after')
        return _rendered(terminal.getvalue())

    def test_info_goes_below_the_spinner_s_command_line(self):
        self.assertEqual(self.run_command(lambda log: log.info('All files up to date')),
                         ['> p4 sync -n //ws/...@100', 'All files up to date', 'after'])

    def test_a_warning_too(self):
        self.assertEqual(self.run_command(lambda log: log.warning('Unparsable line: x')),
                         ['> p4 sync -n //ws/...@100', '[warn] Unparsable line: x', 'after'])

    def test_a_command_line_left_open_without_a_spinner(self):
        self.assertEqual(self.run_command(lambda log: log.info('message'), spin=False),
                         ['> p4 sync -n //ws/...@100', 'message', 'after'])


class TestJsonOutput(unittest.TestCase):
    def kinds(self, verbose):
        json_log = Log()
        json_log.set_output('json')
        json_log.verbose_mode = verbose
        with contextlib.redirect_stdout(io.StringIO()) as out:
            json_log.command('p4 -x - add')
            json_log.stdin('a.txt\n')
            json_log.command_result(
                0, ['//depot/a.txt#1 - opened for add'], [])
        records = [json.loads(line) for line in out.getvalue().splitlines()]
        return [record['kind'] for record in records], records[-1]

    def test_stdin_shows_only_when_verbose_and_command_output_never(self):
        self.assertEqual(self.kinds(verbose=False)[
                         0], ['command', 'command_end'])
        kinds, end = self.kinds(verbose=True)
        self.assertEqual(kinds, ['command', 'stdin', 'command_end'])
        self.assertEqual((end['returncode'], 'stdout' in end,
                         'stderr' in end), (0, False, False))


class TestResult(unittest.TestCase):
    """A command's result: printed as is in text and tree output, quiet or not, and an event of its own in json."""

    def printed(self, mode, quiet=False):
        self.addCleanup(log.set_output, 'text')
        log.set_output(mode)

        def body():
            log.result(['1. First', '2. Second'])
            return ok('Found 2 changes')
        with contextlib.redirect_stdout(io.StringIO()) as out, log.quiet(quiet):
            run_job('Listing changes', body)
        return out.getvalue()

    def test_text_and_tree_print_the_lines_unindented(self):
        for mode in ('text', 'tree'):
            with self.subTest(mode=mode):
                self.assertIn('\n1. First\n2. Second\n', self.printed(mode))

    def test_quiet_output_keeps_only_the_result(self):
        self.assertEqual(self.printed('text', quiet=True),
                         '1. First\n2. Second\n')

    def test_json_sends_it_as_an_event(self):
        for quiet in (False, True):
            with self.subTest(quiet=quiet):
                records = [json.loads(line)
                           for line in self.printed('json', quiet).splitlines()]
                [result] = [record for record in records
                            if record['kind'] == 'result']
                self.assertEqual(result['lines'], ['1. First', '2. Second'])


class TestTreeOutput(unittest.TestCase):
    """The tree: the root's steps at the left edge, headed # to ###, each block set apart by a blank line."""

    def test_a_run_of_nested_steps(self):
        def previewing():
            log.info('p4 sync -n')
            return ok('1 file')

        def checking():
            log.info('git status')
            return ok('Clean')

        def pass_1():
            run_job('Previewing', previewing)
            return ok('Synced 1 file')

        def command():
            run_job('Checking', checking)
            run_job('Pass 1', pass_1)
            return ok('Synced')

        def root():
            run_job('Finding workspace', lambda: ok('/ws'))
            run_job('Demo', command)
            return ok('')
        self.addCleanup(log.set_output, 'text')
        log.set_output('tree')
        with contextlib.redirect_stdout(io.StringIO()) as out:
            run_job('git p4son demo', root, root=True)
        self.assertEqual(out.getvalue(), (
            '# git p4son demo\n'
            '\n## Finding workspace\n[ok] /ws\n'
            '\n## Demo\n'
            '  ### Checking\n  git status\n  [ok] Clean\n'
            '\n  ### Pass 1\n'
            '    ### Previewing\n    p4 sync -n\n    [ok] 1 file\n'
            '\n  [ok] Synced 1 file\n'
            '\n[ok] Synced\n'
            '\n# git p4son demo done\n[ok] Synced\n'))

    def test_what_a_step_shows_after_another_ran_is_apart_from_it(self):
        def command():
            run_job('Checking', lambda: ok('Clean'))
            show(Items('Shown', ['a.txt']))
            return ok('Done')

        def root():
            run_job('Demo', command)
            return ok('')
        self.addCleanup(log.set_output, 'text')
        log.set_output('tree')
        with contextlib.redirect_stdout(io.StringIO()) as out:
            run_job('git p4son demo', root, root=True)
        self.assertIn(
            '\n  ### Checking\n  [ok] Clean\n\nShown:\n  a.txt\n[ok] Done\n', out.getvalue())

    def test_a_step_that_ran_others_fails_apart_from_them(self):
        def command():
            run_job('Checking', lambda: ok('Clean'))
            raise CommandError('Stopped')

        def root():
            run_job('Demo', command)
            return ok('')
        self.addCleanup(log.set_output, 'text')
        log.set_output('tree')
        with contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(CommandError):
            run_job('git p4son demo', root, root=True)
        self.assertTrue(out.getvalue().endswith(
            '\n## Demo\n  ### Checking\n  [ok] Clean\n\n[failed] Stopped\n'), out.getvalue())


class TestFileLog(unittest.TestCase):
    def event(self, kind, **data):
        return Event(kind, 1, None, 0, False, 0.0, data)

    def written(self, *events, discard=False):
        file_log = FileLog()
        for event in events:
            file_log.handle(event)
        if discard:
            file_log.discard()
        with tempfile.TemporaryDirectory() as folder:
            file_log.open(folder, 'sync')
            file_log.close()
            [name] = os.listdir(folder)
            with open(os.path.join(folder, name), encoding='utf-8') as f:
                return [json.loads(line) for line in f]

    def test_keeps_the_last_lines_of_what_a_command_printed_and_was_sent(self):
        many = [f'line {n}' for n in range(600)]
        sent, ended = self.written(self.event('stdin', text='\n'.join(many)),
                                   self.event('command_end', returncode=0, stdout=many, stderr=b'\0\1'))
        self.assertEqual(sent['text'], many[100:])
        self.assertEqual((ended['stdout'], ended['stderr']),
                         (many[100:], {'bytes': 2}))

    def test_a_run_after_one_closed_gets_a_file_of_its_own_with_all_its_events(self):
        file_log = FileLog()
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            file_log.handle(self.event('info', text='first run'))
            file_log.open(first, 'sync')
            file_log.close()
            file_log.handle(self.event('info', text='second run'))
            file_log.open(second, 'sync')
            file_log.close()
            [name] = os.listdir(second)
            with open(os.path.join(second, name), encoding='utf-8') as f:
                self.assertEqual([json.loads(line)['text']
                                 for line in f], ['second run'])

    def test_events_before_a_discard_are_not_written(self):
        self.assertEqual(self.written(self.event(
            'info', text='early'), discard=True), [])


class TestPlural(unittest.TestCase):
    def test_one_is_singular(self):
        self.assertEqual(plural(1, 'file'), '1 file')

    def test_other_counts_add_an_s(self):
        self.assertEqual(plural(0, 'file'), '0 files')
        self.assertEqual(plural(3, 'file'), '3 files')

    def test_irregular_plural(self):
        self.assertEqual(plural(2, 'alias', 'aliases'), '2 aliases')


class TestOutput(unittest.TestCase):
    def test_writes_lines_as_is_to_the_given_stream(self):
        log = Log()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            log.output('> not a command')
            log.output('a warning', stderr=True)
        self.assertEqual(out.getvalue(), '> not a command\n')
        self.assertEqual(err.getvalue(), 'a warning\n')

    def test_silent_in_quiet_mode(self):
        log = Log()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), log.quiet():
            log.output('line')
            log.output('line', stderr=True)
        self.assertEqual((out.getvalue(), err.getvalue()), ('', ''))


class TestMergedStreams(unittest.TestCase):
    def test_stderr_lines_keep_their_place_after_stdout_lines(self):
        """With 2>&1 into a pipe, stdout is block-buffered, so stderr would jump ahead unless stdout is flushed."""
        script = ('from git_p4son.log import log\n'
                  'log.info("one")\n'
                  'log.error("two")\n'
                  'log.info("three")\n'
                  'log.output("four", stderr=True)\n')
        result = subprocess.run([sys.executable, '-c', script], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, check=True,
                                cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.assertEqual(result.stdout, 'one\n[err] two\nthree\nfour\n')


class TestQuiet(unittest.TestCase):
    def test_silences_the_block_then_restores_the_mode(self):
        log = Log()
        with log.quiet():
            self.assertTrue(log.quiet_mode)
        self.assertFalse(log.quiet_mode)

    def test_restores_the_mode_when_the_block_raises(self):
        log = Log()
        with self.assertRaises(ValueError), log.quiet():
            raise ValueError
        self.assertFalse(log.quiet_mode)

    def test_disabled_leaves_an_outer_quiet_on(self):
        log = Log()
        with log.quiet():
            with log.quiet(False):
                self.assertTrue(log.quiet_mode)
            self.assertTrue(log.quiet_mode)


class TestCommandTruncation(unittest.TestCase):
    @mock.patch('git_p4son.render.shutil.get_terminal_size')
    def test_truncates_to_leave_room_for_spinner(self, mock_terminal_size):
        mock_terminal_size.return_value = os.terminal_size((40, 20))
        line = '> powershell.exe ' + ('x' * 80) + 'hook.ps1'

        truncated = _truncate_to_terminal_width(line)

        self.assertLessEqual(len(truncated), 38)
        self.assertTrue(truncated.startswith('> powershell'))
        self.assertTrue(truncated.endswith('hook.ps1'))
        self.assertIn(' ... ', truncated)

    @mock.patch('git_p4son.render.shutil.get_terminal_size')
    @mock.patch('sys.stdout')
    def test_command_keeps_full_final_line(self, _stdout, mock_terminal_size):
        mock_terminal_size.return_value = os.terminal_size((40, 20))
        log = Log()
        command = 'powershell.exe ' + ('x' * 80) + 'hook.ps1'

        log.command(command, truncate_for_spinner=True)

        self.assertIn(' ... ', cast(
            TerminalRenderer, log.terminal)._spinner_line)
        self.assertEqual(
            cast(TerminalRenderer, log.terminal)._spinner_final_line, f'> {command}')


class TestStrayLines(unittest.TestCase):
    """The command test helpers' check that every line sits in its step, before the step's last status."""

    def test_a_command_after_a_steps_ok_is_stray(self):
        output = '# Step\n>  git a\n[ok] done\n>  git b\n[warn] then\n\n# Next\n>  git c\n[ok] done\n'
        self.assertEqual(stray_lines(output), ['>  git b'])

    def test_a_line_after_a_steps_last_status_is_stray(self):
        output = '# Step\n[ok] 2 files merged\na.txt\nb.txt\n\n# Next\nc.txt\n[warn] 1 file left\n'
        self.assertEqual(stray_lines(output), ['a.txt', 'b.txt'])

    def test_status_lines_may_follow_each_other(self):
        output = '# Step\na.txt\n[ok] 1 file merged\nb.txt\n[warn] 1 file conflicted\n[warn] Review it\n'
        self.assertEqual(stray_lines(output), [])

    def test_lines_before_any_heading_belong_to_the_caller(self):
        self.assertEqual(stray_lines(
            '>  git a\nnote\n# Step\n[ok] done\n'), [])

    def test_a_step_with_no_status_keeps_its_lines(self):
        self.assertEqual(stray_lines('# Step\n>  git a\nfile.txt\n'), [])

    def test_a_warning_does_not_end_a_steps_commands(self):
        output = '# Step\n[warn] careful\n>  git a\nfile.txt\n>  git b\n[ok] done\n'
        self.assertEqual(stray_lines(output), [])

    def test_it_reads_the_lines_a_job_prints(self):
        def step():
            log.command('git a')
            return ok('done')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_job('Step', step)
            log.command('git b')
            log.info('a.txt')
        self.assertEqual(stray_lines(out.getvalue()), ['> git b', 'a.txt'])


if __name__ == '__main__':
    unittest.main()
