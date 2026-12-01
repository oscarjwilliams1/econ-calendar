"""Weekly forecast feed (free): times, forecasts and previous values for the current week.

Feed: https://nfs.faireconomy.media/ff_calendar_thisweek.json (current week only; no actuals;
its impact labels are ignored - the catalogue decides what we track).
"""
import datetime as dt
import re

import requests

from .catalogue import EVENTS, REGIONS
from .store import UTC, iso

FEED = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"


def fetch_feed():
    r = requests.get(FEED, headers={"User-Agent": "Mozilla/5.0"}, timeout=40)
    r.raise_for_status()
    rows = r.json()
    if not isinstance(rows, list) or (rows and "title" not in rows[0]):
        raise ValueError("forecast feed changed shape")
    return rows


def _clean(v):
    v = (v or "").strip()
    return v or None


def match_rows(rows):
    """Return {event_id: [(start_utc, {field_label: (forecast, previous)})]} grouped by release time."""
    out = {}
    for ev in EVENTS:
        cur = REGIONS[ev["region"]]["currency"]
        regs = [(f["label"], re.compile(f["ff"])) for f in ev["fields"]]
        head_label, head_rx = regs[0]
        by_time = {}
        for row in rows:
            if row.get("country") != cur:
                continue
            title = row.get("title", "")
            for label, rx in regs:
                if rx.search(title):
                    try:
                        t = dt.datetime.fromisoformat(row["date"]).astimezone(UTC)
                    except (KeyError, ValueError):
                        continue
                    slot = by_time.setdefault(t, {})
                    slot.setdefault(label, (_clean(row.get("forecast")), _clean(row.get("previous"))))
                    break
        # only keep release times where the headline field appears
        occ = [(t, vals) for t, vals in sorted(by_time.items()) if head_label in vals]
        if occ:
            out[ev["id"]] = occ
    return out


def apply_feed(store, rows):
    """Update the store from the feed. Returns number of occurrences matched."""
    matched = match_rows(rows)
    n = 0
    if rows:
        week_lo = min(dt.datetime.fromisoformat(r["date"]).astimezone(UTC) for r in rows if r.get("date"))
        week_hi = max(dt.datetime.fromisoformat(r["date"]).astimezone(UTC) for r in rows if r.get("date"))
    for event_id, occs in matched.items():
        kept = set()
        for t, vals in occs:
            rec = store.upsert_schedule(event_id, t, "feed")
            kept.add(rec["uid"])
            n += 1
            if rec["status"] not in ("scheduled", "pending"):
                continue  # released: forecast and previous are frozen as they were at release
            for f in rec["fields"]:
                if f["label"] in vals:
                    fc, pv = vals[f["label"]]
                    if (fc and f["forecast"] != fc) or (pv and f["previous"] != pv):
                        f["forecast"] = fc or f["forecast"]
                        f["previous"] = pv or f["previous"]
                        store.touch(rec)
        # calendar-derived occurrences inside the feed's week that the feed doesn't list have moved
        for rec in list(store.events.values()):
            if rec["event_id"] != event_id or rec["uid"] in kept:
                continue
            t = dt.datetime.strptime(rec["start"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
            if week_lo <= t <= week_hi:
                store.remove_if_scheduled(rec["uid"])
    store.meta["feed_checked"] = iso(dt.datetime.now(UTC))
    return n
