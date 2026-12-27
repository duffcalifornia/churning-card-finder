import contextlib
import io
import json
import os
import re
import tempfile
import unittest
from unittest import mock

import refresh_offers
from cardfinder import summaries
from cardfinder.models import Card, FetchError, Page

CARD = Card(id="a", issuer="boa", names=["Example Cash Rewards Credit Card"], kind="personal", urls=["https://x/a"])
OFFER = {"a": {"seen": "2026-11-04", "text": "$250 cash rewards bonus after making at least $1,000 in purchases in the first 90 days of your account opening"}}


def page(description, title="Example Cash Rewards Credit Card"):
    return f'<title>{title}</title><meta name="description" content="{description}"><meta property="og:type" content="website">'


class Fetcher:
    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def fetch(self, url):
        self.asked.append(url)
        if isinstance(self.answer, Exception):
            raise self.answer
        return Page(url=url, html=self.answer)


class ReadingASummary(unittest.TestCase):
    def test_the_bonus_it_names(self):
        for text, want in {
            "earn unlimited 2% cash back for the first year, plus get a $200 online cash rewards bonus offer.": ("cash", 200),
            "Plus, a $200 cash rewards bonus offer.": ("cash", 200),
            "Earn 25,000 online bonus points and no annual fee.": ("points", 25000),
            "earns unlimited points, up to $200 in travel statement credits, and a bonus points offer.": None,
            "Get up to $500 cash bonus.": None,
            "A $200 cash rewards bonus, or a $300 cash rewards bonus for members.": None,
            "Browse our airline cards.": None,
        }.items():
            with self.subTest(text):
                self.assertEqual(summaries.bonus_in(text), want)

    def test_the_description_is_found_whatever_the_attribute_order(self):
        self.assertEqual(summaries.page_description("<meta content='a &amp;  b' name='description'>"), "a & b")
        self.assertEqual(summaries.page_description("<title>x</title>"), "")

    def test_only_the_cards_own_page_counts_and_a_refusing_site_is_left_alone(self):
        self.assertEqual(summaries.read_summaries([CARD], Fetcher(page("x"))), ({"a": "x"}, []))
        read, problems = summaries.read_summaries([CARD], Fetcher(page("x", "Access Denied")))
        self.assertEqual((read, len(problems)), ({}, 1))
        refusing = Fetcher(FetchError(403, "HTTP 403"))
        read, _ = summaries.read_summaries([CARD] * 10, refusing)
        self.assertEqual((read, len(refusing.asked)), ({}, summaries.GIVE_UP_AFTER))


class Comparing(unittest.TestCase):
    def says(self, amount, state, offers=OFFER, today="2026-12-27"):
        return summaries.compare({"a": f"Plus, a ${amount} cash rewards bonus offer."}, offers, state, today)

    def test_a_disagreement_is_raised_once_and_again_only_if_an_amount_changes(self):
        state, new = self.says(200, {})
        self.assertEqual((state, new), ({"a": {"summary": "$200", "ours": "$250", "since": "2026-12-27"}}, ["a"]))
        self.assertEqual(self.says(200, state, today="2026-12-28"), (state, []))
        self.assertEqual(self.says(300, state)[1], ["a"])
        entered = {"a": {**OFFER["a"], "text": OFFER["a"]["text"].replace("$250", "$225")}}
        self.assertEqual(self.says(200, state, entered)[1], ["a"])

    def test_agreement_clears_it_and_a_page_not_read_does_not(self):
        state, _ = self.says(200, {})
        self.assertEqual(self.says(250, state), ({}, []))
        self.assertEqual(summaries.compare({}, OFFER, state, "2026-12-28"), (state, []))
        self.assertEqual(summaries.compare({"a": "No amount here."}, OFFER, state, "2026-12-28"), ({}, []))

    def test_a_total_of_several_stages_is_not_a_disagreement(self):
        offers = {"a": {"seen": "2026-11-04", "text": "Earn 40,000 bonus points after you spend $2,000 in the first 3 months. Plus, 20,000 bonus "
                                                      "points after you spend $6,000 in the first 6 months."}}
        for amount in ("40,000", "60,000"):
            self.assertEqual(summaries.compare({"a": f"Get {amount} bonus points."}, offers, {}, "2026-12-27"), ({}, []))


class InTheDailyRun(unittest.TestCase):
    def check(self, fetcher):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()) as out, \
                mock.patch.object(refresh_offers, "SUMMARY_ALERTS_PATH", os.path.join(d, "none.json")), \
                mock.patch.object(refresh_offers, "LAST_KNOWN_OFFERS", OFFER), \
                mock.patch.object(refresh_offers, "HttpFetcher", lambda **k: fetcher):
            state, lines = refresh_offers._check_summaries([CARD], 0, "2026-12-27")
        return state, lines, out.getvalue()

    def test_the_owner_is_told_both_amounts_and_where_to_look(self):
        _, [line], out = self.check(Fetcher(page("Plus, a $200 cash rewards bonus offer.")))
        for part in ("Example Cash Rewards", "says $200", "shows $250", "2026-11-04", "https://x/a"):
            self.assertIn(part, line)
        self.assertIn("::warning::Check this offer by hand", out)

    def test_no_failure_here_can_stop_the_refresh_or_pass_unseen(self):
        for trouble in (FetchError(403, "HTTP 403"), RuntimeError("bug")):
            state, lines, out = self.check(Fetcher(trouble))
            self.assertEqual((state, lines), ({}, []))
            self.assertIn("::warning::Page summaries not", out)

    def test_only_paused_cards_with_an_offer_and_no_other_source_are_asked_for(self):
        chosen = refresh_offers._summary_cards(refresh_offers.CARDS)
        partner = {cid for s in refresh_offers.HOTEL_SITES for cid in s.cards}
        self.assertTrue(all(refresh_offers.ISSUERS[c.issuer].check_summaries and c.id not in partner for c in chosen))

    def test_the_workflow_saves_what_was_raised(self):
        path = os.path.join(os.path.dirname(refresh_offers.HERE), ".github", "workflows", "refresh-offers.yml")
        with open(path) as f:
            workflow = f.read()
        self.assertRegex(re.search(r'files="([^"]*)"', workflow).group(1), r"cardfinder/summary_alerts\.json")
        with open(refresh_offers.SUMMARY_ALERTS_PATH) as f:
            self.assertIsInstance(json.load(f), dict)


if __name__ == "__main__":
    unittest.main()
