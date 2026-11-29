"""waterfall-enrich people.csv -o out.csv --budget 2 --providers pattern,hunter"""
import argparse
import csv
import os

from .core import Cache, Person, run
from .providers import PROVIDERS


def main(argv=None):
    ap = argparse.ArgumentParser(prog='waterfall-enrich', description=__doc__)
    ap.add_argument('csv', help='input CSV with first_name, last_name, domain (linkedin optional)')
    ap.add_argument('-o', '--out', default='enriched.csv')
    ap.add_argument('--budget', type=float, default=1.0, help='stop paying once this many USD are spent')
    ap.add_argument('--providers', default=','.join(PROVIDERS), help=f'comma list from: {", ".join(PROVIDERS)}')
    ap.add_argument('--cache', default=os.path.expanduser('~/.cache/waterfall-enrich/cache.db'))
    a = ap.parse_args(argv)

    providers = [PROVIDERS[n.strip()]() for n in a.providers.split(',') if n.strip()]
    with open(a.csv, newline='', encoding='utf-8') as f:
        rows = list(csv.DictReader(f))
    people = [Person(r.get('first_name', ''), r.get('last_name', ''), r.get('domain', ''), r.get('linkedin', '')) for r in rows]

    out_cols = list(rows[0].keys()) + ['email', 'status', 'source', 'cost_usd'] if rows else []
    total, counts = 0.0, {}
    with open(a.out, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=out_cols)
        w.writeheader()
        for row, (_, res) in zip(rows, run(people, providers, a.budget, Cache(a.cache))):
            w.writerow({**row, **res})
            total += res['cost_usd']
            counts[res['status']] = counts.get(res['status'], 0) + 1
    print(f'{len(rows)} people -> {a.out} | {counts} | spent ${total:.4f}')


if __name__ == '__main__':
    main()
