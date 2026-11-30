"""Market reaction from free Yahoo Finance 1-minute bars: release -> +5 min and +60 min."""
import datetime as dt
from urllib.parse import quote

import requests

COMMON = [
    ("S&P 500 futures", "ES=F", "pct"),
    ("Nasdaq 100 futures", "NQ=F", "pct"),
    ("Dow futures", "YM=F", "pct"),
    ("US 5y yield", "^FVX", "bp"),
    ("US 10y yield", "^TNX", "bp"),
    ("US 30y yield", "^TYX", "bp"),
    ("Dollar index", "DX-Y.NYB", "pct"),
    ("Gold", "GC=F", "pct"),
    ("Oil (WTI)", "CL=F", "pct"),
    ("VIX", "^VIX", "pct"),
    ("Bitcoin", "BTC-USD", "pct"),
]
EXTRA = {
    "US": [("AUD/USD", "AUDUSD=X", "pct"), ("USD/JPY", "JPY=X", "pct")],
    "AU": [("AUD/USD", "AUDUSD=X", "pct"), ("ASX 200", "^AXJO", "pct")],
    "CN": [("USD/CNH", "CNH=X", "pct"), ("AUD/USD", "AUDUSD=X", "pct"), ("Hang Seng", "^HSI", "pct"),
           ("Shanghai Composite", "000001.SS", "pct"), ("Copper", "HG=F", "pct")],
    "UK": [("GBP/USD", "GBPUSD=X", "pct"), ("FTSE 100", "^FTSE", "pct")],
    "EA": [("EUR/USD", "EURUSD=X", "pct"), ("Euro Stoxx 50", "^STOXX50E", "pct"), ("DAX", "^GDAXI", "pct")],
}

CHART = "https://query1.finance.yahoo.com/v8/finance/chart/%s?interval=1m&period1=%d&period2=%d"


def tickers_for(region):
    return EXTRA.get(region, []) + COMMON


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
    if unit == "bp":
        return "%+.1fbp" % v if abs(v) < 10 else "%+.0fbp" % v
    return "%+.2f%%" % v
