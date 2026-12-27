"""Welcome offers read from a partner's own credit card page (IHG, Hilton, Marriott, Alaska's Atmos Rewards, Norwegian Cruise Line).

The hotel's page and the issuer's own card page describe the same card but can differ: one gets a new offer first,
or lists a different one. Both are read every day, and cardfinder.choose keeps whichever is better.

A hotel page lists several cards one after another, each under a heading with the card's name, so a card's offer is
read from the stretch of page between its heading and the next card's heading. A card's name often appears again
elsewhere (a teaser at the top, a comparison table), and the teaser may state only a headline with no spend
requirement; the first stretch that states a complete offer is the one used.

Alaska's page is different: its cards are drawn by scripts from a block of data in the page itself (__NEXT_DATA__), which
our ordinary plain request gets in full. It is how the two Atmos personal cards are read while Bank of America refuses us.

Norwegian's page is about its one card, so there are no headings to go by: its title must name the card, and the offer is
the one complete offer stated in any of its lines.

Nothing here raises: a hotel page that cannot be read leaves the card with the issuer's offer, which is exactly what the
site showed before this existed.
"""
import dataclasses
import html as html_lib
import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Dict, List, Optional

from .extract import FOLLOWING_CHARS, Offer, extract_offer, further_stages, looks_like_error_page
from .models import FetchError
from .parse import parse_offer

MAX_SEGMENT_CHARS = 4000
_OFFER_ENDS = re.compile(r"offer\s+ends\s+\d{1,2}/\d{1,2}/\d{2,4}", re.I)
_ENDS_WINDOW = 250


@dataclass
class HotelSite:
    name: str
    url: str
    cards: Dict[str, List[str]]     # card id -> the heading(s) the page uses for it (for page data: its tag there)
    page_data: bool = False         # offers are read from the page's __NEXT_DATA__, with a plain request and no browser
    single_card: bool = False       # a page about one card, which a plain request gets in full; its title must contain the heading

    @property
    def plain(self):
        return self.page_data or self.single_card


@dataclass
class HotelRead:
    card_id: str
    status: str                     # found, not_found
    site: str
    url: str
    offer: Optional[Offer] = None


@dataclass
class SiteResult:
    site: str
    url: str
    status: str                     # ok, unreadable, error_page, no_cards_recognised
    detail: str = ""
    reads: List[HotelRead] = field(default_factory=list)


HOTEL_SITES = [
    HotelSite("ihg", "https://www.ihg.com/onerewards/content/us/en/creditcard", {
        "chase-ihg-premier": ["IHG One Rewards Premier Credit Card"],
        "chase-ihg-premier-select": ["IHG One Rewards Premier Select Credit Card"],
        "chase-ihg-traveler": ["IHG One Rewards Credit Card"],
        "chase-ihg-premier-business": ["IHG One Rewards Business Credit Card"],
    }),
    HotelSite("hilton", "https://www.hilton.com/en/hilton-honors/credit-cards/", {
        "amex-hilton-honors": ["Hilton Honors Card"],
        "amex-hilton-surpass": ["Hilton Honors Surpass Card"],
        "amex-hilton-aspire": ["Hilton Honors Aspire Card", "Hilton Honors Aspire Card - Our Best Points Offer Yet"],
        "amex-hilton-business": ["Hilton Honors Business Card"],
    }),
    HotelSite("marriott", "https://www.marriott.com/credit-cards.mi", {
        "chase-marriott-boundless": ["Marriott Bonvoy Boundless Credit Card from Chase"],
        "chase-marriott-bold": ["Marriott Bonvoy Bold Credit Card from Chase"],
        # The Amex Marriott cards (Bevy, Brilliant, Business) are held back on purpose (site owner, 2026-10-01): Amex is paused, so
        # their cached offers cannot be checked against Marriott's page, and Marriott's lower Bevy and Brilliant offers would
        # replace Amex's expired ones. Add them back once Amex has been re-read.
    }),
    # Issued by Bank of America, whose own pages for these two refuse us (registry.py). The Atmos business card is left
    # out: its Bank of America page is still read.
    HotelSite("alaska", "https://www.alaskaair.com/atmosrewards/content/credit-cards", {
        "boa-alaska": ["ascent"],
        "boa-atmos-summit": ["summit"],
    }, page_data=True),
    # Issued by Bank of America too. Norwegian says its own offer must be applied for from its page and can differ elsewhere.
    HotelSite("norwegian", "https://www.ncl.com/world-points", {
        "boa-norwegian-cruise": ["Norwegian Cruise Line World Mastercard Credit Card"],
    }, single_card=True),
]

_BLOCK_TAG = re.compile(
    r"</?(?:address|article|aside|blockquote|body|br|button|dd|div|dl|dt|figcaption|figure|footer|form|h[1-6]|header|hr|"
    r"li|main|nav|ol|p|section|table|tbody|td|tfoot|th|thead|tr|ul|a|label|option|select)\b[^>]*>", re.I)


def block_lines(raw_html):
    """The page as one string per block element, so a heading is a line of its own."""
    raw_html = re.sub(r"<script.*?</script>|<style.*?</style>|<!--.*?-->", " ", raw_html, flags=re.S | re.I)
    raw_html = _BLOCK_TAG.sub("\n", raw_html)
    raw_html = re.sub(r"<[^>]+>", " ", raw_html)
    lines = (re.sub(r"\s+", " ", html_lib.unescape(line)).strip() for line in raw_html.split("\n"))
    return [line for line in lines if line]


class _VisibleText(HTMLParser):
    """Text outside scripts and styles, a line per block element. Unlike the regular expressions above it is not confused by
    markup kept inside an attribute (Norwegian's page repeats its text, tags and all, in data attributes)."""
    HIDDEN = {"script", "style", "noscript", "template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.hidden, self.title, self._in_title = [], 0, "", False

    def _edge(self, tag):
        self.out.append("\n" if _BLOCK_TAG.fullmatch(f"<{tag}>") else " ")

    def handle_starttag(self, tag, attrs):
        self.hidden += tag in self.HIDDEN
        self._in_title = self._in_title or (tag == "title" and not self.title)
        self._edge(tag)

    def handle_endtag(self, tag):
        self.hidden -= tag in self.HIDDEN and self.hidden > 0
        self._in_title = self._in_title and tag != "title"
        self._edge(tag)

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.hidden:
            self.out.append(data)


def visible_lines(raw_html):
    """(title, [line, ...]) of a page as a reader sees it."""
    parser = _VisibleText()
    parser.feed(raw_html)
    parser.close()
    lines = (_clean(line) for line in "".join(parser.out).split("\n"))
    return _clean(parser.title), [line for line in lines if line]


def complete_offer(p):
    """An amount, with a spend requirement and a time limit: enough to publish."""
    return bool(p.kind == "standard" and (p.points or p.cash_back or p.free_night_awards) and p.min_spend and p.window_months)


def offer_in_lines(lines):
    """The one complete offer stated in any line, or None if there is none, or two that differ: never guess."""
    offers = {}
    for line in lines:
        found = _offer_in(line)
        p = parse_offer(found.full_text or found.text) if found else None
        if p and complete_offer(p):
            offers.setdefault((p.points, p.cash_back, p.free_night_awards, p.min_spend, p.window_months, repr(p.additional_tiers)), found)
    return next(iter(offers.values())) if len(offers) == 1 else None


def _norm(text):
    """Letters and digits only, lower case: '®', '™', dashes and spacing around inline tags do not matter."""
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _segments(lines, headings):
    """{card id: [text between each of its headings and the next heading of any card]}."""
    by_heading = {_norm(h): cid for cid, hs in headings.items() for h in hs}
    marks = [(i, by_heading[_norm(line)]) for i, line in enumerate(lines) if _norm(line) in by_heading]
    out = {}
    for n, (i, cid) in enumerate(marks):
        end = marks[n + 1][0] if n + 1 < len(marks) else len(lines)
        text = " ".join(lines[i + 1:end])
        text = re.sub(r"\$\s+(?=\d)", "$", re.sub(r"\s+", " ", text))[:MAX_SEGMENT_CHARS]
        out.setdefault(cid, []).append(text)
    return out


def _offer_in(text):
    """The first complete offer in this stretch of page, or None.

    Unlike an issuer's page, a hotel page does not mark where an offer ends (no footnote asterisks), so the text that
    follows the offer is mostly ongoing benefits ("Enjoy one Free Night Reward", "$50 in statement credits each quarter").
    Only the offer sentence is kept, plus any sentence straight after it that states a further stage with its own spend
    requirement, and its "Offer ends" date, which the choice between sources needs.
    """
    found = extract_offer(text)
    if not found or found.method == "headline_bonus":
        return None
    start = text.find(found.text)
    tail = text[start + len(found.text):start + len(found.text) + _ENDS_WINDOW] if start >= 0 else ""
    ends = _OFFER_ENDS.search(tail)
    parts = [found.text.rstrip(".")] + further_stages(text[start + len(found.text):start + len(found.text) + FOLLOWING_CHARS] if start >= 0 else "")
    if ends:
        parts.append(ends.group(0))
    return dataclasses.replace(found, full_text=". ".join(parts) + "." if len(parts) > 1 else found.text)


_NEXT_DATA = re.compile(r'<script[^>]*\bid="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
_LINEUP = "product-lineup"      # the block that lists the cards on offer; banners elsewhere repeat old campaigns


def _clean(text):
    return re.sub(r"[\s\u200b\u2028]+", " ", text or "").strip()


def _lineup_entries(node):
    """Every entry of the page's card lineup, wherever the page's data nests it."""
    if isinstance(node, dict):
        if _LINEUP in str(node.get("title") or "") and isinstance(node.get("tags"), list) and isinstance(node.get("headline"), dict):
            yield node
        for value in node.values():
            yield from _lineup_entries(value)
    elif isinstance(node, list):
        for value in node:
            yield from _lineup_entries(value)


def _page_data_offers(raw_html, cards):
    """{card id: offer or None} for the cards in the lineup; empty if the page has no lineup we recognise."""
    m = _NEXT_DATA.search(raw_html)
    try:
        entries = list(_lineup_entries(json.loads(m.group(1)))) if m else []
    except ValueError:
        entries = []
    offers = {}
    for cid, tags in cards.items():
        texts = {_clean(f"{(e['headline'] or {}).get('small') or ''} {(e.get('subheadline') or {}).get('small') or ''}")
                 for e in entries if set(tags) & set(e["tags"])}
        if not texts:
            continue
        # Two different offers for one card, or one that does not state its spend and time limit, is not a read: never guess.
        text = texts.pop().rstrip(".") if len(texts) == 1 else ""
        p = parse_offer(text) if text else None
        complete = p and p.kind == "standard" and (p.points or p.cash_back) and p.min_spend and p.window_months
        offers[cid] = Offer(text=text, method="after_spend", ceiling=p.ceiling, full_text=text) if complete else None
    return offers


def read_site(site, fetcher):
    """Read every card this hotel page lists. Never raises."""
    try:
        page = fetcher.fetch(site.url)
    except FetchError as e:
        return SiteResult(site.name, site.url, "unreadable", str(e))
    lines = block_lines(page.html)
    if site.page_data:
        offers = _page_data_offers(page.html, site.cards)
        if not offers:
            return SiteResult(site.name, site.url, "no_cards_recognised", "the page's data has no card lineup we recognise")
        return SiteResult(site.name, site.url, "ok", reads=[
            HotelRead(cid, "found" if offers.get(cid) else "not_found", site.name, page.url, offers.get(cid)) for cid in site.cards])
    if site.single_card:
        title, lines = visible_lines(page.html)
        [(cid, headings)] = site.cards.items()
        if not any(_norm(h) in _norm(title) for h in headings):
            return SiteResult(site.name, site.url, "no_cards_recognised", f"the page's title is not the card's: {title[:80]!r}")
        offer = offer_in_lines(lines)
        return SiteResult(site.name, site.url, "ok", reads=[HotelRead(cid, "found" if offer else "not_found", site.name, page.url, offer)])
    if looks_like_error_page(" ".join(lines)):
        return SiteResult(site.name, site.url, "error_page", "the site served an error or block page")
    segments = _segments(lines, site.cards)
    if not segments:
        return SiteResult(site.name, site.url, "no_cards_recognised",
                          "none of the expected card headings were on the page (a redesign, or a page we were not given)")
    reads = []
    for cid in site.cards:
        offer = None
        for text in segments.get(cid, []):
            offer = _offer_in(text)
            if offer:
                break
        reads.append(HotelRead(cid, "found" if offer else "not_found", site.name, page.url, offer))
    return SiteResult(site.name, site.url, "ok", reads=reads)


def read_sites(sites, fetcher, wanted_ids, sleep=None, delay=0.0):
    """Read the sites that list at least one wanted card."""
    results = []
    for site in sites:
        if not wanted_ids & set(site.cards):
            continue
        if results and sleep and delay:
            sleep(delay)
        results.append(read_site(site, fetcher))
    return results


def merge_hotel_offers(results, last_hotel_offers, today):
    """Fold successful reads into the cache; a card not read this run keeps its entry (and its date, so it can go stale)."""
    merged = dict(last_hotel_offers)
    for result in results:
        for r in result.reads:
            if r.status != "found":
                continue
            entry = {"seen": today, "site": r.site, "url": r.url, "text": r.offer.text}
            if r.offer.full_text and r.offer.full_text != r.offer.text:
                entry["full_text"] = r.offer.full_text
            merged[r.card_id] = entry
    return merged


def format_site_result(result):
    lines = [f"[HOTEL {result.site}] {result.url}: {result.status}" + (f" ({result.detail})" if result.detail else "")]
    for r in result.reads:
        lines.append(f"    {r.card_id}: " + (r.offer.text if r.offer else "(no complete offer found on this page)"))
    return "\n".join(lines)
