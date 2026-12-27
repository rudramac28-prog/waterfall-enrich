import random
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from waterfall_enrich.cache import Cache
from waterfall_enrich.emails import EmailWaterfall, KnownPattern
from waterfall_enrich.engine import Budget, Contact, Found, OptedOut, ProviderOff, Unanswered, summarize
from waterfall_enrich.simulate import COMPANIES, sources

ANA = Contact("Ana", "Ruiz", "acme.example")
BEN = Contact("Ben", "Cole", "acme.example")
CAM = Contact("Cam", "Diaz", "other.example")


class Finder:
    """Answers from a dictionary. A value that is an exception is raised."""

    def __init__(self, name, price, answers=(), needs_check=False, charge="found"):
        self.name, self.price, self.needs_check, self.charge = name, Decimal(price), needs_check, charge
        self.answers, self.asked = dict(answers), []

    def find(self, contact):
        self.asked.append(contact)
        answer = self.answers.get(contact)
        if isinstance(answer, Exception):
            raise answer
        return answer


class Checker:
    name, charge = "Checker", "call"

    def __init__(self, price="0.001", answers=()):
        self.price, self.answers, self.checked = Decimal(price), dict(answers), []

    def check(self, email):
        self.checked.append(email)
        answer = self.answers.get(email, "wrong")
        if isinstance(answer, Exception):
            raise answer
        return answer


def valid(email):
    return Found(email, "valid")


def run(finders, contacts, budget="10", checker=None, **options):
    waterfall = EmailWaterfall(finders, checker, Budget(budget), **options)
    return waterfall, waterfall.run(contacts)


class Order(unittest.TestCase):
    def test_cheapest_is_asked_first_and_a_hit_stops_the_search(self):
        dear, cheap = Finder("Dear", "0.05"), Finder("Cheap", "0.01", {ANA: valid("ana@acme.example")})
        _, [result] = run([dear, cheap], [ANA])
        self.assertEqual((result.status, result.value, result.source), ("verified", "ana@acme.example", "Cheap"))
        self.assertEqual(dear.asked, [])

    def test_keep_order_uses_the_order_given(self):
        dear, cheap = Finder("Dear", "0.05", {ANA: valid("ana@acme.example")}), Finder("Cheap", "0.01")
        run([dear, cheap], [ANA], keep_order=True)
        self.assertEqual(cheap.asked, [])

    def test_whole_list_gets_the_cheap_source_before_anyone_gets_the_dear_one(self):
        cheap = Finder("Cheap", "0.01", {CAM: valid("cam@other.example")})
        dear = Finder("Dear", "0.05", {ANA: valid("ana@acme.example")})
        _, results = run([cheap, dear], [ANA, CAM], budget="0.05")
        self.assertEqual([r.status for r in results], ["budget", "verified"])

    def test_an_uncertain_email_is_kept_but_the_search_goes_on(self):
        cheap = Finder("Cheap", "0.01", {ANA: Found("ana@acme.example", "risky"), BEN: Found("ben@acme.example", "risky")})
        dear = Finder("Dear", "0.05", {ANA: valid("ana.ruiz@acme.example")})
        _, [ana, ben] = run([cheap, dear], [ANA, BEN])
        self.assertEqual((ana.status, ana.value), ("verified", "ana.ruiz@acme.example"))
        self.assertEqual((ben.status, ben.value), ("risky", "ben@acme.example"))


class Money(unittest.TestCase):
    def test_a_miss_is_free_when_the_source_charges_per_email(self):
        waterfall, _ = run([Finder("Fair", "0.05")], [ANA])
        self.assertEqual(waterfall.budget.spent, 0)

    def test_a_miss_is_paid_when_the_source_charges_per_call(self):
        waterfall, _ = run([Finder("Per call", "0.05", charge="call")], [ANA])
        self.assertEqual(waterfall.budget.spent, Decimal("0.05"))

    def test_no_call_is_made_unless_finder_and_check_both_fit(self):
        finder = Finder("Finder", "0.01", {ANA: Found("ana@acme.example")}, needs_check=True)
        _, [result] = run([finder], [ANA], budget="0.0109", checker=Checker("0.001"))
        self.assertEqual((result.status, finder.asked), ("budget", []))

    def test_a_timeout_is_counted_as_paid(self):
        waterfall, [result] = run([Finder("Slow", "0.05", {ANA: Unanswered("no answer")})], [ANA])
        self.assertEqual((waterfall.budget.spent, result.status), (Decimal("0.05"), "no_answer"))

    def test_budget_refuses_to_settle_for_more_than_it_held(self):
        budget = Budget("1")
        budget.hold(Decimal("0.1"))
        with self.assertRaises(ValueError):
            budget.settle(Decimal("0.1"), Decimal("0.2"))

    def test_random_runs_never_pass_the_budget_and_the_sums_agree(self):
        for seed in range(60):
            pick = random.Random(seed)
            contacts = [Contact(f"A{chr(97 + i % 26)}", f"B{chr(97 + pick.randrange(26))}", d) for i, d in enumerate(pick.choices(list(COMPANIES), k=40))]
            finders, verifier = sources(contacts)
            limit = Decimal(pick.randrange(0, 400)) / 1000
            waterfall, results = run(finders, contacts, limit, verifier, workers=pick.choice([1, 8]))
            with self.subTest(seed=seed):
                self.assertLessEqual(waterfall.budget.spent, limit)
                self.assertEqual(waterfall.budget.spent, sum(r.cost for r in results))
                self.assertEqual(waterfall.budget.spent, sum(s["spent"] for s in summarize(waterfall, results)))
                self.assertEqual(waterfall.budget._held, 0)
                self.assertLessEqual(waterfall.budget.spent, waterfall.worst_case(contacts))


class Patterns(unittest.TestCase):
    def test_a_verified_colleague_makes_the_next_one_cheap(self):
        finder = Finder("Finder", "0.05", {ANA: valid("ana.ruiz@acme.example")})
        waterfall, [_, ben] = run([finder], [ANA, BEN], checker=Checker(answers={"ben.cole@acme.example": "valid"}))
        self.assertEqual((ben.value, ben.source, finder.asked), ("ben.cole@acme.example", "Known pattern", [ANA]))
        self.assertEqual(waterfall.budget.spent, Decimal("0.051"))

    def test_a_pattern_found_late_helps_someone_already_missed(self):
        finder = Finder("Finder", "0.05", {BEN: valid("ben.cole@acme.example")})
        _, [ana, _] = run([finder], [ANA, BEN], checker=Checker(answers={"ana.ruiz@acme.example": "valid"}))
        self.assertEqual((ana.status, ana.source), ("verified", "Known pattern"))

    def test_a_wrong_guess_is_checked_once_and_not_used(self):
        finder = Finder("Finder", "0.05", {ANA: valid("ana.ruiz@acme.example")})
        checker = Checker()
        _, [_, ben] = run([finder, Finder("Dear", "0.09")], [ANA, BEN], checker=checker)
        self.assertEqual((ben.status, ben.value, checker.checked), ("not_found", "", ["ben.cole@acme.example"]))

    def test_names_become_plain_letters(self):
        patterns = KnownPattern()
        patterns.learn(ANA, "ana.ruiz@acme.example")
        guess = patterns.find(Contact("José", "O'Núñez-Day", "acme.example"))
        self.assertEqual(guess.value, "jose.onunezday@acme.example")
        self.assertEqual(patterns.find(Contact("Øyvind", "Strauß", "acme.example")).value, "oyvind.strauss@acme.example")
        self.assertIsNone(patterns.find(Contact("王", "伟", "acme.example")))


class Trouble(unittest.TestCase):
    def test_a_bad_key_switches_one_source_off_and_the_rest_carry_on(self):
        broken = Finder("Broken", "0.01", {ANA: ProviderOff("key not accepted"), CAM: ProviderOff("key not accepted")})
        works = Finder("Works", "0.02", {ANA: valid("ana@acme.example"), CAM: valid("cam@other.example")})
        waterfall, results = run([broken, works], [ANA, CAM])
        self.assertEqual([r.status for r in results], ["verified", "verified"])
        self.assertEqual((len(broken.asked), waterfall.off), (1, {"Broken": "key not accepted"}))

    def test_three_failures_in_a_row_switch_a_source_off(self):
        contacts = [Contact("A", chr(98 + i) * 3, f"c{i}.example") for i in range(6)]
        slow = Finder("Slow", "0.01", {c: Unanswered("no answer") for c in contacts})
        waterfall, _ = run([slow], contacts)
        self.assertEqual((len(slow.asked), waterfall.budget.spent), (3, Decimal("0.03")))

    def test_an_opt_out_stops_everything_and_drops_what_was_found(self):
        first = Finder("First", "0.01", {ANA: Found("ana@acme.example", "risky")})
        second, third = Finder("Second", "0.02", {ANA: OptedOut()}), Finder("Third", "0.03")
        _, [result] = run([first, second, third], [ANA])
        self.assertEqual((result.status, result.value, third.asked), ("opted_out", "", []))

    def test_missing_details_cost_nothing(self):
        finder = Finder("Finder", "0.01")
        _, results = run([finder], [Contact("Ana", "", "acme.example"), Contact("Ana", "Ruiz", "")])
        self.assertEqual(({r.status for r in results}, finder.asked), ({"missing_input"}, []))

    def test_a_broken_checker_leaves_the_email_uncertain(self):
        finder = Finder("Finder", "0.01", {ANA: Found("ana@acme.example")}, needs_check=True)
        _, [result] = run([finder], [ANA], checker=Checker(answers={"ana@acme.example": ProviderOff("no credits left")}))
        self.assertEqual((result.status, result.cost), ("risky", Decimal("0.01")))

    def test_a_guess_nobody_could_check_is_never_reported(self):
        for trouble in (Unanswered("no answer"), ProviderOff("no credits left"), "unknown"):
            finder = Finder("Finder", "0.05", {ANA: valid("ana.ruiz@acme.example")})
            _, [_, ben] = run([finder], [ANA, BEN], checker=Checker(answers={"ben.cole@acme.example": trouble}))
            with self.subTest(trouble=trouble):
                self.assertEqual((ben.status, ben.value), ("not_found", ""))

    def test_nonsense_from_a_source_is_ignored_but_still_counted_as_paid(self):
        _, [result] = run([Finder("Odd", "0.01", {ANA: valid("=cmd|calc")})], [ANA])
        self.assertEqual((result.status, result.cost), ("not_found", Decimal("0.01")))


class Memory(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = 1_000_000.0
        self.cache = Cache(Path(folder.name) / "cache.sqlite", days=90, clock=lambda: self.now)
        self.addCleanup(self.cache.close)

    def test_a_second_run_costs_nothing_and_works_with_no_budget(self):
        finder = Finder("Finder", "0.05", {ANA: Found("ana@acme.example")}, needs_check=True, charge="call")
        checker = Checker(answers={"ana@acme.example": "valid"})
        _, first = run([finder], [ANA, CAM], checker=checker, cache=self.cache)
        waterfall, second = run([finder], [ANA, CAM], budget="0", checker=checker, cache=self.cache)
        self.assertEqual([r.status for r in first], [r.status for r in second])
        self.assertEqual((waterfall.budget.spent, len(finder.asked), len(checker.checked)), (0, 2, 1))

    def test_the_same_person_twice_in_one_list_is_paid_once(self):
        finder = Finder("Finder", "0.05", {ANA: valid("ana@acme.example")})
        waterfall, results = run([finder], [ANA, ANA], cache=self.cache, workers=8)
        self.assertEqual((waterfall.budget.spent, [r.status for r in results]), (Decimal("0.05"), ["verified"] * 2))

    def test_an_opt_out_erases_what_was_saved(self):
        first = Finder("First", "0.01", {ANA: Found("ana@acme.example")}, needs_check=True)
        second = Finder("Second", "0.02", {ANA: OptedOut()})
        run([first, second], [ANA], checker=Checker(answers={"ana@acme.example": "risky"}), cache=self.cache)
        self.assertEqual((self.cache.get("First", ANA.key)[0], self.cache.get("check", "ana@acme.example")[0]), (False, False))
        self.assertTrue(self.cache.get("opted_out", ANA.key)[0])

    def test_a_repeat_costs_nothing_even_when_a_pattern_gets_there_first(self):
        finder = Finder("Finder", "0.05", {ANA: valid("ana.ruiz@acme.example"), BEN: valid("ben.cole@acme.example")})
        run([finder], [ANA], cache=self.cache)
        run([finder], [BEN], cache=self.cache)
        waterfall, results = run([finder], [ANA, BEN], checker=Checker(), cache=self.cache)
        self.assertEqual((waterfall.budget.spent, [r.status for r in results]), (0, ["verified"] * 2))

    def test_failures_are_not_remembered(self):
        run([Finder("Finder", "0.05", {ANA: Unanswered("no answer")})], [ANA], cache=self.cache)
        _, [result] = run([Finder("Finder", "0.05", {ANA: valid("ana@acme.example")})], [ANA], cache=self.cache)
        self.assertEqual(result.status, "verified")

    def test_answers_go_stale_but_opt_outs_do_not(self):
        run([Finder("Finder", "0.05", {ANA: OptedOut()})], [ANA, CAM], cache=self.cache)
        self.now += 91 * 86_400
        finder = Finder("Finder", "0.05", {ANA: valid("ana@acme.example"), CAM: valid("cam@other.example")})
        _, results = run([finder], [ANA, CAM], cache=self.cache)
        self.assertEqual([r.status for r in results], ["opted_out", "verified"])


if __name__ == "__main__":
    unittest.main()
