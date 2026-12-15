# Test speed profiler

Tools for [Map: make the default unit test run 10x faster](https://github.com/neoboid/git-p4son/issues/499). This branch
is never merged.

- `prof/sitecustomize.py` records every subprocess a test run starts: program, arguments, milliseconds, the
  `git_p4son/` and `tests/` frames that started it, and the test, as JSON lines in `$SPAWN_PROFILE_DIR`, one file per
  process. It hooks `Popen.wait` and `Popen.poll`, so it works on macOS and Windows. Unset, it does nothing.
- `analyze.py PROFILE_DIR` sums the profile by program, by side (git-p4son or the tests), by test backend, by test
  file, by command, by git-p4son caller, and lists identical calls repeated within one test and the costliest tests.
  It leaves out the pytest-xdist workers.
- `junit.py RESULTS.xml` sums a `--junitxml` file by backend, by file, by jj twin (`C` against `COnJj`), and lists the
  slowest tests.

## Running them

Copy this folder out of the branch first, for example with
`git archive origin/research/test-speed-profiler research/test-speed-profiler | tar -x -C <dir>`, so the checkout under
test stays on the commit you measure. Then, from that checkout:

macOS:

```bash
P=<the copied research/test-speed-profiler folder>
OUT=<an empty output folder>
python -m pytest tests/ -n auto --maxprocesses 8 -q --junitxml=$OUT/junit.xml
SPAWN_PROFILE_DIR=$OUT/spawns PYTHONPATH=$P/prof:$PWD python -m pytest tests/ -n auto --maxprocesses 8 -q
python $P/junit.py $OUT/junit.xml
python $P/analyze.py $OUT/spawns
```

Windows (PowerShell):

```powershell
$P = '<the copied research\test-speed-profiler folder>'
$OUT = '<an empty output folder>'
python -m pytest tests/ -n auto --maxprocesses 8 -q --junitxml=$OUT\junit.xml
$env:SPAWN_PROFILE_DIR = "$OUT\spawns"; $env:PYTHONPATH = "$P\prof;$PWD"
python -m pytest tests/ -n auto --maxprocesses 8 -q
Remove-Item Env:SPAWN_PROFILE_DIR, Env:PYTHONPATH
python $P\junit.py $OUT\junit.xml
python $P\analyze.py $OUT\spawns
```

Time the wall clock from a run without the profiler: it adds a little to every process start. `PYTHONPATH` must hold
the checkout too, so the tests import its `git_p4son`.

## Checked

macOS, `main` at `7044558`: `junit.py` on the baseline run gives 2,148 tests run, 514 s summed, jj 360 s (70%), 253
twin pairs (git 70 s, jj 249 s). A profiled `tests/test_new.py` run gives 3,275 spawns, git 2,562 and jj 670. Not yet
run on Windows.
