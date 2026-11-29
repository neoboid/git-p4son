# p4d server options for a production-like seed

Research for #391, part of #388. Question: which p4d server options does a production-like seed need, and how are
they set on macOS and Windows?

Probed on macOS with `P4D/MACOSX12ARM64/2025.1/2810567` and the matching `p4`, against scratch server roots in rsh
mode (`P4PORT="rsh:p4d -r ROOT [-C0|-C1] -L log -J journal -i"`), with `P4CONFIG` set to a file name that doesn't
exist and `P4ENVIRO`, `P4TICKETS` and `P4TRUST` in the scratch directory. Every probe checked `p4 info`'s Server root
first. Windows was not probed: what is said about it below is documented only.

Each claim is marked **verified** (probed here, macOS) or **documented** (with its source).

## Answer in short

- **Case:** a p4d root created on macOS is case-insensitive with or without `-C1`, the same mode a Windows server has.
  The mode is fixed in the `db.*` files when the root is created, so no flag is needed on later starts, and a copied
  root keeps it. Starting a root with the other mode fails with `BTree Case Order Mismatch!`. The seed needs no case
  option on macOS or Windows; only a Linux seed would need `-C1` on its first start.
- **Unicode:** `p4d -xi` on a root switches it to unicode mode for good (it records the `unicode` setting). It
  changes the client side: `P4CHARSET` must be set (or left to `auto`), UTF-8 text without a BOM gets the `unicode`
  type, whose content is translated to each client's charset on sync. Whether the seed should be unicode depends on
  whether the production server is (`p4 -ztag info` shows `... unicode enabled`), a question for #392.
- **Others:** everything else a scenario would notice is in `db.config` (`p4 configure set` or `p4d -cset`), the
  typemap or the protections table, all inside the root, so a seed sets them once and every copy keeps them. The ones
  worth deciding per seed are `security` (production likely 3 or more; 4 is the default from 2026.1),
  `dm.user.noautocreate`, the typemap, and `submit.collision.check`. Group limits such as `MaxScanRows` are group
  specs, also in the root.

## Case handling

### The macOS default is already case-insensitive

- **Verified:** a fresh root started without `-C` reports `Case Handling: insensitive` (`caseHandling insensitive` in
  `-ztag`), the same as one started with `-C1`. `-C0` gives `sensitive`.
- **Documented:** `-C1` "Force[s] the service to operate in case-insensitive mode on a normally case-sensitive
  platform" ([p4d reference][p4d]). Linux p4d is "by default, case-sensitive", Windows p4d "ignores case differences
  in names" ([case sensitivity][case]). The Perforce knowledge base's macOS platform notes say the macOS server is
  case-insensitive, unlike other UNIX platforms ([platform notes, Apple][mac]).

So on macOS `-C1` is redundant, and harmless. On Windows there's no case option to give.

### The mode is recorded in the root, and a copy keeps it

**Verified**, each with `p4 -ztag info` or the first command's error:

| Root created with | Later started with | Result |
| --- | --- | --- |
| `-C1` | no flag | insensitive |
| no flag | `-C1` | insensitive |
| `-C0` | no flag | sensitive |
| `-C0` | `-C1` | `Database open error on db.config! BTree Case Order Mismatch! Check p4d -Cx flag usage.` |
| `-C1` | `-C0` | the same error |
| `-C1`, copied with `cp -R` | no flag, on the copy | insensitive, history and archives intact |
| `-C0`, copied with `cp -R` | no flag, on the copy | sensitive |

The mode is the sort order of the `db.*` B-trees, not a configurable: `p4 configure show` lists nothing for it. The
mismatch error is also documented for moving a root between platforms ([Windows to Linux][winlinux]).

A checkpoint does not carry the mode: restoring a checkpoint of an insensitive root with `p4d -C0 -jr` gave a
sensitive root (**verified**). That's the documented route for changing a server's case handling, and something the
seed must not do by accident.

### What a case-insensitive server does with case

**Verified** on an insensitive root (`ci`), compared with a sensitive one (`c0`), with `//depot/Dir/File.txt#1`
submitted:

| Operation | Insensitive | Sensitive |
| --- | --- | --- |
| `p4 add Dir/file.txt` | `//depot/Dir/File.txt - can't add existing file` | opened for add, a second file |
| `p4 move Dir/File.txt Dir/FILE.txt` | `can't move to an existing file` | moved |
| `p4 move Dir/File.txt DIR/File.txt` | `can't move to an existing file` | moved |
| `p4 files //depot/dir/FILE.TXT` | `//depot/Dir/File.txt#1` (the stored spelling) | `no such file(s)` |
| `p4 edit //depot/dir/FILE.TXT`, `p4 opened` | opened, as `//depot/Dir/File.txt` | `file(s) not on client` |
| `p4 delete` and `p4 add` in one change | `can't add (already opened for delete)` | both opened |
| `p4 add DIR/Other.txt` beside `Dir/` | opened as `//depot/DIR/Other.txt` | opened |
| delete, then re-add as `FILE.txt` in a later change | `#3 delete`, then `FILE.txt#4 add` | a new file `#1` |

So on an insensitive server:

- A case-only rename cannot be a `p4 move`, nor a delete and add in one change. It is an edit of the same file, which
  is what `_plan_moves` in `git_p4son/lib.py` does (`old.casefold() == new.casefold()`). The depot spelling only
  changes by a delete in one change and an add in a later one; after that, `p4 files -a` shows every revision,
  `#1` to `#4`, under the new spelling `FILE.txt`, and `fstat` of any spelling answers `//depot/Dir/FILE.txt`.
- The server keeps the spelling each file was first added with, folder by folder, so one folder can hold files
  spelled `Dir/` and `DIR/`. p4 answers with the stored spelling, not the one asked for, which is what
  `opened_lookup` in `git_p4son/perforce.py` handles.
- Case folding is ASCII only: on both a unicode and a plain insensitive root, adding `NÄME.txt` beside `näme.txt` gave
  a second file, while `NäME.txt` was refused (**verified**).
- With `submit.collision.check=1`, submitting `FOO.TXT/inner` beside a file `foo.txt` fails with `filename collides
  with an existing file`; without it the add was accepted (**verified**). The setting is described only as "Check
  file/directory collision on submit" (`p4 help configurables`).

**Documented, not verified:** that a Windows server behaves the same in each of these cases. The docs give the
modes, not a list of operations, so the table above is the macOS behaviour a seed would test against.

### What the seed should hold for git-p4son's case handling

From the code that handles case (`git_p4son/lib.py` `_plan_moves`, `git_p4son/perforce.py` `opened_lookup`,
`git_p4son/git.py` `case_only` and `case_only_ignored`, `git_p4son/jj.py` `leave_out_case_only_ignored`):

- a file whose depot spelling changed by a delete and a later add, for `sync` to meet;
- a folder spelled two ways (`Dir/` and `DIR/`) across files, so p4 answers in a spelling git doesn't use;
- a `.gitignore` pattern that matches a synced path only without case, for `case_only_ignored`;
- a local case-only rename to submit, which must come out as an edit.

## Unicode mode

**Verified:**

- `p4d -r ROOT -xi` prints `Server switched to Unicode mode.` and exits, on a fresh root or one with history. It sets
  `unicode = 1` in `db.config` (`p4d -cshow` shows `any: unicode = 1`), which a copy keeps. `p4 -ztag info` then has
  `... unicode enabled`.
- On a unicode server, `P4CHARSET=none` fails with `Unicode server permits only unicode enabled clients.`; `utf8` and
  `auto` work. On a plain server, `P4CHARSET=utf8` fails with `Unicode clients require a unicode enabled server.`
- With `P4CHARSET` unset, p4 2025.1 connects to both, and writes what it chose into `P4ENVIRO`, one entry per port:
  `P4_rsh:p4d -r ROOT ... -i_CHARSET=auto` for the unicode root, `..._CHARSET=none` for plain ones. So the harness
  must keep `P4ENVIRO` in the run's directory, or p4 writes these into the developer's `~/.p4enviro`. The current
  `P4CHARSET` page says an unset `P4CHARSET` fails against a unicode server ([P4CHARSET][charset]); `p4 help charset`
  instead says "a default charset will be chosen based on the client's platform and/or code page", which matches what
  2025.1 does.
- File types `p4 add` picks, same files on both:

  | File | Unicode server (`P4CHARSET=utf8`) | Plain server |
  | --- | --- | --- |
  | ASCII | `text` | `text` |
  | UTF-8, no BOM, non-ASCII | `unicode` | `text` |
  | UTF-8 with BOM | `utf8` | `utf8` |
  | UTF-16 with BOM | `utf16` | `utf16` |
  | Latin-1 byte `0xE9` | `text` | `text` |

- A `unicode` file's content is translated on sync to the client's `P4CHARSET`: `café` came back as `c3 a9` with
  `utf8`, with a BOM in front with `utf8-bom`, and as `e9` with `iso8859-1`. A workspace's bytes, which git commits,
  depend on the client's charset.

**Documented:** `-xi` "Irreversibly reconfigure[s] the P4 Server (and its metadata) to operate in Unicode mode"
([p4d reference][p4d]); `p4 help charset` adds that it "verifies that all existing metadata is valid UTF8". In
unicode mode "all non-file data (identifiers, descriptions, etc) and the content of files of type 'unicode' are
translated" between `P4CHARSET` and UTF-8 (`p4 help charset`).

git-p4son never sets `P4CHARSET` and reads p4's output as UTF-8 with `errors='replace'` (`git_p4son/common.py`), so
on a plain server non-UTF-8 bytes in names or descriptions, as Windows clients in a non-UTF-8 code page send, come
back as replacement characters. A seed that mimics a plain Windows server could hold such a name; that is
**not verified** here.

## Other server-wide settings

All of these live in the root, so the seed sets them once and every copy keeps them (**verified** for `security`,
`dm.user.noautocreate`, `auth.id`, `submit.collision.check`, the typemap and protections, by reading them back on a
copy).

- **`security`**, default 0, and 4 from 2026.1 ([levels][security]). At 3 every command needs a ticket from
  `p4 login` ([levels][security]); verified, a command without one fails with `Perforce password (P4PASSWD) invalid
  or unset.` Per seed: yes, matching production.
- **`dm.user.noautocreate`**, users are made on first use by default (verified at level 0). Decides whether a new
  `P4USER` just works; at `security=3` an unknown user gets `Password must be set before access can be granted.`
  (verified). Per seed: yes, as split-users scenarios add users.
- **The typemap** (`p4 typemap -i`), empty by default. Decides the type `p4 add` gives; verified, `binary+l` (shown
  as `*exclusive*`) for `....uasset`. Per seed: yes, from the production typemap (#392).
- **`submit.collision.check`**, off by default. Decides whether a file and a folder that differ only in case can both
  be submitted (above). Per seed: if production sets it.
- **Group limits** (`MaxScanRows`, `MaxResults` in a group spec), unlimited by default. Decide which `p4 changes`
  shapes fail, as in the maxscanrows fix for #203. Per seed: yes.
- **`filesys.binaryscan`, `filetype.maxtextsize`**: how `p4 add` tells text from binary. Per seed: only if production
  changed them.
- **`filesys.utf8bom`**, 1 by default (verified, `p4 configure show`): whether `utf8` files are written with a BOM.
  Per seed: only if production changed it.
- **`dm.info.hide`, `run.users.authorize`, `dm.keys.hide`**, off by default: fields missing from `p4 info`, `p4
  users` needing a login. Per seed: only if git-p4son reads them.
- **`net.parallel.*`**, off by default: parallel sync, which changes how an interrupted sync leaves its files. Per
  seed: maybe, for the interrupted-sync scenarios.

The descriptions are from `p4 help configurables` on 2025.1; `p4 configure set` writes them to `db.config`, and
`p4d -r ROOT "-cset name=value"` does it without a running server (`p4d -h`).

### Setting up a secure seed: the order matters

**Verified:** once `security=3` is set, a user without a password can run nothing, not even `p4 configure` or
`p4 typemap` (`Password must be set before access can be granted.`). So the builder makes its super user and
protections, sets every configurable and the typemap, sets `security`, then sets the password with `p4 passwd` and
logs in. Setting a password at level 0 first doesn't work either: from then on each command asks for a ticket.

Tickets for an rsh server are stored under `localhost:unknown` (verified, in `P4TICKETS`), the same key for every
root, so a ticket from the seed works on each copy. With `auth.id` set, the key becomes `localhost:<auth.id>`
instead, also the same on every copy. Either way, scenarios that run at the same time share one `P4TICKETS` entry
per user, so a scenario that logs out or changes a password would reach the others; give each scenario its own
`P4TICKETS`.

## Copying the seed

**Verified:**

- `cp -R` of a root that no p4d is running on gives a working server: case mode, configurables, typemap, history and
  archives (`p4 print` of a submitted file) all intact. For 200 files in 20 changes (2.5 MB) the copy took 0.10 s.
  In rsh mode each p4 command starts a p4d that exits when it's done, so between commands nothing holds the files.
- The client spec in the copy still has the seed's `Root:`; each scenario rewrites it or makes its own client.
- A checkpoint (`p4d -jd`, 0.07 s) restored into a new root (`p4d -jr`, 0.09 s) has the metadata but not the archive
  files: `p4 print` then fails with `Librarian checkout ... failed`. It also takes the case mode from the new root's
  start, not from the checkpoint.

**Documented:** "Checkpoints and journals archive only the P4 Server database files", the versioned files are
backed up separately, and the docs warn against copying `db.*` files with operating system tools on a running
server ([backup concepts][backup]). A copy of a root no p4d is running on avoids that.

So copying the whole root is the simpler and complete route; a checkpoint only helps if the seed must be rebuilt
with another case mode.

## Windows

**Documented only:** Windows p4d is case-insensitive ([case sensitivity][case]), so a seed built on Windows has the
same mode as one built on macOS without any flag. Whether `rsh:` ports and `-C1` behave there as on macOS, and
whether a root copied between the two platforms works, is not probed here; running p4d on Windows is #389.

## Sources

- [p4d]: https://help.perforce.com/helix-core/server-apps/p4sag/2025.2/Content/P4SAG/appendix.p4d.html
- [case]: https://help.perforce.com/helix-core/server-apps/p4sag/current/Content/P4SAG/case-sensitivity-and-platforms.html
- [mac]: https://portal.perforce.com/s/article/2999 (Perforce knowledge base, platform notes for Apple Macintosh)
- [winlinux]: https://portal.perforce.com/s/article/3080 (moving a server from Windows to Linux, case handling)
- [charset]: https://help.perforce.com/helix-core/server-apps/cmdref/current/Content/CmdRef/P4CHARSET.html
- [security]: https://help.perforce.com/helix-core/server-apps/p4sag/current/Content/P4SAG/security-levels.html
- [backup]: https://help.perforce.com/helix-core/server-apps/p4sag/current/Content/P4SAG/backup-recovery-concepts.html
- `p4 help charset`, `p4 help configurables` and `p4d -h` from p4/p4d 2025.1.

[p4d]: https://help.perforce.com/helix-core/server-apps/p4sag/2025.2/Content/P4SAG/appendix.p4d.html
[case]: https://help.perforce.com/helix-core/server-apps/p4sag/current/Content/P4SAG/case-sensitivity-and-platforms.html
[mac]: https://portal.perforce.com/s/article/2999
[winlinux]: https://portal.perforce.com/s/article/3080
[charset]: https://help.perforce.com/helix-core/server-apps/cmdref/current/Content/CmdRef/P4CHARSET.html
[security]: https://help.perforce.com/helix-core/server-apps/p4sag/current/Content/P4SAG/security-levels.html
[backup]: https://help.perforce.com/helix-core/server-apps/p4sag/current/Content/P4SAG/backup-recovery-concepts.html
