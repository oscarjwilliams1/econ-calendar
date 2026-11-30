"""iCalendar output: one subscribable feed per region, plus a one-off .ics per event."""
import datetime as dt

from .catalogue import REGIONS
from .notes import notes_text
from .store import parse_iso

PAST_DAYS = 60


def _esc(s):
    return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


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
    return d.strftime("%Y%m%dT%H%M%SZ")


def vevent(rec, page_url):
    start = parse_iso(rec["start"])
    upd = parse_iso(rec["updated"])
    lines = [
        "BEGIN:VEVENT",
        "UID:%s@econ-calendar" % rec["uid"],
        "DTSTAMP:%s" % _t(upd),
        "LAST-MODIFIED:%s" % _t(upd),
        "SEQUENCE:%d" % max(0, int((upd.timestamp() - 1.7e9) // 60)),
        "DTSTART:%s" % _t(start),
        "DTEND:%s" % _t(start + dt.timedelta(minutes=15)),
        "SUMMARY:%s" % _esc(rec["title"]),
        "DESCRIPTION:%s" % _esc(notes_text(rec, page_url)),
        "URL:%s" % page_url,
        "TRANSP:TRANSPARENT",
        "STATUS:%s" % ("CANCELLED" if rec["status"] == "postponed" else "CONFIRMED"),
        "END:VEVENT",
    ]
    return lines


def calendar(name, desc, vevents):
    head = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//econ-calendar//EN", "CALSCALE:GREGORIAN",
            "METHOD:PUBLISH", "X-WR-CALNAME:%s" % _esc(name), "X-WR-CALDESC:%s" % _esc(desc),
            "REFRESH-INTERVAL;VALUE=DURATION:PT15M", "X-PUBLISHED-TTL:PT15M"]
    body = head + [l for ev in vevents for l in ev] + ["END:VCALENDAR"]
    return "\r\n".join(_fold(l) for l in body) + "\r\n"


def region_feeds(events, page_url_for, now):
    """{filename: ics text} for each region."""
    cutoff = now - dt.timedelta(days=PAST_DAYS)
    out = {}
    for code, reg in REGIONS.items():
        evs = [vevent(r, page_url_for(r)) for r in events
               if r["region"] == code and parse_iso(r["start"]) >= cutoff]
        out[reg["file"]] = calendar(reg["cal"], "%s economic releases with results and market reaction" % reg["name"], evs)
    return out


def single(rec, page_url):
    return calendar(rec["title"], "", [vevent(rec, page_url)])
