#!/usr/bin/env python3
"""Fetch all numeric market data for the TGIF tracker and write prices/<date>-<mode>.json.

Modes:
  recap   - closes for the day just ended, index closes, 10Y yield, BTC/ETH at 4:00 PM ET
  morning - premarket price at 8:00 AM ET, previous closes, 10Y, BTC/ETH at 8:00 AM ET

Only numbers come from here. Nothing is estimated: if a value can't be fetched it is
left out and an entry is added to "errors".
Usage: python scripts/fetch_prices.py recap|morning [--only-if-et-hour N] [--force]
"""
import argparse, csv, io, json, re, sys, time, warnings, datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo
import requests
import yfinance as yf

warnings.filterwarnings("ignore", message=".*inplace keyword.*")  # noisy yfinance/pandas deprecation notice
ET = ZoneInfo("America/New_York")
UTC = ZoneInfo("UTC")
TICKERS = ["BABA", "CRCL", "ETHA", "FUTU", "NVDA", "TIGR", "TSLA", "GOOG", "AVGO"]
INDICES = [("Golden Dragon (China)", "^HXC"), ("S&P 500", "^GSPC"), ("Nasdaq Composite", "^IXIC"), ("SOX (semis)", "^SOX")]
CRYPTO = [("Bitcoin (BTC)", "BTC-USD"), ("Ethereum (ETH)", "ETH-USD")]
HEADERS = {"User-Agent": "tgif-tracker/1.0"}


def pct(new, old):
    return round((new / old - 1) * 100, 2) if old else None


def _bars(h):
    return [(i.date(), float(r["Close"])) for i, r in h.iterrows() if r["Close"] == r["Close"]]


def daily(sym):
    """Daily bars as a list of (date, close), oldest first.

    Uses explicit ET dates rather than period="15d": a period query can drop today's bar when it is
    run late in the evening (after midnight UTC). If today's bar is still missing after the close,
    retry with other ranges before giving up.
    """
    now = dt.datetime.now(ET)
    today = now.date()
    end = today + dt.timedelta(days=1)
    t = yf.Ticker(sym)
    bars = _bars(t.history(start=(end - dt.timedelta(days=25)).isoformat(), end=end.isoformat(),
                           interval="1d", auto_adjust=False))
    if (not bars or bars[-1][0] != today) and now.hour >= 16:
        # Late in the evening Yahoo keeps today's daily row but leaves its Close empty (NaN).
        # The chart metadata still carries the official regular-session close, so use that,
        # but only if it is stamped at/after the close today (never a live or after-hours price).
        try:
            meta = t.history_metadata or {}
            px, ts = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
            if px and ts:
                stamp = dt.datetime.fromtimestamp(int(ts), tz=ET)
                if stamp.date() == today and stamp.hour >= 13:
                    bars = [b for b in bars if b[0] < today] + [(today, float(px))]
        except Exception:
            pass
    return bars


def quote_close(sym, today):
    bars = daily(sym)
    if not bars or bars[-1][0] != today:
        raise ValueError(f"no bar for {today} (last: {bars[-1][0] if bars else None})")
    if len(bars) < 2:
        raise ValueError("need two daily bars")
    return {"close": round(bars[-1][1], 2), "prevClose": round(bars[-2][1], 2),
            "changePct": pct(bars[-1][1], bars[-2][1])}


def nasdaq_index_rows(code, today):
    """Daily index values from Nasdaq's own index site (the same request its History page makes)."""
    r = requests.post(
        "https://indexes.nasdaqomx.com/Index/HistoryData",
        data={"id": code, "startDate": (today - dt.timedelta(days=20)).isoformat() + "T00:00:00.000",
              "endDate": (today + dt.timedelta(days=1)).isoformat() + "T00:00:00.000", "timeOfDay": "EOD"},
        headers={"User-Agent": "Mozilla/5.0 (compatible; tgif-tracker/1.0)",
                 "Referer": f"https://indexes.nasdaqomx.com/Index/History/{code}",
                 "X-Requested-With": "XMLHttpRequest"},
        timeout=30)
    r.raise_for_status()
    def to_date(ts):
        # Nasdaq sends either "2026-10-30T00:00:00" or the .NET form "/Date(1793318400000)/"
        m = re.search(r"/Date\((-?\d+)", str(ts))
        if m:  # +12h so a midnight stamped in any timezone still lands on the right calendar day
            return (dt.datetime.fromtimestamp(int(m.group(1)) / 1000, dt.timezone.utc) + dt.timedelta(hours=12)).date()
        return dt.date.fromisoformat(str(ts)[:10])
    rows = sorted((to_date(x["TimeStamp"]), float(str(x["Value"]).replace(",", "")))
                  for x in r.json().get("aaData", []) if x.get("Value") is not None)
    if not rows:
        raise ValueError("Nasdaq returned no rows")
    return rows


def premarket_bars(sym, today, cutoff):
    """Today's 1-minute bars up to `cutoff`, or None if Yahoo has none.

    Yahoo sometimes answers the usual two-day request without any of today's bars (Dec 24, 2026: all
    nine holdings, no error raised), so ask for today alone before giving up.
    """
    tomorrow = today + dt.timedelta(days=1)
    for query in ({"period": "2d"}, {"start": today.isoformat(), "end": tomorrow.isoformat()}):
        h = yf.Ticker(sym).history(interval="1m", prepost=True, auto_adjust=False, **query)
        last = h.index[-1] if len(h) else None
        if len(h):
            h = h[(h.index.date == today) & (h.index <= cutoff)]
            h = h[h["Close"].notna()]
        if len(h):
            return h
        print(f"{sym}: no premarket bars from Yahoo for {query} (last bar returned: {last})")
    return None


def premarket(sym, today, cutoff):
    prev = [b for b in daily(sym) if b[0] < today]
    if not prev:
        raise ValueError("no previous close")
    h = premarket_bars(sym, today, cutoff)
    out = {"prevClose": round(prev[-1][1], 2)}
    if h is not None:
        p = float(h["Close"].iloc[-1])
        out.update({"premarket": round(p, 2), "premarketChangePct": pct(p, prev[-1][1]),
                    "premarketAsOf": h.index[-1].astimezone(ET).strftime("%-I:%M %p ET")})
    return out


def fill_missing_premarket(tick, today, cutoff, waits=(30, 60)):
    """Retry holdings that have no premarket price; return an error line for each one still missing.

    A thinly traded name can really have no premarket trades yet, so only wait and ask again when
    most holdings are missing, which means Yahoo's data is late or incomplete.
    """
    def missing():
        return [s for s, q in tick.items() if "premarket" not in q]
    for wait in waits:
        if len(missing()) * 2 <= len(tick):
            break
        print(f"{len(missing())}/{len(tick)} holdings have no premarket price; retrying in {wait}s")
        time.sleep(wait)
        for s in missing():
            try:
                tick[s] = premarket(s, today, cutoff)
            except Exception as e:
                print(f"{s}: retry failed: {e}")
    return [f"{s}: no premarket price (Yahoo returned no trades for today)" for s in missing()]


def coinbase_price(product, at_et):
    """Close of the 1-minute candle that ends at `at_et` (so 4:00 PM ET = the 3:59 candle)."""
    # The morning snapshot is nominally 8:00 AM ET; when the job runs earlier (it now starts at about
    # 7:50), use the latest finished minute instead of asking Coinbase for a candle in the future.
    latest = dt.datetime.now(UTC).replace(second=0, microsecond=0) - dt.timedelta(minutes=2)
    start = min((at_et - dt.timedelta(minutes=1)).astimezone(UTC), latest)
    end = start + dt.timedelta(seconds=59)
    r = requests.get(f"https://api.exchange.coinbase.com/products/{product}/candles",
                     params={"granularity": 60, "start": start.isoformat(), "end": end.isoformat()},
                     headers=HEADERS, timeout=20)
    r.raise_for_status()
    rows = r.json()
    if not rows:
        raise ValueError("no candle returned")
    return float(rows[0][4])  # [time, low, high, open, close, volume]


def treasury_10y(today):
    y = today.year
    url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
           f"daily-treasury-rates.csv/{y}/all?type=daily_treasury_yield_curve"
           f"&field_tdr_date_value={y}&page&_format=csv")
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    rows = list(csv.DictReader(io.StringIO(r.text)))
    parsed = [(dt.datetime.strptime(x["Date"], "%m/%d/%Y").date(), float(x["10 Yr"])) for x in rows if x.get("10 Yr")]
    parsed.sort()
    return parsed


def ten_year(today, require_today):
    try:
        rows = treasury_10y(today)
        use = [r for r in rows if r[0] <= today]
        if require_today and (not use or use[-1][0] != today):
            raise ValueError("Treasury has not published today's yield yet")
        if len(use) >= 2:
            return {"value": f"{use[-1][1]:.2f}%", "changeBp": round((use[-1][1] - use[-2][1]) * 100),
                    "asOfDate": use[-1][0].isoformat(), "source": "US Treasury daily par yield curve"}
    except Exception as e:  # fall back to Yahoo ^TNX (quoted in percent)
        err = str(e)
    bars = [b for b in daily("^TNX") if b[0] <= today]
    if len(bars) < 2:
        raise ValueError(f"10Y unavailable ({err})")
    return {"value": f"{bars[-1][1]:.2f}%", "changeBp": round((bars[-1][1] - bars[-2][1]) * 100),
            "asOfDate": bars[-1][0].isoformat(), "source": "Yahoo Finance ^TNX (Treasury not available)"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["recap", "morning"])
    ap.add_argument("--only-if-et-hour", type=int,
                    help="scheduled mode: only run inside the mode's ET time window and only if today's file is missing or had errors (GitHub starts scheduled jobs up to an hour late, so an exact-hour check is not safe)")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()

    now = dt.datetime.now(ET)
    if a.only_if_et_hour is not None and not a.force:
        minutes = now.hour * 60 + now.minute
        lo, hi = (8 * 60, 12 * 60) if a.mode == "morning" else (16 * 60 + 10, 23 * 60 + 59)
        if not lo <= minutes <= hi:
            print(f"ET time {now:%H:%M} is outside the {a.mode} window; skipping")
            return 0
        prior = Path("prices") / f"{now.date().isoformat()}-{a.mode}.json"
        if prior.exists():
            try:
                finished = not json.loads(prior.read_text()).get("errors")
            except Exception:
                finished = False
            if finished:
                print(f"{prior} already exists with no errors; nothing to do")
                return 0
    today = now.date()
    if today.weekday() >= 5 and not a.force:
        print("Weekend; skipping")
        return 0

    errors, out = [], {"mode": a.mode, "reportDate": today.isoformat(),
                       "generatedAt": now.strftime("%Y-%m-%d %H:%M ET")}
    cutoff = now.replace(hour=8, minute=0, second=0, microsecond=0)
    when = now.replace(hour=16, minute=0, second=0, microsecond=0) if a.mode == "recap" else cutoff

    tick = {}
    for s in TICKERS:
        try:
            tick[s] = quote_close(s, today) if a.mode == "recap" else premarket(s, today, cutoff)
        except Exception as e:
            errors.append(f"{s}: {e}")
    if a.mode == "morning":
        errors += fill_missing_premarket(tick, today, cutoff)
    out["tickers"] = tick

    def index_quote(sym):
        if a.mode == "recap":
            return quote_close(sym, today)
        bars = [b for b in daily(sym) if b[0] < today]
        return {"close": round(bars[-1][1], 2), "changePct": pct(bars[-1][1], bars[-2][1])}

    def index_quote_nasdaq(code):
        rows = nasdaq_index_rows(code, today)
        use = [r for r in rows if (r[0] <= today if a.mode == "recap" else r[0] < today)]
        if a.mode == "recap" and (not use or use[-1][0] != today):
            raise ValueError(f"Nasdaq has no value for {today} yet (last: {use[-1][0] if use else None})")
        if len(use) < 2:
            raise ValueError("need two Nasdaq daily values")
        return {"close": round(use[-1][1], 2), "changePct": pct(use[-1][1], use[-2][1])}

    idx = []
    for name, sym in INDICES:
        try:
            q = index_quote_nasdaq("HXC") if sym == "^HXC" else index_quote(sym)
            idx.append({"name": name, "value": f"{q['close']:,.2f}", "changePct": q["changePct"]})
        except Exception as e:
            errors.append(f"{name}: {e}")
    out["indices"] = idx

    try:
        out["tenYear"] = ten_year(today, require_today=(a.mode == "recap"))
    except Exception as e:
        errors.append(f"10Y: {e}")

    cr = []
    for name, prod in CRYPTO:
        try:
            p = coinbase_price(prod, when)
            p0 = coinbase_price(prod, when - dt.timedelta(days=1))
            cr.append({"name": name, "price": f"${p:,.2f}", "changePct": pct(p, p0)})
        except Exception as e:
            errors.append(f"{name}: {e}")
    out["crypto"] = cr
    out["cryptoTime"] = f"{when.strftime('%-I:%M %p')} ET prices (Coinbase)"
    out["errors"] = errors

    if a.mode == "recap" and not tick:
        print("No ticker data for today; not writing a file")
        print(json.dumps(errors, indent=1))
        closed = bool(errors) and all("no bar for" in e for e in errors)
        if closed:
            print("Every ticker reports no bar for today: market closed (holiday). Nothing to do.")
            return 0
        print("FAILED: data could not be fetched (not a market holiday). Failing the run so it shows red in Actions.")
        try:  # diagnostics so the next log shows exactly what Yahoo returned
            print("DEBUG now (ET):", now.isoformat(), "| yfinance", yf.__version__)
            t = yf.Ticker("NVDA")
            print("DEBUG NVDA explicit-range tail:\n", t.history(start=(today - dt.timedelta(days=6)).isoformat(),
                  end=(today + dt.timedelta(days=1)).isoformat(), interval="1d", auto_adjust=False)[["Close"]].tail(4))
            print("DEBUG NVDA period=5d tail:\n", t.history(period="5d", interval="1d", auto_adjust=False)[["Close"]].tail(4))
            print("DEBUG NVDA 5m last bars:\n", t.history(period="2d", interval="5m", auto_adjust=False)[["Close"]].tail(3))
        except Exception as ex:
            print("DEBUG failed:", repr(ex))
        return 1

    path = Path("prices") / f"{today.isoformat()}-{a.mode}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(out, indent=2))
    print(f"wrote {path}; {len(tick)}/{len(TICKERS)} tickers, {len(errors)} errors")
    for e in errors:
        print("  ERROR", e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
