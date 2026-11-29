# waterfall-enrich

Cheapest-first **contact enrichment**. Give it a CSV of people; it tries your data providers in price order, **stops at the first verified result** for each person, never spends past your **budget**, and **caches** every answer so a re-run costs nothing. It finds **work emails** today; **mobile numbers** use the same waterfall and are next on the roadmap.

Most enrichment tools call every provider for every person and bill you for the same email or phone number several times. A waterfall that stops at the first verified hit is usually far cheaper.

```
first_name,last_name,domain          ->   ...,email,status,source,cost_usd
Ada,Lovelace,example.com                  ...,ada@example.com,verified,hunter,0.03
```

## Install

```bash
pip install -e .          # stdlib only, no dependencies
```

## Use

```bash
cp .env.example .env      # add the API keys you have
set -a; source .env; set +a
waterfall-enrich people.csv -o enriched.csv --budget 2 --providers pattern,hunter
```

Input columns: `first_name`, `last_name`, `domain` (optional `linkedin`). Every input column is kept in the output, which adds:

| column | meaning |
|---|---|
| `email` | best email found |
| `status` | `verified`, `guess` (unverified fallback), `not_found`, or `over_budget` |
| `source` | provider that produced it |
| `cost_usd` | what this row cost |

## How it works

1. Providers are sorted by `cost` (USD per billed call).
2. For each person, providers run in that order until one returns an email it marks **verified**.
3. An unverified email (for example the free `pattern` guess) is kept only as a fallback.
4. Before each paid call the run checks `spent + cost <= budget`; once the budget is reached the remaining people get `over_budget`.
5. Every answer, including misses, goes into a SQLite cache (`~/.cache/waterfall-enrich/cache.db`), so a re-run never pays twice.

Providers bill either per **call** or per **hit** (`billed_on`). The cost log follows that, so a miss on a per-hit provider is recorded as $0.

## Built-in providers

| name | cost | notes |
|---|---|---|
| `pattern` | free | `first.last@domain`, unverified. A last-resort guess. |
| `hunter` | `HUNTER_COST` (default $0.03 per hit) | Hunter.io Email Finder; verified only when Hunter's check says `valid`. Needs `HUNTER_API_KEY`. |

## Add a provider

```python
# src/waterfall_enrich/providers.py
class MyProvider(Provider):
    name, cost, billed_on = 'myprovider', 0.01, 'hit'
    def find(self, person):
        ...                                  # call the API
        return Hit(email=email, verified=True) if email else None

PROVIDERS = {p.name: p for p in (PatternGuess, Hunter, MyProvider)}
```

## Tests

```bash
python tests/test_core.py      # or: python -m pytest
```

## Roadmap

- **Mobile numbers**: phone providers in the same cheapest-first waterfall, with line-type checks (mobile vs landline)
- More providers (Prospeo, Findymail, Apollo) and a standalone email verifier step
- Benchmark on a public sample (hit rate and cost per verified email)
- MCP server and n8n community node, so agents and workflows can call it

## Responsible use

Use it only for legitimate B2B outreach, within each provider's terms and the privacy laws that apply to you (GDPR, CAN-SPAM, India's DPDP Act). Don't commit API keys or personal data to the repo.

## License

MIT
