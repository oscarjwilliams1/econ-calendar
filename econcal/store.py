"""The events store (data/events.json) and the rules for changing it.

Event record:
  uid, event_id, region, title, impact, start (UTC ISO "YYYY-MM-DDTHH:MM:SSZ"),
  time_source ("feed" | "calendar" | "default"), status ("scheduled" | "pending" |
  "confirmed" | "unconfirmed" | "postponed"), fields [{label, forecast, previous,
  actual, previous_revised}], period, summary [paragraphs], source_name, source_url,
  markets {rows:[{label, d5, d60, unit}], computed}, attempts, last_attempt, doc_hash,
  updated (UTC ISO; only bumped when something visible changes)
"""
import datetime as dt
import json
import os
from zoneinfo import ZoneInfo

from .catalogue import BY_ID, event_tz

UTC = dt.timezone.utc


def now_utc():
    return dt.datetime.now(UTC).replace(microsecond=0)


def iso(t):
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def make_uid(event_id, local_date):
    return "%s-%s" % (event_id, local_date.strftime("%Y%m%d"))


def local_start(event_id, local_date, hhmm=None):
    ev = BY_ID[event_id]
    h, m = (hhmm or ev["time"]).split(":")
    return dt.datetime(local_date.year, local_date.month, local_date.day, int(h), int(m),
                       tzinfo=ZoneInfo(event_tz(ev)))


def local_date_of(rec):
    return parse_iso(rec["start"]).astimezone(ZoneInfo(event_tz(BY_ID[rec["event_id"]]))).date()


def new_record(event_id, start_utc, time_source):
    ev = BY_ID[event_id]
    ld = start_utc.astimezone(ZoneInfo(event_tz(ev))).date()
    return {
        "uid": make_uid(event_id, ld), "event_id": event_id, "region": ev["region"],
        "title": ev["title"], "impact": ev["impact"], "start": iso(start_utc),
        "time_source": time_source, "status": "scheduled",
        "fields": [{"label": f["label"], "forecast": None, "previous": None,
                    "actual": None, "previous_revised": None} for f in ev["fields"]],
        "period": None, "summary": [], "source_name": ev["src"].get("name"), "source_url": None,
        "markets": None, "attempts": 0, "last_attempt": None, "doc_hash": None,
        "updated": iso(now_utc()),
    }


class Store:
    def __init__(self, path):
        self.path = path
        self.events = {}
        self.meta = {}
        if os.path.exists(path):
            with open(path) as f:
                blob = json.load(f)
            self.events = {e["uid"]: e for e in blob.get("events", [])}
            self.meta = blob.get("meta", {})
        self.changed = False

    def touch(self, rec):
        rec["updated"] = iso(now_utc())
        self.changed = True

    def upsert_schedule(self, event_id, start_utc, time_source):
        """Add a scheduled occurrence, or update its time. Never touches released data."""
        rec = new_record(event_id, start_utc, time_source)
        cur = self.events.get(rec["uid"])
        if cur is None:
            # same event within +/-1 day already stored (timezone edge) -> treat as same
            self.events[rec["uid"]] = rec
            self.changed = True
            return rec
        rank = {"estimate": 0, "calendar": 1, "feed": 2}
        if cur["status"] in ("scheduled", "postponed") and rank[time_source] >= rank.get(cur["time_source"], 0):
            if cur["start"] != rec["start"] or cur["time_source"] != time_source:
                cur["start"], cur["time_source"] = rec["start"], time_source
                if cur["status"] == "postponed":
                    cur["status"] = "scheduled"
                self.touch(cur)
        return cur

    def remove_if_scheduled(self, uid):
        cur = self.events.get(uid)
        if cur and cur["status"] == "scheduled" and cur["time_source"] != "feed":
            del self.events[uid]
            self.changed = True
            return True
        return False

    def sorted(self):
        return sorted(self.events.values(), key=lambda e: (e["start"], -e["impact"], e["title"]))

    def save(self):
        blob = {"meta": self.meta, "events": self.sorted()}
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(blob, f, indent=1, sort_keys=True, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, self.path)
