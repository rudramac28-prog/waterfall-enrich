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
from .engine import FREE, Budget, Contact, Waterfall, summarize
from .providers import FINDERS, VERIFIERS

COLUMNS = {
    "first": ("first_name", "first", "firstname"),
    "last": ("last_name", "last", "lastname"),
    "domain": ("domain", "company_domain", "website", "company_website"),
}
WORDS = {
    "verified": "verified", "risky": "found but not certain", "not_found": "not found",
    "budget": "stopped by the budget", "opted_out": "opted out", "missing_input": "missing a name or domain",
}


def clean_domain(value):
    """https://www.Acme.com/about becomes acme.com."""
    host = re.sub(r"^[a-z]+://", "", value.strip().lower()).split("/")[0].split("?")[0].split(":")[0]
    return host.removeprefix("www.")


def read_contacts(path):
    with open(path, encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        rows = list(reader)
        headers = reader.fieldnames or []
    names = {re.sub(r"[\s-]+", "_", h.strip().lower()): h for h in headers}
    picked = {}
    for part, options in COLUMNS.items():
        picked[part] = next((names[o] for o in options if o in names), None)
        if not picked[part]:
            sys.exit(f"{path} needs a column called {options[0]}.")
    contacts = [
        Contact((row[picked["first"]] or "").strip(), (row[picked["last"]] or "").strip(), clean_domain(row[picked["domain"]] or ""))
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


def build_sources(path):
    if not path.exists():
        sys.exit(f"{path} is missing. Copy config.example.toml to {path} and put in your prices.")
    config = tomllib.loads(path.read_text(encoding="utf-8"))

    def make(entry, known):
        name = entry.get("use")
        if name not in known:
            sys.exit(f'"{name}" is not a source I know. Choose from: {", ".join(known)}.')
        if not isinstance(entry.get("price"), (int, float)) or entry["price"] <= 0:
            sys.exit(f"Set the price you pay {name} per email in {path}. The budget depends on it.")
        variable = f"{name.upper()}_API_KEY"
        if not os.environ.get(variable):
            sys.exit(f"Set {variable} first. Keys are read from the environment, never from a file.")
        return known[name](os.environ[variable], Decimal(str(entry["price"])))

    finders = [make(entry, FINDERS) for entry in config.get("finder", [])]
    if not finders:
        sys.exit(f"{path} has no [[finder]] in it.")
    verifier = make(config["verifier"], VERIFIERS) if "verifier" in config else None
    return finders, verifier


def write_results(path, headers, rows, results):
    extra = ["email_found", "email_status", "found_by", "cost"]
    with open(path, "w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow([*headers, *extra])
        for row, result in zip(rows, results):
            writer.writerow([*(row[h] for h in headers), result.email, result.status, result.source, result.cost])


def print_report(waterfall, results):
    print(f"\n{'Step':<18}{'Asked':>7}{'Verified':>10}{'Spent':>10}{'Per verified':>14}")
    for row in summarize(waterfall, results):
        each = money(row["each"]) if row["each"] is not None else "-"
        print(f"{row['name']:<18}{row['asked']:>7}{row['verified']:>10}{money(row['spent']):>10}{each:>14}")
    print()
    for status, words in WORDS.items():
        count = sum(r.status == status for r in results)
        if count:
            print(f"{count:>5}  {words}")
    for name, reason in waterfall.off.items():
        print(f"\n{name} was switched off during this run: {reason}.")
    print(f"\nSpent {money(waterfall.budget.spent)} of {money(waterfall.budget.limit)}.")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="waterfall-enrich", description="Find work emails, cheapest source first, inside a hard budget.")
    parser.add_argument("contacts", nargs="?", type=Path, help="CSV with first_name, last_name and domain")
    parser.add_argument("--budget", type=positive, help="the most this run may spend, in dollars")
    parser.add_argument("--out", type=Path, default=Path("results.csv"))
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--cache", type=Path, default=Path("cache.sqlite"))
    parser.add_argument("--workers", type=int, default=5, help="companies to look up at the same time")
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
    finders, verifier = build_sources(args.config)
    cache = Cache(args.cache)
    try:
        waterfall = Waterfall(finders, verifier, Budget(args.budget or FREE), cache, max(1, args.workers), args.keep_order)
        print(f"Contacts: {len(contacts)}. Order: {', then '.join(f.name for f in waterfall.finders)}.")
        print(f"Asking every source about every person would cost up to {money(waterfall.worst_case(contacts))}.")
        if args.dry_run:
            return
        results = waterfall.run(contacts)
    finally:
        cache.close()
    write_results(args.out, headers, rows, results)
    print_report(waterfall, results)
    print(f"Saved to {args.out}.")


if __name__ == "__main__":
    main()
