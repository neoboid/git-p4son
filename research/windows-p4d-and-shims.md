# Running a scenario's p4d and shimming p4 on Windows

Research for issue #389 (map #388). Date: 2026-11-29.

Claims are marked **[docs]** (primary source, linked), **[source]** (read in the code named), **[observed]** (run on
macOS, commands below) or **[inferred]**. Nothing here was run on Windows: every Windows claim is [docs], [source]
or [inferred].

## Answer

- **rsh mode works on Windows, per Perforce's release notes, but is unverified here.** It was added as "UNIX ONLY" in
  98.2, but 2009.2 documents its Windows behaviour (the string after `rsh:` goes to `cmd.exe`) and 2010.2 fixes an rsh
  bug "on Windows". p4 DVCS personal servers (`p4 init`) write `P4PORT=rsh:p4d.exe -i -J off -r "..."` on Windows.
  Plan on rsh for both platforms, with a daemon on a free port as the fallback, both behind one harness function.
- **Cost on macOS:** about 43 ms per p4 command over rsh against about 25 ms against a running daemon; a daemon is
  ready in about 36 ms and stops in about 27 ms. Windows process start is slower, and rsh there also starts `cmd.exe`
  per command, so expect the gap to be wider; measure it first thing on Windows.
- **Locks:** an rsh p4d lives only for one command, so nothing holds the copied root between commands. A daemon must
  be stopped (`p4 admin stop`, then wait for it to exit) before the temp dir is removed, as Windows refuses to delete
  open files. Read-only files (synced workspace files, git objects) also block a plain delete on Windows; pytest's
  `tmp_path` and `tempfile.TemporaryDirectory` already reset the permission and retry.
- **PATH shims:** with `shell=False`, Python hands `p4` to `CreateProcess`, which appends `.exe` and searches for
  `p4.exe` only. A `p4.cmd` or `p4.bat` shim is never found. The shim on Windows must be an `.exe`: a pip console
  script launcher (`p4.exe`, built by installing a tiny package with a `p4` entry point) is the cheap way, and runs
  the same Python shim script as on macOS. No Python version changes this: 3.12 only changed lookup for
  `shell=True` and in `shutil.which`.

## rsh mode

### What Perforce documents

- [docs] Release notes, 98.2, "Directly Invoking p4d": "UNIX ONLY. The p4 client program can now directly invoke the
  p4d server program by setting P4PORT to "rsh:p4d -ir _root_". The "rsh:" instructs the client to run the program
  following the :, and the -i flag makes p4d run once with its stdin/stdout as the communications pipe."
  ([relnotes.txt](https://help.perforce.com/helix-core/release-notes/current/relnotes.txt))
- [docs] Same file, 2009.2 (#209865): "P4PORT=rsh: can now handle quoting of spaces on UNIX. Use double quotes. [...]
  Note that, on Windows, the whole string (after the rsh:) is passed to cmd.exe for handling, and must obey cmd.exe's
  quoting rules."
- [docs] Same file, 2010.2 (#280361): "'p4 -p "rsh:p4d -i -r ." passwd < password.txt' now works properly on Windows."
- [docs] Same file, 2022.1 (#2225097): "Under specific conditions, the server could have written log output to STDOUT
  while using the RSH protocol. This has been fixed." So rsh is still maintained, and `-L <file>` matters.
- [docs] The current p4d reference still says `-i` is "Run from `inetd` on UNIX" and lists `-r`, `-J` (`-J off`
  disables journaling), `-L` and `-p`; on Windows the executable is `p4d.exe`
  ([p4d reference](https://help.perforce.com/helix-core/server-apps/p4sag/current/Content/P4SAG/appendix.p4d.html)).
  The current P4PORT page lists only the `tcp*` and `ssl*` prefixes and does not mention `rsh:`
  ([P4PORT](https://help.perforce.com/helix-core/server-apps/cmdref/current/Content/CmdRef/P4PORT.html)). The admin
  guide does not document rsh; the release notes are the only first-party description found.
- Secondary, not first-party: an issue on a VS Code extension quotes the P4PORT that `p4 init` writes, on Windows
  `rsh:p4d.exe -i -J off -r "$configdir\.p4root"` and on Linux and macOS
  `rsh:/bin/sh -c "umask 077 && exec p4d -i -J off -r '$configdir/.p4root'"`
  ([stef-levesque/vscode-perforce#169](https://github.com/stef-levesque/vscode-perforce/issues/169)). DVCS is a
  supported Windows feature, which is the strongest sign rsh works there.

### What that means on Windows [inferred]

- Each p4 command starts `cmd.exe`, which starts `p4d.exe`. So `p4d.exe` must be on PATH (or named by full path),
  and the root must be quoted for `cmd.exe`: double quotes around the path, and no `%`, `^`, `&`, `|`, `<`, `>` in
  the scenario's temp path, as `cmd.exe` would act on them. A user name or temp dir with a space is fine when
  quoted.
- When git-p4son or a shim kills `p4` with `TerminateProcess`, `cmd.exe` and `p4d.exe` are not in a job with it, so
  they are not killed with it. p4d should exit when its pipe breaks, as it does on macOS (below), but that is
  unverified. The harness should check for, and kill, any `p4d.exe` whose command line names the scenario's root
  before it removes the temp dir (for example with PowerShell's `Get-CimInstance Win32_Process`).

### Observed on macOS

Setup: `p4 -V` and `p4d -V` are `2025.1/2810567`, macOS on arm64. Every command ran with
`P4CONFIG=.p4config-none`, `P4ENVIRO` and `P4TICKETS` in the scratch dir, and `p4 info` showed the scratch
`Server root` before anything wrote. Depot: 200 files in change 1, then 20 changes editing one file each.

- [observed] `P4PORT="rsh:p4d -r <root> -i -J off -L <root>/../log"` works with no daemon and no port: `p4 info` shows
  `Server address: unknown`, `Server uptime: 00:00:00`.
- [observed] A root with a space works with double quotes:
  `P4PORT="rsh:p4d -r \"<dir>/sp ace/root\" -i -J off -L \"<dir>/sp ace/log\""`.
- [observed] After each command no rsh p4d is left running, and `lsof +D <root>` shows nothing open. Killing `p4` with
  SIGKILL 30 ms into a 200-file `sync -f` left no p4d behind, and the next `p4 sync` finished the sync.
- [observed] Mean wall time per command over `subprocess.run`, 20 runs each:

  | Command                         | rsh   | daemon (tcp) |
  | ------------------------------- | ----- | ------------ |
  | `p4 info`                       | 43 ms | 27 ms        |
  | `p4 changes -m1`                | 43 ms | 23 ms        |
  | `p4 fstat //...` (200 files)    | 44 ms | 26 ms        |
  | `p4 sync -f` twice (200 files)  | 137 ms | 96 ms        |

  So rsh costs about 20 ms per command over a daemon, which is p4d's start-up. A scenario running 50 p4 commands pays
  about 1 s for rsh.

## The daemon fallback

- [observed] `p4d -r <root> -p localhost:<port> -J off -L <log>` in the foreground (started with `Popen`, no `-d`) is
  ready in about 36 ms (polling `p4 -p localhost:<port> info` every 10 ms), and `p4 -p localhost:<port> admin stop`
  stops it in about 27 ms, exit code 0. `admin stop` needs super access, which every user has while the protections
  table is empty; a seed with protections must give the harness's user super.
- [observed] `-p localhost:0` makes p4d listen on an ephemeral port (lsof showed `127.0.0.1:55370`), but p4d prints
  only "Perforce Server starting..." and its log names `localhost:0`, so the harness cannot learn the port. Instead,
  bind a socket to port 0, read the port, close it and pass it to p4d, retrying on a clash. Between the close and
  p4d's bind another process can take the port, so check that the started p4d is still running.
- [observed] While idle, the macOS daemon had no `db.*` file open (`lsof -p`); its per-connection children open them.
  [inferred] Windows p4d is threaded rather than forking, so it may keep `db.*` files open while running; either way
  it must have exited before the root is deleted.
- [docs] `DeleteFile` "fails if an application attempts to delete a file that has other handles open for normal I/O
  [...] (FILE_SHARE_DELETE must have been specified when other handles were opened)", and fails with
  `ERROR_ACCESS_DENIED` on a read-only file
  ([DeleteFileW](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-deletefilew)).
- [source] `tempfile.TemporaryDirectory._rmtree` resets permissions and retries on `PermissionError` (CPython 3.13
  `Lib/tempfile.py`). [observed] Synced workspace files are read-only (`-r--r--r--`), as are git's objects, so a
  harness that deletes with a plain `shutil.rmtree` needs an `onexc` that clears the read-only bit.

## PATH shims

### How git-p4son starts p4

- [source] `git_p4son/perforce.py` builds commands from `_P4 = ['p4', '-L', 'en']`, and `git_p4son/common.py` runs
  them with `subprocess.run` / `subprocess.Popen`, a list, no `shell=True`, no `executable`, and
  `env={**os.environ, 'PWD': ...}`.
- [source] CPython 3.13 `Lib/subprocess.py`, Windows `_execute_child`: with `shell=False` it passes `executable`
  (`None`) and the `list2cmdline` string straight to `_winapi.CreateProcess`; only the `shell=True` branch looks up
  `ComSpec`.
- [docs] Python: "For Windows, see the documentation of the lpApplicationName and lpCommandLine parameters of WinAPI
  CreateProcess, and note that when resolving or searching for the executable path with shell=False, cwd does not
  override the current working directory and env cannot override the PATH environment variable." So the PATH that
  counts is git-p4son's own, which the harness sets when it starts `git p4son`. "Changed in version 3.12: Changed
  Windows shell search order for shell=True." Nothing changed for `shell=False`
  ([subprocess](https://docs.python.org/3/library/subprocess.html)).
- [docs] Python: "On Windows, batch files (*.bat or *.cmd) may be launched by the operating system in a system shell"
  and "You do not need shell=True to run a batch file", which applies only when the name includes the extension.

### Which file CreateProcess picks

- [docs] `lpCommandLine` with `lpApplicationName` NULL: "If the file name does not contain an extension, .exe is
  appended. [...] If the file name does not contain a directory path, the system searches for the executable file in
  the following sequence: 1. The directory from which the application loaded. 2. The current directory for the parent
  process. 3. The 32-bit Windows system directory. [...] 5. The Windows directory. 6. The directories that are listed
  in the PATH environment variable." It does not use `PATHEXT`
  ([CreateProcessW](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-createprocessw)).
- So `p4` resolves to `p4.exe` only: a `p4.cmd`, `p4.bat` or extensionless `p4` script on PATH is skipped.
- [inferred] Steps 1 to 5 come before PATH: the directory of git-p4son's `python.exe` (the venv's or the base
  install's), git-p4son's current directory (the scenario's workspace), and the Windows directories. None of them
  normally holds a `p4.exe` (Perforce installs into `Program Files\Perforce`), so a shim directory first on PATH wins.
  The harness can check this up front: no `p4.exe` in those places.
- [docs] `shutil.which` does use `PATHEXT`, so it can find `p4.cmd` where `CreateProcess` would not; don't use it to
  predict what git-p4son runs ([shutil.which](https://docs.python.org/3/library/shutil.html#shutil.which); 3.12 also
  changed its current-directory and `PATHEXT` handling).

### A shim that is an .exe on Windows

- [source] pip's console script launchers (vendored distlib, `scripts.py` `_write_script`) are
  `launcher + shebang + zip_data`, written as `<name>.exe`: a stub exe, the absolute path of the Python to run, and
  the script zipped as `__main__.py`. The exe is self-contained, so it can be copied into a shim directory.
- So the harness builds the shim once per run: a tiny package with `[project.scripts] p4 = "p4shim:main"`, installed
  into a venv of its own (or the run's venv), gives `Scripts\p4.exe`; copy it to the shim directory. On macOS the same
  `p4shim` runs as a plain executable script named `p4`.
- [source] The launcher (distlib `PC/launcher.c`, `run_child`) starts Python in a job object with
  `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, ignores Ctrl-C and Ctrl-Break itself (its console handler returns TRUE),
  waits, and exits with Python's exit code. [inferred] So:
  - git-p4son's `process.kill()` (`TerminateProcess` on the launcher) also kills the shim's Python and the real
    `p4.exe` it started, as they are in the job. On macOS, killing the shim leaves a real `p4` child running unless
    the shim `exec`s it, as below.
  - git-p4son's Ctrl-Break to the process group (`CREATE_NEW_PROCESS_GROUP` in `common.py`) reaches the launcher,
    the shim's Python and the real `p4.exe`, which share the console and group; the launcher ignores it and the
    others act on it.
  - Exit codes pass through, so an injected failure looks like p4's.
- [inferred] For rsh, the real `p4.exe` still starts `cmd.exe` and `p4d.exe` itself, so the shim never sees p4d.

### The shim's behaviour, on both platforms

The shim counts its own invocations per p4 command in a file in the scenario's dir and acts on the Nth one, as the
scenario's plan says. git-p4son passes `os.environ` on to p4, so the plan travels in environment variables set when
the harness starts `git p4son`. A sketch, verified on macOS:

```python
real = os.environ['P4SHIM_REAL']          # absolute path of the real p4, found by the harness without the shim dir
args = sys.argv[1:]
cmd = next((a for a in args if not a.startswith('-')), None)   # 'sync' in 'p4 -L en sync ...'
plan = os.environ.get('P4SHIM_PLAN', '')  # e.g. 'sync:2:fail', 'sync:1:stall', 'sync:1:kill', 'sync:1:after=5'
if plan and cmd == plan.split(':')[0]:
    _, nth, action = plan.split(':')
    counter = os.environ['P4SHIM_COUNTER']
    n = int(open(counter).read()) + 1 if os.path.exists(counter) else 1
    open(counter, 'w').write(str(n))
    if n == int(nth):
        if action == 'fail':
            sys.stderr.write('shim: injected failure\n'); sys.exit(1)
        if action == 'stall':
            time.sleep(3600)
        if action == 'kill':
            os.kill(os.getpid(), signal.SIGKILL if hasattr(signal, 'SIGKILL') else signal.SIGTERM)
        if action.startswith('after='):        # pass N lines of the real sync through, then kill it
            limit = int(action.split('=')[1])
            p = subprocess.Popen([real, *args], stdout=subprocess.PIPE, text=True)
            for i, line in enumerate(p.stdout, 1):
                sys.stdout.write(line); sys.stdout.flush()
                if i == limit:
                    p.kill(); p.wait(); os._exit(137)
            sys.exit(p.wait())
if os.name == 'nt':
    sys.exit(subprocess.call([real, *args]))
os.execv(real, [real, *args])
```

- [observed] With the shim first on PATH and rsh P4PORT: no plan passed `p4 sync` through (exit 0, 20 lines);
  `sync:2:fail` failed the second sync (exit 1, the shim's stderr); `sync:1:stall` hung until the caller's timeout;
  `sync:1:kill` exited -9; `sync:1:after=5` printed 5 lines and exited 137.
- [observed] A pass-through costs about 45 ms per p4 command on macOS (`p4 info`: 46 ms direct, 91 ms through the
  shim), which is Python's start-up. Scenarios that need no fault can leave the shim off PATH.
- [docs] On Windows `os.kill(pid, sig)` with anything but `CTRL_C_EVENT` or `CTRL_BREAK_EVENT` calls
  `TerminateProcess` with `sig` as the exit code, and `SIGKILL` does not exist there, so "kill" exits with code 15
  (`SIGTERM`) rather than by a signal ([os.kill](https://docs.python.org/3/library/os.html#os.kill)).
- [inferred] "after N files" counts p4's output lines, which only approximates files written: p4 prints a line per
  file as it goes, but the file may not be complete when its line arrives (see `research/p4-interrupted-sync.md` on
  branch `research/p4-interrupted-sync` for what an interrupted sync leaves).

## To verify on Windows first

1. `P4PORT=rsh:p4d.exe -r "<root>" -i -J off -L "<log>"` with `p4 info`, from a temp dir under the user's profile.
2. Per-command cost of rsh against a daemon on a free port, as in the table above.
3. Kill `p4.exe` mid-sync over rsh: does `p4d.exe` exit, and can the root be deleted right after?
4. Stop a daemon with `p4 admin stop`, wait, and delete the root at once.
5. A `p4.exe` pip launcher shim first on PATH: `git p4son sync` runs it; `kill` and Ctrl-Break reach the real p4.
