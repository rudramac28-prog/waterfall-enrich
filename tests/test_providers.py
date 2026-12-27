"""Checks each connection against the answers shown in the companies' API docs."""

import os
import unittest
from decimal import Decimal

from waterfall_enrich import providers
from waterfall_enrich.engine import Contact, Found, OptedOut, ProviderOff, Unanswered

EVA = Contact("Eva", "Kiegler", "intercom.com")


class Server:
    """Replays answers in order and records what was sent."""

    def __init__(self, *answers):
        self.answers, self.requests, self.naps = list(answers), [], []

    def send(self, method, url, headers, body=None):
        self.requests.append((method, url, headers, body))
        status, answer, *wait = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return status, answer, wait[0] if wait else None

    def connect(self, kind):
        return kind("secret-key", Decimal("0.01"), send=self.send, sleep=self.naps.append)


class Hunter(unittest.TestCase):
    def find(self, *answers):
        return Server(*answers).connect(providers.HunterFinder).find(EVA)

    def test_reads_the_status(self):
        for status, check in (("valid", "valid"), ("accept_all", "risky"), ("unknown", "unchecked"), (None, "unchecked")):
            answer = {"data": {"email": "eva@intercom.com", "verification": {"status": status}}}
            self.assertEqual(self.find((200, answer)), Found("eva@intercom.com", check))
        self.assertIsNone(self.find((200, {"data": {"email": None}})))
        self.assertIsNone(self.find((404, {})))

    def test_key_travels_in_a_header_not_in_the_address(self):
        server = Server((200, {"data": {}}))
        server.connect(providers.HunterFinder).find(EVA)
        _, url, headers, _ = server.requests[0]
        self.assertNotIn("secret-key", url)
        self.assertEqual(headers["X-API-KEY"], "secret-key")

    def test_trouble(self):
        for status, error in ((401, ProviderOff), (429, ProviderOff), (451, OptedOut), (500, Unanswered)):
            with self.subTest(status=status), self.assertRaises(error):
                self.find((status, {}))

    def test_slows_down_then_carries_on(self):
        server = Server((403, {}, 7), (403, {}), (200, {"data": {"status": "valid"}}))
        self.assertEqual(server.connect(providers.HunterVerifier).check("eva@intercom.com"), "valid")
        self.assertEqual(server.naps, [7, 4])

    def test_a_check_that_never_finishes_is_unknown_and_does_not_break_the_run(self):
        self.assertEqual(Server((202, {})).connect(providers.HunterVerifier).check("eva@intercom.com"), "unknown")

    def test_a_rate_limit_that_never_ends_switches_it_off(self):
        with self.assertRaises(ProviderOff):
            self.find((403, {}))


class Prospeo(unittest.TestCase):
    def find(self, status, answer):
        self.server = Server((status, answer))
        return self.server.connect(providers.ProspeoFinder).find(EVA)

    def test_sends_what_the_docs_ask_for(self):
        email = {"status": "VERIFIED", "revealed": True, "email": "eva@intercom.com"}
        self.assertEqual(self.find(200, {"error": False, "person": {"email": email}}), Found("eva@intercom.com", "valid"))
        method, url, headers, body = self.server.requests[0]
        self.assertEqual((method, url, headers["X-KEY"]), ("POST", "https://api.prospeo.io/enrich-person", "secret-key"))
        self.assertEqual(body["data"], {"first_name": "Eva", "last_name": "Kiegler", "company_website": "intercom.com"})

    def test_hidden_or_missing_emails_are_not_answers(self):
        hidden = {"status": "VERIFIED", "revealed": False, "email": "eva.*****@intercom.com"}
        self.assertIsNone(self.find(200, {"person": {"email": hidden}}))
        self.assertIsNone(self.find(400, {"error": True, "error_code": "NO_MATCH"}))

    def test_trouble(self):
        for code, error in (("INVALID_API_KEY", ProviderOff), ("INSUFFICIENT_CREDITS", ProviderOff), ("INTERNAL_ERROR", Unanswered)):
            with self.subTest(code=code), self.assertRaises(error):
                self.find(400, {"error": True, "error_code": code})


class Findymail(unittest.TestCase):
    def test_find_and_check(self):
        server = Server((200, {"contact": {"name": "Eva Kiegler", "domain": "intercom.com", "email": "eva@intercom.com"}}))
        self.assertEqual(server.connect(providers.FindymailFinder).find(EVA), Found("eva@intercom.com", "unchecked"))
        self.assertEqual(server.requests[0][2]["Authorization"], "Bearer secret-key")
        self.assertEqual(server.requests[0][3], {"name": "Eva Kiegler", "domain": "intercom.com"})
        for verified, word in ((True, "valid"), (False, "wrong"), (None, "unknown")):
            checker = Server((200, {"verified": verified})).connect(providers.FindymailVerifier)
            self.assertEqual(checker.check("eva@intercom.com"), word)

    def test_no_credits_is_noticed_even_with_a_normal_status(self):
        for status in (200, 402):
            with self.assertRaises(ProviderOff):
                Server((status, {"error": "Not enough credits"})).connect(providers.FindymailFinder).find(EVA)


@unittest.skipUnless(os.environ.get("LIVE"), "set LIVE=1 to call Hunter with its public test key")
class Live(unittest.TestCase):
    def test_hunter_public_test_key(self):
        price = Decimal("0.01")
        found = providers.HunterFinder("test-api-key", price).find(EVA)
        self.assertEqual(found.check, "valid")
        self.assertEqual(providers.HunterVerifier("test-api-key", price).check(found.email), "valid")
        with self.assertRaises(ProviderOff):
            providers.HunterFinder("not-a-real-key", price).find(EVA)
