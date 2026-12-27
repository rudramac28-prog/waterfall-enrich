import contextlib
import csv
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from waterfall_enrich import __main__ as command
from waterfall_enrich import page
from waterfall_enrich.engine import Found

KEYS = ("HUNTER", "PROSPEO", "FINDYMAIL", "LEADMAGIC")

CONFIG = '[[finder]]\nuse = "hunter"\nprice = 0.02\n[verifier]\nuse = "hunter"\nprice = 0.01\n'
MOBILES = '[[mobile_finder]]\nuse = "leadmagic"\nprice = 0.1\n[mobile_verifier]\nuse = "twilio"\nprice = 0.008\n'


class Command(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "in.csv").write_text(
            "First Name,Last Name,Website,Note\nAna,Ruiz,https://www.Acme.com/about,vip\nBen,,acme.com,\n", encoding="utf-8")
        (self.root / "config.toml").write_text(CONFIG, encoding="utf-8")

    def go(self, *extra, key="secret-key"):
        args = [str(self.root / "in.csv"), "--config", str(self.root / "config.toml"), "--cache", str(self.root / "c.sqlite"),
                "--out", str(self.root / "out.csv"), *extra]
        self.screen = io.StringIO()
        with mock.patch.dict(os.environ, {f"{name}_API_KEY": key for name in KEYS} | {"TWILIO_API_KEY": f"{key}:x"}), contextlib.redirect_stdout(self.screen), contextlib.redirect_stderr(self.screen):
            command.main(args)

    def test_full_run(self):
        with mock.patch.object(command.FINDERS["hunter"], "find", return_value=Found("ana@acme.com", "valid")) as find:
            self.go("--budget", "1")
        self.assertEqual(find.call_args.args[0].domain, "acme.com")
        with open(self.root / "out.csv", encoding="utf-8", newline="") as file:
            rows = list(csv.DictReader(file))
        self.assertEqual((rows[0]["Note"], rows[0]["email_found"], rows[0]["email_status"], rows[0]["cost"]), ("vip", "ana@acme.com", "verified", "0.02"))
        self.assertEqual(rows[1]["email_status"], "missing_input")
        self.assertNotIn("secret-key", self.screen.getvalue())

    def test_emails_and_mobiles_together(self):
        (self.root / "config.toml").write_text(CONFIG + MOBILES, encoding="utf-8")
        with (
            mock.patch.object(command.FINDERS["hunter"], "find", return_value=Found("ana@acme.com", "valid")),
            mock.patch.object(command.MOBILE_FINDERS["leadmagic"], "_call", return_value=(200, {"mobile_number": "+14155550142"})) as phone,
            mock.patch.object(command.MOBILE_VERIFIERS["twilio"], "check", return_value="valid"),
        ):
            self.go("--budget", "1")
        self.assertEqual(phone.call_args.args[3], {"work_email": "ana@acme.com"})
        with open(self.root / "out.csv", encoding="utf-8", newline="") as file:
            row = next(csv.DictReader(file))
        self.assertEqual((row["email_found"], row["mobile_found"], row["mobile_status"], row["mobile_source"], row["cost"]),
                         ("ana@acme.com", "+14155550142", "verified", "LeadMagic mobile", "0.128"))

    def test_find_mobile_leaves_emails_alone(self):
        (self.root / "config.toml").write_text(CONFIG + MOBILES, encoding="utf-8")
        (self.root / "in.csv").write_text("LinkedIn URL\nhttps://uk.linkedin.com/in/example?trk=x\n", encoding="utf-8")
        with (
            mock.patch.object(command.FINDERS["hunter"], "find") as email,
            mock.patch.object(command.MOBILE_FINDERS["leadmagic"], "_call", return_value=(200, {"mobile_number": None})) as phone,
        ):
            self.go("--budget", "1", "--find", "mobile")
        email.assert_not_called()
        self.assertEqual(phone.call_args.args[3], {"profile_url": "https://www.linkedin.com/in/example"})
        self.assertNotIn("email_found", (self.root / "out.csv").read_text(encoding="utf-8"))
        (self.root / "config.toml").write_text(CONFIG, encoding="utf-8")
        with self.assertRaises(SystemExit):
            self.go("--budget", "1", "--find", "mobile")

    def test_refuses_to_start_without_a_limit_a_key_or_a_price(self):
        for arguments, key in (((), "k"), (("--budget", "-1"), "k"), (("--budget", "nan"), "k"), (("--budget", "1"), "")):
            with self.subTest(arguments=arguments, key=key), self.assertRaises(SystemExit):
                self.go(*arguments, key=key)
        (self.root / "config.toml").write_text('[[finder]]\nuse = "hunter"\n', encoding="utf-8")
        with self.assertRaises(SystemExit):
            self.go("--budget", "1")

    def test_dry_run_asks_nobody(self):
        with mock.patch.object(command.FINDERS["hunter"], "find") as find:
            self.go("--dry-run")
        find.assert_not_called()
        self.assertFalse((self.root / "out.csv").exists())

    def test_demo_page_is_complete(self):
        text = page.build(self.root / "site").read_text(encoding="utf-8")
        self.assertNotIn("{{", text)
        self.assertEqual(text.count('class="run"'), len(page.BUDGETS))
        self.assertEqual(text.count('data-view="mobile"'), len(page.BUDGETS))
        self.assertIn("Bridget O&#x27;Shea", text)


class Links(unittest.TestCase):
    def test_only_personal_profiles_count(self):
        self.assertEqual(command.clean_linkedin("linkedin.com/in/Example/"), "https://www.linkedin.com/in/Example")
        for other in ("", "https://www.linkedin.com/company/acme", "https://example.com/in/ana"):
            self.assertEqual(command.clean_linkedin(other), "")


class Domains(unittest.TestCase):
    def test_tidies_what_people_paste(self):
        for messy in ("https://www.Acme.com/about", "acme.com", " ACME.com ", "http://acme.com:8080?x=1"):
            self.assertEqual(command.clean_domain(messy), "acme.com")
