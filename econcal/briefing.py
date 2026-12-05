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


def render(store, holidays, earnings, now, snap, news=None):
    recent, ahead, week, decisions, hols, e_recent, e_ahead = gather(store, holidays, earnings, now)
    site = site_url()
    day = now.astimezone(AEST)
    font = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"
    out, text = [], []

    def h2(title):
        out.append('<tr><td style="padding:28px 0 8px;font:600 15px %s;color:%s">%s</td></tr>' % (font, C["ink"], escape(title)))
        text.append("\n" + title.upper())

    def row(cells, bold_first=True):
        tds = []
        for i, (val, color, align) in enumerate(cells):
            tds.append('<td style="padding:8px 0;border-bottom:1px solid %s;font:%s 14px %s;color:%s;text-align:%s;%s">%s</td>' % (
                C["line"], "600" if (i == 0 and bold_first) else "400", font, color, align,
                "white-space:nowrap;padding-left:12px" if i else "", val))
        return '<tr>%s</tr>' % "".join(tds)

    def table(rows):
        out.append('<tr><td><table role="presentation" width="100%%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">%s</table></td></tr>' % "".join(rows))

    def dot(region):
        return '<span style="display:inline-block;width:8px;height:8px;border-radius:4px;background:%s;margin-right:8px"></span>' % C[region]

    # overnight
    h2("Overnight markets")
    rows = []
    for label, last, ch, unit in snap:
        rows.append(row([(escape(label), C["ink"], "left"), (escape(_num(last, unit, label)), C["ink2"], "right"),
                         (escape(_chg(ch, unit)), _col(ch), "right")]))
        text.append("%-12s %10s  %s" % (label, _num(last, unit, label), _chg(ch, unit)))
    table(rows)

    for heading, para, heads, outlets in (news or []):
        h2(heading)
        if para:
            out.append('<tr><td style="padding:0 0 4px;font:400 15px/1.65 %s;color:%s">%s</td></tr>' % (font, C["ink2"], escape(para)))
            text.append(para)
            if outlets:
                out.append('<tr><td style="padding:0 0 4px;font:400 12px %s;color:%s">From %s</td></tr>' % (font, C["ink3"], escape(", ".join(outlets))))
                text.append("From " + ", ".join(outlets))
        else:  # no paragraph for this section: show the headlines instead
            out.append('<tr><td style="padding:0 0 4px;font:400 14px/1.6 %s;color:%s">%s</td></tr>' % (
                font, C["ink2"], "<br>".join("&bull; " + escape(h) for h in heads)))
            text += ["- " + h for h in heads]

    if recent:
        h2("Results, last 24 hours")
        rows = []
        for r in recent:
            f = r["fields"][0]
            s, d = surprise(r)
            col = C["pos"] if d == "up" else C["neg"] if d == "down" else C["ink"]
            val = f.get("actual") or ("pending" if r["status"] in ("pending", "scheduled") else "unconfirmed")
            detail = "forecast %s" % f["forecast"] if f.get("forecast") else ""
            link = '<a href="%se/%s.html" style="color:%s;text-decoration:none">%s</a>' % (site, r["uid"], C["ink"], escape(display_title(r)))
            rows.append(row([(dot(r["region"]) + link, C["ink"], "left"), (escape(val), col, "right"), (escape(detail), C["ink3"], "right")]))
            text.append("%s: %s %s" % (display_title(r), val, ("(" + detail + ")") if detail else ""))
            if r.get("summary"):
                first = r["summary"][0].split(". ")[0].rstrip(".") + "."
                rows.append('<tr><td colspan="3" style="padding:0 0 12px 16px;font:400 13px/1.5 %s;color:%s;border-bottom:1px solid %s">%s</td></tr>' % (
                    font, C["ink2"], C["line"], escape(first)))
                text.append("  " + first)
        table(rows)

    h2("Today, AEST")
    if ahead:
        rows = []
        for r in ahead:
            f = r["fields"][0]
            bits = []
            if f.get("forecast"):
                bits.append("f %s" % f["forecast"])
            if f.get("previous"):
                bits.append("p %s" % f["previous"])
            if r.get("odds"):
                o = r["odds"]
                k = max(("hike", "hold", "cut"), key=lambda x: o[x])
                bits.append("%s %d%%" % (k.capitalize(), o[k]))
            link = '<a href="%se/%s.html" style="color:%s;text-decoration:none">%s</a>' % (site, r["uid"], C["ink"], escape(display_title(r)))
            rows.append(row([(escape(_t(parse_iso(r["start"]))), C["ink2"], "left"), (dot(r["region"]) + link, C["ink"], "left"),
                             (escape("  ".join(bits)), C["ink3"], "right")], bold_first=False))
            text.append("%s  %s  %s" % (_t(parse_iso(r["start"])), display_title(r), "  ".join(bits)))
        table(rows)
    else:
        out.append('<tr><td style="font:400 14px %s;color:%s">No tracked releases in the next 24 hours.</td></tr>' % (font, C["ink3"]))
        text.append("No tracked releases in the next 24 hours.")

    if week:
        h2("Big releases later this week")
        rows = [row([(escape(parse_iso(r["start"]).astimezone(AEST).strftime("%a %-I:%M %p").replace("AM", "am").replace("PM", "pm")), C["ink2"], "left"),
                     (dot(r["region"]) + escape(display_title(r)), C["ink"], "left")], bold_first=False) for r in week]
        text += ["%s  %s" % (parse_iso(r["start"]).astimezone(AEST).strftime("%a %-I:%M %p").replace("AM", "am").replace("PM", "pm"),
                             display_title(r)) for r in week]
        table(rows)

    if decisions:
        h2("Rate odds, next meetings (Kalshi)")
        rows = []
        for name, r in decisions:
            o = r.get("odds")
            when = parse_iso(r["start"]).astimezone(AEST).strftime("%a %-d %b")
            if o:
                odds = "Hike %d%%  Hold %d%%  Cut %d%%" % (o["hike"], o["hold"], o["cut"])
                ch = odds_change(o) or ""
            else:
                odds, ch = "no market yet", ""
            rows.append(row([(dot(r["region"]) + escape(name), C["ink"], "left"), (escape(when), C["ink2"], "left"),
                             (escape(odds), C["ink"], "right"), (escape(ch), C["ink3"], "right")]))
            text.append("%s %s: %s %s" % (name, when, odds, ch))
        table(rows)

    if e_recent or e_ahead:
        h2("Earnings")
        card = next((c for c in earn_mod.seasons(earnings) if c.get("default")), None)
        if card and card["reported"] >= 5:
            line = "%s season: %d of %d reported, %d%% beat EPS, median surprise %+.1f%%" % (
                card["key"], card["reported"], card["total"], card["beat"], card["surprise"] or 0)
            if card.get("growth") is not None:
                line += ", median EPS growth %+.1f%% y/y" % card["growth"]
            out.append('<tr><td style="padding:0 0 8px;font:400 13px %s;color:%s">%s</td></tr>' % (font, C["ink3"], escape(line)))
            text.append(line)
        rows = []
        for e in e_recent:
            s = e.get("surprise")
            res = "EPS %s vs %s" % (_usd(e["eps"]), _usd(e["eps_forecast"]) if e.get("eps_forecast") else "n/a")
            if earn_mod.eps_growth(e) is not None:
                res += ", %+.0f%% y/y" % earn_mod.eps_growth(e)
            mv = "stock %+.1f%%" % e["move"] if e.get("move") is not None else ""
            rows.append(row([(escape(e["symbol"]), C["ink"], "left"), (escape(res), _col(s), "right"), (escape(mv), _col(e.get("move")), "right")]))
            text.append("%s reported: %s %s" % (e["symbol"], res, mv))
        for e in e_ahead:
            t = earn_mod.start_time(e)
            when = "%s AEST" % _t(t) if t else "time TBC"
            est = "EPS est. %s" % _usd(e["eps_forecast"]) if e.get("eps_forecast") else "no estimate"
            rows.append(row([(escape(e["symbol"]), C["ink"], "left"), (escape("reports %s" % when), C["ink2"], "right"),
                             (escape(est), C["ink3"], "right")]))
            text.append("%s reports %s, %s" % (e["symbol"], when, est))
        table(rows)

    if hols:
        h2("Market holidays, next 7 days")
        rows = [row([(escape(dt.date.fromisoformat(h["date"]).strftime("%a %-d %b")), C["ink2"], "left"),
                     (dot(h["region"]) + escape(hol_mod.title(h)), C["ink"], "left")], bold_first=False) for h in hols]
        text += ["%s  %s" % (h["date"], hol_mod.title(h)) for h in hols]
        table(rows)

    html = """<!doctype html><html><head><meta charset="utf-8"><meta name="color-scheme" content="dark"></head>
<body style="margin:0;padding:0;background:%(bg)s">
<table role="presentation" width="100%%" cellpadding="0" cellspacing="0" bgcolor="%(bg)s" style="background:%(bg)s"><tr><td align="center" style="padding:24px 16px">
<table role="presentation" width="100%%" cellpadding="0" cellspacing="0" style="max-width:600px">
<tr><td style="font:600 22px %(font)s;color:%(ink)s;letter-spacing:-0.02em">Markets briefing</td></tr>
<tr><td style="padding-top:4px;font:400 14px %(font)s;color:%(ink3)s">%(date)s, AEST</td></tr>
%(body)s
<tr><td style="padding:32px 0 0;font:400 12px/1.6 %(font)s;color:%(ink3)s">Full calendar: <a href="%(site)s" style="color:%(acc)s">%(site)s</a><br>News paragraphs are machine-written from the last day's published headlines and may miss detail; check the outlets named. Rate odds are Kalshi market prices. Not investment advice.</td></tr>
</table></td></tr></table></body></html>""" % dict(C, font=font, date=escape(day.strftime("%A %-d %B %Y")), body="".join(out), site=site)
    plain = "Markets briefing, %s (AEST)\n%s\n\nFull calendar: %s\n" % (day.strftime("%A %-d %B %Y"), "\n".join(text), site)
    return "Markets briefing, %s" % day.strftime("%a %-d %b"), html, plain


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
