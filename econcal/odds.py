"""Rate-decision odds from Kalshi's public market data (free, no key).

Kalshi lists a market per central-bank meeting with one contract per outcome (cut, hold, hike).
Each contract's price in dollars is the market's probability. We sum them into Cut / Hold / Hike,
normalise to 100, and store one snapshot per AEST day so the notes can show the change.
"""
import datetime as dt
import re
from zoneinfo import ZoneInfo

import requests

from .store import iso, local_date_of, now_utc, parse_iso

API = "https://api.elections.kalshi.com/trade-api/v2/events"
SERIES = {"us_fed_rate": "KXFEDDECISION", "au_rba": "KXCBDECISIONAUSTRALIA",
          "uk_boe": "KXCBDECISIONENGLAND", "ea_ecb": "KXCBDECISIONEU"}
MONTHS = {m: i + 1 for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split())}
AEST = ZoneInfo("Australia/Brisbane")


def _price(m):
    def f(k):
        try:
            return float(m.get(k) or 0)
        except (TypeError, ValueError):
            return 0.0
    last = f("last_price_dollars")
    bid, ask = f("yes_bid_dollars"), f("yes_ask_dollars")
    if bid and ask:
        return (bid + ask) / 2  # mid is steadier than a stale last trade
    return last


def _bucket(label):
    l = (label or "").lower()
    if re.search(r"(?<!\d)0\s?bps", l) or "maintain" in l or "hold" in l or "unchanged" in l or "no change" in l:
        return "hold"  # Kalshi's Fed hold contract is subtitled "Hike 0bps"
    if "cut" in l:
        return "cut"
    if "hike" in l or "raise" in l or "increase" in l:
        return "hike"
    if "maintain" in l or "hold" in l or "unchanged" in l or "no change" in l:
        return "hold"
    return None


def _event_date(ticker):
    """'KXCBDECISIONEU-26DEC17' -> (2026, 12, 17); 'KXFEDDECISION-26DEC' -> (2026, 12, None)."""
    m = re.search(r"-(\d{2})([A-Z]{3})(\d{2})?$", ticker)
    if not m or m.group(2) not in MONTHS:
        return None
    return 2000 + int(m.group(1)), MONTHS[m.group(2)], int(m.group(3)) if m.group(3) else None


def fetch_series(series):
    r = requests.get(API, params={"series_ticker": series, "status": "open", "with_nested_markets": "true", "limit": 50},
                     headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    r.raise_for_status()
    out = []
    for ev in r.json().get("events") or []:
        when = _event_date(ev.get("event_ticker", ""))
        if not when:
            continue
        sums = {"cut": 0.0, "hold": 0.0, "hike": 0.0}
        for m in ev.get("markets") or []:
            b = _bucket(m.get("yes_sub_title") or m.get("subtitle") or "")
            if b:
                sums[b] += _price(m)
        total = sum(sums.values())
        if total <= 0:
            continue
        pct = {k: round(100 * v / total) for k, v in sums.items()}
        top = max(pct, key=lambda k: sums[k])
        pct[top] += 100 - sum(pct.values())  # rounding remainder to the favourite, so the bar sums to 100
        out.append({"when": when, "pct": pct, "ticker": ev["event_ticker"]})
    return out


def _matches(when, local_date):
    y, mo, d = when
    if d is None:
        return (y, mo) == (local_date.year, local_date.month)
    return abs((dt.date(y, mo, d) - local_date).days) <= 2  # Kalshi dates are US dates


def update(store, log=print):
    """Attach today's odds to every upcoming decision. Returns number of meetings updated."""
    today = now_utc().astimezone(AEST).date().isoformat()
    n = 0
    for event_id, series in SERIES.items():
        try:
            markets = fetch_series(series)
        except (requests.RequestException, ValueError) as e:
            log("  odds %s: %s" % (series, e))
            continue
        for rec in store.events.values():
            if rec["event_id"] != event_id or rec["status"] not in ("scheduled", "pending"):
                continue
            hit = next((m for m in markets if _matches(m["when"], local_date_of(rec))), None)
            if not hit:
                continue
            odds = rec.get("odds") or {"history": []}
            hist = [h for h in odds.get("history", []) if h["d"] != today][-13:]
            hist.append(dict(hit["pct"], d=today))
            new = {"cut": hit["pct"]["cut"], "hold": hit["pct"]["hold"], "hike": hit["pct"]["hike"],
                   "as_of": today, "source": "Kalshi", "url": "https://kalshi.com/markets/" + series.lower(),
                   "history": hist}
            if {k: odds.get(k) for k in ("cut", "hold", "hike", "as_of")} != {k: new[k] for k in ("cut", "hold", "hike", "as_of")}:
                rec["odds"] = new
                store.touch(rec)
                n += 1
    store.meta["odds_checked"] = iso(now_utc())
    return n


def change_vs_yesterday(odds, key):
    """Points change for `key` against the previous day's snapshot, or None."""
    hist = (odds or {}).get("history") or []
    if len(hist) < 2:
        return None
    a, b = dt.date.fromisoformat(hist[-2]["d"]), dt.date.fromisoformat(hist[-1]["d"])
    if (b - a).days != 1:
        return None  # a gap in the snapshots: don't call a multi-day change "since yesterday"
    return hist[-1][key] - hist[-2][key]


def lead(odds):
    """('Hike', 95) for the most likely outcome."""
    k = max(("hike", "hold", "cut"), key=lambda x: odds.get(x, 0))
    return {"hike": "Hike", "hold": "Hold", "cut": "Cut"}[k], odds[k]
