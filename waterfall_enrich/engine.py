"""The waterfall: ask the cheapest source first and stop at the first verified answer.

emails.py and mobiles.py add what is special about each.

Three promises, each covered by tests:

* A paid call is made only if its full price still fits in the budget.
* Once an answer is verified, nobody else is asked about that person.
* The same question is never paid for twice.
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from decimal import Decimal

FREE = Decimal(0)
FAILURES_BEFORE_OFF = 3


class ProviderOff(Exception):
    """Bad key or no credits left. Nothing was charged, and asking again will not help."""


class Unanswered(Exception):
    """A timeout or server error. We cannot tell whether it was charged."""


class NotEnough(Exception):
    """This source needs a detail we do not have, such as a LinkedIn link. It was not called."""


class OptedOut(Exception):
    """This person asked not to have their data processed."""


@dataclass(frozen=True)
class Contact:
    first: str
    last: str
    domain: str
    linkedin: str = ""
    email: str = ""

    @property
    def named(self):
        return bool(self.first and self.last and self.domain)

    @property
    def key(self):
        return "|".join((self.first, self.last, self.domain)).lower()

    @property
    def ids(self):
        """Every way to recognise this person, the surest first."""
        return tuple(i.lower() for i in (self.linkedin, self.key if self.named else "", self.email) if i)


@dataclass(frozen=True)
class Found:
    value: str  # the email address or mobile number
    check: str = "unchecked"  # "valid", "wrong", "risky" or "unchecked"


@dataclass(frozen=True)
class Attempt:
    source: str
    outcome: str  # verified, risky, wrong, nothing, skipped, budget, failed, off, opted_out
    cost: Decimal = FREE
    value: str = ""
    cached: bool = False


@dataclass
class Result:
    contact: Contact
    status: str = "not_found"  # verified, risky, not_found, no_answer, budget, opted_out, missing_input
    value: str = ""
    source: str = ""
    attempts: list = field(default_factory=list)

    @property
    def cost(self):
        return sum((a.cost for a in self.attempts), FREE)

    def opt_out(self):
        self.status, self.value, self.source = "opted_out", "", ""


class Budget:
    """Holds the full price before each call, then settles for what it really cost."""

    def __init__(self, limit):
        self.limit = Decimal(limit)
        self.spent = FREE
        self._held = FREE
        self._change = threading.Condition()

    def hold(self, amount):
        with self._change:
            while self.spent + self._held + amount > self.limit:
                if self.spent + amount > self.limit:
                    return False
                # Another call is holding money it may give back, so wait for it.
                self._change.wait()
            self._held += amount
            return True

    def settle(self, held, cost):
        if cost > held:
            raise ValueError("a call cost more than was held for it")
        with self._change:
            self._held -= held
            self.spent += cost
            self._change.notify_all()


class NoCache:
    def get(self, source, key):
        return False, None

    def put(self, source, key, value):
        pass

    def forget(self, keys):
        pass


class Waterfall:
    patterns = None  # Only emails can be guessed.

    def __init__(self, finders, verifier, budget, cache=None, workers=1, keep_order=False, one_by_one=False):
        self.finders = list(finders) if keep_order else sorted(finders, key=lambda f: f.price)
        self.verifier = verifier
        self.budget = budget
        self.cache = cache or NoCache()
        self.workers = workers
        self.one_by_one = one_by_one  # Only here so experiments/order.py can compare the two.
        self.off = {}
        self._failures = {}
        self._lock = threading.Lock()

    @property
    def steps(self):
        return self.finders

    # What emails.py and mobiles.py fill in.

    def _ready(self, contact):
        """Do we know enough to look this person up at all?"""
        raise NotImplementedError

    def _tidy(self, value):
        """The answer in its standard form, or nothing if it makes no sense."""
        raise NotImplementedError

    def _key(self, contact):
        """What answers about this person are saved under."""
        raise NotImplementedError

    def _group(self, contact):
        """People in the same group are handled one after another."""
        return self._key(contact)

    def _shortcut(self, result):
        """A cheaper way to finish this person before asking anyone."""
        return False

    def _learn(self, contact, value):
        pass

    def _uncertain(self, contact):
        pass

    def worst_case(self, contacts):
        """The most this list could cost if every source were asked about everyone."""
        check = self.verifier.price if self.verifier else FREE
        each = sum((s.price + (check if s.needs_check else FREE) for s in self.steps), FREE)
        return each * len(contacts)

    def run(self, contacts):
        """Works through the list one price level at a time.

        Finishing each person before starting the next would spend the budget on the
        hardest names at the top of the list. Asking the cheapest source about everybody
        first means the money runs out on the expensive leftovers instead.
        """
        results = [self._start(contact) for contact in contacts]
        for group in [[r] for r in results] if self.one_by_one else [results]:
            for finder in self.finders:
                self._round(group, finder)
        self._round(results, None)  # Something learned late can still help someone earlier.
        for result in results:
            outcomes = {a.outcome for a in result.attempts}
            if result.status == "not_found" and "budget" in outcomes:
                result.status = "budget"
            elif result.status == "not_found" and outcomes <= {"skipped", "off", "failed"}:
                result.status = "no_answer"  # Nobody said this person cannot be found.
        return results

    def _start(self, contact):
        result = Result(contact)
        if not self._ready(contact):
            result.status = "missing_input"
        elif any(self.cache.get("opted_out", i)[0] for i in contact.ids):
            result.status = "opted_out"
        return result

    def _round(self, results, finder):
        # Each group is handled by one worker, in order, so what is learned from the first
        # person is ready for the next. Different groups run side by side.
        groups = {}
        for result in results:
            if result.status in ("not_found", "risky"):
                groups.setdefault(self._group(result.contact), []).append(result)

        def work(group):
            for result in group:
                if not self._shortcut(result) and finder:
                    self._step(result, finder)

        if self.workers == 1 or len(groups) < 2:
            for group in groups.values():
                work(group)
            return
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            for job in [pool.submit(work, group) for group in groups.values()]:
                job.result()

    def _step(self, result, step):
        """Asks one source about one person. Returns True when that person is finished."""
        attempt = self._try(step, result.contact)
        if attempt.outcome == "budget" and any(a == attempt for a in result.attempts):
            return False
        result.attempts.append(attempt)
        if attempt.outcome == "verified":
            result.status, result.value, result.source = "verified", attempt.value, step.name
            self._learn(result.contact, attempt.value)
            return True
        if attempt.outcome == "opted_out":
            # Erase what earlier sources said, and remember only that this person said no.
            self.cache.forget([*result.contact.ids, *(a.value for a in result.attempts if a.value)])
            for known_as in result.contact.ids:
                self.cache.put("opted_out", known_as, True)
            result.opt_out()
            return True
        if attempt.outcome == "risky" and not result.value:
            # Worth keeping if nothing better turns up, but not worth stopping for.
            result.status, result.value, result.source = "risky", attempt.value, step.name
        return False

    def _try(self, step, contact):
        if step.name in self.off:
            return Attempt(step.name, "off")
        known, found = self.cache.get(step.name, self._key(contact))
        if step is self.patterns:
            known, found = True, step.find(contact)

        must_check = self._must_check(step, known, found)
        held = (FREE if known else step.price) + (self.verifier.price if must_check else FREE)
        if not self.budget.hold(held):
            return Attempt(step.name, "budget")

        cost = FREE
        try:
            if not known:
                try:
                    found = step.find(contact)
                except Unanswered as error:
                    cost += step.price  # It may have been charged, so count it.
                    self._failed(step, error)
                    return Attempt(step.name, "failed", cost)
                self._failures[step.name] = 0
                if found or step.charge == "call":
                    cost += step.price  # Paid for, even if it turns out to be nonsense.
                if found:
                    value = self._tidy(found.value)
                    found = replace(found, value=value) if value else None
                self.cache.put(step.name, self._key(contact), found)
                if found and found.check == "valid":
                    self.cache.put("check", found.value, "valid")
            if not found:
                return Attempt(step.name, "nothing", cost, cached=known)

            check = found.check
            if check == "unchecked":
                check, paid = self._verify(found.value, contact, may_pay=must_check)
                cost += paid
            if step is self.patterns and check == "unknown":
                return Attempt(step.name, "failed", cost)  # Our own guess is worth nothing unchecked.
            outcome = {"valid": "verified", "wrong": "wrong"}.get(check, "risky")
            return Attempt(step.name, outcome, cost, found.value, cached=known and not cost)
        except ProviderOff as error:
            self._switch_off(step, error)
            return Attempt(step.name, "off", cost)
        except NotEnough:
            return Attempt(step.name, "skipped")
        except OptedOut:
            return Attempt(step.name, "opted_out", cost)
        finally:
            self.budget.settle(held, cost)

    def _must_check(self, step, known, found):
        if not self.verifier or self.verifier.name in self.off or not step.needs_check:
            return False
        if not known:
            return True
        return bool(found) and found.check == "unchecked" and not self.cache.get("check", found.value)[0]

    def _verify(self, value, contact, may_pay):
        """Returns valid, wrong, risky or unknown, and what the check cost."""
        known, check = self.cache.get("check", value)
        if known:
            return check, FREE
        if not may_pay:
            return "unknown", FREE
        try:
            check = self.verifier.check(value)
        except Unanswered as error:
            self._failed(self.verifier, error)
            return "unknown", self.verifier.price
        except ProviderOff as error:
            self._switch_off(self.verifier, error)
            return "unknown", FREE
        self._failures[self.verifier.name] = 0
        if check != "unknown":
            self.cache.put("check", value, check)
        if check == "risky":
            self._uncertain(contact)
        return check, self.verifier.price

    def _failed(self, source, error):
        with self._lock:
            self._failures[source.name] = self._failures.get(source.name, 0) + 1
            if self._failures[source.name] >= FAILURES_BEFORE_OFF:
                self.off.setdefault(source.name, f"failed {FAILURES_BEFORE_OFF} times in a row: {error}")

    def _switch_off(self, source, error):
        with self._lock:
            self.off.setdefault(source.name, str(error))


def summarize(waterfall, results):
    """What each step did, for the report and the demo page."""
    rows = []
    for step in waterfall.steps:
        attempts = [a for r in results for a in r.attempts if a.source == step.name]
        asked = [a for a in attempts if a.outcome not in ("skipped", "budget", "off")]
        verified = sum(a.outcome == "verified" for a in asked)
        spent = sum((a.cost for a in attempts), FREE)
        rows.append({
            "name": step.name,
            "price": step.price,
            "reached": len(attempts),
            "asked": len(asked),
            "verified": verified,
            "spent": spent,
            "each": spent / verified if verified else None,
        })
    return rows
