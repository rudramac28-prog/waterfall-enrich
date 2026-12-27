"""Mobile numbers: the same waterfall, with a line check in place of an email check.

A phone source often returns the office switchboard. Checking the line type costs less
than a cent, so a landline does not end the search as if it were a mobile.
"""

import re
from dataclasses import replace

from .engine import Result, Waterfall


def tidy_number(value):
    """+1 (415) 555-0142 becomes +14155550142. Returns nothing if the country is unclear."""
    text = value.strip()
    if re.search(r"[^\d\s().+-]", text):
        return ""  # Hidden digits such as 415-5**-****, or an extension.
    digits = re.sub(r"\D", "", text)
    if text.startswith("00"):
        digits = digits[2:]
    elif not text.startswith("+") and not (len(digits) == 11 and digits[0] == "1"):
        return ""
    return f"+{digits}" if 8 <= len(digits) <= 15 else ""


class MobileWaterfall(Waterfall):
    def _ready(self, contact):
        return bool(contact.ids)

    def _tidy(self, value):
        return tidy_number(value)

    def _key(self, contact):
        return contact.ids[0]


def find_both(emails, mobiles, contacts):
    """Emails first: they cost far less, and a work email helps some sources find the mobile."""
    by_email = emails.run(contacts)
    still_in = [
        replace(contact, email=result.value) if result.status == "verified" else contact
        for contact, result in zip(contacts, by_email) if result.status != "opted_out"
    ]
    found = iter(mobiles.run(still_in))
    by_mobile = [Result(r.contact, "opted_out") if r.status == "opted_out" else next(found) for r in by_email]
    for email, mobile in zip(by_email, by_mobile):
        if mobile.status == "opted_out":
            email.opt_out()
    return by_email, by_mobile
