"""Which tracked cards are going unread, since when, and whether that should fail the daily run.

One bank refusing us, or being down, for a day is weather: its cards keep their last known offers (with their real dates),
the run warns and passes, and everybody else's fresh offers go out. It becomes the owner's problem when it lasts, so:

  - a card unread for ALERT_AFTER_DAYS fails the run, and again every REPEAT_DAYS while it lasts, not every day;
  - trouble that is ours, not one bank's, fails the run at once, every time: our own code crashed, a whole issuer's pages
    vanished together (a redesign), or half the issuers could not be read in the same run (network, browser or runner).

The state lives in unread_cards.json: {"cards": {id: {"since", "reason"}}, "alerted": {issuer: date}}.
Pure functions only.
"""
import datetime

ALERT_AFTER_DAYS = 2      # the third day in a row
REPEAT_DAYS = 7
WIDESPREAD_SHARE = 0.5
WIDESPREAD_MIN_ISSUERS = 4   # fewer issuers than this (a run by hand for one bank) says nothing about "everywhere"

BREAKER_NOTE = "Stopped after repeated error pages"


def _day(text):
    return datetime.date.fromisoformat(text)


def unread_reason(result):
    """Why this result is not a read of the card's page, or None if it is one (or the card is not meant to be read)."""
    if result.status == "skipped":
        return "skipped after repeated error pages" if BREAKER_NOTE in result.note else None
    for flag in ("page_error", "render_failed"):
        if flag in result.flags:
            return flag
    if result.status == "not_found":
        return next((a.outcome for a in result.attempts if a.outcome.startswith(("http_4", "http_5", "error"))
                     and a.outcome not in ("http_404", "http_410")), "not found")
    return None


def stale_offer_reason(result):
    """The page opened, but no offer was recognised on a card that had one: the offer ended, or is worded in a way we
    cannot read yet. Either way the site is still showing the old one, so it counts like a card that went unread."""
    return "the page opened but no offer was recognised on it" if "offer_from_last_known" in result.flags else None


def update(state, results, reviewable_ids, today):
    """The state after this run. Cards this run did not try keep their entry; cards read, or left to the owner's
    "card not found" issue, lose it. An issuer whose cards all read again can alert afresh."""
    cards = dict(state.get("cards", {}))
    for r in results:
        reason = None if r.card_id in reviewable_ids else unread_reason(r) or stale_offer_reason(r)
        if reason:
            cards[r.card_id] = {"since": cards.get(r.card_id, {}).get("since", today), "reason": reason[:200]}
        else:
            cards.pop(r.card_id, None)
    return {"cards": cards, "alerted": dict(state.get("alerted", {}))}


def prune(state, issuer_of):
    """Drop cards no longer tracked, and alerts for issuers with nothing unread."""
    cards = {cid: e for cid, e in sorted(state["cards"].items()) if cid in issuer_of}
    troubled = {issuer_of[cid] for cid in cards}
    return {"cards": cards, "alerted": {i: d for i, d in sorted(state["alerted"].items()) if i in troubled}}


def by_issuer(state, issuer_of):
    groups = {}
    for cid, entry in state["cards"].items():
        groups.setdefault(issuer_of[cid], {})[cid] = entry
    return groups


def due_alerts(state, issuer_of, today):
    """Issuers with a card unread for long enough that have not been raised lately."""
    due = []
    for issuer, entries in sorted(by_issuer(state, issuer_of).items()):
        oldest = min(_day(e["since"]) for e in entries.values())
        last = state["alerted"].get(issuer)
        if (_day(today) - oldest).days >= ALERT_AFTER_DAYS and (not last or (_day(today) - _day(last)).days >= REPEAT_DAYS):
            due.append(issuer)
    return due


def our_own_trouble(results, surged_ids, issuer_of):
    """Reasons to fail at once, whatever the state says: problems no single bank explains."""
    reasons = []
    crashed = sorted({issuer_of[r.card_id] for r in results if "crashed" in r.flags})
    if crashed:
        reasons.append(f"Our own code crashed while checking {', '.join(crashed)}; see the traceback in the log.")
    surged = sorted({issuer_of[cid] for cid in surged_ids})
    if surged:
        reasons.append(f"Several cards vanished at once from {', '.join(surged)}: probably a site redesign.")
    tried, failing = set(), set()
    for r in results:
        reason = unread_reason(r)
        if reason or r.status != "skipped":
            tried.add(issuer_of[r.card_id])
        if reason and reason != "not found":
            failing.add(issuer_of[r.card_id])
    if len(tried) >= WIDESPREAD_MIN_ISSUERS and len(failing) >= WIDESPREAD_SHARE * len(tried):
        reasons.append(f"{len(failing)} of {len(tried)} issuers could not be read in the same run ({', '.join(sorted(failing))}): "
                       "more likely our network, browser or runner than all of them.")
    return reasons


def describe(state, issuer_of, name_of, issuers=None):
    """Markdown lines, one per issuer: how many cards, since when, why, and which."""
    lines = []
    for issuer, entries in sorted(by_issuer(state, issuer_of).items()):
        if issuers is not None and issuer not in issuers:
            continue
        since = min(e["since"] for e in entries.values())
        reasons = ", ".join(sorted({e["reason"] for e in entries.values()}))
        lines.append(f"- **{issuer}**: {len(entries)} card(s) unread since {since} ({reasons}): "
                     f"{', '.join(name_of.get(cid, cid) for cid in sorted(entries))}")
    return lines
