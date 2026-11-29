"""Run: python -m pytest  (or plain: python tests/test_core.py)"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
from waterfall_enrich.core import Cache, Hit, Person, Provider, run
from waterfall_enrich.providers import PatternGuess


class Fake(Provider):
    def __init__(self, name, cost, answer, billed_on='call'):
        self.name, self.cost, self.answer, self.billed_on, self.calls = name, cost, answer, billed_on, 0

    def find(self, person):
        self.calls += 1
        return self.answer


P = Person('Ada', 'Lovelace', 'example.com')


def test_cheapest_first_and_stop_at_first_verified():
    cheap = Fake('cheap', 0.01, Hit('ada@example.com', True))
    pricey = Fake('pricey', 0.20, Hit('ada@example.com', True))
    [(_, r)] = run([P], [pricey, cheap], budget=1)
    assert r == {'email': 'ada@example.com', 'status': 'verified', 'source': 'cheap', 'cost_usd': 0.01}
    assert pricey.calls == 0


def test_unverified_guess_kept_until_a_verified_hit():
    guess = Fake('guess', 0.0, Hit('a.l@example.com', False))
    real = Fake('real', 0.05, Hit('ada@example.com', True), billed_on='hit')
    [(_, r)] = run([P], [real, guess], budget=1)
    assert r['email'] == 'ada@example.com' and r['source'] == 'real'
    [(_, r)] = run([P], [guess, Fake('miss', 0.05, None, billed_on='hit')], budget=1)
    assert r['status'] == 'guess' and r['cost_usd'] == 0.0      # per-hit provider: a miss is free


def test_budget_cap_stops_paying():
    p = Fake('p', 0.4, None)
    out = [r for _, r in run([P, Person('B', 'C', 'x.com'), Person('D', 'E', 'y.com')], [p], budget=1.0)]
    assert p.calls == 2 and out[2]['status'] == 'over_budget'


def test_cache_means_no_second_charge():
    db = os.path.join(tempfile.mkdtemp(), 'c.db')
    p = Fake('p', 0.1, None)
    list(run([P], [p], budget=1, cache=Cache(db)))
    [(_, r)] = run([P], [p], budget=1, cache=Cache(db))
    assert p.calls == 1 and r['cost_usd'] == 0.0


def test_pattern_guess():
    assert PatternGuess().find(Person("Jo-Ann", "O'Neil", 'Acme.io')).email == 'joann.oneil@acme.io'
    assert PatternGuess().find(Person('', 'X', 'acme.io')) is None


if __name__ == '__main__':
    for name, fn in list(globals().items()):
        if name.startswith('test_'):
            fn()
    print('all tests passed')
