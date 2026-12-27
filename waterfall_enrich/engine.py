"""The waterfall: ask the cheapest source first and stop at the first verified email.

Three promises, each covered by tests:

* A paid call is made only if its full price still fits in the budget.
* Once an email is verified, nobody else is asked about that person.
* The same question is never paid for twice.
"""

import re
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal

FREE = Decimal(0)
EMAIL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+'-]*@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
FAILURES_BEFORE_OFF = 3
SPELLED = str.maketrans({"ß": "ss", "ø": "o", "ł": "l", "đ": "d", "æ": "ae", "œ": "oe"})


class ProviderOff(Exception):
    """Bad key or no credits left. Nothing was charged, and asking again will not help."""


class Unanswered(Exception):
    """A timeout or server error. We cannot tell whether it was charged."""


class OptedOut(Exception):
    """This person asked not to have their data processed."""


@dataclass(frozen=True)
class Contact:
    first: str
    last: str
    domain: str

    @property
    def key(self):
        return "|".join((self.first, self.last, self.domain)).lower()


@dataclass(frozen=True)
class Found:
    email: str
    check: str = "unchecked"  # "valid", "risky" (the company accepts any address) or "unchecked"


@dataclass(frozen=True)
class Attempt:
    source: str
    outcome: str  # verified, risky, wrong, nothing, budget, failed, off, opted_out
    cost: Decimal = FREE
    email: str = ""
    cached: bool = False


@dataclass
class Result:
    contact: Contact
    status: str = "not_found"  # verified, risky, not_found, budget, opted_out, missing_input
    email: str = ""
    source: str = ""
    attempts: list = field(default_factory=list)

    @property
    def cost(self):
        return sum((a.cost for a in self.attempts), FREE)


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


def plain(name):
    """José Núñez-Day becomes josenunezday."""
    letters = unicodedata.normalize("NFKD", name.lower().translate(SPELLED))
    return re.sub(r"[^a-z]", "", letters.encode("ascii", "ignore").decode())


class KnownPattern:
    """Reuses the address style already verified at the same company.

    If ana.ruiz@acme.example is verified, ben.cole@acme.example is a good guess,
    and checking a guess costs far less than buying an answer.
    """

    name = "Known pattern"
    price = FREE
    charge = "found"
    needs_check = True
    STYLES = (
        "{first}.{last}", "{f}{last}", "{first}", "{first}{last}", "{f}.{last}",
        "{first}{l}", "{first}_{last}", "{last}", "{last}.{first}", "{last}{f}",
    )

    def __init__(self):
        self._styles = {}
        self._catch_all = set()

    @staticmethod
    def _fill(style, contact):
        first, last = plain(contact.first), plain(contact.last)
        return style.format(first=first, last=last, f=first[:1], l=last[:1]) if first and last else ""

    def learn(self, contact, email):
        name, _, domain = email.lower().partition("@")
        for style in self.STYLES:
            if self._fill(style, contact) == name:
                self._styles.setdefault(contact.domain, (style, domain))
                return

    def mark_catch_all(self, domain):
        """Some companies accept mail to any address, so a check there proves nothing."""
        self._catch_all.add(domain)

    def find(self, contact):
        if contact.domain in self._catch_all or contact.domain not in self._styles:
            return None
        style, domain = self._styles[contact.domain]
        name = self._fill(style, contact)
        return Found(f"{name}@{domain}") if name else None


class NoCache:
    def get(self, source, key):
        return False, None

    def put(self, source, key, value):
        pass

    def forget(self, keys):
        pass


class Waterfall:
    def __init__(self, finders, verifier, budget, cache=None, workers=1, keep_order=False, one_by_one=False):
        self.finders = list(finders) if keep_order else sorted(finders, key=lambda f: f.price)
        self.verifier = verifier
        self.budget = budget
        self.cache = cache or NoCache()
        self.workers = workers
        self.one_by_one = one_by_one  # Only here so experiments/order.py can compare the two.
        self.patterns = KnownPattern()
        self.off = {}
        self._failures = {}
        self._lock = threading.Lock()

    @property
    def steps(self):
        return ([self.patterns] if self.verifier else []) + self.finders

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
        self._round(results, None)  # Patterns learned late can still help earlier colleagues.
        for result in results:
            if result.status == "not_found" and any(a.outcome == "budget" for a in result.attempts):
                result.status = "budget"
        return results

    def _start(self, contact):
        result = Result(contact)
        if not (contact.first and contact.last and contact.domain):
            result.status = "missing_input"
        elif self.cache.get("opted_out", contact.key)[0]:
            result.status = "opted_out"
        return result

    def _round(self, results, finder):
        # One company is handled by one worker, in order, so a pattern learned from the
        # first person is ready for the next. Different companies run side by side.
        companies = {}
        for result in results:
            if result.status in ("not_found", "risky"):
                companies.setdefault(result.contact.domain, []).append(result)

        def work(colleagues):
            for result in colleagues:
                if not self._step(result, self.patterns) and finder:
                    self._step(result, finder)

        if self.workers == 1 or len(companies) < 2:
            for colleagues in companies.values():
                work(colleagues)
            return
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            for job in [pool.submit(work, colleagues) for colleagues in companies.values()]:
                job.result()

    def _step(self, result, step):
        """Asks one source about one person. Returns True when that person is finished."""
        if step is self.patterns and (
            not self.verifier
            or self.verifier.name in self.off
            or not self.patterns.find(result.contact)
            or any(a.source == step.name and a.outcome != "budget" for a in result.attempts)
        ):
            return False
        attempt = self._try(step, result.contact)
        if attempt.outcome == "budget" and any(a == attempt for a in result.attempts):
            return False
        result.attempts.append(attempt)
        if attempt.outcome == "verified":
            result.status, result.email, result.source = "verified", attempt.email, step.name
            self.patterns.learn(result.contact, attempt.email)
            return True
        if attempt.outcome == "opted_out":
            # Erase what earlier sources said, and remember only that this person said no.
            self.cache.forget([result.contact.key, *(a.email for a in result.attempts if a.email)])
            self.cache.put("opted_out", result.contact.key, True)
            result.status, result.email, result.source = "opted_out", "", ""
            return True
        if attempt.outcome == "risky" and not result.email:
            # Worth keeping if nothing better turns up, but not worth stopping for.
            result.status, result.email, result.source = "risky", attempt.email, step.name
        return False

    def _try(self, step, contact):
        if step.name in self.off:
            return Attempt(step.name, "off")
        known, found = self.cache.get(step.name, contact.key)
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
                if found and not EMAIL.fullmatch(found.email):
                    found = None
                if found or step.charge == "call":
                    cost += step.price
                self.cache.put(step.name, contact.key, found)
                if found and found.check == "valid":
                    self.cache.put("check", found.email, "valid")
            if not found:
                return Attempt(step.name, "nothing", cost, cached=known)

            check = found.check
            if check == "unchecked":
                check, paid = self._verify(found.email, contact, may_pay=must_check)
                cost += paid
            if step is self.patterns and check == "unknown":
                return Attempt(step.name, "failed", cost)  # Our own guess is worth nothing unchecked.
            outcome = {"valid": "verified", "wrong": "wrong"}.get(check, "risky")
            return Attempt(step.name, outcome, cost, found.email, cached=known and not cost)
        except ProviderOff as error:
            self._switch_off(step, error)
            return Attempt(step.name, "off", cost)
        except OptedOut:
            return Attempt(step.name, "opted_out", cost)
        finally:
            self.budget.settle(held, cost)

    def _must_check(self, step, known, found):
        if not self.verifier or self.verifier.name in self.off or not step.needs_check:
            return False
        if not known:
            return True
        return bool(found) and found.check == "unchecked" and not self.cache.get("check", found.email)[0]

    def _verify(self, email, contact, may_pay):
        """Returns valid, wrong, risky or unknown, and what the check cost."""
        known, check = self.cache.get("check", email)
        if known:
            return check, FREE
        if not may_pay:
            return "unknown", FREE
        try:
            check = self.verifier.check(email)
        except Unanswered as error:
            self._failed(self.verifier, error)
            return "unknown", self.verifier.price
        except ProviderOff as error:
            self._switch_off(self.verifier, error)
            return "unknown", FREE
        self._failures[self.verifier.name] = 0
        if check != "unknown":
            self.cache.put("check", email, check)
        if check == "risky":
            self.patterns.mark_catch_all(contact.domain)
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
        asked = [a for a in attempts if a.outcome not in ("budget", "off")]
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
