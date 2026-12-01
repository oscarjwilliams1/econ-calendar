"""iCalendar output: one feed per region, plus Market holidays and Earnings feeds, plus a one-off .ics per event."""
import datetime as dt
import re

from .catalogue import REGIONS
from .notes import aest, display_title, notes_text
from .store import parse_iso

PAST_DAYS = 60
EXTRA_FEEDS = {"holidays": ("Econ: Market holidays", "econ-holidays.ics"),
               "earnings": ("Econ: Earnings", "econ-earnings.ics")}


def _esc(s):
    s = re.sub(r"[\r\x00-\x08\x0b-\x1f]", "", s or "")  # a stray CR could start a new property
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line):
    """RFC 5545: lines over 75 octets are folded with CRLF + space."""
    out, cur = [], b""
    for ch in line:
        b = ch.encode("utf-8")
        if len(cur) + len(b) > 74:
            out.append(cur)
            cur = b" " + b
        else:
            cur += b
    out.append(cur)
    return b"\r\n".join(out).decode("utf-8")


def _t(d):
    return d.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _seq(updated):
    return max(0, int((parse_iso(updated).timestamp() - 1.7e9) // 60))


def _event(uid, stamp, start, end, summary, desc, url=None, all_day=False, status="CONFIRMED"):
    lines = ["BEGIN:VEVENT", "UID:%s@econ-calendar" % uid, "DTSTAMP:%s" % _t(parse_iso(stamp)),
             "LAST-MODIFIED:%s" % _t(parse_iso(stamp)), "SEQUENCE:%d" % _seq(stamp)]
    if all_day:
        lines += ["DTSTART;VALUE=DATE:%s" % start.strftime("%Y%m%d"),
                  "DTEND;VALUE=DATE:%s" % (start + dt.timedelta(days=1)).strftime("%Y%m%d")]
    else:
        lines += ["DTSTART:%s" % _t(start), "DTEND:%s" % _t(end)]
    lines += ["SUMMARY:%s" % _esc(summary), "DESCRIPTION:%s" % _esc(desc)]
    if url:
        lines.append("URL:%s" % url)
    lines += ["TRANSP:TRANSPARENT", "STATUS:%s" % status, "END:VEVENT"]
    return lines


def vevent(rec, page_url):
    start = parse_iso(rec["start"])
    return _event(rec["uid"], rec["updated"], start, start + dt.timedelta(minutes=15), display_title(rec),
                  notes_text(rec, page_url), page_url,
                  status="CANCELLED" if rec["status"] == "postponed" else "CONFIRMED")


def calendar(name, desc, vevents):
    head = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//econ-calendar//EN", "CALSCALE:GREGORIAN",
            "METHOD:PUBLISH", "X-WR-CALNAME:%s" % _esc(name), "X-WR-CALDESC:%s" % _esc(desc),
            "X-WR-TIMEZONE:Australia/Brisbane", "REFRESH-INTERVAL;VALUE=DURATION:PT15M", "X-PUBLISHED-TTL:PT15M"]
    body = head + [l for ev in vevents for l in ev] + ["END:VCALENDAR"]
    return "\r\n".join(_fold(l) for l in body) + "\r\n"


def region_feeds(events, page_url_for, now):
    cutoff = now - dt.timedelta(days=PAST_DAYS)
    out = {}
    for code, reg in REGIONS.items():
        evs = [vevent(r, page_url_for(r)) for r in events if r["region"] == code and parse_iso(r["start"]) >= cutoff]
        out[reg["file"]] = calendar(reg["cal"], "%s economic releases with results and market reaction" % reg["name"], evs)
    return out


def holidays_feed(rows, stamp, site):
    from .holidays import title
    evs = []
    for h in rows:
        region = REGIONS[h["region"]]["name"]
        desc = "%s, %s\n%s\n\n%s" % (region, h["market"], h["name"], h["note"]) if h.get("note") else \
            "%s, %s\n%s" % (region, h["market"], h["name"])
        evs.append(_event(h["uid"], stamp, dt.date.fromisoformat(h["date"]), None,
                          "%s %s" % (h["region"] if h["region"] != "UK" else "GB", title(h)), desc.strip(),
                          site + "index.html", all_day=True))
    name, fname = EXTRA_FEEDS["holidays"]
    return {fname: calendar(name, "Exchange closures and early closes: NYSE, ASX, LSE, HKEX, Shanghai, Xetra", evs)}


def earnings_note(e):
    from .earnings import start_time, when_label
    lines = ["%s (%s)" % (e["name"], e["symbol"]), "%s, fiscal quarter ending %s" % (when_label(e), e.get("fiscal_q") or "n/a")]
    t = start_time(e)
    if t:
        lines.append("Expected around %s" % aest(t))
    lines.append("")
    if e.get("eps"):
        s = e.get("surprise")
        mark = "\u25b2 " if s and s > 0 else "\u25bc " if s and s < 0 else ""
        lines.append("%sEPS $%s   estimate $%s%s" % (mark, e["eps"], e.get("eps_forecast") or "n/a",
                                                      "   surprise %+.1f%%" % s if s is not None else ""))
        if e.get("move") is not None:
            lines.append("Stock %+.1f%% next session" % e["move"])
    else:
        lines.append("EPS estimate $%s (%s analysts)" % (e.get("eps_forecast") or "n/a", e.get("n_ests") or "n/a"))
    if e.get("market_cap"):
        lines.append("Market cap US$%.0fB" % (e["market_cap"] / 1e9))
    return "\n".join(lines)


def earnings_feed(store, site):
    from .earnings import start_time
    evs = []
    for e in sorted(store.values(), key=lambda r: r["date"]):
        t = start_time(e)
        summary = "%s earnings%s" % (e["symbol"], {"pre": " (before open)", "post": " (after close)"}.get(e["time"], ""))
        stamp = e.get("updated") or "2026-12-01T00:00:00Z"
        url = site + "earnings.html"
        if t:
            evs.append(_event("earn-" + e["uid"], stamp, t, t + dt.timedelta(minutes=30), summary, earnings_note(e), url))
        else:
            evs.append(_event("earn-" + e["uid"], stamp, dt.date.fromisoformat(e["date"]), None, summary,
                              earnings_note(e), url, all_day=True))
    name, fname = EXTRA_FEEDS["earnings"]
    return {fname: calendar(name, "Large US company earnings: date, timing, EPS estimate and result", evs)}


def single(rec, page_url):
    return calendar(display_title(rec), "", [vevent(rec, page_url)])
