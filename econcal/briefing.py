#!/usr/bin/env python3
"""Daily markets briefing email (7:30 am AEST, Monday to Saturday, after the US close).

Overnight market moves, a few paragraphs of news (markets, economy, rates and commodities,
M&A, companies, Australia), results from the last 24 hours, the day ahead in AEST, rate odds,
big earnings and market holidays. Built from the calendar's own data, Yahoo closes and the last day's headlines (Gemini writes the
news paragraphs from those headlines only).

Example:
  python3 -m econcal.briefing --dry-run      # writes _briefing.html, sends nothing
  python3 -m econcal.briefing                # sends to BRIEFING_TO (or ALERT_TO)
"""
import argparse
import datetime as dt
import os
import smtplib
import sys
from email.message import EmailMessage
from html import escape
from urllib.parse import quote

import requests

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*a, **k):
        return False

from . import earnings as earn_mod
from . import newsdigest
from .ics import _usd
from . import holidays as hol_mod
from .catalogue import BY_ID, REGIONS
from .notes import AEST, display_title, odds_change, surprise
from .site import DECISIONS, site_url
from .store import Store, now_utc, parse_iso

SNAPSHOT = [("S&P 500", "^GSPC", "pct"), ("Nasdaq 100", "^NDX", "pct"), ("Dow", "^DJI", "pct"),
            ("ASX 200", "^AXJO", "pct"), ("Hang Seng", "^HSI", "pct"), ("FTSE 100", "^FTSE", "pct"),
            ("DAX", "^GDAXI", "pct"), ("AUD/USD", "AUDUSD=X", "pct"), ("US dollar", "DX-Y.NYB", "pct"),
            ("US 10y", "^TNX", "bp"), ("Gold", "GC=F", "pct"), ("Oil (WTI)", "CL=F", "pct"), ("Bitcoin", "BTC-USD", "pct")]
C = {"bg": "#141518", "raise": "#1b1d21", "line": "#2a2d33", "ink": "#ecebe7", "ink2": "#aeb2ba", "ink3": "#80858f",
     "pos": "#7fd3a0", "neg": "#ef8f7f", "acc": "#8db7ef",
     "US": "#e8553f", "AU": "#3fbf6a", "CN": "#aaa59d", "UK": "#8f98ab", "EA": "#cdbd93"}


def snapshot():
    rows = []
    for label, sym, unit in SNAPSHOT:
        try:
            r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/%s?interval=1d&range=7d" % quote(sym),
                             headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
            r.raise_for_status()
            res = r.json()["chart"]["result"][0]
            closes = [c for c in res["indicators"]["quote"][0]["close"] if c is not None]
            last = res["meta"].get("regularMarketPrice") or closes[-1]
            prev = res["meta"].get("chartPreviousClose") if len(closes) < 2 else closes[-2]
            if closes and abs(closes[-1] - last) < 1e-9 and len(closes) >= 2:
                prev = closes[-2]
            ch = (last - prev) * 100 if unit == "bp" else (last / prev - 1) * 100
            rows.append((label, last, ch, unit))
        except (requests.RequestException, KeyError, IndexError, TypeError, ZeroDivisionError, ValueError):
            rows.append((label, None, None, unit))
    return rows


def _num(v, unit, label):
    if v is None:
        return "n/a"
    if unit == "bp":
        return "%.2f%%" % v
    if "/" in label:
        return "%.4f" % v
    return "{:,.2f}".format(v) if v < 1000 else "{:,.0f}".format(v)


def _chg(ch, unit):
    if ch is None:
        return ""
    sign = "+" if ch > 0 else "−" if ch < 0 else ""
    return "%s%.0fbp" % (sign, abs(ch)) if unit == "bp" else "%s%.2f%%" % (sign, abs(ch))


def _col(ch):
    return C["pos"] if ch and ch > 0 else C["neg"] if ch and ch < 0 else C["ink2"]


def _t(t):
    return t.astimezone(AEST).strftime("%-I:%M %p").lower()


def gather(store, holidays, earnings, now):
    events = store.sorted()
    recent = [r for r in events if now - dt.timedelta(hours=24) <= parse_iso(r["start"]) <= now]
    ahead = [r for r in events if now < parse_iso(r["start"]) <= now + dt.timedelta(hours=24)]
    week = [r for r in events if now + dt.timedelta(hours=24) < parse_iso(r["start"]) <= now + dt.timedelta(days=7)
            and r["impact"] == 3]
    decisions = []
    for eid, name in DECISIONS:
        nxt = next((r for r in events if r["event_id"] == eid and r["status"] in ("scheduled", "pending")
                    and parse_iso(r["start"]) > now), None)
        if nxt:
            decisions.append((name, nxt))
    today = now.astimezone(AEST).date()
    hols = [h for h in holidays if today <= dt.date.fromisoformat(h["date"]) <= today + dt.timedelta(days=7)]
    e_recent, e_ahead = [], []
    for e in earnings.values():
        t = earn_mod.start_time(e)
        when = t or dt.datetime.combine(dt.date.fromisoformat(e["date"]), dt.time(12), tzinfo=AEST)
        if now - dt.timedelta(hours=30) <= when <= now and e.get("eps"):
            e_recent.append(e)
        elif now < when <= now + dt.timedelta(hours=30):
            e_ahead.append(e)
    e_recent.sort(key=lambda e: -(e.get("market_cap") or 0))
    e_ahead.sort(key=lambda e: -(e.get("market_cap") or 0))
    return recent, ahead, week, decisions, hols, e_recent[:10], e_ahead[:10]


def _when(t, with_time=True):
    """'Tue 8 Dec, 1:30 pm' in AEST."""
    a = t.astimezone(AEST)
    return a.strftime("%a %-d %b") + (", " + _t(a) if with_time else "")


def _signed(ch, unit="pct", dp=2):
    if ch is None:
        return "n/a"
    if unit == "bp":
        return "%s%d bp" % ("+" if ch > 0 else "−" if ch < 0 else "", round(abs(ch)))
    if abs(ch) < 0.005:
        return "0.00%"
    return "%s%.*f%%" % ("+" if ch > 0 else "−", dp, abs(ch))


def lead_line(snap):
    """One sentence for the top of the email, from the day's moves."""
    by = {label: ch for label, _, ch, _ in snap}
    sp = by.get("S&P 500")
    if sp is None:
        return "Here is what moved overnight and what is coming up."
    verb = "rose" if sp > 0.1 else "fell" if sp < -0.1 else "was little changed"
    bits = ["%s %s" % (k, "flat" if abs(by[k]) < 0.005 else _signed(by[k])) for k in ("S&P 500", "Nasdaq 100", "ASX 200") if by.get(k) is not None]
    return "Wall Street %s overnight. %s." % (verb, ", ".join(bits))


def render(store, holidays, earnings, now, snap, news=None):
    recent, ahead, week, decisions, hols, e_recent, e_ahead = gather(store, holidays, earnings, now)
    site = site_url()
    day = now.astimezone(AEST)
    sans = "-apple-system,BlinkMacSystemFont,'SF Pro Text','Helvetica Neue',Helvetica,Arial,sans-serif"
    disp = "-apple-system,BlinkMacSystemFont,'SF Pro Display','Helvetica Neue',Helvetica,Arial,sans-serif"
    K = dict(bg="#000000", card="#1c1c1e", sep="#2c2c2e", ink="#f5f5f7", ink2="#aeaeb2", ink3="#8e8e93",
             pos="#30d158", neg="#ff453a", acc="#0a84ff", hold="#636366", posbg="#0d2a16", negbg="#3b1512", flatbg="#2c2c2e")
    out, text = [], []

    def flat(ch, unit="pct"):
        return ch is None or abs(ch) < (0.5 if unit == "bp" else 0.005)

    def col(ch, unit="pct"):
        return K["ink2"] if flat(ch, unit) else K["pos"] if ch > 0 else K["neg"]

    def pill(ch, unit="pct"):
        bg = K["flatbg"] if flat(ch, unit) else K["posbg"] if ch > 0 else K["negbg"]
        return ('<span style="display:inline-block;min-width:58px;padding:3px 8px;border-radius:7px;background:%s;color:%s;'
                'font:600 13px/18px %s;text-align:right;font-variant-numeric:tabular-nums">%s</span>' % (bg, col(ch, unit), sans, escape(_signed(ch, unit))))

    def dot(region):
        return ('<span style="display:inline-block;width:7px;height:7px;border-radius:4px;background:%s;margin:0 8px 1px 0;'
                'vertical-align:middle"></span>' % C.get(region, K["ink3"]))

    def section(title, note=""):
        out.append('<tr><td style="padding:40px 4px 12px"><div style="font:700 22px/1.2 %s;color:%s;letter-spacing:-0.02em">%s</div>%s</td></tr>' % (
            disp, K["ink"], escape(title),
            '<div style="padding-top:4px;font:400 14px/1.4 %s;color:%s">%s</div>' % (sans, K["ink3"], escape(note)) if note else ""))
        text.append("\n" + title.upper() + ("\n" + note if note else ""))

    def card(items, pad="20px", row_pad="14px"):
        """items: list of HTML blocks, separated by hairlines."""
        rows = []
        for i, h in enumerate(items):
            rows.append('<tr><td style="padding:%s 0;%s">%s</td></tr>' % (row_pad, "" if i == 0 else "border-top:1px solid %s;" % K["sep"], h))
        out.append('<tr><td><table role="presentation" width="100%%" cellpadding="0" cellspacing="0" style="background:%s;border-radius:18px">'
                   '<tr><td style="padding:4px %s"><table role="presentation" width="100%%" cellpadding="0" cellspacing="0">%s</table></td></tr></table></td></tr>'
                   % (K["card"], pad, "".join(rows)))

    def line(left, right="", sub="", left_w=None):
        """A list row: left block (with optional subtitle), right block."""
        lw = ' width="%s"' % left_w if left_w else ""
        return ('<table role="presentation" width="100%%" cellpadding="0" cellspacing="0"><tr>'
                '<td valign="top"%s style="font:500 16px/1.35 %s;color:%s">%s%s</td>'
                '<td valign="top" align="right" style="padding-left:12px;white-space:nowrap;font:400 15px/1.35 %s;color:%s">%s</td></tr></table>') % (
            lw, sans, K["ink"], left,
            '<div style="padding-top:3px;font:400 13px/1.45 %s;color:%s">%s</div>' % (sans, K["ink3"], sub) if sub else "",
            sans, K["ink2"], right)

    def timed(when_top, when_sub, body, sub=""):
        """Row with a fixed date/time column on the left (for anything in the future)."""
        return ('<table role="presentation" width="100%%" cellpadding="0" cellspacing="0"><tr>'
                '<td valign="top" width="92" style="font:600 14px/1.35 %s;color:%s;white-space:nowrap">%s'
                '<div style="font:400 13px/1.45 %s;color:%s">%s</div></td>'
                '<td valign="top" style="font:500 16px/1.35 %s;color:%s">%s%s</td></tr></table>') % (
            sans, K["ink"], escape(when_top), sans, K["ink3"], escape(when_sub), sans, K["ink"], body,
            '<div style="padding-top:3px;font:400 13px/1.45 %s;color:%s">%s</div>' % (sans, K["ink3"], sub) if sub else "")

    def link(r):
        return '<a href="%se/%s.html" style="color:%s;text-decoration:none">%s</a>' % (site, r["uid"], K["ink"], escape(display_title(r)))

    # ---- header -------------------------------------------------------------------------------
    lead = lead_line(snap)
    out.append('<tr><td style="padding:8px 4px 0;font:600 12px/1 %s;color:%s;letter-spacing:0.08em;text-transform:uppercase">%s</td></tr>' % (
        sans, K["ink3"], escape(day.strftime("%A %-d %B"))))
    out.append('<tr><td style="padding:10px 4px 0;font:700 34px/1.1 %s;color:%s;letter-spacing:-0.025em">Morning briefing</td></tr>' % (disp, K["ink"]))
    out.append('<tr><td style="padding:10px 4px 24px;font:400 17px/1.45 %s;color:%s">%s</td></tr>' % (sans, K["ink2"], escape(lead)))
    text += [lead, ""]

    # ---- markets: three big tiles, then the rest ------------------------------------------------
    by = {s[0]: s for s in snap}
    tiles = []
    for label in ("S&P 500", "Nasdaq 100", "ASX 200"):
        if label in by:
            _, last, ch, unit = by[label]
            tiles.append('<td valign="top" width="33%%" style="padding:8px 4px 12px 0">'
                         '<div style="font:500 13px/1.2 %s;color:%s">%s</div>'
                         '<div style="padding:6px 0 8px;font:600 24px/1.1 %s;color:%s;letter-spacing:-0.02em;font-variant-numeric:tabular-nums">%s</div>%s</td>'
                         % (sans, K["ink3"], escape(label), disp, K["ink"], escape(_num(last, unit, label)), pill(ch, unit)))
    rest = [s for s in snap if s[0] not in ("S&P 500", "Nasdaq 100", "ASX 200")]
    items = ['<table role="presentation" width="100%%" cellpadding="0" cellspacing="0"><tr>%s</tr></table>' % "".join(tiles)] if tiles else []
    for label, last, ch, unit in rest:
        items.append('<table role="presentation" width="100%%" cellpadding="0" cellspacing="0"><tr>'
                     '<td style="font:500 16px/1.3 %s;color:%s">%s</td>'
                     '<td align="right" style="font:400 15px/1.3 %s;color:%s;font-variant-numeric:tabular-nums;white-space:nowrap">%s</td>'
                     '<td align="right" width="86" style="padding-left:12px">%s</td></tr></table>'
                     % (sans, K["ink"], escape(label), sans, K["ink2"], escape(_num(last, unit, label)), pill(ch, unit)))
    for label, last, ch, unit in snap:
        text.append("%-12s %10s  %s" % (label, _num(last, unit, label), _signed(ch, unit)))
    card(items, row_pad="10px")

    # ---- the story ---------------------------------------------------------------------------------
    if news:
        section("The story")
        items = []
        for heading, para, heads, _ in news:
            body = escape(para) if para else "<br>".join(escape(h) for h in heads[:4])
            items.append('<div style="font:600 15px/1.3 %s;color:%s">%s</div>'
                         '<div style="padding-top:6px;font:400 16px/1.6 %s;color:%s">%s</div>' % (sans, K["ink"], escape(heading), sans, K["ink2"], body))
            text += ["", heading, para if para else "\n".join("- " + h for h in heads[:4])]
        card(items)

    # ---- results -------------------------------------------------------------------------------
    if recent:
        section("Results", "Released in the last 24 hours")
        items = []
        for r in recent:
            f = r["fields"][0]
            s, d = surprise(r)
            c = K["pos"] if d == "up" else K["neg"] if d == "down" else K["ink"]
            val = f.get("actual") or ("Pending" if r["status"] in ("pending", "scheduled") else "Unconfirmed")
            sub = []
            if f.get("forecast"):
                sub.append("Forecast %s" % f["forecast"])
            if f.get("previous"):
                sub.append("Previous %s" % f["previous"])
            summ = ""
            if r.get("summary"):
                summ = r["summary"][0].split(". ")[0].rstrip(".") + "."
            subtitle = escape("  ·  ".join(sub)) + ('<div style="padding-top:6px;color:%s;font-size:14px;line-height:1.5">%s</div>' % (K["ink2"], escape(summ)) if summ else "")
            items.append(line(dot(r["region"]) + link(r), '<span style="font:600 17px/1.3 %s;color:%s;letter-spacing:-0.01em">%s</span>' % (sans, c, escape(val)), subtitle))
            text.append("%s: %s %s" % (display_title(r), val, "(" + ", ".join(sub) + ")" if sub else ""))
            if summ:
                text.append("  " + summ)
        card(items)

    # ---- next 24 hours ---------------------------------------------------------------------------
    section("Next 24 hours", "All times AEST")
    if ahead:
        items = []
        for r in ahead:
            t = parse_iso(r["start"])
            f = r["fields"][0]
            bits = []
            if f.get("forecast"):
                bits.append("Forecast %s" % f["forecast"])
            if f.get("previous"):
                bits.append("Previous %s" % f["previous"])
            if r.get("odds"):
                o = r["odds"]
                k = max(("hike", "hold", "cut"), key=lambda x: o[x])
                bits.append("%s %d%%" % (k.capitalize(), o[k]))
            items.append(timed(_t(t), t.astimezone(AEST).strftime("%a %-d %b"), dot(r["region"]) + link(r), escape("  ·  ".join(bits))))
            text.append("%s  %s  %s" % (_when(t), display_title(r), "  ".join(bits)))
        card(items)
    else:
        card(['<div style="font:400 15px/1.4 %s;color:%s">No tracked releases.</div>' % (sans, K["ink3"])])
        text.append("No tracked releases in the next 24 hours.")

    # ---- later this week --------------------------------------------------------------------------
    if week:
        section("Later this week", "High-impact releases, AEST")
        items = []
        for r in week:
            t = parse_iso(r["start"]).astimezone(AEST)
            items.append(timed(t.strftime("%a %-d %b"), _t(t), dot(r["region"]) + link(r)))
            text.append("%s  %s" % (_when(t), display_title(r)))
        card(items)

    # ---- rate odds ----------------------------------------------------------------------------------
    if decisions:
        section("Rate odds", "Next meeting for each central bank, from Kalshi prices")
        items = []
        for name, r in decisions:
            o = r.get("odds")
            t = parse_iso(r["start"])
            if o:
                segs = [(k, o[k], {"cut": K["pos"], "hold": K["hold"], "hike": K["neg"]}[k]) for k in ("cut", "hold", "hike") if o[k] > 0]
                bar = '<table role="presentation" width="100%%" cellpadding="0" cellspacing="0" style="margin:10px 0 8px"><tr>%s</tr></table>' % "".join(
                    '<td width="%d%%" style="height:6px;line-height:6px;font-size:0;background:%s;%s%s">&nbsp;</td>' % (
                        p, c, "border-radius:3px 0 0 3px;" if i == 0 else "", "border-radius:0 3px 3px 0;" if i == len(segs) - 1 else "")
                    for i, (k, p, c) in enumerate(segs))
                legend = "  ·  ".join("%s %d%%" % (k.capitalize(), o[k]) for k in ("hike", "hold", "cut"))
                ch = odds_change(o) or ""
                body = bar + '<div style="font:400 13px/1.45 %s;color:%s">%s%s</div>' % (
                    sans, K["ink3"], escape(legend), (" &nbsp; " + escape(ch)) if ch else "")
                text.append("%s %s: %s %s" % (name, _when(t, False), legend, ch))
            else:
                body = '<div style="padding-top:4px;font:400 13px/1.45 %s;color:%s">No market yet</div>' % (sans, K["ink3"])
                text.append("%s %s: no market yet" % (name, _when(t, False)))
            items.append(line(dot(r["region"]) + escape(name), escape(_when(t)), "") + body)
        card(items)

    # ---- earnings ----------------------------------------------------------------------------------
    if e_recent or e_ahead:
        cardinfo = next((c for c in earn_mod.seasons(earnings) if c.get("default")), None)
        note = ""
        if cardinfo and cardinfo["reported"] >= 5:
            note = "%s season: %d%% of %d companies beat, median surprise %s" % (
                cardinfo["key"], cardinfo["beat"], cardinfo["reported"], _signed(cardinfo["surprise"] or 0, dp=1))
        section("Earnings", note)
        items = []
        for e in e_recent:
            s = e.get("surprise")
            sub = "EPS %s vs %s estimate" % (_usd(e["eps"]), _usd(e["eps_forecast"]) if e.get("eps_forecast") else "no")
            if earn_mod.eps_growth(e) is not None:
                sub += "  ·  %s on a year ago" % _signed(earn_mod.eps_growth(e), dp=0)
            right = pill(e["move"]) if e.get("move") is not None else '<span style="font:600 15px %s;color:%s">%s</span>' % (sans, col(s), escape(_signed(s, dp=1)) if s is not None else "")
            items.append(line('<b style="font-weight:600">%s</b> <span style="color:%s">%s</span>' % (escape(e["symbol"]), K["ink3"], escape(e["name"])), right, escape(sub)))
            text.append("%s reported: %s" % (e["symbol"], sub))
        for e in e_ahead:
            t = earn_mod.start_time(e)
            est = "EPS estimate %s" % _usd(e["eps_forecast"]) if e.get("eps_forecast") else "No estimate"
            d = dt.date.fromisoformat(e["date"])
            top, subw = (_t(t), t.astimezone(AEST).strftime("%a %-d %b")) if t else (d.strftime("%a %-d %b"), "Time TBC")
            items.append(timed(top, subw, '<b style="font-weight:600">%s</b> <span style="color:%s">%s</span>' % (escape(e["symbol"]), K["ink3"], escape(e["name"])), escape(est)))
            text.append("%s reports %s, %s" % (e["symbol"], _when(t) if t else d.strftime("%a %-d %b") + " (time TBC)", est))
        card(items)

    # ---- holidays --------------------------------------------------------------------------------
    if hols:
        section("Market holidays", "Next 7 days")
        items = []
        for h in hols:
            d = dt.date.fromisoformat(h["date"])
            items.append(timed(d.strftime("%a %-d %b"), "All day" if h["kind"] == "closed" else "Early close", dot(h["region"]) + escape(hol_mod.title(h))))
            text.append("%s  %s" % (d.strftime("%a %-d %b"), hol_mod.title(h)))
        card(items)

    html = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark"><meta name="supported-color-schemes" content="dark"></head>
<body style="margin:0;padding:0;background:%(bg)s;-webkit-font-smoothing:antialiased">
<table role="presentation" width="100%%" cellpadding="0" cellspacing="0" bgcolor="%(bg)s" style="background:%(bg)s"><tr><td align="center" style="padding:28px 14px 40px">
<table role="presentation" width="100%%" cellpadding="0" cellspacing="0" style="max-width:600px">
%(body)s
<tr><td align="center" style="padding:44px 0 0"><a href="%(site)s" style="display:inline-block;padding:12px 22px;border-radius:980px;background:%(acc)s;color:#ffffff;font:600 15px %(sans)s;text-decoration:none">Open the calendar</a></td></tr>
<tr><td align="center" style="padding:18px 0 0;font:400 12px/1.6 %(sans)s;color:%(ink3)s">Times in AEST. Not investment advice.</td></tr>
</table></td></tr></table></body></html>""" % dict(K, sans=sans, body="".join(out), site=site)
    plain = "Morning briefing, %s (AEST)\n\n%s\n\nOpen the calendar: %s\n" % (day.strftime("%A %-d %B %Y"), "\n".join(text), site)
    return "Morning briefing, %s" % day.strftime("%a %-d %b"), html, plain


def send(subject, html, plain):
    user, pw = os.environ.get("GMAIL_USER"), os.environ.get("GMAIL_APP_PASSWORD")
    to = os.environ.get("BRIEFING_TO") or os.environ.get("ALERT_TO")
    if not (user and pw and to):
        raise SystemExit("GMAIL_USER, GMAIL_APP_PASSWORD and BRIEFING_TO/ALERT_TO must be set")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, "Econ Calendar <%s>" % user, to
    msg.set_content(plain)
    msg.add_alternative(html, subtype="html")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
        s.login(user, pw)
        s.send_message(msg)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build and send the daily markets briefing email.")
    ap.add_argument("--data", default="data/events.json")
    ap.add_argument("--holidays", default="data/holidays.json")
    ap.add_argument("--earnings", default="data/earnings.json")
    ap.add_argument("--dry-run", action="store_true", help="write _briefing.html and print the text; send nothing")
    args = ap.parse_args(argv)
    load_dotenv()
    now = now_utc()
    snap = snapshot()
    try:
        news = newsdigest.digest(now, snap)
    except Exception as e:  # the news is a bonus: never block the briefing
        print("news failed: %s" % e)
        news = []
    subject, html, plain = render(Store(args.data), hol_mod.load(args.holidays), earn_mod.load(args.earnings), now, snap, news)
    if args.dry_run:
        with open("_briefing.html", "w") as f:
            f.write(html)
        print(subject)
        print(plain)
        return 0
    send(subject, html, plain)
    print("sent: %s" % subject)
    return 0


if __name__ == "__main__":
    sys.exit(main())
