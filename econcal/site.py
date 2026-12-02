"""Static website + feeds, built from the stores into an output folder (GitHub Pages). All times AEST."""
import datetime as dt
import hashlib
import json
import os
import shutil
import traceback
from html import escape

from . import earnings as earn_mod
from .catalogue import BY_ID, REGIONS
from .ics import EXTRA_FEEDS, earnings_feed, holidays_feed, region_feeds, single
from .markets import fmt
from .notes import AEST, display_title, odds_change, period_label, surprise
from .store import local_date_of, parse_iso

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "site_src")
PAGE_PAST_DAYS = 400
DECISIONS = [("us_fed_rate", "Fed"), ("au_rba", "RBA"), ("uk_boe", "BoE"), ("ea_ecb", "ECB")]


def site_url():
    u = os.environ.get("SITE_URL") or "https://oscarjwilliams1.github.io/econ-calendar/"
    return u if u.endswith("/") else u + "/"


def page_url(rec):
    return site_url() + "e/%s.html" % rec["uid"]


# The mark: a calendar page with a release line crossing it, ending in the moment a number lands.
MARK = ('<svg class="mark" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke-linecap="round" stroke-linejoin="round">'
        '<rect x="3" y="4.5" width="18" height="16.5" rx="4.5" stroke="currentColor" stroke-width="1.5"/>'
        '<path d="M8 2.75v3.5M16 2.75v3.5" stroke="currentColor" stroke-width="1.5"/>'
        '<path class="acc" d="M6.75 17.25l3.5-3.75 3 2.25 3.25-4.25" stroke-width="1.75"/>'
        '<circle class="acc-dot" cx="16.5" cy="11.5" r="1.75"/>'
        '</svg>')


def _shell(title, body, depth=0, desc="", page=""):
    up = "../" * depth
    nav = "".join('<a href="%s%s"%s>%s</a>' % (up, href, ' aria-current="page"' if page == key else "", label)
                  for key, href, label in (("cal", "index.html", "Calendar"), ("earn", "earnings.html", "Earnings"),
                                           ("sub", "subscribe.html", "Subscribe")))
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>%(title)s</title>
<meta name="description" content="%(desc)s">
<meta name="color-scheme" content="dark">
<meta name="theme-color" content="#141518">
<meta name="apple-mobile-web-app-title" content="Econ Calendar">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<link rel="icon" href="%(up)sicon.svg" type="image/svg+xml">
<link rel="icon" href="%(up)sicon-192.png" type="image/png" sizes="192x192">
<link rel="apple-touch-icon" href="%(up)sapple-touch-icon.png">
<link rel="manifest" href="%(up)smanifest.webmanifest">
<link rel="stylesheet" href="%(up)sstyle.css">
</head>
<body>
<header class="bar">
  <div class="wrap bar-in">
    <a class="brand" href="%(up)sindex.html" aria-label="Econ Calendar home">%(mark)s<span class="wm"><b>Econ</b><span class="wm2"> Calendar</span></span></a>
    <nav>%(nav)s</nav>
  </div>
</header>
<main class="wrap">
%(body)s
</main>
<footer class="wrap foot">Figures come from official statistics agencies and central banks. Summaries are written automatically from each release. Rate odds are Kalshi market prices. Times are AEST (Brisbane). Not investment advice.</footer>
<script src="%(up)sapp.js"></script>
</body>
</html>
""" % {"title": escape(title), "desc": escape(desc), "up": up, "body": body, "mark": MARK, "nav": nav}


def _dot(region):
    return '<span class="dot r-%s" aria-hidden="true"></span>' % region.lower()


def _aest_long(rec):
    t = parse_iso(rec["start"]).astimezone(AEST)
    return "%s, %s AEST" % (t.strftime("%A %-d %B %Y"), t.strftime("%-I:%M %p").lower())


STATUS = {"scheduled": "Upcoming", "pending": "Released, waiting for figures", "confirmed": "Released",
          "unconfirmed": "Unconfirmed", "postponed": "Postponed"}


def odds_block(o, released):
    if not o:
        return ""
    seg = "".join('<span class="o-%s" style="width:%d%%"></span>' % (k, max(o[k], 0)) for k in ("cut", "hold", "hike"))
    legend = "".join('<li><i class="o-%s"></i>%s <b>%d%%</b></li>' % (k, k.capitalize(), o[k]) for k in ("hike", "hold", "cut"))
    ch = odds_change(o)
    asof = dt.date.fromisoformat(o["as_of"]).strftime("%-d %b")
    return """<section class="odds"><h2>Rate odds</h2>
<div class="obar" role="img" aria-label="Hike %d%%, hold %d%%, cut %d%%">%s</div>
<ul class="olegend">%s</ul>
<p class="muted small">%s Kalshi market prices, %s.%s</p></section>""" % (
        o["hike"], o["hold"], o["cut"], seg, legend, "Last prices before the decision." if released else "",
        asof, " " + escape(ch) + "." if ch else "")


def markets_block(m):
    if not (m and m.get("rows")):
        return ""

    def val(v, unit):
        cls = "" if not isinstance(v, (int, float)) else ("pos" if v > 0 else "neg" if v < 0 else "")
        return '<span class="%s">%s</span>' % (cls, escape(fmt(v, unit)))
    tiles = "".join('<li><span class="ml">%s</span><span class="mv">%s</span><span class="mv2">%s</span></li>' % (
        escape(r["label"]), val(r["d60"], r["unit"]), val(r["d5"], r["unit"])) for r in m["rows"])
    return """<section><h2>Market reaction</h2>
<ul class="mtiles">%s</ul>
<p class="muted small">One hour after the release; the smaller figure is the first five minutes.</p></section>""" % tiles


def event_page(rec, history):
    ev = BY_ID[rec["event_id"]]
    head = rec["fields"][0]
    sur, direction = surprise(rec)
    prev = head.get("previous")
    if head.get("previous_revised") and head["previous_revised"] != prev:
        prev = "%s <small>rev. %s</small>" % (escape(prev or "n/a"), escape(head["previous_revised"]))
    else:
        prev = escape(prev or "–")
    released = rec["status"] in ("confirmed", "unconfirmed")
    figures = ""
    if ev["kind"] != "text":
        figures = """<div class="figures">
  <div class="fig main"><span>Actual</span><b class="%s">%s</b></div>
  <div class="fig"><span>Forecast</span><b>%s</b></div>
  <div class="fig"><span>Previous</span><b>%s</b></div>
</div>""" % ("v-" + direction if direction else "", escape(head.get("actual") or "–"),
             escape(head.get("forecast") or "–"), prev)
    extra = ""
    others = rec["fields"][1:]
    if others and any(f.get("actual") or f.get("forecast") for f in others):
        rows = "".join("<tr><th>%s</th><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            escape(f["label"]), escape(f.get("actual") or "–"), escape(f.get("forecast") or "–"),
            escape(f.get("previous_revised") or f.get("previous") or "–")) for f in others)
        extra = '<table class="grid"><thead><tr><th></th><th>Actual</th><th>Forecast</th><th>Previous</th></tr></thead><tbody>%s</tbody></table>' % rows
    if rec.get("summary"):
        summary = "".join("<p>%s</p>" % escape(p) for p in rec["summary"])
    elif rec["status"] in ("scheduled", "pending"):
        summary = "<p>%s</p>" % escape(ev["why"])
    else:
        summary = "<p>The figures could not be confirmed automatically. Check the official release.</p>"
    hist = ""
    past = [h for h in history if h["uid"] != rec["uid"] and h["status"] == "confirmed" and ev["kind"] != "text"][:12]
    if past:
        rows = "".join('<tr><th><a href="%s.html">%s</a></th><td>%s</td><td>%s</td><td>%s</td></tr>' % (
            h["uid"], escape(period_label(h, long=True) or local_date_of(h).strftime("%-d %b %Y")),
            escape(h["fields"][0].get("actual") or "–"), escape(h["fields"][0].get("forecast") or "–"),
            escape(h["fields"][0].get("previous") or "–")) for h in past)
        hist = """<section><h2>Past releases</h2>
<table class="grid"><thead><tr><th>Period</th><th>Actual</th><th>Forecast</th><th>Previous</th></tr></thead><tbody>%s</tbody></table></section>""" % rows
    src = ""
    if rec.get("source_kind") == "news":
        src = '<p class="muted">Source: news reports (the official %s release could not be read automatically).</p>' % escape(rec.get("source_name") or "")
    elif rec.get("source_url"):
        src = '<p class="muted">Source: <a href="%s" rel="noopener">%s</a></p>' % (escape(rec["source_url"]), escape(rec.get("source_name") or rec["source_url"]))
    est = ' <span class="pill">date estimated</span>' if rec.get("time_source") == "estimate" and rec["status"] == "scheduled" else ""
    per = period_label(rec, long=True)
    reg = REGIONS[rec["region"]]
    body = """<p class="crumb"><a href="../index.html">&larr; Calendar</a></p>
<article class="event">
  <p class="meta">%(dot)s %(region)s<span class="sep"></span>%(when)s</p>
  <h1>%(title)s</h1>
  <p class="status s-%(st)s">%(status)s%(per)s%(est)s</p>
  %(figures)s
  %(sur)s
  %(extra)s
  <section class="summary">%(summary)s</section>
  %(odds)s
  %(mk)s
  %(hist)s
  %(src)s
  <div class="actions">
    <a class="btn" href="%(uid)s.ics" download>Add to Apple Calendar</a>
    <a class="btn ghost" href="%(webcal)s">Subscribe to %(cal)s</a>
  </div>
</article>""" % {
        "dot": _dot(rec["region"]), "region": escape(reg["name"]), "when": escape(_aest_long(rec)),
        "title": escape(rec["title"]), "st": rec["status"], "status": STATUS[rec["status"]],
        "per": ", covers %s" % escape(per) if per else "", "est": est, "figures": figures,
        "sur": '<p class="surprise">%s</p>' % escape(sur) if sur else "", "extra": extra, "summary": summary,
        "odds": odds_block(rec.get("odds"), released), "mk": markets_block(rec.get("markets")), "hist": hist,
        "src": src, "uid": rec["uid"], "webcal": "webcal://" + site_url().split("://", 1)[1] + reg["file"],
        "cal": escape(reg["cal"]),
    }
    return _shell("%s, %s" % (display_title(rec), local_date_of(rec).strftime("%-d %b %Y")), body, depth=1, desc=ev["why"])


def next_decisions(events, now):
    items = []
    for eid, name in DECISIONS:
        nxt = next((r for r in events if r["event_id"] == eid and r["status"] in ("scheduled", "pending")
                    and parse_iso(r["start"]) >= now - dt.timedelta(hours=2)), None)
        if not nxt:
            continue
        t = parse_iso(nxt["start"]).astimezone(AEST)
        o = nxt.get("odds")
        if o:
            k = max(("hike", "hold", "cut"), key=lambda x: o[x])
            odds = '<span class="dlead o-t-%s">%s %d%%</span>' % (k, k.capitalize(), o[k])
        else:
            odds = '<span class="muted">No market yet</span>'
        items.append('<li><a href="e/%s.html">%s<b>%s</b><span class="muted">%s</span>%s</a></li>' % (
            nxt["uid"], _dot(nxt["region"]), name, escape(t.strftime("%a %-d %b")), odds))
    if not items:
        return ""
    return '<section class="decisions" aria-label="Next rate decisions"><ul>%s</ul></section>' % "".join(items)


def index_page(events, now):
    regions = "".join('<button class="chip on" data-region="%s" aria-pressed="true">%s%s</button>' % (
        k, _dot(k), escape(v["name"])) for k, v in REGIONS.items())
    body = """<section class="toolbar">
  <div class="week">
    <h1 id="week-label">This week</h1>
    <p class="muted">Times in AEST</p>
  </div>
  <div class="nav-week">
    <button class="btn ghost sq" id="prev" aria-label="Previous week">&lsaquo;</button>
    <button class="btn ghost" id="today">Today</button>
    <button class="btn ghost sq" id="next" aria-label="Next week">&rsaquo;</button>
  </div>
</section>
%s
<section class="filters" aria-label="Filters">
  <div class="chips">%s<button class="chip on" data-region="HOL" aria-pressed="true">Holidays</button></div>
  <div class="seg" role="group" aria-label="Impact">
    <button data-impact="2" class="on" aria-pressed="true">All</button>
    <button data-impact="3" aria-pressed="false">High impact</button>
  </div>
</section>
<section id="days" aria-live="polite"><p class="muted">Loading…</p></section>""" % (next_decisions(events, now), regions)
    return _shell("Econ Calendar", body, desc="US, Australia, China, UK and euro area economic releases with results, rate odds and market reaction.", page="cal")


def earnings_page():
    body = """<section id="season" class="season" aria-label="Earnings season scorecard"></section>
<section class="toolbar">
  <div class="week">
    <h1 id="week-label">This week</h1>
    <p class="muted">US-listed companies worth US$75B or more, plus a watch list. Times in AEST</p>
  </div>
  <div class="nav-week">
    <button class="btn ghost sq" id="prev" aria-label="Previous week">&lsaquo;</button>
    <button class="btn ghost" id="today">Today</button>
    <button class="btn ghost sq" id="next" aria-label="Next week">&rsaquo;</button>
  </div>
</section>
<section id="earn" aria-live="polite" data-earnings="1"><p class="muted">Loading…</p></section>"""
    return _shell("Earnings, Econ Calendar", body, desc="Earnings season scorecard and big US-listed company reports: estimates, results, growth, beat record and the stock's move.", page="earn")


def subscribe_page():
    cals = [(k, v["cal"], v["file"]) for k, v in REGIONS.items()] + [
        (None, EXTRA_FEEDS["holidays"][0], EXTRA_FEEDS["holidays"][1]), (None, EXTRA_FEEDS["earnings"][0], EXTRA_FEEDS["earnings"][1])]
    rows = ""
    for k, name, fname in cals:
        https = site_url() + fname
        rows += """<li class="sub">
  <div class="sub-name">%s%s</div>
  <div class="sub-act">
    <a class="btn" href="webcal://%s">Subscribe</a>
    <button class="btn ghost copy" data-copy="%s">Copy link</button>
  </div>
</li>""" % (_dot(k) if k else '<span class="dot r-none" aria-hidden="true"></span>', escape(name),
            escape(https.split("://", 1)[1]), escape(https))
    body = """<section class="prose">
<h1>Add to Apple Calendar</h1>
<p>Each calendar is separate, with its own colour. Click <b>Subscribe</b> on a Mac or iPhone and Calendar opens with the link filled in. Choose iCloud as the location to sync it to every device.</p>
<ul class="subs">%s</ul>
<h2>Alerts on your iPhone</h2>
<p>Every event alerts at the moment it happens: the release time, the decision, the earnings report. All-day events (market holidays, and earnings with no confirmed time) alert at 9 am that day. Apple hides alerts from subscribed calendars until you allow them, once per calendar:</p>
<p><b>On the Mac</b> (calendars subscribed to iCloud): in Calendar, right-click the calendar, choose <b>Get Info</b> and untick <b>Remove: Alerts</b>. It reaches your iPhone through iCloud.</p>
<p><b>On the iPhone</b> (calendars added on the phone): Settings, Apps, Calendar, Calendar Accounts, Subscribed Calendars, tap the calendar and turn off <b>Remove Alarms</b>.</p>
<p>Too many? Turn alerts back off for just that calendar the same way, for example Earnings, and keep them for the rest.</p>
<h2>Refresh interval</h2>
<p>Results, summaries, rate odds and market moves reach each event's notes after the release. In Calendar on the Mac, select the calendar, choose <b>Get Info</b> and set <b>Auto-refresh</b>. Every 5 or 15 minutes both work; the feeds update every 15 minutes.</p>
<h2>Keep this page handy</h2>
<p>In Chrome, press <b>Cmd D</b> to bookmark it, or open the menu and choose <b>Cast, save and share</b>, then <b>Install page as app</b> to give it its own window and Dock icon. On iPhone, tap Share, then <b>Add to Home Screen</b>.</p>
</section>""" % rows
    return _shell("Subscribe, Econ Calendar", body, desc="Subscribe to the economic calendar in Apple Calendar.", page="sub")


def slim(rec):
    h = rec["fields"][0]
    _, direction = surprise(rec)
    o = rec.get("odds")
    lead = None
    if o:
        k = max(("hike", "hold", "cut"), key=lambda x: o[x])
        lead = [k, o[k]]
    return {"u": rec["uid"], "r": rec["region"], "t": rec["title"], "p": period_label(rec), "m": rec["impact"],
            "s": rec["start"], "st": rec["status"], "a": h.get("actual"), "f": h.get("forecast"),
            "pv": h.get("previous"), "d": direction, "e": rec.get("time_source") == "estimate", "o": lead}


def slim_holiday(h):
    from .holidays import title
    return {"k": "hol", "u": h["uid"], "r": h["region"], "t": title(h), "date": h["date"], "m": 3,
            "n": h["name"], "kind": h["kind"]}


def slim_earning(e):
    from .earnings import eps_growth, rev_growth, season_of, start_time
    t = start_time(e)
    hist = [[h["q"], h["sur"]] for h in (e.get("history") or []) if h.get("sur") is not None]
    out = {"u": e["uid"], "sym": e["symbol"], "name": e["name"], "date": e["date"], "time": e["time"],
           "s": t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None,
           "est": e.get("eps_forecast"), "eps": e.get("eps"), "sur": e.get("surprise"), "mv": e.get("move"),
           "cap": round((e.get("market_cap") or 0) / 1e9), "fq": e.get("fiscal_q"), "sn": season_of(e.get("fiscal_q")),
           "sec": e.get("sector") or None, "ind": e.get("industry") or None, "n": e.get("n_ests"),
           "lo": e.get("eps_low"), "hi": e.get("eps_high"), "up": e.get("rev_up"), "dn": e.get("rev_down"),
           "ly": e.get("last_year_eps"), "g": eps_growth(e), "rev": e.get("revenue"), "rg": rev_growth(e), "h": hist}
    return {k: v for k, v in out.items() if v not in (None, [], "")}


def build(store, out_dir, now, holidays=None, earnings=None):
    """Write the whole site to out_dir. Returns a hash of the visible output."""
    out_abs = os.path.abspath(out_dir)
    if os.path.dirname(out_abs) != ROOT or out_abs == ROOT:
        raise ValueError("refusing to build into %s: use a folder directly inside the repo" % out_abs)
    if os.path.isdir(out_abs):
        shutil.rmtree(out_abs)
    os.makedirs(os.path.join(out_abs, "e"))
    for name in os.listdir(SRC):
        shutil.copy(os.path.join(SRC, name), os.path.join(out_abs, name))
    holidays = holidays or []
    earnings = earnings or {}
    events = store.sorted()
    cutoff = now - dt.timedelta(days=PAGE_PAST_DAYS)
    by_event = {}
    for r in sorted(events, key=lambda e: e["start"], reverse=True):
        by_event.setdefault(r["event_id"], []).append(r)
    stamp = max([r["updated"] for r in events] + ["2026-12-01T00:00:00Z"])
    files = {}
    for r in events:
        if parse_iso(r["start"]) < cutoff:
            continue
        files["e/%s.html" % r["uid"]] = event_page(r, by_event[r["event_id"]])
        files["e/%s.ics" % r["uid"]] = single(r, page_url(r))
    files.update(region_feeds(events, page_url, now))
    files.update(holidays_feed(holidays, "2026-12-01T00:00:00Z", site_url()))
    try:  # bad earnings data must never stop the economic calendar from publishing
        files.update(earnings_feed(earnings, site_url()))
        earnings_json = json.dumps({"seasons": earn_mod.seasons(earnings),
                                    "rows": sorted((slim_earning(e) for e in earnings.values()), key=lambda x: (x["date"], -x["cap"]))},
                                   separators=(",", ":"), ensure_ascii=False)
    except Exception:
        traceback.print_exc()
        files.update(earnings_feed({}, site_url()))
        earnings_json = json.dumps({"seasons": [], "rows": []})
    files["index.html"] = index_page(events, now)
    files["earnings.html"] = earnings_page()
    files["subscribe.html"] = subscribe_page()
    files["events.json"] = json.dumps([slim(r) for r in events if parse_iso(r["start"]) >= cutoff] +
                                      [slim_holiday(h) for h in holidays], separators=(",", ":"), ensure_ascii=False)
    files["earnings.json"] = earnings_json
    files[".nojekyll"] = ""
    h = hashlib.sha256()
    for name in sorted(files):
        with open(os.path.join(out_abs, name), "w", encoding="utf-8", newline="") as f:
            f.write(files[name])
        h.update(name.encode() + b"\0" + files[name].encode("utf-8"))
    for name in sorted(os.listdir(SRC)):
        with open(os.path.join(SRC, name), "rb") as f:
            h.update(name.encode() + b"\0" + f.read())
    return h.hexdigest()
