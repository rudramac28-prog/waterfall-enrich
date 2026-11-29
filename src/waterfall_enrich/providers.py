"""Built-in providers. Add your own: subclass Provider, set name/cost/billed_on, implement find(), register it in PROVIDERS."""
import json
import os
import re
import urllib.parse
import urllib.request

from .core import Hit, Provider


class PatternGuess(Provider):
    """Free. Returns the most common work-email pattern, unverified. Useful as a last-resort guess or as input to a verifier."""
    name, cost, billed_on = 'pattern', 0.0, 'call'

    def find(self, person):
        first = re.sub(r'[^a-z]', '', person.first_name.lower())
        last = re.sub(r'[^a-z]', '', person.last_name.lower())
        if not (first and person.domain):
            return None
        local = f'{first}.{last}' if last else first
        return Hit(email=f'{local}@{person.domain.lower()}', verified=False)


class Hunter(Provider):
    """Hunter.io Email Finder (free tier: 25 searches/month). Counts as verified only when Hunter's own check says 'valid'."""
    name, billed_on = 'hunter', 'hit'
    cost = float(os.environ.get('HUNTER_COST', '0.03'))   # set to your plan's real price per found email

    def find(self, person):
        key = os.environ.get('HUNTER_API_KEY')
        if not key:
            return None
        q = urllib.parse.urlencode({'domain': person.domain, 'first_name': person.first_name,
                                    'last_name': person.last_name, 'api_key': key})
        with urllib.request.urlopen(f'https://api.hunter.io/v2/email-finder?{q}', timeout=30) as r:
            data = json.loads(r.read()).get('data') or {}
        if not data.get('email'):
            return None
        status = (data.get('verification') or {}).get('status')
        return Hit(email=data['email'], verified=status == 'valid', raw=data)


PROVIDERS = {p.name: p for p in (PatternGuess, Hunter)}
