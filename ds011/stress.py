"""Deterministic context stress generator: a synthetic repository with held-out needles.

No user data. The same seed always produces the same files, needles and expected answers.
"""
import argparse
import json
import random
from pathlib import Path

WORDS = ('alpha beta gamma delta parser cache index buffer token stream router worker queue ledger '
         'config module handler request response session client server schema record value item').split()


def generate(root, *, files=200, lines=200, seed=11, needles=3):
    """Write files under root; return dict with needles (first/middle/last) and stale facts."""
    rnd = random.Random(seed)
    root = Path(root)
    root.mkdir(parents=True, exist_ok=False)
    total = 0
    names = []
    for n in range(files):
        sub = root / f'pkg{n % 17:02d}'
        sub.mkdir(exist_ok=True)
        name = sub / f'mod{n:05d}.py'
        body = [f'"""Module {n}."""', '']
        for k in range(0, lines - 2, 6):
            fn = f'{rnd.choice(WORDS)}_{rnd.choice(WORDS)}_{n}_{k}'
            body += [f'def {fn}(value):', f'    """Return {rnd.choice(WORDS)} for {rnd.choice(WORDS)}."""',
                     f'    data = [{", ".join(str(rnd.randrange(1000)) for _ in range(8))}]',
                     f'    return sum(data) + value * {rnd.randrange(97)}', '', '']
        text = '\n'.join(body[:lines]) + '\n'
        name.write_text(text)
        total += len(text)
        names.append(name)
    positions = {'first': 0, 'middle': files // 2, 'last': files - 1}
    picked = {}
    for label, pos in list(positions.items())[:needles]:
        code = ''.join(rnd.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(10))
        symbol = f'needle_{label}_{code.lower()}'
        path = names[pos]
        with path.open('a') as fh:
            fh.write(f'\n\ndef {symbol}():\n    """Held-out fact: the {label} retry budget is {code}."""\n    return {code!r}\n')
        picked[label] = dict(path=path.relative_to(root).as_posix(), symbol=symbol, code=code,
                             query=f'{label} retry budget held-out fact')
    stale_path = names[files // 3]
    with stale_path.open('a') as fh:
        fh.write('\n\ndef stale_fact():\n    """Held-out fact: the stale timeout is OLDVALUE77."""\n    return 1\n')
    return dict(root=str(root), files=files, bytes=total, tokens_estimate=total // 4, needles=picked,
                stale=dict(path=stale_path.relative_to(root).as_posix(), old='OLDVALUE77', new='NEWVALUE88',
                           query='stale timeout held-out fact'))


def make_stale(meta):
    path = Path(meta['root']) / meta['stale']['path']
    path.write_text(path.read_text().replace(meta['stale']['old'], meta['stale']['new']))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('root', type=Path)
    parser.add_argument('--files', type=int, default=200)
    parser.add_argument('--lines', type=int, default=200)
    parser.add_argument('--seed', type=int, default=11)
    args = parser.parse_args()
    print(json.dumps(generate(args.root, files=args.files, lines=args.lines, seed=args.seed), indent=1))
