"""Market holidays and early closes for the exchanges Oscar watches.

  US  NYSE      published NYSE rules (computed)
  AU  ASX       ASX trading calendar page (closed / early close rows)
  UK  LSE       gov.uk bank holidays (England and Wales) + LSE half days on 24 and 31 Dec
  CN  HKEX      Hong Kong public holidays (Nager.Date)
  CN  Shanghai  mainland public holidays (Nager.Date lists the first day; closures often run longer)
  EA  Xetra     Xetra / Eurex trading-day rules (computed)
"""
import datetime as dt
import json
import os
import re

import requests

from .sources import fetch, html_to_text

ASX_PAGE = "https://www.asx.com.au/markets/market-resources/trading-hours-calendar/cash-market-trading-hours/trading-calendar"
UK_JSON = "https://www.gov.uk/bank-holidays.json"
NAGER = "https://date.nager.at/api/v3/PublicHolidays/%d/%s"
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


def easter(year):
    """Gregorian Easter Sunday (anonymous algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return dt.date(year, month, day)


def _nth(year, month, weekday, n):
    d = dt.date(year, month, 1)
    while d.weekday() != weekday:
        d += dt.timedelta(days=1)
    if n > 0:
        return d + dt.timedelta(weeks=n - 1)
    while (d + dt.timedelta(weeks=1)).month == month:
        d += dt.timedelta(weeks=1)
    return d


def _obs(d):
    """NYSE observance: Saturday -> Friday, Sunday -> Monday."""
    return d - dt.timedelta(days=1) if d.weekday() == 5 else d + dt.timedelta(days=1) if d.weekday() == 6 else d


def nyse(year):
    out = []
    ny = dt.date(year, 1, 1)
    if ny.weekday() != 5:  # NYSE does not close the Friday before when 1 Jan is a Saturday
        out.append((_obs(ny), "closed", "New Year's Day"))
    out += [(_nth(year, 1, 0, 3), "closed", "Martin Luther King Jr. Day"),
            (_nth(year, 2, 0, 3), "closed", "Washington's Birthday"),
            (easter(year) - dt.timedelta(days=2), "closed", "Good Friday"),
            (_nth(year, 5, 0, -1), "closed", "Memorial Day"),
            (_obs(dt.date(year, 6, 19)), "closed", "Juneteenth"),
            (_obs(dt.date(year, 7, 4)), "closed", "Independence Day"),
            (_nth(year, 9, 0, 1), "closed", "Labor Day")]
    thanks = _nth(year, 11, 3, 4)
    out += [(thanks, "closed", "Thanksgiving Day"), (thanks + dt.timedelta(days=1), "early", "Day after Thanksgiving, closes 1:00 pm ET"),
            (_obs(dt.date(year, 12, 25)), "closed", "Christmas Day")]
    j3, c24 = dt.date(year, 7, 3), dt.date(year, 12, 24)
    if j3.weekday() < 5 and dt.date(year, 7, 4).weekday() < 5:
        out.append((j3, "early", "Day before Independence Day, closes 1:00 pm ET"))
    if c24.weekday() < 5 and _obs(dt.date(year, 12, 25)) != c24:
        out.append((c24, "early", "Christmas Eve, closes 1:00 pm ET"))
    return out


def xetra(year):
    e = easter(year)
    days = [(dt.date(year, 1, 1), "New Year's Day"), (e - dt.timedelta(days=2), "Good Friday"),
            (e + dt.timedelta(days=1), "Easter Monday"), (dt.date(year, 5, 1), "Labour Day"),
            (dt.date(year, 12, 24), "Christmas Eve"), (dt.date(year, 12, 25), "Christmas Day"),
            (dt.date(year, 12, 26), "Boxing Day"), (dt.date(year, 12, 31), "New Year's Eve")]
    return [(d, "closed", n) for d, n in days if d.weekday() < 5]


def asx(today, log=print):
    """The ASX page has one table per year ("Dates for 2026", "Dates for 2027"); each row is read with
    its own table's year and kept only if the printed weekday matches the date."""
    _, raw = fetch(ASX_PAGE)
    text = re.sub(r"\s+", " ", html_to_text(raw))
    pat = re.compile(r"([A-Z][A-Za-z’'. ()]{2,60}?)\s*\|\s*(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\s+(\d{1,2})\s+(%s)\s*\|\s*(CLOSED|CLOSE EARLY)"
                     % "|".join(MONTHS))
    parts = re.split(r"Dates for (20\d\d)", text)
    out = []
    for year, chunk in zip(parts[1::2], parts[2::2]):
        for m in pat.finditer(chunk):
            try:
                d = dt.date(int(year), MONTHS.index(m.group(4)) + 1, int(m.group(3)))
            except ValueError:
                continue
            if d.strftime("%A") != m.group(2):
                log("  holidays ASX: skipped %s, weekday on the page doesn't match" % d)
                continue
            kind = "closed" if m.group(5) == "CLOSED" else "early"
            name = m.group(1).strip()
            # ASX quotes 2:10 pm Sydney; its early closes fall in December, when Sydney is on daylight time
            out.append((d, kind, name + (", closes 1:10 pm AEST (2:10 pm Sydney)" if kind == "early" else "")))
    if not out:
        log("  holidays: ASX page had no recognisable rows")
    return out


def uk(today):
    r = requests.get(UK_JSON, timeout=30)
    r.raise_for_status()
    out = [(dt.date.fromisoformat(e["date"]), "closed", e["title"]) for e in r.json()["england-and-wales"]["events"]]
    for y in (today.year, today.year + 1):
        for d, n in ((dt.date(y, 12, 24), "Christmas Eve"), (dt.date(y, 12, 31), "New Year's Eve")):
            if d.weekday() < 5:
                out.append((d, "early", "%s, closes 12:30 pm London" % n))
    return out


def nager(year, country):
    r = requests.get(NAGER % (year, country), timeout=30)
    r.raise_for_status()
    return [(dt.date.fromisoformat(h["date"]), "closed", h.get("name") or h.get("localName")) for h in r.json()
            if "Public" in (h.get("types") or ["Public"])]


MARKETS = [("US", "NYSE"), ("AU", "ASX"), ("UK", "LSE"), ("CN", "HKEX"), ("CN", "Shanghai"), ("EA", "Xetra")]


def build(today, log=print, previous=None):
    """List of holiday dicts for today .. +400 days. A source that fails keeps its rows from `previous`
    (the last saved list), so one timeout never wipes a market's closures."""
    hi = today + dt.timedelta(days=400)
    years = [today.year, today.year + 1]
    rows, failed = [], set()

    def add(region, market, items, note=""):
        for d, kind, name in items:
            if today <= d <= hi and d.weekday() < 5:
                rows.append({"uid": "hol-%s-%s" % (market.lower(), d.isoformat()), "date": d.isoformat(),
                             "region": region, "market": market, "kind": kind, "name": name, "note": note})

    for y in years:
        add("US", "NYSE", nyse(y))
        add("EA", "Xetra", xetra(y))
    for region, market, fn in (("AU", "ASX", lambda: asx(today, log)), ("UK", "LSE", lambda: uk(today))):
        try:
            add(region, market, fn())
        except Exception as e:
            failed.add(market)
            log("  holidays %s: %s" % (market, e))
    for y in years:
        for market, cc, note in (("HKEX", "HK", ""), ("Shanghai", "CN", "Mainland closures often run for several days around this date; check the SSE notice.")):
            try:
                add("CN", market, nager(y, cc), note)
            except Exception as e:
                failed.add(market)
                log("  holidays %s %d: %s" % (market, y, e))
    if failed and previous:
        rows += [r for r in previous if r.get("market") in failed and r["date"] >= today.isoformat()]
    seen, out = set(), []
    for r in sorted(rows, key=lambda r: (r["date"], r["market"])):
        if r["uid"] not in seen:
            seen.add(r["uid"])
            out.append(r)
    return out


def title(h):
    what = "closed" if h["kind"] == "closed" else "early close"
    name = h["name"].split(",")[0]
    return "%s %s (%s)" % (h["market"], what, name)


def save(path, rows):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(rows, f, indent=1, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def load(path):
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return json.load(f)
