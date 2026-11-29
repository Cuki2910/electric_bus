"""Threads post discovery for the Vietnam electric-bus topic --
keyword search only, pre-gated. Discover-then-review shape: a candidate CSV with a `keep` column, human-reviewed
before crawl_threads.py ever runs.

Threads hides search results behind a login wall for logged-out browsers,
so this always runs against the persistent authenticated profile from
threads_session.py -- run that script's interactive_login() once first.

NOTE: Threads' search page is a client-rendered React app; the exact
in-page selectors used to read post cards below (POST_CARD_SELECTOR etc.)
are best-effort placeholders, not confirmed against live Threads markup.
Verify/adjust extract_candidates_from_page() against the real search page
before running this for real.
"""

import argparse
import csv
import os
import re
import sys
import time
import unicodedata
import urllib.parse
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

from crawlers.common.records import iso_utc_from_epoch, now_hcm  # noqa: E402
from crawlers.electric_bus.queries import KEYWORDS  # noqa: E402
from crawlers.topics import is_on_topic_threads  # noqa: E402
from crawlers.threads.threads_session import (  # noqa: E402
    ROOT,
    BlockedError,
    SessionExpiredError,
    check_block_markers,
    check_block_or_wait,
    launch_context,
)

DISCOVERY_ROUNDS = 6
WINDOW_ROUNDS = 20  # default scroll rounds per query when --window-months is used
DELAY_BETWEEN_SOURCES = 20
STALE_ROUNDS = 3  # stop scrolling a query after this many rounds with no new posts
THREADS_LAUNCH = "2023-07-05"
# Search URL host: the date filter was verified on threads.com; a threads.net redirect
# is not relied on to keep the after_date/before_date parameters.
SEARCH_ROOT = "https://www.threads.com"

OUTPUT_DIR = "data/outputs/threads"
SOURCES_VERSION = "threads_electric_bus_sources_v1_2026-10"

_HASHTAG_PATTERN = re.compile(r"#(\w+)", re.UNICODE)


def extract_hashtags(text):
    return [f"#{tag}" for tag in _HASHTAG_PATTERN.findall(text or "")]


def _slugify(text):
    """A readable,
    deterministic CSV label derived from the query text."""
    text = text.replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-zA-Z0-9]+", "_", text).strip("_").lower()
    return text


def _build_sources(keywords):
    seen_labels = {}
    sources = []
    for query in keywords:
        base_label = f"kw_{_slugify(query)}"
        seen_labels[base_label] = seen_labels.get(base_label, 0) + 1
        label = base_label if seen_labels[base_label] == 1 else f"{base_label}_{seen_labels[base_label]}"
        sources.append({"kind": "keyword_search", "label": label, "source_class": "keyword_search", "query": query})
    return sources


SOURCES = _build_sources(KEYWORDS)
BATCH_PREFIX = "threads_electric_bus_discovery"

CSV_FIELDS = [
    "post_id", "url", "discovery_query", "source_label", "search_window", "post_text",
    "hashtags", "posted_at", "reply_count", "gate_verdict", "gate_rule", "keep",
]


# --------------------------------------------------------------------------
# Date windows -- Threads' own search filter (?after_date=YYYY-MM-DD&before_date=YYYY-MM-DD)
# --------------------------------------------------------------------------


def _add_months(day, months):
    month_index = day.month - 1 + months
    return date(day.year + month_index // 12, month_index % 12 + 1, 1)


def month_windows(start, end, months):
    """Split [start, end] into windows aligned to calendar months.

    The first window runs from ``start`` to the end of the month ``months`` months
    later minus one (e.g. 2023-07-05 .. 2023-08-31 for months=2); every later window
    starts on the 1st (2023-09-01 .. 2023-10-31, ...). The last window ends at ``end``.
    Returns a list of (first_day, last_day) date pairs, both inclusive.
    """
    windows = []
    first = start
    while first <= end:
        next_first = _add_months(first.replace(day=1), months)
        last = min(next_first - timedelta(days=1), end)
        windows.append((first, last))
        first = next_first
    return windows


def window_url_params(window):
    """Threads URL params for an inclusive (first_day, last_day) window.

    Whether Threads treats after_date/before_date as inclusive is not documented, so
    both bounds are widened by one day; the overlap this can create between
    neighbouring windows is removed by post_id de-duplication.
    """
    first, last = window
    return {
        "after_date": (first - timedelta(days=1)).isoformat(),
        "before_date": (last + timedelta(days=1)).isoformat(),
    }


def window_label(window):
    return f"{window[0].isoformat()}..{window[1].isoformat()}" if window else ""


def search_url(query, window=None):
    params = {"q": query, "serp_type": "default"}
    if window:
        params.update(window_url_params(window))
    return f"{SEARCH_ROOT}/search?{urllib.parse.urlencode(params)}"


# --------------------------------------------------------------------------
# Pure functions -- offline-testable
# --------------------------------------------------------------------------


def _safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def candidate_from_card(card):
    """One extracted search-result card dict -> a normalized candidate, or
    None if required fields are missing. ``card`` is whatever
    extract_candidates_from_page() hands back per result -- kept as a
    separate pure function so it's unit-testable without a browser."""
    post_id = card.get("post_id") or ""
    url = card.get("url") or ""
    if not post_id or not url:
        return None
    post_text = card.get("post_text", "") or ""
    hashtags = card.get("hashtags") or extract_hashtags(post_text)
    return {
        "post_id": post_id,
        "url": url,
        "post_text": post_text,
        "hashtags": hashtags,
        "posted_at_epoch": _safe_int(card.get("posted_at_epoch")),
        "reply_count": _safe_int(card.get("reply_count")),
    }


def dedup_candidates(existing, new_candidates):
    merged = dict(existing)
    added = 0
    for candidate in new_candidates:
        if candidate["post_id"] not in merged:
            merged[candidate["post_id"]] = candidate
            added += 1
    return merged, added


def in_date_window(posted_at_epoch, since_epoch, until_epoch):
    if since_epoch is not None and posted_at_epoch < since_epoch:
        return False
    if until_epoch is not None and posted_at_epoch > until_epoch:
        return False
    return True


def keep_prefill(verdict):
    """accept -> "1", reject -> "0", uncertain -> "" (left blank for the human reviewer)."""
    return {"accept": "1", "uncertain": ""}.get(verdict, "0")


# --------------------------------------------------------------------------
# Browser plumbing -- DOM extraction (placeholder selectors, see module docstring)
# --------------------------------------------------------------------------

_EXTRACT_SEARCH_CARDS_JS = """
() => {
    // Placeholder: Threads search-result cards, not confirmed against live
    // markup. Adjust the selector/attribute reads once verified.
    const cards = [...document.querySelectorAll('div[data-pressable-container] a[href*="/post/"]')];
    const seen = new Set();
    const results = [];
    for (const link of cards) {
        const href = link.getAttribute('href') || '';
        const match = href.match(/\\/post\\/([A-Za-z0-9_-]+)/);
        if (!match || seen.has(match[1])) continue;
        seen.add(match[1]);
        const container = link.closest('div[data-pressable-container]') || link;
        const text = container.innerText || '';
        const timeEl = container.querySelector('time');
        results.push({
            post_id: match[1],
            url: href.startsWith('http') ? href : (location.origin + href),
            post_text: text.slice(0, 2000),
            posted_at_iso: timeEl ? timeEl.getAttribute('datetime') : null,
        });
    }
    return results;
}
"""


def _iso_to_epoch(iso_string):
    if not iso_string:
        return 0
    try:
        dt = datetime.fromisoformat(iso_string.replace("Z", "+00:00"))
        return int(dt.timestamp())
    except ValueError:
        return 0


def extract_candidates_from_page(page):
    """Read currently-rendered search-result cards off the page. Returns
    raw card dicts for candidate_from_card() to normalize."""
    raw_cards = page.evaluate(_EXTRACT_SEARCH_CARDS_JS)
    cards = []
    for raw in raw_cards:
        raw["posted_at_epoch"] = _iso_to_epoch(raw.get("posted_at_iso"))
        cards.append(raw)
    return cards


def discover_source(page, source, since_epoch, until_epoch, max_candidates, rounds=DISCOVERY_ROUNDS,
                    window=None, stale_rounds=STALE_ROUNDS, interactive=False):
    """Search one query (optionally inside a date window), scroll, return candidates.

    Scrolling stops at ``rounds``, at ``max_candidates``, or after ``stale_rounds``
    rounds in a row that add no new post (0 disables the stale stop).
    ``interactive`` (headful runs): a CAPTCHA pauses for a human to solve it, then the
    search page is reloaded and scrolling continues with the posts collected so far.
    """
    url = search_url(source["query"], window)

    def _load():
        page.goto(url, wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(4000)

    _load()
    if check_block_or_wait(page, interactive):
        _load()

    candidates = {}
    seen_ids, stale = set(), 0
    for _round_index in range(rounds):
        page.mouse.wheel(0, 1200)
        page.wait_for_timeout(2000)
        if check_block_or_wait(page, interactive):
            _load()
            continue
        raw_cards = extract_candidates_from_page(page)
        normalized = [c for card in raw_cards if (c := candidate_from_card(card)) is not None]
        new_ids = {c["post_id"] for c in normalized} - seen_ids
        seen_ids |= new_ids
        in_window = [c for c in normalized if in_date_window(c["posted_at_epoch"], since_epoch, until_epoch)]
        candidates, _added = dedup_candidates(candidates, in_window)
        if len(candidates) >= max_candidates:
            break
        stale = 0 if new_ids else stale + 1
        if stale_rounds and stale >= stale_rounds:
            break

    return list(candidates.values())[:max_candidates]


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _positive_int(value):
    ivalue = int(value)
    if ivalue < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return ivalue


def _parse_day(value):
    return date.fromisoformat(value)


def _parse_date_bound(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _selected_sources(sources, labels, classes):
    if labels:
        labels = set(labels)
        sources = [s for s in sources if s["label"] in labels]
    if classes:
        classes = set(classes)
        sources = [s for s in sources if s["source_class"] in classes]
    return sources


def build_arg_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-label", action="append", default=[])
    parser.add_argument("--source-class", action="append", default=[])
    parser.add_argument("--since", type=_parse_date_bound, default=None,
                         help="ISO date/datetime; naive values assumed UTC, e.g. "
                              "--since 2026-08-01 (no --until = through now).")
    parser.add_argument("--until", type=_parse_date_bound, default=None)
    parser.add_argument("--max-per-keyword", type=_positive_int, default=30)
    parser.add_argument("--rounds", type=_positive_int, default=None,
                        help=f"Max scroll rounds per query (default {DISCOVERY_ROUNDS}, or "
                             f"{WINDOW_ROUNDS} per window with --window-months). Raise it together "
                             "with --max-per-keyword to look deeper into each query's results.")
    parser.add_argument("--stale-rounds", type=_positive_int, default=STALE_ROUNDS,
                        help="Stop scrolling a query after this many rounds with no new post "
                             "(default %(default)s; 0 = never).")
    parser.add_argument("--window-months", type=_positive_int, default=0,
                        help="Search every keyword once per date window of this many months, "
                             "using Threads' own After/Before date filter. 0 (default) = one "
                             "search per keyword with no date filter.")
    parser.add_argument("--window-start", type=_parse_day, default=_parse_day(THREADS_LAUNCH),
                        help="First day of the first window (default %(default)s, Threads launch).")
    parser.add_argument("--window-end", type=_parse_day, default=None,
                        help="Last day of the last window (default: today).")
    parser.add_argument("--resume", metavar="CSV",
                        help="Continue an interrupted run: append to this discovery CSV and skip "
                             "the window/keyword searches its .progress file lists as done.")
    parser.add_argument("--max-candidates", type=_positive_int, default=2000)
    parser.add_argument("--headful", dest="headless", action="store_false", default=None)
    parser.add_argument("--headless", dest="headless", action="store_true")
    parser.add_argument("--output-dir", default=OUTPUT_DIR)
    parser.add_argument("--batch-id")
    parser.add_argument("--user-data-dir")
    return parser


def main(argv=None):
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    gate = is_on_topic_threads
    sources = _selected_sources(SOURCES, args.source_label, args.source_class)
    if not sources:
        print("[STOP] no sources match the given --source-label/--source-class filters.")
        return

    if args.rounds is None:
        args.rounds = WINDOW_ROUNDS if args.window_months else DISCOVERY_ROUNDS
    if args.window_months:
        window_end = args.window_end or now_hcm().date()
        windows = month_windows(args.window_start, window_end, args.window_months)
    else:
        windows = [None]
    tasks = [(window, source) for window in windows for source in sources]

    headless = bool(args.headless)
    stats = {"discovered": 0, "accept": 0, "reject": 0, "uncertain": 0}
    seen_posts = set()
    done = set()
    if args.resume:
        out_path = args.resume
        with open(out_path, encoding="utf-8-sig", newline="") as existing:
            for row in csv.DictReader(existing):
                seen_posts.add(row["post_id"])
        stats["discovered"] = len(seen_posts)
        progress_path = out_path[:-4] + ".progress" if out_path.endswith(".csv") else out_path + ".progress"
        if os.path.exists(progress_path):
            with open(progress_path, encoding="utf-8") as progress:
                done = {line.strip() for line in progress if line.strip()}
        print(f"[RESUME] {out_path}: {len(seen_posts)} posts already written, {len(done)} searches done.")
    else:
        os.makedirs(args.output_dir, exist_ok=True)
        batch = args.batch_id or f"{BATCH_PREFIX}_{now_hcm().strftime('%Y%m%d_%H%M')}"
        out_path = os.path.join(args.output_dir, f"{batch}.csv")
        progress_path = os.path.join(args.output_dir, f"{batch}.progress")
    stop_reason = "completed"

    if windows != [None]:
        print(f"{len(windows)} date windows x {len(sources)} keywords = {len(tasks)} searches "
              f"({len(done)} already done).")

    with launch_context(headless=headless, user_data_dir=args.user_data_dir) as (page, _context), \
         open(out_path, "a" if args.resume else "w", newline="", encoding="utf-8") as f, \
         open(progress_path, "a", encoding="utf-8") as progress:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if not args.resume:
            writer.writeheader()

        searched = 0
        for window, source in tasks:
            task_key = f"{window_label(window)}|{source['label']}"
            if task_key in done:
                continue
            if stats["discovered"] >= args.max_candidates:
                print(f"[STOP] --max-candidates {args.max_candidates} reached.")
                break
            if searched > 0:
                print(f"\nWait {DELAY_BETWEEN_SOURCES}s before next source...")
                time.sleep(DELAY_BETWEEN_SOURCES)
            searched += 1

            window_note = f", window {window_label(window)}" if window else ""
            print(f"\n=== Source: {source['label']} (keyword_search: {source['query']!r}{window_note}) ===")
            remaining = args.max_candidates - stats["discovered"]
            effective_max = min(args.max_per_keyword, remaining)
            try:
                candidates = discover_source(page, source, args.since, args.until, effective_max,
                                             rounds=args.rounds, window=window,
                                             stale_rounds=args.stale_rounds,
                                             interactive=not headless)
            except (BlockedError, SessionExpiredError) as exc:
                print(f"[STOP] {type(exc).__name__}: {exc}")
                print(f"[STOP] Candidates written before stop: {stats['discovered']}")
                stop_reason = type(exc).__name__
                break
            except Exception as exc:
                print(f"[SOURCE ERROR] {source['label']}: {exc!r}")
                continue

            new_this_source = 0
            for candidate in candidates:
                if candidate["post_id"] in seen_posts:
                    continue
                seen_posts.add(candidate["post_id"])
                stats["discovered"] += 1
                new_this_source += 1

                verdict, rule = gate(candidate["post_text"], candidate["hashtags"], source=source)
                stats[verdict] = stats.get(verdict, 0) + 1

                writer.writerow({
                    "post_id": candidate["post_id"],
                    "url": candidate["url"],
                    "discovery_query": source.get("query", ""),
                    "source_label": source.get("label", ""),
                    "search_window": window_label(window),
                    "post_text": candidate["post_text"],
                    "hashtags": " ".join(candidate["hashtags"]),
                    "posted_at": iso_utc_from_epoch(candidate["posted_at_epoch"]),
                    "reply_count": candidate["reply_count"],
                    "gate_verdict": verdict,
                    "gate_rule": rule,
                    "keep": keep_prefill(verdict),
                })
            f.flush()
            progress.write(task_key + "\n")
            progress.flush()
            print(f"  {new_this_source} new candidates (accept/reject mix in CSV)")

    print("\n=== Discovery summary ===")
    print(f"candidates discovered: {stats['discovered']}")
    print(f"accept / reject / uncertain: {stats.get('accept', 0)} / {stats.get('reject', 0)} / "
          f"{stats.get('uncertain', 0)}")
    print(f"stop reason: {stop_reason}")
    print(f"Output: {out_path}")
    if stop_reason != "completed":
        print(f"Resume with: --resume {out_path} (plus the same window/keyword options)")


if __name__ == "__main__":
    main()
