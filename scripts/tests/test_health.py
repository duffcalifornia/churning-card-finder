import unittest

from cardfinder import health
from cardfinder.check import CardResult
from cardfinder.discovery import Attempt

ISSUER = {"a1": "a", "a2": "a", "b1": "b", "c1": "c", "d1": "d"}


def refused(cid, outcome="http_403"):
    return CardResult(cid, cid, "not_found", attempts=[Attempt("known_url", "u", outcome)])


def read(cid, *flags):
    return CardResult(cid, cid, "found", flags=list(flags))


class UnreadReason(unittest.TestCase):
    def test_what_counts_as_not_read(self):
        self.assertEqual(health.unread_reason(refused("a1")), "http_403")
        self.assertEqual(health.unread_reason(refused("a1", "error: timed out")), "error: timed out")
        self.assertEqual(health.unread_reason(read("a1", "page_error")), "page_error")
        self.assertEqual(health.unread_reason(read("a1", "render_failed", "offer_from_last_known")), "render_failed")
        self.assertTrue(health.unread_reason(CardResult("a1", "a1", "skipped", note="Stopped after repeated error pages from this issuer")))

    def test_what_does_not(self):
        self.assertIsNone(health.unread_reason(read("a1")))
        self.assertIsNone(health.unread_reason(read("a1", "no_offer_found")))
        self.assertIsNone(health.unread_reason(CardResult("a1", "a1", "skipped", note="Discontinued")))


class Alerts(unittest.TestCase):
    def run_days(self, *days):
        """days: (date, results). Returns the dates on which issuer "a" was raised."""
        state, raised = {}, []
        for today, results in days:
            state = health.prune(health.update(state, results, set(), today), ISSUER)
            due = health.due_alerts(state, ISSUER, today)
            state["alerted"].update({i: today for i in due})
            if "a" in due:
                raised.append(today)
        return raised

    def test_raised_on_the_third_day_then_weekly(self):
        days = [(f"2026-12-{d:02}", [refused("a1")]) for d in range(1, 19)]
        self.assertEqual(self.run_days(*days), ["2026-12-03", "2026-12-10", "2026-12-17"])

    def test_on_and_off_trouble_that_clears_is_not_raised(self):
        days = [(f"2026-12-{d:02}", [refused("a1") if d % 2 else read("a1")]) for d in range(1, 15)]
        self.assertEqual(self.run_days(*days), [])

    def test_a_new_outage_after_a_recovery_is_raised_afresh(self):
        days = [(f"2026-12-{d:02}", [read("a1") if d == 4 else refused("a1")]) for d in range(1, 8)]
        self.assertEqual(self.run_days(*days), ["2026-12-03", "2026-12-07"])

    def test_a_partial_run_leaves_other_cards_counts_alone(self):
        state = health.update({}, [refused("a1")], set(), "2026-12-01")
        state = health.update(state, [read("b1")], set(), "2026-12-02")
        self.assertEqual(state["cards"]["a1"]["since"], "2026-12-01")

    def test_a_card_left_to_the_owners_review_issue_is_not_counted(self):
        self.assertEqual(health.update({}, [refused("a1", "http_404")], {"a1"}, "2026-12-01")["cards"], {})

    def test_untracked_cards_are_forgotten(self):
        self.assertEqual(health.prune({"cards": {"gone": {"since": "2026-12-01", "reason": "x"}}, "alerted": {"a": "2026-12-01"}}, ISSUER),
                         {"cards": {}, "alerted": {}})


class OurOwnTrouble(unittest.TestCase):
    def test_one_bank_down_is_not_ours(self):
        self.assertEqual(health.our_own_trouble([refused("a1"), refused("a2"), read("b1"), read("c1"), read("d1")], set(), ISSUER), [])

    def test_half_the_issuers_failing_together_is(self):
        self.assertEqual(len(health.our_own_trouble([refused("a1"), refused("b1"), read("c1"), read("d1")], set(), ISSUER)), 1)

    def test_a_run_for_one_issuer_says_nothing_about_the_rest(self):
        self.assertEqual(health.our_own_trouble([refused("a1")], set(), ISSUER), [])

    def test_a_crash_or_a_whole_issuer_vanishing_is(self):
        crashed = CardResult("a1", "a1", "not_found", flags=["crashed"], attempts=[Attempt("check", "", "error: KeyError")])
        self.assertIn("crashed", health.our_own_trouble([crashed], set(), ISSUER)[0])
        self.assertIn("vanished", health.our_own_trouble([refused("a1", "http_404")], {"a1"}, ISSUER)[0])


class OfferNotRecognised(unittest.TestCase):
    def test_a_page_that_opens_without_a_recognisable_offer_is_reported_but_is_not_an_outage(self):
        r = read("a1", "offer_from_last_known")
        self.assertIsNone(health.unread_reason(r))      # the bank answered: nothing wrong with the bank or the network
        state = health.update({}, [r], set(), "2026-12-26")
        self.assertIn("no offer was recognised", state["cards"]["a1"]["reason"])
        self.assertEqual(health.update(state, [read("a1")], set(), "2026-12-27")["cards"], {})


if __name__ == "__main__":
    unittest.main()
