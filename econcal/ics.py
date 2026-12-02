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
    lines += ["TRANSP:TRANSPARENT", "STATUS:%s" % status]
    if status != "CANCELLED":
        # Alert at the moment of the event; all-day events (holidays, earnings with no time) alert at 9 am that day.
        lines += ["BEGIN:VALARM", "UID:%s-alert@econ-calendar" % uid, "ACTION:DISPLAY",
                  "TRIGGER:%s" % ("PT9H" if all_day else "PT0S"), "DESCRIPTION:%s" % _esc(summary), "END:VALARM"]
    lines.append("END:VEVENT")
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


def _pct(v):
    return ("+" if v > 0 else "−" if v < 0 else "") + "%.1f%%" % abs(v)


def _usd(v):
    v = float(v)
    return ("−$" if v < 0 else "$") + "%.2f" % abs(v)


def _big(v):
    return "$%.1fB" % (v / 1e9) if v >= 1e9 else "$%.0fM" % (v / 1e6)


def earnings_note(e):
    from .earnings import eps_growth, rev_growth, season_of, start_time, when_label
    head = "%s (%s)" % (e["name"], e["symbol"])
    if e.get("sector"):
        head += "  ·  %s" % e["sector"]
    t = start_time(e)
    lines = [head, "%s%s" % (when_label(e), ", around %s" % aest(t) if t else "")]
    q = (e.get("fiscal_q") or "").replace("/", " ")
    sn = season_of(e.get("fiscal_q"))
    if q:
        lines.append("Fiscal quarter %s%s" % (q, ", counts toward the %s season" % sn if sn else ""))
    lines.append("")
    g = eps_growth(e)
    ly = e.get("last_year_eps")
    if e.get("eps") is not None:
        s = e.get("surprise")
        mark = "▲ " if s and s > 0 else "▼ " if s and s < 0 else ""
        lines.append("%sEPS %s   est. %s%s" % (mark, _usd(e["eps"]), _usd(e["eps_forecast"]) if e.get("eps_forecast") else "n/a",
                                              "   (%s surprise)" % _pct(s) if s is not None else ""))
        if g is not None:
            lines.append("EPS growth %s vs %s a year ago" % (_pct(g), _usd(ly)))
        rg = rev_growth(e)
        if e.get("revenue"):
            lines.append("Revenue %s%s" % (_big(e["revenue"]), ", %s vs a year ago" % _pct(rg) if rg is not None else ""))
        if e.get("move") is not None:
            lines.append("Stock %s %s" % (_pct(e["move"]), "next session" if e.get("time") in ("pre", "post")
                                          else "from the close before the report day to the close after it"))
    else:
        lines.append("EPS estimate %s%s" % (_usd(e["eps_forecast"]) if e.get("eps_forecast") else "n/a",
                                            " (%s analysts)" % e["n_ests"] if e.get("n_ests") else ""))
        if g is not None:
            lines.append("Implies %s growth vs %s a year ago" % (_pct(g), _usd(ly)))
    lines.append("")
    if e.get("eps_low") is not None and e.get("eps_high") is not None:
        lines.append("Analyst range %s to %s" % (_usd(e["eps_low"]), _usd(e["eps_high"])))
    if e.get("rev_up") is not None and e.get("rev_down") is not None and e.get("eps") is None:
        lines.append("Estimate revisions, last 4 weeks: %d up, %d down" % (e["rev_up"], e["rev_down"]))
    hist = [h for h in (e.get("history") or []) if h.get("sur") is not None]
    if hist:
        beats = sum(1 for h in hist if h["sur"] > 0)
        lines.append("Beat %d of the last %d quarters" % (beats, len(hist)))
        lines.extend("  %s  %s  %s" % ("▲" if h["sur"] > 0 else "▼" if h["sur"] < 0 else "–", h["q"], _pct(h["sur"]))
                     for h in hist)
    if e.get("market_cap"):
        lines.append("Market cap US$%.0fB" % (e["market_cap"] / 1e9))
    while lines and lines[-1] == "":
        lines.pop()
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
