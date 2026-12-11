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
from .feed import closed_bars, TF_SECONDS

LADDER = [("1w", "4h"), ("1d", "1h"), ("4h", "15m"), ("1h", "5m")]

# The CRT only runs on these frames (his rule, 10 Dec). 15m and 5m are entry
# frames inside a higher-frame CRT, never a CRT frame of their own.
CRT_FRAMES = ("1w", "1d", "4h", "1h")

# The feed's hourly close sits below his broker's right at the hour boundary: on
# his 02:00 candle the feed closed 3662.22 while the low he drew on his own
# chart is 3663.08, a gap of 0.86 to 1.2 points across the bars he sent. That
# gap is the feed's, not his chart's, so the close-back-inside test allows for
# it. It is HIS number (11 Dec 03:11, measured from that one candle), not a
# floor of mine, and it touches the close only: the open test, the sweep test
# and the swept-both rule stay strict.
CRT_CLOSE_SLACK = 1.5


def close_inside(close, crl, crh, slack=CRT_CLOSE_SLACK):
    """His close-back-inside test, with the measured feed gap allowed for."""
    return (float(crl) - slack) < float(close) < (float(crh) + slack)


def _forming_bar(last_closed_ts, ltf_raw, htf_secs):
    """The higher-frame candle that is still open, folded from the entry frame.

    The cached higher-frame bars stop at the last closed bar, so the only way to
    say what candle two is doing right now is to fold the entry-frame bars that
    came after it. No extra credits: that frame is already fetched.
    """
    if not last_closed_ts or not ltf_raw or not htf_secs:
        return None
    start = last_closed_ts + htf_secs
    rows = [b for b in ltf_raw if start <= b[0] < start + htf_secs]
    if not rows:
        return None
    return (rows[0][0], rows[0][1], max(b[2] for b in rows), min(b[3] for b in rows),
            rows[-1][4], 0.0)


def _live_state(htf_bars, forming):
    """Candle two while it is still open: the same tests on the partial bar.

    His rule judges candle two on its close, so this never becomes a setup and
    never alerts. It is what the bot says while the candle is open: which side
    the wick has taken so far, and that both sides already gone is not a CRT.
    """
    if not htf_bars or not forming:
        return None
    candle1 = htf_bars[-1]
    crh, crl = candle1[2], candle1[3]
    if crh <= crl:
        return None
    swept_high = forming[2] > crh
    swept_low = forming[3] < crl
    return {
        "crh": crh, "crl": crl,
        "candle1_ts": candle1[0], "candle2_ts": forming[0],
        "high": forming[2], "low": forming[3], "close": forming[4],
        "opened_inside": crl <= forming[1] <= crh,
        "body_inside": crl < forming[4] < crh,
        "swept_high": swept_high, "swept_low": swept_low,
        "swept_both": swept_high and swept_low,
        "sweep_side": "high" if swept_high else ("low" if swept_low else None),
        "forming": True,
    }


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
    body_inside = close_inside(candle2[4], crl, crh)
    # his rule (10 Dec): the wick takes the liquidity on ONE side. A candle that
    # runs both edges of candle one is not a CRT.
    swept_both = swept_high and swept_low
    done = opened_inside and (swept_high or swept_low) and not swept_both and body_inside
    state = {
        "crh": crh, "crl": crl, "range": crh - crl,
        "candle1_ts": candle1[0], "candle2_ts": candle2[0],
        "candle2_high": candle2[2], "candle2_low": candle2[3],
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


def stop_beyond_sweep(rung):
    """False when the stop the rung carries sits inside candle two's own sweep.

    A long that swept the low to 3661.89 and then calls its stop at the CRL
    3663.43 is stopped out by the very wick that made it a setup. Until he
    states the exact rule the stop is left as it is and such a CRT is held and
    logged instead of pushed.
    """
    if not rung or rung.get("stop") is None:
        return True
    side = rung.get("sweep_side") or rung.get("direction")
    stop = float(rung["stop"])
    if side in ("low", "long"):
        low = rung.get("candle2_low")
        return True if low is None else stop < float(low)
    high = rung.get("candle2_high")
    return True if high is None else stop > float(high)


def sweep_extreme(rung):
    """The wick extreme candle two took, the level a stop has to clear."""
    if not rung:
        return None
    side = rung.get("sweep_side") or rung.get("direction")
    if side in ("low", "long"):
        return rung.get("candle2_low")
    return rung.get("candle2_high")


def effective_stop(rung):
    """The price that actually kills the rung.

    When the stop the rung carries sits inside candle two's own wick, the wick
    extreme is the level that matters: his 03:15 call is that price never hit
    that stop. The stop itself is left alone; only the level used to judge the
    setup moves, so the rung reads held, not dead.
    """
    if not rung:
        return None
    if stop_beyond_sweep(rung):
        return rung.get("stop")
    return sweep_extreme(rung)


def stop_intact_at(rung, price, level):
    """Whether price is still on the safe side of that level.

    Touching the level is not clearing it: the wick extreme is a level price has
    already been to, so only a price strictly beyond it ends the setup.
    """
    if not rung or level is None or price is None:
        return True
    if rung.get("direction") == "long":
        return float(price) >= float(level)
    return float(price) <= float(level)


def entry_price(rung, price_his=None):
    """The price the alert names as the entry, or None when it names none.

    The entry is the entry-frame gap when price can still reach it, otherwise
    candle three's open. Mirrors what crt_alert prints, so a guard built on this
    can never disagree with the message he receives.
    """
    if not rung:
        return None
    direction = rung.get("direction")
    fvg = rung.get("fvg") or {}
    if fvg.get("bot") is not None and fvg.get("top") is not None:
        bot_p, top_p = float(fvg["bot"]), float(fvg["top"])
        at_price = price_his is not None and bot_p <= float(price_his) <= top_p
        ahead = price_his is None or (float(price_his) < bot_p if direction == "short"
                                      else float(price_his) > top_p)
        if at_price or ahead:
            return bot_p if direction == "short" else top_p
    if rung.get("candle3_open") is not None:
        return float(rung["candle3_open"])
    return None


def entry_side_ok(direction, entry, stop):
    """False when the named entry sits on the wrong side of its own stop.

    A long entered at or below its CRL is not a trade the message can describe.
    The feed's close gap can put candle three's open there while his chart has
    it inside the range, so such a CRT is held and logged, never pushed.
    """
    if direction not in ("long", "short") or entry is None or stop is None:
        return True
    if direction == "long":
        return float(entry) > float(stop)
    return float(entry) < float(stop)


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
    for key in ("crh", "crl", "stop", "target", "candle3_open",
                "candle2_high", "candle2_low"):
        if rung.get(key) is not None:
            rung[key] = float(rung[key]) + offset
    for key in ("top", "bot"):
        if rung.get("fvg") and rung["fvg"].get(key) is not None:
            rung["fvg"][key] = float(rung["fvg"][key]) + offset
    live = rung.get("live")
    if live:
        for key in ("crh", "crl", "high", "low", "close"):
            if live.get(key) is not None:
                live[key] = float(live[key]) + offset
    return rung


def analyse(bundle):
    """Every rung of the ladder with its CRT state.

    No rung is elected "best": each frame is its own CRT and the verdict reports
    them side by side, so a wide weekly range is context, not a reason to hide
    the 1h setup sitting inside it.
    """
    out = {"rungs": []}
    for htf, ltf in LADDER:
        if htf not in CRT_FRAMES:
            continue
        htf_bars = closed_bars(bundle, htf)
        ltf_bars = closed_bars(bundle, ltf)
        raw = bundle.get(htf) or []
        forming = raw[-1] if htf_bars and raw and raw[-1][0] > htf_bars[-1][0] else None
        raw_ltf = bundle.get(ltf) or []
        if forming is None:
            # candle three is open but the higher frame's cache stops at the
            # last closed bar: fold it from the entry frame so its open is a
            # real number the alert and the entry guard can both use
            forming = _forming_bar(htf_bars[-1][0] if htf_bars else None,
                                   raw_ltf, TF_SECONDS.get(htf))
        state = _rung_state(htf_bars, ltf_bars, forming)
        if not state:
            continue
        state["htf"] = htf
        state["ltf"] = ltf
        live = _live_state(htf_bars,
                           _forming_bar(htf_bars[-1][0] if htf_bars else None,
                                        raw_ltf, TF_SECONDS.get(htf)))
        if live:
            state["live"] = live
        out["rungs"].append(state)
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
    """aligned / wait / stay out, with the reason stated plainly.

    Each frame is its own CRT (his rule, 10 Dec): the verdict carries every live
    setup, one per frame, each with its own stop at CRH/CRL and its own target at
    the opposite edge. No frame outranks, gates or cancels another.
    """
    if news_blackout:
        return {"state": "stay_out", "reason": "blackout"}
    done = [r for r in crt.get("rungs", []) if r.get("complete")]
    # a rung whose stop sits inside its own sweep is held, not stopped: it dies
    # only when price clears the wick, never the CRL the stop came from
    alive = [r for r in done if stop_intact_at(r, price, effective_stop(r))]
    confirmed = [r for r in alive if stop_beyond_sweep(r)]
    unconfirmed = [r for r in alive if not stop_beyond_sweep(r)]
    if done and not alive:
        return {"state": "stay_out", "reason": "setup_dead"}
    if pos:
        side = pos.get("side")
        against = [r for r in alive if side and r["direction"] != side]
        if against:
            return {"state": "turned", "reason": "crt_against_position", "setups": against,
                    "pos_side": side}
        return {"state": "wait", "reason": "in_trade"}
    if confirmed:
        return {"state": "aligned", "reason": "crt", "setups": confirmed}
    if unconfirmed:
        return {"state": "wait", "reason": "stop_not_confirmed",
                "rung": unconfirmed[0], "held": unconfirmed}
    pending = [r for r in crt.get("rungs", []) if r["sweep_side"] and not r["complete"]]
    # candle two that is still open, on every frame that has one: this is the
    # candle he is watching while the bot waits for the close.
    live = [r for r in crt.get("rungs", []) if (r.get("live") or {}).get("sweep_side")]
    if pending or live:
        return {"state": "wait", "reason": "candle_two_open",
                "rung": pending[0] if pending else None, "live": live}
    return {"state": "stay_out", "reason": "nothing"}
