"""The waterfall: providers run cheapest first, each person stops at the first verified email, and the run stops at the budget."""
import json
import os
import sqlite3
from dataclasses import dataclass, field


@dataclass
class Person:
    first_name: str
    last_name: str
    domain: str
    linkedin: str = ''

    def key(self):
        return '|'.join(x.strip().lower() for x in (self.first_name, self.last_name, self.domain, self.linkedin))


@dataclass
class Hit:
    email: str
    verified: bool
    raw: dict = field(default_factory=dict)


class Provider:
    """Subclass and implement find(). cost = USD per billed call; billed_on = 'call' (every call) or 'hit' (only when an email comes back)."""
    name = 'base'
    cost = 0.0
    billed_on = 'call'

    def find(self, person):  # -> Hit | None
        raise NotImplementedError

    def charge(self, hit):
        return self.cost if self.billed_on == 'call' or hit else 0.0


class Cache:
    """SQLite answers per (provider, person) so a re-run never pays twice."""
    def __init__(self, path):
        os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute('create table if not exists hits (provider text, person text, answer text, primary key (provider, person))')

    def get(self, provider, person):
        """(found, hit-dict-or-None): a cached miss is (True, None), so misses aren't paid for twice either."""
        row = self.db.execute('select answer from hits where provider=? and person=?', (provider, person)).fetchone()
        return (False, None) if row is None else (True, json.loads(row[0]))

    def put(self, provider, person, hit):
        answer = json.dumps(hit and {'email': hit.email, 'verified': hit.verified})
        self.db.execute('insert or replace into hits values (?,?,?)', (provider, person, answer))
        self.db.commit()


def run(people, providers, budget=1.0, cache=None):
    """Yield (person, result dict) in input order. Result: email, status (verified|guess|not_found|over_budget), source, cost_usd."""
    order = sorted(providers, key=lambda p: p.cost)
    spent = 0.0
    for person in people:
        result = {'email': '', 'status': 'not_found', 'source': '', 'cost_usd': 0.0}
        for p in order:
            found, cached = cache.get(p.name, person.key()) if cache else (False, None)
            if found:
                hit = Hit(**cached) if cached else None
            else:
                if spent + p.cost > budget:
                    result['status'] = result['status'] if result['email'] else 'over_budget'
                    break
                hit = p.find(person)
                fee = p.charge(hit)
                spent += fee
                result['cost_usd'] = round(result['cost_usd'] + fee, 6)
                if cache:
                    cache.put(p.name, person.key(), hit)
            if hit and hit.verified:
                result.update(email=hit.email, status='verified', source=p.name)
                break
            if hit and not result['email']:          # keep the first unverified guess as a fallback
                result.update(email=hit.email, status='guess', source=p.name)
        yield person, result
