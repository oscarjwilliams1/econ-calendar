"""Big US-listed earnings from Nasdaq's free data, laid out the way an earnings-season report reads.

Per company: EPS estimate and its analyst range, revisions over the last 4 weeks, year-ago EPS,
the result and surprise, revenue against a year ago, the last 4 quarters' beat record and the
stock's next-session move. Per season: how many beat, the median surprise, blended EPS growth,
revenue growth, how the market treated beats and misses, and the same by sector.

Each report is keyed by ticker + fiscal quarter, so when a company moves its date the same
record (and the same calendar event) moves with it.

Example:
  python3 -m econcal.earnings --backfill 95     # one-off: fill the current season's past reports
"""
import argparse
import datetime as dt
import json
import os
import re
import statistics
import time
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

from .sources import HEADERS

API = "https://api.nasdaq.com/api/calendar/earnings?date=%s"
FORECAST = "https://api.nasdaq.com/api/analyst/%s/earnings-forecast"
HISTORY = "https://api.nasdaq.com/api/company/%s/earnings-surprise"
REVENUE = "https://api.nasdaq.com/api/company/%s/revenue?limit=1"
SCREENER = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&download=true"
CHART = "https://query1.finance.yahoo.com/v8/finance/chart/%s?interval=1d&period1=%d&period2=%d"
MIN_CAP = 75e9          # "big" = market cap of US$75B or more
WATCH = {"TSLA", "PLTR", "NVDA", "AMD", "AAPL", "MSFT", "GOOGL", "AMZN", "META", "NFLX", "AVGO", "ORCL",
         "JPM", "GS", "MU", "CRM", "COIN", "SNOW", "SHOP", "UBER", "DIS", "NKE", "INTC", "BA"}  # always shown
LOOK_BACK, LOOK_AHEAD = 10, 35
FORECAST_AHEAD = 21     # refresh estimate range / revisions daily for reports this close
REVENUE_TRIES = 30      # days to keep looking for revenue after a report (Nasdaq posts it weeks later for some)
HISTORY_TRIES = 8
KEEP_DAYS = 120
ET = ZoneInfo("America/New_York")
TIMES = {"time-pre-market": "pre", "time-after-hours": "post"}
MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
NASDAQ_HEADERS = {"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"}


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
    try:
        float(v)
    except ValueError:
        return None
    return ("-" if neg else "") + v


def _num(v):
    """Number from 2.94, '2.94', '$2.94', '($0.32)'; None for blanks and 'N/A'."""
    if isinstance(v, (int, float)):
        return float(v)
    m = _money(str(v) if v is not None else "")
    try:
        return float(m) if m not in (None, "", "-") else None
    except ValueError:
        return None


def _fq(s):
    """'Nov/2026', 'Nov 2026' -> (11, 2026) or None."""
    m = re.match(r"\s*([A-Za-z]{3})[A-Za-z]*\W*(\d{4})", s or "")
    if not m or m.group(1).title() not in MON:
        return None
    return MON.index(m.group(1).title()) + 1, int(m.group(2))


def season_of(fq):
    """Calendar quarter a fiscal quarter counts toward: the quarter holding most of its 3 months.
    'Sep/2026' -> 'Q3 2026', 'Nov/2026' -> 'Q4 2026', 'Jan/2027' -> 'Q4 2026'."""
    p = _fq(fq)
    if not p:
        return None
    mo, y = p
    mid, y = (mo - 1, y) if mo > 1 else (12, y - 1)
    return "Q%d %d" % ((mid - 1) // 3 + 1, y)


def _get(url):
    r = requests.get(url, headers=NASDAQ_HEADERS, timeout=30)
    r.raise_for_status()
    data = (r.json() or {}).get("data")
    if not isinstance(data, dict):
        raise ValueError("Nasdaq returned no data for %s" % url.split("?")[0])
    return data


def _sym(s):
    return quote(s.replace(".", "/"), safe="")


def fetch_day(day):
    return _get(API % day.isoformat()).get("rows") or []


def fetch_forecast(sym, fq):
    """Analyst range and 4-week revisions for one fiscal quarter, or None."""
    want = _fq(fq)
    for r in ((_get(FORECAST % _sym(sym)).get("quarterlyForecast") or {}).get("rows")) or []:
        if want and _fq(r.get("fiscalEnd")) == want:
            def i(k):
                v = _num(r.get(k))
                return int(v) if v is not None else None
            return {"eps_high": _num(r.get("highEPSForecast")), "eps_low": _num(r.get("lowEPSForecast")),
                    "rev_up": i("up"), "rev_down": i("down")}
    return None


def fetch_history(sym):
    """Last 4 reported quarters, newest first: [{q, eps, est, sur}]."""
    rows = ((_get(HISTORY % _sym(sym)).get("earningsSurpriseTable") or {}).get("rows")) or []
    out = []
    for r in rows[:4]:
        p = _fq(r.get("fiscalQtrEnd"))
        if p:
            out.append({"q": "%s %d" % (MON[p[0] - 1], p[1]), "eps": _num(r.get("eps")),
                        "est": _num(r.get("consensusForecast")), "sur": _num(r.get("percentageSurprise"))})
    return out


def _rev(cell):
    """'$114,477(m)' -> 114477000000.0; '' -> None."""
    m = re.search(r"(-?)\$?\s*([\d,]+(?:\.\d+)?)\s*\((m|b|k)\)", cell or "", re.I)
    if not m:
        return None
    v = float(m.group(2).replace(",", "")) * {"k": 1e3, "m": 1e6, "b": 1e9}[m.group(3).lower()]
    return -v if m.group(1) else v


def _quarter_end(end, want):
    """True when a period-end date belongs to fiscal quarter `want` (month, year). 52/53-week years
    can end a few days into the next month."""
    nxt = (want[0] % 12 + 1, want[1] + (want[0] == 12))
    return (end.month, end.year) == want or ((end.month, end.year) == nxt and end.day <= 7)


def parse_revenue(data, fq):
    """(revenue, year_ago_revenue) for the fiscal quarter `fq` from Nasdaq's revenue table.
    Each cell pair is matched by the period-end date printed next to its EPS, never by column,
    because the table's columns are sometimes shifted."""
    want = _fq(fq)
    if not want:
        return None, None
    pairs, cur = [], None
    for r in ((data.get("revenueTable") or {}).get("rows")) or []:
        label = (r.get("value1") or "").strip().lower()
        if label.startswith("revenue"):
            cur = r
        elif label.startswith("eps") and cur is not None:
            for c in ("value2", "value3", "value4"):
                m = re.search(r"\((\d{2})/(\d{2})/(\d{4})\)", r.get(c) or "")
                rev = _rev(cur.get(c))
                if m and rev:
                    pairs.append((dt.date(int(m.group(3)), int(m.group(1)), int(m.group(2))), rev))
            cur = None
    this = next(((d, v) for d, v in pairs if _quarter_end(d, want)), None)
    if not this:
        return None, None
    prev = next((v for d, v in pairs if 350 <= (this[0] - d).days <= 380), None)
    return this[1], prev


def fetch_revenue(sym, fq):
    """(revenue, year_ago, has_table). Foreign filers never get a quarterly table."""
    data = _get(REVENUE % _sym(sym))
    rev, prev = parse_revenue(data, fq)
    return rev, prev, bool(((data.get("revenueTable") or {}).get("rows")))


def fetch_sectors():
    data = _get(SCREENER)
    rows = data.get("rows") or (data.get("table") or {}).get("rows") or []
    return {r.get("symbol", "").strip().replace("/", "."): (r.get("sector") or "", r.get("industry") or "") for r in rows}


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
    r = requests.get(CHART % (quote(symbol, safe=""), t0, t1), headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    r.raise_for_status()
    res = (r.json().get("chart") or {}).get("result") or []
    if not res:
        return []
    ts = res[0].get("timestamp") or []
    cl = ((res[0].get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    return [(dt.datetime.fromtimestamp(t, ET).date(), c) for t, c in zip(ts, cl) if c is not None]


def last_close_day(now=None):
    """The latest New York session whose close is final (Yahoo's bar for a live session is the live price)."""
    now_et = (now or dt.datetime.now(dt.timezone.utc)).astimezone(ET)
    return now_et.date() if now_et.time() >= dt.time(16, 30) else now_et.date() - dt.timedelta(days=1)


def reaction(rec, now=None):
    """Close-to-close stock move on the report, in percent, or None while the move isn't final yet.
    Known time: the first session that traded on the news (before open -> that day, after close -> next day).
    Unknown time: close before the report day to close after it, which holds the reaction either way."""
    d = dt.date.fromisoformat(rec["date"])
    done = last_close_day(now)
    closes = [(day, c) for day, c in _closes(rec["symbol"].replace(".", "-"), d - dt.timedelta(days=7), d + dt.timedelta(days=7))
              if day <= done]
    t = rec.get("time")
    before = [c for day, c in closes if (day <= d if t == "post" else day < d)]
    after = [c for day, c in closes if (day >= d if t == "pre" else day > d)]
    if not before or not after:
        return None
    return round((after[0] / before[-1] - 1) * 100, 2)


def _stamp():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _set(rec, **fields):
    """Update fields; bump `updated` (the calendar event's version) only if something visible changed."""
    changed = any(rec.get(k) != v for k, v in fields.items())
    if changed:
        rec.update(fields)
        rec["updated"] = _stamp()
    return changed


QUIET = {"market_cap", "updated"}  # changes to these alone don't make a calendar event "modified"


def _scan_day(store, day, today):
    """Merge one Nasdaq calendar day into the store. Returns (records changed, uids listed that day)."""
    rows = fetch_day(day)
    changed, seen = 0, set()
    for row in rows:
        if not _keep(row):
            continue
        sym = row["symbol"]
        uid = "%s-%s" % (sym, (row.get("fiscalQuarterEnding") or "").replace("/", ""))
        seen.add(uid)
        cur = store.get(uid, {})
        new = dict(cur)
        when = TIMES.get(row.get("time"), "tbc")
        if when == "tbc" and cur.get("date") == day.isoformat() and cur.get("time") in ("pre", "post"):
            when = cur["time"]  # Nasdaq drops the time once a company has reported; keep what it said before
        new.update({"uid": uid, "symbol": sym, "name": row.get("name") or sym, "date": day.isoformat(),
                    "time": when, "fiscal_q": row.get("fiscalQuarterEnding"),
                    "market_cap": _cap(row.get("marketCap")), "eps_forecast": _money(row.get("epsForecast")),
                    "n_ests": row.get("noOfEsts")})
        if _money(row.get("lastYearEPS")) is not None:
            new["last_year_eps"] = _money(row.get("lastYearEPS"))
        if row.get("eps"):
            new["eps"] = _money(row.get("eps"))
            try:
                new["surprise"] = float(row.get("surprise")) if row.get("surprise") not in (None, "", "N/A") else None
            except ValueError:
                new["surprise"] = None
        if new != cur:
            if any(new.get(k) != cur.get(k) for k in set(new) | set(cur) if k not in QUIET):
                new["updated"] = _stamp()
                changed += 1
            store[uid] = new
    return changed, seen


def enrich(store, today, log=print, budget=300):
    """Sector, analyst range and revisions, beat history and revenue. Each source is asked at most
    once a day per company, and the whole pass stops after `budget` seconds."""
    t0, changed, day = time.time(), 0, today.isoformat()
    missing = [r for r in store.values() if "sector" not in r]
    if missing:
        try:
            sectors = fetch_sectors()
            for r in missing:
                s = sectors.get(r["symbol"]) or ("", "")
                r["sector"], r["industry"] = s
            changed += len(missing)
        except Exception as e:
            log("  earnings sectors: %s" % e)
    for rec in sorted(store.values(), key=lambda r: abs((dt.date.fromisoformat(r["date"]) - today).days)):
        if time.time() - t0 > budget:
            log("  earnings details: time budget reached, rest next run")
            break
        d = dt.date.fromisoformat(rec["date"])
        sym, asked = rec["symbol"], False
        try:
            if not rec.get("eps") and today <= d <= today + dt.timedelta(days=FORECAST_AHEAD) \
                    and rec.get("forecast_checked") != day:
                asked = True
                rec["forecast_checked"] = day
                f = fetch_forecast(sym, rec.get("fiscal_q"))
                if f:
                    changed += _set(rec, **f)
            want = _fq(rec.get("fiscal_q"))
            hist = rec.get("history")
            have_this = bool(hist) and want and _fq(hist[0]["q"]) == want
            if rec.get("history_checked") != day and (hist is None or (rec.get("eps") and not have_this
                                                                         and rec.get("history_tries", 0) < HISTORY_TRIES)):
                asked = True
                rec["history_checked"] = day
                if rec.get("eps"):
                    rec["history_tries"] = rec.get("history_tries", 0) + 1
                changed += _set(rec, history=fetch_history(sym))
            if rec.get("eps") and rec.get("revenue") is None and rec.get("revenue_checked") != day \
                    and rec.get("revenue_tries", 0) < REVENUE_TRIES:
                asked = True
                rec["revenue_checked"] = day
                rec["revenue_tries"] = rec.get("revenue_tries", 0) + 1
                rev, prev, has_table = fetch_revenue(sym, rec.get("fiscal_q"))
                if not has_table and rec["revenue_tries"] >= 3:
                    rec["revenue_tries"] = REVENUE_TRIES  # no table for this company, stop asking
                if rev:
                    changed += _set(rec, revenue=rev, revenue_ly=prev)
        except Exception as e:  # one odd payload must not stop the rest
            log("  earnings details %s: %s" % (sym, e))
        if asked:
            time.sleep(0.25)
    return changed


def _prune_seasons(store, today):
    """Keep whole seasons: the 3 newest are kept in full, older ones go once all their reports
    are past KEEP_DAYS, so a season card never shows a partly deleted season."""
    cutoff = (today - dt.timedelta(days=KEEP_DAYS)).isoformat()
    keys = sorted({season_of(r.get("fiscal_q")) for r in store.values()} - {None}, key=_season_sort, reverse=True)
    keep = set(keys[:3])
    newest = {}
    for r in store.values():
        k = season_of(r.get("fiscal_q"))
        newest[k] = max(newest.get(k, ""), r["date"])
    for uid in [u for u, r in store.items()
                if season_of(r.get("fiscal_q")) not in keep and newest.get(season_of(r.get("fiscal_q")), "") < cutoff]:
        del store[uid]


def update(path, today, log=print, full=True, now=None):
    """Refresh the earnings store. full=True scans the whole window and fills in details;
    otherwise just the days around today. Saves whatever it got even if something fails."""
    store = load(path)
    lo, hi = (-LOOK_BACK, LOOK_AHEAD) if full else (-3, 2)
    changed = 0
    try:
        seen, scanned = set(), set()
        for off in range(lo, hi + 1):
            day = today + dt.timedelta(days=off)
            if day.weekday() >= 5:
                continue
            try:
                n, day_seen = _scan_day(store, day, today)
                changed += n
                seen |= day_seen
                if day_seen and day >= today:
                    scanned.add(day.isoformat())
            except Exception as e:
                log("  earnings %s: %s" % (day, e))
            time.sleep(0.3)
        # a future report Nasdaq no longer lists on any scanned day has been pulled (a moved one was found
        # on its new day above and kept its details). Days that came back empty or failed are left alone.
        for uid in [u for u, r in store.items() if r["date"] in scanned and u not in seen and not r.get("eps")]:
            del store[uid]
            changed += 1
        done = last_close_day(now)
        for rec in store.values():
            d = dt.date.fromisoformat(rec["date"])
            recent = today - dt.timedelta(days=10) <= d < today
            if rec.get("eps") and rec.get("move") is None and d <= done and (recent or not rec.get("move_tried")):
                try:
                    rec["move_tried"] = True
                    mv = reaction(rec, now)
                    if mv is not None:
                        changed += _set(rec, move=mv)
                except Exception as e:
                    log("  earnings move %s: %s" % (rec["symbol"], e))
        if full:
            changed += enrich(store, today, log)
        _prune_seasons(store, today)
    finally:
        save(path, store)
    return changed


def backfill(path, today, days, log=print):
    """One-off: add the last `days` days of reports, and their year-ago EPS from the same days a year
    earlier, so the season scorecard starts complete instead of filling in over three months."""
    store = load(path)
    n = 0
    for off in range(days, 0, -1):
        day = today - dt.timedelta(days=off)
        if day.weekday() < 5:
            try:
                n += _scan_day(store, day, today)[0]
            except (requests.RequestException, ValueError) as e:
                log("  backfill %s: %s" % (day, e))
            time.sleep(0.3)
    need = {(r["symbol"], _fq(r.get("fiscal_q"))): r for r in store.values()
            if r.get("eps") and r.get("last_year_eps") is None and _fq(r.get("fiscal_q"))}
    lo, hi = today - dt.timedelta(days=days + 380), today - dt.timedelta(days=345)
    day = lo
    while day <= hi and need:
        if day.weekday() < 5:
            try:
                for row in fetch_day(day):
                    p = _fq(row.get("fiscalQuarterEnding"))
                    if p and row.get("eps"):
                        rec = need.pop((row["symbol"], (p[0], p[1] + 1)), None)
                        if rec is not None:
                            rec["last_year_eps"] = _money(row["eps"])
                            n += 1
            except (requests.RequestException, ValueError) as e:
                log("  backfill year-ago %s: %s" % (day, e))
            time.sleep(0.3)
        day += dt.timedelta(days=1)
    save(path, store)
    log("backfill: %d changes, %d without a year-ago figure" % (n, len(need)))
    return n


# ---- season scorecard -------------------------------------------------------------------------

def eps_growth(rec, blended=True):
    """Percent change in EPS against the same quarter a year ago (actual, or the estimate if
    not reported and blended). None when the year-ago figure is missing or not positive."""
    ly = _num(rec.get("last_year_eps"))
    cur = _num(rec.get("eps")) if rec.get("eps") is not None else (_num(rec.get("eps_forecast")) if blended else None)
    if ly is None or ly <= 0 or cur is None:
        return None
    return round((cur / ly - 1) * 100, 1)


def rev_growth(rec):
    if not rec.get("revenue") or not rec.get("revenue_ly"):
        return None
    return round((rec["revenue"] / rec["revenue_ly"] - 1) * 100, 1)


def _med(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 1) if xs else None


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 1) if xs else None


def _share(part, whole):
    return round(100 * part / whole) if whole else None


def _card(recs):
    rep = [r for r in recs if r.get("eps") is not None and r.get("surprise") is not None]
    beat = [r for r in rep if r["surprise"] > 0]
    miss = [r for r in rep if r["surprise"] < 0]
    return {"total": len(recs), "reported": len(rep),
            "beat": _share(len(beat), len(rep)), "inline": _share(len(rep) - len(beat) - len(miss), len(rep)),
            "miss": _share(len(miss), len(rep)), "surprise": _med([r["surprise"] for r in rep]),
            "growth": _med([eps_growth(r) for r in recs]), "growth_n": sum(eps_growth(r) is not None for r in recs),
            "rev_growth": _med([rev_growth(r) for r in rep]), "rev_n": sum(rev_growth(r) is not None for r in rep),
            "move_beat": _mean([r.get("move") for r in beat]), "move_miss": _mean([r.get("move") for r in miss]),
            "move_n": sum(r.get("move") is not None for r in rep)}


def _season_sort(key):
    return int(key[3:]), int(key[1])


def seasons(store):
    """Scorecards per earnings season, newest first. The season with the most reports is marked default."""
    groups = {}
    for r in store.values():
        s = season_of(r.get("fiscal_q"))
        if s:
            groups.setdefault(s, []).append(r)
    out = []
    for key, recs in groups.items():
        card = _card(recs)
        sectors = {}
        for r in recs:
            sectors.setdefault(r.get("sector") or "Other", []).append(r)
        card["sectors"] = sorted(({"name": k, **_card(v)} for k, v in sectors.items()),
                                 key=lambda s: (-s["total"], s["name"]))
        card["key"] = key
        out.append(card)
    out.sort(key=lambda c: _season_sort(c["key"]), reverse=True)
    out = out[:3]
    if out:
        best = max(out, key=lambda c: c["reported"])
        for c in out:
            c["default"] = c is best
    return out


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


def main(argv=None):
    ap = argparse.ArgumentParser(description="Refresh or backfill the earnings store.")
    ap.add_argument("--earnings", default="data/earnings.json")
    ap.add_argument("--backfill", type=int, default=0, help="also add reports from the last N days")
    args = ap.parse_args(argv)
    today = dt.datetime.now(ZoneInfo("Australia/Brisbane")).date()
    if args.backfill:
        backfill(args.earnings, today, args.backfill)
    print("changed: %d" % update(args.earnings, today, full=True))


if __name__ == "__main__":
    main()
