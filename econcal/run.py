#!/usr/bin/env python3
"""Econ Calendar: one pass of the pipeline.

  schedule  (weekly)    official release calendars -> data/events.json
  forecasts (hourly)    this week's forecasts / previous / exact times
  resolve   (each run)  after each release: actual + written summary from the official source
  markets   (each run)  +5 / +60 minute market reaction (Yahoo Finance 1-min prices)
  odds      (6-hourly)  Kalshi cut / hold / hike odds for upcoming rate decisions
  holidays  (weekly)    exchange closures -> data/holidays.json
  earnings  (daily, recent days every 2 h) large US earnings -> data/earnings.json
  build                 website + Apple Calendar feeds into the output folder

A failing stage is logged and counted (one alert email after 3 failed runs in a row) but never
stops the site and feeds from being rebuilt and published.

Example:
  python3 -m econcal.run                      # normal 15-minute run
  python3 -m econcal.run --force-schedule     # also refresh release dates now
  python3 -m econcal.run --seed uk_cpi:2026-11-18,us_retail:2026-11-17   # add past releases to test
"""
import argparse
import datetime as dt
import os
import smtplib
import sys
import traceback
from email.message import EmailMessage

try:
    from dotenv import load_dotenv
except ImportError:  # CI installs only what it needs; secrets come from the environment there
    def load_dotenv(*a, **k):
        return False

from . import earnings, forecasts, holidays, markets, odds, resolve, schedule, site
from .catalogue import BY_ID
from .notes import AEST
from .store import UTC, Store, iso, local_start, now_utc, parse_iso

EVERY = {"schedule_refreshed": dt.timedelta(days=7), "feed_checked": dt.timedelta(minutes=55),
         "odds_checked": dt.timedelta(hours=6), "holidays_checked": dt.timedelta(days=7),
         "earnings_full": dt.timedelta(hours=20), "earnings_quick": dt.timedelta(hours=2)}
MARKET_AFTER = dt.timedelta(minutes=65)
MARKET_MAX_AGE = dt.timedelta(days=25)
ALERT_AFTER = 3


def log(msg):
    print(msg, flush=True)


def _stale(meta, key, now):
    return not meta.get(key) or now - parse_iso(meta[key]) >= EVERY[key]


def run_markets(store, now):
    n = 0
    for rec in store.sorted():
        if rec.get("markets") or rec["status"] not in ("pending", "confirmed", "unconfirmed"):
            continue
        start = parse_iso(rec["start"])
        if not (start + MARKET_AFTER <= now <= start + MARKET_MAX_AGE):
            continue
        rows, errors = markets.reaction(rec["region"], start)
        if errors == len(rows):
            log("  markets %s: price source unavailable, will retry" % rec["uid"])
            continue
        rec["markets"] = {"rows": rows, "computed": iso(now)}
        store.touch(rec)
        n += 1
    return n


def carry_previous(store):
    """Upcoming releases with no 'previous' take the last confirmed actual of the same event
    (the weekly feed only covers the current week, and policy rates have no forecast feed)."""
    last = {}
    for rec in store.sorted():
        if rec["status"] == "confirmed":
            last[rec["event_id"]] = rec
        elif rec["status"] in ("scheduled", "pending") and rec["event_id"] in last:
            src = last[rec["event_id"]]["fields"]
            for f, g in zip(rec["fields"], src):
                if not f.get("previous") and g.get("actual"):
                    f["previous"] = g["actual"]
                    store.touch(rec)
    return "ok"


def seed(store, spec):
    for item in filter(None, (s.strip() for s in spec.split(","))):
        eid, day = item.split(":")
        if eid not in BY_ID:
            raise SystemExit("unknown event id %r" % eid)
        store.upsert_schedule(eid, local_start(eid, dt.date.fromisoformat(day)).astimezone(UTC), "calendar")


def send_alert(errors):
    user, pw, to = os.environ.get("GMAIL_USER"), os.environ.get("GMAIL_APP_PASSWORD"), os.environ.get("ALERT_TO")
    if not (user and pw and to):
        log("ALERT not sent: GMAIL_USER / GMAIL_APP_PASSWORD / ALERT_TO not set")
        return
    msg = EmailMessage()
    msg["Subject"] = "Econ Calendar: %d runs in a row had a failing step" % ALERT_AFTER
    msg["From"], msg["To"] = user, to
    msg.set_content("The Econ Calendar job has had a failing step %d runs in a row. The site and calendar feeds "
                    "are still being published, but some data may be missing.\n\nLatest errors:\n\n%s\n"
                    % (ALERT_AFTER, "\n\n".join(errors)[:6000]))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
        s.login(user, pw)
        s.send_message(msg)
    log("ALERT email sent")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run one pass of the Econ Calendar pipeline.")
    ap.add_argument("--data", default="data/events.json", help="events store (JSON)")
    ap.add_argument("--holidays", default="data/holidays.json", help="market holidays (JSON)")
    ap.add_argument("--earnings", default="data/earnings.json", help="earnings store (JSON)")
    ap.add_argument("--out", default="_site", help="folder inside the repo to write the website + feeds into")
    ap.add_argument("--force-schedule", action="store_true", help="refresh official release dates now")
    ap.add_argument("--skip-schedule", action="store_true", help="never refresh release dates this run")
    ap.add_argument("--no-resolve", action="store_true", help="skip fetching results (no Gemini calls)")
    ap.add_argument("--no-markets", action="store_true", help="skip market reaction")
    ap.add_argument("--offline", action="store_true", help="only rebuild the site from stored data")
    ap.add_argument("--seed", default="", help="comma list of event_id:YYYY-MM-DD to add (for backfill tests)")
    ap.add_argument("--max-calls", type=int, default=25, help="cap on releases resolved per run")
    args = ap.parse_args(argv)

    load_dotenv()
    now = now_utc()
    store = Store(args.data)
    meta = store.meta
    errors = []

    def stage(name, fn):
        try:
            res = fn()
            log("%-10s %s" % (name, res))
            return res
        except Exception:  # record and carry on: one broken source must not stop the feeds
            tb = traceback.format_exc()
            errors.append("[%s]\n%s" % (name, tb))
            log("%-10s FAILED\n%s" % (name, tb))
            return None

    if args.seed:
        seed(store, args.seed)
    if not args.offline:
        if not args.skip_schedule and (args.force_schedule or _stale(meta, "schedule_refreshed", now)):
            rep = stage("schedule", lambda: schedule.refresh(store, log))
            bad = {k: v for k, v in (rep or {}).items() if isinstance(v, str) and v.startswith("error")}
            parsed_empty = [k for k in ("bls", "census", "next-release") if (rep or {}).get(k) == 0]
            if bad or parsed_empty:
                errors.append("[schedule sources]\nfailed: %s\nreturned nothing: %s" % (bad, parsed_empty))
        if _stale(meta, "feed_checked", now):
            stage("forecasts", lambda: forecasts.apply_feed(store, forecasts.fetch_feed()))
        if not args.no_resolve:
            stage("resolve", lambda: resolve.run(store, now, log, args.max_calls, backfill=bool(args.seed)))
        if not args.no_markets:
            stage("markets", lambda: run_markets(store, now))
        if _stale(meta, "odds_checked", now):
            stage("odds", lambda: odds.update(store, log))
        if _stale(meta, "holidays_checked", now):
            def hol():
                meta["holidays_checked"] = iso(now)  # stamped first: a crash waits a week, not 15 minutes
                rows = holidays.build(now.astimezone(AEST).date(), log, previous=holidays.load(args.holidays))
                holidays.save(args.holidays, rows)
                return len(rows)
            stage("holidays", hol)
        full = _stale(meta, "earnings_full", now)
        if full or _stale(meta, "earnings_quick", now):
            def ern():
                meta["earnings_quick"] = iso(now)  # stamped first so a crash can't make every run rescan
                if full:
                    meta["earnings_full"] = iso(now)
                n = earnings.update(args.earnings, now.astimezone(AEST).date(), log, full=full, now=now)
                return "%d changed (%s scan)" % (n, "full" if full else "recent")
            stage("earnings", ern)

    stage("previous", lambda: carry_previous(store))
    site_hash = None
    build_failed = False
    try:
        site_hash = site.build(store, args.out, now, holidays.load(args.holidays), earnings.load(args.earnings))
    except Exception:
        build_failed = True
        errors.append("[build]\n%s" % traceback.format_exc())
        log("build FAILED\n%s" % errors[-1])

    changed = bool(site_hash) and site_hash != meta.get("site_hash")
    if site_hash:
        meta["site_hash"] = site_hash
    meta.pop("last_run", None)  # was committed every run for no reason
    meta["failures"] = (meta.get("failures", 0) + 1) if errors else 0
    if meta["failures"] == ALERT_AFTER:
        try:
            send_alert(errors)
        except (smtplib.SMTPException, OSError) as e:
            log("ALERT email failed: %s" % e)
    store.save()

    summary = "site %s, %d events, %d failing steps, failures in a row: %d" % (
        "changed" if changed else "unchanged", len(store.events), len(errors), meta["failures"])
    for var, text in (("GITHUB_OUTPUT", "changed=%s\n" % ("true" if changed else "false")),
                      ("GITHUB_STEP_SUMMARY", summary + "\n")):
        path = os.environ.get(var)
        if path:
            with open(path, "a") as f:
                f.write(text)
    log(summary)
    return 1 if build_failed else 0


if __name__ == "__main__":
    sys.exit(main())
