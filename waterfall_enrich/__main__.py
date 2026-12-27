"""Command line: python -m waterfall_enrich contacts.csv --budget 5"""

import argparse
import csv
import os
import re
import sys
import tomllib
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .cache import Cache
from .emails import EmailWaterfall
from .engine import FREE, Budget, Contact, summarize
from .mobiles import MobileWaterfall, find_both
from .providers import FINDERS, MOBILE_FINDERS, MOBILE_VERIFIERS, VERIFIERS

COLUMNS = {
    "first": ("first_name", "first", "firstname"),
    "last": ("last_name", "last", "lastname"),
    "domain": ("domain", "company_domain", "website", "company_website"),
    "linkedin": ("linkedin", "linkedin_url", "linkedin_profile", "profile_url"),
    "email": ("email", "work_email"),
}
WORDS = {
    "verified": "verified", "risky": "found but not certain", "not_found": "not found",
    "budget": "stopped by the budget", "opted_out": "opted out", "missing_input": "missing a name or domain",
    "no_answer": "no source could answer (switched off, not responding, or needs a LinkedIn link)",
}


def clean_domain(value):
    """https://www.Acme.com/about becomes acme.com."""
    host = re.sub(r"^[a-z]+://", "", value.strip().lower()).split("/")[0].split("?")[0].split(":")[0]
    return host.removeprefix("www.")


def clean_linkedin(value):
    """Keeps only a personal profile link, without tracking or country parts."""
    match = re.search(r"linkedin\.com/in/([^/?#\s]+)", value.strip(), re.IGNORECASE)
    return f"https://www.linkedin.com/in/{match[1]}" if match else ""


def read_contacts(path):
    with open(path, encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        rows = list(reader)
        headers = reader.fieldnames or []
    names = {re.sub(r"[\s-]+", "_", h.strip().lower()): h for h in headers}
    picked = {part: next((names[o] for o in options if o in names), None) for part, options in COLUMNS.items()}
    if not picked["linkedin"] and not picked["email"]:
        for part in ("first", "last", "domain"):
            if not picked[part]:
                sys.exit(f"{path} needs a column called {COLUMNS[part][0]}.")

    def read(row, part):
        return (row[picked[part]] or "").strip() if picked[part] else ""

    contacts = [
        Contact(
            read(row, "first"), read(row, "last"), clean_domain(read(row, "domain")),
            clean_linkedin(read(row, "linkedin")), read(row, "email"),
        )
        for row in rows
    ]
    return headers, rows, contacts


def money(value):
    return f"${value:.4f}" if 0 < value < 1 else f"${value:.2f}"


def positive(text):
    try:
        value = Decimal(text)
    except InvalidOperation:
        value = Decimal(-1)
    if not value.is_finite() or value < 0:
        raise argparse.ArgumentTypeError("must be an amount such as 5 or 2.50")
    return value


def build_sources(path, find="both"):
    """Returns the finders and checker for emails, then the same for mobiles."""
    if not path.exists():
        sys.exit(f"{path} is missing. Copy config.example.toml to {path} and put in your prices.")
    config = tomllib.loads(path.read_text(encoding="utf-8"))

    def make(entry, known):
        name = entry.get("use")
        if name not in known:
            sys.exit(f'"{name}" is not a source I know. Choose from: {", ".join(known)}.')
        if not isinstance(entry.get("price"), (int, float)) or entry["price"] <= 0:
            sys.exit(f"Set the price you pay {name} for each result in {path}. The budget depends on it.")
        variable = f"{name.upper()}_API_KEY"
        if not os.environ.get(variable):
            sys.exit(f"Set {variable} first. Keys are read from the environment, never from a file.")
        try:
            return known[name](os.environ[variable], Decimal(str(entry["price"])))
        except ValueError as error:
            sys.exit(str(error))

    def group(wanted, finder, finders, verifier, verifiers):
        if find not in ("both", wanted) or not config.get(finder):
            return None, None
        checker = make(config[verifier], verifiers) if verifier in config else None
        return [make(entry, finders) for entry in config[finder]], checker

    emails = group("email", "finder", FINDERS, "verifier", VERIFIERS)
    mobiles = group("mobile", "mobile_finder", MOBILE_FINDERS, "mobile_verifier", MOBILE_VERIFIERS)
    if not emails[0] and not mobiles[0]:
        sys.exit(f"{path} has no {'[[mobile_finder]]' if find == 'mobile' else '[[finder]]'} in it.")
    return emails, mobiles


def write_results(path, headers, rows, found):
    """found is {"email": results, "mobile": results}, with only what was looked for."""
    with open(path, "w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow([*headers, *(f"{kind}_{part}" for kind in found for part in ("found", "status", "source")), "cost"])
        for row, *results in zip(rows, *found.values()):
            details = [cell for r in results for cell in (r.value, r.status, r.source)]
            writer.writerow([*(row[h] for h in headers), *details, sum(r.cost for r in results)])


def print_report(kind, waterfall, results):
    print(f"\n{kind.title() + 's':<20}{'Asked':>7}{'Verified':>10}{'Spent':>10}{'Per verified':>14}")
    for row in summarize(waterfall, results):
        each = money(row["each"]) if row["each"] is not None else "-"
        print(f"{row['name']:<20}{row['asked']:>7}{row['verified']:>10}{money(row['spent']):>10}{each:>14}")
    print()
    for status, words in WORDS.items():
        count = sum(r.status == status for r in results)
        if count:
            print(f"{count:>5}  {words}")
    for name, reason in waterfall.off.items():
        print(f"\n{name} was switched off during this run: {reason}.")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="waterfall-enrich", description="Find work emails and mobile numbers, cheapest source first, inside a hard budget.")
    parser.add_argument("contacts", nargs="?", type=Path, help="CSV with first_name, last_name and domain, and linkedin if you have it")
    parser.add_argument("--budget", type=positive, help="the most this run may spend, in dollars")
    parser.add_argument("--find", choices=("both", "email", "mobile"), default="both", help="what to look for (default: everything in the config)")
    parser.add_argument("--out", type=Path, default=Path("results.csv"))
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--cache", type=Path, default=Path("cache.sqlite"))
    parser.add_argument("--workers", type=int, default=5, help="how many lookups to run at the same time")
    parser.add_argument("--keep-order", action="store_true", help="use the order in the config instead of cheapest first")
    parser.add_argument("--dry-run", action="store_true", help="show the worst-case cost and stop")
    parser.add_argument("--demo", type=Path, metavar="FOLDER", help="build the demo page with made-up data; needs no keys")
    args = parser.parse_args(argv)

    if args.demo:
        from .page import build
        print(f"Wrote {build(args.demo)}")
        return
    if not args.contacts:
        parser.error("give me a contacts CSV, or use --demo site")
    if args.budget is None and not args.dry_run:
        parser.error("set --budget, so there is always a limit")
    if args.out.resolve() == args.contacts.resolve():
        parser.error("--out would overwrite your contacts file")

    headers, rows, contacts = read_contacts(args.contacts)
    emails, mobiles = build_sources(args.config, args.find)
    cache, budget = Cache(args.cache), Budget(args.budget or FREE)
    try:
        searches = {
            kind: search(finders, verifier, budget, cache, max(1, args.workers), args.keep_order)
            for kind, search, (finders, verifier) in (("email", EmailWaterfall, emails), ("mobile", MobileWaterfall, mobiles))
            if finders
        }
        print(f"Contacts: {len(contacts)}.")
        for kind, search in searches.items():
            print(f"Order for {kind}s: {', then '.join(f.name for f in search.finders)}.")
        most = sum(search.worst_case(contacts) for search in searches.values())
        print(f"Asking every source about every person would cost up to {money(most)}.")
        if args.dry_run:
            return
        if len(searches) == 2:
            found = dict(zip(searches, find_both(*searches.values(), contacts)))
        else:
            found = {kind: search.run(contacts) for kind, search in searches.items()}
    finally:
        cache.close()
    write_results(args.out, headers, rows, found)
    for kind, search in searches.items():
        print_report(kind, search, found[kind])
    print(f"\nSpent {money(budget.spent)} of {money(budget.limit)}.")
    print(f"Saved to {args.out}.")


if __name__ == "__main__":
    main()
