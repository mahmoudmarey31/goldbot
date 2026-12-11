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

# his frame list, 11 Dec, in his order: monthly, weekly, daily, 4h, 1h.
LADDER = [("1M", "1w"), ("1w", "4h"), ("1d", "1h"), ("4h", "15m"), ("1h", "5m")]

# The CRT only runs on these frames (his rule, 10 Dec). 15m and 5m are entry
# frames inside a higher-frame CRT, never a CRT frame of their own.
CRT_FRAMES = ("1M", "1w", "1d", "4h", "1h")

# The feed's hourly close sits below his broker's right at the hour boundary: on
# his 02:00 candle the feed closed 3662.22 while the low he drew on his own
# chart is 3663.08, a gap of 0.86 to 1.2 points across the bars he sent. That
# gap is the feed's, not his chart's, so the close-back-inside test allows for
# it. It is HIS number (11 Dec 03:11, measured from that one candle), not a
# floor of mine, and it touches the close only: the open test, the sweep test
# and the swept-both rule stay strict.
CRT_CLOSE_SLACK = 1.5

# The stop goes just beyond the wick that made the setup, one point clear of it.
# This is the PARENT'S reading (11 Dec 19:15), not his rule: he has not said
# where his stop sits, and holding every setup until he does is worse than a
# stated, correctable choice. It replaces the CRL/CRH placement, which sat inside
# the very sweep that created the setup.
STOP_BEYOND_WICK = 1.0


def close_inside(close, crl, crh, slack=CRT_CLOSE_SLACK):
    """His close-back-inside test, with the measured feed gap allowed for."""
    return (float(crl) - slack) < float(close) < (float(crh) + slack)


# A higher-frame bar has to agree with the entry frame at its own boundaries.
# The feed contradicted itself on 11 Dec: the 02:00 hourly bar closed about nine
# points away from where the 5m bars opened at the same minute, and the same bar
# came back with different numbers ten minutes later. This tolerance is MINE, a
# technical number and not one of his rules: one provider's own bars should
# agree to the tick, so a point is already generous.
BAR_CHAIN_TOL = 1.0

# A provider publishes a higher-frame bar a few minutes after its boundary. On
# 11 Dec the 4h frame still read its 14:00 bar as closed at 18:05 with a close
# of 3720.29, the price at 14:00, while every lower frame already had 18:00 and
# 3692.73. Comparing inside this window would refuse a frame at every close, so
# a bar younger than this is left alone rather than called wrong. The revision
# check is unaffected: it catches a bar that changes after the bot used it,
# which is always older than this.
BAR_PUBLISH_GRACE = 600


def bar_ohlc(bar):
    """The four numbers of a bar, as a plain tuple for comparing later."""
    return [float(bar[1]), float(bar[2]), float(bar[3]), float(bar[4])]


# A gap between two entry bars longer than this many intervals is a market
# closure, not a missing print. The first higher-frame bar whose window holds
# that gap is exempt from the open-side test only: its open is a session
# artifact of the reopen, while its close and its range still catch a bar that
# is genuinely wrong. The multiple is my number.
CLOSURE_SLACK = 1.5


def _fault_at(htf_bar, ltf_bars, htf_secs, ltf_secs, tol, offset):
    """(compared, fault) for one boundary offset.

    compared is False when the entry frame has nothing in that window: an empty
    window proves nothing either way and must not be read as agreement.
    """
    start = float(htf_bar[0]) + offset
    end = start + float(htf_secs)
    inside = [b for b in ltf_bars if start <= float(b[0]) < end]
    if not inside:
        return False, None
    first, last = inside[0], inside[-1]
    # the window has to be tiled exactly by the entry frame, otherwise a shifted
    # offset can pick up the neighbouring bar and call that a disagreement
    if float(first[0]) != start or float(last[0]) + float(ltf_secs) != end:
        return False, None
    # a closure inside the window: the open of this bar is where the session
    # resumed, not where the entry frame opened, so only the open test is waived
    closed_gap = any(float(inside[i + 1][0]) - float(inside[i][0]) > CLOSURE_SLACK * float(ltf_secs)
                     for i in range(len(inside) - 1))
    if not closed_gap and abs(float(first[1]) - float(htf_bar[1])) > tol:
        return True, {"reason": "open_mismatch", "bar_ts": float(htf_bar[0]),
                      "htf": round(float(htf_bar[1]), 2), "ltf": round(float(first[1]), 2),
                      "gap": round(abs(float(first[1]) - float(htf_bar[1])), 2)}
    if abs(float(last[4]) - float(htf_bar[4])) > tol:
        return True, {"reason": "close_mismatch", "bar_ts": float(htf_bar[0]),
                      "htf": round(float(htf_bar[4]), 2), "ltf": round(float(last[4]), 2),
                      "gap": round(abs(float(last[4]) - float(htf_bar[4])), 2)}
    hi = max(float(b[2]) for b in inside)
    lo = min(float(b[3]) for b in inside)
    if float(htf_bar[2]) > hi + tol or float(htf_bar[3]) < lo - tol:
        return True, {"reason": "envelope", "bar_ts": float(htf_bar[0]),
                      "htf": [round(float(htf_bar[2]), 2), round(float(htf_bar[3]), 2)],
                      "ltf": [round(hi, 2), round(lo, 2)],
                      "gap": round(max(abs(float(htf_bar[2]) - hi),
                                       abs(float(htf_bar[3]) - lo)), 2)}
    return True, None


def forming_htf(htf_bars, ltf_bars, htf_secs, ltf_secs):
    """True when the last higher-frame bar's window is not yet filled.

    The clock says it closed, but this feed fills a higher-frame bar late: at
    18:05 on 11 Dec the 4h bar stamped 14:00 still held only the 14:00 and 15:00
    hours, closing at 3720.29, while the 15m frame already had 18:00 and 3692.
    Such a bar is treated as still forming, so the rung reads the bar before it
    with its real numbers instead of being refused on a bar that is not finished.

    Only decided when the entry frame starts exactly where the bar starts: with a
    different session convention it is not this check's call to make.
    """
    if not htf_bars or not ltf_bars or not htf_secs or not ltf_secs:
        return False
    bar = htf_bars[-1]
    start = float(bar[0])
    end = start + float(htf_secs)
    inside = [b for b in ltf_bars if start <= float(b[0]) < end]
    if not inside or float(inside[0][0]) != start:
        return False
    return float(inside[-1][0]) + float(ltf_secs) < end


def bar_fault(htf_bars, ltf_bars, htf_secs, ltf_secs, tol=BAR_CHAIN_TOL,
              now=None, grace=BAR_PUBLISH_GRACE):
    """Why the last closed higher-frame bar cannot be trusted, or None.

    Cross-frame only: a series can chain perfectly to itself and still be wrong.
    The higher bar's open and close must be the open of the first entry-frame
    bar in its window and the close of the last one, and no entry-frame bar may
    trade outside its high or low.

    The provider's own daily and weekly bars start their session at a different
    hour than their stamp (this feed stamps a 22:00 UTC session at 00:00), so
    the boundary is tried at every offset within the frame's first hours and the
    bar is only refused when it disagrees at all of them. A bar that was simply
    rewritten has no offset that makes it agree.
    """
    if not htf_bars or not ltf_bars or not htf_secs or not ltf_secs:
        return None
    bar = htf_bars[-1]
    if now is not None and grace and float(now) - (float(bar[0]) + float(htf_secs)) < float(grace):
        return None                      # too young to compare: it may still be filling
    steps = int(ltf_secs) or 1
    # the same bar can be stamped at the start of its window or at the end of
    # it, depending on the provider and the frame: the 4h series here keeps the
    # 10:00-14:00 bucket stamped 14:00, so a window shifted back by one whole
    # frame has to be tried too before the bar is called wrong
    offsets = [0, -int(htf_secs)]
    for k in (1, 2, 3, 4, 6, 8):
        offsets.extend([-k * steps, k * steps])
    first_fault = None
    compared = 0
    for offset in offsets:
        seen, fault = _fault_at(bar, ltf_bars, htf_secs, ltf_secs, tol, offset)
        if not seen:
            continue                     # nothing in that window: proves nothing
        compared += 1
        if fault is None:
            return None                  # this window explains the bar
        first_fault = first_fault or fault
    return first_fault if compared else None


def bar_revised(seen, ohlc, tol=BAR_CHAIN_TOL):
    """True when a bar already used by a rung came back with different numbers.

    A bar that is revised after it was used cannot be quietly rebuilt: the rung
    was read off the old numbers, so the rung is refused and the new numbers are
    only used from the next cycle on. Takes a whole bar or the four numbers.
    """
    if not seen or not ohlc:
        return False
    now = [float(x) for x in (ohlc[1:5] if len(ohlc) >= 5 else ohlc)]
    if len(seen) != len(now):
        return True
    return any(abs(float(a) - float(b)) > tol for a, b in zip(seen, now))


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

    Candle two is the last CLOSED higher-frame bar. The rung reports the frame's
    own structure and its own numbers: the level that was swept, the side, the
    body, the stop at the opposite end of the range candle and the target at the
    other edge. It names no entry: the bot is an eye, not a trigger.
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
        "candle2_ohlc": bar_ohlc(candle2),
        "opened_inside": opened_inside, "body_inside": body_inside,
        "swept_high": swept_high, "swept_low": swept_low, "swept_both": swept_both,
        "sweep_side": "high" if swept_high else ("low" if swept_low else None),
        "complete": bool(done),
        "direction": None, "stop": None, "target": None,
        "refused": None,
    }
    if done:
        if swept_high:  # swept the high and closed back under: short
            state["direction"] = "short"
            state["stop"] = candle2[2] + STOP_BEYOND_WICK
            state["target"] = crl
        else:
            state["direction"] = "long"
            state["stop"] = candle2[3] - STOP_BEYOND_WICK
            state["target"] = crh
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


def target_passed(rung, price):
    """True when price has already reached the target the rung names.

    Such a rung is finished, not live: it must never sit in the live block as if
    there were something left in it.
    """
    if not rung or rung.get("target") is None or price is None:
        return False
    if rung.get("direction") == "long":
        return float(price) >= float(rung["target"])
    return float(price) <= float(rung["target"])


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
    for key in ("crh", "crl", "stop", "target",
                "candle2_high", "candle2_low"):
        if rung.get(key) is not None:
            rung[key] = float(rung[key]) + offset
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
        # a bar the entry frame has not filled yet is still forming, whatever the
        # clock says: read the bar before it rather than a half-published one
        if forming_htf(htf_bars, ltf_bars, TF_SECONDS.get(htf), TF_SECONDS.get(ltf)):
            htf_bars = htf_bars[:-1]
        raw_ltf = bundle.get(ltf) or []
        state = _rung_state(htf_bars, ltf_bars)
        if not state:
            continue
        state["htf"] = htf
        state["ltf"] = ltf
        # a bar the entry frame contradicts is refused before anything is read
        # off it: no level, no stop, no target, no live line, and it is logged
        fault = bar_fault(htf_bars, ltf_bars, TF_SECONDS.get(htf), TF_SECONDS.get(ltf),
                          now=bundle.get("_now"))
        if fault:
            state["refused"] = fault
            state["complete"] = False
            out["rungs"].append(state)
            continue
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
    # a rung whose stop price has already been hit is dead, never live: it keeps
    # one finished line with the price that killed it instead of vanishing, so
    # the plan never shows a rung as live after its stop has gone
    stopped = [r for r in done if not stop_intact_at(r, price, effective_stop(r))]
    # a rung whose target price has already passed is finished, never live: it
    # leaves the live block before anything else looks at it
    spent = [r for r in alive if target_passed(r, price)]
    alive = [r for r in alive if not target_passed(r, price)]
    confirmed = [r for r in alive if stop_beyond_sweep(r)]
    unconfirmed = [r for r in alive if not stop_beyond_sweep(r)]
    if done and not alive and not spent:
        return {"stopped": stopped, "state": "stay_out", "reason": "setup_dead"}
    if pos:
        side = pos.get("side")
        against = [r for r in alive if side and r["direction"] != side]
        if against:
            return {"stopped": stopped, "state": "turned", "reason": "crt_against_position", "setups": against,
                    "pos_side": side}
        return {"stopped": stopped, "state": "wait", "reason": "in_trade"}
    if confirmed:
        return {"stopped": stopped, "state": "aligned", "reason": "crt", "setups": confirmed, "spent": spent}
    if unconfirmed:
        return {"stopped": stopped, "state": "wait", "reason": "stop_not_confirmed",
                "rung": unconfirmed[0], "held": unconfirmed, "spent": spent}
    if spent:
        return {"stopped": stopped, "state": "wait", "reason": "target_reached", "spent": spent}
    pending = [r for r in crt.get("rungs", [])
               if r.get("sweep_side") and not r.get("complete") and not r.get("refused")]
    # candle two that is still open, on every frame that has one: this is the
    # candle he is watching while the bot waits for the close.
    # the partial bar itself, not the rung that holds it: the words quote its
    # high, low and body, which only the live dict carries
    live = [dict(r["live"], htf=r.get("htf"), ltf=r.get("ltf"))
            for r in crt.get("rungs", []) if (r.get("live") or {}).get("sweep_side")]
    if pending or live:
        return {"stopped": stopped, "state": "wait", "reason": "candle_two_open",
                "rung": pending[0] if pending else None, "live": live}
    refused = [r for r in crt.get("rungs", []) if r.get("refused")]
    if refused:
        return {"stopped": stopped, "state": "wait", "reason": "bar_refused", "refused": refused}
    return {"stopped": stopped, "state": "stay_out", "reason": "nothing"}
