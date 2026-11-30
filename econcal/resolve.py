"""After a release: read the official document (or news headlines as a fallback),
have Gemini extract the actual figures and write the summary, and verify the numbers."""
import datetime as dt
import hashlib
import json
import re

from .catalogue import BY_ID, REGIONS
from .gemini import GeminiError, ask_json
from .notes import parse_num
from .sources import FetchError, candidate_urls, get_document, news_text
from .store import iso, local_date_of, now_utc, parse_iso

WAIT_MIN = 8                     # minutes after release before the first look
BACKOFF = [0, 10, 15, 20, 30, 45, 60]  # minutes between attempts
NEWS_AFTER_MIN = 120             # official page still stale after this -> try news too
NUM = re.compile(r"-?\d+(?:[.,]\d+)?")


def _digits_in(value, text):
    """True when the number in `value` appears in `text` (e.g. '0.4%' in '...rose 0.4 percent')."""
    m = NUM.search(value or "")
    if not m:
        return False
    core = m.group(0).lstrip("-").replace(",", "")
    norm = text.replace(",", "")
    cores = {core}
    if "." in core:
        cores.add(core.rstrip("0").rstrip("."))  # '4.00' printed as '4', '3.60' as '3.6'
    suffix = re.search(r"\d\s*([KMB])\b", value or "", re.I)
    if suffix:  # '119K' printed as '119,000'; '7.49M' as '7,490' thousand or '7,490,000'
        mult = {"k": 1e3, "m": 1e6, "b": 1e9}[suffix.group(1).lower()]
        full = float(core) * mult
        cores.add("%d" % round(full))
        if mult >= 1e6:
            cores.add("%d" % round(full / 1e3))
    return any(re.search(r"(?<![\d.])%s(?![\d])" % re.escape(c), norm) for c in cores if c)


def _fields_block(rec):
    lines = []
    for f in rec["fields"]:
        lines.append("- %s: forecast %s, previous %s" % (f["label"], f["forecast"] or "n/a", f["previous"] or "n/a"))
    return "\n".join(lines)


def _prompt(rec, ev, local_date, origin, url, body=None):
    kind = ev["kind"]
    region = REGIONS[ev["region"]]["name"]
    what = {
        "data": "For each field give the actual value as printed, formatted like the forecast (same unit style, e.g. '0.4%', '119K', '52.3', 'A$4.4B').",
        "decision": "For each field give the policy rate set at this meeting as a percentage with two decimals, e.g. '3.60%' (for a target range, the upper bound).",
        "text": "These fields have no numeric value: set actual to null.",
    }[kind]
    source_line = ("the official document from %s" % url) if origin == "official" else \
        ("recent news headlines (the official %s page could not be read)" % ev["src"].get("name"))
    task_paras = (
        "Write 2-3 short paragraphs (120-220 words total) in plain English and in your own words: "
        "the headline result against the forecast and the prior reading; the main components, categories "
        "or sectors and their figures; regional detail if the release has it; for central bank decisions, "
        "the vote split and the forward guidance; for minutes or a press conference, the key messages on the "
        "outlook for rates. Use only figures that appear in the source. No hype, no trading advice, and do not "
        "copy sentences from the source."
    )
    if origin == "news":
        task_paras = (
            "Write 1-2 short paragraphs (50-120 words) in your own words giving the result and what reporting "
            "says drove it. Only state figures that appear in the headlines. Do not quote headlines."
        )
    return """You maintain a personal economic calendar.
Release: %(title)s (%(region)s), expected on %(date)s local time.
Fields we track, with forecast and previous values:
%(fields)s

Below is %(source_line)s.

1. Decide if the source covers THIS release (published on %(date)s or within 2 days of it, for the period that release covers). If it is an older release, set is_this_release to false and stop.
2. %(what)s Also give "previous": the prior period's value as the source states it (same format). If the source says the previous value was revised, give the revised figure as previous_revised too; otherwise null. Use null for anything the source does not state.
3. %(task_paras)s

Return JSON only:
{"is_this_release": true|false, "reason": "short", "period": "e.g. October 2026 or Q3 2026",
 "fields": [{"label": "<exact label from the list>", "actual": "..."|null, "previous": "..."|null, "previous_revised": "..."|null}],
 "paragraphs": ["...", "..."]}

SOURCE:
%(body)s""" % {
        "title": ev["title"], "region": region, "date": local_date.isoformat(),
        "fields": _fields_block(rec), "source_line": source_line, "what": what,
        "task_paras": task_paras, "body": body if body is not None else "(attached PDF)",
    }


def _apply(rec, ev, ans, origin, url, check_text, store):
    """Validate a Gemini answer and write it to the record. Returns True if confirmed."""
    if not isinstance(ans, dict) or not ans.get("is_this_release"):
        return False
    by_label = {f.get("label"): f for f in ans.get("fields") or [] if isinstance(f, dict)}
    accepted = {}
    for f in rec["fields"]:
        a = by_label.get(f["label"]) or {}
        actual = a.get("actual")
        if ev["kind"] == "text":
            actual = None
        if actual is not None:
            actual = str(actual).strip()
            if check_text is not None and not _digits_in(actual, check_text):
                # a held policy rate is often reported as "unchanged" without the number:
                # accept only if it equals the previous rate we already hold
                held = (ev["kind"] == "decision" and f.get("previous")
                        and parse_num(actual) == parse_num(f["previous"])
                        and re.search(r"\b(unchanged|steady|held|holds|keeps|kept|maintain)", check_text, re.I))
                if not held:
                    actual = None  # number not in the source: refuse it
        prev = a.get("previous")
        if prev is not None and (check_text is None or not _digits_in(str(prev), check_text)):
            prev = None if check_text is not None else str(prev)
        accepted[f["label"]] = (actual, a.get("previous_revised"), prev)
    head = rec["fields"][0]["label"]
    if ev["kind"] != "text" and not accepted[head][0]:
        return False
    paras = [str(p).strip() for p in (ans.get("paragraphs") or []) if str(p).strip()]
    if not paras:
        return False
    for f in rec["fields"]:
        actual, prev_rev, prev = accepted[f["label"]]
        f["actual"] = actual
        if not f.get("previous") and prev:
            f["previous"] = str(prev)  # feed had no previous (older weeks): take it from the release
        if prev_rev and check_text is not None and not _digits_in(str(prev_rev), check_text):
            prev_rev = None
        f["previous_revised"] = str(prev_rev) if prev_rev else None
    rec["summary"] = paras[:3]
    rec["period"] = ans.get("period")
    rec["source_url"] = url
    rec["source_kind"] = origin
    rec["status"] = "confirmed"
    store.touch(rec)
    return True


def _due(rec, now):
    start = parse_iso(rec["start"])
    if now < start + dt.timedelta(minutes=WAIT_MIN):
        return False
    if rec["last_attempt"]:
        gap = BACKOFF[min(rec["attempts"], len(BACKOFF) - 1)]
        if now < parse_iso(rec["last_attempt"]) + dt.timedelta(minutes=gap):
            return False
    return True


def resolve_one(rec, store, now=None, log=print):
    now = now or now_utc()
    ev = BY_ID[rec["event_id"]]
    start = parse_iso(rec["start"])
    local_date = local_date_of(rec)
    rec["attempts"] += 1
    rec["last_attempt"] = iso(now)
    if rec["status"] == "scheduled":
        rec["status"] = "pending"
        store.touch(rec)
    src = ev["src"]
    official_failed = False

    if "news" not in src:
        try:
            urls = candidate_urls(src, local_date)
        except (FetchError, ValueError) as e:
            log("  %s: source listing failed: %s" % (rec["uid"], e))
            urls, official_failed = [], True
        for url in urls:
            try:
                doc = get_document(url)
            except FetchError as e:
                log("  %s: fetch failed: %s" % (rec["uid"], e))
                official_failed = True
                continue
            payload = doc["text"].encode() if doc["kind"] == "text" else doc["data"]
            h = hashlib.sha1(payload).hexdigest()
            if h == (rec.get("doc_hashes") or {}).get(url):
                continue  # unchanged since we last judged it stale
            prompt = _prompt(rec, ev, local_date, "official", url,
                             doc["text"] if doc["kind"] == "text" else None)
            try:
                ans = ask_json(prompt, pdf_bytes=doc.get("data"))
            except GeminiError as e:
                log("  %s: gemini: %s" % (rec["uid"], e))
                return False
            check = doc["text"] if doc["kind"] == "text" else None
            if _apply(rec, ev, ans, "official", url, check, store):
                log("  %s: confirmed from %s" % (rec["uid"], url))
                return True
            rec.setdefault("doc_hashes", {})[url] = h
            log("  %s: not yet (%s)" % (rec["uid"], (ans or {}).get("reason", "no answer")))

    use_news = "news" in src or official_failed or now >= start + dt.timedelta(minutes=NEWS_AFTER_MIN)
    if use_news:
        query = src.get("news") or (ev["title"].split(" ", 1)[1] + " {Month} {yyyy}")
        try:
            text, url = news_text(query, local_date)
        except FetchError as e:
            log("  %s: %s" % (rec["uid"], e))
            return False
        if text:
            try:
                ans = ask_json(_prompt(rec, ev, local_date, "news", url, text))
            except GeminiError as e:
                log("  %s: gemini: %s" % (rec["uid"], e))
                return False
            if _apply(rec, ev, ans, "news", url, text, store):
                log("  %s: confirmed from news headlines" % rec["uid"])
                return True
            log("  %s: news not conclusive (%s)" % (rec["uid"], (ans or {}).get("reason", "")))
    return False


def run(store, now=None, log=print, max_calls=25, backfill=False):
    """Resolve every due release. Returns (confirmed, attempted).

    backfill=True ignores the settle window once, so seeded past releases get one real attempt.
    """
    now = now or now_utc()
    done = tried = 0
    for rec in store.sorted():
        if rec["status"] not in ("scheduled", "pending"):
            continue
        ev = BY_ID.get(rec["event_id"])
        if ev is None:
            continue
        start = parse_iso(rec["start"])
        if now > start + dt.timedelta(hours=ev["settle_hours"]) and not (backfill and rec["attempts"] == 0):
            # gave it a fair go: say so plainly rather than guess a number
            rec["status"] = "unconfirmed"
            store.touch(rec)
            continue
        if not _due(rec, now):
            continue
        if tried >= max_calls:
            break
        tried += 1
        if resolve_one(rec, store, now, log):
            done += 1
        else:
            store.changed = True  # attempts counter moved
    return done, tried
