"""Shared formatting: numbers, surprise vs forecast, reference period, AEST times, calendar notes."""
import datetime as dt
import re
from zoneinfo import ZoneInfo

from .catalogue import BY_ID, PERIOD
from .markets import fmt

AEST = ZoneInfo("Australia/Brisbane")  # Oscar is on the Gold Coast: AEST all year, no daylight saving
INFLATION = {"us_cpi", "us_ppi", "us_pce", "au_cpi_monthly", "au_cpi_q", "au_ppi", "cn_cpi", "uk_cpi",
             "ea_cpi", "au_mi_infl", "au_wpi"}
_NUM = re.compile(r"(-?\d+(?:\.\d+)?)\s*([KMB%]|bp)?", re.I)
_SCALE = {"k": 1e3, "m": 1e6, "b": 1e9}
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def norm_minus(s):
    """ONS / ABS print the Unicode minus; treat it (and en dashes before digits) as '-'."""
    return re.sub(r"[−–](?=\s?\d)", "-", s or "")


def parse_num(s):
    """'0.4%' -> (0.4, '%'); '119K' -> (119000.0, 'K'); '7.5 million' -> (7.5e6, 'M'). None if no number."""
    if not s:
        return None
    s = norm_minus(str(s))
    s = re.sub(r"\s*\b(thousand|million|billion)\b",
               lambda w: {"thousand": "K", "million": "M", "billion": "B"}[w.group(1).lower()], s, flags=re.I)
    m = _NUM.search(s.replace(",", ""))
    if not m:
        return None
    v, suf = float(m.group(1)), (m.group(2) or "")
    return v * _SCALE.get(suf.lower(), 1), suf


def _short(v, suf):
    if suf.upper() in ("K", "M", "B"):
        return "%s%s" % (("%+.2f" % (v / _SCALE[suf.lower()])).rstrip("0").rstrip("."), suf.upper())
    if suf == "%":
        return ("%+.2f" % v).rstrip("0").rstrip(".") + " pts"
    return ("%+.2f" % v).rstrip("0").rstrip(".")


def surprise(rec):
    """(text, direction) for the headline field. direction: 'up' | 'down' | 'flat' | None.

    'up' means better than forecast for growth data and hotter for inflation (green), flipped for
    releases where a higher number is worse (unemployment).
    """
    f = rec["fields"][0]
    a, fc = parse_num(f.get("actual")), parse_num(f.get("forecast"))
    if not a or not fc:
        return None, None
    diff = a[0] - fc[0]
    ev = BY_ID[rec["event_id"]]
    if abs(diff) < 1e-9:
        return "In line with forecast", "flat"
    above = diff > 0
    if rec["event_id"] in INFLATION:
        word = "Hotter" if above else "Cooler"
    elif ev["invert"]:
        word = "Weaker" if above else "Stronger"
    else:
        word = "Stronger" if above else "Weaker"
    good = (not above) if ev["invert"] else above
    return "%s than expected, %s" % (word, _short(diff, a[1] or fc[1])), ("up" if good else "down")


def period_label(rec, long=False):
    """'Nov' / 'Q3' (or 'Nov 2026' / 'Q3 2026' with long=True). None for decisions, minutes, speeches."""
    p = rec.get("period")
    if p:
        m = re.search(r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{4})", p)
        if m:
            short = m.group(1)[:3]
            return "%s %s" % (short, m.group(2)) if long else short
        q = re.search(r"\b(Q[1-4])\b\s*(\d{4})?", p)
        if q:
            return ("%s %s" % (q.group(1), q.group(2) or "")).strip() if long else q.group(1)
    rule = PERIOD.get(rec["event_id"])
    if not rule:
        return None
    from .store import local_date_of  # local import: store imports catalogue only
    d = local_date_of(rec) - dt.timedelta(days=rule[1])
    if rule[0] == "q":
        label, year = "Q%d" % ((d.month - 1) // 3 + 1), d.year
    else:
        label, year = MONTHS[d.month - 1], d.year
    return "%s %d" % (label, year) if long else label


def display_title(rec):
    p = period_label(rec)
    return "%s (%s)" % (rec["title"], p) if p else rec["title"]


def aest(t, with_day=True):
    """'Wed 11 Dec, 12:30 am AEST' for an aware datetime."""
    a = t.astimezone(AEST)
    hm = a.strftime("%-I:%M %p").lower()
    return ("%s, %s AEST" % (a.strftime("%a %-d %b"), hm)) if with_day else "%s AEST" % hm


def odds_line(odds):
    if not odds:
        return None
    return "Hike %d%%  ·  Hold %d%%  ·  Cut %d%%" % (odds["hike"], odds["hold"], odds["cut"])


def odds_change(odds):
    """'Hike +4 pts since yesterday' for the most likely outcome, when it moved."""
    from .odds import change_vs_yesterday, lead
    name, _ = lead(odds)
    ch = change_vs_yesterday(odds, name.lower())
    if not ch:
        return None
    return "%s %+d pts since yesterday" % (name, ch)


def notes_text(rec, page_url):
    from .store import parse_iso
    ev = BY_ID[rec["event_id"]]
    start = parse_iso(rec["start"])
    head = rec["fields"][0]
    lines = []

    def blank():
        if lines and lines[-1] != "":
            lines.append("")

    # 1. the numbers
    released = rec["status"] in ("confirmed", "unconfirmed")
    if head.get("actual"):
        s, d = surprise(rec)
        mark = {"up": "▲ ", "down": "▼ ", "flat": "● "}.get(d, "")
        bits = ["%s%s" % (mark, head["actual"])]
        if head.get("forecast"):
            bits.append("forecast %s" % head["forecast"])
        prev = head.get("previous_revised") or head.get("previous")
        if prev:
            bits.append("previous %s%s" % (prev, " (revised)" if head.get("previous_revised") else ""))
        lines.append("   ".join(bits))
        if s:
            lines.append(s)
    elif head.get("forecast") or head.get("previous"):
        bits = []
        if head.get("forecast"):
            bits.append("Forecast %s" % head["forecast"])
        if head.get("previous"):
            bits.append("Previous %s" % head["previous"])
        lines.append("   ·   ".join(bits))
    p = period_label(rec, long=True)
    if p:
        lines.append("Covers %s" % p)
    others = [f for f in rec["fields"][1:] if f.get("actual") or f.get("forecast")]
    if others:
        blank()
        for f in others:
            if f.get("actual"):
                extra = " (forecast %s)" % f["forecast"] if f.get("forecast") else ""
                lines.append("%s  %s%s" % (f["label"], f["actual"], extra))
            else:
                lines.append("%s  forecast %s" % (f["label"], f["forecast"]))

    # 2. the read
    blank()
    if rec.get("summary"):
        for para in rec["summary"]:
            lines.append(para)
            lines.append("")
    else:
        lines.append(ev["why"])
        if released:
            lines.append("")
            lines.append("Figures could not be confirmed automatically. Check the official release.")

    # 3. rate odds
    if rec.get("odds"):
        blank()
        o = rec["odds"]
        lines.append("Rate odds, %s (Kalshi, %s)" % ("before the decision" if released else "market pricing",
                                                     dt.date.fromisoformat(o["as_of"]).strftime("%-d %b")))
        lines.append(odds_line(o))
        ch = odds_change(o)
        if ch:
            lines.append(ch)

    # 4. market reaction
    m = rec.get("markets")
    if m and m.get("rows"):
        blank()
        lines.append("Market reaction  (5 min  /  1 hour)")
        for r in m["rows"]:
            lines.append("%s   %s  /  %s" % (r["label"], fmt(r["d5"], r["unit"]), fmt(r["d60"], r["unit"])))

    # 5. where it came from
    blank()
    if rec.get("source_kind") == "news":
        lines.append("Source: news reports (official: %s)" % (rec.get("source_name") or ""))
    elif rec.get("source_url"):
        lines.append("Source: %s" % (rec.get("source_name") or ""))
        lines.append(rec["source_url"])
    state = {"scheduled": "Scheduled", "pending": "Released, waiting for figures", "confirmed": "Released",
             "unconfirmed": "Released, unconfirmed", "postponed": "Postponed"}[rec["status"]]
    if rec.get("time_source") == "estimate" and rec["status"] == "scheduled":
        state += " (date estimated)"
    lines.append("%s %s" % (state, aest(start)))
    lines.append(page_url)
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)
