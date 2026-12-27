"""Checks each connection against the answers shown in the companies' API docs."""

import base64
import os
import unittest
from dataclasses import replace
from decimal import Decimal

from waterfall_enrich import providers
from waterfall_enrich.engine import Contact, Found, NotEnough, OptedOut, ProviderOff, Unanswered

EVA = Contact("Eva", "Kiegler", "intercom.com")
LINK = "https://www.linkedin.com/in/example"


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


class Mobiles(unittest.TestCase):
    def test_prospeo_pays_only_for_verified_mobiles(self):
        shown = {"status": "VERIFIED", "revealed": True, "mobile": "+14155550142"}
        server = Server((200, {"error": False, "person": {"mobile": shown}}))
        self.assertEqual(server.connect(providers.ProspeoMobile).find(replace(EVA, linkedin=LINK)), Found("+14155550142", "valid"))
        body = server.requests[0][3]
        self.assertEqual((body["only_verified_mobile"], body["data"]["linkedin_url"]), (True, LINK))
        self.assertNotIn("only_verified_email", body)

    def test_prospeo_masked_or_missing_mobiles_are_not_answers(self):
        masked = {"status": "VERIFIED", "revealed": False, "mobile": "+1 415-3**-****"}
        for answer in ((200, {"person": {"mobile": masked}}), (200, {"person": {"mobile": None}}), (400, {"error_code": "NO_MATCH"})):
            self.assertIsNone(Server(answer).connect(providers.ProspeoMobile).find(EVA))

    def test_leadmagic_uses_what_it_can_and_always_needs_a_line_check(self):
        server = Server((200, {"mobile_number": "+14155550142", "credits_consumed": 5, "message": "Phone number found."}))
        finder = server.connect(providers.LeadMagicMobile)
        self.assertEqual(finder.find(replace(EVA, email="eva@intercom.com")), Found("+14155550142", "unchecked"))
        _, url, headers, body = server.requests[0]
        self.assertEqual((url, headers["X-API-Key"]), ("https://api.leadmagic.io/v1/people/mobile-finder", "secret-key"))
        self.assertEqual(body, {"work_email": "eva@intercom.com"})
        with self.assertRaises(NotEnough):
            finder.find(EVA)
        self.assertIsNone(Server((200, {"mobile_number": None, "credits_consumed": 0})).connect(providers.LeadMagicMobile).find(replace(EVA, linkedin=LINK)))
        with self.assertRaises(ProviderOff):
            Server((402, {})).connect(providers.LeadMagicMobile).find(replace(EVA, linkedin=LINK))

    def test_findymail_reads_the_line_type(self):
        eva = replace(EVA, linkedin=LINK)
        for line, check in (("Mobile", "valid"), ("Landline", "wrong"), (None, "unchecked"), ("Voip", "unchecked")):
            server = Server((200, {"phone": "+14155550142", "line_type": line}))
            self.assertEqual(server.connect(providers.FindymailMobile).find(eva), Found("+14155550142", check))
        self.assertEqual(server.requests[0][3], {"linkedin_url": LINK})
        self.assertIsNone(Server((200, {"phone": None, "line_type": None})).connect(providers.FindymailMobile).find(eva))
        with self.assertRaises(NotEnough):
            server.connect(providers.FindymailMobile).find(EVA)

    def test_twilio_tells_a_mobile_from_a_landline(self):
        def check(answer):
            self.server = Server((200, answer))
            return providers.TwilioLineCheck("SK1:secret", Decimal("0.008"), send=self.server.send).check("+14155550142")

        for line, word in (("mobile", "valid"), ("landline", "wrong"), ("tollFree", "wrong"), ("nonFixedVoip", "risky"), ("unknown", "unknown"), (None, "unknown")):
            self.assertEqual(check({"valid": True, "line_type_intelligence": {"type": line}}), word)
        self.assertEqual(check({"valid": False, "line_type_intelligence": None}), "wrong")
        self.assertEqual(check({"valid": True, "line_type_intelligence": None}), "unknown")
        _, url, headers, _ = self.server.requests[0]
        self.assertEqual(url, "https://lookups.twilio.com/v2/PhoneNumbers/%2B14155550142?Fields=line_type_intelligence")
        self.assertEqual(base64.b64decode(headers["Authorization"].removeprefix("Basic ")), b"SK1:secret")
        with self.assertRaises(ValueError):
            providers.TwilioLineCheck("SK1", Decimal("0.008"))


@unittest.skipUnless(os.environ.get("LIVE"), "set LIVE=1 to call the real services")
class Live(unittest.TestCase):
    def test_hunter_public_test_key(self):
        price = Decimal("0.01")
        found = providers.HunterFinder("test-api-key", price).find(EVA)
        self.assertEqual(found.check, "valid")
        self.assertEqual(providers.HunterVerifier("test-api-key", price).check(found.value), "valid")
        with self.assertRaises(ProviderOff):
            providers.HunterFinder("not-a-real-key", price).find(EVA)

    def test_mobile_services_refuse_a_made_up_key_the_way_we_expect(self):
        someone, price = Contact("", "", "", LINK), Decimal("0.01")
        for kind in (providers.ProspeoMobile, providers.LeadMagicMobile, providers.FindymailMobile):
            with self.subTest(kind=kind.name), self.assertRaisesRegex(ProviderOff, "key not accepted"):
                kind("not-a-real-key", price).find(someone)
        with self.assertRaisesRegex(ProviderOff, "key not accepted"):
            providers.TwilioLineCheck("not-a-real:key", price).check("+15005550006")
