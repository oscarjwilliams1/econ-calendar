"""Shared formatting: surprise vs forecast, and the plain-text notes used in calendar events."""
import re

from .catalogue import BY_ID
from .markets import fmt

INFLATION = {"us_cpi", "us_ppi", "us_pce", "au_cpi_monthly", "au_cpi_q", "au_ppi", "cn_cpi", "uk_cpi",
             "ea_cpi", "au_mi_infl"}
_NUM = re.compile(r"(-?\d+(?:\.\d+)?)\s*([KMB%]|bp)?", re.I)
_SCALE = {"k": 1e3, "m": 1e6, "b": 1e9}


def parse_num(s):
    """'0.4%' -> (0.4, '%'); '119K' -> (119000.0, 'K'); 'A$4.4B' -> (4.4e9, 'B'). None if no number."""
    if not s:
        return None
    s = re.sub(r"\s*\b(thousand|million|billion)\b",
               lambda w: {"thousand": "K", "million": "M", "billion": "B"}[w.group(1).lower()], str(s), flags=re.I)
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

    'up' means above forecast, flipped for releases where higher is worse (unemployment) so the
    colour reads as stronger (green) / weaker (red).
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
        word = "hotter" if above else "cooler"
    elif ev["invert"]:
        word = "weaker" if above else "stronger"
    else:
        word = "stronger" if above else "weaker"
    text = "%s %s forecast, %s than expected" % (_short(diff, a[1] or fc[1]), "above" if above else "below", word)
    good = (not above) if ev["invert"] else above
    return text, ("up" if good else "down")


def headline_line(rec):
    parts = []
    for i, f in enumerate(rec["fields"]):
        if i and not (f.get("actual") or f.get("forecast")):
            continue
        bits = []
        if f.get("actual"):
            bits.append(("ACTUAL %s" if i == 0 else "actual %s") % f["actual"])
        if f.get("forecast"):
            bits.append("forecast %s" % f["forecast"])
        prev = f.get("previous")
        if f.get("previous_revised") and f.get("previous_revised") != prev:
            prev = "%s (rev. %s)" % (prev or "n/a", f["previous_revised"])
        if prev:
            bits.append("previous %s" % prev)
        if bits:
            parts.append(("%s: " % f["label"] if i else "") + "  ·  ".join(bits) if i else "  ·  ".join(bits))
    return parts


def notes_text(rec, page_url):
    ev = BY_ID[rec["event_id"]]
    lines = []
    head = headline_line(rec)
    if head:
        lines.append(head[0])
        s, _ = surprise(rec)
        if s:
            lines.append("Surprise: " + s)
        lines += head[1:]
        lines.append("")
    status = rec["status"]
    if status in ("scheduled", "pending") or not rec.get("summary"):
        lines.append("Why it matters: " + ev["why"])
        lines.append("")
    if rec.get("summary"):
        if rec.get("period"):
            lines.append("Period: %s" % rec["period"])
        lines += [p + "\n" for p in rec["summary"]]
    m = rec.get("markets")
    if m and m.get("rows"):
        lines.append("Market reaction (release > +5 min > +60 min)")
        for r in m["rows"]:
            lines.append("  %s  %s  /  %s" % (r["label"], fmt(r["d5"], r["unit"]), fmt(r["d60"], r["unit"])))
        lines.append("")
    if rec.get("source_kind") == "news":
        lines.append("Source: news reports (official: %s)" % (rec.get("source_name") or ""))
    elif rec.get("source_url"):
        lines.append("Source: %s · %s" % (rec.get("source_name") or "", rec["source_url"]))
    label = {"scheduled": "upcoming", "pending": "released, waiting for the official figures",
             "confirmed": "confirmed", "unconfirmed": "unconfirmed: could not verify the figures, check the source",
             "postponed": "postponed"}[status]
    if rec.get("time_source") == "estimate" and status == "scheduled":
        label += " (date estimated from the usual schedule)"
    lines.append("Status: " + label)
    lines.append("More: " + page_url)
    return "\n".join(lines).strip()
