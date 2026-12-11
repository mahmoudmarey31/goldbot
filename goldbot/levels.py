"""Levels for the CRT / ICT ladder: Weekly->4H, Daily->1H, 4H->15m, 1H->5m."""

WATCH_TF = {"1M": "1w", "1w": "4h", "1d": "1h", "4h": "15m", "1h": "5m"}


def _lv(key, label, price, kind, weight, tf, tag=""):
    return {"key": key, "label": label, "price": float(price), "kind": kind,
            "weight": weight, "tf": tf, "watch_tf": WATCH_TF.get(tf, "15m"), "tag": tag}


MIN_GAP_POINTS = 0.0   # no minimum: a gap only has to exist (the 3-point floor was never his rule)


def find_fvgs(bars, max_age=90, min_gap=MIN_GAP_POINTS, keep=2):
    """Unmitigated 3-candle fair value gaps, nearest few above and below price."""
    out = []
    if len(bars) < 4:
        return out
    start = max(2, len(bars) - max_age)
    for i in range(start, len(bars)):
        b0, b2 = bars[i - 2], bars[i]
        if b2[3] > b0[2] + min_gap:  # bullish gap: low of bar i above high of bar i-2
            top, bot = b2[3], b0[2]
            if not any(b[3] <= bot for b in bars[i + 1:]):
                out.append({"kind": "fvg_up", "top": top, "bot": bot, "born": bars[i][0]})
        elif b2[2] < b0[3] - min_gap:  # bearish gap
            top, bot = b0[3], b2[2]
            if not any(b[2] >= top for b in bars[i + 1:]):
                out.append({"kind": "fvg_down", "top": top, "bot": bot, "born": bars[i][0]})
    return out[-keep * 4:]


def build_levels(bundle, cfg, price, asia=None, zones=None):
    """Return dict with numbered levels (highest price first) plus raw structure.

    The Asia range joins the numbered levels as its own two edges, so it is read
    and numbered exactly like a CRT rung's CRH and CRL. Its window is his: the
    start hour is the number he gave (10 Dec).
    """
    levels = []
    meta = {}

    def prev(tf, label_hi, label_lo, weight):
        series = bundle.get(tf) or []
        if len(series) < 2:
            return
        p = series[-2]
        meta[tf] = {"high": p[2], "low": p[3], "open": p[1], "close": p[4], "ts": p[0]}
        levels.append(_lv("%s_hi" % tf, label_hi, p[2], "high", weight, tf))
        levels.append(_lv("%s_lo" % tf, label_lo, p[3], "low", weight, tf))

    prev("1w", "قمة الأسبوع اللي فات", "قاع الأسبوع اللي فات", 5)
    prev("1d", "قمة أمس", "قاع أمس", 4)
    prev("4h", "قمة آخر ٤ ساعات", "قاع آخر ٤ ساعات", 3)
    prev("1h", "قمة آخر ساعة", "قاع آخر ساعة", 2)

    # mid of the previous day: equilibrium for the day's range
    day = meta.get("1d")
    if day:
        levels.append(_lv("1d_mid", "نص رينج أمس", (day["high"] + day["low"]) / 2.0, "mid", 3, "1d"))

    # opens: where the current day and week started
    for tf, key, label, weight in (("1d", "1d_open", "افتتاح اليوم", 4),
                                   ("1w", "1w_open", "افتتاح الأسبوع", 3)):
        series = bundle.get(tf) or []
        if series:
            levels.append(_lv(key, label, series[-1][1], "open", weight, tf))

    # the Asia range: his session, the two edges numbered like any other level
    if asia:
        levels.append(_lv("asia_hi", "قمة رينج آسيا", asia["high"], "high", 3, "1h", tag="asia"))
        levels.append(_lv("asia_lo", "قاع رينج آسيا", asia["low"], "low", 3, "1h", tag="asia"))

    # fair value gaps on 1h only: the eye is 1h and above, and a 15m gap was
    # the entry zone that went with the entry output (11 Dec)
    for tf in ("1h",):
        for gap in find_fvgs(bundle.get(tf) or []):
            up = gap["kind"] == "fvg_up"
            mid = (gap["top"] + gap["bot"]) / 2.0
            levels.append(_lv("fvg_%s_%d" % (tf, int(gap["born"])),
                              "فجوة FVG %s" % ("صاعدة" if up else "هابطة"),
                              mid, "fvg", 1, tf, tag="fvg"))

    # supply and demand: one numbered level per live zone, at the edge that kills
    # it, on the frame it was read from. He trades the Nasdaq between these.
    if zones is None:
        try:
            from . import zones as zones_mod
            zones = zones_mod.from_bundle(bundle, price,
                                          per_side=int(cfg.get("zone_levels_per_side", 2)))
        except Exception:
            zones = []
    for z in zones:
        label = "منطقة طلب" if z["kind"] == "demand" else "منطقة عرض"
        levels.append(_lv("zone_%s_%d" % (z["tf"], int(z["born"])),
                          "%s %s" % (label, z["tf"]), z["edge"], z["break_kind"],
                          3, z["tf"], tag="zone"))

    # merge levels that sit on top of each other, keeping the stronger label
    levels.sort(key=lambda lv: lv["price"])
    merged = []
    for lv in levels:
        if merged and abs(lv["price"] - merged[-1]["price"]) < 1.2:
            if lv["weight"] > merged[-1]["weight"]:
                keep = lv
                keep["label"] = "%s / %s" % (lv["label"], merged[-1]["label"])
                if merged[-1].get("tag") == "asia":
                    keep["tag"] = "asia"      # the edge is still the session range
                merged[-1] = keep
            else:
                merged[-1]["label"] = "%s / %s" % (merged[-1]["label"], lv["label"])
                if lv.get("tag") == "asia":
                    merged[-1]["tag"] = "asia"
        else:
            merged.append(lv)

    # chart selection: nearest to price, capped
    cap = int(cfg["chart_levels"])
    nearest = sorted(merged, key=lambda lv: (abs(lv["price"] - price), -lv["weight"]))[:cap]
    # The Asia edges always take a slot, even when price has walked away from
    # one of them: it is the session range he asked to see beside the CRT
    # ranges. The slots come off the levels farthest from price, so the list
    # stays the length he is used to.
    forced = [lv for lv in merged if lv.get("tag") == "asia"]
    for lv in forced:
        if not any(lv is kept for kept in nearest):
            nearest.append(lv)
    if len(nearest) > cap:
        forced_ids = {id(lv) for lv in forced}
        rest = sorted([lv for lv in nearest if id(lv) not in forced_ids],
                      key=lambda lv: (abs(lv["price"] - price), -lv["weight"]))
        nearest = forced + rest[:max(0, cap - len(forced))]
    nearest.sort(key=lambda lv: -lv["price"])
    for i, lv in enumerate(nearest, start=1):
        lv["n"] = i

    return {"levels": nearest, "all": merged, "meta": meta,
            "bias": bias(bundle, price, meta)}


def bias(bundle, price, meta):
    """Plain read of where price sits inside the ranges that matter."""
    out = {"above_day_open": None, "above_week_open": None, "day_pos": None}
    day = meta.get("1d")
    week_series = bundle.get("1w") or []
    if day:
        out["above_day_open"] = price > (bundle.get("1d") or [[0, 0, 0, 0, 0, 0]])[-1][1]
        rng = day["high"] - day["low"]
        if rng > 0:
            out["day_pos"] = round((price - day["low"]) / rng * 100.0, 0)
    if week_series:
        out["above_week_open"] = price > week_series[-1][1]
    return out


def structure(bundle, level_list, price):
    """Did the watching timeframe sweep a level and close back inside it?"""
    out = {"sweeps": [], "breaks": []}
    from .feed import closed_bars
    for lv in level_list:
        series = closed_bars(bundle, lv["watch_tf"])
        if len(series) < 2:
            continue
        last = series[-1]
        if lv["kind"] == "high":
            if last[2] > lv["price"] and last[4] < lv["price"]:
                out["sweeps"].append({"level": lv, "bar": last, "side": "high"})
            elif last[4] > lv["price"]:
                out["breaks"].append({"level": lv, "bar": last, "side": "high"})
        elif lv["kind"] == "low":
            if last[3] < lv["price"] and last[4] > lv["price"]:
                out["sweeps"].append({"level": lv, "bar": last, "side": "low"})
            elif last[4] < lv["price"]:
                out["breaks"].append({"level": lv, "bar": last, "side": "low"})
    return out
