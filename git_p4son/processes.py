"""Blocking processes: a sync is refused while one of them is running."""

import csv
import os

from .common import CommandError, RunError, run
from .config import get_setting
from .jobs import Result, attach, ok, run_job, warn
from .report import Items

IGNORE_FLAG = '--ignore-blocking-processes'


def get_blocking_processes(workspace_dir: str) -> list[str]:
    """Return the configured blocking process names; raise ConfigError if malformed."""
    return get_setting(workspace_dir, 'sync', 'blocking-processes', list[str], [])


def normalize_process_name(name: str) -> str:
    """Reduce a process name to a case-insensitive basename without .exe."""
    name = os.path.basename(name.strip())
    if name.lower().endswith('.exe'):
        name = name[:-len('.exe')]
    return name.lower()


def get_running_processes() -> set[str]:
    """Return the normalized names of all currently running processes."""
    if os.name == 'nt':
        # /NH: no header row. CSV quotes names containing spaces or commas.
        result = run(['tasklist', '/NH', '/FO', 'CSV'])
        lines = [line for line in result.stdout if line.strip()]
        return {normalize_process_name(row[0])
                for row in csv.reader(lines) if row}
    # -ww: don't truncate long process names to the terminal width.
    result = run(['ps', '-A', '-ww', '-o', 'comm='])
    return {normalize_process_name(line)
            for line in result.stdout if line.strip()}


def check_no_blocking_processes(workspace_dir: str, ignore: bool) -> None:
    """Raise CommandError if a blocking process runs, or the config or the process list cannot be read."""
    if ignore:
        run_job('Checking for blocking processes',
                lambda: warn(f'Skipped ({IGNORE_FLAG})'))
        return

    names = get_blocking_processes(workspace_dir)
    if names:
        run_job('Checking for blocking processes',
                lambda: _check_running(names))


def _check_running(names: list[str]) -> Result[None]:
    try:
        running = get_running_processes()
    except (OSError, RunError) as error:
        raise CommandError(
            f'Could not list running processes: {error}') from error

    blocking = sorted(name for name in names
                      if normalize_process_name(name) in running)
    if not blocking:
        return ok('None running')
    raise attach(CommandError('Refusing to sync while these blocking processes are running. '
                              f'Close them and sync again, or pass {IGNORE_FLAG}'), Items('Running', blocking))
