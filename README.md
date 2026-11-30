# Econ Calendar

A personal economic calendar for the US, Australia, China, the UK and the euro area.

- **Website:** https://oscarjwilliams1.github.io/econ-calendar/
- **Apple Calendar:** open the site's Subscribe page and click Subscribe for each region (one colour per calendar).

After each release, the event's notes fill in by themselves with the actual figure against the forecast and previous, a short written summary of the official release, and how markets moved in the 5 and 60 minutes after.

## How it works

A GitHub Action runs `python -m econcal.run` every 15 minutes:

| Step | What | Source |
|---|---|---|
| schedule (weekly) | future release dates | BLS calendar, Census list, ABS/ONS "next release", BEA, Fed, RBA, BoE and ECB calendars, fixed rules (ISM, China LPR) |
| forecasts (hourly) | this week's forecast, previous, exact time | free weekly forecast feed |
| resolve | actual + summary, ~10 min after release | official release page or PDF; Google News headlines when the official page can't be read |
| markets | +5 / +60 min moves | Yahoo Finance 1-minute prices |
| build | website, 5 `.ics` feeds, one `.ics` per event | `data/events.json` |

Every number Gemini extracts must appear in the source text, or it is thrown away. If a release can't be verified within its window, it's marked **unconfirmed** rather than guessed.

## Event list

Edit `econcal/catalogue.py`. Each event is one entry: title, region, impact, release time, official source and the forecast-feed title to match.

## Run locally

```bash
pip3 install -r requirements.txt
cp .env.example .env   # add your keys
python3 -m econcal.run --force-schedule
python3 -m unittest discover -s tests
open _site/index.html
```

## Secrets (GitHub > Settings > Secrets and variables > Actions)

`GEMINI_API_KEY`, `GEMINI_MODEL`, and for the failure alert email `GMAIL_USER`, `GMAIL_APP_PASSWORD`, `ALERT_TO`.
The workflow only runs on its timer or by hand, never on pull requests, so forks can't reach these.
