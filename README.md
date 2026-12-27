# waterfall-enrich

Finds work emails for a list of people. It asks the cheapest source first, stops at the first verified email, and never makes a call that could take it past your budget.

It is plain Python with no packages to install. [See the demo](https://rudramac28-prog.github.io/waterfall-enrich/), which runs on made-up people.

## How it works

1. The cheapest source is asked about everyone on the list. Only the people still missing move on to the next one.
2. Once one email at a company is verified, the same address style is guessed for colleagues. Checking a guess costs far less than buying an answer.
3. The full price of a call is set aside before it is made. If it does not fit in the budget, it does not happen.
4. Every answer is saved for 90 days, so running the list again does not pay for it again.

## Why the whole list, one price at a time

My first version finished each person before starting the next. On a tight budget, that spent the money on the hardest names at the top of the list. Going through the whole list at each price level found more:

| Budget | One person at a time | Whole list by price |
|---|---|---|
| $0.05 | 16% | 28% |
| $0.10 | 24% | 56% |
| $0.20 | 42% | 71% |
| $0.30 | 59% | 78% |
| $0.50 | 83% | 87% |
| No limit | 90% | 90% |

This is the share of people with a verified email, over 150 made-up lists averaging 39 people. The sources, prices and hit rates are simulated, so expect the pattern to carry over, not the exact numbers. Repeat it with `python experiments/order.py`.

## Use it

You need Python 3.12 or newer, and a CSV with `first_name`, `last_name` and `domain` columns.

1. Copy `config.example.toml` to `config.toml`. Keep the sources you use and fill in what you pay for each.
2. Set the key for each one: `HUNTER_API_KEY`, `PROSPEO_API_KEY` or `FINDYMAIL_API_KEY`.
3. See the worst-case cost without calling anyone:

   ```
   python -m waterfall_enrich contacts.csv --dry-run
   ```

4. Run it with a limit in dollars:

   ```
   python -m waterfall_enrich contacts.csv --budget 5
   ```

`results.csv` is your list with four columns added: the email, how sure it is, who found it and what it cost.

To build the demo page yourself, run `python -m waterfall_enrich --demo site`. It needs no keys.

If you would rather have a `waterfall-enrich` command, run `pip install .` in this folder.

## Add a source

Add a class to `waterfall_enrich/providers.py` and list it in `FINDERS`:

```python
class MyFinder(Provider):
    name = "My source"
    charge = "found"  # or "call", if you also pay when nothing is found

    def find(self, contact):
        status, answer = self._call("GET", f"https://api.example.com/find?domain={contact.domain}", {"X-Key": self._key})
        return Found(answer["email"]) if answer.get("email") else None

FINDERS = {..., "mysource": MyFinder}
```

It then works as `use = "mysource"` in `config.toml`, with its key in `MYSOURCE_API_KEY`.

## Good to know

- The budget depends on the prices you type in. It cannot see your real bill.
- When a source does not answer in time, the call is counted as paid, because there is no way to tell. The total may be a little high, but not low.
- Some companies accept mail to any address, so no check can prove an email there. Those are marked `risky`, not `verified`.
- A source with a bad key or no credits is switched off for the rest of the run, and the others carry on.
- If Hunter says a person asked not to be processed, the search for them stops, and their saved answers are erased.
- The Hunter connection was tested against its live API with its public test key. Prospeo and Findymail are written from their documentation and have not been run with a real key yet.
- It finds emails only. Mobile numbers are next.
- You are responsible for having a lawful reason to look people up and contact them.

Run the tests with `python -m unittest`.
