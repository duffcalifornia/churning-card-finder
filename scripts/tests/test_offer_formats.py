"""One offer, any wording: the scraper must not expect a card to present its offer the same way twice.

Each row is a way an issuer could word an offer and what it must be read as. The same rows are run through the parser and
through a whole page, so an offer that is worded in a new way is both found and understood. When a live offer is
misread, add its wording here (never tied to a card) and make it pass.
"""
import glob
import os
import re
import unittest

from cardfinder.build import build_parsed_offers
from cardfinder.extract import extract_offer
from cardfinder.hotels import _offer_in
from cardfinder.models import Card
from cardfinder.parse import REVIEW_MARKERS, parse_offer

# (wording, points, cash, free nights, spend, months, [(points, cash, free nights, spend, months, basis) of each further stage])
FORMATS = [
    ('Spend $4,000 in the first 3 months and get 75,000 points',
     75000, None, 0, 4000, 3, []),
    ('Spend $4,000 in 3 months, earn 75,000 bonus miles',
     75000, None, 0, 4000, 3, []),
    ('Get 75,000 points when you spend $4,000 in your first 3 months',
     75000, None, 0, 4000, 3, []),
    ('Earn 75,000 points after spending $4,000 in the first three months of account opening',
     75000, None, 0, 4000, 3, []),
    ("After you spend $4,000 on purchases in the first 90 days, you'll earn 75,000 bonus points",
     75000, None, 0, 4000, 3, []),
    ('Earn 75,000 points in your first 3 months when you spend $4,000 on purchases',
     75000, None, 0, 4000, 3, []),
    ('Earn 75,000 points with $4,000 in purchases within 3 months',
     75000, None, 0, 4000, 3, []),
    ('Earn 75,000 points after your first purchase',
     75000, None, 0, None, None, []),
    ('Earn 60,000 bonus miles after your first purchase and paying the annual fee in full, both within the first 90 days',
     60000, None, 0, None, 3, []),
    ('Earn 75,000 points after $4,000 in purchases in the first 3 months. Then earn another 25,000 points after $10,000 in purchases in the first 6 months',
     75000, None, 0, 4000, 3, [(25000, None, 0, 10000, 6, 'total')]),
    ('Spend $4,000 in 3 months, get 75,000 points, then spend $2,000 more in 6 months and get 25,000 points',
     75000, None, 0, 4000, 3, [(25000, None, 0, 2000, 6, 'more')]),
    ('Spend $4,000 in the first 3 months and get 75,000 points. Then spend an additional $2,000 in the first 6 months and get another 25,000 points',
     75000, None, 0, 4000, 3, [(25000, None, 0, 2000, 6, 'more')]),
    ('Earn 75,000 points after you spend $4,000 in the first 3 months, plus an additional 25,000 points after you spend a total of $10,000 in the first 6 months',
     75000, None, 0, 4000, 3, [(25000, None, 0, 10000, 6, 'total')]),
    ('Earn up to 100,000 points: 75,000 points after you spend $4,000 in the first 3 months, plus 25,000 points after you spend $10,000 in the first 6 months',
     75000, None, 0, 4000, 3, [(25000, None, 0, 10000, 6, 'total')]),
    ('Earn 100,000 bonus points. Earn 75,000 points after you spend $4,000 in the first 3 months. Plus, earn 25,000 points after you spend $10,000 in the first 6 months',
     75000, None, 0, 4000, 3, [(25000, None, 0, 10000, 6, 'total')]),
    ('Earn 50,000 points after you spend $3,000 in the first 3 months, 25,000 points after you spend $6,000 in the first 6 months, and 25,000 points after you spend $12,000 in the first 12 months',
     50000, None, 0, 3000, 3, [(25000, None, 0, 6000, 6, 'total'), (25000, None, 0, 12000, 12, 'total')]),
    ('Earn 50,000 points after you spend $3,000 in the first 3 months, plus 20,000 points after you spend $2,000 more in the first 6 months, plus 10,000 points after you spend another $1,000 in the first 9 months',
     50000, None, 0, 3000, 3, [(20000, None, 0, 2000, 6, 'more'), (10000, None, 0, 6000, 9, 'total')]),
    ('Earn a $200 cash bonus after you spend $500 in the first 3 months, plus an extra $100 cash bonus after you spend $3,000 in the first 6 months',
     None, 200, 0, 500, 3, [(None, 100, 0, 3000, 6, 'total')]),
    ('Earn $200 cash back when you spend $1,000 in the first 3 months. Earn an additional $300 cash back when you spend $5,000 in the first 12 months',
     None, 200, 0, 1000, 3, [(None, 300, 0, 5000, 12, 'total')]),
    ('Earn 3 Free Night Awards after you spend $3,000 in the first 3 months. Plus, earn 1 additional Free Night Award after you spend $6,000 in the first 6 months',
     None, None, 3, 3000, 3, [(None, None, 1, 6000, 6, 'total')]),
    ('Earn 60,000 points after you spend $3,000 in the first 3 months. Plus, earn 1 Free Night Award after you spend $5,000 in the first 6 months',
     60000, None, 0, 3000, 3, [(None, None, 1, 5000, 6, 'total')]),
    ('Earn 60,000 points plus a $100 statement credit after you spend $3,000 in the first 3 months',
     60000, 100, 0, 3000, 3, []),
    ('Earn 60,000 points after you spend $3,000 in the first 3 months, plus a $100 statement credit',
     60000, 100, 0, 3000, 3, []),
    ('Spend $3,000 in 3 months and earn 60,000 points plus a $100 statement credit',
     60000, 100, 0, 3000, 3, []),
    ('Earn 60,000 points and 2 Free Night Awards after spending $3,000 in the first 3 months',
     60000, None, 2, 3000, 3, []),
    ('Earn 60,000 points after you spend $3,000 in the first 3 months and a $150 statement credit when you spend $5,000 in the first 6 months',
     60000, None, 0, 3000, 3, [(None, 150, 0, 5000, 6, 'total')]),
    ('Earn 150K miles when you spend $40K, plus another 150K miles when you spend $120K in your first 6 months',
     150000, None, 0, 40000, 6, [(150000, None, 0, 120000, 6, 'total')]),
    ('Earn 75,000 points after you spend $4,000 within 3 billing cycles',
     75000, None, 0, 4000, 3, []),
    ('Earn 75,000 points after you spend $12,000 in the first year',
     75000, None, 0, 12000, 12, []),
    ('New cardmembers: 75,000 points after $4,000 in spend in the first 3 months',
     75000, None, 0, 4000, 3, []),
    ('Earn 75,000 points (was 60,000 points) after you spend $4,000 in the first 3 months',
     75000, None, 0, 4000, 3, []),
    ('Earn 60,000 points or a $600 statement credit after you spend $4,000 in the first 3 months',
     60000, None, 0, 4000, 3, []),
    ('Earn 60,000 points after you spend $4,000 in the first 3 months. Plus, earn a $100 statement credit each year on your account anniversary',
     60000, None, 0, 4000, 3, []),
    ('Earn 60,000 points after you spend $4,000 in the first 3 months. Plus, 10,000 points when you add an authorized user who spends $500 in the first 3 months',
     60000, None, 0, 4000, 3, []),
    ('Earn 60,000 points after you spend $4,000 in the first 3 months. Get 10,000 points for every friend you refer',
     60000, None, 0, 4000, 3, []),
    ('Earn 60,000 points after you spend $4,000 in the first 3 months, plus 30,000 points after you spend $2,000 at Marriott hotels in the first 6 months',
     60000, None, 0, 4000, 3, [(30000, None, 0, 2000, 6, 'merchant')]),
    ('Earn 60,000 points after you spend $4,000 in the first 3 months and 20,000 more points after you spend $4,000 more in the first 6 months',
     60000, None, 0, 4000, 3, [(20000, None, 0, 4000, 6, 'more')]),
    ('Earn 60,000 points once you reach $4,000 in purchases in the first 3 months, and 20,000 points once you reach $10,000 in the first 6 months',
     60000, None, 0, 4000, 3, [(20000, None, 0, 10000, 6, 'total')]),
    ('Get a $250 gift card upon approval',
     None, 250, 0, None, None, []),
    ('Get a $100 gift card upon approval, plus earn 50,000 points after you spend $3,000 in the first 3 months',
     50000, 100, 0, 3000, 3, []),
    ('Earn 60,000 points after you spend $4,000 in the first 3 months. Spend $10,000 in the first 6 months to earn another 20,000 points',
     60000, None, 0, 4000, 3, [(20000, None, 0, 10000, 6, 'total')]),
    ('Spend $4,000 in the first 3 months to earn 60,000 points',
     60000, None, 0, 4000, 3, []),
    ('Earn 60,000 points: spend $4,000 on purchases in the first 3 months',
     60000, None, 0, 4000, 3, []),
    ('Limited time offer! Earn 60,000 points when you spend $4,000 in 3 months and an extra 15,000 points when you spend $6,000 in 6 months',
     60000, None, 0, 4000, 3, [(15000, None, 0, 6000, 6, 'total')]),
    ('Earn 60000 points after you spend $4000 in the first 3 months',
     60000, None, 0, 4000, 3, []),
    ('Earn 60,000 points after you spend $4,000.00 in the first 3 months',
     60000, None, 0, 4000, 3, []),
    ('Earn 90,000 bonus points: 60,000 points after you spend $3,000 in your first 3 months and 30,000 points after you spend $6,000 in your first 6 months',
     60000, None, 0, 3000, 3, [(30000, None, 0, 6000, 6, 'total')]),
    ('Earn 50,000 bonus miles after spending $2,500 in the first 3 months of account opening. Earn an extra 25,000 bonus miles after spending an additional $5,000 within 12 months',
     50000, None, 0, 2500, 3, [(25000, None, 0, 5000, 12, 'more')]),
    ('Get $300 back after you spend $3,000 on purchases within your first 3 months',
     None, 300, 0, 3000, 3, []),
    ('Spend $5,000 on purchases in your first 3 months from account opening and earn 80,000 bonus points. Spend another $5,000 within 6 months and earn 20,000 more bonus points',
     80000, None, 0, 5000, 3, [(20000, None, 0, 5000, 6, 'more')]),
    ('Earn 40,000 points after you make $2,000 in purchases within the first 3 months, then 40,000 points after you make $10,000 in purchases within the first 12 months',
     40000, None, 0, 2000, 3, [(40000, None, 0, 10000, 12, 'total')]),
    ('Welcome bonus of 65,000 points when you spend $4,000 within 3 months of opening your account',
     65000, None, 0, 4000, 3, []),
    ('Earn a one-time bonus of 75,000 miles once you spend $4,000 on purchases within 3 months from account opening, equal to $750 in travel',
     75000, None, 0, 4000, 3, []),
    ('Get 5 Free Nights (each valued up to 50,000 points) after you spend $5,000 on eligible purchases in your first 3 months from account opening',
     None, None, 5, 5000, 3, []),
    ('Earn 2 Free Night Awards after spending $2,000 in the first 3 months and 1 more Free Night Award after spending $4,000 in total in the first 6 months',
     None, None, 2, 2000, 3, [(None, None, 1, 4000, 6, 'total')]),
    ('Earn $900 bonus cash back after you spend $6,000 on purchases in the first 3 months, plus $300 bonus cash back after you spend $12,000 in the first 6 months',
     None, 900, 0, 6000, 3, [(None, 300, 0, 12000, 6, 'total')]),
    ('Earn 100,000 points after spending $5,000 in 3 months plus $300 in travel credits',
     100000, 300, 0, 5000, 3, []),
    ('Apply today and receive 30,000 miles after your first purchase, plus 30,000 miles after you spend $3,000 in the first 90 days',
     60000, None, 0, 3000, 3, []),
    ('Once you spend $1,000 in the first 3 months, you will receive 20,000 bonus points',
     20000, None, 0, 1000, 3, []),
    ("If you spend $6,000 within the first 6 months of account opening, you'll get 100,000 bonus points",
     100000, None, 0, 6000, 6, []),
    ('Earn 60,000 points after qualifying purchases of $4,000 in the first 3 months',
     60000, None, 0, 4000, 3, []),
    ('Earn 60,000 points after $4,000 spent in the first 3 months',
     60000, None, 0, 4000, 3, []),
    ('60K bonus points | Spend $4K in 3 months',
     60000, None, 0, 4000, 3, []),
    ('Earn 70,000 points: 50,000 after you spend $3,000 in the first 3 months, plus 20,000 after you spend $6,000 in the first 6 months',
     50000, None, 0, 3000, 3, [(20000, None, 0, 6000, 6, 'total')]),
    ('Earn 75,000 points after you spend $4,000 in the first 3 months, plus an additional 25,000 after you spend $10,000 in the first 6 months',
     75000, None, 0, 4000, 3, [(25000, None, 0, 10000, 6, 'total')]),
    ('Earn 60,000 points and a $100 statement credit after you spend $4,000 in the first 3 months, plus 10,000 points and a $50 statement credit after you spend $8,000 in the first 6 months',
     60000, 100, 0, 4000, 3, [(10000, 50, 0, 8000, 6, 'total')]),
    ('Earn 60,000 points after you spend $4,000 in the first 3 months; earn 20,000 points after you spend $8,000 in the first 6 months',
     60000, None, 0, 4000, 3, [(20000, None, 0, 8000, 6, 'total')]),
    ('Earn 60,000 points after you spend $4,000 by month 3 and another 20,000 points if you spend $8,000 by month 6',
     60000, None, 0, 4000, 3, [(20000, None, 0, 8000, 6, 'total')]),
    ('Earn 60,000 points after you spend $4,000 in the first 3 months. Bonus: 20,000 points after you spend $8,000 in the first 6 months',
     60000, None, 0, 4000, 3, [(20000, None, 0, 8000, 6, 'total')]),
    ('Tier 1: Earn 60,000 points after you spend $4,000 in the first 3 months. Tier 2: Earn 20,000 points after you spend $8,000 in the first 6 months',
     60000, None, 0, 4000, 3, [(20000, None, 0, 8000, 6, 'total')]),
    ('Earn 80,000 bonus points after you spend $5,000 in the first 3 months, and unlock another 40,000 when your total purchases reach $15,000 within the first year',
     80000, None, 0, 5000, 3, [(40000, None, 0, 15000, 12, 'total')]),
    ('New customers get a $250 cash bonus after spending $1,000 within 90 days',
     None, 250, 0, 1000, 3, []),
    ('Limited time: Get 100,000 bonus points plus a $200 airline credit after you spend $6,000 on purchases in the first 3 months',
     100000, 200, 0, 6000, 3, []),
    ('Earn 2 Free Night Awards and 50,000 points after you spend $4,000 in your first 3 months, plus 1 Free Night Award after you spend $15,000 in your first year',
     50000, None, 2, 4000, 3, [(None, None, 1, 15000, 12, 'total')]),
    ('Spend $3,000 in the first 3 months to get 50,000 points, then keep spending: reach $8,000 in the first 6 months and get 30,000 more',
     50000, None, 0, 3000, 3, [(30000, None, 0, 8000, 6, 'total')]),
    ('Earn a $200 statement credit after you spend $1,000 in 3 months and a $200 statement credit after you spend $5,000 in 12 months',
     None, 200, 0, 1000, 3, [(None, 200, 0, 5000, 12, 'total')]),
    ('Earn 45,000 bonus points when you spend $1,500 in the first 3 months. Earn 45,000 more when you spend an additional $4,500 in the first 9 months',
     45000, None, 0, 1500, 3, [(45000, None, 0, 4500, 9, 'more')]),
    ('Earn 60,000 miles after spending $3,000 in the first 3 months and 15,000 miles after spending $500 on dining in the first 6 months',
     60000, None, 0, 3000, 3, [(15000, None, 0, 500, 6, 'merchant')]),
    ('You could earn 90,000 points! Get 60,000 points when you spend $4,000 in the first 3 months, plus 30,000 points when you spend $4,000 in months 4-6',
     60000, None, 0, 4000, 3, [(30000, None, 0, 4000, 6, 'more')]),
    ('Get 70,000 miles when you use your card to make $3,000 in purchases in the first 90 days',
     70000, None, 0, 3000, 3, []),
    ('Earn 60,000 points after spending $4,000 in the first 3 months + 20,000 points after spending $6,000 more in the first 12 months + $0 intro annual fee for the first year, then $95',
     60000, None, 0, 4000, 3, [(20000, None, 0, 6000, 12, 'more')]),
    ('Score 60,000 points with your first $4,000 in purchases in the first 3 months',
     60000, None, 0, 4000, 3, []),
]

# Never part of the bonus, whatever follows or precedes the offer.
NOT_COUNTED = [
    "Plus, enjoy a $300 annual travel credit",
    "Get 10,000 bonus miles every year, starting on your first anniversary",
    "Earn 10,000 bonus points after you spend $10,000 each calendar year",
    "Get 10,000 points for every friend you refer",
    "Plus, earn 10,000 bonus points when you add an authorized user in the first 3 months",
    "Receive up to $15 in monthly ride credits",
    "Plus, up to 20,000 more bonus points by earning 50% more bonus points per $1 spent in the first 2 months",
]


def shape(p):
    return (p.points, p.cash_back, p.free_night_awards, p.min_spend, p.window_months,
            [(t.points, t.cash_back, t.free_night_awards, t.min_spend, t.window_months, t.basis) for t in p.additional_tiers])


class AnyFormat(unittest.TestCase):
    def test_every_wording_is_understood(self):
        for text, *want in FORMATS:
            with self.subTest(text):
                self.assertEqual(shape(parse_offer(text)), tuple(want))

    def test_every_wording_is_found_on_a_page(self):
        for text, *want in FORMATS:
            with self.subTest(text):
                offer = extract_offer(f"Example Rewards Card. {text}. Learn more. $95 annual fee. Earn 3X points on dining and travel. Terms apply.")
                self.assertIsNotNone(offer)
                self.assertEqual(shape(parse_offer(offer.full_text)), tuple(want))

    def test_footnote_marks_between_the_stages_do_not_hide_the_later_ones(self):
        for text, *want in FORMATS:
            for joint in (", plus ", ". Plus, ", " + ", ". Then "):
                for mark in (" * ", " 1 ", ". 2 ", ". * "):
                    if joint not in text or not want[5]:
                        continue
                    if "." in mark and want[4] == want[5][0][4]:
                        continue    # one limit for both stages, said in the second: across two sentences it is flagged, not assumed
                    marked = text.replace(joint, mark + joint.strip(" .,").capitalize() + " ")
                    with self.subTest(marked):
                        offer = extract_offer(f"Example Rewards Card. {marked} * Learn more. $95 annual fee.")
                        self.assertEqual(shape(parse_offer(offer.full_text)), tuple(want))

    def test_a_gift_card_and_a_credit_split_by_a_footnote_star(self):
        o = extract_offer("$300 Offer Get a $200 Disney Gift Card eGift to use today upon approval * + earn a $100 statement credit after you "
                          "spend $500 on purchases in the first 3 months from account opening. * AT A GLANCE")
        self.assertEqual(shape(parse_offer(o.full_text)), (None, 300, 0, 500, 3, []))

    def test_ongoing_benefits_never_join_the_bonus(self):
        for text, *want in FORMATS[:20]:
            for extra in NOT_COUNTED:
                with self.subTest(text, extra=extra):
                    self.assertEqual(shape(parse_offer(f"{text}. {extra}.")), tuple(want))

    def test_a_card_can_change_format_from_one_day_to_the_next(self):
        card = Card(id="a", issuer="x", names=["A"], kind="personal", urls=["https://x"])
        previous = {}
        for text, *want in FORMATS:
            [record] = build_parsed_offers([card], {"a": {"text": text, "seen": "2026-12-26"}}, previous=previous)
            p = record["parsed"]
            with self.subTest(text):
                self.assertEqual((p["points"], p["cashBack"], p["freeNightAwards"], p["minSpend"], p["windowMonths"], len(p["additionalTiers"])),
                                 (*want[:5], len(want[5])))
            previous = {"a": record}


class NothingIsLostQuietly(unittest.TestCase):
    def flagged(self, text):
        return any(m in n for n in parse_offer(text).notes for m in REVIEW_MARKERS)

    def test_amounts_it_cannot_place_are_flagged(self):
        for text in ("Earn 60,000 points after you spend $4,000 in the first 3 months, plus an additional 20,000 for something nobody has worded before",
                     "Earn 60,000 points after you spend $4,000 in the first 3 months and spend $9,000 in the first 6 months for a surprise",
                     "Earn 60,000 points or a $600 statement credit after you spend $4,000 in the first 3 months",
                     "Earn 60,000 points after you spend $4,000 in the first 3 months. Plus, get a $100 statement credit"):
            with self.subTest(text):
                self.assertTrue(self.flagged(text), parse_offer(text))

    def test_another_cards_offer_further_down_is_not_a_stage(self):
        p = parse_offer("Earn 40,000 points when you spend $1,000 in the first 3 months. $0 annual fee. Compare cards. Example Select "
                        "Earn 60,000 points when you spend $3,000 in the first 3 months")
        self.assertEqual((p.points, p.additional_tiers), (40000, []))

    def test_no_code_reads_an_offer_differently_for_one_card(self):
        """The modules that find and read offers know nothing about which card they are looking at."""
        here = os.path.join(os.path.dirname(__file__), "..", "cardfinder")
        ids = re.compile(r"[\"'](?:chase|amex|citi|capone|wellsfargo|boa|usbank|barclays|discover|fnbo|bilt|schwab|morganstanley)-[a-z0-9-]+[\"']")
        for name in ("parse.py", "extract.py", "check.py"):
            with open(os.path.join(here, name), encoding="utf-8") as f:
                self.assertEqual(ids.findall(f.read()), [], f"{name} treats one card's offer specially")


class LiveWordings(unittest.TestCase):
    def test_venture_x_business_both_wordings_on_one_page(self):
        a = parse_offer("In your first 4 months: Earn 150K bonus miles when you spend $40K, plus another 150K miles when you spend $120K.")
        b = parse_offer("earn 150K bonus miles when you spend $40K and receive an additional 150K miles and a $1K travel credit when you "
                        "reach $120K in spend. Plus, enjoy a $300 annual travel credit.")
        self.assertEqual((a.points, a.min_spend, a.cash_back), (b.points, b.min_spend, None))
        self.assertEqual([(t.points, t.min_spend) for t in a.additional_tiers], [(t.points, t.min_spend) for t in b.additional_tiers])
        self.assertEqual(b.additional_tiers[0].cash_back, 1000)

    def test_a_time_limit_missing_from_todays_wording_is_kept_from_the_same_offer(self):
        card = Card(id="a", issuer="x", names=["A"], kind="business", urls=["https://x"])
        def build(text, previous):
            return build_parsed_offers([card], {"a": {"text": text, "seen": "2026-12-26"}}, previous=previous)[0]
        first = build("In your first 4 months: Earn 150K miles when you spend $40K, plus another 150K miles when you spend $120K.", {})
        again = build("Earn 150K miles when you spend $40K, plus another 150K miles when you spend $120K.", {"a": first})["parsed"]
        self.assertEqual((again["windowMonths"], again["additionalTiers"][0]["windowMonths"]), (4, 4))
        other = build("Earn 100K miles when you spend $30K.", {"a": first})["parsed"]
        self.assertIsNone(other["windowMonths"])

    def test_a_time_limit_stated_elsewhere_on_the_page_is_used_if_the_page_agrees_with_itself(self):
        banner = "Earn 150K bonus miles when you spend $40K, plus another 150K miles when you spend $120K. * Terms apply. "
        detail = "150,000 bonus miles when you spend $40,000 in the first 4 months"
        p = parse_offer(extract_offer(banner + detail).full_text)
        self.assertEqual((p.window_months, p.additional_tiers[0].window_months), (4, 4))
        p = parse_offer(extract_offer(banner + detail + ". Or spend $40,000 in the first 6 months").full_text)
        self.assertIsNone(p.window_months)

    # The terms are the same on every version of Venture X Business's page; the headline is not (2026-12-26).
    TERMS = ("Venture X Business Limited Time Offer: Earn up to 300,000 bonus miles and a $1,000 Capital One Business Travel Credit. Spend $40,000 "
             "in the first four months and earn 150,000 miles. Spend $120,000 in the first four months and earn an additional 150,000 bonus "
             "miles as well as a $1,000 Capital One Business Travel credit to use toward purchases made through Capital One Business Travel. "
             "This credit expires 16 months after account opening. Annually, eligible primary account holders will also receive a $300 Capital "
             "One Business Travel credit to use toward purchases made through Capital One Business Travel.")
    SHORT = "In your first 4 months: Earn 150K bonus miles when you spend $40K, plus another 150K miles when you spend $120K. 1 Up to 10X miles. "

    def read_page(self, text):
        return shape(parse_offer(extract_offer(text).full_text))

    def test_every_headline_of_one_offer_reads_the_same(self):
        full = ("in your first 4 months earn 150K bonus miles when you spend $40K and receive an additional 150K miles and a $1K travel credit "
                "when you reach $120K in spend. Plus, enjoy a $300 annual travel credit. 1 Up to 10X miles. ")
        want = (150000, None, 0, 40000, 4, [(150000, 1000, 0, 120000, 4, "total")])
        for headline in (self.SHORT, full):
            with self.subTest(headline):
                self.assertEqual(self.read_page(headline + "Learn more. " + self.TERMS), want)

    def test_only_the_very_same_offer_adds_a_reward(self):
        without = (150000, None, 0, 40000, 4, [(150000, None, 0, 120000, 4, "total")])
        for name, terms in {
            "other points": self.TERMS.replace("additional 150,000", "additional 100,000"),
            "other spend": self.TERMS.replace("$120,000", "$100,000"),
            "other time limit": self.TERMS.replace("$120,000 in the first four", "$120,000 in the first six"),
            "two wordings that disagree": self.TERMS + " " + self.TERMS.replace("$1,000", "$500"),
        }.items():
            with self.subTest(name):
                self.assertEqual(self.read_page(self.SHORT + "Learn more. " + terms), without)

    def test_a_single_stage_offer_takes_nothing_from_a_similar_card(self):
        self.assertEqual(self.read_page("Earn 60,000 points after you spend $4,000 in the first 3 months. * Compare cards. Example Select: Earn 60,000 "
                                        "points and a $200 statement credit after you spend $4,000 in the first 3 months."),
                         (60000, None, 0, 4000, 3, []))

    def test_a_hotel_page_keeps_a_further_stage_but_not_the_benefits(self):
        o = _offer_in("Earn 60,000 Bonus Points after you spend $3,000 in the first 3 months. Plus, earn 40,000 Bonus Points after you spend "
                      "$6,000 in the first 6 months. Enjoy one Free Night Reward every year. Offer ends 1/13/27.")
        p = parse_offer(o.full_text)
        self.assertEqual((p.points, p.free_night_awards, [(t.points, t.min_spend) for t in p.additional_tiers]), (60000, 0, [(40000, 6000)]))


if __name__ == "__main__":
    unittest.main()
