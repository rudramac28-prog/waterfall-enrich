"""Connections to real email finders, written from each company's public API docs.

* Hunter:    https://hunter.io/api-documentation/v2
* Prospeo:   https://prospeo.io/api-docs/enrich-person
* Findymail: https://app.findymail.com/docs/

Each class turns one company's answers into the few words the engine understands.
Prices are never built in, because they depend on your plan. Set them in config.toml.
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request

from .engine import Found, OptedOut, ProviderOff, Unanswered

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
        if status in (401, 402):
            raise ProviderOff("key not accepted" if status == 401 else "no credits left")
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


class ProspeoFinder(Provider):
    name = "Prospeo"
    needs_check = False  # We ask for verified emails only.

    def find(self, contact):
        status, answer = self._call("POST", "https://api.prospeo.io/enrich-person", {"X-KEY": self._key}, {
            "only_verified_email": True,
            "data": {"first_name": contact.first, "last_name": contact.last, "company_website": contact.domain},
        })
        code = answer.get("error_code")
        if code in ("INVALID_API_KEY", "INSUFFICIENT_CREDITS"):
            raise ProviderOff("key not accepted" if code == "INVALID_API_KEY" else "no credits left")
        if code == "INTERNAL_ERROR":
            raise Unanswered("server error")
        email = ((answer.get("person") or {}).get("email")) or {}
        if status != 200 or not email.get("revealed") or not email.get("email"):
            return None
        return Found(email["email"], "valid" if email.get("status") == "VERIFIED" else "risky")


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


FINDERS = {"hunter": HunterFinder, "prospeo": ProspeoFinder, "findymail": FindymailFinder}
VERIFIERS = {"hunter": HunterVerifier, "findymail": FindymailVerifier}
