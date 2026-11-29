# Keeping a scenario's p4 away from real servers

Research for issue #390 (map #388). Date: 2026-11-29.

Sources are marked **[observed]** (experiment against a scratch server on macOS, commands given), **[docs]**
(Perforce documentation or `p4 help`, source given) or **[inferred]**. Nothing here was run on Windows: every Windows
statement is **[docs]** or **[inferred]**.

## Answer

The harness sets these in the environment of every `p4` and `git p4son` it starts, with a scenario directory `<sd>`:

| Variable | Value | Why |
| --- | --- | --- |
| `P4PORT` | `rsh:p4d -r <sd>/root -L log -J off -i` | The scenario's own server, no TCP port at all |
| `P4USER` | the scenario's user | |
| `P4CLIENT` | the scenario's client | |
| `P4CONFIG` | a name no file has, like `.p4config-scenario-absent` | A found P4CONFIG file beats the environment |
| `P4ENVIRO` | `<sd>/p4enviro` | Shuts out `~/.p4enviro`, and p4 writes into this file |
| `P4TICKETS` | `<sd>/p4tickets` | Keeps `p4 login` off the real tickets file |
| `P4TRUST` | `<sd>/p4trust` | Keeps `p4 trust` off the real trust file |
| `P4ALIASES` | `<sd>/p4aliases` (no such file) | Aliases can redefine built-in commands, `info` included |

Setting `HOME` (and `USERPROFILE` on Windows) to a scenario directory as well is a cheap second fence for every
default path under the home directory, but the table does not rely on it.

On Windows the documentation says an environment variable beats the same variable in the registry (`HKCU`, set by `p4
set`, and `HKLM`, set by `p4 set -s`), so the table holds against registry values for the variables it names.
Registry values for variables it does not name still apply. That is unverified here.

The check, run with the scenario's environment and from the scenario workspace (the directory git-p4son will run in),
before anything writes:

1. `p4 set -q P4PORT` prints exactly `P4PORT=<the harness's rsh string>`. This is the call git-p4son itself makes
   (`get_p4_port` in `git_p4son/perforce.py`), and it shows a value from a P4CONFIG file when one wins.
2. `p4 -ztag info` reports `... serverRoot <sd>/root`, compared as the exact string the harness put after `-r`.
3. Optionally, on Windows, `p4 set` (with sources) is scanned for lines marked `(set)` or `(set -s)`: these are
   registry values the environment did not override. The harness either pins those variables too or refuses to run.

## How git-p4son runs p4

- **[observed in code]** Every call goes through `_P4 = ['p4', '-L', 'en']` in `git_p4son/perforce.py`. The only
  global options added are `-ztag`, `-x -` and `-b 2`. git-p4son never passes `-p`, `-u`, `-c` (as a global option),
  `-P` or `-d`, so the server, user and client come from p4's own settings chain, exactly as for the harness's `p4`.
- **[observed in code]** `_command_env` in `git_p4son/common.py` passes `os.environ` through, adding only
  `PWD=<abspath(cwd)>`. So every p4 call inherits the scenario environment, and p4 searches for P4CONFIG files from the
  command's working directory (see PWD below). Hooks, review tools and sync targets inherit the same environment.
- **[observed in code]** `jj p4son` runs `git-p4son` through `jj util exec`, which inherits jj's environment.

## Where p4 reads settings, and which wins

### What the documentation says

**[docs]** `p4 help set` (p4 2025.1): "Registry/P4ENVIRO variable entries can be overridden by environment variables
and (in some cases) flags on the command line." P4CONFIG settings "have higher precedence than environment/registry
variables, but lower precedence than command line flags."

**[docs]** [Configuration parameter precedence](https://help.perforce.com/helix-core/server-apps/p4sag/current/Content/P4SAG/config-param-precedence.html)
(P4 Server Administration 2026.2), highest first:

1. Command-line flags.
2. (p4d only) configurables set by `p4 configure`.
3. The P4CONFIG file, if `P4CONFIG` is set.
4. User environment variables.
5. System environment variables.
6. Windows user registry or macOS user preferences, set by `p4 set`.
7. Windows system registry or macOS system preferences, set by `p4 set -s`.

**[docs]** The [p4 set](https://help.perforce.com/helix-core/server-apps/cmdref/current/Content/CmdRef/p4_set.html)
reference (current) lists P4ENVIRO *above* the environment ("P4CONFIG overrides P4ENVIRO, and so on"). That
contradicts `p4 help set`; the probe below shows the environment wins.

**[docs]** On Windows, `p4 set` stores values in the `P4ENVIRO` file if `P4ENVIRO` is set, otherwise in the registry:
`HKEY_CURRENT_USER` without `-s`, `HKEY_LOCAL_MACHINE` with `-s` (administrator only), and per-service with `-S`
([p4 set](https://help.perforce.com/helix-core/server-apps/cmdref/current/Content/CmdRef/p4_set.html),
[p4 set, 16.2](https://www.perforce.com/manuals/v16.2/cmdref/p4_set.html): "Environment variables with the same names
have precedence"). The user registry overrides the system registry
([Using the Windows registry](https://help.perforce.com/helix-core/server-apps/p4guide/current/Content/P4Guide/configuration.process.registry.html)).

**[docs]** [P4ENVIRO](https://help.perforce.com/helix-core/server-apps/cmdref/current/Content/CmdRef/P4ENVIRO.html):
default `$HOME/.p4enviro` on POSIX, "None" on Windows and macOS. The macOS part is wrong, see below. P4ENVIRO cannot
be set in a P4CONFIG file.

**[docs]** [P4CONFIG](https://help.perforce.com/helix-core/server-apps/cmdref/current/Content/CmdRef/P4CONFIG.html):
not set by default. "The current working directory (returned by PWD) and its parents are searched for the file." A
file nearer the directory wins over one in a parent, per variable. Nothing is said about a name no file has.

**[docs]** Default file locations: [P4TICKETS](https://help.perforce.com/helix-core/server-apps/cmdref/current/Content/CmdRef/P4TICKETS.html)
`$HOME/.p4tickets`, `%USERPROFILE%\p4tickets.txt`;
[P4TRUST](https://help.perforce.com/helix-core/server-apps/cmdref/current/Content/CmdRef/P4TRUST.html)
`$HOME/.p4trust`, `%USERPROFILE%\p4trust.txt`; aliases (`p4 help aliases`) `~/.p4aliases`,
`%USERPROFILE%\p4aliases.txt`, overridden by `P4ALIASES`.

**[docs]** `p4 help environment` lists the client variables: P4ALIASES, P4ALTSYNC, P4CHARSET, P4COMMANDCHARSET,
P4CLIENT, P4CLIENTPATH, P4CONFIG, P4DIFF, P4DIFFUNICODE, P4EDITOR, P4ENVIRO, P4EXTENSIONS, P4HOST, P4IGNORE,
P4LANGUAGE, P4LOGINSSO, P4MERGE, P4MERGEUNICODE, P4PAGER, P4PASSWD, P4PORT, P4SSLDIR, P4TICKETS, P4TRUST, P4USER, PWD,
TMP/TEMP. Server variables are "not searched for in configuration or environment files".

### What the probes show (macOS)

Setup: `p4` and `p4d` `2025.1/2810567`, macOS on arm64. A scratch directory `$S` with `root/`, `home/`, `ws/sub/`.
Each probe sourced this environment, starting from a shell where the developer's own settings are
`P4CONFIG=.p4config` in the environment and `~/.p4config` names a real server:

```sh
unset P4CONFIG P4PORT P4USER P4CLIENT P4CHARSET P4ENVIRO P4TICKETS P4TRUST P4ALIASES P4PASSWD
export HOME=$S/home
export P4PORT="rsh:p4d -r $S/root -L log -J off -i"
export P4USER=tester P4CLIENT=ws
export P4CONFIG=.p4config-scenario-absent
export P4ENVIRO=$S/home/p4enviro P4TICKETS=$S/home/p4tickets P4TRUST=$S/home/p4trust P4ALIASES=$S/home/p4aliases
```

Precedence probes used `p4 set VAR...` from `$S/ws/sub`, which reads settings without contacting a server. Dummy
ports were `localhost:1`, `localhost:2` and `localhost:9`, where nothing listens.

- **[observed] Baseline.** `p4 -ztag info` prints `... serverRoot $S/root` and `... serverAddress unknown`. `p4 set`
  shows the environment values with no source marker, and `P4CONFIG=.p4config-scenario-absent (config 'noconfig')`.
- **[observed] Environment beats P4ENVIRO.** With `P4PORT=localhost:1` and `P4USER=fromenviro` in the P4ENVIRO file,
  `p4 set` shows the environment's rsh port and `tester`. A variable only in the file comes through:
  `P4CHARSET=utf8 (enviro)`. This settles the documentation's contradiction in favour of `p4 help set`.
- **[observed] A P4CONFIG file beats the environment.** With `P4CONFIG=.p4config` and `$S/ws/.p4config` holding
  `P4PORT=localhost:2`, run from `$S/ws/sub`: `P4PORT=localhost:2 (config '$S/ws/.p4config')`, over the environment's
  rsh port. A file in `ws/sub` too merges with it per variable, the nearer one winning.
- **[observed] P4CONFIG itself is read from P4ENVIRO.** With `P4CONFIG` unset in the environment and
  `P4CONFIG=.p4config` in the P4ENVIRO file, the `.p4config` files are found and win again. So `P4CONFIG` has to be
  set in the environment, not just left out.
- **[observed] An empty `P4CONFIG=`** in the environment also gives `(config 'noconfig')` on macOS. It is not
  recommended: **[inferred]** a Windows environment cannot reliably hold an empty value (setting a variable to empty
  removes it in the C runtime), which would fall back to the registry's `P4CONFIG`.
- **[observed] The search follows `PWD`, not the process directory.** From `$S/other` (no config file) with
  `PWD=$S/ws/sub`, the `ws` config files are used. git-p4son sets `PWD` to each command's directory, so its p4 calls
  search from the scenario workspace upwards. `p4 -d DIR` does the same.
- **[observed] A command-line flag beats a P4CONFIG file.** With the `localhost:2` config file in place, `p4 -p
  "$P4PORT" -ztag info` reaches the scratch server, and plain `p4 -ztag info` fails with `TCP connect to localhost:2
  failed.` Note that `p4 -p X set P4PORT` still prints the config file's value: `p4 set` does not reflect flags.
- **[observed] macOS reads `$HOME/.p4enviro` by default**, contrary to the P4ENVIRO page's "None": with `P4ENVIRO`
  unset, values in `$S/home/.p4enviro` show as `(enviro)`. `p4 set VAR=value` on macOS writes to the P4ENVIRO file
  (`P4EDITOR=written (enviro)`), not to macOS preferences.
- **[observed] p4 writes into the P4ENVIRO file on its own.** After a plain `p4 info` against the scratch server, an
  empty P4ENVIRO file holds `P4_rsh:p4d -r $S/root -L log -J off -i_CHARSET=none`. With `P4ENVIRO` unset it was
  written to `$HOME/.p4enviro`. Without a scenario P4ENVIRO, every scenario would add a line to the developer's
  `~/.p4enviro`. The developer's real file has such a line for their own server. **[inferred]** On Windows, with no
  P4ENVIRO, this line would go to the `HKCU` registry, where `p4 set` writes.
- **[observed] Aliases shadow built-in commands.** With `info = set P4PORT` in the `P4ALIASES` file,
  `p4 -L en -ztag info` (git-p4son's form) prints `P4PORT=...` instead of the server info. The same happens with
  `P4ALIASES` unset and the alias in `$HOME/.p4aliases`. A developer's aliases file could thus rewrite any p4 command
  git-p4son runs, so `P4ALIASES` must point at a file that does not exist.
- **[observed] `serverRoot` is the `-r` string as given.** With `-r /tmp/...` (a symlink to `/private/tmp` on macOS),
  `p4 info` reports `/tmp/...`, not the resolved path. Compare against the string the harness built, or resolve both.
- **[observed] Charset.** `P4CHARSET=utf8` and `P4CHARSET=none` both work against the non-unicode scratch server with
  this client; `P4PASSWD=dummy` does not disturb a server with no security. Neither needs pinning to connect.
- **[observed] `p4d -xD`** sets a server ID offline on a fresh root (`p4d -r ROOT -xD ID`), and `p4 -ztag info` then
  shows `... ServerID ID`; it refuses on a root that already has one. A per-scenario ID would need setting before
  the seed is copied, so all copies share it. The server root check is enough.

## Windows

All of this is documented or inferred, none of it verified:

- **[docs]** Environment variables beat both registry hives, and a P4CONFIG file beats the environment, the same
  order as on macOS. So the table holds against `p4 set` values in `HKCU` and `HKLM` for the variables it names,
  including `P4CONFIG` and `P4ENVIRO` themselves.
- **[docs]** With `P4ENVIRO` set, `p4 set` writes to that file instead of the registry. **[inferred]** The automatic
  `P4_<port>_CHARSET` line then goes there too, so scenarios leave the registry untouched.
- **[inferred]** Registry values for variables the table does not name still apply, for example `P4CHARSET`,
  `P4PASSWD`, `P4HOST`, `P4IGNORE`, `P4EDITOR`, `P4DIFF`, `P4MERGE`, `P4LOGINSSO`, `P4ALTSYNC` and `P4EXTENSIONS`.
  None of them names a server, but `P4IGNORE` changes what `p4 add` accepts and `P4ALTSYNC`, `P4LOGINSSO` and
  `P4EXTENSIONS` run programs. The `p4 set` scan in the check finds them, marked `(set)` or `(set -s)`.
- **[inferred]** `%TEMP%` is under `%USERPROFILE%` by default, and the P4CONFIG search walks every parent, so a
  scenario directory in `%TEMP%` with `P4CONFIG=.p4config` would pick up `%USERPROFILE%\.p4config` if there is one.
  The absent-name `P4CONFIG` covers this; on macOS `$TMPDIR` is under `/var/folders`, outside the home directory.
- **[docs]** `P4TICKETS`, `P4TRUST` and `P4ALIASES` default to `%USERPROFILE%\p4tickets.txt`, `p4trust.txt` and
  `p4aliases.txt`; the table moves all three.

To verify on Windows: put `P4PORT`, `P4CONFIG` and `P4ENVIRO` in `HKCU` with `p4 set` (and in `HKLM` with `p4 set -s`
as administrator), run the harness environment, and confirm `p4 set` shows the environment's values without a source
marker and that `p4 -ztag info` reports the scenario's root.
