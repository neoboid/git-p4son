"""Summarise the spawn profile: python analyze.py PROFILE_DIR."""

import collections
import glob
import json
import os
import re
import sys

HEX = re.compile(r'\b[0-9a-f]{12,}\b')
TMP = re.compile(
    r'/(private/)?var/folders/\S*|/tmp/\S*|[A-Za-z]:\\\S*\\Temp\\\S*', re.IGNORECASE)


def prog(args):
    return re.sub(r'\.exe$', '', os.path.basename(args[0].replace('\\', '/')), flags=re.IGNORECASE)


def key(args):
    """The command with hashes and temp paths folded, and only the first few words."""
    words = [w for w in args[1:] if not w.startswith('-')][:3]
    text = ' '.join([prog(args), *words])
    return TMP.sub('<tmp>', HEX.sub('<sha>', text))


def full_key(args):
    return TMP.sub('<tmp>', ' '.join([prog(args), *args[1:]]))


def main(folder):
    records = []
    for path in glob.glob(os.path.join(folder, '*.jsonl')):
        with open(path, encoding='utf-8') as f:
            records += [json.loads(line) for line in f]
    # The pytest-xdist workers are processes too, alive for the whole run.
    records = [r for r in records if r['args'][1:3] != ['-u', '-c']]
    total_ms = sum(r['ms'] for r in records)
    print(f'{len(records)} spawns, {total_ms / 1000:.0f} s in all (summed over workers)\n')

    def table(title, groups, n=25):
        print(f'## {title}')
        rows = sorted(groups.items(), key=lambda kv: -kv[1][1])[:n]
        for name, (count, ms) in rows:
            print(f'{ms / 1000:8.1f} s {ms / total_ms:6.1%} {count:7d}  {name}')
        print()

    def group(fn):
        g = collections.defaultdict(lambda: [0, 0.0])
        for r in records:
            k = fn(r)
            g[k][0] += 1
            g[k][1] += r['ms']
        return g

    table('By program', group(lambda r: prog(r['args'])))

    def side(r):
        return 'git_p4son' if any(c.startswith('git_p4son/') for c in r['callers']) else 'tests'
    table('By side', group(side))

    def backend(r):
        parts = r['test'].split('::')
        cls = parts[1] if len(parts) > 2 else ''
        return 'jj tests' if parts[0].endswith('test_jj.py') or 'Jj' in cls else 'git tests'
    table('By test backend', group(backend))
    table('By test file', group(lambda r: r['test'].split('::')[0]), 15)
    table('By command', group(lambda r: key(r['args'])), 40)

    def caller(r):
        frames = [c for c in r['callers'] if c.startswith('git_p4son/')]
        plumbing = ('git_p4son/common.py', 'git_p4son/git.py:_git', 'git_p4son/git.py:run_git', 'git_p4son/jj.py:_jj',
                    'git_p4son/jj.py:run_jj')
        meaningful = [c for c in frames if not c.startswith(plumbing)]
        return (meaningful or frames or r['callers'] or ['?'])[0]
    table('By caller (innermost git_p4son frame past the run helpers)',
          group(caller), 40)

    # Repeats: the same full command line more than once in one test, within git_p4son.
    per_test = collections.defaultdict(collections.Counter)
    for r in records:
        if side(r) == 'git_p4son':
            per_test[r['test']][full_key(r['args'])] += 1
    repeats = collections.Counter()
    for counter in per_test.values():
        for cmd, n in counter.items():
            if n > 1:
                repeats[TMP.sub('<tmp>', HEX.sub('<sha>', cmd))[:110]] += n - 1
    print('## Repeated identical calls within one test (extra calls, all tests)')
    for cmd, n in repeats.most_common(25):
        print(f'{n:7d}  {cmd}')
    print()

    tests = collections.defaultdict(lambda: [0, 0.0])
    for r in records:
        tests[r['test']][0] += 1
        tests[r['test']][1] += r['ms']
    print(f'## Tests: {len(tests)}; spawns per test median '
          f'{sorted(v[0] for v in tests.values())[len(tests) // 2]}')
    for t, (count, ms) in sorted(tests.items(), key=lambda kv: -kv[1][1])[:15]:
        print(f'{ms / 1000:6.1f} s {count:5d}  {t[:150]}')


if __name__ == '__main__':
    main(sys.argv[1])
