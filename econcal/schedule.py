"""Future release dates from official calendars, so the calendar fills months ahead.

Three kinds of source:
  * BLS .ics feed and the Census list view: parsed directly (no AI).
  * Other agency/central-bank calendar pages: Gemini lists the dates it can SEE on the page;
    every date is checked to appear in the page text before it is accepted.
  * Fixed published rules (ISM = 1st / 3rd US business day, China LPR = 20th): stored as
    "estimate" until the weekly feed confirms them.
"""
import datetime as dt
import re
from zoneinfo import ZoneInfo

from .catalogue import BY_ID, event_tz
from .gemini import GeminiError, GeminiQuota, ask_json
from .sources import FetchError, fetch, html_to_text
from .store import UTC, iso, local_start, now_utc

BLS_ICS = "https://www.bls.gov/schedule/news_release/bls.ics"
BLS_MAP = {"Consumer Price Index": ["us_cpi"], "Producer Price Index": ["us_ppi"],
           "Employment Situation": ["us_nfp", "us_unemp"], "Job Openings and Labor Turnover Survey": ["us_jolts"]}
CENSUS = "https://www.census.gov/economic-indicators/calendar-listview.html"
CENSUS_MAP = {"Advance Monthly Sales for Retail and Food Services": "us_retail",
              "Advance Report on Durable Goods": "us_durables", "New Residential Construction": "us_housing"}

PAGES = [
    {"url": "https://www.bea.gov/news/schedule",
     "events": {"us_pce": "Personal Income and Outlays", "us_gdp": "GDP (every estimate: advance, second, third)"}},
    {"url": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
     "events": {"us_fed_rate": "FOMC meeting: use the LAST day of each two-day meeting",
                "us_fed_presser": "FOMC meeting: the LAST day of each two-day meeting (press conference)"}},
    {"url": "https://www.rba.gov.au/schedules-events/board-meeting-schedules.html",
     "events": {"au_rba": "Monetary Policy Board meeting: the LAST day of each meeting (decision day)",
                "au_rba_minutes": "release of minutes, if the page lists minutes release dates"}},
    {"url": "https://www.bankofengland.co.uk/monetary-policy/upcoming-mpc-dates",
     "events": {"uk_boe": "Monetary Policy Committee announcement dates"}},
    {"url": "https://www.ecb.europa.eu/press/calendars/mgcgc/html/index.en.html",
     "events": {"ea_ecb": "Monetary policy meeting of the Governing Council: the day the decision is announced (second day)"}},
]


def _in_window(d, today):
    return today - dt.timedelta(days=1) <= d <= today + dt.timedelta(days=400)


def bls_dates(today):
    _, raw = fetch(BLS_ICS)
    out = []
    for block in raw.decode("utf-8", "replace").split("BEGIN:VEVENT")[1:]:
        summ = re.search(r"\nSUMMARY:(.*)", block)
        start = re.search(r"\nDTSTART(?:;TZID=[^:]+)?:(\d{8})T(\d{4})", block)
        if not (summ and start):
            continue
        ids = BLS_MAP.get(summ.group(1).strip())
        if not ids:
            continue
        d = dt.datetime.strptime(start.group(1), "%Y%m%d").date()
        if _in_window(d, today):
            hhmm = "%s:%s" % (start.group(2)[:2], start.group(2)[2:])
            out += [(i, d, hhmm) for i in ids]
    return out


def census_dates(today):
    _, raw = fetch(CENSUS)
    # the table is filled from data embedded in the page; strip tags rather than parse the DOM
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " | ", raw.decode("utf-8", "replace")))
    out = []
    pat = re.compile(r"([A-Z][^|\n]{5,160}?)[\s|]+([A-Z][a-z]+ \d{1,2}, \d{4})[\s|]+(\d{1,2}):(\d{2}) (AM|PM)")
    for m in pat.finditer(text):
        name = m.group(1).strip()
        eid = next((v for k, v in CENSUS_MAP.items() if name.endswith(k) or k in name), None)
        if not eid:
            continue
        d = dt.datetime.strptime(m.group(2), "%B %d, %Y").date()
        h = int(m.group(3)) % 12 + (12 if m.group(5) == "PM" else 0)
        if _in_window(d, today):
            out.append((eid, d, "%02d:%s" % (h, m.group(4))))
    return out


def _date_visible(d, text):
    """The date must be written on the page in some common form (whole numbers only: '2 Jan' is not '26 Jan')."""
    forms = [d.strftime("%d %B %Y"), d.strftime("%B %d, %Y"), d.strftime("%Y-%m-%d"), d.strftime("%d/%m/%Y"),
             "%d %s %d" % (d.day, d.strftime("%B"), d.year), "%s %d, %d" % (d.strftime("%B"), d.day, d.year),
             "%d %s" % (d.day, d.strftime("%B")), "%s %d" % (d.strftime("%B"), d.day),
             "%d %s" % (d.day, d.strftime("%b")), "%s %d" % (d.strftime("%b"), d.day), "%d-%d" % (d.month, d.day),
             "%d/%d" % (d.month, d.day), "%d.%d" % (d.day, d.month)]
    prev = d - dt.timedelta(days=1)
    forms += ["%s %d-%d" % (d.strftime("%B"), prev.day, d.day), "%d-%d %s" % (prev.day, d.day, d.strftime("%B")),
              "%s %d-%d" % (d.strftime("%b"), prev.day, d.day)]
    low = re.sub(r"\s*[\u2013\u2014-]\s*", "-", re.sub(r"\s+", " ", text.lower()))
    return any(re.search(r"(?<![\d])%s(?![\d])" % re.escape(f.lower()), low) for f in forms)


def page_dates(page, today, log=print):
    _, raw = fetch(page["url"])
    text = html_to_text(raw)[:120000]
    ids = "\n".join("- %s: %s" % (k, v) for k, v in page["events"].items())
    prompt = """Below is the text of an official release calendar page. Today is %s.
List every release date ON OR AFTER today that the page states for these indicators:
%s
Rules: only dates written on the page; never infer or extrapolate a pattern. If the page gives a
release time, include it as HH:MM in the page's own timezone, else null.
Return JSON only: {"dates": [{"id": "<id from the list>", "date": "YYYY-MM-DD", "time": "HH:MM"|null}]}

PAGE:
%s""" % (today.isoformat(), ids, text)
    ans = ask_json(prompt, max_tokens=8192)
    ans = ans if isinstance(ans, dict) else {}
    out = []
    for row in ans.get("dates") or []:
        if not isinstance(row, dict):
            continue
        try:
            eid, d = row["id"], dt.date.fromisoformat(row["date"])
        except (KeyError, TypeError, ValueError):
            continue
        if eid not in page["events"] or not _in_window(d, today):
            continue
        if not _date_visible(d, text):
            log("  schedule: dropped %s %s (date not on page)" % (eid, d))
            continue
        t = row.get("time")
        t = t if isinstance(t, str) and re.match(r"^([01]\d|2[0-3]):[0-5]\d$", t) else None
        out.append((eid, d, t))
    return out


def _nth_weekday(year, month, weekday, n):
    d = dt.date(year, month, 1)
    while d.weekday() != weekday:
        d += dt.timedelta(days=1)
    if n > 0:
        return d + dt.timedelta(weeks=n - 1)
    last = d
    while (last + dt.timedelta(weeks=1)).month == month:
        last += dt.timedelta(weeks=1)
    return last


def _observed(d):
    return d - dt.timedelta(days=1) if d.weekday() == 5 else d + dt.timedelta(days=1) if d.weekday() == 6 else d


def us_holidays(year):
    return {_observed(dt.date(year, 1, 1)), _nth_weekday(year, 1, 0, 3), _nth_weekday(year, 2, 0, 3),
            _nth_weekday(year, 5, 0, -1), _observed(dt.date(year, 6, 19)), _observed(dt.date(year, 7, 4)),
            _nth_weekday(year, 9, 0, 1), _nth_weekday(year, 10, 0, 2), _observed(dt.date(year, 11, 11)),
            _nth_weekday(year, 11, 3, 4), _observed(dt.date(year, 12, 25))}


NEXT_RELEASE = ["au_cpi_monthly", "au_ppi", "au_unemp", "au_trade", "au_gdp", "au_spending", "au_wpi",
                "uk_cpi", "uk_unemp", "uk_gdp", "uk_retail"]


def next_release_dates(today, log=print):
    """ABS pages list 'Next Release dd/mm/yyyy <title>, <period>'; ONS bulletins 'Next release: d Month yyyy'."""
    out = []
    for eid in NEXT_RELEASE:
        url = BY_ID[eid]["src"]["url"]
        try:
            _, raw = fetch(url)
        except FetchError as e:
            log("  schedule next-release %s: %s" % (eid, e))
            continue
        flat = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw.decode("utf-8", "replace")))
        seen = set()
        for m in re.finditer(r"Next Release (\d{2}/\d{2}/\d{4})([^<]{0,120}?)(?=Next Release|View all|$)", flat):
            d = dt.datetime.strptime(m.group(1), "%d/%m/%Y").date()
            if d in seen or not _in_window(d, today):
                continue
            seen.add(d)
            out.append((eid, d, None))
            period = m.group(2)
            if eid == "au_cpi_monthly" and re.search(r"(March|June|September|December) \d{4}", period):
                out.append(("au_cpi_q", d, None))
        for m in re.finditer(r"Next release:? (\d{1,2} [A-Z][a-z]+ \d{4})", flat):
            d = dt.datetime.strptime(m.group(1), "%d %B %Y").date()
            if d not in seen and _in_window(d, today):
                seen.add(d)
                out.append((eid, d, None))
    return out


def _business_days(year, month):
    hol = us_holidays(year)
    d = dt.date(year, month, 1)
    while d.month == month:
        if d.weekday() < 5 and d not in hol:
            yield d
        d += dt.timedelta(days=1)


def rule_dates(today, months=6):
    """Published fixed rules (US federal holidays skipped). The weekly feed corrects anything off."""
    out = []
    y, m = today.year, today.month
    for _ in range(months):
        bdays = list(_business_days(y, m))
        out.append(("us_ism_mfg", bdays[0], None))
        out.append(("us_ism_services", bdays[2], None))
        lpr = dt.date(y, m, 20)
        while lpr.weekday() >= 5:
            lpr += dt.timedelta(days=1)
        out.append(("cn_lpr", lpr, None))
        hol = us_holidays(y)
        d = dt.date(y, m, 1)
        while d.month == m:  # DOL publishes jobless claims every Thursday (Wednesday in a holiday week)
            if d.weekday() == 3:
                out.append(("us_claims", d - dt.timedelta(days=1) if d in hol else d, None))
            d += dt.timedelta(days=1)
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return [(e, d, t) for e, d, t in out if _in_window(d, today)]


FOLLOWS = {"ea_ecb_presser": "ea_ecb"}  # the ECB press conference follows each decision by 30 minutes


def refresh(store, log=print, use_gemini=True):
    """Pull every calendar source into the store. Returns {source: count|error}.

    The refresh is stamped even if something fails, so a broken source can't cause
    Gemini calls every 15 minutes. Failures are reported to the caller via the return value.
    """
    today = now_utc().astimezone(ZoneInfo("Australia/Brisbane")).date()
    report = {}

    def add(rows, source, kind):
        n = 0
        for eid, d, hhmm in rows:
            start = local_start(eid, d, hhmm).astimezone(UTC)
            if start < now_utc():
                continue
            store.upsert_schedule(eid, start, kind)
            n += 1
            for follower, leader in FOLLOWS.items():
                if leader == eid:
                    store.upsert_schedule(follower, local_start(follower, d).astimezone(UTC), kind)
        report[source] = n

    try:
        for name, fn in (("bls", bls_dates), ("census", census_dates), ("next-release", next_release_dates)):
            try:
                add(fn(today) if name != "next-release" else fn(today, log), name, "calendar")
            except Exception as e:
                report[name] = "error: %s" % e
                log("  schedule %s failed: %s" % (name, e))
        if use_gemini:
            for page in PAGES:
                try:
                    add(page_dates(page, today, log), page["url"], "calendar")
                except GeminiQuota as e:
                    report[page["url"]] = "error: gemini quota: %s" % e
                    break
                except Exception as e:
                    report[page["url"]] = "error: %s" % e
                    log("  schedule %s failed: %s" % (page["url"], e))
        add(rule_dates(today), "rules", "estimate")
    finally:
        store.meta["schedule_refreshed"] = iso(now_utc())
    return report
