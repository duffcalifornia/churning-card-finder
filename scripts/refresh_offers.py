#!/usr/bin/env python3
"""Read live offers and fees, fold successful reads into the last-known cache, and rebuild the site's data.

Runs the same checker as card_offers.py, then (unless --dry-run) writes its successful reads into
cardfinder/last_known_offers.json, last_known_fees.json and last_known_fee_waived.json, and rebuilds
data/parsed-offers.json and data/cards.json from them, so a fresh run actually changes what the site shows.
Never touches a paused issuer (Amex) unless told --include-paused, same as card_offers.py.

A card this run could not read keeps its last known value: nothing is ever guessed. Cards flagged
needsReview in data/parsed-offers.json (an ambiguous parse, a struck-through pair, and so on) are still
built into data/cards.json as today's best reading, same as a manual run always has; that flag is there
for a person reviewing the diff to notice, not a gate that blocks the update.

Usage:
    python3 scripts/refresh_offers.py                        # full run, all non-paused issuers
    python3 scripts/refresh_offers.py --dry-run --delay 3     # check and report only, write nothing

Exit code: 0 when the run did its job, even if one bank refused us or was down today: its cards keep their last known
offers and dates, and the run prints a warning. 2 when something needs a person (see cardfinder/health.py): a card unread
for three days in a row (repeated weekly, not daily, while it lasts), several cards from one issuer vanishing at once,
half the issuers unreadable in one run, or our own code crashing on an issuer. Whatever was read is saved either way.
How long each card has been unread is kept in cardfinder/unread_cards.json. A card that is plainly
just gone (every page tried was a 404 or the wrong page) does not fail the run; it is listed in the file given
by --missing-file, and scripts/report_missing_cards.py turns that into a GitHub issue asking the owner whether
the card is discontinued (see cardfinder/missing.py). Such a card keeps its last known data meanwhile.

New cards: with --new-cards-file, a full run also looks for cards an issuer sells that are not tracked yet (links on
its listing pages and sitemap that look like the cards already tracked, and turn out to be a card's own page; see
cardfinder/newcards.py) and writes them to that file. scripts/report_new_cards.py opens an issue for each; replying
/track or /ignore is handled by .github/workflows/card-status.yml. Nothing is added to the site without that reply.
Run the tests with: python3 -m unittest discover -s scripts/tests -t scripts
"""
import argparse
import datetime
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from cardfinder import health, summaries  # noqa: E402
from cardfinder.build import build_parsed_offers  # noqa: E402
from cardfinder.changelog import fee_change_entry, offer_change_entry, prepend_changelog_entry, remember_offer_values  # noqa: E402
from cardfinder.cli import format_report, run, run_by_issuer, select_cards, split_paused  # noqa: E402
from cardfinder.effective import effective_offers  # noqa: E402
from cardfinder.fetchers import BROWSER_USER_AGENT, CachingFetcher, HttpFetcher, RenderedFetcher  # noqa: E402
from cardfinder.hotels import HOTEL_SITES, format_site_result, merge_hotel_offers, read_sites  # noqa: E402
from cardfinder.check import CardResult  # noqa: E402
from cardfinder.discovery import Attempt  # noqa: E402
from cardfinder.missing import missing_document, split_not_found, surged_ids  # noqa: E402
from cardfinder.newcards import REJECT_DAYS, find_new_cards  # noqa: E402
from cardfinder.refresh import merge_last_known  # noqa: E402
from cardfinder.registry import (CARDS, CASH_PAID_AS_POINTS, ISSUERS, LAST_KNOWN_FEE_WAIVED, LAST_KNOWN_FEES,  # noqa: E402
                                 IGNORED_CANDIDATES, LAST_KNOWN_HOTEL_OFFERS, LAST_KNOWN_OFFERS, NO_OFFER_CONFIRMED, REVIEWED_OK)

OFFERS_PATH = os.path.join(HERE, "cardfinder", "last_known_offers.json")
HOTEL_OFFERS_PATH = os.path.join(HERE, "cardfinder", "last_known_hotel_offers.json")
FEES_PATH = os.path.join(HERE, "cardfinder", "last_known_fees.json")
WAIVED_PATH = os.path.join(HERE, "cardfinder", "last_known_fee_waived.json")
CHANGELOG_PATH = os.path.join(ROOT, "CHANGELOG.md")
REJECTS_PATH = os.path.join(HERE, "cardfinder", "candidate_rejects.json")
UNREAD_PATH = os.path.join(HERE, "cardfinder", "unread_cards.json")
SUMMARY_ALERTS_PATH = os.path.join(HERE, "cardfinder", "summary_alerts.json")
RECENT_VALUES_PATH = os.path.join(HERE, "cardfinder", "recent_offer_values.json")


def _write_cache_files(offers, fees, waived):
    # Deliberately NOT sort_keys: these files already happen to be alphabetical because every entry so far
    # was added that way, but sort_keys=True would re-sort and reorder every unchanged entry's own fields
    # (seen/text/full_text) on every write, turning a one-card update into a diff touching the whole file.
    # merge_last_known preserves each dict's existing order and only touches entries that actually changed.
    with open(OFFERS_PATH, "w") as f:
        json.dump(offers, f, indent=1)
        f.write("\n")
    with open(FEES_PATH, "w") as f:
        json.dump(fees, f, indent=2)
        f.write("\n")
    with open(WAIVED_PATH, "w") as f:
        json.dump(sorted(waived), f, indent=1)
        f.write("\n")


def _read_hotel_sites(wanted_ids, delay):
    """Read the partner programs' own card pages (IHG, Hilton, Marriott, Alaska, Norwegian) for the wanted cards. The hotels
    need a real browser: they refuse plain requests. Alaska's and Norwegian's pages are read with an ordinary plain request. Never raises and never fails the run: a hotel page we cannot read just leaves each card
    with the issuer's offer, so the problem is reported as a warning (an Actions annotation) instead."""
    results = read_sites([s for s in HOTEL_SITES if s.plain], HttpFetcher(delay=delay), wanted_ids)
    if not RenderedFetcher.available():
        print("::warning::Hotel card pages not read: Playwright is not installed.", flush=True)
    else:
        browser = RenderedFetcher(user_agent=BROWSER_USER_AGENT, channel="chromium")
        try:
            results += read_sites([s for s in HOTEL_SITES if not s.plain], CachingFetcher(browser), wanted_ids, sleep=time.sleep, delay=delay)
        except Exception as e:  # a browser that will not start must not take down the issuer refresh
            print(f"::warning::Hotel card pages not read: {type(e).__name__}: {e}", flush=True)
        finally:
            browser.close()
    for r in results:
        print(format_site_result(r), flush=True)
        if r.status != "ok":
            print(f"::warning::{r.site} card page not read ({r.status}): {r.detail}. Its cards keep the issuer's offer.", flush=True)
        for read in r.reads:
            if read.status == "not_found" and r.status == "ok":
                print(f"::warning::{r.site} card page: no offer found for {read.card_id}.", flush=True)
    return results


def _partner_only_results(hotel_results, partner_only):
    """Results, for the unread-card count only, for cards whose partner page is their one source (their issuer is paused)."""
    out = []
    for site in hotel_results:
        read = {r.card_id for r in site.reads if r.status == "found"}
        for cid in next(s for s in HOTEL_SITES if s.name == site.site).cards:
            if cid in partner_only:
                out.append(CardResult(cid, partner_only[cid], "found") if cid in read else
                           CardResult(cid, partner_only[cid], "not_found", attempts=[Attempt("partner", site.url, f"error: {site.site} page: {site.status}")]))
    return out


def _summary_cards(cards):
    """Of these paused cards, the ones whose page summary is worth comparing: they have an offer, and no partner page."""
    partner_read = {cid for s in HOTEL_SITES for cid in s.cards}
    return [c for c in cards if ISSUERS[c.issuer].check_summaries and c.expected and c.urls
            and c.id in LAST_KNOWN_OFFERS and c.id not in partner_read]


def _check_summaries(cards, delay, today):
    """(state, Markdown lines for disagreements not raised before). Prints what it saw. Never fails the run."""
    state = _load_json(SUMMARY_ALERTS_PATH, {})
    try:
        read, problems = summaries.read_summaries(cards, HttpFetcher(delay=delay, retries=0))
        after, new = summaries.compare(read, LAST_KNOWN_OFFERS, state, today)
        name_of, url_of = {c.id: c.names[0] for c in cards}, {c.id: c.urls[0] for c in cards}
        named = sum(1 for d in read.values() if summaries.bonus_in(d))
        print(f"Page summaries: {len(read)} of {len(cards)} paused cards read, {named} name a bonus.", flush=True)
        if problems:
            print(f"::warning::Page summaries not read for some paused cards: {'; '.join(problems)}", flush=True)
        for line in summaries.describe(after, [cid for cid in after if cid in url_of], LAST_KNOWN_OFFERS, name_of, url_of):
            print(f"::warning::Check this offer by hand: {line[2:].replace('**', '')}", flush=True)
        return after, summaries.describe(after, new, LAST_KNOWN_OFFERS, name_of, url_of)
    except Exception as e:
        print(f"::warning::Page summaries not checked: {type(e).__name__}: {e}", flush=True)
        return state, []


def _load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _look_for_new_cards(cards, results, http, rendered):
    """Scan the issuers this run actually read for untracked cards. An issuer that served error pages or was cut off
    by the circuit breaker is skipped (nothing trustworthy to compare against). Never raises: a failure here must not
    take down the daily refresh."""
    try:
        with open(REJECTS_PATH) as f:
            rejects = json.load(f)
    except (OSError, ValueError):
        rejects = {}
    # "skipped" alone means nothing here (every discontinued or not-tracked card is skipped); only the circuit
    # breaker's skip, or an error page, says the issuer was misbehaving today.
    troubled = {c.issuer for c in cards for r in results
                if r.card_id == c.id and health.unread_reason(r) not in (None, "not found")}
    troubled |= {c.issuer for c in cards if ISSUERS[c.issuer].paused}   # a partly paused issuer's listings stay untouched
    issuers = {name: ISSUERS[name] for name in sorted({c.issuer for c in cards} - troubled)}
    if not issuers:
        return [], {}
    try:
        return find_new_cards(issuers, CARDS, http, rendered, set(IGNORED_CANDIDATES), rejects,
                              datetime.date.today().isoformat(), log=lambda m: print(m, flush=True))
    except Exception as e:
        print(f"New-card scan failed: {e}", flush=True)
        return [], {}


def _write_new_card_files(path, proposals, new_rejects, today):
    with open(path, "w") as f:
        json.dump({"date": today, "candidates": proposals}, f, indent=1)
        f.write("\n")
    try:
        with open(REJECTS_PATH) as f:
            rejects = json.load(f)
    except (OSError, ValueError):
        rejects = {}
    rejects.update(new_rejects)
    cutoff = (datetime.date.fromisoformat(today) - datetime.timedelta(days=REJECT_DAYS * 2)).isoformat()
    rejects = {u: d for u, d in sorted(rejects.items()) if d >= cutoff}    # forget old entries so the file stays small
    with open(REJECTS_PATH, "w") as f:
        json.dump(rejects, f, indent=1)
        f.write("\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--issuer", default="all", choices=["all"] + sorted(ISSUERS))
    ap.add_argument("--card", help="only cards whose id or name contains this text")
    ap.add_argument("--delay", type=float, default=2.0, help="seconds between requests (default 2, politer than the manual default since this runs unattended)")
    ap.add_argument("--workers", type=int, default=4, help="issuers checked at once (default 4); each issuer's own requests stay one at a time")
    ap.add_argument("--no-render", action="store_true", help="never use the headless browser")
    ap.add_argument("--include-paused", action="store_true", help="also request issuers marked paused (only when told the block has cleared)")
    ap.add_argument("--dry-run", action="store_true", help="check and report only; write nothing, rebuild nothing")
    ap.add_argument("--missing-file", help="write the cards that could not be found to this JSON file, for report_missing_cards.py")
    ap.add_argument("--attention-file", help="when the run needs a person, write why to this Markdown file (the workflow posts it)")
    ap.add_argument("--summary-file", help="when a paused card's page summary newly disagrees with our offer, write it to this Markdown file (the workflow posts it)")
    ap.add_argument("--new-cards-file", help="also look for untracked cards, and write any found to this JSON file, for report_new_cards.py")
    args = ap.parse_args(argv)

    cards = select_cards(CARDS, args.issuer, args.card)
    if not cards:
        sys.exit("No cards match.")
    wanted_ids = {c.id for c in cards if c.expected}   # before paused issuers are dropped: a hotel page is not the issuer's site
    partner_only = {}
    summary_cards = []
    if not args.include_paused:
        everyone = cards
        cards, paused = split_paused(cards, ISSUERS)
        for issuer, reason in paused.items():
            print(f"Skipping {issuer}: {reason}", file=sys.stderr)
        partner_only = {c.id: c.names[0] for c in everyone if c not in cards}
        summary_cards = _summary_cards([c for c in everyone if c not in cards])
        if not cards:
            sys.exit("Nothing to check: every selected issuer is paused (see above).")

    use_render = not args.no_render and RenderedFetcher.available() and any(ISSUERS[c.issuer].render for c in cards)
    scan_new = args.new_cards_file and not args.card and not args.dry_run
    print_lock = threading.Lock()
    found_new = {}   # issuer -> (proposals, new_rejects)

    def check_issuer(issuer, issuer_cards):
        # Fetchers of this thread's own: Playwright's sync browser only works from the thread that started it, and a
        # separate HttpFetcher keeps the delay between requests per issuer, exactly as in a sequential run.
        http = CachingFetcher(HttpFetcher(delay=args.delay))
        browser = RenderedFetcher() if use_render else None
        rendered = CachingFetcher(browser) if browser else None
        try:
            issuer_results = run(issuer_cards, ISSUERS, http, rendered, all_cards=CARDS, on_result=report)
            if scan_new:
                found_new[issuer] = _look_for_new_cards(issuer_cards, issuer_results, http, rendered)
            return issuer_results
        finally:
            if browser:
                browser.close()

    def report(r):
        with print_lock:
            print(format_report([r]).split("\n\nSummary")[0], flush=True)

    # The hotel pages are separate sites entirely, so they are read alongside the issuers rather than after them.
    today = datetime.date.today().isoformat()
    with ThreadPoolExecutor(max_workers=2) as hotel_pool:
        summary_check = hotel_pool.submit(_check_summaries, summary_cards, args.delay, today) if summary_cards else None
        hotels = hotel_pool.submit(lambda: [] if args.no_render else _read_hotel_sites(wanted_ids, args.delay))
        results = run_by_issuer(cards, check_issuer, workers=args.workers)
        hotel_results = hotels.result()
        summary_state, summary_lines = summary_check.result() if summary_check else (None, [])
    proposals = [p for issuer in sorted(found_new) for p in found_new[issuer][0]]
    new_rejects = {u: d for issuer in sorted(found_new) for u, d in found_new[issuer][1].items()}

    print("\n" + format_report(results).split("\n\n")[-1])

    issuer_of = {c.id: c.issuer for c in CARDS}
    reviewable, unreadable = split_not_found(results, issuer_of)
    if reviewable:
        print(f"Not found, left for the owner to review: {', '.join(r.name for r in reviewable)}. Their last known data is kept.")

    name_of = {c.id: c.names[0] for c in CARDS}
    checked = results + _partner_only_results(hotel_results, partner_only)
    unread = health.prune(health.update(_load_json(UNREAD_PATH, {}), checked, {r.card_id for r in reviewable}, today), issuer_of)
    for line in health.describe(unread, issuer_of, name_of):
        print(f"::warning::Not read, last known offers kept: {line[2:].replace('**', '')}")
    due = health.due_alerts(unread, issuer_of, today)
    attention = [f"- {reason}" for reason in health.our_own_trouble(results, surged_ids(unreadable), issuer_of)]
    attention += health.describe(unread, issuer_of, name_of, due)
    unread["alerted"].update({issuer: today for issuer in due})
    status = 2 if attention else 0
    if attention:
        print("Needs attention, failing the run:\n" + "\n".join(attention))
        if args.attention_file:
            with open(args.attention_file, "w") as f:
                f.write("\n".join(attention) + "\n")

    if args.dry_run:
        print("Dry run: nothing written.")
        return status

    with open(UNREAD_PATH, "w") as f:
        json.dump(unread, f, indent=1)
        f.write("\n")
    if summary_state is not None:
        with open(SUMMARY_ALERTS_PATH, "w") as f:
            json.dump(summary_state, f, indent=1)
            f.write("\n")
    if args.summary_file and summary_lines:
        with open(args.summary_file, "w") as f:
            f.write("\n".join(summary_lines) + "\n")
    if args.missing_file:
        found_ids = [r.card_id for r in results if r.status in ("found", "found_via_fallback")]
        url_of = {c.id: (c.urls[0] if c.urls else None) for c in CARDS}
        with open(args.missing_file, "w") as f:
            json.dump(missing_document(reviewable, found_ids, issuer_of, url_of, today), f, indent=1)
            f.write("\n")

    if args.new_cards_file:
        _write_new_card_files(args.new_cards_file, proposals, new_rejects, today)
        if proposals:
            print(f"New cards found, left for the owner to approve: {', '.join(p['name'] for p in proposals)}.")

    new_offers, new_fees, new_waived = merge_last_known(results, LAST_KNOWN_OFFERS, LAST_KNOWN_FEES, LAST_KNOWN_FEE_WAIVED, today)
    new_hotel_offers = merge_hotel_offers(hotel_results, LAST_KNOWN_HOTEL_OFFERS, today)

    # Diffed as *parsed* offers, not raw scraped text: an issuer's own page can reformat between reads (an en
    # dash swapped for a hyphen, unrelated marketing copy trimmed) with the actual points, minimum spend and fee
    # never moving, and comparing raw text would wrongly log that as a bonus change. Site owner (2026-09-24), after
    # Wells Fargo Autograph Journey Visa Card logged two "bonus updated" entries two days running for exactly that
    # reason. Only cardfinder.build's parsing matters here, not cardfinder.registry's staleness bookkeeping (that
    # only annotates a record, it never changes the value fields this compares), so stale_issuers/stale_since are
    # left at their defaults.
    def parsed_by_id(issuer_offers, hotel_offers):
        records = build_parsed_offers(
            CARDS, effective_offers(issuer_offers, hotel_offers, datetime.date.today()),
            confirmed_none=NO_OFFER_CONFIRMED, reviewed=REVIEWED_OK, cash_paid_as_points=CASH_PAID_AS_POINTS,
        )
        return {r["cardId"]: r for r in records}

    old_parsed = parsed_by_id(LAST_KNOWN_OFFERS, LAST_KNOWN_HOTEL_OFFERS)
    new_parsed = parsed_by_id(new_offers, new_hotel_offers)

    _write_cache_files(new_offers, new_fees, new_waived)
    with open(HOTEL_OFFERS_PATH, "w") as f:
        json.dump(new_hotel_offers, f, indent=1)
        f.write("\n")

    # Site owner's rule (2026-09-22): every offer or fee change gets logged this one consistent way each, since
    # these will be the most common changelog entries by far once the site is past its initial development
    # phase. The two are independent facts and both can fire for the same card in the same run.
    # The old values were what the site showed until this run, so they count as seen too (owner, 2026-10-21: a card
    # flipping back to an offer version it showed lately is not logged again).
    try:
        with open(RECENT_VALUES_PATH) as f:
            recent = json.load(f)
    except (OSError, ValueError):
        recent = {}
    recent = remember_offer_values(recent, old_parsed, today)
    card_names = {c.id: c.names[0] for c in CARDS}
    offer_entry = offer_change_entry(old_parsed, new_parsed, card_names, recent)
    with open(RECENT_VALUES_PATH, "w") as f:
        json.dump(remember_offer_values(recent, new_parsed, today), f, indent=1)
        f.write("\n")
    for entry in (
        offer_entry,
        fee_change_entry(LAST_KNOWN_FEES, new_fees, LAST_KNOWN_FEE_WAIVED, new_waived, card_names),
    ):
        if entry:
            prepend_changelog_entry(CHANGELOG_PATH, today, entry)
            print(f"Changelog: {entry}")
    print(f"Wrote {OFFERS_PATH}, {FEES_PATH}, {WAIVED_PATH}")

    # Rebuild the data the site actually reads, as real separate processes (not `import parse_offers` in this
    # same process): cardfinder.registry loads the cache files above into module-level constants at import
    # time, and this process already imported it once before writing them, so an in-process `import` here
    # would silently rebuild from the stale, pre-write data still cached in sys.modules. A fresh interpreter
    # per script reads the files as they are on disk right now, which is what a human running them by hand,
    # one at a time, has always gotten.
    subprocess.run([sys.executable, os.path.join(HERE, "parse_offers.py")], check=True)
    subprocess.run([sys.executable, os.path.join(HERE, "build_cards.py")], check=True)

    return status


if __name__ == "__main__":
    sys.exit(main())
