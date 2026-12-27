"""Builds the demo page: the real engine, run on made-up people at several budgets."""

import html
from decimal import Decimal
from pathlib import Path

from .emails import EmailWaterfall
from .engine import FREE, Budget, summarize
from .mobiles import MobileWaterfall, find_both
from .simulate import mobile_sources, sources

HERE = Path(__file__).parent
BUDGETS = [("0.10", "$0.10"), ("0.50", "$0.50"), ("2", "$2"), ("4", "$4"), ("99", "No limit")]
CHOSEN = "2"
OPTED_OUT = ["victor|lam|tidemarkhealth.example"]
VIEWS = {"email": "Work emails", "mobile": "Mobile numbers"}

CELLS = {
    "verified": ("Verified", "M3 8.5l3.2 3.2L13 5"),
    "risky": ("Not certain", "M8 3.5v5.5M8 12.4v.1"),
    "wrong": ("Wrong", "M4 4l8 8M12 4l-8 8"),
    "nothing": ("Nothing", "M4 8h8"),
    "budget": ("No budget", ""),
    "opted_out": ("Opted out", "M4 8h8"),
}
ENDINGS = {
    "risky": "Kept as a maybe", "not_found": "Not found", "budget": "Ran out of budget", "opted_out": "Asked not to be found",
}


def dollars(value):
    if not value:
        return "$0"
    return f"${value:.2f}" if value >= 1 else f"${value:.3f}"


def ask_everyone(contacts, finders, verifier):
    """What the same list costs without a waterfall: every source, every person."""
    total = FREE
    for finder in finders:
        for contact in contacts:
            found = finder.find(contact)
            if found:
                total += finder.price + (verifier.price if found.check == "unchecked" else FREE)
    return total


def cell(result, step, kind):
    attempt = next((a for a in reversed(result.attempts) if a.source == step), None)
    if not attempt:
        return '<td class="blank"><span class="sr">Not asked</span></td>'
    word, path = CELLS[attempt.outcome]
    if kind == "mobile" and attempt.outcome == "wrong":
        word = "Office landline"
    mark = f'<svg viewBox="0 0 16 16" aria-hidden="true"><path d="{path}"/></svg>' if path else ""
    return f'<td data-is="{attempt.outcome}"><span class="cell">{mark}{word}</span></td>'


def row(result, steps, kind):
    e = html.escape
    person = result.contact
    verified = result.status == "verified"
    ending = e(result.value) if verified else ENDINGS[result.status]
    return (
        f'<tr><th scope="row">{e(person.first)} {e(person.last)}<span>{e(person.domain.removesuffix(".example"))}</span></th>'
        + "".join(cell(result, s["name"], kind) for s in steps)
        + f'<td class="{"answer" if verified else "ending"}">{ending}</td><td class="cost">{dollars(result.cost)}</td></tr>'
    )


def price_line(step, waterfall):
    check = dollars(waterfall.verifier.price)
    if not step.price:
        return f"Free guess, {check} to check"
    return f"{dollars(step.price)} each" + (f", {check} to check" if step.needs_check else "")


def table(kind, waterfall, results):
    steps = summarize(waterfall, results)
    heads = "".join(
        f'<th scope="col"><div class="fall" style="--asked:{s["asked"] / len(results):.3f};--share:{s["verified"] / max(1, s["asked"]):.3f}"><i></i></div>'
        f'{html.escape(s["name"])}<span>{price_line(step, waterfall)}</span>'
        f'<span>{s["asked"]} asked, {s["verified"]} verified</span></th>'
        for s, step in zip(steps, waterfall.steps)
    )
    return f"""<div class="wide" data-view="{kind}" tabindex="0" role="region" aria-label="{VIEWS[kind]}, person by person"><table>
<thead><tr><th scope="col">Person</th>{heads}<th scope="col">Result</th><th scope="col" class="cost">Cost</th></tr></thead>
<tbody>{"".join(row(r, steps, kind) for r in results)}</tbody></table></div>"""


def tally(name, results):
    verified = sum(r.status == "verified" for r in results)
    each = f"{dollars(sum(r.cost for r in results) / verified)} each" if verified else "No money left for these"
    return f"<div><dt>{name}</dt><dd>{verified} of {len(results)}<span>{each}</span></dd></div>"


def section(number, label, budget, searches, found, everyone):
    return f"""<section class="run" id="run-{number}" aria-label="Results with a budget of {label}">
<dl>{tally(VIEWS["email"], found["email"])}{tally(VIEWS["mobile"], found["mobile"])}
<div><dt>Spent</dt><dd>{dollars(budget.spent)}<span>{dollars(everyone)} to ask every source about everyone</span></dd></div></dl>
{"".join(table(kind, searches[kind], found[kind]) for kind in VIEWS)}</section>"""


def radios(group, options, chosen):
    return "".join(
        f'<label><input type="radio" name="{group}" id="{key}"{" checked" if key == chosen else ""}><span>{label}</span></label>'
        for key, label in options.items()
    )


def build(folder):
    from .__main__ import read_contacts

    _, _, contacts = read_contacts(HERE / "demo.csv")
    everyone = ask_everyone(contacts, *sources(contacts)) + ask_everyone(contacts, *mobile_sources())
    sections, rules = [], []
    for number, (limit, label) in enumerate(BUDGETS):
        budget = Budget(Decimal(limit))
        searches = {
            "email": EmailWaterfall(*sources(contacts, OPTED_OUT), budget),
            "mobile": MobileWaterfall(*mobile_sources(), budget),
        }
        found = dict(zip(searches, find_both(*searches.values(), contacts)))
        sections.append(section(number, label, budget, searches, found, everyone))
        rules.append(f"body:has(#b{number}:checked) .run:not(#run-{number})")
    rules += [f"body:has(#show-{kind}:checked) .wide:not([data-view={kind}])" for kind in VIEWS]
    page = (HERE / "template.html").read_text(encoding="utf-8")
    for name, value in {
        "people": str(len(contacts)),
        "budgets": radios("budget", {f"b{n}": label for n, (_, label) in enumerate(BUDGETS)}, f"b{[b for b, _ in BUDGETS].index(CHOSEN)}"),
        "views": radios("show", {f"show-{kind}": label for kind, label in VIEWS.items()}, "show-mobile"),
        "runs": "\n".join(sections),
        "hide": ",\n".join(rules),
    }.items():
        page = page.replace("{{" + name + "}}", value)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "index.html"
    target.write_text(page, encoding="utf-8", newline="\n")
    return target
