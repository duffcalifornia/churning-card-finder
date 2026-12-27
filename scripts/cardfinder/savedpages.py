"""Read an offer from a card page a person saved in their own browser, for cards whose bank refuses our automated reads."""
import datetime
import email
import email.policy
import html as html_lib
import os
import plistlib
import re
from dataclasses import dataclass, field
from typing import List, Optional
from urllib.parse import urlsplit

from .extract import extract_fee, extract_offer, from_main_heading, looks_like_error_page, page_text
from .hotels import complete_offer, offer_in_lines, visible_lines
from .matching import page_matches_card
from .parse import REVIEW_MARKERS, parse_offer

PAGE_TYPES = (".html", ".htm", ".mhtml", ".mht", ".webarchive")


@dataclass
class Reading:
    path: str
    problem: str = ""                 # why nothing can be taken from this file; empty if there is an offer
    card: Optional[object] = None
    text: str = ""
    fee: Optional[float] = None
    checked_on: str = ""
    doubts: List[str] = field(default_factory=list)


def utc_day(timestamp):
    """The UTC date, which is what the daily run on GitHub dates its reads and changelog entries by."""
    return datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc).date().isoformat()


def find_files(paths):
    """The saved pages among the given files and folders (not the "_files" folders a browser saves next to a page)."""
    found = []
    for path in paths:
        path = os.path.expanduser(path)
        if os.path.isdir(path):
            found += sorted(os.path.join(path, n) for n in os.listdir(path) if n.lower().endswith(PAGE_TYPES))
        else:
            found.append(path)
    return found


def load_html(path):
    """The page's HTML from any of the formats browsers save. Raises ValueError if there is none."""
    with open(path, "rb") as f:
        raw = f.read()
    kind = os.path.splitext(path)[1].lower()
    if kind == ".webarchive":
        try:
            main = plistlib.loads(raw)["WebMainResource"]
            return main["WebResourceData"].decode(main.get("WebResourceTextEncodingName") or "utf-8", errors="replace")
        except (plistlib.InvalidFileException, KeyError, LookupError, AttributeError, TypeError) as e:
            raise ValueError("not a readable web archive") from e
    if kind in (".mhtml", ".mht"):
        for part in email.message_from_bytes(raw, policy=email.policy.default).walk():
            if part.get_content_type() == "text/html":
                return part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", errors="replace")
        raise ValueError("no web page inside this file")
    return raw.decode("utf-8", errors="replace")


def _address(url):
    parts = urlsplit(html_lib.unescape(url))
    return parts.netloc.lower().removeprefix("www."), parts.path.rstrip("/").lower()


def page_address(page_html):
    """The address the page gives as its own, or None."""
    for tag in re.findall(r"<link\b[^>]*>", page_html, re.I):
        href = re.search(r"""\bhref\s*=\s*["']([^"']+)["']""", tag, re.I)
        if href and re.search(r"""\brel\s*=\s*["']?canonical\b""", tag, re.I):
            return _address(href.group(1))
    return None


def which_card(page_html, cards):
    """The one card this page is about: by the page's own address, else by its title or heading if only one fits."""
    address = page_address(page_html)
    by_address = [c for c in cards if address and any(_address(u) == address for u in c.urls)]
    matches = by_address or [c for c in cards if page_matches_card(c, page_html)]
    return matches[0] if len(matches) == 1 else None


def judge(reading):
    """Fill in problem and doubts for the reading's offer text."""
    p = parse_offer(reading.text)
    if not complete_offer(p):
        reading.problem = f"the offer found is not complete (it needs an amount, a spend and a time limit): {reading.text[:160]!r}"
    reading.doubts += [n for n in p.notes if any(m in n for m in REVIEW_MARKERS)]
    if p.ceiling:
        reading.doubts.append('this is an "up to" amount, not what everyone gets')
    return reading


def _parsed(offer):
    return parse_offer(offer.full_text or offer.text)


def _figures(offer):
    p = _parsed(offer)
    return [(s.points, s.cash_back, s.free_night_awards, s.min_spend, s.window_months) for s in [p, *p.additional_tiers]]


def read_file(path, cards):
    """What a saved page says. cards: every tracked card, so a page of a card we do not need by hand is named as such."""
    reading = Reading(path)
    try:
        page_html = load_html(path)
        reading.checked_on = utc_day(os.path.getmtime(path))
    except (OSError, ValueError) as e:
        reading.problem = f"could not be read: {e}"
        return reading
    reading.card = which_card(page_html, cards)
    if reading.card is None:
        reading.problem = ("the bank served an error page" if looks_like_error_page(page_text(page_html)) else
                           "not recognised as one card's own page")
        return reading
    offer, line = extract_offer(page_text(page_html)), offer_in_lines(visible_lines(page_html)[1])
    # The page as one text finds stages set apart from each other; a single line has none of the menu text around it.
    if line and (not offer or not complete_offer(_parsed(offer)) or _figures(offer) == _figures(line)):
        offer = line
    if not offer:
        reading.problem = "no offer on the saved page; let the page finish loading, then save it again (or use --text)"
        return reading
    if offer.struck_through:
        reading.doubts.append("the page shows an old and a new figure")
    reading.text = offer.full_text or offer.text
    fee = extract_fee(page_text(from_main_heading(page_html)))
    reading.fee = fee.amount if fee and not fee.first_year_waived else None
    return judge(reading)
