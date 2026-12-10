"""CRT (candle range theory) on Mahmoud's ladder, plus the day's verdict.

His model, as he states it:
  ladder   Weekly->4H, Daily->1H, 4H->15m, 1H->5m. Never one frame down.
  candle1  closes and sets CRH (its high) and CRL (its low).
  candle2  opens inside, sweeps one side with the wick, closes with its full
           body back inside the range.
  candle3  entry from the FVG on the entry frame, or simply at candle three's
           open. Stop at CRH or CRL. Target the opposite edge.
Levels always come from the last CLOSED candle of the higher frame.
"""
from .feed import closed_bars

LADDER = [("1w", "4h"), ("1d", "1h"), ("4h", "15m"), ("1h", "5m")]

# The CRT only runs on these frames (his rule, 10 Dec). 15m and 5m are entry
# frames inside a higher-frame CRT, never a CRT frame of their own.
CRT_FRAMES = ("1w", "1d", "4h", "1h")


def _rung_state(htf_bars, ltf_bars, forming=None):
    """Where candle two stands for one rung of the ladder.

    Candle two is the last CLOSED higher-frame bar. The moment it closes is the
    moment candle three opens, and that open is his entry: waiting for candle
    three to close would hand him every signal one whole candle late.
    """
    if len(htf_bars) < 2:
        return None
    candle1 = htf_bars[-2]
    candle2 = htf_bars[-1]
    candle3 = forming
    crh, crl = candle1[2], candle1[3]
    if crh <= crl:
        return None
    opened_inside = crl <= candle2[1] <= crh
    swept_high = candle2[2] > crh
    swept_low = candle2[3] < crl
    body_inside = crl < candle2[4] < crh
    # his rule (10 Dec): the wick takes the liquidity on ONE side. A candle that
    # runs both edges of candle one is not a CRT.
    swept_both = swept_high and swept_low
    done = opened_inside and (swept_high or swept_low) and not swept_both and body_inside
    state = {
        "crh": crh, "crl": crl, "range": crh - crl,
        "candle1_ts": candle1[0], "candle2_ts": candle2[0],
        "candle3_ts": candle3[0] if candle3 else None,
        "candle3_open": candle3[1] if candle3 else None,
        "opened_inside": opened_inside, "body_inside": body_inside,
        "swept_high": swept_high, "swept_low": swept_low, "swept_both": swept_both,
        "sweep_side": "high" if swept_high else ("low" if swept_low else None),
        "complete": bool(done),
        "direction": None, "stop": None, "target": None,
        "fvg": None,
    }
    if done:
        if swept_high:  # swept the high and closed back under: short
            state["direction"] = "short"
            state["stop"] = crh
            state["target"] = crl
        else:
            state["direction"] = "long"
            state["stop"] = crl
            state["target"] = crh
    # FVG on the entry frame that candle three could retest
    state["fvg"] = _entry_fvg(ltf_bars, state["direction"], crl, crh)
    return state


def _entry_fvg(ltf_bars, direction, crl=None, crh=None, look=12, min_gap=0.0):
    """Newest unmitigated gap on the entry frame, inside the CRT range.

    A gap that sits outside the range belongs to a different move, so it is not
    an entry for this CRT: the entry is then candle three's open.
    """
    if not ltf_bars or len(ltf_bars) < 4 or not direction:
        return None
    start = max(2, len(ltf_bars) - look)
    for i in range(len(ltf_bars) - 1, start - 1, -1):
        b0, b2 = ltf_bars[i - 2], ltf_bars[i]
        gap = None
        if direction == "short" and b2[2] < b0[3] - min_gap:
            gap = {"top": b0[3], "bot": b2[2], "born": ltf_bars[i][0]}
            if any(b[2] >= gap["top"] for b in ltf_bars[i + 1:]):
                gap = None
        elif direction == "long" and b2[3] > b0[2] + min_gap:
            gap = {"top": b2[3], "bot": b0[2], "born": ltf_bars[i][0]}
            if any(b[3] <= gap["bot"] for b in ltf_bars[i + 1:]):
                gap = None
        if not gap:
            continue
        if crl is not None and crh is not None \
                and not (gap["bot"] >= crl - 0.05 and gap["top"] <= crh + 0.05):
            continue
        return gap
    return None


def stop_intact(rung, price):
    """A completed CRT stops being a setup once price is past its stop."""
    if not rung or rung.get("stop") is None or price is None:
        return True
    if rung.get("direction") == "long":
        return float(price) > float(rung["stop"])
    return float(price) < float(rung["stop"])


def shift_rung(rung, offset):
    """Move every price a rung carries onto his chart scale.

    One list, so a field added later cannot be forgotten and left on the feed
    scale: the 11:02 alert printed a 0.2-point stop because candle three's open
    was the one field the shift missed.
    """
    if not rung:
        return rung
    for key in ("crh", "crl", "stop", "target", "candle3_open"):
        if rung.get(key) is not None:
            rung[key] = float(rung[key]) + offset
    for key in ("top", "bot"):
        if rung.get("fvg") and rung["fvg"].get(key) is not None:
            rung["fvg"][key] = float(rung["fvg"][key]) + offset
    return rung


def analyse(bundle):
    """Every rung of the ladder with its CRT state, plus the best setup."""
    out = {"rungs": [], "best": None}
    for htf, ltf in LADDER:
        if htf not in CRT_FRAMES:
            continue
        htf_bars = closed_bars(bundle, htf)
        ltf_bars = closed_bars(bundle, ltf)
        raw = bundle.get(htf) or []
        forming = raw[-1] if htf_bars and raw and raw[-1][0] > htf_bars[-1][0] else None
        state = _rung_state(htf_bars, ltf_bars, forming)
        if not state:
            continue
        state["htf"] = htf
        state["ltf"] = ltf
        out["rungs"].append(state)
        # the most actionable setup is the lowest rung that completed, and only
        # if its range is tradable: a weekly range of 400 points is context, not an entry
        if state["complete"] and state["range"] <= 120.0:
            out["best"] = state  # ladder runs high to low, so the last one wins
    return out


def asia_range(bundle, tz, start_hour=2, end_hour=10, now_ts=None):
    """Asia session range in Cairo hours, and whether price has touched an edge."""
    import time as _time
    from datetime import datetime, timedelta
    now_ts = now_ts or _time.time()
    today = datetime.fromtimestamp(now_ts, tz).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today + timedelta(hours=start_hour)
    end = today + timedelta(hours=end_hour)
    if now_ts < start.timestamp():
        start -= timedelta(days=1)
        end -= timedelta(days=1)
    bars = [b for b in (bundle.get("5m") or [])
            if start.timestamp() <= b[0] < min(end.timestamp(), now_ts)]
    if not bars:
        return None
    hi = max(b[2] for b in bars)
    lo = min(b[3] for b in bars)
    after = [b for b in (bundle.get("5m") or []) if b[0] >= end.timestamp()]
    touched_high = any(b[2] >= hi for b in after) if after else False
    touched_low = any(b[3] <= lo for b in after) if after else False
    return {"high": hi, "low": lo, "start": start.timestamp(), "end": end.timestamp(),
            "complete": now_ts >= end.timestamp(), "touched_high": touched_high,
            "touched_low": touched_low}


def verdict(crt, asia, price, news_blackout, pos=None, cfg=None):
    """aligned / wait / stay out, with the reason stated plainly."""
    if news_blackout:
        return {"state": "stay_out", "reason": "blackout"}
    best = crt.get("best")
    if best and not stop_intact(best, price):
        alive = [r for r in crt.get("rungs", []) if r.get("complete") and stop_intact(r, price)]
        best = alive[-1] if alive else None
        if best is None:
            return {"state": "stay_out", "reason": "setup_dead"}
    if pos:
        side = pos.get("side")
        if best and side and best["direction"] != side:
            return {"state": "turned", "reason": "crt_against_position", "setup": best,
                    "direction": best["direction"], "pos_side": side,
                    "stop": best["stop"], "target": best["target"]}
        return {"state": "wait", "reason": "in_trade"}
    if best:
        direction = best["direction"]
        target = best["target"]
        stop = best["stop"]
        return {"state": "aligned", "reason": "crt", "setup": best,
                "direction": direction, "stop": stop, "target": target}
    pending = [r for r in crt.get("rungs", []) if r["sweep_side"] and not r["complete"]]
    if pending:
        r = pending[0]
        return {"state": "wait", "reason": "candle_two_open", "rung": r}
    return {"state": "stay_out", "reason": "nothing"}
