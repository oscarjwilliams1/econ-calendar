"""Market reaction from free Yahoo Finance 1-minute bars: release -> +5 min and +60 min."""
import datetime as dt
from urllib.parse import quote

import requests

# Kept short on purpose: the markets that actually move on each region's data.
SP = ("S&P 500", "ES=F", "pct")
NDX = ("Nasdaq 100", "NQ=F", "pct")
DOW = ("Dow", "YM=F", "pct")
UST10 = ("US 10y", "^TNX", "bp")
DXY = ("US dollar", "DX-Y.NYB", "pct")
GOLD = ("Gold", "GC=F", "pct")
AUD = ("AUD/USD", "AUDUSD=X", "pct")
SETS = {
    "US": [SP, NDX, DOW, UST10, DXY, GOLD, AUD],
    "AU": [AUD, ("ASX 200", "^AXJO", "pct"), SP, GOLD],
    "CN": [("USD/CNH", "CNH=X", "pct"), AUD, ("Hang Seng", "^HSI", "pct"), ("Copper", "HG=F", "pct")],
    "UK": [("GBP/USD", "GBPUSD=X", "pct"), ("FTSE 100", "^FTSE", "pct"), SP, UST10],
    "EA": [("EUR/USD", "EURUSD=X", "pct"), ("DAX", "^GDAXI", "pct"), SP, UST10],
}

CHART = "https://query1.finance.yahoo.com/v8/finance/chart/%s?interval=1m&period1=%d&period2=%d"


def tickers_for(region):
    return SETS[region]


def bars(symbol, t0, t1):
    """[(epoch, close)] between t0 and t1 (datetimes). Raises on HTTP errors."""
    url = CHART % (quote(symbol), int(t0.timestamp()), int(t1.timestamp()))
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    r.raise_for_status()
    res = (r.json().get("chart") or {}).get("result") or []
    if not res:
        return []
    ts = res[0].get("timestamp") or []
    closes = ((res[0].get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    return [(t, c) for t, c in zip(ts, closes) if c is not None]


def _last_at_or_before(series, epoch, not_before):
    best = None
    for t, c in series:
        if not_before <= t <= epoch:
            best = c
    return best


def move(series, release, unit):
    """Return (d5, d60) as floats, or 'closed' when no price around the release."""
    T = int(release.timestamp())
    base = _last_at_or_before(series, T - 60, T - 6 * 60)  # bar that closed just before release
    if base is None:
        return "closed", "closed"
    p5 = _last_at_or_before(series, T + 4 * 60, T)
    p60 = _last_at_or_before(series, T + 59 * 60, T + 30 * 60)

    def d(p):
        if p is None:
            return None
        if unit == "bp":
            return round((p - base) * 100, 1)  # Yahoo yield indexes are quoted in percent
        return round((p / base - 1) * 100, 2) if base else None

    return d(p5), d(p60)


def reaction(region, release):
    """Compute the reaction grid for a release time (aware datetime)."""
    rows, errors = [], 0
    t0, t1 = release - dt.timedelta(minutes=10), release + dt.timedelta(minutes=70)
    for label, sym, unit in tickers_for(region):
        try:
            s = bars(sym, t0, t1)
            d5, d60 = move(s, release, unit)
        except (requests.RequestException, ValueError, KeyError):
            d5, d60 = None, None
            errors += 1
        rows.append({"label": label, "symbol": sym, "unit": unit, "d5": d5, "d60": d60})
    return rows, errors


def fmt(v, unit):
    if v is None:
        return "n/a"
    if v == "closed":
        return "closed"
    sign = "+" if v > 0 else "\u2212" if v < 0 else ""
    if unit == "bp":
        return "%s%sbp" % (sign, ("%.1f" % abs(v)).rstrip("0").rstrip(".") if abs(v) < 10 else "%.0f" % abs(v))
    return "%s%.2f%%" % (sign, abs(v))
