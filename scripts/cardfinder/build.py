"""Build the structured offer records the site will use from the recorded offer texts."""
from .parse import REVIEW_MARKERS, parse_offer


def _tier(t):
    return {"points": t.points, "cashBack": t.cash_back, "minSpend": t.min_spend, "windowMonths": t.window_months, "note": t.note,
            "freeNightAwards": t.free_night_awards, "spendBasis": t.basis, "merchant": t.merchant}


def _keep_known_windows(parsed, last):
    """An issuer can word one offer several ways and leave the time limit out of some (Venture X Business, 2026-12: "150K
    when you spend $40K" with "in your first 4 months" only elsewhere on the page). Where the award and the spend are the
    ones we had, the time limit read then still applies; without one the site cannot tell who can meet the spend."""
    stages = [parsed] + parsed["additionalTiers"]
    known = {(s.get("points"), s.get("minSpend")): s.get("windowMonths") for s in [last] + (last.get("additionalTiers") or [])}
    for stage in stages:
        months = known.get((stage["points"], stage["minSpend"]))
        if stage["minSpend"] and stage["windowMonths"] is None and months:
            stage["windowMonths"] = months
            parsed["notes"].append("the time limit is from an earlier read of the same offer")


_KEPT_NOTE = "today's offer text could not be read; kept the offer last read on "


def build_parsed_offers(cards, last_known_offers, confirmed_none=frozenset(), reviewed=frozenset(),
                        cash_paid_as_points=None, stale_issuers=None, stale_since=None, previous=None):
    """One record per tracked card: its parsed welcome offer, or a note that it has none.

    A card with no recorded offer is recorded as having none only if the site owner confirmed that (confirmed_none);
    otherwise its offer is unknown and it is marked for review, so a card we never managed to read is not mistaken
    for one without a bonus.

    Offers from an issuer in stale_issuers are marked stale, unless stale_since is given and the offer was read on or after it.

    previous (the last build's records, by card id): when today's text yields no bonus at all but the last build had
    one, that offer is kept and marked for review, so new wording the parser cannot read yet does not hide the card
    (Capital One Venture X Business, 2026-11-01: "150K ... $40K" wiped its bonus).
    """
    previous = previous or {}
    records = []
    cash_paid_as_points = cash_paid_as_points or {}
    stale_issuers = stale_issuers or {}
    for card in cards:
        if not card.expected:
            continue
        record = {"cardId": card.id, "name": card.names[0], "issuer": card.issuer, "cardKind": card.kind}
        entry = last_known_offers.get(card.id)
        if not entry:
            confirmed = card.id in confirmed_none
            records.append({**record, "hasWelcomeOffer": False if confirmed else None, "needsReview": not confirmed})
            continue
        text = entry.get("full_text") or entry["text"]
        p = parse_offer(text)
        parsed = {
            "kind": p.kind, "points": p.points, "cashBack": p.cash_back, "freeNightAwards": p.free_night_awards,
            "minSpend": p.min_spend, "windowMonths": p.window_months,
            "additionalTiers": [_tier(t) for t in p.additional_tiers],
            "ceiling": p.ceiling, "notes": list(p.notes), "displayedAsCash": None,
        }
        _keep_known_windows(parsed, (previous.get(card.id) or {}).get("parsed") or {})
        if card.id in cash_paid_as_points and p.cash_back and p.points is None:
            # advertised as cash back but actually awarded as points (e.g. Chase Freedom: $200 is 20,000 Ultimate Rewards)
            currency, per_dollar = cash_paid_as_points[card.id]
            parsed.update(points=p.cash_back * per_dollar, currency=currency, displayedAsCash=p.cash_back, cashBack=None)
            for t in parsed["additionalTiers"]:     # a further stage advertised in dollars is paid the same way
                if t["cashBack"] and t["points"] is None:
                    t.update(points=t["cashBack"] * per_dollar, cashBack=None)
            parsed["notes"].append(f"advertised as ${p.cash_back:,.0f} cash back but paid as {currency} points")
        questions = [n for n in p.notes if any(m in n for m in REVIEW_MARKERS)]
        if card.id in reviewed:
            # The owner checked this card's old/new pair, not every wording it will ever have: other questions still count.
            questions = [n for n in questions if "struck-through" not in n]
        needs_review = p.kind == "unparsed" or bool(questions)
        seen, kept = entry["seen"], False
        last = previous.get(card.id) or {}
        if p.kind == "unparsed" and (last.get("parsed") or {}).get("kind") == "standard":
            kept = True
            seen = last["seenOn"]
            parsed = {**last["parsed"], "notes": [n for n in last["parsed"]["notes"] if not n.startswith(_KEPT_NOTE)]}
            parsed["notes"].append(_KEPT_NOTE + seen)
            needs_review = True
        record.update({"hasWelcomeOffer": True, "sourceText": entry["text"], "seenOn": seen, "parsed": parsed})
        if entry.get("source"):
            # Set only when the hotel site's page supplied the offer (cardfinder.choose); absent means the issuer's own page.
            record.update(offerSource=entry["source"], offerSourceUrl=entry["sourceUrl"])
        if card.id in reviewed and not kept:   # the owner reviewed an earlier wording, not one we could not read
            record["reviewedByOwner"] = True
        record["needsReview"] = needs_review
        if card.issuer in stale_issuers and (stale_since is None or entry["seen"] < stale_since):
            record["stale"] = True
            record["staleReason"] = stale_issuers[card.issuer]
        records.append(record)
    return records
