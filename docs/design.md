# Econ Calendar: design

Date: 30 Nov 2026 · Status: approved in brainstorm, awaiting Oscar's final read

## Goal

Oscar trades off AU / US / China / UK (+ Euro area) macro releases. He used to keep these in Apple Calendar, one colour per country, and after each release paste in a summary of the result. Build a free replacement that does this automatically:

1. A browsable website showing what's coming up and what each release printed.
2. Five subscribable Apple Calendar feeds (one per region) whose event notes fill in by themselves after each release with the numbers, a detailed written summary, and the market reaction.

This is our own product. Summaries are written fresh from the official release. Nothing is copied from Trading Economics (text, layout or branding).

## Scope

### Regions and calendars

| Calendar name | Suggested colour (matches old setup) |
|---|---|
| Econ: US | red |
| Econ: AU | green |
| Econ: China | grey |
| Econ: UK | grey |
| Econ: Euro area | grey |

### Events (from Oscar's Oct 2026 calendar; * = added, Oscar can drop)

- **US:** Fed rate decision, Fed press conference, FOMC minutes, CPI + core CPI, PPI, personal income & spending + core PCE, non-farm payrolls, unemployment rate, JOLTS, ISM manufacturing, ISM services, retail sales, durable goods, building permits, housing starts, existing home sales, Michigan sentiment (prelim + final), GDP*
- **AU:** RBA rate decision, RBA minutes, monthly CPI, quarterly CPI, PPI, unemployment, trade balance, S&P Global flash PMIs, Westpac consumer confidence, NAB business confidence, consumer inflation expectations, GDP*, retail sales / household spending*
- **China:** NBS manufacturing PMI, RatingDog manufacturing PMI, CPI, exports/imports + trade balance, GDP, retail sales, industrial production, loan prime rate*
- **UK:** BoE rate decision, CPI, unemployment, GDP m/m, retail sales
- **Euro area:** flash CPI, flash GDP, ECB rate decision*

The event catalogue is one config file, so adding or dropping an event is a one-line change.

Out of scope for v1: central bank speeches, low-impact releases, alerts (Oscar chose none by default), long-range history charts (the event page shows a table of past releases we've recorded, plus FRED history for US series).

## What Oscar sees

### Calendar event

- Title in his old style: `US Non Farm Payrolls`, `AU RBA Interest Rate Decision`.
- 15 minutes long, starting at the release time. Stored in UTC, so Apple shows it in local (Sydney) time and handles daylight saving.
- No alert.
- URL field links to the event's page on the website.

Notes **before** the release:
```
Forecast 92K  ·  Previous 165K
Why it matters: <one line, from the event catalogue>
Status: upcoming
```

Notes **after** the release:
```
ACTUAL <a>  ·  Forecast <f>  ·  Previous <p> (rev. <r>)
Surprise: <a - f>, <hotter/cooler | stronger/weaker> than expected

<2-3 paragraphs: headline result vs expectations and prior month; the
component/category breakdown; regional or sector detail where the release
has it; for rate decisions, the vote split and guidance language>

Market reaction           +5 min    +60 min
  S&P 500 futures
  Nasdaq 100 futures
  Dow futures
  US 2y yield
  US 10y yield
  Dollar index
  Gold
  Oil (WTI)
  VIX
  <region extras>

Source: <agency name> · <url>
Status: confirmed | unconfirmed | postponed
```

Region extras: AU = AUD/USD, ASX 200; China = USD/CNH, Hang Seng, Shanghai Composite, AUD/USD, copper; UK = GBP/USD, FTSE 100; Euro area = EUR/USD, Euro Stoxx 50, DAX. Non-US government yields are added where a free intraday price exists (checked during build). A market that is closed at release time shows "closed". Missing data shows "n/a", never a guess.

### Website

Simple, minimal, Apple-like: one typeface, lots of white space, thin dividers, automatic dark mode, readable on a phone. Read `.impeccable.md` before building. Three pages:

1. **Calendar (home):** week view grouped by day. Each row shows the time (Sydney), region, event, impact dots, then actual / forecast / previous. The actual is coloured green/red against the forecast. Region and impact filters, previous/next week, looks months ahead.
2. **Event page:** large actual / forecast / previous / surprise at the top, then the written summary, the market reaction grid, a past-releases table for this indicator, and an "Add to Apple Calendar" button (single-event .ics download).
3. **Subscribe:** five buttons with `webcal://` links. Clicking one on a Mac or iPhone opens Apple Calendar's subscribe dialog directly. One line tells him how to set the refresh interval (Calendar > Settings > Accounts > Refresh, every 15 minutes).

## How it works

All free. Nothing here costs money. If any step turns out to need a paid tier, stop and ask Oscar.

```
yearly schedule file ──┐
weekly forecast feed ──┼─> events store (JSON) ─> resolve actual + summary (Gemini + search, FRED check)
                       │                        ─> market reaction (Yahoo Finance 1-min prices)
                       └─────────────────────── ─> build: website + 5 .ics feeds + per-event .ics ─> GitHub Pages
```

### Components (each one file, one job)

Code lives in `execution/econ_calendar/` (workspace pattern: shebang, docstring + example, `load_dotenv()`, argparse, fail loudly, Python 3.9 compatible). Directive: `directives/econ_calendar.md` (Oscar approved creating it).

| File | Job |
|---|---|
| `catalogue.py` | Event catalogue: id, region, display title, impact, "why it matters", feed-title matchers, official source name + URL + allowed source domains, FRED series id (US), market set. |
| `schedule_<year>.json` | Release dates/times for the year, built from official calendars (BLS, BEA, Census, ABS, ONS, NBS, Eurostat, Fed, RBA, BoE, ECB, PBoC LPR). Refreshed each January. |
| `fetch_forecasts.py` | Pulls the free weekly feed (`nfs.faireconomy.media/ff_calendar_thisweek.json`; current week only, no actuals, verified 30 Nov 2026). Matches rows to catalogue events, adds forecast/previous, updates times if they moved. Ignores the feed's impact labels. |
| `resolve_actuals.py` | For each event past its release time + 10 min and not confirmed: asks Gemini (model from `GEMINI_MODEL`, Google Search grounding) for strict JSON `{actual, previous_revised, unit, summary_paragraphs, source_url, source_name}`. Rejects the answer if the source domain isn't in that event's allowlist. US events: cross-check the actual against FRED (`FRED_API_KEY`, free). |
| `market_reaction.py` | Uses Yahoo Finance 1-min bars (via `yfinance`) to get the last price before release, then +5 and +60 min. Computes % change, or bp for yields. Must run within ~7 days of the release (1-min data window, to verify in build). |
| `store.py` | Reads/writes `data/events.json`. Enforces: confirmed figures are never overwritten except by a newer official revision. |
| `build_feeds.py` | Writes `econ-us.ics`, `econ-au.ics`, `econ-china.ics`, `econ-uk.ics`, `econ-euro.ics`, plus one .ics per event. Stable `UID` per event so updates replace rather than duplicate; `SEQUENCE` bumps on change; `X-WR-CALNAME`; `REFRESH-INTERVAL`/`X-PUBLISHED-TTL` = 15 min. Window: past 60 days + all future scheduled. |
| `build_site.py` | Renders the static site (HTML + CSS + small vanilla JS, no framework) from `data/events.json`. |
| `run.py` | Orchestrator: forecasts → actuals → market → build. Exits without publishing if nothing changed. |

### Hosting and schedule

- New GitHub repo (`oscarjwilliams1/econ-calendar`). It holds only code and public economic data; API keys go in GitHub Secrets. A **public** repo gets unlimited free Actions minutes. A private one would burn through the free 3,000 min/month at a 15-minute schedule. Default: public. Oscar can say otherwise.
- GitHub Actions runs `run.py` every 15 minutes. It commits and redeploys GitHub Pages only when something changed.
- Website and feeds are served from GitHub Pages: `https://oscarjwilliams1.github.io/econ-calendar/` (exact URL confirmed after the first deploy).

### Keys

`GEMINI_API_KEY` / `GEMINI_MODEL` (already in `.env`; check it's enabled and that grounding is on the free tier before relying on it). `FRED_API_KEY`: new, free from fred.stlouisfed.org. Add a placeholder to `.env.example` and tell Oscar where to get it. Gmail alert credentials: reuse the existing pipeline-health fallback.

## Error handling

| Failure | Behaviour |
|---|---|
| Gemini finds no source, or source not on allowlist | Status "unconfirmed", no actual shown, link to the official page. Retry every run for 6 h, then stop. |
| FRED disagrees with Gemini (US) | Use FRED's number, flag the event. |
| Yahoo down / ticker missing | Rows show "n/a"; summary still publishes; retried next run. |
| Forecast feed down or changed shape | Calendar keeps yearly dates without forecasts; nothing deleted; logged. |
| Release postponed (e.g. shutdown) | Event moves to the new date, or shows "postponed". Never silently removed. |
| 3 failed runs in a row | One email to the ALERT_TO address (a GitHub secret). |

## Testing

1. Backfill the past 2 weeks (incl. Nov CPI, NFP, RBA, AU CPI). Hand-check every actual against the official page.
2. Spot-check market reaction figures against Yahoo charts at those timestamps.
3. Subscribe all 5 feeds in Apple Calendar on this Mac. Check Sydney times, DST handling, colours, and that notes update after a forced refresh with no duplicate events.
4. Website: phone width, dark mode, filters, week navigation, webcal buttons, single-event download.
5. One live week of releases watched before calling it done.

## Open items to verify during build (not assumptions)

- Gemini free-tier grounding limits (~5–10 calls/day needed).
- Yahoo 1-min history window and exact tickers for yields/futures/non-US indexes.
- Exact 2027 release dates per agency (2026 Dec dates from current calendars).
