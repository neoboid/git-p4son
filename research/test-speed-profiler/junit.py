"""Summarise a pytest --junitxml file by backend, by file and by jj twin: python junit.py RESULTS.xml."""

import collections
import sys
import xml.etree.ElementTree as ET


def main(path):
    tests = []
    for case in ET.parse(path).getroot().iter('testcase'):
        if case.find('skipped') is not None:
            continue
        cls = case.get('classname', '')
        tests.append((cls, case.get('name', ''), float(case.get('time', 0))))
    total = sum(t for _, _, t in tests)
    print(f'{len(tests)} tests run, {total:.0f} s summed\n')

    def is_jj(cls):
        return cls.split('.')[-2:-1] == ['test_jj'] or 'Jj' in cls.split('.')[-1]

    def table(title, groups):
        print(f'## {title}')
        for name, (n, secs) in sorted(groups.items(), key=lambda kv: -kv[1][1]):
            print(f'{secs:8.1f} s {secs / total:6.1%} {n:6d}  {name}')
        print()

    def group(fn):
        g = collections.defaultdict(lambda: [0, 0.0])
        for cls, name, secs in tests:
            k = fn(cls)
            g[k][0] += 1
            g[k][1] += secs
        return g

    table('By backend', group(lambda c: 'jj' if is_jj(c) else 'git and other'))
    table('By file', group(lambda c: '.'.join(c.split('.')[:-1])))

    # A twin is a class C and C + 'OnJj' in the same module.
    times = {(cls, name): secs for cls, name, secs in tests}
    git = jj = 0.0
    pairs = 0
    for (cls, name), secs in times.items():
        twin = (cls + 'OnJj', name)
        if twin in times:
            pairs += 1
            git += secs
            jj += times[twin]
    print(
        f'## Twins: {pairs} pairs, git {git:.0f} s, jj {jj:.0f} s ({jj / git:.1f}x)\n' if git else '## Twins: none\n')

    print('## Slowest tests')
    for cls, name, secs in sorted(tests, key=lambda t: -t[2])[:15]:
        print(f'{secs:6.1f} s  {cls.split(".")[-1]}::{name}'[:150])


if __name__ == '__main__':
    main(sys.argv[1])
