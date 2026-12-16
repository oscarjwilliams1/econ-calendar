"""After a release: read the official document (or news headlines as a fallback),
have Gemini extract the actual figures and write the summary, and verify every number."""
import copy
import datetime as dt
import hashlib
import re
import time

from .catalogue import BY_ID, REGIONS
from .gemini import GeminiError, GeminiQuota, ask_json
from .notes import norm_minus, parse_num
from .sources import FetchError, candidate_urls, get_document, news_text
from .store import iso, local_date_of, now_utc, parse_iso

WAIT_MIN = 8                     # minutes after release before the first look
BACKOFF = [0, 10, 15, 20, 30, 45, 60]  # minutes between attempts
NEWS_AFTER_MIN = 120             # news is only consulted this long after the release
RUN_BUDGET_S = 600               # stop picking up new releases after this many seconds
RULES_VERSION = 3                # bump when the reading rules improve: stuck releases get a fresh look
MIN_TRIES = 4                    # never call a release "unconfirmed" before this many real attempts
GIVE_UP = dt.timedelta(days=5)   # ...but stop trying this long after the settle window
ZERO_WORDS = re.compile(r"\b(no growth|did not grow|no change|unchanged|flat|zero|was nil|stagnat\w*)\b", re.I)
NUM = re.compile(r"-?\d+(?:[.,]\d+)?")
FALLING = re.compile(r"\b(fell|fall|falls|falling|declin\w*|decreas\w*|down|contract\w*|minus|negative|dropped|drop|slipped|shrank|deficit)\b", re.I)
HELD = re.compile(r"\b(unchanged|held|hold|holds|kept|keep|keeps|maintain\w*|leave|left|steady)\b[^.]{0,60}"
                  r"\b(cash rate|bank rate|policy rate|interest rates?|target range|key ECB interest rates|"
                  r"loan prime rates?|LPR|benchmark)", re.I)


_UNI = {"¼": ".25", "½": ".5", "¾": ".75", "⅛": ".125", "⅜": ".375", "⅝": ".625", "⅞": ".875"}
_FRAC = re.compile(r"(?<![\d/])(?:(\d+)[\s-]+)?(\d)/(\d{1,2})(?![\d/])")


def _decimal_fractions(text):
    """'4-1/4 percent' -> '4.25 percent': central banks print rate ranges as fractions."""
    for k, v in _UNI.items():
        text = re.sub(r"(\d)\s*" + k, lambda m: m.group(1) + v, text)
        text = text.replace(k, "0" + v)

    def one(m):
        whole, a, b = m.group(1), int(m.group(2)), int(m.group(3))
        if not b or a >= b:
            return m.group(0)
        val = (int(whole) if whole else 0) + a / b
        return ("%.3f" % val).rstrip("0").rstrip(".") if val != int(val) else str(int(val))
    return _FRAC.sub(one, text)


def _digits_in(value, text):
    """True when the number in `value` is printed in `text`.

    '0.4%' matches 'rose 0.4 percent'; '119K' matches '119,000'; '4.00%' matches '4 percent'
    only when followed by a percent unit; a negative value also needs a minus sign or a falling word.
    """
    value, text = norm_minus(value or ""), _decimal_fractions(norm_minus(text or ""))
    m = NUM.search(value)
    if not m:
        return False
    negative = m.group(0).startswith("-")
    core = m.group(0).lstrip("-").replace(",", "")
    norm = text.replace(",", "")
    if float(core.replace(",", ".") or 0) == 0 and ZERO_WORDS.search(norm):
        return True  # statisticians write 0.0% as "no growth" / "unchanged"
    end = r"(?!\d|[.,]\d)"
    pats = [r"(?<![\d.])%s%s" % (re.escape(core), end)]
    if "." in core:
        one = "%.1f" % float(core)
        if float(one) == float(core) and one != core:  # '3.00%' printed '3.0%'
            pats.append(r"(?<![\d.])%s%s" % (re.escape(one), end))
        stripped = core.rstrip("0").rstrip(".")
        if stripped and stripped != core:  # '4.00%' printed '4 percent': only next to a % unit
            pats.append(r"(?<![\d.])%s%s\s*(%%|per ?cent|percent|pct)" % (re.escape(stripped), end))
    suffix = re.search(r"\d\s*([KMB])\b", value, re.I)
    if suffix:  # '119K' printed '119,000'; '7.49M' printed '7,490' (thousands) or '7,490,000'
        mult = {"k": 1e3, "m": 1e6, "b": 1e9}[suffix.group(1).lower()]
        full = float(core) * mult
        pats.append(r"(?<![\d.])%d%s" % (round(full), end))
        if mult >= 1e6:
            pats.append(r"(?<![\d.])%d%s" % (round(full / 1e3), end))
    for pat in pats:
        for hit in re.finditer(pat, norm, re.I):
            if not negative:
                return True
            before = norm[max(0, hit.start() - 60):hit.start()]
            if before.endswith("-") or FALLING.search(before):
                return True
    return False


def _summary_ok(paras, text):
    """Every number in the written summary must be in the source (years excepted)."""
    for p in paras:
        p = norm_minus(p)
        for m in NUM.finditer(p):
            n = m.group(0)
            bare = n.lstrip("-").replace(",", "")
            after = p[m.end():m.end() + 10]
            if re.fullmatch(r"(19|20)\d\d", bare):
                continue  # a year
            if (re.fullmatch(r"\d", bare) or bare in ("10", "11", "12")) and not re.match(r"\s*(%|per|bp|basis|points|pts)", after, re.I):
                continue  # counts such as "3 months", "9 members", "12 months" (not a % figure)
            if not _digits_in(n, text):
                return False
    return True


def _fields_block(rec):
    return "\n".join("- %s: forecast %s, previous %s" % (f["label"], f["forecast"] or "n/a", f["previous"] or "n/a")
                     for f in rec["fields"])


def _prompt(rec, ev, local_date, origin, url, body):
    region = REGIONS[ev["region"]]["name"]
    what = {
        "data": "For each field give the actual value as printed, formatted like the forecast (same unit style, e.g. '0.4%', '119K', '52.3', 'A$4.4B'). Keep the sign: a fall is negative, e.g. '-0.2%'.",
        "decision": "For each field give the policy rate set at this meeting as a percentage with two decimals, e.g. '3.60%' (for a target range, the upper bound).",
        "text": "These fields have no numeric value: set actual and previous to null.",
    }[ev["kind"]]
    if origin == "official":
        source_line = "the official document from %s" % url
        paras = ("Write 2-3 short paragraphs (120-220 words total) in plain English and in your own words: "
                 "the headline result against the forecast and the prior reading; the main components, categories "
                 "or sectors and their figures; regional detail if the release has it; for central bank decisions, "
                 "the vote split and the forward guidance; for minutes, speeches or a press conference, the key "
                 "messages on the outlook for rates. Every number you write must appear in the source. No hype, "
                 "no trading advice, no em dashes, and do not copy sentences from the source.")
    else:
        source_line = "news headlines published after the release (the official %s page could not be read)" % ev["src"].get("name")
        paras = ("Write 1-2 short paragraphs (50-120 words) in your own words giving the result and what reporting "
                 "says drove it. Every number you write must appear in the headlines. Ignore headlines that only "
                 "preview or forecast the release. Do not quote headlines.")
    return """You maintain a personal economic calendar.
Release: %(title)s (%(region)s), released on %(date)s local time.
Fields we track, with forecast and previous values:
%(fields)s

Below is %(source_line)s.

1. Decide if the source reports THIS release (published on %(date)s or within 2 days of it, for the period that release covers). If it is an older release, or only a preview, set is_this_release to false and stop.
2. %(what)s Also give "previous": the prior period's value as the source states it (same format). If the source says the previous value was revised, give the revised figure as previous_revised; otherwise null. Use null for anything the source does not state.
3. %(paras)s

Return JSON only:
{"is_this_release": true|false, "reason": "short", "period": "e.g. October 2026 or Q3 2026",
 "fields": [{"label": "<exact label from the list>", "actual": "..."|null, "previous": "..."|null, "previous_revised": "..."|null}],
 "paragraphs": ["...", "..."]}

SOURCE:
%(body)s""" % {"title": ev["title"], "region": region, "date": local_date.isoformat(),
               "fields": _fields_block(rec), "source_line": source_line, "what": what, "paras": paras, "body": body}


def _apply(rec, ev, ans, origin, url, check_text, store):
    """Validate a Gemini answer and write it to the record. Returns True if confirmed."""
    if not isinstance(ans, dict) or not ans.get("is_this_release"):
        return False
    by_label = {f.get("label"): f for f in (ans.get("fields") or []) if isinstance(f, dict)}
    accepted = {}
    for f in rec["fields"]:
        a = by_label.get(f["label"]) or {}
        actual = a.get("actual")
        if ev["kind"] == "text":
            actual = None
        if actual is not None:
            actual = norm_minus(str(actual).strip())
            if not _digits_in(actual, check_text):
                # a held policy rate is often reported only as "unchanged": accept it only if it
                # equals the previous rate we already hold and the source says the rate was held
                held = (ev["kind"] == "decision" and f.get("previous")
                        and parse_num(actual) == parse_num(f["previous"]) and HELD.search(check_text))
                if not held:
                    actual = None
        prev = a.get("previous")
        prev = norm_minus(str(prev)) if prev is not None and _digits_in(str(prev), check_text) else None
        prev_rev = a.get("previous_revised")
        prev_rev = norm_minus(str(prev_rev)) if prev_rev is not None and _digits_in(str(prev_rev), check_text) else None
        accepted[f["label"]] = (actual, prev_rev, prev)
    head = rec["fields"][0]["label"]
    if ev["kind"] != "text" and not any(v[0] for v in accepted.values()):
        return False  # nothing in this document: it may be a sibling page (e.g. PPI next to CPI)
    # The summary may quote the source and the forecasts/previous values we gave it (they come from
    # our own data). A paragraph with any other number is dropped; the verified figures stand anyway.
    known = check_text + "\n" + "\n".join("%s %s" % (f.get("forecast") or "", f.get("previous") or "") for f in rec["fields"])
    paras = [str(p).strip() for p in (ans.get("paragraphs") or []) if str(p).strip()]
    paras = [p for p in paras if _summary_ok([p], known)]
    if not paras and ev["kind"] == "text":
        return False  # a speech or minutes with nothing checkable to say is not a result
    for f in rec["fields"]:
        actual, prev_rev, prev = accepted[f["label"]]
        f["actual"] = actual
        f["previous_revised"] = prev_rev
        if not f.get("previous") and prev:
            f["previous"] = prev
    rec["summary"] = paras[:3]
    period = ans.get("period")
    rec["period"] = str(period) if isinstance(period, str) and period.strip() else rec.get("period")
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


def _due_topup(rec, now):
    last = rec.get("last_topup")
    return not last or now >= parse_iso(last) + dt.timedelta(hours=4)


def _reason(ans):
    return ans.get("reason", "") if isinstance(ans, dict) else "unexpected answer"


def resolve_one(rec, store, now=None, log=print, cache=None, fill_all=False):
    now = now or now_utc()
    cache = cache if cache is not None else {}
    ev = BY_ID[rec["event_id"]]
    start = parse_iso(rec["start"])
    local_date = local_date_of(rec)
    if "news" in ev["src"] and now < start + dt.timedelta(minutes=NEWS_AFTER_MIN):
        return False  # news-only release: nothing to read yet, and this is not a failed attempt
    rec["attempts"] += 1
    rec["last_attempt"] = iso(now)
    if rec["status"] == "scheduled":
        rec["status"] = "pending"
        store.touch(rec)
    src = ev["src"]
    upgrading = rec["status"] == "confirmed"  # a news result waiting for the official release

    got_any = False
    if "news" not in src:
        try:
            urls = candidate_urls(src, local_date)
        except (FetchError, ValueError) as e:
            log("  %s: source listing failed: %s" % (rec["uid"], e))
            urls = []
        for url in urls:
            try:
                if url not in cache:
                    cache[url] = get_document(url)
                doc = cache[url]
            except FetchError as e:
                log("  %s: fetch failed: %s" % (rec["uid"], e))
                continue
            h = hashlib.sha1(doc["text"].encode()).hexdigest()
            if h == (rec.get("doc_hashes") or {}).get(url):
                continue  # unchanged since we last judged it stale
            prompt = _prompt(rec, ev, local_date, "official", url,
                             doc["text"] if doc["kind"] == "text" else "(attached PDF)")
            ans = ask_json(prompt, pdf_bytes=doc.get("data"))  # GeminiError handled by run()
            if _apply(rec, ev, ans, "official", url, doc["text"], store):
                log("  %s: confirmed from %s" % (rec["uid"], url))
                got_any = True
                if fill_all and any(not f.get("actual") for f in rec["fields"]):
                    continue  # figures can live on sibling pages: keep reading
                return True
            rec.setdefault("doc_hashes", {})[url] = h
            log("  %s: not yet (%s)" % (rec["uid"], _reason(ans)))

    if got_any:
        return True
    if upgrading or now < start + dt.timedelta(minutes=NEWS_AFTER_MIN):
        return False
    query = src.get("news") or (ev["title"].split(" ", 1)[1] + " {Month} {yyyy}")
    try:
        text, url = news_text(query, local_date)
    except FetchError as e:
        log("  %s: %s" % (rec["uid"], e))
        return False
    if not text:
        return False
    ans = ask_json(_prompt(rec, ev, local_date, "news", url, text))
    if _apply(rec, ev, ans, "news", url, text, store):
        log("  %s: confirmed from news headlines" % rec["uid"])
        return True
    log("  %s: news not conclusive (%s)" % (rec["uid"], _reason(ans)))
    return False


TOPUP_DAYS = 3                   # a confirmed release with blank figures is re-read for this long


def _topup(rec, store, now, log, cache):
    """Re-read a confirmed release and fill only the figures that are still blank."""
    trial = copy.deepcopy(rec)
    trial.update(status="pending", doc_hashes={})
    if not resolve_one(trial, store, now, lambda *_: None, cache, fill_all=True):
        return False
    filled = False
    for f, t in zip(rec["fields"], trial["fields"]):
        if not f.get("actual") and t.get("actual"):
            f["actual"] = t["actual"]
            filled = True
        if not f.get("previous") and t.get("previous"):
            f["previous"] = t["previous"]
    if filled:
        log("  %s: filled in a missing figure" % rec["uid"])
        store.touch(rec)
    return filled


def run(store, now=None, log=print, max_calls=25, backfill=False):
    """Resolve every due release. Returns (confirmed, attempted).

    backfill=True ignores the settle window once, so seeded past releases get one real attempt.
    News-sourced results stay open to an official upgrade until the settle window ends.
    """
    now = now or now_utc()
    done = tried = 0
    deadline = time.monotonic() + RUN_BUDGET_S
    cache = {}
    for rec in store.sorted():
        ev = BY_ID.get(rec["event_id"])
        if ev is None:
            continue
        start = parse_iso(rec["start"])
        settled = start + dt.timedelta(hours=ev["settle_hours"])
        stale_rules = rec.get("rules", 1) < RULES_VERSION and now < start + dt.timedelta(days=30)
        too_old = now > settled + GIVE_UP and not stale_rules  # new reading rules earn one more look
        if rec["status"] == "unconfirmed" and rec["attempts"] < MIN_TRIES and not too_old:
            rec["status"] = "pending"  # given up on too early (e.g. the scheduler skipped runs): keep trying
            store.touch(rec)
        if rec["status"] == "unconfirmed" and rec.get("rules", 1) < RULES_VERSION and not too_old:
            rec.update(status="pending", attempts=0, last_attempt=None, doc_hashes={}, rules=RULES_VERSION)
            store.touch(rec)  # a reading bug was fixed since we gave up on this one
        news_upgrade = rec["status"] == "confirmed" and rec.get("source_kind") == "news" and "news" not in ev["src"]
        if (rec["status"] == "confirmed" and "news" not in ev["src"] and ev["kind"] != "text"
                and any(not f.get("actual") for f in rec["fields"])
                and (now < start + dt.timedelta(days=TOPUP_DAYS) or stale_rules) and rec.get("topups", 0) < 6
                and tried < max_calls and _due_topup(rec, now)):
            rec["topups"] = rec.get("topups", 0) + 1
            rec["last_topup"] = iso(now)
            rec["rules"] = RULES_VERSION
            tried += 1
            try:
                _topup(rec, store, now, log, cache)
            except GeminiQuota as e:
                log("  resolve: Gemini quota used up (%s); stopping for this run" % e)
                break
            except Exception as e:
                log("  %s: top-up failed: %r" % (rec["uid"], e))
            continue
        if rec["status"] not in ("scheduled", "pending") and not news_upgrade:
            continue
        past_settle = now > settled
        if past_settle and not (backfill and rec["attempts"] == 0):
            if news_upgrade:
                continue
            if rec["attempts"] > 0 and (rec["attempts"] >= MIN_TRIES or too_old):
                rec["status"] = "unconfirmed"  # gave it a fair go: say so rather than guess
                store.touch(rec)
                continue
            if too_old:
                continue
        if not _due(rec, now):
            continue
        if tried >= max_calls or time.monotonic() > deadline:
            log("  resolve: budget reached, the rest wait for the next run")
            break
        tried += 1
        try:
            if resolve_one(rec, store, now, log, cache):
                done += 1
        except GeminiQuota as e:
            log("  resolve: Gemini quota used up (%s); stopping for this run" % e)
            break
        except GeminiError as e:
            log("  %s: gemini: %s" % (rec["uid"], e))
        except Exception as e:  # one odd release must never stop the others
            log("  %s: crashed: %r" % (rec["uid"], e))
    return done, tried
