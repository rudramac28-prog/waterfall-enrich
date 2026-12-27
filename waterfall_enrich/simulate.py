"""Pretend email and mobile finders for the demo and the tests.

Every company, person, price and hit rate here is made up. The addresses end in
.example, which can never be a real website, and the phone numbers come from the
ranges Ofcom keeps free for TV drama. The answers are fixed by a hash, so the demo
gives the same result every time.
"""

import hashlib
from decimal import Decimal

from .emails import KnownPattern, plain
from .engine import Found, OptedOut

# Company: (address style, does its mail server accept any address?)
COMPANIES = {
    "northquay.example": ("{first}.{last}", False),
    "tallowpress.example": ("{f}{last}", False),
    "brindleworks.example": ("{first}", False),
    "ostrafreight.example": ("{first}.{last}", True),
    "mirefield.example": ("{first}_{last}", False),
    "copperlane.example": ("{f}.{last}", False),
    "sablegrid.example": ("{first}{l}", False),
    "wrenandvale.example": ("{first}.{last}", False),
    "tidemarkhealth.example": ("{f}{last}", True),
    "pollenrobotics.example": ("{first}", False),
}
NO_ADDRESS = 0.07  # A few people have left, so nobody can find them.
NO_MOBILE = 0.2  # Some people keep their number private.


def chance(*parts):
    """A fixed number from 0 to 1 for the same input."""
    digest = hashlib.sha256("|".join(parts).encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def real_address(contact):
    style, _ = COMPANIES[contact.domain]
    if chance("left the company", contact.key) < NO_ADDRESS:
        return None
    return f"{KnownPattern._fill(style, contact)}@{contact.domain}"


def old_address(contact):
    return f"{plain(contact.last)}.old@{contact.domain}"


def real_mobile(contact):
    if chance("private number", contact.key) < NO_MOBILE:
        return None
    return f"+447700900{int(chance('mobile', contact.key) * 1000):03d}"


def switchboard(contact):
    """The office landline, which phone sources often return in place of a mobile."""
    return f"+4420794600{int(chance('office', contact.domain) * 100):02d}"


class SimulatedFinder:
    right, mistake = staticmethod(real_address), staticmethod(old_address)

    def __init__(self, name, price, finds, wrong=0.0, needs_check=True, charge="found", opted_out=()):
        self.name = name
        self.price = Decimal(price)
        self.needs_check = needs_check
        self.charge = charge
        self.asked = []
        self._finds, self._wrong, self._opted_out = finds, wrong, set(opted_out)

    def find(self, contact):
        self.asked.append(contact)
        if contact.key in self._opted_out:
            raise OptedOut
        answer = self.right(contact)
        luck = chance(self.name, contact.key)
        if answer and luck < self._finds:
            return Found(answer, "unchecked" if self.needs_check else "valid")
        if luck > 1 - self._wrong:
            return Found(self.mistake(contact))
        return None


class SimulatedMobileFinder(SimulatedFinder):
    right, mistake = staticmethod(real_mobile), staticmethod(switchboard)


class SimulatedVerifier:
    name = "Checker"
    charge = "call"

    def __init__(self, price, contacts):
        self.price = Decimal(price)
        self.checked = []
        self._real = {real_address(c) for c in contacts if c.domain in COMPANIES}

    def check(self, email):
        self.checked.append(email)
        if COMPANIES[email.partition("@")[2]][1]:
            return "risky"
        return "valid" if email in self._real else "wrong"


class SimulatedLineCheck:
    name = "Line check"
    charge = "call"

    def __init__(self, price):
        self.price = Decimal(price)

    def check(self, number):
        return "valid" if number.startswith("+447") else "wrong"


def sources(contacts, opted_out=()):
    finders = [
        SimulatedFinder("Premium finder", "0.040", finds=0.86, needs_check=False, opted_out=opted_out),
        SimulatedFinder("Budget finder", "0.006", finds=0.46, wrong=0.14, opted_out=opted_out),
        SimulatedFinder("Mid-price finder", "0.015", finds=0.60, wrong=0.06, opted_out=opted_out),
    ]
    return finders, SimulatedVerifier("0.001", contacts)


def mobile_sources():
    finders = [
        SimulatedMobileFinder("Premium phone finder", "0.250", finds=0.80, needs_check=False),
        SimulatedMobileFinder("Budget phone finder", "0.060", finds=0.42, wrong=0.28),
    ]
    return finders, SimulatedLineCheck("0.008")
