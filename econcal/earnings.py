"""Big US earnings from Nasdaq's free earnings calendar, plus the stock's next-session move.

Each report is keyed by ticker + fiscal quarter, so when a company moves its date the same
record (and the same calendar event) moves with it.
"""
import datetime as dt
import json
import os
import re
import time
from zoneinfo import ZoneInfo

import requests

from .sources import HEADERS

API = "https://api.nasdaq.com/api/calendar/earnings?date=%s"
CHART = "https://query1.finance.yahoo.com/v8/finance/chart/%s?interval=1d&period1=%d&period2=%d"
MIN_CAP = 75e9          # "big" = market cap of US$75B or more
WATCH = {"TSLA", "PLTR", "NVDA", "AMD", "AAPL", "MSFT", "GOOGL", "AMZN", "META", "NFLX", "AVGO", "ORCL",
         "JPM", "GS", "MU", "CRM", "COIN", "SNOW", "SHOP", "UBER", "DIS", "NKE", "INTC", "BA"}  # always shown
LOOK_BACK, LOOK_AHEAD = 10, 35
ET = ZoneInfo("America/New_York")
TIMES = {"time-pre-market": "pre", "time-after-hours": "post"}


def _cap(s):
    try:
        return float(re.sub(r"[^0-9.]", "", s or "") or 0)
    except ValueError:
        return 0.0


def _money(s):
    """'$2.41' -> '2.41'; '($0.32)' -> '-0.32'; '' -> None."""
    s = (s or "").strip()
    if not s or s in ("N/A", "--"):
        return None
    neg = s.startswith("(") or s.startswith("-")
    v = re.sub(r"[^0-9.]", "", s)
    return ("-" if neg else "") + v if v else None


def fetch_day(day):
    r = requests.get(API % day.isoformat(), headers={"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"},
                     timeout=30)
    r.raise_for_status()
    data = (r.json() or {}).get("data") or {}
    return data.get("rows") or []


def _keep(row):
    return row.get("symbol") in WATCH or _cap(row.get("marketCap")) >= MIN_CAP


def start_time(rec):
    """Aware datetime of the report, or None when the company hasn't said (all-day)."""
    d = dt.date.fromisoformat(rec["date"])
    if rec["time"] == "pre":
        return dt.datetime(d.year, d.month, d.day, 8, 0, tzinfo=ET)
    if rec["time"] == "post":
        return dt.datetime(d.year, d.month, d.day, 16, 5, tzinfo=ET)
    return None


def _closes(symbol, d0, d1):
    t0 = int(dt.datetime(d0.year, d0.month, d0.day, tzinfo=ET).timestamp())
    t1 = int(dt.datetime(d1.year, d1.month, d1.day, 23, 59, tzinfo=ET).timestamp())
    r = requests.get(CHART % (symbol, t0, t1), headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    r.raise_for_status()
    res = (r.json().get("chart") or {}).get("result") or []
    if not res:
        return []
    ts = res[0].get("timestamp") or []
    cl = ((res[0].get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    return [(dt.datetime.fromtimestamp(t, ET).date(), c) for t, c in zip(ts, cl) if c is not None]


def reaction(rec, today):
    """Close-to-close move in the session that first traded on the report (percent), or None."""
    d = dt.date.fromisoformat(rec["date"])
    if rec["time"] not in ("pre", "post"):
        return None
    closes = _closes(rec["symbol"], d - dt.timedelta(days=7), d + dt.timedelta(days=7))
    before = [c for day, c in closes if (day < d if rec["time"] == "pre" else day <= d)]
    after = [c for day, c in closes if (day >= d if rec["time"] == "pre" else day > d)]
    if not before or not after:
        return None
    return round((after[0] / before[-1] - 1) * 100, 2)


def update(path, today, log=print, full=True):
    """Refresh the earnings store. full=True scans the whole window; otherwise just around today."""
    store = load(path)
    lo, hi = (-LOOK_BACK, LOOK_AHEAD) if full else (-3, 2)
    changed = 0
    for off in range(lo, hi + 1):
        day = today + dt.timedelta(days=off)
        if day.weekday() >= 5:
            continue
        try:
            rows = fetch_day(day)
        except (requests.RequestException, ValueError) as e:
            log("  earnings %s: %s" % (day, e))
            continue
        time.sleep(0.3)
        seen = set()
        for row in rows:
            if not _keep(row):
                continue
            sym = row["symbol"]
            uid = "%s-%s" % (sym, (row.get("fiscalQuarterEnding") or "").replace("/", ""))
            seen.add(uid)
            cur = store.get(uid, {})
            new = dict(cur)
            new.update({"uid": uid, "symbol": sym, "name": row.get("name") or sym, "date": day.isoformat(),
                        "time": TIMES.get(row.get("time"), "tbc"), "fiscal_q": row.get("fiscalQuarterEnding"),
                        "market_cap": _cap(row.get("marketCap")), "eps_forecast": _money(row.get("epsForecast")),
                        "n_ests": row.get("noOfEsts")})
            if row.get("eps"):
                new["eps"] = _money(row.get("eps"))
                try:
                    new["surprise"] = float(row.get("surprise")) if row.get("surprise") not in (None, "", "N/A") else None
                except ValueError:
                    new["surprise"] = None
            if new != cur:
                new["updated"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                store[uid] = new
                changed += 1
        # anything we had on this future day that Nasdaq no longer lists there has moved or been pulled
        if day >= today:
            for uid in [u for u, r in store.items() if r["date"] == day.isoformat() and u not in seen and not r.get("eps")]:
                del store[uid]
                changed += 1
    for rec in store.values():
        d = dt.date.fromisoformat(rec["date"])
        if rec.get("eps") and rec.get("move") is None and today - dt.timedelta(days=10) <= d < today:
            try:
                rec["move"] = reaction(rec, today)
                if rec["move"] is not None:
                    changed += 1
            except (requests.RequestException, ValueError, KeyError) as e:
                log("  earnings move %s: %s" % (rec["symbol"], e))
    cutoff = (today - dt.timedelta(days=120)).isoformat()
    for uid in [u for u, r in store.items() if r["date"] < cutoff]:
        del store[uid]
    save(path, store)
    return changed


def load(path):
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        return json.load(f)


def save(path, store):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(dict(sorted(store.items())), f, indent=1, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def when_label(rec):
    return {"pre": "Before open", "post": "After close"}.get(rec["time"], "Time not confirmed")
