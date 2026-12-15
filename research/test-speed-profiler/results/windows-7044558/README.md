# Windows baseline, `main` at `7044558`

For [Measure the full suite on the developer's Windows machine](https://github.com/neoboid/git-p4son/issues/500).

Intel i9-11900H (8 cores, 16 threads), 64 GB, Windows 11 Pro, Python 3.11.6, git 2.56.0.windows.4, jj 0.47.1,
pytest 9.2.0, pytest-xdist 3.8.0. Defender excludes `%TEMP%`, `C:\Users\andreas\github.com`, `git.exe`, `jj.exe`,
`p4.exe` and `p4d.exe`.

- `junit.txt`, `junit.xml`: `python -m pytest tests/ -n auto --maxprocesses 8 -q --junitxml=...`, run 2 of 3.
- `spawns.txt`: `analyze.py` on a profiled run of the same command. The raw profile (19 MB) is not kept.
- `process-starts.txt`: 20 starts each of `git --version`, `jj --version` and `python -c pass` on an idle machine.
