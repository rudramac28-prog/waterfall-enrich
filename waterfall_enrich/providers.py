"""Connections to real email and mobile finders, written from each company's public API docs.

* Hunter:    https://hunter.io/api-documentation/v2
* Prospeo:   https://prospeo.io/api-docs/enrich-person
* Findymail: https://app.findymail.com/docs/
* LeadMagic: https://leadmagic.io/docs/api-reference/phone-numbers
* Twilio:    https://www.twilio.com/docs/lookup/v2-api/line-type-intelligence

Each class turns one company's answers into the few words the engine understands.
Prices are never built in, because they depend on your plan. Set them in config.toml.
"""

import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from .engine import Found, NotEnough, OptedOut, ProviderOff, Unanswered

TIMEOUT = 30
TRIES = 3
LONGEST_WAIT = 60


def send(method, url, headers, body=None):
    """One HTTP request. Returns (status, answer, seconds the server asked us to wait)."""
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Accept": "application/json", "User-Agent": "waterfall-enrich/1.0", **headers}
    if data:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.status, _json(response.read()), None
    except urllib.error.HTTPError as error:
        wait = error.headers.get("Retry-After", "")
        return error.code, _json(error.read()), int(wait) if wait.isdigit() else None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise Unanswered(f"no answer ({type(error).__name__})") from None


def _json(raw):
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


class Provider:
    charge = "found"
    needs_check = True
    slow_down = (429,)

    def __init__(self, key, price, send=send, sleep=time.sleep):
        self.price = price
        self._key = key
        self._send = send
        self._sleep = sleep

    def _call(self, method, url, headers, body=None):
        """Sends a request and waits politely when the server says to slow down."""
        for attempt in range(TRIES):
            status, answer, wait = self._send(method, url, headers, body)
            if status not in self.slow_down:
                break
            if attempt < TRIES - 1:
                self._sleep(min(wait or 2 ** (attempt + 1), LONGEST_WAIT))
        else:
            if status == 202:
                return status, {}  # Still checking. Carry on without an answer.
            raise ProviderOff("rate limit reached, try again later")
        if status in (401, 402, 403):
            raise ProviderOff("no credits left" if status == 402 else "key not accepted")
        if status >= 500:
            raise Unanswered(f"server error {status}")
        return status, answer


class _Hunter(Provider):
    BASE = "https://api.hunter.io/v2"
    # Hunter uses 403 for "too fast", 429 for "plan used up" and 202 for "still checking".
    slow_down = (403, 202)

    def _get(self, path, **query):
        url = f"{self.BASE}/{path}?{urllib.parse.urlencode(query)}"
        status, answer = self._call("GET", url, {"X-API-KEY": self._key})
        if status == 429:
            raise ProviderOff("no credits left")
        if status == 451:
            raise OptedOut
        return answer.get("data") or {}


class HunterFinder(_Hunter):
    name = "Hunter"

    def find(self, contact):
        data = self._get("email-finder", domain=contact.domain, first_name=contact.first, last_name=contact.last)
        if not data.get("email"):
            return None
        status = (data.get("verification") or {}).get("status")
        return Found(data["email"], {"valid": "valid", "accept_all": "risky"}.get(status, "unchecked"))


class HunterVerifier(_Hunter):
    name = "Hunter check"

    def check(self, email):
        status = self._get("email-verifier", email=email).get("status")
        return {"valid": "valid", "invalid": "wrong", "disposable": "wrong", "accept_all": "risky"}.get(status, "unknown")


class _Prospeo(Provider):
    needs_check = False  # We ask for verified answers only.

    def _enrich(self, contact, **options):
        known = {
            "first_name": contact.first, "last_name": contact.last, "company_website": contact.domain,
            "linkedin_url": contact.linkedin, "email": contact.email,
        }
        status, answer = self._call("POST", "https://api.prospeo.io/enrich-person", {"X-KEY": self._key}, {
            **options, "data": {name: value for name, value in known.items() if value},
        })
        code = answer.get("error_code")
        if code in ("INVALID_API_KEY", "INSUFFICIENT_CREDITS"):
            raise ProviderOff("key not accepted" if code == "INVALID_API_KEY" else "no credits left")
        if code == "INTERNAL_ERROR":
            raise Unanswered("server error")
        return (answer.get("person") or {}) if status == 200 else {}

    @staticmethod
    def _shown(part, name):
        """Prospeo masks what you have not paid for, as in +1 415-3**-****."""
        part = part or {}
        if not part.get("revealed") or not part.get(name):
            return None
        return Found(part[name], "valid" if part.get("status") == "VERIFIED" else "risky")


class ProspeoFinder(_Prospeo):
    name = "Prospeo"

    def find(self, contact):
        return self._shown(self._enrich(contact, only_verified_email=True).get("email"), "email")


class ProspeoMobile(_Prospeo):
    name = "Prospeo mobile"

    def find(self, contact):
        return self._shown(self._enrich(contact, only_verified_mobile=True).get("mobile"), "mobile")


class LeadMagicMobile(Provider):
    name = "LeadMagic mobile"

    def find(self, contact):
        known = {"profile_url": contact.linkedin, "work_email": contact.email}
        known = {name: value for name, value in known.items() if value}
        if not known:
            raise NotEnough
        _, answer = self._call(
            "POST", "https://api.leadmagic.io/v1/people/mobile-finder", {"X-API-Key": self._key}, known
        )
        # Their docs say the line type is unknown, so this one always needs a line check.
        return Found(answer["mobile_number"]) if answer.get("mobile_number") else None


class _Findymail(Provider):
    BASE = "https://app.findymail.com/api"

    def _post(self, path, body):
        status, answer = self._call("POST", f"{self.BASE}/{path}", {"Authorization": f"Bearer {self._key}"}, body)
        # The docs show "Not enough credits" arriving with a normal 200 as well as a 402.
        if status == 423 or "credits" in str(answer.get("error", "")).lower():
            raise ProviderOff("no credits left, or the plan is paused")
        return answer


class FindymailFinder(_Findymail):
    name = "Findymail"

    def find(self, contact):
        answer = self._post("search/name", {"name": f"{contact.first} {contact.last}", "domain": contact.domain})
        email = (answer.get("contact") or {}).get("email")
        return Found(email) if email else None


class FindymailVerifier(_Findymail):
    name = "Findymail check"
    charge = "call"

    def check(self, email):
        verified = self._post("verify", {"email": email}).get("verified")
        return {True: "valid", False: "wrong"}.get(verified, "unknown")


class FindymailMobile(_Findymail):
    name = "Findymail mobile"

    def find(self, contact):
        if not contact.linkedin:
            raise NotEnough
        answer = self._post("search/phone", {"linkedin_url": contact.linkedin})
        if not answer.get("phone"):
            return None
        line = str(answer.get("line_type")).lower()
        return Found(answer["phone"], {"mobile": "valid", "landline": "wrong"}.get(line, "unchecked"))


class TwilioLineCheck(Provider):
    """Says whether a number is a mobile. It does not say whose it is."""

    name = "Twilio line check"
    charge = "call"

    def __init__(self, key, *args, **options):
        if ":" not in key:
            raise ValueError("TWILIO_API_KEY must be your key SID and secret with a colon between them, like SK123:secret.")
        super().__init__(key, *args, **options)

    def check(self, number):
        url = f"https://lookups.twilio.com/v2/PhoneNumbers/{urllib.parse.quote(number)}?Fields=line_type_intelligence"
        login = base64.b64encode(self._key.encode()).decode()
        _, answer = self._call("GET", url, {"Authorization": f"Basic {login}"})
        if answer.get("valid") is False:
            return "wrong"
        line = (answer.get("line_type_intelligence") or {}).get("type")
        if line in (None, "unknown"):
            return "unknown"
        # An internet number can ring on a mobile or at a front desk, so it stays uncertain.
        return {"mobile": "valid", "fixedVoip": "risky", "nonFixedVoip": "risky", "personal": "risky"}.get(line, "wrong")


FINDERS = {"hunter": HunterFinder, "prospeo": ProspeoFinder, "findymail": FindymailFinder}
VERIFIERS = {"hunter": HunterVerifier, "findymail": FindymailVerifier}
MOBILE_FINDERS = {"prospeo": ProspeoMobile, "leadmagic": LeadMagicMobile, "findymail": FindymailMobile}
MOBILE_VERIFIERS = {"twilio": TwilioLineCheck}
