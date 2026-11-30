#!/usr/bin/env python3
"""Econ Calendar: one pass of the pipeline.

  schedule (weekly)  -> official release calendars into data/events.json
  forecasts (hourly) -> this week's forecasts / previous / exact times
  resolve            -> after each release: actual + written summary from the official source
  markets            -> +5 / +60 minute market reaction (Yahoo Finance 1-min prices)
  build              -> website + 5 Apple Calendar feeds into the output folder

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

from . import forecasts, markets, resolve, schedule, site
from .catalogue import BY_ID
from .store import UTC, Store, iso, local_start, now_utc, parse_iso

SCHEDULE_EVERY = dt.timedelta(days=7)
FEED_EVERY = dt.timedelta(minutes=55)
MARKET_AFTER = dt.timedelta(minutes=65)
MARKET_MAX_AGE = dt.timedelta(days=25)
ALERT_AFTER = 3


def log(msg):
    print(msg, flush=True)


def _stale(meta, key, every, now):
    return not meta.get(key) or now - parse_iso(meta[key]) >= every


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
    msg["Subject"] = "Econ Calendar: %d runs in a row have failed" % ALERT_AFTER
    msg["From"], msg["To"] = user, to
    msg.set_content("The Econ Calendar job has failed %d times in a row. Calendar feeds still work but may be "
                    "missing new results.\n\nLatest errors:\n\n%s\n" % (ALERT_AFTER, "\n\n".join(errors)[:6000]))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
        s.login(user, pw)
        s.send_message(msg)
    log("ALERT email sent")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run one pass of the Econ Calendar pipeline.")
    ap.add_argument("--data", default="data/events.json", help="events store (JSON)")
    ap.add_argument("--out", default="_site", help="folder to write the website + feeds into")
    ap.add_argument("--force-schedule", action="store_true", help="refresh official release dates now")
    ap.add_argument("--skip-schedule", action="store_true", help="never refresh release dates this run")
    ap.add_argument("--no-resolve", action="store_true", help="skip fetching results (no Gemini calls)")
    ap.add_argument("--no-markets", action="store_true", help="skip market reaction")
    ap.add_argument("--seed", default="", help="comma list of event_id:YYYY-MM-DD to add (for backfill tests)")
    ap.add_argument("--max-calls", type=int, default=25, help="cap on releases resolved per run")
    args = ap.parse_args(argv)

    load_dotenv()
    now = now_utc()
    store = Store(args.data)
    errors = []

    def stage(name, fn):
        try:
            res = fn()
            log("%-10s %s" % (name, res))
        except Exception:  # record and carry on: one broken source must not stop the feeds
            tb = traceback.format_exc()
            errors.append("[%s]\n%s" % (name, tb))
            log("%-10s FAILED\n%s" % (name, tb))

    if args.seed:
        seed(store, args.seed)
    if not args.skip_schedule and (args.force_schedule or _stale(store.meta, "schedule_refreshed", SCHEDULE_EVERY, now)):
        stage("schedule", lambda: schedule.refresh(store, log))
    if _stale(store.meta, "feed_checked", FEED_EVERY, now):
        stage("forecasts", lambda: forecasts.apply_feed(store, forecasts.fetch_feed()))
    if not args.no_resolve:
        stage("resolve", lambda: resolve.run(store, now, log, args.max_calls, backfill=bool(args.seed)))
    if not args.no_markets:
        stage("markets", lambda: run_markets(store, now))

    site_hash = None
    try:
        site_hash = site.build(store, args.out, now)
    except Exception:
        errors.append("[build]\n%s" % traceback.format_exc())
        log("build FAILED\n%s" % errors[-1])

    changed = bool(site_hash) and site_hash != store.meta.get("site_hash")
    if site_hash:
        store.meta["site_hash"] = site_hash
    store.meta["failures"] = (store.meta.get("failures", 0) + 1) if errors else 0
    store.meta["last_run"] = iso(now)
    if store.meta["failures"] == ALERT_AFTER:
        try:
            send_alert(errors)
        except (smtplib.SMTPException, OSError) as e:
            log("ALERT email failed: %s" % e)
    store.save()

    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write("changed=%s\n" % ("true" if changed else "false"))
    log("site %s · %d events · failures in a row: %d" % ("changed" if changed else "unchanged",
                                                         len(store.events), store.meta["failures"]))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
