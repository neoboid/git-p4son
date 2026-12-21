"""Run the p4d command in argv for the p4 that started it in rsh mode, ending p4d once that p4 has exited."""

import os
import subprocess
import sys

# Seconds p4d gets to exit on its own once its p4 has.
_GRACE = 5.0
# Seconds between checks that p4 is still running; p4d's own exit ends a wait at once.
_POLL = 0.05
_SYNCHRONIZE = 0x00100000


def main() -> int:
    if sys.platform != 'win32':
        raise SystemExit('The p4d watchdog is only needed on Windows')
    import ctypes
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [
        ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    # A handle, unlike a pid, can't come to name another process once p4 has exited.
    p4 = kernel32.OpenProcess(_SYNCHRONIZE, False, os.getppid())
    if not p4:
        raise SystemExit(f'p4d_watchdog.py could not watch its p4, process {os.getppid()}: Windows error '
                         f'{ctypes.get_last_error()}')
    # Passed on explicitly: Popen hands a Windows child no handles of its own otherwise.
    p4d = subprocess.Popen(sys.argv[1:], stdin=0, stdout=1, stderr=2,
                           creationflags=subprocess.CREATE_NO_WINDOW)
    while True:
        try:
            return p4d.wait(timeout=_POLL)
        except subprocess.TimeoutExpired:
            pass
        if kernel32.WaitForSingleObject(p4, 0) == 0:
            try:
                return p4d.wait(timeout=_GRACE)
            except subprocess.TimeoutExpired:
                p4d.kill()
                return p4d.wait()


if __name__ == '__main__':
    sys.exit(main())
