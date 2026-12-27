#!/usr/bin/env python3
"""Update the offers of cards whose bank refuses our automated reads, from pages you saved in your own browser.

    python3 scripts/read_saved_pages.py ~/Downloads/boa                 # a folder, or the saved files themselves
    python3 scripts/read_saved_pages.py --card boa-travel-rewards --text "Earn 25,000 online bonus points after ..."
    python3 scripts/read_saved_pages.py --list                          # the cards that need this, with their pages

Makes no web request. Shows what each page says next to what the site shows, and changes nothing until you confirm. Then it
writes cardfinder/manual_offers.json, rebuilds data/, adds the changelog line and runs the tests. It never commits.

Exit code: 0 if everything given was read (or there was nothing to change), 1 if a page was not usable or you said no, 2 if the
rebuild or the tests failed.
"""
import argparse
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import refresh_offers as daily  # noqa: E402
from cardfinder.build import build_parsed_offers  # noqa: E402
from cardfinder.changelog import offer_change_entry, prepend_changelog_entry, remember_offer_values  # noqa: E402
from cardfinder.effective import effective_offers  # noqa: E402
from cardfinder.hotels import HOTEL_SITES  # noqa: E402
from cardfinder.parse import parse_offer  # noqa: E402
from cardfinder.registry import (CARDS, CASH_PAID_AS_POINTS, ISSUERS, LAST_KNOWN_FEES, LAST_KNOWN_HOTEL_OFFERS,  # noqa: E402
                                 LAST_KNOWN_OFFERS, MANUAL_OFFERS, NO_OFFER_CONFIRMED, REVIEWED_OK, apply_manual_offers)
from cardfinder.savedpages import Reading, find_files, judge, read_file, utc_day  # noqa: E402

MANUAL_PATH = os.path.join(HERE, "cardfinder", "manual_offers.json")
PARTNER_READ = {cid: s.name for s in HOTEL_SITES for cid in s.cards}


def needs_hand(card):
    """Whether no automated read covers this card."""
    issuer = ISSUERS[card.issuer]
    return bool(issuer.paused) and card.expected and card.id not in issuer.still_read and card.id not in PARTNER_READ


def words(text):
    """An offer in a few words: "60,000 points after $4,000 in 3 months"."""
    p = parse_offer(text)

    def stage(s):
        got = [f"{s.points:,.0f} points"] if s.points else []
        got += [f"${s.cash_back:,.0f}"] if s.cash_back else []
        got += [f"{s.free_night_awards} free night(s)"] if s.free_night_awards else []
        return (" + ".join(got) or "no amount") + (f" after ${s.min_spend:,.0f}" if s.min_spend else "") + (
            f" in {s.window_months} months" if s.window_months else "")
    return ", then ".join(stage(s) for s in [p, *p.additional_tiers])


def settle(readings):
    """Drop readings that cannot be used, saying why; the newest reading of a card wins. Returns {card id: reading}."""
    usable = {}
    for r in readings:
        if not r.problem and not needs_hand(r.card):
            r.problem = (f"{r.card.names[0]} is read every day from {PARTNER_READ[r.card.id]}'s own page" if r.card.id in PARTNER_READ
                         else f"{r.card.names[0]} is read automatically every day") + "; nothing to enter"
        known = LAST_KNOWN_OFFERS.get(r.card.id) if r.card else None
        if not r.problem and known and known["seen"] > r.checked_on:
            r.problem = f"saved on {r.checked_on}, before the site's current read of {known['seen']}"
        if r.problem:
            print(f"SKIPPED  {r.path}\n         {r.problem}")
        elif r.card.id not in usable or r.checked_on >= usable[r.card.id].checked_on:
            usable[r.card.id] = r
    return usable


def show(usable):
    for cid, r in sorted(usable.items()):
        known, fee = LAST_KNOWN_OFFERS.get(cid), LAST_KNOWN_FEES.get(cid)
        new, old = words(r.text), words(known["text"]) if known else "no offer"
        print(f"\n{'SAME   ' if new == old else 'CHANGED'}  {r.card.names[0]}")
        print(f"         site: {old}" + (f" (as of {known['seen']})" if known else ""))
        print(f"         page: {new} (saved {r.checked_on})")
        if r.fee is not None and r.fee != fee:
            print(f"         annual fee: {'unknown' if fee is None else f'${fee:,.0f}'} -> ${r.fee:,.0f}")
        print(f"         wording: {r.text[:240]}")
        for doubt in r.doubts:
            print(f"         CHECK: {doubt}")


def entry_for(r):
    entry = {"text": r.text, "checkedOn": r.checked_on}
    if r.fee is not None:
        entry["fee"] = int(r.fee) if r.fee == int(r.fee) else r.fee
    return entry


def _parsed(offers):
    records = build_parsed_offers(CARDS, effective_offers(offers, LAST_KNOWN_HOTEL_OFFERS), confirmed_none=NO_OFFER_CONFIRMED,
                                  reviewed=REVIEWED_OK, cash_paid_as_points=CASH_PAID_AS_POINTS)
    return {r["cardId"]: r for r in records}


def save(usable, today):
    """Write the entries and the changelog line. Returns the line, or None if no offer's value changed."""
    entries = {cid: entry_for(r) for cid, r in usable.items()}
    with open(MANUAL_PATH, "w") as f:
        json.dump(dict(sorted({**MANUAL_OFFERS, **entries}.items())), f, indent=2, ensure_ascii=False)
        f.write("\n")
    after = dict(LAST_KNOWN_OFFERS)
    apply_manual_offers(after, {}, entries)
    old, new = _parsed(LAST_KNOWN_OFFERS), _parsed(after)
    recent = remember_offer_values(daily._load_json(daily.RECENT_VALUES_PATH, {}), old, today)
    line = offer_change_entry(old, new, {c.id: c.names[0] for c in CARDS}, recent)
    with open(daily.RECENT_VALUES_PATH, "w") as f:
        json.dump(remember_offer_values(recent, new, today), f, indent=1)
        f.write("\n")
    if line:
        prepend_changelog_entry(daily.CHANGELOG_PATH, today, line)
    return line


def rebuild():
    """Rebuild the site's data in fresh processes (they must read the file just written) and run the tests."""
    for step in (["parse_offers.py"], ["build_cards.py"]):
        if subprocess.run([sys.executable, os.path.join(HERE, *step)], stdout=subprocess.DEVNULL).returncode:
            return f"{step[0]} failed"
    tests = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", os.path.join(HERE, "tests"), "-t", HERE],
                           cwd=daily.ROOT, capture_output=True, text=True)
    return "" if tests.returncode == 0 else "the tests failed:\n" + tests.stderr[-1500:]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pages", nargs="*", help="saved pages, or folders of them")
    ap.add_argument("--card", help="with --text: the card's id")
    ap.add_argument("--text", help="with --card: the offer as the bank words it, instead of a saved page")
    ap.add_argument("--list", action="store_true", help="list the cards that need this")
    ap.add_argument("--dry-run", action="store_true", help="show what would change and stop")
    ap.add_argument("--yes", action="store_true", help="do not ask before writing")
    args = ap.parse_args(argv)
    if args.list:
        cards = [c for c in CARDS if needs_hand(c)]
        print(f"{sum(c.id not in LAST_KNOWN_OFFERS for c in cards)} more paused cards have no welcome offer on record and are not listed.\n")
        for c in (c for c in cards if c.id in LAST_KNOWN_OFFERS):
            print(f"{c.id}  (last checked {LAST_KNOWN_OFFERS[c.id]['seen']})  {c.names[0]}\n    {c.urls[0] if c.urls else ''}")
        return 0
    if bool(args.card) != bool(args.text) or bool(args.pages) == bool(args.text):
        ap.error("give saved pages, or --card with --text")

    today = utc_day(time.time())
    if args.text:
        card = next((c for c in CARDS if c.id == args.card), None)
        if card is None:
            ap.error(f"no card with the id {args.card} (see --list)")
        readings = [judge(Reading("--text", card=card, text=args.text.strip(), checked_on=today))]
    else:
        files = find_files(args.pages)
        if not files:
            print("No saved pages there.")
            return 1
        readings = [read_file(path, CARDS) for path in files]
    usable = settle(readings)
    skipped = any(r.problem for r in readings)
    show(usable)
    if not usable:
        return 1
    if args.dry_run:
        print("\nDry run: nothing written.")
        return int(skipped)
    if not args.yes and input(f"\nSave {'this offer' if len(usable) == 1 else f'these {len(usable)} offers'}? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Nothing written.")
        return 1
    line = save(usable, today)
    print("\nRebuilding the site's data and running the tests...", flush=True)
    failed = rebuild()
    if failed:
        print(f"Saved, but {failed}\nDo not commit this. See what changed with: git diff")
        return 2
    print((f"Changelog: {line}\n" if line else "No offer's value changed; the dates are now current.\n")
          + "Done, and the tests pass. Nothing is committed: review with git diff.")
    return int(skipped)


if __name__ == "__main__":
    sys.exit(main())
