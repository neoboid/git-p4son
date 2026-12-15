"""Record every subprocess a test run starts: program, arguments, duration, caller and test, as JSON lines."""

import atexit
import json
import os
import subprocess
import sys
import time

_OUT = os.environ.get('SPAWN_PROFILE_DIR')
_records = []


def _callers():
    """The git_p4son and tests frames above the spawn, innermost first."""
    frame = sys._getframe(2)
    found = []
    while frame is not None and len(found) < 12:
        path = frame.f_code.co_filename.replace('\\', '/')
        for marker in ('/git_p4son/', '/tests/'):
            i = path.rfind(marker)
            if i >= 0:
                found.append(f'{path[i + 1:]}:{frame.f_code.co_name}')
                break
        frame = frame.f_back
    return found


def _write():
    if _records:
        with open(os.path.join(_OUT, f'{os.getpid()}.jsonl'), 'a', encoding='utf-8') as f:
            for r in _records:
                f.write(json.dumps(r) + '\n')
        _records.clear()


def _record(proc):
    """Record proc once, the first time its exit is seen."""
    start = getattr(proc, '_prof_start', None)
    if start is None or proc.returncode is None or getattr(proc, '_prof_done', False):
        return
    proc._prof_done = True
    _records.append({'args': proc._prof_args, 'ms': round((time.perf_counter() - start) * 1000, 2),
                     'callers': proc._prof_callers, 'test': proc._prof_test})
    if len(_records) >= 200:
        _write()


if _OUT:
    os.makedirs(_OUT, exist_ok=True)
    _init = subprocess.Popen.__init__
    _wait = subprocess.Popen.wait
    _poll = subprocess.Popen.poll

    def __init__(self, args, *a, **kw):
        self._prof_start = time.perf_counter()
        self._prof_args = [str(x) for x in (
            args if isinstance(args, (list, tuple)) else [args])]
        self._prof_callers = _callers()
        self._prof_test = os.environ.get('PYTEST_CURRENT_TEST', '')
        _init(self, args, *a, **kw)

    # wait() and poll() are where the exit is seen on both POSIX and Windows; communicate() and run() go through wait().
    def wait(self, *a, **kw):
        result = _wait(self, *a, **kw)
        _record(self)
        return result

    def poll(self):
        result = _poll(self)
        _record(self)
        return result

    subprocess.Popen.__init__ = __init__
    subprocess.Popen.wait = wait
    subprocess.Popen.poll = poll
    atexit.register(_write)
