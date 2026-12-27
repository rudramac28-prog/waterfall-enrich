import json
import random
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from tests.test_engine import Checker, Finder, valid
from waterfall_enrich.cache import Cache
from waterfall_enrich.emails import EmailWaterfall
from waterfall_enrich.engine import Budget, Contact, Found, NotEnough, OptedOut, ProviderOff, summarize
from waterfall_enrich.mobiles import MobileWaterfall, find_both, tidy_number
from waterfall_enrich.simulate import COMPANIES, mobile_sources, sources

ANA = Contact("Ana", "Ruiz", "acme.example", "https://www.linkedin.com/in/example-ana")
BEN = Contact("Ben", "Cole", "acme.example")
MOBILE, OTHER, OFFICE = "+447700900123", "+447700900456", "+442079460001"


def run(finders, contacts, budget="10", checker=None, **options):
    waterfall = MobileWaterfall(finders, checker, Budget(budget), **options)
    return waterfall, waterfall.run(contacts)


class Numbers(unittest.TestCase):
    def test_every_common_spelling_becomes_one_form(self):
        for text in ("+1 (415) 555-0142", "+1 415.555.0142", "0014155550142", "14155550142", " +14155550142 "):
            self.assertEqual(tidy_number(text), "+14155550142", text)

    def test_unusable_numbers_are_dropped(self):
        for text in ("", "+1 415-5**-****", "415 555 0142", "07700 900123", "+44", "+1 415 555 0142 ext 9", "=1+1"):
            self.assertEqual(tidy_number(text), "", text)


class LineCheck(unittest.TestCase):
    def test_an_office_landline_does_not_end_the_search(self):
        cheap = Finder("Cheap", "0.05", {ANA: Found(OFFICE)}, needs_check=True)
        dear = Finder("Dear", "0.25", {ANA: valid(MOBILE)})
        waterfall, [ana] = run([dear, cheap], [ANA], checker=Checker("0.01", {OFFICE: "wrong"}))
        self.assertEqual((ana.status, ana.value, ana.source), ("verified", MOBILE, "Dear"))
        self.assertEqual(waterfall.budget.spent, Decimal("0.31"))

    def test_a_landline_is_never_reported_as_the_mobile(self):
        cheap = Finder("Cheap", "0.05", {ANA: Found(OFFICE)}, needs_check=True)
        _, [ana] = run([cheap], [ANA], checker=Checker(answers={OFFICE: "wrong"}))
        self.assertEqual((ana.status, ana.value), ("not_found", ""))

    def test_the_same_office_number_is_checked_once(self):
        cheap = Finder("Cheap", "0.05", {ANA: Found(OFFICE), BEN: Found("+44 20 7946 0001")}, needs_check=True)
        checker = Checker(answers={OFFICE: "wrong"})
        with tempfile.TemporaryDirectory() as folder:
            cache = Cache(Path(folder) / "c.sqlite")
            run([cheap], [ANA, BEN], checker=checker, cache=cache)
            cache.close()
        self.assertEqual(checker.checked, [OFFICE])

    def test_without_a_checker_the_number_stays_uncertain(self):
        _, [ana] = run([Finder("Cheap", "0.05", {ANA: Found(MOBILE)}, needs_check=True)], [ANA])
        self.assertEqual((ana.status, ana.value), ("risky", MOBILE))


class Inputs(unittest.TestCase):
    def test_a_source_that_needs_linkedin_is_skipped_for_free(self):
        picky = Finder("Picky", "0.05", {BEN: NotEnough()})
        waterfall, [ben] = run([picky, Finder("Next", "0.25", {BEN: valid(MOBILE)})], [BEN])
        self.assertEqual((ben.status, waterfall.budget.spent), ("verified", Decimal("0.25")))
        self.assertEqual(summarize(waterfall, [ben])[0]["asked"], 0)

    def test_nobody_could_be_asked_is_not_the_same_as_not_found(self):
        _, [ben] = run([Finder("Picky", "0.05", {BEN: NotEnough()}), Finder("Broken", "0.06", {BEN: ProviderOff("key not accepted")})], [BEN])
        self.assertEqual(ben.status, "no_answer")

    def test_a_linkedin_link_alone_is_enough(self):
        link = Contact("", "", "", "https://www.linkedin.com/in/example-cam")
        _, results = run([Finder("Finder", "0.05", {link: valid(MOBILE)})], [link, Contact("Cam", "", "")])
        self.assertEqual([r.status for r in results], ["verified", "missing_input"])


class Both(unittest.TestCase):
    def go(self, emails, mobiles, contacts, budget="10", checker=None, line=None, **options):
        self.budget = Budget(budget)
        return find_both(
            EmailWaterfall(emails, checker, self.budget, **options), MobileWaterfall(mobiles, line, self.budget, **options), contacts
        )

    def test_a_verified_email_is_passed_on_and_an_uncertain_one_is_not(self):
        phones = Finder("Phones", "0.25")
        emails = Finder("Emails", "0.01", {ANA: valid("ana@acme.example"), BEN: Found("ben@acme.example", "risky")})
        self.go([emails], [phones], [ANA, BEN])
        self.assertEqual([c.email for c in phones.asked], ["ana@acme.example", ""])

    def test_emails_are_paid_for_before_any_mobile(self):
        emails = Finder("Emails", "0.01", {ANA: valid("ana@acme.example"), BEN: valid("ben@acme.example")})
        by_email, by_mobile = self.go([emails], [Finder("Phones", "0.25", {ANA: valid(MOBILE)})], [ANA, BEN], budget="0.26")
        self.assertEqual([r.status for r in by_email + by_mobile], ["verified", "verified", "budget", "budget"])

    def test_an_opt_out_on_either_side_clears_both(self):
        phones = Finder("Phones", "0.25", {BEN: valid(OTHER)})
        by_email, by_mobile = self.go([Finder("Emails", "0.01", {ANA: OptedOut()})], [phones], [ANA, BEN])
        self.assertEqual([(r.status, r.value) for r in by_mobile], [("opted_out", ""), ("verified", OTHER)])
        self.assertEqual(phones.asked, [BEN])

        class Refuses(Finder):
            def find(self, contact):
                raise OptedOut

        by_email, by_mobile = self.go([Finder("Emails", "0.01", {ANA: valid("ana@acme.example")})], [Refuses("Phones", "0.25")], [ANA])
        self.assertEqual([(r.status, r.value) for r in by_email + by_mobile], [("opted_out", "")] * 2)

    def test_random_runs_share_one_budget_and_never_pass_it(self):
        for seed in range(60):
            pick = random.Random(seed)
            contacts = [Contact(f"A{chr(97 + i % 26)}", f"B{chr(97 + pick.randrange(26))}", d) for i, d in enumerate(pick.choices(list(COMPANIES), k=40))]
            limit, workers = Decimal(pick.randrange(0, 5000)) / 1000, pick.choice([1, 8])
            budget = Budget(limit)
            emails = EmailWaterfall(*sources(contacts), budget, workers=workers)
            mobiles = MobileWaterfall(*mobile_sources(), budget, workers=workers)
            by_email, by_mobile = find_both(emails, mobiles, contacts)
            with self.subTest(seed=seed):
                self.assertLessEqual(budget.spent, limit)
                self.assertEqual(budget.spent, sum(r.cost for r in by_email + by_mobile))
                self.assertEqual(budget._held, 0)
                self.assertFalse([r.value for r in by_mobile if r.value and not r.value.startswith("+447")])


class Memory(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Cache(Path(folder.name) / "cache.sqlite")
        self.addCleanup(self.cache.close)

    def test_a_second_run_costs_nothing(self):
        phones = Finder("Phones", "0.05", {ANA: Found(MOBILE)}, needs_check=True)
        checker = Checker(answers={MOBILE: "valid"})
        run([phones], [ANA, BEN], checker=checker, cache=self.cache)
        waterfall, results = run([phones], [ANA, BEN], budget="0", checker=checker, cache=self.cache)
        self.assertEqual((waterfall.budget.spent, [r.status for r in results]), (0, ["verified", "not_found"]))

    def test_adding_a_linkedin_link_later_asks_again(self):
        phones = Finder("Phones", "0.05")
        run([phones], [BEN], cache=self.cache)
        run([phones], [Contact("Ben", "Cole", "acme.example", "https://www.linkedin.com/in/example-ben")], cache=self.cache)
        self.assertEqual(len(phones.asked), 2)

    def test_an_opt_out_is_remembered_by_name_and_by_link(self):
        run([Finder("Phones", "0.05", {ANA: OptedOut()})], [ANA], cache=self.cache)
        same_person = [Contact("Ana", "Ruiz", "acme.example"), Contact("", "", "", ANA.linkedin)]
        phones = Finder("Phones", "0.05")
        _, results = run([phones], same_person, cache=self.cache)
        self.assertEqual(([r.status for r in results], phones.asked), (["opted_out"] * 2, []))

    def test_answers_saved_by_the_first_version_still_count(self):
        old = json.dumps({"email": "ana@acme.example", "check": "valid"})
        with self.cache._db:
            self.cache._db.execute("INSERT INTO answers VALUES (?, ?, ?, ?)", ("Emails", ANA.key, old, self.cache._clock()))
        self.assertEqual(self.cache.get("Emails", ANA.key), (True, Found("ana@acme.example", "valid")))


if __name__ == "__main__":
    unittest.main()
