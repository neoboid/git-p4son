"""Tests for the jj p4son completion hooks in git_p4son/completions, run in each shell against jj's own completion."""

import os
import shlex
import subprocess
import sys
import unittest
from importlib.resources import files

from git_p4son import jj
from git_p4son.toml_writer import format_key
from tests.helpers import isolate_jj, requires, requires_jj, WorkspaceTestCase

COMPLETIONS = str(files('git_p4son') / 'completions')
CANDIDATES = ['sync\tSync the git repository with Perforce',
              'sync-split-users\tShow or edit the split users']
# jj aliases that run git-p4son under other names, in the forms init writes and by hand, and ones that don't.
# p4.son and åp aren't bare TOML keys, so jj must be asked for them quoted.
RUN_GIT_P4SON = ('p4', 'gp', 'win', 'literal',
                 'tight', 'lines', 'p4.son', '\u00e5p')
RENAMED = {'p4': f'{{ definition = {jj._P4SON_ALIAS}, doc = "Run git-p4son" }}',
           'gp': '["util", "exec", "--", "git", "p4son"]',
           'win': '["util", "exec", "--", "C:\\\\Tools\\\\git-p4son.exe"]',
           'literal': "['util', 'exec', '--', 'C:\\Tools\\git-p4son.exe']",
           'tight': '["util","exec","--","git-p4son"]',
           'lines': '[\n  "util",\n  "exec",\n  "--",\n  "git-p4son",\n]',
           'p4.son': '["util", "exec", "--", "git-p4son"]',
           '\u00e5p': '["util", "exec", "--", "git-p4son"]',
           'gs': '["util", "exec", "--", "git-p4son", "sync"]',
           'l': '["log", "-r", "all()"]'}


class HookTestCase(WorkspaceTestCase):
    """A stub git-p4son on PATH that logs the words it is asked to complete and prints CANDIDATES, and jj with no
    aliases unless a test adds them with jj_aliases."""

    def setUp(self):
        super().setUp()
        isolate_jj(self, self.ws)
        self.bin = os.path.join(self.ws, 'bin')
        os.makedirs(self.bin)
        self.log = os.path.join(self.ws, 'stub.log')
        candidates = self.write_file('candidates.txt', ''.join(
            f'{line}\n' for line in CANDIDATES))
        if sys.platform == 'win32':
            self.write_file(os.path.join('bin', 'git-p4son.cmd'),
                            f'@echo off\r\necho %*>>"{self.log}"\r\ntype "{candidates}"\r\n')
        else:
            stub = self.write_file(os.path.join('bin', 'git-p4son'),
                                   f'#!/bin/sh\nprintf \'%s\\n\' "$*" >> {shlex.quote(self.log)}\n'
                                   f'cat {shlex.quote(candidates)}\n')
            os.chmod(stub, 0o755)
        self.env = {**os.environ, 'PATH': self.bin +
                    os.pathsep + os.environ['PATH']}

    def jj_aliases(self, **aliases):
        """Give jj's user config these aliases, each a definition as TOML."""
        with open(os.environ['JJ_CONFIG'], 'w', encoding='utf-8') as f:
            f.write(
                '[aliases]\n' + ''.join(f'{format_key(name)} = {definition}\n' for name, definition in aliases.items()))

    def run_shell(self, command):
        """Run command, a list, in the workspace with the stub first on PATH; returns its UTF-8 output lines."""
        result = subprocess.run(command, cwd=self.ws,
                                env=self.env, capture_output=True, encoding='utf-8', errors='replace')
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def asked(self):
        """The words the stub was asked to complete, one line per call."""
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [line.rstrip() for line in f]


@unittest.skipIf(sys.platform == 'win32', 'the bash hook is tested on POSIX')
@requires('bash')
@requires_jj
class TestBashHook(HookTestCase):
    SETUPS = {'dynamic': 'eval "$(COMPLETE=bash jj)"',
              'static': 'eval "$(jj util completion bash)"'}

    def complete(self, *words, setup='dynamic', sourced=1):
        """Complete words, the last under the cursor, through jj's registered completer; returns COMPREPLY."""
        hook = shlex.quote(os.path.join(COMPLETIONS, 'git-p4son-jj.bash'))
        script = '\n'.join([
            self.SETUPS[setup], *[f'source {hook}'] * sourced,
            f'COMP_WORDS=({" ".join(shlex.quote(word) for word in words)})',
            f'COMP_CWORD={len(words) - 1}',
            'completer=$(complete -p jj | sed -E "s/.* -F ([^ ]+) .*/\\1/")',
            '"$completer" jj "${COMP_WORDS[COMP_CWORD]}" "${COMP_WORDS[COMP_CWORD-1]}"',
            'printf "%s\\n" "${COMPREPLY[@]}"'])
        return self.run_shell(['bash', '-c', script])

    def test_completes_the_words_after_p4son_through_git_p4son(self):
        self.assertEqual(self.complete('jj', 'p4son', 'sy'),
                         ['sync', 'sync-split-users'])
        self.assertEqual(self.asked(), ['complete -- sy'])

    def test_skips_jj_global_options(self):
        self.complete('jj', '--color', 'never',
                      '--ignore-working-copy', '-R', '.', 'p4son', 'sync', '-')
        self.complete('jj', '--config', '=', 'ui.color=never', 'p4son', 'sy')
        self.assertEqual(
            self.asked(), ['complete -- sync -', 'complete -- sy'])

    def test_hands_other_words_to_jj(self):
        for setup in self.SETUPS:
            with self.subTest(setup=setup):
                self.assertIn('log', self.complete('jj', 'lo', setup=setup))
        self.assertEqual(self.asked(), [])

    def test_sourced_twice_still_hands_over(self):
        self.assertIn('log', self.complete('jj', 'lo', sourced=2))
        self.assertEqual(self.complete('jj', 'p4son', 'sy', sourced=2), [
                         'sync', 'sync-split-users'])

    def test_completes_after_any_jj_alias_that_runs_git_p4son(self):
        self.jj_aliases(**RENAMED)
        for alias in RUN_GIT_P4SON:
            self.assertEqual(self.complete('jj', alias, 'sy'),
                             ['sync', 'sync-split-users'])
        for word in ('gs', 'l', 'log'):
            self.complete('jj', word, 'sy')
        self.assertEqual(self.asked(), ['complete -- sy'] * len(RUN_GIT_P4SON))


@unittest.skipIf(sys.platform == 'win32', 'the zsh hook is tested on POSIX')
@requires('zsh')
@requires_jj
class TestZshHook(HookTestCase):
    SETUPS = {'dynamic': 'eval "$(COMPLETE=zsh jj)"',
              'static': 'eval "$(jj util completion zsh)"'}

    def zsh(self, *lines):
        return self.run_shell(['zsh', '-f', '-c', '\n'.join(lines)])

    def hook(self):
        return f'source {shlex.quote(os.path.join(COMPLETIONS, "git-p4son-jj.zsh"))}'

    def complete(self, *words):
        """Complete words through the hook, with compdef and _describe stubbed and a stub jj completer."""
        return self.zsh(
            'typeset -A _comps',
            'compdef() { _comps[$2]=$1 }',
            '_describe() { print -rl -- "${(@P)2}" }',
            '_jj_stub() { print -r -- "jj: $words" }',
            '_comps[jj]=_jj_stub',
            self.hook(),
            f'words=({" ".join(shlex.quote(word) for word in words)})',
            f'CURRENT={len(words)}',
            '$_comps[jj]')

    def test_completes_the_words_after_p4son_through_git_p4son(self):
        self.assertEqual(self.complete('jj', 'p4son', 'sy'), [
                         line.replace('\t', ':') for line in CANDIDATES])
        self.assertEqual(self.asked(), ['complete -- sy'])

    def test_skips_jj_global_options(self):
        self.complete('jj', '--color', 'never',
                      '--config=ui.color=never', '-R', '.', 'p4son', 'sync', '-')
        self.assertEqual(self.asked(), ['complete -- sync -'])

    def test_hands_other_words_to_jj(self):
        self.assertEqual(self.complete('jj', 'lo'), ['jj: jj lo'])
        self.assertEqual(self.complete('jj', 'p4son'), ['jj: jj p4son'])
        self.assertEqual(self.asked(), [])

    def test_completes_after_any_jj_alias_that_runs_git_p4son(self):
        self.jj_aliases(**RENAMED)
        for alias in RUN_GIT_P4SON:
            self.assertEqual(self.complete('jj', alias, 'sy'), [
                             line.replace('\t', ':') for line in CANDIDATES])
        for word in ('gs', 'l', 'log'):
            self.assertEqual(self.complete('jj', word, 'sy'),
                             [f'jj: jj {word} sy'])
        self.assertEqual(self.asked(), ['complete -- sy'] * len(RUN_GIT_P4SON))

    def test_registers_over_jj_s_own_completer_once(self):
        for setup, original in (('dynamic', '_clap_dynamic_completer_jj'), ('static', '_jj')):
            with self.subTest(setup=setup):
                self.assertEqual(self.zsh(
                    'autoload -Uz compinit && compinit -u -D', self.SETUPS[setup], self.hook(
                    ), self.hook(),
                    'print -r -- "$_comps[jj] $_git_p4son_jj_original"'), [f'_git_p4son_jj {original}'])


@requires('pwsh')
@requires_jj
class TestPowerShellHook(HookTestCase):
    SETUPS = {'dynamic': '$env:COMPLETE = "powershell"; (& jj) | Out-String | Invoke-Expression; '
                         'Remove-Item Env:\\COMPLETE',
              'static': '(& jj util completion power-shell) | Out-String | Invoke-Expression'}

    def complete(self, line, setup='dynamic', sourced=1, then=()):
        """Complete line, with the cursor at its end, through PowerShell's own completion; returns the matches.

        then holds lines to run after the setup, before completing."""
        hook = os.path.join(COMPLETIONS, 'git-p4son-jj.ps1')
        script = os.path.join(self.ws, 'complete.ps1')
        with open(script, 'w', encoding='utf-8') as f:
            f.write('\n'.join([
                self.SETUPS[setup], *[f". '{hook}'"] * sourced, *then,
                f"$line = '{line}'",
                '$found = (TabExpansion2 -inputScript $line -cursorColumn $line.Length).CompletionMatches',
                # Written in UTF-8, whatever the console's encoding, for the test to read.
                '[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)',
                '$found | ForEach-Object { $_.CompletionText }']))
        return self.run_shell(['pwsh', '-NoProfile', '-NonInteractive', '-File', script])

    def test_completes_the_words_after_p4son_through_git_p4son(self):
        self.assertEqual(self.complete('jj p4son sy'),
                         ['sync', 'sync-split-users'])
        self.assertEqual(self.asked(), ['complete -- sy'])

    def test_skips_jj_global_options(self):
        self.complete(
            'jj --color never --config=ui.color=never -R . p4son sync -')
        self.assertEqual(self.asked(), ['complete -- sync -'])

    def test_hands_other_words_to_jj(self):
        for setup in self.SETUPS:
            with self.subTest(setup=setup):
                self.assertIn('log', self.complete('jj lo', setup=setup))
        self.complete('jj p4son')
        self.assertEqual(self.asked(), [])

    def test_sourced_twice_still_hands_over(self):
        self.assertIn('log', self.complete('jj lo', sourced=2))
        self.assertEqual(self.complete('jj p4son sy', sourced=2), [
                         'sync', 'sync-split-users'])

    def complete_many(self, lines):
        # PROTOTYPE: every line completed in one pwsh, the matches of each ended by a ---- line.
        hook = os.path.join(COMPLETIONS, 'git-p4son-jj.ps1')
        script = os.path.join(self.ws, 'complete.ps1')
        body = [self.SETUPS['dynamic'], f". '{hook}'",
                '[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)']
        for line in lines:
            body += [f"$line = '{line}'",
                     '$found = (TabExpansion2 -inputScript $line -cursorColumn $line.Length).CompletionMatches',
                     '$found | ForEach-Object { $_.CompletionText }', "'----'"]
        with open(script, 'w', encoding='utf-8') as f:
            f.write('\n'.join(body))
        out = self.run_shell(
            ['pwsh', '-NoProfile', '-NonInteractive', '-File', script])
        groups, current = [], []
        for item in out:
            if item == '----':
                groups.append(current)
                current = []
            else:
                current.append(item)
        return groups

    def test_completes_after_any_jj_alias_that_runs_git_p4son(self):
        self.jj_aliases(**RENAMED)
        if os.environ.get('PROTO_FIX_PWSH'):
            found = self.complete_many([f'jj {alias} sy' for alias in RUN_GIT_P4SON]
                                       + [f'jj {word} sy' for word in ('gs', 'l', 'log')])
            for matches in found[:len(RUN_GIT_P4SON)]:
                self.assertEqual(matches, ['sync', 'sync-split-users'])
        else:
            for alias in RUN_GIT_P4SON:
                self.assertEqual(self.complete(f'jj {alias} sy'),
                                 ['sync', 'sync-split-users'])
            for word in ('gs', 'l', 'log'):
                self.complete(f'jj {word} sy')
        self.assertEqual(self.asked(), ['complete -- sy'] * len(RUN_GIT_P4SON))

    # A console that decodes native output in another encoding than UTF-8, as Windows' does.
    LATIN1_CONSOLE = '[Console]::OutputEncoding = [Text.Encoding]::Latin1'

    def test_reads_git_p4son_s_utf_8_on_a_console_in_another_encoding(self):
        with open(os.path.join(self.ws, 'candidates.txt'), 'w', encoding='utf-8') as f:
            f.write('sync-\u00e5\u00e4\u00f6\tSync \U0001f680\n')
        for line in ('git-p4son sy', 'jj p4son sy'):
            with self.subTest(line=line):
                self.assertEqual(self.complete(line, then=[self.LATIN1_CONSOLE]), [
                                 'sync-\u00e5\u00e4\u00f6'])

    def test_an_unreadable_completer_table_leaves_jj_s_completer_in_place(self):
        """Should PowerShell's internals change, the hook warns and stays out, rather than leave jj without one."""
        out = self.complete(
            'jj lo', then=[self.SETUPS['dynamic'], '_GitP4sonHookJj $null 3>&1'])
        self.assertIn('log', out)
        self.assertTrue(
            any('jj p4son completion is not set up' in line for line in out), out)


if __name__ == '__main__':
    unittest.main()
