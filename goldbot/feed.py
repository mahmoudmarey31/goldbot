"""Price data.

Two layers:

1. Live quote: spot XAU/USD (Swissquote's public book, gold-api as backup).
   This is the number the bot shows and alerts on.

2. Bars: Twelve Data's XAU/USD series, which is already spot and therefore on
   the same scale as the live quote: it is used raw and his calibration offset
   does the rest of the mapping. Yahoo's continuous gold futures contract
   (GC=F) is the fallback and sits on a different scale, so for it alone each
   refresh measures the basis live (spot quote minus last futures close) and
   shifts the series onto the spot scale.

   The live basis sample is never applied to Twelve Data's bars. It moves with
   whatever the newest bar has done, so applying it moved every level with it:
   the 14:02 four-hour long printed a stop 4.4 points below what the same
   closed bars gave an hour later, with no bar in between.

A Dukascopy tick reader is kept as an optional source (bars_source=dukascopy)
for anyone who wants broker-tick fidelity; the default path needs no per-hour
downloads.
"""
import calendar
import json
import lzma
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) goldbot/1.0"}
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/%s"

# Which instrument the bot is watching. Gold came from Twelve Data's spot series
# with a futures fallback. Nasdaq 100 has no free Twelve Data symbol (NDX, US100
# and USTEC all answer "available starting with the Grow or Venture plan"), so
# the CME E-mini future is the only feed and his calibration is the only mapping
# onto his broker's chart.
STATE = {"provider": "twelvedata", "feed_symbol": "GC=F", "symbol": "XAUUSD"}


def configure(cfg):
    """Point the feed at the instrument in the config. Called once per process."""
    if cfg is None:
        return STATE
    STATE["provider"] = cfg.get("feed_provider", "twelvedata")
    STATE["feed_symbol"] = cfg.get("feed_symbol", "GC=F")
    STATE["symbol"] = cfg.get("symbol", "XAUUSD")
    STATE["yahoo_symbol"] = cfg.get("yahoo_symbol", "NQ=F")
    return STATE


KEEP_ON_SYMBOL_CHANGE = ("tg_offset", "last_plan_day", "last_eod_day", "trades", "ledger",
                         "position", "week", "review", "trade", "viewers")


PROBE = [
    ("yahoo_nq", "https://query1.finance.yahoo.com/v8/finance/chart/NQ%3DF?interval=5m&range=1d"),
    ("yahoo_ndx", "https://query1.finance.yahoo.com/v8/finance/chart/%5ENDX?interval=5m&range=1d"),
    ("cnbc_ndx", "https://quote.cnbc.com/quote-html-webservice/quote.htm?symbols=.NDX&requestMethod=quick&noform=1&partnerId=2&fund=1&exthrs=1&output=json"),
    ("tv_nq", "https://scanner.tradingview.com/symbol?symbol=CME_MINI%3ANQ1%21&fields=close,change"),
    ("jina_yahoo_nq", "https://r.jina.ai/https://query1.finance.yahoo.com/v8/finance/chart/NQ%3DF?interval=5m&range=1d"),
    ("stooq_nq_quote", "https://stooq.com/q/l/?s=nq.f&f=sd2t2ohlcv&e=csv"),
    ("stooq_nq_daily", "https://stooq.com/q/d/l/?s=nq.f&i=d"),
    ("nasdaq_ndx", "https://api.nasdaq.com/api/quote/NDX/info?assetclass=index"),
    ("fmp_demo", "https://financialmodelingprep.com/api/v3/quote/%5ENDX?apikey=demo"),
    ("av_demo", "https://www.alphavantage.co/query?function=GLOBAL_QUOTE&symbol=QQQ&apikey=demo"),
    ("td_nokey", "https://api.twelvedata.com/price?symbol=NDX"),
    ("finnhub_demo", "https://finnhub.io/api/v1/quote?symbol=QQQ&token=demo"),
]


def probe_sources():
    """Ask each free source for a Nasdaq number from this machine's address."""
    out = []
    for name, url in PROBE:
        row = {"source": name, "url": url, "ok": False, "status": None, "value": None,
               "note": None}
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=12) as resp:
                row["status"] = resp.status
                body = resp.read(200000).decode("utf-8", "replace")
            row["ok"] = True
            row["note"] = body[:220].replace("\n", " ")
            row["value"] = _probe_value(name, body)
        except urllib.error.HTTPError as exc:
            row["status"] = exc.code
            row["note"] = str(exc)
        except Exception as exc:  # noqa: BLE001
            row["note"] = "%s: %s" % (type(exc).__name__, exc)
        out.append(row)
    return out


def _probe_value(name, body):
    """The last price out of a probe body, or None."""
    try:
        if name.startswith("jina_yahoo"):
            start = body.find('{"chart"')
            if start < 0:
                return None
            body = body[start:]
        if name.startswith("yahoo") or name.startswith("jina_yahoo"):
            data = json.loads(body)
            res = (data.get("chart", {}).get("result") or [None])[0] or {}
            meta = res.get("meta") or {}
            if meta.get("regularMarketPrice") is not None:
                return meta["regularMarketPrice"]
            closes = ((res.get("indicators", {}).get("quote") or [{}])[0].get("close") or [])
            for value in reversed(closes):
                if value is not None:
                    return value
            return None
        if name in ("stooq_nq_quote", "stooq_ndx_quote"):
            line = body.strip().splitlines()[-1]
            parts = line.split(",")
            return float(parts[6]) if len(parts) > 6 else line
        if name == "stooq_nq_daily":
            line = body.strip().splitlines()[-1]
            return float(line.split(",")[4])
        if name == "cnbc_ndx":
            data = json.loads(body)
            rows = (data.get("QuickQuoteResult") or {}).get("QuickQuote") or []
            return rows[0].get("last") if rows else None
        if name == "tv_nq":
            data = json.loads(body)
            return data.get("close")
        if name == "nasdaq_ndx":
            data = json.loads(body)
            return ((data.get("data") or {}).get("primaryData") or {}).get("lastSalePrice")
        if name == "fmp_demo":
            data = json.loads(body)
            return data[0].get("price") if isinstance(data, list) and data else body[:120]
        if name == "av_demo":
            data = json.loads(body)
            return ((data.get("Global Quote") or {}).get("05. price"))
        if name == "td_nokey":
            data = json.loads(body)
            return data.get("price") or data.get("message")
        if name == "finnhub_demo":
            data = json.loads(body)
            return data.get("c") or data
    except Exception:  # noqa: BLE001
        return None
    return None


def ensure_symbol(store, cfg):
    """Wipe the bar cache when the stored one belongs to another instrument.

    Returns True when it wiped, so the caller can push the clean state up before
    the process restarts and restores the old blob.
    """
    sym = str(cfg.get("symbol", "XAUUSD"))
    if store.get("bars_symbol") == sym:
        return False
    store.wipe_prices(KEEP_ON_SYMBOL_CHANGE)
    store.set("bars_symbol", sym)
    return True
SWISS = "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAU/USD"
GOLDAPI = "https://api.gold-api.com/price/XAU"
DUKA = "https://datafeed.dukascopy.com/datafeed/XAUUSD/{y}/{m:02d}/{d:02d}/{h:02d}h_ticks.bi5"

TF_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600,
              "4h": 14400, "1d": 86400, "1w": 604800,
              # a month is not a fixed number of seconds: this value is only a
              # fallback, and bar_closed reads the calendar for 1M
              "1M": 2592000}
WEEK_ANCHOR = 345600  # 1970-01-05, a Monday
YF = {"5m": ("5m", "5d"), "15m": ("15m", "20d"), "1h": ("60m", "60d"),
      "4h": ("60m", "60d"), "1d": ("1d", "1y"), "1w": ("1wk", "5y"),
      "1M": ("1mo", "10y")}
# Ceiling on how long a cached frame may live: one bar. The real gate is
# _is_current - a frame is refetched when a newer bar has closed, not on a
# timer, or the daily API budget goes on bars that cannot have changed.
CACHE_TTL = {tf: secs for tf, secs in TF_SECONDS.items()}
# How far the newest bar's close may sit from the live quote before the feed is
# called out of step. The figure used to be 15 against a gap that counted the
# sample twice, so this is the same real distance.
STRESS_GAP_POINTS = 7.5


def _get(url, timeout=8, tries=2):
    """Fetch, with a second Yahoo host and a slower retry when it says 429.

    Yahoo answers a datacenter address with 429 in bursts; the second host and
    the longer pause are what got a quote back after the first refusal.
    """
    last = None
    for attempt in range(tries):
        target = url
        if attempt and "query1.finance.yahoo.com" in url:
            target = url.replace("query1.finance.yahoo.com", "query2.finance.yahoo.com")
        try:
            req = urllib.request.Request(target, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise
            last = exc
            time.sleep((3.0 if exc.code == 429 else 0.8) * (attempt + 1))
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(0.8 * (attempt + 1))
    raise last


# --------------------------------------------------------------------- quote
def live_price():
    """Last price on the feed's own scale. dict(price,bid,ask,source,ts) or None."""
    if STATE["provider"] == "cnbc":
        return _cnbc_quote() or _yahoo_quote()
    if STATE["provider"] == "yahoo":
        return _yahoo_quote()
    try:
        data = json.loads(_get(SWISS, timeout=8, tries=2))
        for block in data:
            for prof in block.get("spreadProfilePrices", []):
                if prof.get("spreadProfile") == "elite" and prof.get("bid") and prof.get("ask"):
                    return {"price": (prof["bid"] + prof["ask"]) / 2.0, "bid": prof["bid"],
                            "ask": prof["ask"], "source": "swissquote", "ts": time.time()}
    except Exception:
        pass
    try:
        data = json.loads(_get(GOLDAPI, timeout=8, tries=2))
        price = float(data["price"])
        return {"price": price, "bid": price, "ask": price, "source": "gold-api", "ts": time.time()}
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------- bars
def resample(bars, tf, anchor=0):
    step = TF_SECONDS[tf]
    out = []
    cur = None
    for b in bars:
        key = ((b[0] - anchor) // step) * step + anchor
        if cur is None or cur[0] != key:
            if cur:
                out.append(tuple(cur))
            cur = [key, b[1], b[2], b[3], b[4], b[5]]
        else:
            if b[2] > cur[2]:
                cur[2] = b[2]
            if b[3] < cur[3]:
                cur[3] = b[3]
            cur[4] = b[4]
            cur[5] += b[5]
    if cur:
        out.append(tuple(cur))
    return out


# ------------------------------------------------------------------- CNBC
# CNBC's chart service carries the CME Nasdaq-100 future (@ND.1, the same
# contract as Yahoo's NQ=F: identical day high/low/open) around the clock. It
# serves one-minute bars for two sessions, five-minute bars for ten days, and
# native daily and weekly bars. Intraday frames above 5m are built from the
# five-minute bars so they share one clock; the weekly frame is CNBC's own.
CNBC_CHART = "https://ts-api.cnbc.com/harmony/app/charts/%s.json?symbol=%s&interval=%s&exthrs=1&realTime=true"
CNBC_QUOTE = ("https://quote.cnbc.com/quote-html-webservice/quote.htm?symbols=%s"
              "&requestMethod=quick&noform=1&partnerId=2&fund=1&exthrs=1&output=json")
_CNBC_MEMO = {}


def _cnbc_symbol():
    return urllib.parse.quote(STATE.get("feed_symbol") or "@ND.1", safe="")


def _cnbc_chart(rng, interval):
    key = (rng, interval, STATE.get("feed_symbol"))
    hit = _CNBC_MEMO.get(key)
    if hit and time.time() - hit[0] < 20:
        return hit[1]
    data = json.loads(_get(CNBC_CHART % (rng, _cnbc_symbol(), interval), timeout=20, tries=3))
    rows = (data.get("barData") or {}).get("priceBars") or []
    bars = []
    for r in rows:
        try:
            ts = int(r["tradeTimeinMills"]) // 1000
            bars.append((ts, float(r["open"]), float(r["high"]), float(r["low"]),
                         float(r["close"]), 0.0))
        except (KeyError, TypeError, ValueError):
            continue
    if not bars:
        raise RuntimeError("cnbc returned no bars for %s/%s" % (rng, interval))
    bars.sort()
    _CNBC_MEMO[key] = (time.time(), bars)
    return bars


def _weekend_print(ts):
    """True for a bar stamped while the CME is shut: Friday 22:00 UTC to Sunday 22:00 UTC."""
    dt = datetime.fromtimestamp(ts, timezone.utc)
    wd, hr = dt.weekday(), dt.hour
    return (wd == 4 and hr >= 22) or wd == 5 or (wd == 6 and hr < 22)


def cnbc_bars(tf, cfg):
    if tf == "1w":
        return _cnbc_chart("5Y", "1W")
    five = [b for b in _cnbc_chart("5D", "5") if not _weekend_print(b[0])]
    if tf == "5m":
        return five
    anchor = {"4h": int(cfg.get("h4_anchor_utc_hour", 0)) * 3600,
              "1d": int(cfg.get("day_anchor_utc_hour", 0)) * 3600}.get(tf, 0)
    out = resample(five, tf, anchor)
    # the oldest bucket is cut short by the ten-day window: a half candle would
    # read as a real one, so it is dropped
    if out and five[0][0] > out[0][0]:
        out = out[1:]
    if tf == "1d":
        # the hour of Sunday-evening trading is Monday's candle, not a day of
        # its own: an index CFD has no Sunday candle
        merged = []
        for b in out:
            if merged and datetime.fromtimestamp(merged[-1][0], timezone.utc).weekday() == 6:
                sun = merged.pop()
                b = (b[0], sun[1], max(sun[2], b[2]), min(sun[3], b[3]), b[4], sun[5] + b[5])
            merged.append(b)
        out = merged
    return out


def _cnbc_quote():
    """The future's last price from CNBC's quote service, or None."""
    try:
        data = json.loads(_get(CNBC_QUOTE % _cnbc_symbol(), timeout=10, tries=2))
        row = ((data.get("QuickQuoteResult") or {}).get("QuickQuote") or [{}])[0]
        price = float(row["last"])
        ts = float(row.get("last_time_msec") or 0) / 1000.0 or time.time()
    except Exception:  # noqa: BLE001
        return None
    return {"price": price, "bid": price, "ask": price, "source": "cnbc", "ts": ts}


def _yahoo_quote():
    """The futures feed's own last price, for an instrument with no spot series."""
    try:
        bars, meta = fetch_yahoo("5m", with_meta=True)
    except Exception:
        return None
    price = meta.get("regularMarketPrice")
    if price is None and bars:
        price = bars[-1][4]
    if price is None:
        return None
    return {"price": float(price), "bid": float(price), "ask": float(price),
            "source": "yahoo", "ts": time.time()}


def fetch_yahoo(tf, symbol=None, with_meta=False):
    """Bars in the feed's own space for one timeframe."""
    interval, rng = YF[tf]
    default = STATE.get("yahoo_symbol", "NQ=F") if STATE["provider"] == "cnbc" else STATE["feed_symbol"]
    sym = urllib.parse.quote(symbol or default, safe="")
    url = "%s?interval=%s&range=%s" % (YAHOO % sym, interval, rng)
    data = json.loads(_get(url, timeout=15, tries=3))
    res = (data.get("chart", {}).get("result") or [None])[0]
    if not res:
        raise RuntimeError("yahoo returned no chart for %s" % tf)
    stamps = res.get("timestamp") or []
    quote = (res.get("indicators", {}).get("quote") or [{}])[0]
    bars = []
    for i, ts in enumerate(stamps):
        o = quote["open"][i]
        h = quote["high"][i]
        l = quote["low"][i]
        c = quote["close"][i]
        if None in (o, h, l, c):
            continue
        bars.append((int(ts), float(o), float(h), float(l), float(c), 0.0))
    if with_meta:
        return bars, (res.get("meta") or {})
    return bars


TD_INTERVAL = {"5m": "5min", "15m": "15min", "1h": "1h", "4h": "4h", "1d": "1day",
               "1w": "1week", "1M": "1month"}
TD_SIZE = {"5m": 300, "15m": 300, "1h": 300, "4h": 300, "1d": 250, "1w": 120, "1M": 60}


def _is_daily_cap(exc):
    """True when twelve data says the day's credits are gone, so retrying is waste."""
    text = str(exc).lower()
    return "run out of api credits" in text or "credits for the day" in text


def _next_utc_midnight(now_ts):
    """When the free plan's daily budget comes back: 00:00 UTC, 02:00 in Cairo."""
    dt = datetime.utcfromtimestamp(now_ts)
    nxt = datetime(dt.year, dt.month, dt.day) + timedelta(days=1)
    return int(calendar.timegm(nxt.timetuple()))


def fetch_td(tf, key, timeout=20):
    """Bars for one timeframe straight off Twelve Data, on the spot scale already.

    This is the live source: no futures basis, no ten minute delay. Costs one
    API credit per timeframe, and the free plan allows eight a minute.
    """
    interval = TD_INTERVAL[tf]
    url = ("https://api.twelvedata.com/time_series?symbol=XAU/USD&interval=%s"
           "&outputsize=%d&timezone=UTC&apikey=%s" % (interval, TD_SIZE[tf], key))
    try:
        raw = _get(url, timeout=timeout, tries=2)
    except Exception as exc:  # noqa: BLE001
        # the body says which limit was hit: a spent daily budget must stop the
        # retries until it resets, not cost two attempts every five minutes
        body = ""
        try:
            body = (exc.read() or b"").decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            body = ""
        raise RuntimeError("twelvedata: %r %s" % (exc, body[:200]))
    data = json.loads(raw)
    if data.get("status") == "error":
        raise RuntimeError("twelvedata: %s" % (data.get("message") or "error"))
    values = data.get("values") or []
    if not values:
        raise RuntimeError("twelvedata: no bars for %s" % tf)
    bars = []
    for v in reversed(values):
        stamp = v["datetime"]
        fmt = "%Y-%m-%d %H:%M:%S" if len(stamp) > 10 else "%Y-%m-%d"
        ts = calendar.timegm(time.strptime(stamp, fmt))
        bars.append((int(ts), float(v["open"]), float(v["high"]), float(v["low"]),
                     float(v["close"]), 0.0))
    return bars


def basis_shift(pinned, spot, fut_last, fut_ts, drift_limit=10.0):
    """Futures-to-spot shift, held still and only nudged when the market is calm.

    Yahoo's futures feed runs about ten minutes behind. The gap between it and
    spot therefore contains that ten minutes of price action, so during a move a
    fresh estimate is not the basis at all, it is the move. Averaging such
    samples lets the ladder chase the price, which is worse than useless. So the
    shift is kept unless a new sample lands close to it, which only happens when
    the market is quiet, and the distance that remains is reported as stress.
    """
    if not spot or fut_last is None or fut_ts is None:
        return 0.0, pinned, "none"
    sample = float(spot) - float(fut_last)
    if pinned.get("bar_ts") == fut_ts and pinned.get("value") is not None:
        return float(pinned["value"]), pinned, "pinned"
    if pinned.get("value") is None:
        return sample, {"value": sample, "bar_ts": fut_ts, "updated_ts": fut_ts}, "first"
    value = float(pinned["value"])
    if abs(sample - value) <= drift_limit:
        value = sample                      # calm enough for this sample to mean something
        src = "new_bar"
    else:
        src = "held"
    return value, {"value": value, "bar_ts": fut_ts, "updated_ts": fut_ts}, src


def level_shift(source, live_shift):
    """The shift applied to bars before any level is read from them.

    Twelve Data's bars are spot, the same scale as the broker quote he
    calibrated against, so they are used raw: his offset is the only mapping.
    Only the futures feed sits on a different scale and needs aligning.
    """
    if STATE["provider"] in ("yahoo", "cnbc"):
        # one feed for both quote and bars: there is no second scale to align,
        # so his calibration offset is the only mapping and nothing else moves
        return 0.0
    if source == "td":
        return 0.0
    return float(live_shift or 0.0)


def log_residual(store, source, spot, bar_close, bar_ts):
    """Remember how far the feed's own quote sits from its newest bar.

    Never shown to him. It is kept so a calibration that has gone stale shows
    up as a growing constant instead of as levels that quietly stop matching.
    """
    if spot is None or bar_close is None:
        return None
    value = round(float(spot) - float(bar_close), 4)
    hist = store.get("feed_residual") or []
    if hist and hist[-1].get("bar_ts") == bar_ts:
        hist[-1].update({"ts": int(time.time()), "residual": value, "source": source})
    else:
        hist.append({"ts": int(time.time()), "bar_ts": bar_ts,
                     "residual": value, "source": source})
    store.set("feed_residual", hist[-100:])
    return value


def _yahoo_bars(tf, cfg):
    """One frame of bars from the configured provider (CNBC first, Yahoo behind it)."""
    if STATE["provider"] == "cnbc":
        try:
            return cnbc_bars(tf, cfg)
        except Exception as exc:  # noqa: BLE001
            log = cfg.get("_log")
            if callable(log):
                log("cnbc bars failed for %s (%r), asking yahoo" % (tf, exc))
    fresh = fetch_yahoo(tf)
    if tf == "4h":
        fresh = resample(fresh, "4h", int(cfg["h4_anchor_utc_hour"]) * 3600)
    return fresh


def bar_closed(tf, ts, now_ts=None):
    """Whether one bar has fully closed, by the calendar where the frame needs it.

    A month is 28 to 31 days, so no fixed number of seconds can decide it: a
    monthly bar is closed when its month is behind the current one, which keeps
    the month in progress out of every CRT.
    """
    now_ts = now_ts or time.time()
    if tf == "1M":
        a = datetime.utcfromtimestamp(int(ts))
        b = datetime.utcfromtimestamp(int(now_ts))
        return (a.year, a.month) < (b.year, b.month)
    return int(ts) + TF_SECONDS[tf] <= now_ts


def _newest_closed_start(tf, now_ts):
    """Start of the newest bar that has fully closed on this timeframe."""
    bar = TF_SECONDS[tf]
    if tf == "1w":
        return WEEK_ANCHOR + ((int(now_ts) - WEEK_ANCHOR) // bar - 1) * bar
    if tf == "1M":
        dt = datetime.utcfromtimestamp(int(now_ts))
        year, month = (dt.year, dt.month - 1) if dt.month > 1 else (dt.year - 1, 12)
        return int(calendar.timegm(datetime(year, month, 1).timetuple()))
    return (int(now_ts) // bar - 1) * bar


def _is_current(tf, rows, now_ts=None):
    """True when the cache already holds the newest closed bar."""
    now_ts = now_ts or time.time()
    closed = [int(r[0]) for r in (rows or []) if bar_closed(tf, r[0], now_ts)]
    return bool(closed) and closed[-1] >= _newest_closed_start(tf, now_ts)


# The first copy of a bar that a provider hands over right after its close can
# still be revised: the 05:00 hourly bar read 3787.09 high at 06:02 and 3792.50
# at 06:12. Inside this window a higher frame is refetched instead of trusted,
# so a provisional bar cannot stand for a whole hour and hide a completed CRT.
SETTLE_SECONDS = 15 * 60
TD_BACKOFF_SECONDS = 3 * 60   # do not hammer a provider that is refusing
FUTURES_BACKOFF_SECONDS = 5 * 60   # the futures fallback 429s when hit every cycle
TD_MINUTE_CAP = 7             # twelve data allows 8 a minute; keep one spare
TD_DAILY_CAP = 800            # the free plan's day, counted in UTC like the provider
TD_PUSH_RESERVE = 30          # credits held back so the 08:00 plan and 22:00 EOD always fit
PUSH_CALLERS = ("plan", "eod")   # the only callers allowed to spend the reserve


class BudgetDeferred(Exception):
    """Our own per-minute credit budget is spent for this frame."""
SETTLE_FRAMES = ("1h", "4h", "1d", "1w")


def _settling(tf, rows, now_ts, store=None):
    """True once, when a higher frame's bar is old enough to be final.

    A bar can be revised in the minutes after it closes, so the frame is read
    again once the revision window has passed. Before that the bar is used as it
    stands, and after that one re-read it is trusted: refetching it on every
    five-minute cycle cost three credits a boundary for the same answer.
    """
    if tf not in SETTLE_FRAMES or not rows:
        return False
    newest = max(int(r[0]) for r in rows)
    age = now_ts - (newest + TF_SECONDS[tf])
    if age < SETTLE_SECONDS:
        return False
    if store is not None and not hasattr(store, "get"):
        return False
    if store is not None and store.get("settled_%s" % tf) == newest:
        return False
    if store is not None:
        store.set("settled_%s" % tf, newest)
    return True


def _bars_for(store, tf, source, fetch, now_ts=None, caller="cycle"):
    """Cached bars for one timeframe, kept apart per source."""
    now_ts = now_ts or time.time()
    key = "%s|%s" % (tf, source)
    cached = store.tf_bars(key, CACHE_TTL[tf])
    hit = cached is not None and _is_current(tf, cached, now_ts)
    if hit and _settling(tf, cached, now_ts, store):
        hit = False
    if hit:
        _trace(store, tf, source, False, cached, now_ts)
        return cached
    if source == "td" and not _td_take(store, now_ts, caller):
        # our own minute budget is spent. A frame we already hold is still true
        # and still twelve data, so serve it even if it is a bar old: taking a
        # 429 here would throw the whole bundle onto the fallback and silence
        # a plan for no reason.
        held = cached if cached is not None else store.tf_bars(key, 10 ** 9)
        if held:
            _trace(store, tf, source, False, held, now_ts)
            return held
        raise BudgetDeferred("%s has no stored twelve data bars" % tf)
    try:
        fresh = fetch()
    except Exception as exc:  # noqa: BLE001
        if source == "td" and cached is not None and _is_minute_cap(exc):
            # a minute-cap hit is not an outage: the cache is still ours and true
            _trace(store, tf, source, False, cached, now_ts)
            return cached
        raise
    store.save_tf_bars(key, fresh)
    _trace(store, tf, source, True, fresh, now_ts)
    return fresh


def _is_minute_cap(exc):
    text = str(exc)
    return "429" in text or "current minute" in text


def _td_day(now_ts):
    return datetime.utcfromtimestamp(now_ts).strftime("%Y-%m-%d")


def td_ledger(store, now_ts=None):
    """Today's twelve data spend, by frame and by caller, in UTC like the provider."""
    now_ts = now_ts or time.time()
    led = store.get("td_credits") or {}
    if led.get("day") != _td_day(now_ts):
        led = {"day": _td_day(now_ts), "total": 0, "frames": {}, "callers": {}}
    led.setdefault("total", 0)
    led.setdefault("frames", {})
    led.setdefault("callers", {})
    return led


def td_spend(store, tf, caller, now_ts=None, n=1):
    """Count one credit against the day. Every attempt the provider sees is one."""
    now_ts = now_ts or time.time()
    led = td_ledger(store, now_ts)
    led["total"] = int(led.get("total") or 0) + n
    led["frames"][tf] = int(led["frames"].get(tf) or 0) + n
    led["callers"][caller] = int(led["callers"].get(caller) or 0) + n
    store.set("td_credits", led)
    return led


def _paid(fetch, store, tf, caller, now_ts):
    """A fetch that costs a credit: the ledger is written even when it fails."""
    def run():
        try:
            return fetch()
        finally:
            td_spend(store, tf, caller, now_ts)
    return run


def _td_take(store, now_ts, caller="cycle"):
    """Reserve one twelve data credit in the current minute."""
    if not hasattr(store, "get") or not hasattr(store, "set"):
        return True                      # a stub store tracks nothing
    led = td_ledger(store, now_ts)
    cap = TD_DAILY_CAP - (0 if caller in PUSH_CALLERS else TD_PUSH_RESERVE)
    if int(led.get("total") or 0) >= cap:
        return False                     # the day is spent: a push keeps its reserve
    slot = store.get("td_minute") or {}
    ts = int(now_ts or time.time())
    if not slot or ts - int(slot.get("ts") or 0) >= 60:
        slot = {"ts": ts, "n": 0}
    if int(slot.get("n") or 0) >= TD_MINUTE_CAP:
        return False
    slot["n"] = int(slot.get("n") or 0) + 1
    store.set("td_minute", slot)
    return True


def _trace(store, tf, source, refetched, rows, now_ts):
    """One line per frame per cycle, so a late signal can be explained later."""
    try:
        now_ts = now_ts or time.time()
        closed = [int(r[0]) for r in (rows or []) if int(r[0]) + TF_SECONDS[tf] <= now_ts]
        log = store.get("fetch_trace") or []
        log.append({"ts": int(now_ts), "tf": tf, "src": source, "refetched": bool(refetched),
                    "newest_closed": closed[-1] if closed else None,
                    "expected": _newest_closed_start(tf, now_ts)})
        store.set("fetch_trace", log[-80:])
    except Exception:  # noqa: BLE001 - tracing must never break the feed
        pass


def bars_bundle(store, cfg, now_ts=None, cache_only=False, caller="cycle"):
    """Dict of timeframe -> completed bars, already shifted onto the spot scale.

    Also carries '_shift' (the futures-to-spot shift applied) and '_quote'.

    cache_only serves the bars already on disk and fetches nothing: answering a
    command costs no provider credits, the five-minute market cycle owns them.
    """
    now_ts = now_ts or time.time()
    quote = live_price()
    spot = quote["price"] if quote else None
    # One source per bundle: the two feeds live on different scales, so mixing
    # them in one ladder would put levels tens of points off the chart.
    td_key = cfg.get("twelvedata_key")
    log = cfg.get("_log")
    raw, source = {}, "yahoo"
    # a provider that is down or refusing us does not get asked every cycle:
    # twelve data answered every endpoint with 500 "Quota API is not available"
    # at 07:47, and each retry cost the cycle half a minute
    down_until = float(store.get("td_down_until") or 0)
    if cache_only:
        # read what is on disk, twelve data first so one bundle stays on one
        # source; nothing here talks to a provider
        for tf in YF:
            held = store.tf_bars("%s|td" % tf, 10 ** 9)
            if held:
                raw[tf] = held
                source = "td"
        if not raw:
            for tf in YF:
                held = store.tf_bars(tf, 10 ** 9)
                if held:
                    raw[tf] = held
    elif STATE["provider"] == "twelvedata" and td_key and now_ts >= down_until:
        raw, failed = {}, None
        for tf in YF:                      # 5m first: the frame that decides latency
            try:
                raw[tf] = _bars_for(store, tf, "td",
                                    _paid(lambda tf=tf: fetch_td(tf, td_key), store, tf,
                                          caller, now_ts), now_ts, caller)
            except Exception as exc:  # noqa: BLE001
                failed = exc
                break
        if failed is None:
            source = "td"
            if down_until:
                store.set("td_down_until", 0)
                if callable(log):
                    log("twelvedata is answering again")
        else:
            # never mix the two providers in one bundle: one frame we cannot
            # serve from twelve data puts the whole batch on the fallback
            if _is_daily_cap(failed):
                wait = max(1, _next_utc_midnight(now_ts) - int(now_ts))
            else:
                wait = 0 if isinstance(failed, BudgetDeferred) else (
                    60 if _is_minute_cap(failed) else TD_BACKOFF_SECONDS)
            if wait:
                store.set("td_down_until", int(now_ts) + wait)
            if callable(log):
                log("twelvedata unavailable (%r), using the futures feed" % (failed,))
            raw = {}
    stale_reason = None
    if not raw:
        down_until = float(store.get("futures_down_until") or 0)
        if now_ts < down_until:
            stale_reason = "futures feed backing off (%ds left)" % int(down_until - now_ts)
        else:
            try:
                raw = {tf: _bars_for(store, tf, "yahoo", lambda tf=tf: _yahoo_bars(tf, cfg), now_ts)
                       for tf in YF}
            except Exception as exc:  # noqa: BLE001
                store.set("futures_down_until", int(now_ts) + FUTURES_BACKOFF_SECONDS)
                stale_reason = "futures feed down: %r" % (exc,)
                if callable(log):
                    log("futures feed down (%r), backing off %ds" % (exc, FUTURES_BACKOFF_SECONDS))
        if not raw:
            # no provider answered: serve the bars already on disk, marked out of
            # step, so a dead feed cannot kill the alert cycle or the snapshot.
            # Every consumer of a stressed bundle already refuses to quote numbers.
            for tf in YF:
                held = store.tf_bars("%s|td" % tf, 10 ** 9) or store.tf_bars(tf, 10 ** 9)
                if held:
                    raw[tf] = held
                    source = "cache"
            if not raw:
                raise RuntimeError("no bars at all: %s" % (stale_reason or "providers failed"))

    fut_last = raw["5m"][-1][4] if raw.get("5m") else None
    fut_last_ts = raw["5m"][-1][0] if raw.get("5m") else None
    basis_key = "basis_est_" + source
    live_shift, record, basis_src = basis_shift(store.get(basis_key) or {}, spot, fut_last, fut_last_ts)
    if basis_src in ("new_bar", "first", "held") and not cache_only:
        store.set(basis_key, record)
    # the live sample is a measurement, not a mapping: it must not move a level
    shift = level_shift(source, live_shift)
    residual = log_residual(store, source, spot, fut_last, fut_last_ts)

    out = {}
    for tf, bars in raw.items():
        out[tf] = [(b[0], b[1] + shift, b[2] + shift, b[3] + shift, b[4] + shift, b[5])
                   for b in bars]
    out["_shift"] = shift
    out["_live_shift"] = live_shift
    out["_residual"] = residual
    out["_basis_source"] = basis_src
    out["_futures"] = fut_last
    out["_futures_ts"] = fut_last_ts
    # how far the newest bar sits from the live price, and how old it is: a
    # lagging feed during a spike puts every level tens of points off the chart
    age = (now_ts - fut_last_ts) if fut_last_ts else None
    gap = ((spot - (fut_last + shift))
           if (spot is not None and fut_last is not None) else None)
    out["_newest_age_s"] = age
    out["_gap_to_spot"] = gap
    reasons = []
    if stale_reason:
        reasons.append("مفيش بارات جديدة من الفيد: %s" % stale_reason)
    if STATE["provider"] == "twelvedata" and td_key and source != "td":
        # the fallback feed sits on a different scale: its daily high read 3867
        # against Twelve Data's 3852 on the same day, so its levels are not his
        reasons.append("الفييد الاحتياطي شغال، ومستوياته مش على مقياس شارتك")
    if gap is not None and abs(gap) > float(cfg.get("stress_gap_points", STRESS_GAP_POINTS)):
        reasons.append("newest bar sits %.1f points from the live price" % gap)
    behind = []
    for tf, bars in raw.items():
        closed = [int(b[0]) for b in bars if int(b[0]) + TF_SECONDS[tf] <= now_ts]
        if not closed or closed[-1] < _newest_closed_start(tf, now_ts):
            behind.append(tf)
        if not closed or closed[-1] < _newest_closed_start(tf, now_ts) - TF_SECONDS[tf]:
            # a frame that never came back after the outage: its levels are old
            reasons.append("%s مش محدث" % tf)
    out["_stressed"] = bool(reasons)
    out["_stress_reason"] = "; ".join(reasons)
    out["_quote"] = quote
    out["_source"] = source
    out["_cache_only"] = bool(cache_only)
    # a command answered from cache can be one bar behind; say so rather than
    # present a stale bar as the current one
    out["_behind"] = behind if cache_only else []
    out["_now"] = now_ts
    drop_stub_bars(out, log=log, now_ts=now_ts)
    return out


# His rule, 11 Dec 23:45: a daily bar with no trading inside it is not a bar.
# This feed publishes Saturday and Sunday daily bars: 5 Dec ran 13.34 points and
# 6 Dec 3.31, against weekday ranges of 40 to 158, and such a stub would become
# candle one of Monday's daily CRT and the "yesterday" low.
STUB_ENTRY = {"1d": "1h", "1w": "4h", "1M": "1w"}
STUB_RANGE_SHARE = 0.25      # the fallback's fraction of the median: my number
# the range and extremes tests were named for the daily bar, so they run there
# only; on the weekly and monthly frames a bar the history cannot judge stays
STUB_MEDIAN_FRAMES = ("1d",)
STUB_EXTREME_FRAMES = ("1d",)
STUB_EXTREME_TOL = 0.05      # a rounding hair, not a rule of his: mine


def drop_stub_bars(bundle, log=None, now_ts=None):
    """Remove higher-frame bars that are not bars.

    Three tests, and the log names whichever one fires:

    coverage  the entry frame's history reaches across the bar's window and not
              one entry bar sits inside it: the market was shut, so it is a stub.
    median    a range under a quarter of the last twenty bars' median. His
              number, and it runs on every daily bar, which is what catches the
              frozen Saturday and Sunday placeholders this feed publishes.
    extremes  the bar does not hold its own day's high and low. The daily bar
              here has read 3703.16 while the hourly bars of that same day
              reached 3739.52, and a bar missing the day's real extremes cannot
              be the previous-day level. The session hour the provider stamps is
              not the hour it starts at, so the window is tried at every offset
              before the bar is called wrong.

    An open bar is never judged: its day is still filling, so its range is small
    and its extremes unfinished, and dropping it would shift every "yesterday"
    reading onto the wrong day.
    """
    for htf, ltf in STUB_ENTRY.items():
        series = bundle.get(htf)
        entry = bundle.get(ltf)
        if not series or not entry or len(series) < 3:
            continue
        step = float(TF_SECONDS[htf])
        lstep = float(TF_SECONDS[ltf])
        e_start = float(entry[0][0])
        e_end = float(entry[-1][0]) + lstep
        ranges = sorted(float(b[2]) - float(b[3]) for b in series[-20:])
        median = ranges[len(ranges) // 2] if ranges else 0.0
        keep = []
        for b in series:
            start = float(b[0])
            end = start + step
            if now_ts is not None and end > float(now_ts):
                keep.append(b)                  # still filling: not judged
                continue
            covered = e_start <= start and e_end >= end
            inside = [x for x in entry if start <= float(x[0]) < end]
            if covered and not inside:
                if log:
                    log("stub dropped %s %d: no %s bars inside it (coverage test)"
                        % (htf, int(b[0]), ltf))
                continue
            if (htf in STUB_MEDIAN_FRAMES and median
                    and (float(b[2]) - float(b[3])) < STUB_RANGE_SHARE * median):
                if log:
                    log("stub dropped %s %d: range %.2f under a quarter of the median %.2f "
                        "(median test)" % (htf, int(b[0]), float(b[2]) - float(b[3]), median))
                continue
            if inside and htf in STUB_EXTREME_FRAMES:
                miss = _missing_extremes(b, entry, step, lstep)
                if miss:
                    if log:
                        log("stub dropped %s %d: high %.2f low %.2f but the %s bars of its "
                            "day reached high %.2f low %.2f (extremes test)"
                            % (htf, int(b[0]), miss[0], miss[1], ltf, miss[2], miss[3]))
                    continue
            keep.append(b)
        bundle[htf] = keep
    return bundle


def _missing_extremes(bar, entry, step, lstep):
    """(high, low, entry high, entry low) when no session window explains the bar.

    None when some window does hold the bar's high and low, or when no window
    has entry bars in it to compare against. The provider stamps one session
    hour and starts at another, so the offsets the cross-frame guard already
    tries are tried here too, and a bar is only called wrong when every window
    that has bars in it disagrees.
    """
    start = float(bar[0])
    high, low = float(bar[2]), float(bar[3])
    # the stamp is not where the session starts: this feed's daily bars are
    # explained by a session opening three or four hours before their stamp, so
    # the day is tried at those hours and the bar is only wrong when every one
    # of them disagrees. Nothing forward: a bar cannot borrow the next day.
    offsets = [0, -int(lstep), -2 * int(lstep), -3 * int(lstep), -4 * int(lstep)]
    worst = None
    for off in offsets:
        w0 = start + off
        w1 = w0 + step
        win = [x for x in entry if w0 <= float(x[0]) < w1]
        if not win:
            continue
        e_high = max(float(x[2]) for x in win)
        e_low = min(float(x[3]) for x in win)
        if high >= e_high - STUB_EXTREME_TOL and low <= e_low + STUB_EXTREME_TOL:
            return None                       # this window explains the bar
        short = max(e_high - high, low - e_low)
        # the numbers in the log are the bar's own stamped day, not whichever
        # shifted window disagreed hardest: that is the day he asked about
        if off == 0 or worst is None:
            worst = (high, low, e_high, e_low, short)
    if worst is None:
        return None
    return worst[:4]


def closed_bars(bundle, tf):
    """Bars of one timeframe that have finished. The in-progress bar is excluded."""
    now_ts = bundle.get("_now") or time.time()
    return [b for b in (bundle.get(tf) or []) if bar_closed(tf, b[0], now_ts)]


def warm_cache(store, cfg):
    """Force a refresh of every timeframe the ladders use."""
    for tf in YF:
        try:
            fresh = _yahoo_bars(tf, cfg)
            store.save_tf_bars(tf, fresh)
        except Exception as exc:  # noqa: BLE001
            print("refresh failed for %s: %r" % (tf, exc))
    return True


# ---------------------------------------------- optional: Dukascopy tick path
def market_open(dt):
    wd = dt.weekday()
    if wd == 5:
        return False
    if wd == 4 and dt.hour >= 21:
        return False
    if wd == 6 and dt.hour < 22:
        return False
    return True


def fetch_hour(hour_dt):
    url = DUKA.format(y=hour_dt.year, m=hour_dt.month, d=hour_dt.day, h=hour_dt.hour)
    raw = _get(url, timeout=20, tries=2)
    if not raw:
        return []
    data = lzma.decompress(raw)
    base = int(hour_dt.replace(tzinfo=timezone.utc).timestamp())
    agg = {}
    for i in range(len(data) // 20):
        off, _ask, bid, _av, _bv = struct.unpack(">IIIff", data[i * 20:(i + 1) * 20])
        price = bid / 1000.0
        if price <= 0:
            continue
        ts = base + off // 1000
        minute = ts - ts % 60
        bar = agg.get(minute)
        if bar is None:
            agg[minute] = [price, price, price, price, 1]
        else:
            bar[1] = max(bar[1], price)
            bar[2] = min(bar[2], price)
            bar[3] = price
            bar[4] += 1
    return [(m, v[0], v[1], v[2], v[3], v[4]) for m, v in sorted(agg.items())]


def update_bars(store, days=12, workers=4, log=None):
    """Optional tick backfill into bars_1m (only used when bars_source=dukascopy)."""
    now = datetime.now(timezone.utc).replace(tzinfo=None, minute=0, second=0, microsecond=0)
    hour = now - timedelta(days=days)
    done = 0
    while hour < now:
        key = hour.strftime("%Y%m%d%H")
        if store.hour_status(key) is None:
            if market_open(hour):
                try:
                    rows = fetch_hour(hour)
                    if rows:
                        store.insert_bars(rows)
                        store.mark_hour(key, "ok")
                        done += 1
                    else:
                        store.mark_hour(key, "empty")
                except urllib.error.HTTPError:
                    store.mark_hour(key, "missing")
                except Exception:
                    pass
            else:
                store.mark_hour(key, "closed")
        hour += timedelta(hours=1)
    if log:
        log("dukascopy: %d hours added" % done)
    return done
