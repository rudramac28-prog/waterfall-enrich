"""Pretend email finders for the demo and the tests.

Every company, person, price and hit rate here is made up. The addresses end in
.example, which can never be a real website. The answers are fixed by a hash, so
the demo gives the same result every time.
"""

import hashlib
from decimal import Decimal

from .engine import Found, KnownPattern, OptedOut, plain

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


def chance(*parts):
    """A fixed number from 0 to 1 for the same input."""
    digest = hashlib.sha256("|".join(parts).encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def real_address(contact):
    style, _ = COMPANIES[contact.domain]
    if chance("left the company", contact.key) < NO_ADDRESS:
        return None
    return f"{KnownPattern._fill(style, contact)}@{contact.domain}"


class SimulatedFinder:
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
        address = real_address(contact)
        luck = chance(self.name, contact.key)
        if address and luck < self._finds:
            return Found(address, "unchecked" if self.needs_check else "valid")
        if luck > 1 - self._wrong:
            return Found(f"{plain(contact.last)}.old@{contact.domain}")
        return None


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


def sources(contacts, opted_out=()):
    finders = [
        SimulatedFinder("Premium finder", "0.040", finds=0.86, needs_check=False, opted_out=opted_out),
        SimulatedFinder("Budget finder", "0.006", finds=0.46, wrong=0.14, opted_out=opted_out),
        SimulatedFinder("Mid-price finder", "0.015", finds=0.60, wrong=0.06, opted_out=opted_out),
    ]
    return finders, SimulatedVerifier("0.001", contacts)
