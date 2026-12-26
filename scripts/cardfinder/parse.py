"""Turn a welcome-offer sentence into numbers: bonus points, cash, free nights, minimum spend, time window.

No card is expected to word its offer in any particular way, or the same way twice: a card can advertise one bonus this
month, two stages the next, and lead with the spend the month after. So the text is not matched against whole-sentence
templates. It is read as a sequence of small pieces (an award, a spend requirement, a time window, another kind of
condition), and the pieces are then grouped into stages, in whatever order and number they come:

    "Earn A after you spend B in C months"                       one stage, award first
    "Spend B in C months and get A"                              one stage, spend first
    "... plus D when you reach E", "... then spend F more, get G"  any number of further stages

Rules (from the site owner, 2026-09-20):
  - authorized-user and employee-card bonuses do not count;
  - "spend X for Y, then earn 2 points per dollar on the next $Z" counts only the first part;
  - every stage after the first is kept as a separate tier, so the engine can include it when the household's spending
    reaches it;
  - gift cards and statement credits count as cash at face value;
  - free night awards are counted, not valued (the catalog assigns their value);
  - PQP and other perks are not valued; an old/new pair uses the second number and is flagged for review.
Anything the parser cannot place is left out and explained in `notes`; it never guesses. A note containing one of
REVIEW_MARKERS sends the card to a person.
"""
import re
from dataclasses import dataclass, field, asdict
from typing import List, Optional

REVIEW_MARKERS = ("struck-through", "no spend requirement found", "no time window", "no bonus amount", "first part", "please check")

# "150,000", "75000", or Capital One's shorthand "150K" / "$1.5K"
_NUM = r"(?:\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?[Kk]\b|\d{4,7})"
_MONEY = rf"\$({_NUM}|\d+)(?:\.\d\d)?"
_UNIT = r"(?:[A-Za-z]*points?|miles|Avios)"
_WORD_NUMBERS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                 "nine": 9, "ten": 10, "twelve": 12}


def _n(s):
    s = s.replace(",", "")
    return float(s[:-1]) * 1000 if s[-1:] in "Kk" else float(s)


def _count(word):
    return int(word) if word.isdigit() else _WORD_NUMBERS[word.lower()]


def _months(amount, unit):
    n, unit = _count(amount), unit.lower()
    if unit.startswith("day"):
        return max(1, round(n / 30))
    if unit.startswith("week"):
        return max(1, round(n * 7 / 30))
    return n * 12 if unit.startswith("year") else n     # months, billing cycles and statement periods


@dataclass
class Tier:
    points: Optional[float] = None
    cash_back: Optional[float] = None
    min_spend: Optional[float] = None
    window_months: Optional[int] = None
    note: str = ""
    # What min_spend means for this tier, so the site can word it correctly:
    #   "more"     - on top of the first tier's spend ("after spending $1,000 more")
    #   "total"    - cumulative since account opening, which already includes the earlier tiers' spend
    #                (Chase's Aeroplan: "$4,000 in 3 months ... Plus, 40,000 after you spend $20,000 in the first 12 months")
    #   "merchant" - spend at one named merchant or category, separate from the first tier's ("$500 at Hotels by Wyndham")
    basis: str = "more"
    merchant: str = ""
    free_night_awards: int = 0


@dataclass
class ParsedOffer:
    kind: str = "standard"                     # standard, match (no fixed amount), unparsed
    points: Optional[float] = None
    cash_back: Optional[float] = None
    free_night_awards: int = 0
    min_spend: Optional[float] = None
    window_months: Optional[int] = None
    additional_tiers: List[Tier] = field(default_factory=list)
    ceiling: bool = False                      # "as high as" / "up to": a maximum, not what everyone gets
    notes: List[str] = field(default_factory=list)   # anything a person should look at

    def to_dict(self):
        return asdict(self)


# ---- the pieces ----------------------------------------------------------------------------------------------------

_OLD_NEW = r"(?:strike\s+through\s+|old\s+bonus\s+)?"
_POINTS = re.compile(rf"(?<![\d$,.])(?:({_NUM})\s+{_OLD_NEW})?(?<![\d$,.])({_NUM})\s+(?:new\s+bonus\s+)?(?:[A-Za-z]+\s+){{0,4}}?{_UNIT}\b", re.I)
# "50,000 points after ..., plus 25,000 after you spend ...": the unit is said once
_BARE_POINTS = re.compile(rf"(?<![\d$,.])({_NUM})(?:\s+(?:more|extra|additional))?(?=\s+(?:after|when|once|if|for\s+spending)\b)|"
                          rf"(?<![\d$,.])({_NUM})\s+(?:more|extra|additional)(?=\s*(?:[.,;!]|$))", re.I)
_CASH = re.compile(
    rf"{_MONEY}\s+(?:(?:[A-Za-z-]+\s+){{0,3}}?(?:cash\s*back|cash\s+bonus|cash\s+rewards|statement\s+credits?|gift\s+card|egift|bonus|credits?|rewards|cash|back)|"
    r"(?-i:(?:[A-Z][A-Za-z-]*\s+){3,5}(?:[A-Za-z-]+\s+)?[Cc]redits?))\b", re.I)     # "$1,000 Capital One Business Travel credit"
# "3 Free Night Awards", "a Free Night Reward", or Hyatt's "4 free nights at any Category 1-4 Hyatt hotel" (2026-11-06)
_FREE_NIGHT = re.compile(
    r"\b(\d+|an?|one|two|three|four|five)\s+(?:additional\s+|more\s+|bonus\s+|extra\s+)?Free\s+Nights?(?:\s+(?:Award|Reward|Certificate)s?|(?=\s+(?:at|after|when|once|if|with)\b|\s*[(,+]))", re.I)

# A verb that can only introduce a spend requirement, or a looser word that does so when "$X in purchases" follows.
_FILLER = (r"(?:(?:at\s+least|over|more\s+than|up\s+to|your\s+first|the\s+first|just|only|(?P<total>a\s+(?:combined\s+)?total\s+of|a\s+combined)|"
           r"(?P<more>an\s+additional|another|an\s+extra|additional))\s+){0,3}")
_SPEND = re.compile(
    rf"\b(?:(?P<verb>spend(?:ing)?|spent|mak(?:e|ing)|reach(?:ing)?|hit(?:ting)?|charg(?:e|ing)|put(?:ting)?|totaling)|(?P<loose>purchases\s+of|after|with|once|when|on|of|by))\s+"
    rf"{_FILLER}\$(?P<amount>{_NUM}|\d+)(?:\.\d\d)?(?P<after>(?:\s+or\s+more)?(?:\s+(?:more|extra|additional)\b)?(?:\s+in\s+total\b|\s+total\b)?)", re.I)
_IN_PURCHASES = re.compile(r"\s+(?:(?:in|of|on)\s+)?(?:[A-Za-z]+\s+){0,3}?(?:purchases?|spend|spending|spent|transactions)\b", re.I)
_SPEND_TARGET = re.compile(r"\s+(on|in|at|with)\s+([^.,;]{0,70})", re.I)
_GENERAL_SPEND = re.compile(
    r"^(?:(?:your\s+new|your|the|all|any|new|eligible|qualifying|net|everyday|combined|total|card)\s+)*(?:purchases?|transactions|spend|spending|card|account)\b|"
    r"^(?:(?:the|your)\s+)?(?:first|months?|\d+|three|six|twelve|total)\b", re.I)
_WINDOW = re.compile(
    r"\b(?:in|within|during|over)\s+(?:the\s+|your\s+)?(?:first\s+)?(\d+|one|two|three|four|five|six|seven|eight|nine|ten|twelve)[\s-]+"
    r"(months?|days?|weeks?|years?|billing\s+(?:cycles?|periods?)|statement\s+(?:cycles?|periods?))|"
    r"\b(?:in|within|during|over)\s+(?:the\s+|your\s+)?first\s+(year)\b|\bby\s+(?:the\s+end\s+of\s+)?month\s+(\d+)\b|\b(?:in|during)\s+months\s+\d+\s*(?:-|–|to|through)\s*(\d+)\b", re.I)
_NO_SPEND_NEEDED = re.compile(
    r"\b(?:(?:on|upon|after|with)\s+(?:credit\s+|account\s+)?approval|(?:when|once|if)\s+(?:you(?:'re|\s+are)\s+)?approved|"
    r"(?:after|upon|on|with|when\s+you\s+make|once\s+you\s+make|after\s+you\s+make|after\s+making)\s+(?:your\s+|the\s+|a\s+)?(?:first|single)\s+(?:eligible\s+)?(?:purchase|use))\b", re.I)
_SAME_SPEND = re.compile(r"\bsame\s+(?:spend|spending|purchase)(?:\s+requirement)?\b", re.I)
_CARD_USER = re.compile(
    r"\badd(?:ing)?\b[^.;$]{0,30}?(?:authorized\s+user|employee)|\b(?:for|when|after|once)\s+(?:your\s+|an?\s+|each\s+|the\s+)?(?:first\s+)?(?:authorized\s+user|employee)", re.I)
_OTHER_CONDITION = re.compile(
    r"\b(?:after|when|once|if|by|for)\s+(?:you\s+)?(?:refer|enroll|transfer|link|sign|open|renew|maintain|set)(?:ing|ring|ling|ting|s)?\b", re.I)

# Anything that can be the condition of a welcome offer, for finding one on a page (extract.py)
REQUIREMENT = re.compile(rf"\b(?:spend(?:ing)?|reach(?:ing)?|charg(?:e|ing)|mak(?:e|ing)|totaling)\s+(?:[a-z]+\s+){{0,4}}?\$\d|"
                         rf"\b(?:after|with|once|when)\s+\$\d[\d,]*[Kk]?\s+(?:in|of|spent)\b|purchases\s+of\s+\$\d|your\s+first\s+\$\d|first\s+(?:eligible\s+)?purchase\b", re.I)

_BREAK = re.compile(r"[.!?]\s+(?=[A-Z0-9$†(])")
_ABBREVIATION = re.compile(r"(?:\b[A-Z]|\b(?:Inc|St|No|vs|Corp|Co))$")
# Benefits that come round again are never part of a one-time welcome offer.
RECURRING = re.compile(
    r"\b(?:each|every|per)\s+(?:(?:cardmembership|membership|account|calendar|cardmember|anniversary)\s+)?(?:year|anniversary|month|quarter)|"
    r"calendar\s+year|anniversary|\bannually\b|\bannual\b(?!\s+fee)|\bmonthly\b|\bquarterly\b|\bin\s+a\s+year\b", re.I)
_PER_DOLLAR = re.compile(r"\bby\s+earning\b|\bper\s+(?:\$1\b|dollar)|\bfor\s+(?:every|each)\s+\$|\bfor\s+(?:every|each)\s+dollar", re.I)

# Words before a dollar figure that show it is a price, a value or a threshold, not an award
_NOT_AN_AWARD = re.compile(
    r"(?:spend|spending|spent|after|totaling|least|make|makes|making|when|once|than|of|for|"
    r"redeemed\s+for(?:\s+an?)?|equal\s+to|equals|equivalent\s+to|worth|worth\s+up\s+to|valued\s+at|value\s+of|toward|that(?:['’]s|\s+is)(?:\s+an?)?)\s*$", re.I)
_VALUE_AFTER = re.compile(r"\s*(?:redemption\s+)?value\b", re.I)
# "75,000 points (was 60,000 points)", "up from 60,000 points"
_FORMER = re.compile(r"\b(?:was|were|previously|formerly|instead\s+of|up\s+from|not)\s*$", re.I)
_UP_TO = re.compile(r"(?:up\s+to|as\s+high\s+as)(?:\s+an?(?:\s+additional)?)?\s*$", re.I)
_JOINED = re.compile(r"^\W*(?:\d\s+)?(?:(?:and|plus|also|as\s+well\s+as|along\s+with|with|get|earn|receive|enjoy|an?|another|an\s+additional|up\s+to|additional|extra|bonus|of)\b\W*|\+\s*|&\s*)+$", re.I)
_FURTHER = re.compile(r"\b(?:plus|also|additional|another|extra|(?<!learn )(?<!see )more|then|next|after\s+that|total\s+of|in\s+total|second|bonus\s+on\s+top)\b", re.I)
_RESTATED = re.compile(r"^\W*(?:\(|,?\s*(?:awarded|paid|delivered|credited|given|issued)\s+(?:out\s+)?(?:as|in\s+the\s+form\s+of)|in\s+the\s+form\s+of|as)\W*$", re.I)
_MATCH = re.compile(r"match\s+(?:all\s+)?(?:of\s+)?the\s+(?:cash\s+back|miles)", re.I)
_COMPANION = re.compile(r"Companion\s+(?:Fare|Award|Certificate)|Comfort\s+Flight\s+Certificate", re.I)
_UNREAD_AMOUNT = re.compile(rf"\b(?:additional|another|extra)\s+\$?({_NUM})", re.I)


@dataclass
class _Piece:
    kind: str              # points, cash, night; spend, window; free (no spend needed), same, excluded, other
    start: int
    end: int
    value: float = 0
    up_to: bool = False
    credit: bool = False   # a statement or travel credit, which counts only when it is earned by general spending
    more: bool = False
    total: bool = False
    leading: bool = False
    specific: str = ""     # the merchant or category the spend must be at
    sentence: int = 0
    used: bool = False

    @property
    def award(self):
        return self.kind in ("points", "cash", "night")


@dataclass
class _Stage:
    awards: list
    spend: Optional[_Piece] = None
    window: Optional[int] = None
    sentence: int = 0


def sentences(text):
    """Spans of the sentences in text ("U.S. Bank" does not end one)."""
    spans, start = [], 0
    for m in _BREAK.finditer(text):
        if m.group(0)[0] == "." and _ABBREVIATION.search(text[max(0, m.start() - 5):m.start()]):
            continue
        spans.append((start, m.start()))
        start = m.end()
    return spans + [(start, len(text))]


def _spend_target(text, end):
    """The merchant or category a spend must be at, or "" for ordinary purchases."""
    m = _SPEND_TARGET.match(text[end:end + 110])
    if not m or _GENERAL_SPEND.match(m.group(2).strip()):
        return ""
    what = re.split(r"\s+(?:in|within|during|over|and|both|with|using|after)\b|\s+purchases?\b|\s+\d\s", m.group(2) + " ")[0].strip()
    return re.sub(r"^(?:eligible|qualifying)\s+", "", what)


def spends_with_limits(text):
    """(amount, months) for every spend requirement in text that is directly followed by its own first-months limit."""
    out = []
    for m in _SPEND.finditer(text):
        w = _WINDOW.search(text, m.end(), m.end() + 60)
        if w and "first" in w.group(0).lower() and w.group(1) and "$" not in text[m.end():w.start()] and not _BREAK.search(text[m.end():w.start()]):
            out.append((_n(m.group("amount")), _months(w.group(1), w.group(2))))
    return out


def _find_pieces(text, notes):
    """Every piece in one sentence-insensitive pass, in order, with anything that is not part of the offer left out."""
    pieces = []
    spends = []
    for m in _SPEND.finditer(text):
        if _n(m.group("amount")) < 50:
            continue        # "when you spend $1"
        if m.group("loose") and "purchases" not in m.group("loose").lower() and not _IN_PURCHASES.match(text, m.end()):
            continue        # "after $500", "of $95": only "$X in purchases" is a spend requirement here
        after = m.group("after").lower()
        lead = text[max(0, m.start() - 14):m.start()]
        spends.append(_Piece(
            "spend", m.start(), m.end(), _n(m.group("amount")),
            more=bool(m.group("more")) or bool(re.search(r"(?<!or )\b(?:more|extra|additional)\b", after)),
            total=bool(m.group("total")) or "total" in after or (m.group("verb") or "").lower().startswith("reach"),
            leading=not re.search(r"\b(?:after|when|once|if|by|to)\s+(?:you\s+)?$", lead, re.I) and not m.group("loose"),
            specific=_spend_target(text, m.end())))
    pieces += spends
    in_a_spend = lambda i: any(s.start <= i < s.end for s in spends)

    for m in _POINTS.finditer(text):
        if in_a_spend(m.start(2)) or _FORMER.search(text[max(0, m.start() - 14):m.start()]):
            continue
        if re.search(r"\b(?:redemption\s+level|requires?|costs?|costing|valued(?:\s+at)?|worth|valid\s+for|redeemable\s+for)\s+(?:up\s+to\s+|at\s+)?$", text[max(0, m.start() - 34):m.start()], re.I):
            continue        # what a free night costs, not a bonus
        if m.group(1):
            notes.append(f"struck-through pair (old and new figures); used the second, {m.group(2)}; please check")
        pieces.append(_Piece("points", m.start(), m.end(), _n(m.group(2)), up_to=bool(_UP_TO.search(text[max(0, m.start() - 30):m.start()]))))
    for m in _BARE_POINTS.finditer(text):
        named = [p for p in pieces if p.kind == "points" and p.start < m.start()]
        if named and not in_a_spend(m.start()) and not any(p.start <= m.start() < p.end for p in named):
            pieces.append(_Piece("points", m.start(), m.end(), _n(m.group(1) or m.group(2))))
    for m in _CASH.finditer(text):
        before = text[max(0, m.start() - 30):m.start()]
        if in_a_spend(m.start()) or _n(m.group(1)) == 0 or re.search(r"\bfee\b", m.group(0), re.I):
            continue
        if _NOT_AN_AWARD.search(before) or _FORMER.search(before) or _VALUE_AFTER.match(text, m.end()):
            continue
        pieces.append(_Piece("cash", m.start(), m.end(), _n(m.group(1)), up_to=bool(_UP_TO.search(before)),
                             credit=bool(re.search(r"credits?$", m.group(0), re.I))))
    for m in _FREE_NIGHT.finditer(text):
        pieces.append(_Piece("night", m.start(), m.end(), _count(m.group(1))))
    for m in _WINDOW.finditer(text):
        months = 12 if m.group(3) else int(m.group(4) or m.group(5)) if m.group(4) or m.group(5) else _months(m.group(1), m.group(2))
        pieces.append(_Piece("window", m.start(), m.end(), months))
    for kind, pattern in (("free", _NO_SPEND_NEEDED), ("same", _SAME_SPEND), ("excluded", _CARD_USER), ("other", _OTHER_CONDITION)):
        pieces += [_Piece(kind, m.start(), m.end()) for m in pattern.finditer(text)]

    pieces.sort(key=lambda p: (p.start, -p.end))
    spans = sentences(text)
    for p in pieces:
        p.sentence = next(i for i, (a, b) in enumerate(spans) if p.start <= b)
    return pieces, spans


def _drop_recurring_and_per_dollar(text, pieces, spans, notes):
    kept = []
    for i, p in enumerate(pieces):
        start, end = spans[p.sentence]
        if p.sentence > 0 and RECURRING.search(text[start:end]):
            continue
        rest = [q for q in pieces[i + 1:] if q.sentence == p.sentence]
        if p.award:
            until = min([q.start for q in rest if q.kind != "window"] + [end])
            if RECURRING.search(text[max(start, p.start - 12):until]) and not any(q.kind == "spend" and q.start == until for q in rest):
                continue
            if _PER_DOLLAR.search(text[p.end:min([q.start for q in rest if q.award] + [end, p.end + 90])]):
                notes.append("counted the first part only (the rest depends on further bonus spending)")
                continue
        if p.kind == "spend":
            until = min([q.start for q in rest if q.award or q.kind == "spend"] + [end])
            if RECURRING.search(text[p.end:until]):
                while kept and (kept[-1].award or kept[-1].kind == "window") and kept[-1].sentence == p.sentence:
                    kept.pop()      # the award this yearly spend earns goes with it
                continue
        kept.append(p)
    return kept


def _drop_headline_totals(text, pieces, notes):
    """"Up to 60,000 points: 30,000 points after ..." and "$500 cash back, awarded as 50,000 points" state one bonus twice."""
    out = []
    for p in pieces:
        prev = out[-1] if out else None
        if p.award and prev is not None and prev.award and prev.sentence == p.sentence:
            between = text[prev.end:p.start]
            if {p.kind, prev.kind} == {"points", "cash"} and _RESTATED.match(between):
                if prev.kind == "points":
                    continue                # "50,000 points (a $500 cash back ...)"
                notes.append("cash back that is awarded as points: counted once, as cash")
                continue
            if p.kind == prev.kind and prev.up_to and not p.up_to and not _JOINED.match(between):
                out.pop()
                notes.append("headline total")
        out.append(p)
    return out


def _starts_a_spend_first_stage(text, pieces, i):
    """True if spend i is followed, in its sentence, by the award it earns ("Spend $X in Y months and get Z")."""
    s = pieces[i]
    for j in range(i + 1, len(pieces)):
        q = pieces[j]
        if q.sentence != s.sentence or q.kind == "spend":
            return False
        if q.award:
            nxt = next((r for r in pieces[j + 1:] if r.sentence == s.sentence and r.kind != "window" and not r.award), None)
            return not (nxt and (nxt.kind != "spend" or not nxt.leading)
                        and not re.search(r"[,;:]|\band\b|\bthen\b", text[q.end:nxt.start]))
    return False


def _group(text, pieces, spans, notes):
    """Group the pieces into stages, each with its awards and the spend that earns them."""
    stages, pending, open_stage, free_awards = [], [], None, []
    skip_until_award = drop_next = False
    last = None

    def unplaced(awards):
        for a in awards:
            since = max([spans[a.sentence][0]] + [st.spend.end for st in stages if st.spend.end < a.start])
            if stages and not _FURTHER.search(text[since:a.end]):
                continue        # an ordinary benefit further down the page
            shown = f"${a.value:,.0f}" if a.kind == "cash" else f"{a.value:,.0f} {'points' if a.kind == 'points' else 'free night(s)'}"
            notes.append(f"{shown} is mentioned without a spend requirement and was not counted; please check")

    for i, p in enumerate(pieces):
        new_sentence = last is not None and p.sentence != last.sentence
        if new_sentence:
            open_stage, skip_until_award, drop_next = None, False, False
            carries_on = p.kind == "spend" and not _starts_a_spend_first_stage(text, pieces, i) or p.kind in ("same", "free")
            if pending and stages and not carries_on:
                unplaced(pending)
                pending = []
        if p.award:
            skip_until_award = False
            if drop_next:
                drop_next = False
            elif open_stage is not None and (not open_stage.awards or (
                    _JOINED.match(text[last.end:p.start]) and not _trailing_condition(text, pieces, i))):
                open_stage.awards.append(p)
            elif (stages and not pending and last.kind in ("spend", "window") and not new_sentence
                  and _JOINED.match(text[last.end:p.start]) and not _trailing_condition(text, pieces, i)):
                stages[-1].awards.append(p)     # "... after you spend $3,000 in 3 months, plus a $100 statement credit"
            else:
                pending.append(p)
        elif p.kind == "spend" and not skip_until_award:
            if pending and not (stages or free_awards) and _starts_a_spend_first_stage(text, pieces, i) and new_sentence:
                pending = []        # a headline ("75,000 bonus points.") before the sentence that spells the offer out
            if pending:
                stages.append(_Stage(pending, p, sentence=p.sentence))
                pending, open_stage = [], None
            elif _starts_a_spend_first_stage(text, pieces, i):
                open_stage = _Stage([], p, sentence=p.sentence)
                stages.append(open_stage)
        elif p.kind == "free" and pending:
            free_awards += pending
            pending = []
        elif p.kind == "same" and pending and stages:
            stages[0].awards += pending
            pending = []
        elif p.kind in ("excluded", "other"):
            if pending:
                if p.kind == "other":
                    notes.append("a bonus for something other than spending is not counted")
                pending = []
            else:
                drop_next = p.kind == "excluded" or not stages
            skip_until_award, open_stage = True, None
        if p.kind != "window" or last is None or last.kind == "spend":
            last = p
        elif p.sentence != last.sentence:
            last = p
    if stages:
        unplaced(pending)
    return stages, pending, free_awards


def _trailing_condition(text, pieces, i):
    """True if award i is followed by its own condition before another award ("... 20,000 points when you spend $6,000")."""
    prev = pieces[i]
    for q in pieces[i + 1:]:
        if q.sentence != prev.sentence:
            return False
        if q.award:     # "an additional 150K miles and a $1K travel credit when you reach ...": both wait for the condition
            if not _JOINED.match(text[prev.end:q.start]) or _FURTHER.search(text[prev.end:q.start]):
                return False
            prev = q
        elif q.kind != "window":
            return not (q.kind == "spend" and q.leading)
    return False


def _set_windows(pieces, stages, notes):
    spends = [s.spend for s in stages]
    windows = [p for p in pieces if p.kind == "window"]
    for st in stages:
        following = min([s.start for s in spends if s.start > st.spend.start] + [10 ** 9])
        barrier = min([p.start for p in pieces if p.award and st.spend.start < p.start and p in sum((o.awards for o in stages if o is not st), [])] + [following])
        for w in windows:
            if st.window is None and not w.used and w.sentence == st.spend.sentence and st.spend.start < w.start < barrier:
                st.window, w.used = int(w.value), True
    for st in stages:       # "Earn X in your first 3 months when you spend $Y"
        before = max([s.end for s in spends if s.end <= st.spend.start] + [-1])
        for w in windows:
            if st.window is None and not w.used and w.sentence == st.spend.sentence and before < w.start < st.spend.start:
                st.window = int(w.value)
                w.used = "ahead"
    if len(stages) > 1:
        # One window stated for every stage: up front ("In your first 4 months: Earn ... plus another ...") or at the end
        first = min(p.start for p in pieces if p.award or p.kind == "spend")
        ahead = next((w for w in windows if w.used == "ahead" and w.start < first), None)
        for st in stages:
            if st.window is None and ahead and st.sentence == ahead.sentence:
                st.window = int(ahead.value)
        for st, nxt in zip(stages[-2::-1], stages[:0:-1]):
            if st.window is None and nxt.window is not None and nxt.sentence == st.sentence:
                st.window = nxt.window
                notes.append("the time limit is stated once, at the end, for more than one stage")


def _amounts(awards, notes):
    """(points, cash, nights) of one stage; an amount stated twice is one item."""
    seen, repeated = {"points": [], "cash": [], "night": []}, False
    for a in awards:
        if a.value in seen[a.kind]:
            repeated = True
        else:
            seen[a.kind].append(a.value)
    if repeated:
        notes.append("a repeated amount was merged into one")
    return (sum(seen["points"]) or None, sum(seen["cash"]) or None, int(sum(seen["night"])))


def _drop_choices(text, stages, notes):
    """"60,000 points or a $600 credit": a choice is one bonus, so the first is counted and a person is asked to look."""
    for st in stages:
        kept = []
        for a in sorted(st.awards, key=lambda a: a.start):
            if kept and re.match(r"^\W*(?:your\s+choice\s+of\s+)?or\b", text[kept[-1].end:a.start], re.I):
                notes.append("the offer is a choice between bonuses; counted the first, please check")
                continue
            kept.append(a)
        st.awards = kept


def _drop_specific_credits(stages, notes):
    """Owner rule: a statement credit earned by a specific kind of spending is not counted; other awards are."""
    for st in stages:
        if st.spend.specific:
            for a in [a for a in st.awards if a.credit]:
                notes.append(f"a statement credit tied to specific spending is not counted (${a.value:,.0f})")
                st.awards.remove(a)
    return [st for st in stages if st.awards]


def _merge_repeats(text, stages, spans, notes):
    """The same requirement stated again adds its new awards to the stage it repeats."""
    out = []
    for st in stages:
        same = next((o for o in out if o.spend.value == st.spend.value and o.spend.specific == st.spend.specific and not st.spend.more
                     and (o.window is None or st.window in (None, o.window))), None)
        if same:
            same.awards += st.awards
            same.window = same.window or st.window
            continue
        if out and st.sentence != out[-1].sentence and not _FURTHER.search(text[spans[st.sentence][0]:max(st.spend.end, *(a.end for a in st.awards)) + 25]):
            # Nothing says "plus" or "more". Right after the offer it is its next stage; further down it is another card's offer.
            begins = min([st.spend.start] + [a.start for a in st.awards])
            if st.sentence != out[-1].sentence + 1 or begins - spans[st.sentence][0] > 20:
                notes.append("another spending bonus is mentioned further down and was not counted; please check")
                continue
            notes.append("another spending bonus follows that is not clearly on top of the first; counted as a further stage, please check")
        out.append(st)
    return out


def parse_offer(raw):
    text = re.sub(r"[®™℠†‡]", "", raw)
    text = re.sub(r"\s+", " ", text).strip()
    out, notes = ParsedOffer(), []

    pieces, spans = _find_pieces(text, notes)
    pieces = _drop_recurring_and_per_dollar(text, pieces, spans, notes)
    pieces = _drop_headline_totals(text, pieces, notes)
    stages, pending, free_awards = _group(text, pieces, spans, notes)
    _set_windows(pieces, stages, notes)
    _drop_choices(text, stages, notes)
    stages = _merge_repeats(text, _drop_specific_credits(stages, notes), spans, notes)

    # "Earn 100,000 points: 60,000 after ..., plus 40,000 after ...": the leading figure is the sum of the stages
    if len(stages) > 1:
        first = sorted((a for a in stages[0].awards if a.kind == "points"), key=lambda a: a.start)
        if len(first) > 1 and first[0].value == sum(a.value for st in stages for a in st.awards if a.kind == "points") - first[0].value:
            stages[0].awards.remove(first[0])
    # Two different point figures side by side with nothing joining them: the one next to the condition is the bonus
    for st in stages:
        pts = sorted((a for a in st.awards if a.kind == "points"), key=lambda a: a.start)
        for a, b in zip(pts, pts[1:]):
            if a.value != b.value and not re.search(r"\+|\band\b|\bplus\b|\balso\b|\badditional\b|\banother\b", text[a.end:b.start + 25], re.I):
                st.awards.remove(a)
                notes.append(f"two point figures for one requirement; used {b.value:,.0f}, please check")

    base = stages[0] if stages else _Stage([])
    if not stages and not free_awards:
        base.awards = [p for p in pending if p.sentence == pending[0].sentence]      # an amount with no requirement at all
    if not stages and not free_awards and "counted the first part only (the rest depends on further bonus spending)" in notes:
        base.awards = []        # "10,000 points for each $1,000 you spend, up to 50,000 points": no fixed amount
    free, earned = _amounts(free_awards, notes), _amounts(base.awards, notes)    # separate requirements, so equal amounts are two bonuses
    out.points, out.cash_back, out.free_night_awards = ((a or 0) + (b or 0) or None for a, b in zip(free, earned))
    out.free_night_awards = out.free_night_awards or 0
    base.awards = free_awards + base.awards
    if base.spend:
        out.min_spend, out.window_months = base.spend.value, base.window
        if base.spend.specific:
            notes.append("the spend must be at a specific merchant or category; please check")
    elif free_awards:
        w = next((p for p in pieces if p.kind == "window" and p.sentence == free_awards[-1].sentence), None)
        out.window_months = int(w.value) if w else None

    first_total = reached = out.min_spend or 0
    for st in stages[1:]:
        points, cash, nights = _amounts(st.awards, notes)
        t = Tier(points=points, cash_back=cash, free_night_awards=nights, min_spend=st.spend.value, window_months=st.window)
        if st.spend.specific:
            t.basis, t.merchant, t.note = "merchant", st.spend.specific, "the spend must be at a specific merchant"
        elif st.spend.more or (not st.spend.total and st.spend.value <= reached):
            if not st.spend.more:
                notes.append("a later stage asks for no more than an earlier one; read as on top of it, please check")
            if reached == first_total:
                t.basis = "more"
            else:       # on top of an earlier extra stage: the site counts "more" from the first stage, so state the running total
                t.basis, t.min_spend = "total", reached + st.spend.value
                t.note = "spend is a total from account opening: this stage comes on top of the earlier ones"
            reached += st.spend.value
        else:
            # No "more": the issuer states the spend as a figure for the whole window since opening, which already
            # counts what was spent for the earlier stages (Chase's phrasing).
            t.basis, reached = "total", st.spend.value
            t.note = "spend is a total from account opening, not on top of the first tier's spend"
        if t.window_months is None and base.window is not None:
            notes.append("no time window found for a later stage")
        out.additional_tiers.append(t)

    if "headline total" in notes:
        notes = [n for n in notes if n != "headline total"]
        if not out.additional_tiers:
            notes.append("counted the first part only (the rest depends on further bonus spending)")
    if (out.points is None and out.cash_back is None and not out.free_night_awards) or (_MATCH.search(text) and not stages and not free_awards):
        out.points = out.cash_back = None       # "if you earn $50 cash back, we'll give you another $50" is an example
        out.free_night_awards = 0
        if _MATCH.search(text):
            out.kind, out.notes = "match", ["first-year match of what is earned; no fixed bonus amount"]
        else:
            out.kind = "unparsed"
            out.notes = notes + ["no bonus amount recognised; read the offer text"]
        return out
    if _MATCH.search(text):
        notes.append("also matches what is earned in the first year (not valued)")

    if _COMPANION.search(text[:spans[base.sentence][1]]):
        notes.append("also includes a companion fare, certificate or award (not valued)")
    if re.search(r"authorized\s+user|employee\s+card", text, re.I):
        notes.append("an authorized-user or employee-card bonus is excluded")
    out.ceiling = any(a.up_to for a in base.awards) or bool(re.search(r"as\s+high\s+as", text[:spans[0][1]], re.I))
    if out.min_spend is None:
        notes.append("awarded on approval or first use, no spend requirement" if free_awards else "no spend requirement found")
    elif out.window_months is None:
        notes.append("no time window found")
    # Safety net: "an additional 25,000 ..." that no rule above took in means new wording, which must be seen, not lost
    placed = [st.spend for st in stages] + [p for p in pieces if p.sentence > base.sentence]
    for p in pieces:
        if p.kind == "spend" and p not in placed and p.value not in [q.value for q in placed] and base.spend and not re.search("not counted|excluded|not understood", " ".join(notes)):
            notes.append(f"a spend of ${p.value:,.0f} is mentioned but what it earns was not understood; please check")
    counted = [p for p in pieces if p.award or p.kind == "spend"]
    for m in _UNREAD_AMOUNT.finditer(text[:spans[base.sentence][1]]):
        if not any(p.start <= m.start(1) < p.end for p in counted) and not any("first part" in n or "authorized" in n for n in notes):
            notes.append(f"\"{m.group(0)}\" was not understood; please check")
    out.notes = list(dict.fromkeys(notes))
    return out
