"""Builds the demo page: the real engine, run on made-up people at several budgets."""

import html
from decimal import Decimal
from pathlib import Path

from .engine import FREE, Budget, Waterfall, summarize
from .simulate import sources

HERE = Path(__file__).parent
BUDGETS = [("0.05", "$0.05"), ("0.10", "$0.10"), ("0.20", "$0.20"), ("0.30", "$0.30"), ("5", "No limit")]
CHOSEN = "0.10"
OPTED_OUT = ["victor|lam|tidemarkhealth.example"]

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


def cents(value):
    return f"${value:.3f}" if value else "$0"


def ask_everyone(contacts):
    """What the same list costs without a waterfall: every source, every person."""
    finders, verifier = sources(contacts)
    total = FREE
    for finder in finders:
        for contact in contacts:
            found = finder.find(contact)
            if found:
                total += finder.price + (verifier.price if found.check == "unchecked" else FREE)
    return total


def cell(result, step):
    attempt = next((a for a in reversed(result.attempts) if a.source == step), None)
    if not attempt:
        return '<td class="blank"><span class="sr">Not asked</span></td>'
    word, path = CELLS[attempt.outcome]
    mark = f'<svg viewBox="0 0 16 16" aria-hidden="true"><path d="{path}"/></svg>' if path else ""
    return f'<td data-is="{attempt.outcome}"><span class="cell">{mark}{word}</span></td>'


def row(result, steps):
    e = html.escape
    person = result.contact
    ending = e(result.email) if result.status == "verified" else ENDINGS[result.status]
    return (
        f'<tr><th scope="row">{e(person.first)} {e(person.last)}<span>{e(person.domain.removesuffix(".example"))}</span></th>'
        + "".join(cell(result, s["name"]) for s in steps)
        + f'<td class="{"email" if result.status == "verified" else "ending"}">{ending}</td><td class="cost">{cents(result.cost)}</td></tr>'
    )


def section(number, label, waterfall, results, everyone):
    steps = summarize(waterfall, results)
    verified = sum(r.status == "verified" for r in results)
    spent = waterfall.budget.spent
    heads = "".join(
        f'<th scope="col"><div class="fall" style="--asked:{s["asked"] / len(results):.3f};--share:{s["verified"] / max(1, s["asked"]):.3f}"><i></i></div>'
        f'{html.escape(s["name"])}<span>{"Free guess, " + cents(waterfall.verifier.price) + " to check" if not s["price"] else cents(s["price"]) + " each"}</span>'
        f'<span>{s["asked"]} asked, {s["verified"]} verified</span></th>'
        for s in steps
    )
    return f"""<section class="run" id="run-{number}" aria-label="Results with a budget of {label}">
<dl><div><dt>Verified emails</dt><dd>{verified} of {len(results)}</dd></div>
<div><dt>Spent</dt><dd>{cents(spent)}</dd></div>
<div><dt>Per verified email</dt><dd>{f"${spent / verified:.4f}" if verified else "None yet"}</dd></div>
<div><dt>Every source, every person</dt><dd>{cents(everyone)}</dd></div></dl>
<div class="wide" tabindex="0" role="region" aria-label="Each person, source by source"><table>
<thead><tr><th scope="col">Person</th>{heads}<th scope="col">Result</th><th scope="col" class="cost">Cost</th></tr></thead>
<tbody>{"".join(row(r, steps) for r in results)}</tbody></table></div></section>"""


def build(folder):
    from .__main__ import read_contacts

    _, _, contacts = read_contacts(HERE / "demo.csv")
    everyone = ask_everyone(contacts)
    choices, sections, rules = [], [], []
    for number, (limit, label) in enumerate(BUDGETS):
        finders, verifier = sources(contacts, OPTED_OUT)
        waterfall = Waterfall(finders, verifier, Budget(Decimal(limit)))
        results = waterfall.run(contacts)
        choices.append(
            f'<label><input type="radio" name="budget" id="b{number}"{" checked" if limit == CHOSEN else ""}><span>{label}</span></label>'
        )
        sections.append(section(number, label, waterfall, results, everyone))
        rules.append(f"body:has(#b{number}:checked) .run:not(#run-{number})")
    page = (HERE / "template.html").read_text(encoding="utf-8")
    for name, value in {
        "people": str(len(contacts)), "choices": "".join(choices), "runs": "\n".join(sections), "hide": ",\n".join(rules),
    }.items():
        page = page.replace("{{" + name + "}}", value)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "index.html"
    target.write_text(page, encoding="utf-8", newline="\n")
    return target
