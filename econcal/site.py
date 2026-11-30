"""Static website + feeds, built from the events store into an output folder (GitHub Pages)."""
import datetime as dt
import hashlib
import json
import os
import shutil
from html import escape
from zoneinfo import ZoneInfo

from .catalogue import BY_ID, REGIONS
from .ics import region_feeds, single
from .markets import fmt
from .notes import surprise
from .store import local_date_of, parse_iso

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "site_src")
SYD = ZoneInfo("Australia/Sydney")
PAGE_PAST_DAYS = 400


def site_url():
    u = os.environ.get("SITE_URL", "https://oscarjwilliams1.github.io/econ-calendar/")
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
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>%(title)s</title>
<meta name="description" content="%(desc)s">
<meta name="color-scheme" content="dark">
<meta name="theme-color" content="#141518">
<link rel="icon" href="%(up)sicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="%(up)sstyle.css">
</head>
<body>
<header class="bar">
  <div class="wrap bar-in">
    <a class="brand" href="%(up)sindex.html" aria-label="Econ Calendar home">%(mark)s<span class="wm"><b>Econ</b> Calendar</span></a>
    <nav>
      <a href="%(up)sindex.html"%(cur_cal)s>Calendar</a>
      <a href="%(up)ssubscribe.html"%(cur_sub)s>Subscribe</a>
    </nav>
  </div>
</header>
<main class="wrap">
%(body)s
</main>
<footer class="wrap foot">Figures come from official statistics agencies and central banks. Summaries are written automatically from each release. Not investment advice.</footer>
<script src="%(up)sapp.js"></script>
</body>
</html>
""" % {"title": escape(title), "desc": escape(desc), "up": up, "body": body, "mark": MARK,
       "cur_cal": ' aria-current="page"' if page == "cal" else "", "cur_sub": ' aria-current="page"' if page == "sub" else ""}


def _dot(region):
    return '<span class="dot r-%s" aria-hidden="true"></span>' % region.lower()


def _impact(n):
    return '<span class="imp" title="%s impact">%s</span>' % (
        "High" if n == 3 else "Medium", "".join('<i class="on"></i>' if i < n else "<i></i>" for i in range(3)))


def _when(rec):
    t = parse_iso(rec["start"])
    syd = t.astimezone(SYD)
    return '<time class="lt" datetime="%s" data-fmt="full">%s</time>' % (
        rec["start"], escape(syd.strftime("%A %-d %B %Y, %-I:%M %p")) + " Sydney")


STATUS = {"scheduled": "Upcoming", "pending": "Released, waiting for figures", "confirmed": "Confirmed",
          "unconfirmed": "Unconfirmed", "postponed": "Postponed"}


def event_page(rec, history):
    ev = BY_ID[rec["event_id"]]
    head = rec["fields"][0]
    sur, direction = surprise(rec)
    prev = head.get("previous")
    if head.get("previous_revised") and head["previous_revised"] != prev:
        prev = "%s <small>rev. %s</small>" % (escape(prev or "n/a"), escape(head["previous_revised"]))
    else:
        prev = escape(prev or "–")
    stats = """<div class="figures">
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
        summary = "<p>We could not verify the figures for this release automatically. Check the official source.</p>"
    period = '<p class="muted">Period: %s</p>' % escape(rec["period"]) if rec.get("period") else ""
    mk = ""
    m = rec.get("markets")
    if m and m.get("rows"):
        def cell(v, unit):
            cls = "" if not isinstance(v, (int, float)) else ("pos" if v > 0 else "neg" if v < 0 else "")
            return '<td class="%s">%s</td>' % (cls, escape(fmt(v, unit)))
        rows = "".join("<tr><th>%s</th>%s%s</tr>" % (escape(r["label"]), cell(r["d5"], r["unit"]), cell(r["d60"], r["unit"]))
                       for r in m["rows"])
        mk = """<section><h2>Market reaction</h2>
<table class="grid num"><thead><tr><th></th><th>+5 min</th><th>+60 min</th></tr></thead><tbody>%s</tbody></table></section>""" % rows
    hist = ""
    past = [h for h in history if h["uid"] != rec["uid"] and h["status"] == "confirmed"][:12]
    if past:
        rows = "".join('<tr><th><a href="%s.html">%s</a></th><td>%s</td><td>%s</td><td>%s</td></tr>' % (
            h["uid"], escape(parse_iso(h["start"]).astimezone(SYD).strftime("%-d %b %Y")),
            escape(h["fields"][0].get("actual") or "–"), escape(h["fields"][0].get("forecast") or "–"),
            escape(h["fields"][0].get("previous") or "–")) for h in past)
        hist = """<section><h2>Past releases</h2>
<table class="grid num"><thead><tr><th>Date</th><th>Actual</th><th>Forecast</th><th>Previous</th></tr></thead><tbody>%s</tbody></table></section>""" % rows
    src = ""
    if rec.get("source_kind") == "news":
        src = '<p class="muted">Source: news reports (the official %s release could not be read automatically).</p>' % escape(rec.get("source_name") or "")
    elif rec.get("source_url"):
        src = '<p class="muted">Source: <a href="%s" rel="noopener">%s</a></p>' % (escape(rec["source_url"]), escape(rec.get("source_name") or rec["source_url"]))
    est = ' <span class="pill">date estimated</span>' if rec.get("time_source") == "estimate" and rec["status"] == "scheduled" else ""
    reg = REGIONS[rec["region"]]
    body = """<p class="crumb"><a href="../index.html">&larr; Calendar</a></p>
<article class="event">
  <p class="meta">%(dot)s %(region)s · %(when)s</p>
  <h1>%(title)s</h1>
  <p class="status s-%(st)s">%(status)s%(est)s</p>
  %(stats)s
  %(sur)s
  %(extra)s
  <section class="summary">%(period)s%(summary)s</section>
  %(mk)s
  %(hist)s
  %(src)s
  <div class="actions">
    <a class="btn" href="%(uid)s.ics" download>Add to Apple Calendar</a>
    <a class="btn ghost" href="%(webcal)s">Subscribe to %(cal)s</a>
  </div>
</article>""" % {
        "dot": _dot(rec["region"]), "region": escape(reg["name"]), "when": _when(rec),
        "title": escape(rec["title"]), "st": rec["status"], "status": STATUS[rec["status"]], "est": est,
        "stats": stats, "sur": '<p class="surprise">%s</p>' % escape(sur) if sur else "", "extra": extra,
        "period": period, "summary": summary, "mk": mk, "hist": hist, "src": src, "uid": rec["uid"],
        "webcal": "webcal://" + site_url().split("://", 1)[1] + reg["file"], "cal": escape(reg["cal"]),
    }
    return _shell("%s, %s" % (rec["title"], local_date_of(rec).strftime("%-d %b %Y")), body, depth=1,
                  desc=ev["why"])


def index_page():
    regions = "".join('<button class="chip on" data-region="%s" aria-pressed="true">%s%s</button>' % (
        k, _dot(k), escape(v["name"])) for k, v in REGIONS.items())
    body = """<section class="toolbar">
  <div class="week">
    <h1 id="week-label">This week</h1>
    <p class="muted" id="tz-label"></p>
  </div>
  <div class="nav-week">
    <button class="btn ghost sq" id="prev" aria-label="Previous week">&lsaquo;</button>
    <button class="btn ghost" id="today">Today</button>
    <button class="btn ghost sq" id="next" aria-label="Next week">&rsaquo;</button>
  </div>
</section>
<section class="filters" aria-label="Filters">
  <div class="chips">%s</div>
  <div class="seg" role="group" aria-label="Impact">
    <button data-impact="2" class="on" aria-pressed="true">All</button>
    <button data-impact="3" aria-pressed="false">High impact</button>
  </div>
</section>
<section id="days" aria-live="polite"><p class="muted">Loading…</p></section>""" % regions
    return _shell("Econ Calendar", body, desc="US, Australia, China, UK and euro area economic releases with results and market reaction.", page="cal")


def subscribe_page():
    rows = ""
    for k, v in REGIONS.items():
        https = site_url() + v["file"]
        rows += """<li class="sub">
  <div class="sub-name">%s%s</div>
  <div class="sub-act">
    <a class="btn" href="webcal://%s">Subscribe</a>
    <button class="btn ghost copy" data-copy="%s">Copy link</button>
  </div>
</li>""" % (_dot(k), escape(v["cal"]), escape(https.split("://", 1)[1]), escape(https))
    body = """<section class="prose">
<h1>Add to Apple Calendar</h1>
<p>Each region is a separate calendar with its own colour. Click <b>Subscribe</b> on a Mac or iPhone and Calendar opens with the link filled in. Choose iCloud as the location to sync it to every device.</p>
<ul class="subs">%s</ul>
<h2>Refresh interval</h2>
<p>Results, summaries and market moves reach each event's notes after the release. In Calendar on the Mac, select the calendar, choose <b>Get Info</b> and set <b>Auto-refresh</b> to <b>Every 15 minutes</b>.</p>
<p>Times show in your local timezone and follow daylight saving.</p>
</section>""" % rows
    return _shell("Subscribe, Econ Calendar", body, desc="Subscribe to the economic calendar in Apple Calendar.", page="sub")


def slim(rec):
    h = rec["fields"][0]
    _, direction = surprise(rec)
    return {"u": rec["uid"], "r": rec["region"], "t": rec["title"], "m": rec["impact"], "s": rec["start"],
            "st": rec["status"], "a": h.get("actual"), "f": h.get("forecast"), "p": h.get("previous"),
            "d": direction, "e": rec.get("time_source") == "estimate"}


def build(store, out_dir, now):
    """Write the whole site to out_dir. Returns a hash of the visible output."""
    if os.path.isdir(out_dir):
        shutil.rmtree(out_dir)
    os.makedirs(os.path.join(out_dir, "e"))
    for name in os.listdir(SRC):
        shutil.copy(os.path.join(SRC, name), os.path.join(out_dir, name))
    events = store.sorted()
    cutoff = now - dt.timedelta(days=PAGE_PAST_DAYS)
    by_event = {}
    for r in sorted(events, key=lambda e: e["start"], reverse=True):
        by_event.setdefault(r["event_id"], []).append(r)
    files = {}
    for r in events:
        if parse_iso(r["start"]) < cutoff:
            continue
        files["e/%s.html" % r["uid"]] = event_page(r, by_event[r["event_id"]])
        files["e/%s.ics" % r["uid"]] = single(r, page_url(r))
    files.update(region_feeds(events, page_url, now))
    files["index.html"] = index_page()
    files["subscribe.html"] = subscribe_page()
    files["events.json"] = json.dumps([slim(r) for r in events if parse_iso(r["start"]) >= cutoff],
                                      separators=(",", ":"), ensure_ascii=False)
    files[".nojekyll"] = ""
    h = hashlib.sha256()
    for name in sorted(files):
        path = os.path.join(out_dir, name)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(files[name])
        h.update(name.encode() + b"\0" + files[name].encode("utf-8"))
    for name in sorted(os.listdir(SRC)):
        with open(os.path.join(SRC, name), "rb") as f:
            h.update(name.encode() + b"\0" + f.read())
    return h.hexdigest()
