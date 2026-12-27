import contextlib
import io
import json
import os
import plistlib
import tempfile
import unittest
from unittest import mock

import read_saved_pages as tool
from cardfinder import savedpages
from cardfinder.models import Card

BANK = "https://www.bank.example/cards/"
CARD = Card(id="boa-x", issuer="boa", names=["Example Cash Rewards Credit Card"], kind="personal", urls=[BANK + "cash/"])
STUDENT = Card(id="boa-y", issuer="boa", names=["Example Cash Rewards Credit Card for Students"], kind="personal", urls=[BANK + "student-cash/"])
CARDS = [CARD, STUDENT]
OFFER = "$200 online cash rewards bonus after making at least $1,000 in purchases in the first 90 days of your account opening"
STORED = {"boa-x": {"seen": "2026-11-04", "text": OFFER.replace("$200 online", "$250")}}


def page(offer=OFFER, title="Example Cash Rewards Credit Card", address=BANK + "cash/"):
    return (f'<html><head><title>{title}</title><meta name="description" content="a $999 cash rewards bonus offer"><link rel="canonical" href="{address}">'
            f"</head><body><h1>{title}</h1><p>{offer}</p><p>No annual fee</p></body></html>")


class Files(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def save(self, name, content):
        path = os.path.join(self.dir.name, name)
        with open(path, "wb") as f:
            f.write(content if isinstance(content, bytes) else content.encode())
        return path


class Reading(Files):
    def test_every_format_browsers_save_reads_the_same(self):
        import base64
        body = base64.encodebytes(page().encode()).decode()
        mhtml = ("From: <Saved by Blink>\r\nMIME-Version: 1.0\r\nContent-Type: multipart/related; type=\"text/html\"; boundary=\"b\"\r\n\r\n"
                 "--b\r\nContent-Type: text/html; charset=utf-8\r\nContent-Transfer-Encoding: base64\r\n\r\n" + body + "\r\n--b--\r\n")
        archive = plistlib.dumps({"WebMainResource": {"WebResourceData": page().encode(), "WebResourceTextEncodingName": "UTF-8"}}, fmt=plistlib.FMT_BINARY)
        for name, content in {"a.html": page(), "b.mhtml": mhtml, "c.webarchive": archive}.items():
            with self.subTest(name):
                r = savedpages.read_file(self.save(name, content), CARDS)
                self.assertEqual((r.problem, r.card, r.fee), ("", CARD, 0))
                self.assertIn(OFFER, r.text)

    def test_the_pages_own_address_tells_sibling_cards_apart(self):
        r = savedpages.read_file(self.save("a.html", page(address=BANK + "student-cash")), CARDS)
        self.assertIs(r.card, STUDENT)

    def test_a_page_that_cannot_be_used_says_why(self):
        for content, why in {
            page(offer="Earn cash back on everything."): "no offer on the saved page",
            page(offer="25,000 online bonus points offer"): "not complete",
            page(title="Compare cards", address=BANK): "not recognised",
            "<title>Access Denied</title><h1>Access Denied</h1>You don't have permission": "error page",
        }.items():
            with self.subTest(why):
                self.assertIn(why, savedpages.read_file(self.save("a.html", content), CARDS).problem)
        self.assertIn("could not be read", savedpages.read_file(self.save("a.webarchive", b"junk"), CARDS).problem)
        self.assertIn("could not be read", savedpages.read_file("/nowhere.html", CARDS).problem)

    def test_dates_are_utc_like_the_daily_runs(self):
        self.assertEqual(savedpages.utc_day(1798331400), "2026-12-27")      # 16:30 on the 26th in California

    def test_a_folder_gives_its_pages_only(self):
        self.save("a.html", "x"), self.save("notes.txt", "x")
        os.mkdir(os.path.join(self.dir.name, "a_files"))
        self.assertEqual([os.path.basename(p) for p in savedpages.find_files([self.dir.name])], ["a.html"])


class Tool(Files):
    def run_tool(self, *args, answer=None, stored=STORED):
        self.manual, self.log = self.save("manual.json", "{}"), self.save("CHANGELOG.md", "# Changelog\n\n")
        self.recent, self.rebuilds = self.save("recent.json", "{}"), []
        ask = mock.Mock(return_value=answer) if answer is not None else mock.Mock(side_effect=AssertionError("asked"))
        with contextlib.ExitStack() as patches, contextlib.redirect_stdout(io.StringIO()) as out:
            for target, name, value in ((tool, "CARDS", CARDS), (tool, "LAST_KNOWN_OFFERS", stored), (tool, "LAST_KNOWN_FEES", {}),
                                        (tool, "LAST_KNOWN_HOTEL_OFFERS", {}), (tool, "MANUAL_OFFERS", {}), (tool, "MANUAL_PATH", self.manual),
                                        (tool.daily, "CHANGELOG_PATH", self.log), (tool.daily, "RECENT_VALUES_PATH", self.recent),
                                        (tool, "rebuild", lambda: self.rebuilds.append(1) or "")):
                patches.enter_context(mock.patch.object(target, name, value))
            patches.enter_context(mock.patch("builtins.input", ask))
            code = tool.main(list(args))
        with open(self.manual) as f:
            return code, out.getvalue(), json.load(f)

    def test_yes_saves_the_offer_logs_it_and_rebuilds(self):
        code, out, manual = self.run_tool(self.save("a.html", page()), answer="y")
        self.assertEqual((code, len(self.rebuilds), list(manual)), (0, 1, ["boa-x"]))
        self.assertIn(OFFER, manual["boa-x"]["text"])
        self.assertIn("site: $250 after $1,000 in 3 months", out)
        self.assertIn("page: $200 after $1,000 in 3 months", out)
        with open(self.log) as f:
            self.assertIn("Updated the bonus offer for the following card(s): Example Cash Rewards", f.read())

    def test_nothing_is_written_without_a_yes(self):
        path = self.save("a.html", page())
        for args, answer in (((path,), ""), ((path,), "n"), ((path, "--dry-run"), None)):
            _, _, manual = self.run_tool(*args, answer=answer)
            self.assertEqual((manual, self.rebuilds), ({}, []))

    def test_an_unchanged_offer_is_redated_without_a_changelog_line(self):
        stored = {"boa-x": {"seen": "2026-11-04", "text": OFFER}}
        code, out, manual = self.run_tool(self.save("a.html", page()), "--yes", stored=stored)
        self.assertEqual((code, list(manual)), (0, ["boa-x"]))
        self.assertIn("SAME", out)
        with open(self.log) as f:
            self.assertNotIn("Updated", f.read())

    def test_pasted_wording_must_be_a_complete_offer(self):
        code, _, manual = self.run_tool("--card", "boa-x", "--text", OFFER, "--yes")
        self.assertEqual((code, manual["boa-x"]["text"]), (0, OFFER))
        code, out, manual = self.run_tool("--card", "boa-x", "--text", "A $200 bonus", "--yes")
        self.assertEqual((code, manual), (1, {}))
        self.assertIn("not complete", out)

    def test_an_older_page_or_an_automatically_read_card_changes_nothing(self):
        path = self.save("a.html", page())
        os.utime(path, (1.7e9, 1.7e9))      # 2023
        code, out, manual = self.run_tool(path, "--yes")
        self.assertEqual((code, manual), (1, {}))
        self.assertIn("before the site's current read", out)
        with mock.patch.object(tool, "PARTNER_READ", {"boa-x": "norwegian"}):
            code, out, manual = self.run_tool(self.save("b.html", page()), "--yes")
        self.assertEqual((code, manual), (1, {}))
        self.assertIn("read every day from norwegian", out)


if __name__ == "__main__":
    unittest.main()
