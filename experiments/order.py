"""Which is better on a tight budget: finishing one person at a time, or the whole list one price at a time?

Runs both on 150 made-up lists. Run it with: python experiments/order.py
"""

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from waterfall_enrich.emails import EmailWaterfall
from waterfall_enrich.engine import Budget, Contact
from waterfall_enrich.simulate import COMPANIES, sources

LISTS = 150
LETTERS = "abcdefghijklmnopqrstuvwxyz"


def made_up_list(seed):
    pick = random.Random(seed)
    word = lambda: "".join(pick.choices(LETTERS, k=6)).title()
    people = [Contact(word(), word(), domain) for domain in COMPANIES for _ in range(pick.randint(1, 7))]
    pick.shuffle(people)
    return people


def main():
    lists = [made_up_list(seed) for seed in range(LISTS)]
    people = sum(map(len, lists))
    print(f"{LISTS} lists, {people} people\n\n{'Budget':<10}{'One person at a time':>22}{'Whole list by price':>22}")
    for budget in ("0.05", "0.10", "0.20", "0.30", "0.50", "5"):
        shares = []
        for one_by_one in (True, False):
            verified = 0
            for contacts in lists:
                finders, verifier = sources(contacts)
                results = EmailWaterfall(finders, verifier, Budget(budget), one_by_one=one_by_one).run(contacts)
                verified += sum(r.status == "verified" for r in results)
            shares.append(f"{verified / people:.0%}")
        print(f"{'no limit' if budget == '5' else '$' + budget:<10}{shares[0]:>22}{shares[1]:>22}")


if __name__ == "__main__":
    main()
