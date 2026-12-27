"""Notice when a card we cannot read may have a new offer, from the one-line summary its page gives search engines.

Bank of America's personal card pages answer a plain request, but the offer is added by scripts, for which the site refuses
our browser (see the boa entry in registry.py). The page's description is there without scripts, and some name the bonus:
"Plus, a $200 cash rewards bonus offer." It has no spend requirement and may itself be out of date, so it never changes an
offer: when its amount is not the one we show, the owner is asked to look at the page, once for each disagreement.

The state lives in summary_alerts.json: {card id: {"summary": what it said, "ours": what we showed, "since": date}}.
"""
import html
import re

from .matching import page_matches_card
from .models import FetchError
from .parse import parse_offer

GIVE_UP_AFTER = 3   # failures in a row: the site is refusing us, so stop asking for today

_META = re.compile(r"<meta\b[^>]*>", re.I)
_CASH = re.compile(r"(up\s+to\s+)?\$(\d[\d,]*)\s+(?:(?:online|cash|rewards|back|statement|credit|welcome|new)\s+){0,4}bonus\b", re.I)
_POINTS = re.compile(r"(up\s+to\s+)?(?<![\d$,.])(\d[\d,]*)\s+(?:(?:online|welcome|new)\s+){0,2}bonus\s+(?:points|miles)\b", re.I)


def page_description(page_html):
    """The page's <meta name="description">, or ""."""
    for tag in _META.findall(page_html):
        if re.search(r"""\bname\s*=\s*["']description["']""", tag, re.I):
            m = re.search(r"""\bcontent\s*=\s*(?:"([^"]*)"|'([^']*)')""", tag, re.I)
            if m:
                return re.sub(r"\s+", " ", html.unescape(m.group(1) or m.group(2) or "")).strip()
    return ""


def bonus_in(description):
    """("cash" or "points", amount) for the one bonus a description names; None if it names none, several, or an "up to"."""
    found = {(unit, float(m.group(2).replace(",", ""))) for unit, pattern in (("cash", _CASH), ("points", _POINTS))
             for m in pattern.finditer(description) if not m.group(1)}
    return found.pop() if len(found) == 1 else None


def bonuses_shown(entry):
    """Every way the offer we show could be summed up as one figure: each stage alone, and everything together."""
    p = parse_offer(entry.get("full_text") or entry["text"])
    stages = [p, *p.additional_tiers]
    amounts = {("cash", s.cash_back) for s in stages} | {("points", s.points) for s in stages}
    amounts |= {("cash", sum(s.cash_back or 0 for s in stages)), ("points", sum(s.points or 0 for s in stages))}
    return {(unit, amount) for unit, amount in amounts if amount}


def words(bonus):
    unit, amount = bonus
    return f"${amount:,.0f}" if unit == "cash" else f"{amount:,.0f} points"


def read_summaries(cards, fetcher):
    """({card id: description}, [problem]) for the cards' own pages. Never raises: this is a hint, not a source."""
    read, problems, failed = {}, [], 0
    for card in cards:
        if failed >= GIVE_UP_AFTER:
            problems.append(f"stopped after {failed} failures in a row")
            break
        try:
            page = fetcher.fetch(card.urls[0])
        except FetchError as e:
            failed += 1
            problems.append(f"{card.names[0]}: {e}")
            continue
        if not page_matches_card(card, page.html):
            failed += 1
            problems.append(f"{card.names[0]}: the page is not this card's")
            continue
        failed = 0
        read[card.id] = page_description(page.html)
    return read, problems


def compare(read, offers, state, today):
    """(state after this run, card ids to raise now). A card is raised when its disagreement is new or has changed; one
    whose summary agrees again, or no longer names an amount, is forgotten. A card not read today keeps its entry."""
    after, raise_now = dict(state), []
    for cid, description in read.items():
        bonus = bonus_in(description)
        if cid not in offers or not bonus or bonus in bonuses_shown(offers[cid]):
            after.pop(cid, None)
            continue
        ours = " + ".join(words(b) for b in sorted(bonuses_shown(offers[cid]))) or "no amount"
        entry = {"summary": words(bonus), "ours": ours}
        if {k: state.get(cid, {}).get(k) for k in entry} != entry:
            raise_now.append(cid)
            after[cid] = {**entry, "since": today}
    return dict(sorted(after.items())), raise_now


def describe(state, ids, offers, name_of, url_of):
    """Markdown lines, one per card."""
    return [f"- **{name_of[cid]}**: the bank's page summary says {state[cid]['summary']}, the site shows {state[cid]['ours']} "
            f"(last checked {offers[cid]['seen']}). [Open the card's page]({url_of[cid]})" for cid in ids]
