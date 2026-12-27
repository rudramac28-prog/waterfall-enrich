"""Work emails: what counts as one, and how to guess a colleague's."""

import re
import unicodedata

from .engine import FREE, Found, Waterfall

EMAIL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+'-]*@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
SPELLED = str.maketrans({"ß": "ss", "ø": "o", "ł": "l", "đ": "d", "æ": "ae", "œ": "oe"})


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


class EmailWaterfall(Waterfall):
    def __init__(self, *args, **options):
        super().__init__(*args, **options)
        self.patterns = KnownPattern()

    @property
    def steps(self):
        return ([self.patterns] if self.verifier else []) + self.finders

    def _ready(self, contact):
        return contact.named

    def _tidy(self, value):
        return value if EMAIL.fullmatch(value) else ""

    def _key(self, contact):
        return contact.key

    def _group(self, contact):
        return contact.domain  # Colleagues go one after another, so each can use the last one's pattern.

    def _shortcut(self, result):
        """Checks a guess, if a colleague's verified address gave us one. Each person gets one guess."""
        if (
            not self.verifier
            or self.verifier.name in self.off
            or not self.patterns.find(result.contact)
            or any(a.source == self.patterns.name and a.outcome != "budget" for a in result.attempts)
        ):
            return False
        return self._step(result, self.patterns)

    def _learn(self, contact, value):
        self.patterns.learn(contact, value)

    def _uncertain(self, contact):
        self.patterns.mark_catch_all(contact.domain)
