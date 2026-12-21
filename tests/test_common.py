"""Tests for git_p4son.common module."""

import _thread
import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from git_p4son.common import (
    CommandError,
    join_command_line,
    run,
    run_interactive,
    run_output_start,
    run_with_stream_output,
    RunError,
    RunResult,
    _stop,
)


def _ignore_output(line, stream):
    pass


class TestRunSetsPWD(unittest.TestCase):
    @mock.patch('subprocess.run')
    def test_pwd_overrides_inherited_value(self, mock_subprocess_run):
        mock_subprocess_run.return_value = mock.Mock(
            returncode=0, stdout='', stderr='')
        with mock.patch.dict(os.environ, {'PWD': '/some/other/dir'}):
            run(['p4', 'add', 'foo.txt'], cwd='/workspace')
        env = mock_subprocess_run.call_args.kwargs['env']
        self.assertEqual(env['PWD'], os.path.abspath('/workspace'))

    @mock.patch('subprocess.run')
    def test_pwd_uses_absolute_path(self, mock_subprocess_run):
        mock_subprocess_run.return_value = mock.Mock(
            returncode=0, stdout='', stderr='')
        run(['p4', 'add', 'foo.txt'], cwd='.')
        env = mock_subprocess_run.call_args.kwargs['env']
        self.assertEqual(env['PWD'], os.path.abspath('.'))


class TestJoinCommandLine(unittest.TestCase):
    def test_simple_command(self):
        result = join_command_line(['git', 'status'])
        self.assertEqual(result, ' git status')

    def test_argument_with_spaces_is_quoted(self):
        result = join_command_line(['git', 'commit', '-m', 'hello world'])
        self.assertEqual(result, ' git commit -m "hello world"')

    def test_empty_command(self):
        result = join_command_line([])
        self.assertEqual(result, '')

    def test_single_argument(self):
        result = join_command_line(['ls'])
        self.assertEqual(result, ' ls')


class TestRunResult(unittest.TestCase):
    def test_fields(self):
        r = RunResult(0, ['line1'], ['err1'])
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, ['line1'])
        self.assertEqual(r.stderr, ['err1'])
        self.assertIsNone(r.elapsed)

    def test_elapsed_field(self):
        from datetime import timedelta
        r = RunResult(0, [], [], elapsed=timedelta(seconds=1.5))
        self.assertEqual(r.elapsed, timedelta(seconds=1.5))


class TestRun(unittest.TestCase):
    @mock.patch('subprocess.run')
    def test_calls_subprocess_and_returns_result(self, mock_subprocess_run):
        mock_subprocess_run.return_value = mock.Mock(
            returncode=0,
            stdout='line1\nline2\n',
            stderr='',
        )
        result = run(['git', 'status'], cwd='/tmp')
        call = mock_subprocess_run.call_args
        self.assertEqual(call.args, (['git', 'status'],))
        self.assertEqual(call.kwargs['cwd'], '/tmp')
        self.assertEqual(call.kwargs['capture_output'], True)
        self.assertEqual(call.kwargs['text'], True)
        self.assertEqual(call.kwargs['input'], None)
        self.assertEqual(call.kwargs['env']['PWD'], os.path.abspath('/tmp'))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, ['line1', 'line2'])
        self.assertEqual(result.stderr, [])

    def test_dry_run_returns_empty_result(self):
        result = run(['git', 'status'], dry_run=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, [])
        self.assertEqual(result.stderr, [])

    @mock.patch('subprocess.run')
    def test_nonzero_returncode_raises_run_error(self, mock_subprocess_run):
        mock_subprocess_run.return_value = mock.Mock(
            returncode=1,
            stdout='',
            stderr='error\n',
        )
        with self.assertRaises(RunError) as ctx:
            run(['p4', 'info'])
        self.assertEqual(ctx.exception.returncode, 1)
        self.assertEqual(ctx.exception.stderr, ['error'])


class TestRunWithOutput(unittest.TestCase):
    @mock.patch('subprocess.Popen')
    def test_calls_popen_and_returns_result(self, mock_popen_cls):
        mock_process = mock.MagicMock()
        mock_process.stdout.readline = mock.Mock(side_effect=['out1\n', ''])
        mock_process.stderr.readline = mock.Mock(side_effect=['err1\n', ''])
        mock_process.wait.return_value = 0
        mock_process.__enter__ = mock.Mock(return_value=mock_process)
        mock_process.__exit__ = mock.Mock(return_value=False)
        mock_popen_cls.return_value = mock_process

        result = run_with_stream_output(
            ['git', 'status'], _ignore_output, cwd='/tmp')
        call = mock_popen_cls.call_args
        self.assertEqual(call.args, (['git', 'status'],))
        self.assertEqual(call.kwargs['cwd'], '/tmp')
        self.assertEqual(call.kwargs['stdout'], subprocess.PIPE)
        self.assertEqual(call.kwargs['stderr'], subprocess.PIPE)
        self.assertEqual(call.kwargs['text'], True)
        self.assertEqual(call.kwargs['env']['PWD'], os.path.abspath('/tmp'))
        self.assertEqual(result.returncode, 0)

    def test_without_keep_stdout_lines_reach_only_the_callback(self):
        seen = []
        with mock.patch('git_p4son.common.log'):
            result = run_with_stream_output(
                [sys.executable, '-c', 'print("one"); print("two")'],
                on_output=lambda line, stream: seen.append(line),
                keep_stdout=False)
        self.assertEqual(seen, ['one', 'two'])
        self.assertEqual(result.stdout, [])

    @mock.patch('subprocess.Popen')
    def test_callback_is_invoked(self, mock_popen_cls):
        mock_process = mock.MagicMock()
        mock_process.stdout.readline = mock.Mock(side_effect=['hello\n', ''])
        mock_process.stderr.readline = mock.Mock(side_effect=[''])
        mock_process.wait.return_value = 0
        mock_process.__enter__ = mock.Mock(return_value=mock_process)
        mock_process.__exit__ = mock.Mock(return_value=False)
        mock_popen_cls.return_value = mock_process

        callback = mock.Mock()
        run_with_stream_output(['echo', 'hello'], on_output=callback)
        callback_lines = [call.kwargs.get('line', call.args[0] if call.args else None)
                          for call in callback.call_args_list]
        self.assertIn('hello', callback_lines)

    def test_captures_all_output_from_fast_exiting_process(self):
        """A process that bursts output and exits loses no trailing lines."""
        code = (
            'import sys\n'
            'sys.stdout.write("".join(f"line{i}\\n" for i in range(5000)))\n'
            'sys.stderr.write("".join(f"err{i}\\n" for i in range(500)))\n'
        )
        callback_lines = []

        def callback(line, stream):
            callback_lines.append(line)

        result = run_with_stream_output([sys.executable, '-c', code],
                                        on_output=callback)

        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(result.stdout), 5000)
        self.assertEqual(result.stdout[-1], 'line4999')
        self.assertEqual(len(result.stderr), 500)
        self.assertEqual(result.stderr[-1], 'err499')
        self.assertEqual(len(callback_lines), 5500)


# A command that prints its pid, then records each signal it gets in the file argv[1] names. argv[2] says what it does
# on one: "exit" at once, "slow" after a moment, as p4 does while it cleans up, or "ignore".
_SIGNAL_RECORDER = """
import os, signal, sys, time

def record(name):
    def handler(signum, frame):
        with open(sys.argv[1], 'a') as f:
            f.write(name + '\\n')
        if sys.argv[2] == 'slow':
            time.sleep(0.3)
        if sys.argv[2] != 'ignore':
            os._exit(255)
    return handler

for name in ('SIGINT', 'SIGTERM', 'SIGBREAK'):
    if hasattr(signal, name):
        signal.signal(getattr(signal, name), record(name))
print(os.getpid(), flush=True)
while True:
    time.sleep(0.02)
"""
# What the recorder gets from git-p4son: Windows has no SIGINT for one console process, only Ctrl-Break for its group.
_INTERRUPTS = ['SIGBREAK'] if sys.platform == 'win32' else ['SIGINT']


def _raising(error):
    """A callback that raises error."""
    def on_pid(pid):
        raise error
    return on_pid


def _end(pid):
    """End the process pid, unless it has ended already."""
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGTERM)


class TestStoppingAStreamedCommand(unittest.TestCase):
    """run_with_stream_output stops its command with an interrupt the command can clean up after."""

    def setUp(self):
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.signals_file = os.path.join(tempdir.name, 'signals')
        open(self.signals_file, 'w').close()

    def run_recorder(self, reaction, on_pid, expected):
        """Run the recorder with on_pid called once it has printed its pid; returns the log mock and the error."""
        with mock.patch('git_p4son.common.log') as mock_log, self.assertRaises(expected) as ctx:
            run_with_stream_output([sys.executable, '-c', _SIGNAL_RECORDER, self.signals_file, reaction],
                                   on_output=lambda line, stream: on_pid(int(line)))
        mock_log.stop_spinner.assert_called_once()
        return mock_log, ctx.exception

    def signals(self):
        with open(self.signals_file) as f:
            return f.read().split()

    def test_a_failing_callback_interrupts_the_command(self):
        mock_log, error = self.run_recorder(
            'exit', _raising(CommandError('abort')), CommandError)
        self.assertEqual(str(error), 'abort')
        self.assertEqual(self.signals(), _INTERRUPTS)
        mock_log.error.assert_not_called()

    def test_a_child_the_command_left_holding_its_output_does_not_hold_up_the_stop(self):
        # As p4 leaves the server it started in rsh mode: the child inherits the command's output and outlives it.
        code = ('import subprocess, sys, time\n'
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                'print(child.pid, flush=True)\n'
                'time.sleep(30)\n')

        def fail(line, stream):
            self.addCleanup(_end, int(line))
            raise CommandError('abort')
        start = time.monotonic()
        with mock.patch('git_p4son.common.log'), self.assertRaises(CommandError):
            run_with_stream_output(
                [sys.executable, '-c', code], on_output=fail)
        self.assertLess(time.monotonic() - start, 10)

    def started_processes(self):
        """The processes started from here on, as a list that fills."""
        processes: list[subprocess.Popen[str]] = []
        real_popen = subprocess.Popen

        def popen(*args, **kwargs):
            processes.append(real_popen(*args, **kwargs))
            return processes[-1]
        patcher = mock.patch('subprocess.Popen', side_effect=popen)
        patcher.start()
        self.addCleanup(patcher.stop)
        return processes

    def test_a_command_that_ignores_the_interrupt_is_killed(self):
        processes = self.started_processes()
        with mock.patch('git_p4son.common._STOP_TIMEOUT', 1.0):
            mock_log, _ = self.run_recorder(
                'ignore', _raising(CommandError('abort')), CommandError)
        self.assertEqual(self.signals(), _INTERRUPTS)
        self.assertIsNotNone(processes[0].returncode)
        mock_log.error.assert_called_once_with(
            'Subprocess did not stop in time. Killing it...')

    def test_another_ctrl_c_kills_a_command_that_ignores_the_interrupt_at_once(self):
        processes = self.started_processes()
        # As the signal's handler does on a Ctrl-C, here while git-p4son waits for the command to stop.
        ctrl_c = threading.Timer(0.3, _thread.interrupt_main)
        self.addCleanup(ctrl_c.cancel)

        def fail(pid):
            ctrl_c.start()
            raise CommandError('abort')
        start = time.monotonic()
        with mock.patch('git_p4son.common._STOP_TIMEOUT', 5.0):
            mock_log, _ = self.run_recorder('ignore', fail, KeyboardInterrupt)
        self.assertLess(time.monotonic() - start, 3)
        self.assertEqual(self.signals(), _INTERRUPTS)
        # Popen leaves a process alone once a Ctrl-C has interrupted a wait for it, so the kill is seen here.
        processes[0].wait(timeout=5)
        mock_log.error.assert_not_called()

    @unittest.skipIf(sys.platform == 'win32', 'Windows sends the command no Ctrl-C of the terminal')
    def test_ctrl_c_leaves_the_command_to_the_terminals_interrupt(self):
        def ctrl_c(pid):
            # The terminal sends the interrupt to the command as well as to git-p4son.
            os.kill(pid, signal.SIGINT)
            raise KeyboardInterrupt
        with mock.patch('git_p4son.common._INTERRUPT_GRACE', 5.0):
            mock_log, _ = self.run_recorder('slow', ctrl_c, KeyboardInterrupt)
        self.assertEqual(self.signals(), ['SIGINT'])
        mock_log.error.assert_not_called()

    def test_ctrl_c_interrupts_a_command_the_terminal_did_not(self):
        with mock.patch('git_p4son.common._INTERRUPT_GRACE', 0.1):
            mock_log, _ = self.run_recorder(
                'exit', _raising(KeyboardInterrupt), KeyboardInterrupt)
        self.assertEqual(self.signals(), _INTERRUPTS)
        mock_log.error.assert_not_called()


class TestStop(unittest.TestCase):
    def test_another_ctrl_c_kills_at_once(self):
        process = mock.Mock()
        process.poll.side_effect = KeyboardInterrupt
        for by_ctrl_c in (False, True):
            with self.subTest(by_ctrl_c=by_ctrl_c), self.assertRaises(KeyboardInterrupt):
                _stop(process, by_ctrl_c)
            process.kill.assert_called_once_with()
            process.kill.reset_mock()

    def test_a_command_that_cannot_be_interrupted_is_killed(self):
        process = mock.Mock()
        process.send_signal.side_effect = OSError('no console')
        with mock.patch('git_p4son.common.log'):
            _stop(process, False)
        process.kill.assert_called_once_with()


class TestRunInteractive(unittest.TestCase):
    def test_runs_in_cwd_with_env_and_returns_the_exit_code(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out = os.path.join(tmpdir, 'out')
            script = 'import os, sys; open(sys.argv[1], "w").write(os.environ["X"] + "|" + os.getcwd()); sys.exit(4)'
            with contextlib.redirect_stdout(io.StringIO()) as printed:
                result = run_interactive(
                    [sys.executable, '-c', script, out], cwd=tmpdir, env={'X': 'y'})
            with open(out) as f:
                value, cwd = f.read().split('|')
            self.assertTrue(os.path.samefile(cwd, tmpdir))
        self.assertEqual(result.returncode, 4)
        self.assertEqual(value, 'y')
        self.assertIn('-c', printed.getvalue())

    def test_a_missing_executable_raises(self):
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(FileNotFoundError):
            run_interactive(['definitely-not-a-real-binary-p4son'])

    def test_json_output_streams_the_child_s_output_as_events(self):
        from git_p4son.log import log
        self.addCleanup(log.set_output, 'text')
        log.set_output('json')
        script = 'print("tool output"); print("second line")'
        with contextlib.redirect_stdout(io.StringIO()) as out:
            result = run_interactive([sys.executable, '-c', script])
        records = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([record['line'] for record in records if record['kind'] == 'output'],
                         ['tool output', 'second line'])
        self.assertEqual(result.returncode, 0)

    def test_json_output_gives_the_child_no_stdin_so_a_question_gets_no_answer(self):
        from git_p4son.log import log
        self.addCleanup(log.set_output, 'text')
        log.set_output('json')
        script = 'import sys; print("Submit? ", end="", flush=True); print("answer:", repr(sys.stdin.readline()))'
        read, write = os.pipe()
        os.write(write, b'y\n')
        saved = os.dup(0)
        try:
            os.dup2(read, 0)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                run_interactive([sys.executable, '-c', script])
        finally:
            os.dup2(saved, 0)
            for fd in (saved, read, write):
                os.close(fd)
        records = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([record['line'] for record in records if record['kind'] == 'output'],
                         ["Submit? answer: ''"])

    def test_a_failure_while_streaming_kills_the_child(self):
        from git_p4son.log import log
        self.addCleanup(log.set_output, 'text')
        log.set_output('json')
        script = 'import time; print("started", flush=True); time.sleep(30)'
        start = time.monotonic()
        with contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(log, 'output', side_effect=RuntimeError('broken')), \
                self.assertRaisesRegex(RuntimeError, 'broken'):
            run_interactive([sys.executable, '-c', script])
        self.assertLess(time.monotonic() - start, 10)


class TestMissingExecutable(unittest.TestCase):
    def test_run_stops_spinner_and_raises(self):
        with mock.patch('git_p4son.common.log') as mock_log:
            with self.assertRaises(FileNotFoundError):
                run(['definitely-not-a-real-binary-p4son'])
        mock_log.stop_spinner.assert_called_once()

    def test_run_with_stream_output_stops_spinner_and_raises(self):
        with mock.patch('git_p4son.common.log') as mock_log:
            with self.assertRaises(FileNotFoundError):
                run_with_stream_output(
                    ['definitely-not-a-real-binary-p4son'], _ignore_output)
        mock_log.stop_spinner.assert_called_once()


class TestSubprocessEncoding(unittest.TestCase):
    """Output decodes as UTF-8 on every platform, not the Windows ANSI code page."""

    _CODE = 'import sys; sys.stdout.buffer.write("bäck\\n".encode("utf-8"))'

    def test_run_decodes_utf8(self):
        result = run([sys.executable, '-c', self._CODE])
        self.assertEqual(result.stdout, ['bäck'])

    def test_bytes_mode_failure_still_carries_stderr(self):
        code = 'import sys; sys.stderr.write("the reason"); sys.exit(1)'
        with self.assertRaises(RunError) as ctx:
            run([sys.executable, '-c', code], text=False)
        self.assertEqual(ctx.exception.stderr, ['the reason'])

    def test_run_with_stream_output_decodes_utf8(self):
        result = run_with_stream_output(
            [sys.executable, '-c', self._CODE], _ignore_output)
        self.assertEqual(result.stdout, ['bäck'])


class TestCommandError(unittest.TestCase):
    def test_message_and_returncode(self):
        e = CommandError('something went wrong', returncode=2)
        self.assertEqual(str(e), 'something went wrong')
        self.assertEqual(e.returncode, 2)

    def test_default_returncode(self):
        e = CommandError('oops')
        self.assertEqual(e.returncode, 1)

    def test_no_stderr_attribute(self):
        e = CommandError('oops')
        self.assertFalse(hasattr(e, 'stderr'))


class TestRunError(unittest.TestCase):
    def test_is_command_error_subclass(self):
        e = RunError('cmd failed', returncode=3, stderr=['err'])
        self.assertIsInstance(e, CommandError)

    def test_fields(self):
        e = RunError('cmd failed', returncode=3, stderr=['line1', 'line2'])
        self.assertEqual(str(e), 'cmd failed')
        self.assertEqual(e.returncode, 3)
        self.assertEqual(e.stderr, ['line1', 'line2'])

    def test_default_stderr(self):
        e = RunError('cmd failed')
        self.assertEqual(e.stderr, [])


class TestRunWithStreamOutputFailure(unittest.TestCase):
    def test_non_zero_exit_raises_run_error_with_stderr(self):
        code = 'import sys; print("cannot clobber", file=sys.stderr); sys.exit(2)'
        with mock.patch('git_p4son.common.log'), \
                self.assertRaises(RunError) as raised:
            run_with_stream_output([sys.executable, '-c', code],
                                   lambda line, stream: None)
        self.assertEqual(raised.exception.returncode, 2)
        self.assertEqual(raised.exception.stderr, ['cannot clobber'])


if __name__ == '__main__':
    unittest.main()


class TestRunOutputStart(unittest.TestCase):
    def test_reads_only_the_first_bytes_and_ends_the_command(self):
        script = 'import sys\nwhile True:\n    sys.stdout.write("x" * 65536)\n'
        result = run_output_start([sys.executable, '-c', script], 10)
        self.assertEqual((result.returncode, result.stdout), (0, b'x' * 10))

    def test_gives_all_of_a_shorter_output_with_its_stderr_and_return_code(self):
        # It closes its stdout before it exits, so the read ends while the command still runs.
        script = ('import os, sys, time\nsys.stdout.write(sys.stdin.read())\nsys.stdout.flush()\nos.close(1)\n'
                  'sys.stderr.write("oops")\ntime.sleep(0.5)\nsys.exit(3)\n')
        result = run_output_start(
            [sys.executable, '-c', script], 100, input='abc')
        self.assertEqual((result.returncode, result.stdout,
                         result.stderr), (3, b'abc', b'oops'))
