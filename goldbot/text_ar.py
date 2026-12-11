"""Egyptian Arabic message templates. Numbers stay in western digits, prices two decimals."""
from datetime import datetime

DAY_AR = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]


def p(x):
    return "%.2f" % float(x)


def local_dt(ts, tz):
    return datetime.fromtimestamp(ts, tz)


def side_word(direction):
    """The plain word for the side: بيع or شرا."""
    return "شرا" if direction == "long" else "بيع"


def dir_line(direction, note=""):
    """First line of every alert and the plan: the side in one word he can read at a glance."""
    if direction in ("long", "short"):
        head = "الاتجاه: %s" % side_word(direction)
    else:
        head = "الاتجاه: مش محدد"
    return head + ((" - " + note) if note else "")


def event_direction(ev, price_his):
    """The side one event points at, in his model's terms: 'long', 'short' or None.

    A swept high points down and a swept low points up; a level broken by a close
    points the way it broke; a gap he returns to is the side the gap was born on;
    a level he is approaching is resistance above and support below.
    """
    kind = ev.get("type")
    lv = ev.get("level") or {}
    if kind == "sweep":
        return "short" if lv.get("kind") == "high" else "long"
    if kind == "break":
        if lv.get("kind") == "high":
            return "long"
        if lv.get("kind") == "low":
            return "short"
        return None
    if kind == "fvg_retest":
        return "long" if lv.get("up") else "short"
    if kind == "asia_touch":
        return "short" if lv.get("side") == "high" else "long"
    if kind == "near_level":
        return "short" if float(lv.get("price") or 0) > price_his else "long"
    return None


def zone_direction(cluster, price_his):
    """One side for the whole zone, plus a note when the zone holds both."""
    seen = []
    for ev in cluster.get("events", []):
        d = event_direction(ev, price_his)
        if d and d not in seen:
            seen.append(d)
    if not seen:
        return None, ""
    if len(seen) > 1:
        return seen[0], "وفي إشارة عكسها جوه نفس المنطقة"
    return seen[0], ""


def zone_missed(cluster, price_his):
    """True when price has already left the zone: the entry is gone, not live."""
    direction, _ = zone_direction(cluster, price_his)
    band_low, band_high = zone_band(cluster)
    if direction not in ("long", "short") or band_low is None or price_his is None:
        return False
    if direction == "long":
        return float(price_his) > band_high
    return float(price_his) < band_low


def zone_killed(cluster, bundle=None, offset=0.0):
    """A break setup dies only on a close back on the other side of its trigger.

    Once a candle closes beyond the level the setup stays live through a return
    into the zone, because that return is the retest he enters on. What kills it
    is a later close back across the trigger, which is the break failing.
    """
    direction, _ = zone_direction(cluster, None)
    band_low, band_high = zone_band(cluster)
    if direction not in ("long", "short") or band_low is None:
        return False
    trigger = band_high if direction == "long" else band_low
    fire_ts = 0.0
    for ev in cluster.get("events", []):
        if ev.get("type") != "break":
            continue
        bar = ev.get("bar")
        if bar:
            fire_ts = max(fire_ts, float(bar[0]))
    if not fire_ts:
        return False                       # nothing has closed beyond yet
    frame = zone_entry_frame(cluster) or "15m"
    from .feed import closed_bars
    for bar in closed_bars(bundle or {}, frame):
        if float(bar[0]) <= fire_ts:
            continue
        close = float(bar[4]) + offset
        if direction == "long" and close < trigger:
            return True
        if direction == "short" and close > trigger:
            return True
    return False


def zone_dead(cluster, price_his, bundle=None, offset=0.0):
    """True when this zone's entry is gone and must not be pushed as an alert."""
    fired = any(ev.get("type") == "break" for ev in cluster.get("events", []))
    if fired:
        # a fired break lives until a close back across it; live price is not a kill
        return zone_killed(cluster, bundle, offset)
    return zone_missed(cluster, price_his)


def zone_crt_tie(cluster, price_his, rungs):
    """The live W/D/4h/1h CRT this zone message belongs to, or None.

    A zone alert is an entry inside a CRT: same side, sitting between its range
    edges. The 5m and 15m levels in it only say where to enter. With no live
    CRT there is nothing to enter, so a lone 5m or 15m zone is not a signal.
    """
    from .crt import stop_intact
    direction, _ = zone_direction(cluster, price_his)
    band_low, band_high = zone_band(cluster)
    if direction not in ("long", "short") or band_low is None:
        return None
    for rung in (rungs or []):
        if not rung.get("complete") or rung.get("direction") != direction:
            continue
        if not (stop_intact(rung, price_his) and not setup_spent(rung, price_his)):
            continue
        if rung["crl"] - 0.05 <= band_low and band_high <= rung["crh"] + 0.05:
            return rung
    return None


def zone_hold_reason(cluster, price_his, levels, bundle=None, offset=0.0, rungs=None, need_crt=False):
    """Why a zone message must not go out, or None when it is a live signal.

    Two things are never pushed: an entry that is already gone (price has left
    the band on the trade's side, even after a break that is still "live"), and
    a setup with no target level ahead, which is not a signal. Both are held,
    not marked sent, so the same zone fires fresh when it becomes valid again.
    """
    direction, _ = zone_direction(cluster, price_his)
    band_low, band_high = zone_band(cluster)
    if direction not in ("long", "short") or band_low is None or (band_high - band_low) <= 0:
        return None            # no side or no width: handled where the message is built
    tied = zone_crt_tie(cluster, price_his, rungs) if need_crt else None
    if need_crt and tied is None:
        return "no_crt"
    if zone_dead(cluster, price_his, bundle, offset) or zone_missed(cluster, price_his):
        return "missed_entry"
    if tied is not None:
        # its own CRT supplies stop and target; a late entry that leaves less reward than risk is held
        if entry_left_nothing(direction, price_his, tied.get("stop"), tied.get("target")):
            return "late_entry"
        return None
    if not targets_beyond(levels, band_low, band_high, direction, price_his=price_his):
        return "no_target"
    return None


def entry_left_nothing(direction, price_his, stop, target):
    """True when what is left to gain from here is smaller than what is at risk.

    The alert names an entry, and the points in it belong to that entry. Once
    price has travelled far enough that target 1 is nearer than the stop, the
    entry he can still get is a worse trade than the one the message describes,
    so the message is held like any other gone entry rather than sent.
    """
    if direction not in ("long", "short") or price_his is None or stop is None or target is None:
        return False
    price, stop, target = float(price_his), float(stop), float(target)
    if direction == "long":
        risk, reward = price - stop, target - price
    else:
        risk, reward = stop - price, price - target
    if risk <= 0:
        return False          # the stop is already gone: stop_intact owns that case
    return reward < risk


def setup_spent(setup, price_his):
    """True when the move this setup predicted already reached its target."""
    target = (setup or {}).get("target")
    if target is None or price_his is None:
        return False
    if setup.get("direction") == "short":
        return float(price_his) <= float(target)
    return float(price_his) >= float(target)


def live_clause(rung):
    """One short clause for a candle two that is still open.

    Same numbers the bot judges on, so he can see the side it has taken and
    where its body is without waiting for the close.
    """
    htf = rung.get("htf")
    if rung.get("swept_both"):
        return "%s سحبت القمة والقاع مع بعض، يعني مش CRT" % htf
    body = "وجسمها جوه" if rung.get("body_inside") else "وجسمها لسه برّه"
    if rung.get("sweep_side") == "high":
        return "%s سحبت القمة فوق %s (أعلى %s) %s" % (
            htf, p(rung.get("crh")), p(rung.get("high")), body)
    return "%s سحبت القاع تحت %s (أوطى %s) %s" % (
        htf, p(rung.get("crl")), p(rung.get("low")), body)


def live_line(verdict):
    """The one line for an open candle two, or None when there is none."""
    lives = (verdict or {}).get("live") or []
    if not lives:
        return None
    return "الكاندل التانية لسه مفتوحة: " + "، و".join(live_clause(r) for r in lives) + "."


def verdict_direction(verdict, crt_data=None, price_his=None):
    """The day's side in one word, taken from the verdict the model already made."""
    if not verdict:
        rungs = [r for r in (crt_data or {}).get("rungs", []) if r.get("complete")]
        return (rungs[-1]["direction"] if rungs else None), ""
    state = verdict.get("state")
    if state in ("aligned", "turned"):
        sides = []
        for setup in verdict.get("setups") or []:
            if not setup_spent(setup, price_his) and setup.get("direction") not in sides:
                sides.append(setup.get("direction"))
        if len(sides) == 1:
            return sides[0], ""
        if sides:
            return None, "كل إطار ليه CRT لوحده، وفي إطارين عكس بعض"
        return None, "كل السيت أبات خلصت أهدافها"
    if state == "wait":
        if verdict.get("reason") == "in_trade":
            return None, "عندك صفقة مفتوحة"
        if verdict.get("reason") == "stop_not_confirmed":
            held = verdict.get("held") or [verdict.get("rung") or {}]
            rung = held[0]
            extreme = rung.get("candle2_low") if rung.get("sweep_side") == "low" else rung.get("candle2_high")
            return rung.get("direction"), "الستوب مش مؤكد: السحب لـ %s والستوب %s جوه السحب" % (
                p(extreme), p(rung.get("stop")))
        lives = [r for r in (verdict.get("live") or []) if not r.get("swept_both")]
        sides = []
        for live in lives:
            side = "short" if live.get("sweep_side") == "high" else "long"
            if side not in sides:
                sides.append(side)
        if len(sides) == 1:
            live = lives[0]
            high = live.get("sweep_side") == "high"
            return sides[0], "لو الكاندل التانية قفلت جوه بعد سحب %s %s" % (
                "القمة" if high else "القاع", p(live.get("crh") if high else live.get("crl")))
        if len(sides) > 1:
            return None, "كل إطار ليه CRT لوحده، وفي إطارين سحبوا ضهرين مختلفين"
        rung = verdict.get("rung") or {}
        if rung.get("sweep_side") == "high":
            return "short", "لو الكاندل التانية قفلت جوه بعد سحب القمة"
        if rung.get("sweep_side") == "low":
            return "long", "لو الكاندل التانية قفلت جوه بعد سحب القاع"
        return None, "لسه مفيش كاندل تانية اتسحبت"
    if verdict.get("reason") == "setup_dead":
        return None, "السيت أب اتلغى"
    if verdict.get("reason") == "blackout":
        return None, "خبر دلوقتي"
    return None, ""



def calib_state(calib, cfg, now=None):
    """('none'|'fresh'|'stale', age_hours) for the calibration offset."""
    import time
    now = now or time.time()
    if not calib:
        return "none", None
    age = (now - float(calib.get("ts", 0))) / 3600.0
    if age > float(cfg["calibration_max_age_hours"]):
        return "stale", age
    return "fresh", age


def calib_line(calib, cfg):
    state, age = calib_state(calib, cfg)
    if state == "none":
        return "لسه مش معايَر على شارتك. ابعتلي رقم السعر اللي على شارت Exness وأنا أعاير."
    if state == "stale":
        return "المعايرة قديمة (آخر معايرة قبل %.0f ساعة). الأرقام دي ممكن تكون مزحلقة عن شارتك، ابعتلي السعر الحالي من شارتك." % age
    if age < 1:
        return "المعايرة: محدثة حالاً"
    return "المعايرة: قبل %.0f ساعة" % age


def bias_lines(bias, struct, cfg):
    out = []
    if bias.get("above_day_open") is True:
        out.append("• السعر فوق افتتاح اليوم، يعني الميل الأقرب شراء جوه رينج اليوم.")
    elif bias.get("above_day_open") is False:
        out.append("• السعر تحت افتتاح اليوم، يعني الميل الأقرب بيع جوه رينج اليوم.")
    if bias.get("day_pos") is not None:
        out.append("• مكانه في رينج أمس: %d%% من القاع للقمة." % int(bias["day_pos"]))
    if struct.get("sweeps"):
        s = struct["sweeps"][-1]
        side = "فوق" if s["side"] == "high" else "تحت"
        out.append("• آخر سحب: %s %s ورجع جوه، على شمعة %s." % (s["level"]["label"], side, s["level"]["watch_tf"]))
    if struct.get("breaks"):
        b = struct["breaks"][-1]
        side = "فوق" if b["side"] == "high" else "تحت"
        out.append("• آخر كسر: %s بإغلاق %s %s." % (b["level"]["label"], side, b["level"]["watch_tf"]))
    if not out:
        out.append("• مفيش سحب ولا كسر واضح على المستويات المراقبة.")
    return out


def levels_block(levels):
    rows = []
    for lv in levels:
        rows.append("%d. %s  %s" % (lv["n"], p(lv["price"]), lv["label"]))
    return rows


def watch_block(levels, price):
    """Two conditional lines: what a break up means, what a break down means."""
    ups = [lv for lv in levels if lv["price"] > price]
    downs = [lv for lv in levels if lv["price"] <= price]
    out = []
    if ups:
        near = min(ups, key=lambda lv: lv["price"] - price)
        far = max(ups, key=lambda lv: lv["price"])
        out.append("• فوق: لو اغلق %s فوق %s، اللي بعده %s." % (near["watch_tf"], p(near["price"]), p(far["price"]) if far["key"] != near["key"] else "مفيش مستوى قريب"))
    if downs:
        near = max(downs, key=lambda lv: lv["price"])
        far = min(downs, key=lambda lv: lv["price"])
        out.append("• تحت: لو اغلق %s تحت %s، اللي بعده %s." % (near["watch_tf"], p(near["price"]), p(far["price"]) if far["key"] != near["key"] else "مفيش مستوى قريب"))
    return out


def position_block(pos, price_his, cfg):
    if not pos:
        return ["مفيش صفقة مسجلة عندي. لو دخلت صفقة ابعت /pos عشان أتابعها معاك."]
    side = 1 if pos["side"] == "long" else -1
    pts = (price_his - pos["entry"]) * side
    usd = pts * float(pos.get("lot", 0)) * float(cfg["usd_per_point_per_lot"])
    sign = "+" if pts >= 0 else ""
    target = pos.get("target")
    target_note = ""
    if target and str(pos.get("target_source", "")).startswith("structural"):
        target_note = " (هدف ستراكتشرال، بدّله لو عندك رقم تاني)"
    rows = ["الصفقة: %s من %s | ستوبك %s%s" % (
        "شراء" if side > 0 else "بيع", p(pos["entry"]), p(pos["stop"]),
        (" | هدف %s%s" % (p(target), target_note)) if target else " | الهدف لسه مش محدد")]
    rows.append("النتيجة دلوقتي: %s%.1f نقطة (حوالي %.2f دولار)" % (sign, pts, abs(usd)))
    to_stop = (pos["stop"] - price_his) * side
    rows.append("باقي لستوبك %.1f نقطة." % abs(to_stop))
    trail = pos.get("trail")
    if trail is not None:
        rows.append("الستوب المتحرك في سجلي %s (مش على المنصة)، باقي له %.1f نقطة." % (
            p(trail), abs((float(trail) - price_his) * side)))
    if target:
        rows.append("باقي للهدف %.1f نقطة." % abs((target - price_his) * side))
    return rows


def setup_rows(setup, price_his):
    """One frame's CRT as the same short lines the alert uses: its own stop and target."""
    direction = setup.get("direction")
    htf = setup.get("htf")
    if setup_spent(setup, price_his):
        return [dir_line(None, "CRT %s خلص، هدفه %s اتحقق" % (htf, p(setup.get("target"))))]
    rows = [dir_line(direction, "CRT %s" % htf)]
    fvg = setup.get("fvg")
    if fvg:
        rows.append("دخول: فجوة %s %s-%s أو افتتاح الكاندل ٣" % (
            setup.get("ltf"), p(fvg["bot"]), p(fvg["top"])))
    else:
        rows.append("دخول: افتتاح الكاندل ٣ على %s" % setup.get("ltf"))
    rows.append("ستوب: %s (%s)" % (p(setup.get("stop")), "CRL" if direction == "long" else "CRH"))
    rows.append("هدف: %s (الضفة التانية)" % p(float(setup.get("target"))))
    return rows


def signal_block(verdict, crt_data, price_his, levels):
    """The lines the alerts use, for the plan and /dir: one block per frame's CRT."""
    setups = (verdict or {}).get("setups") or []
    if setups and (verdict or {}).get("state") in ("aligned", "turned"):
        rows = []
        for setup in setups:
            if rows:
                rows.append("")
            rows.extend(setup_rows(setup, price_his))
        return rows
    direction, note = verdict_direction(verdict, crt_data, price_his)
    return [dir_line(direction, note)]


def plan_text(cfg, tz, quote, price_his, levels, lvl_data, struct, pos, calib,
              crt_data=None, asia=None, verdict=None, now=None):
    now = now or quote["ts"]
    dt = local_dt(now, tz)
    rows = ["خطة النهارده، %s %s" % (DAY_AR[dt.weekday()], dt.strftime("%d/%m"))]
    rows.extend(signal_block(verdict, crt_data, price_his, levels))
    rows.append("السعر %s | شارتك %s | %s" % (p(quote["price"]), p(price_his), calib_line(calib, cfg)))
    rows.append("")
    rows.append("المستويات:")
    rows.extend(levels_block(levels))
    if pos:
        rows.append("")
        rows.extend(position_block(pos, price_his, cfg))
    return "\n".join(rows)


def closed_today(ledger, tz, now):
    day = local_dt(now, tz).date()
    return [t for t in (ledger or []) if local_dt(t.get("closed_ts") or 0, tz).date() == day]


def eod_text(cfg, tz, quote, price_his, bundle, pos, calib, events, touched=None, now=None,
             ledger=None):
    now = now or quote["ts"]
    dt = local_dt(now, tz)
    day = (bundle.get("1d") or [])
    rows = ["ملخص اليوم، %s" % dt.strftime("%d/%m"), ""]
    if day:
        cur = day[-1]
        rows.append("افتتاح %s | أعلى %s | أدنى %s | دلوقتي %s" % (
            p(cur[1]), p(cur[2]), p(cur[3]), p(price_his)))
        rows.append("الرينج: %.1f نقطة." % (cur[2] - cur[3]))
    if touched:
        rows.append("")
        rows.append("مستويات لمستها الحركة النهارده:")
        for line in touched:
            rows.append("• " + line)
    rows.append("")
    done = closed_today(ledger, tz, now)
    if done:
        total = sum(float(t.get("points") or 0) for t in done)
        rows.append("الصفقات اللي اتقفلت النهارده: %d، مجموع %s%.1f نقطة." % (
            len(done), "+" if total >= 0 else "", total))
        for t in done[-3:]:
            rows.append("• %s من %s، خرج %s، %s%.1f نقطة، %.2f R" % (
                "بيع" if t.get("side") == "short" else "شراء", p(t.get("entry")), p(t.get("exit")),
                "+" if float(t.get("points") or 0) >= 0 else "", float(t.get("points") or 0),
                float(t.get("r") or 0)))
    rows.extend(position_block(pos, price_his, cfg))
    if not pos and not done:
        rows.append("مفيش صفقة مفتوحة ومفيش صفقات اتقفلت النهارده.")
    if events:
        rows.append("")
        rows.append("اللي حصل النهارده:")
        for e in events[-5:]:
            rows.append("• " + e)
    rows.append("")
    rows.append(calib_line(calib, cfg))
    return "\n".join(rows)


def alert_text(kind, lv, price_his, tf, extra=""):
    head_line = ""
    if kind == "sweep":
        side = "فوق" if lv["kind"] == "high" else "تحت"
        head = "سحب %s %s (%s)" % (side, p(lv["price"]), lv["label"])
        head_line = dir_line(event_direction({"type": kind, "level": lv}, price_his))
        body = "الشمعة عدت المستوى ورجعت جوه. ده أول شرط من شروط الانعكاس، مش إشارة دخول لوحدها."
    elif kind == "break":
        side = "فوق" if lv["kind"] == "high" else "تحت"
        head = "كسر %s بإغلاق %s (%s)" % (side, tf, lv["label"])
        head_line = dir_line(event_direction({"type": kind, "level": lv}, price_his))
        body = "الإغلاق عدى المستوى بـ %.1f نقطة. الفكرة اللي كانت مبنية على المستوى ده بقت ملغية." % abs(price_his - lv["price"])
    elif kind == "near_level":
        head = "السعر قرب من مستوى %s" % lv["label"]
        head_line = dir_line(event_direction({"type": kind, "level": lv}, price_his))
        body = "المستوى %s، والسعر %s. الفرق %.1f نقطة." % (p(lv["price"]), p(price_his),
                                                             abs(price_his - lv["price"]))
    elif kind == "fvg_filled":
        head = "فجوة %s اتغطت" % ("صاعدة" if lv.get("up") else "هابطة")
        head_line = dir_line(None, "الفجوة اتغطت، يعني المنطقة اللي كنت مستنيها بطلت")
        body = "المنطقة بين %s و %s اتغطت بالكامل على فريم %s." % (p(lv.get("bot", 0)), p(lv.get("top", 0)), lv.get("tf", ""))
    elif kind == "near_trail":
        head = "قربت من الستوب المتحرك في سجلي"
        body = "السعر %s، باقي %.1f نقطة عليه. ده مستوى السجل، مش ستوبك على المنصة." % (
            p(price_his), abs(price_his - float(lv)))
        return head + "\n" + body
    elif kind == "near_stop":
        head = "قربت من ستوبك"
        body = "السعر %s، باقي %.1f نقطة على الستوب." % (p(price_his), abs(price_his - lv))
        return head + "\n" + body
    elif kind == "near_target":
        head = "قربت من الهدف"
        body = "السعر %s، باقي %.1f نقطة على الهدف." % (p(price_his), abs(price_his - lv))
        return head + "\n" + body
    else:
        return extra or kind
    return "\n".join([line for line in (head_line, head, body) if line])


def welcome_text(cfg, quote, price_his, calib):
    rows = ["البوت شغال. أنا عينك على %s، مش وسواس بيديك دخول." % cfg.get("symbol", "XAUUSD"), ""]
    rows.append("هبعتلك: خطة الصبح الساعة %s، تنبيه لما مستوى يتكسر أو يتعمل عليه سحب، وملخص آخر اليوم الساعة %s." % (
        cfg["plan_time"], cfg["eod_time"]))
    rows.append("")
    if quote:
        rows.append("السعر دلوقتي من الفيد: %s" % p(quote["price"]))
        rows.append(calib_line(calib, cfg))
    rows.append("")
    rows.append("أول حاجة محتاجها منك: رقم السعر اللي على شارت Exness دلوقتي، في رسالة لوحده زي 3783.45. من غير الرقم ده الأرقام هتطلع مزحلقة عن شارتك.")
    rows.append("")
    rows.append("الأوامر: /plan خطة | /chart شارت | /price سعر | /pos صفقة | /close قفل الصفقة | /mute هدوء | /help")
    return "\n".join(rows)


def help_text():
    return "\n".join([
        "الأوامر:",
        "/plan خطة اليوم مع الشارت",
        "/chart [5m|15m|1h|4h] شارت بأي فريم",
        "/price السعر من الفيد وعلى شارتك",
        "/dir الاتجاه: بيع ولا شرا",
        "/why شرح آخر تنبيه بالتفصيل",
        "/calib 3783.45 معايرة على سعر شارتك",
        "/pos long 3792 3765 3810 0.03 تسجيل صفقة (نوع، دخول، ستوب، هدف، لوت)",
        "/close قفل الصفقة المسجلة",
        "/status حالة المعايرة والصفقة",
        "/mute إيقاف التنبيهات | /unmute تشغيلها",
        "لو بعتلي صورة شارت، هحاول أقرأ السعر منها وأأكدك عليه.",
    ])


def news_text(event, when):
    rows = ["خبر مهم بعد نص ساعة: %s" % event.get("title", ""),
            "الميعاد %s بتوقيت القاهرة." % when]
    rows.insert(0, dir_line(None, "الخبر بيضرب في الاتجاهين، مفيش جهة قبل ما يطلع"))
    if event.get("forecast") or event.get("previous"):
        rows.append("المتوقع %s | السابق %s" % (event.get("forecast") or "-", event.get("previous") or "-"))
    rows.append("أخبار زي دي بتحرك السوق بعنف في ثواني. أحسن حاجة إنك تكون بره السوق أو بحجم صغير.")
    return "\n".join(rows)


def review_text(ledger, tz):
    """The 30-trade review: count, win rate, average R, overtrading pattern."""
    trades = sorted(ledger, key=lambda t: t.get("opened_ts") or 0)
    n = len(trades)
    if not n:
        return "مفيش صفقات مسجلة لسه."
    wins = [t for t in trades if t["points"] > 0]
    losses = [t for t in trades if t["points"] <= 0]
    win_rate = 100.0 * len(wins) / n
    avg_r = sum(t["r"] for t in trades) / n
    avg_win = sum(t["r"] for t in wins) / len(wins) if wins else 0.0
    avg_loss = sum(t["r"] for t in losses) / len(losses) if losses else 0.0
    streak = worst = 0
    for t in trades:
        if t["points"] > 0:
            streak = 0
        else:
            streak += 1
            worst = max(worst, streak)
    weeks = {}
    for t in trades:
        try:
            key = datetime.fromtimestamp(t["opened_ts"], tz).strftime("%G-W%V")
        except Exception:
            continue
        weeks[key] = weeks.get(key, 0) + 1
    busiest = max(weeks.items(), key=lambda kv: kv[1]) if weeks else ("-", 0)
    best = max(trades, key=lambda t: t["points"])
    worst_trade = min(trades, key=lambda t: t["points"])
    rows = ["مراجعة %d صفقة" % n, ""]
    rows.append("عدد الصفقات: %d | كسبانة %d | خسرانة %d" % (n, len(wins), len(losses)))
    rows.append("نسبة الكسب: %.0f%%" % win_rate)
    rows.append("متوسط R: %+.2f | متوسط الكسب %+.2f R | متوسط الخسارة %+.2f R" % (avg_r, avg_win, avg_loss))
    rows.append("أطول سلسلة خسارة: %d صفقات ورا بعض" % worst)
    rows.append("أكتر أسبوع في الصفقات: %s بـ %d صفقة (متوسط %.1f في الأسبوع)" % (busiest[0], busiest[1], n / max(1, len(weeks))))
    rows.append("أحسن صفقة %+.1f نقطة | أسوأ صفقة %+.1f نقطة" % (best["points"], worst_trade["points"]))
    outside = [t for t in trades if t.get("plan_verdict") == "stay_out"]
    if outside:
        rows.append("صفقات اتاخدت والبوت كان قايل اقعد بره: %d من %d" % (len(outside), n))
    rows.append("")
    if win_rate >= 50 and avg_r > 0:
        rows.append("الخلاصة: الأرقام متماسكة، المشكلة مش في الاستراتيجية.")
    elif avg_r <= 0:
        rows.append("الخلاصة: متوسط R سلبي، يعني حتى بنسبة كسب كويسة الحجم أو الستوب مش مظبوطين.")
    else:
        rows.append("الخلاصة: نسبة الكسب أقل من النص، شوف عدد الصفقات اللي بتدخلها في الأسبوع.")
    if busiest[1] >= 3:
        rows.append("فرط التداول: في أسبوع دخلت %d صفقات وانت مسموح بـ 2. ده اللي بيأكل الأرباح." % busiest[1])
    return "\n".join(rows)


def verdict_block(verdict, crt_data, asia):
    """The day's verdict, stated plainly."""
    state = verdict.get("state")
    rows = []
    if state in ("aligned", "turned"):
        for n, setup in enumerate(verdict.get("setups") or []):
            if n:
                rows.append("")
            side = side_word(setup.get("direction"))
            if state == "turned":
                mine = side_word(verdict.get("pos_side"))
                rows.append("الحكم: الموديل بقى عكس صفقتك. CRT على %s نازل %s اتقفل %s وانت %s." % (
                    setup.get("htf"), setup.get("ltf"), side, mine))
                rows.append("يعني الصفقة المفتوحة مابقاش وراها سيت أب من موديلك. ده مش أمر إنك تقفل، "
                            "ده معلومة إن الأساس اللي دخلت بيه اتغير.")
                rows.append("الإشارة الجديدة ستوبها %s وهدفها الضفة التانية %s." % (
                    p(setup.get("stop")), p(setup.get("target"))))
                continue
            rows.append("CRT %s: سيت أب %s نازل على %s." % (setup.get("htf"), side, setup.get("ltf")))
            rows.append("الكاندل التانية سحبت %s %s ورجعت جوه بإغلاق كامل." % (
                "فوق" if setup.get("sweep_side") == "high" else "تحت",
                p(setup.get("crh") if setup.get("sweep_side") == "high" else setup.get("crl"))))
            rows.append("الستوب %s، والهدف الضفة التانية %s." % (p(setup.get("stop")), p(setup.get("target"))))
            if setup_spent(setup, verdict.get("price_his")):
                rows.append("الهدف ده اتحقق خلاص، يعني الحركة اللي السيت أب ده كان بيتوقعها حصلت. "
                            "مفيش دخول جديد على نفس السيت أب، استنى واحد جديد.")
            fvg = setup.get("fvg")
            if fvg:
                rows.append("الدخول من الفجوة على %s بين %s و %s، أو من افتتاح الكاندل التالتة." % (
                    setup.get("ltf"), p(fvg["bot"]), p(fvg["top"])))
            else:
                rows.append("مفيش فجوة على %s، فالدخول من افتتاح الكاندل التالتة." % setup.get("ltf"))
    elif state == "wait":
        if verdict.get("reason") == "in_trade":
            rows.append("الحكم: عندك صفقة مفتوحة، مفيش دخول جديد غير لما تقفلها.")
        elif verdict.get("reason") == "stop_not_confirmed":
            for rung in verdict.get("held") or [verdict.get("rung") or {}]:
                extreme = rung.get("candle2_low") if rung.get("sweep_side") == "low" else rung.get("candle2_high")
                rows.append("الحكم: استنى. CRT %s %s لسه قايم بس الستوب مش مؤكد: الكاندل سحبت لـ %s والستوب %s جوه السحب." % (
                    rung.get("htf"), side_word(rung.get("direction")), p(extreme), p(rung.get("stop"))))
                rows.append("مش هعتبره ضرب ستوب غير لما السعر يعدي %s. الدخول من افتتاح الكاندل ٣ والهدف %s." % (
                    p(extreme), p(rung.get("target"))))
        else:
            line = live_line(verdict)
            rung = verdict.get("rung") or {}
            if line:
                rows.append("الحكم: استنى. " + line)
                if any((r or {}).get("swept_both") for r in verdict.get("live") or []):
                    rows.append("الكاندل اللي سحبت الضهرين مش CRT، فمفيش سيت أب عليها.")
                else:
                    rows.append("مفيش دخول قبل ما تقفل جوه الرينج بجسمها كله.")
            else:
                rows.append("الحكم: استنى. الكاندل التانية على %s لسه مفتوحة، سحبت %s %s ولسه مقفلتش جوه." % (
                    rung.get("htf"), "فوق" if rung.get("sweep_side") == "high" else "تحت",
                    p(rung.get("crh") if rung.get("sweep_side") == "high" else rung.get("crl"))))
                rows.append("مفيش دخول قبل ما تقفل جوه الرينج بجسمها كله.")
    else:
        reason = verdict.get("reason")
        if reason == "blackout":
            rows.append("الحكم: اقعد بره. في خبر عالي التأثير دلوقتي، ومفيش دخول في نص ساعة حواليه.")
        else:
            rows.append("الحكم: مفيش حاجة متطابقة النهارده. اقعد بره السوق.")
            rows.append("مفيش رينج اتسحب ورجع جوه على أي درجة من السلم. اليوم ده مش يومك.")
    if asia:
        line = "رينج آسيا: %s - %s" % (p(asia["low"]), p(asia["high"]))
        if asia.get("touched_high"):
            line += "، واتلمس من فوق"
        if asia.get("touched_low"):
            line += "، واتلمس من تحت"
        if not asia.get("touched_high") and not asia.get("touched_low"):
            line += "، ولسه ماتلمسش"
        rows.append(line)
    return rows


def crt_lines(crt_data):
    rows = []
    for rung in crt_data.get("rungs", []):
        if rung["complete"]:
            from .crt import stop_beyond_sweep
            tail = "" if stop_beyond_sweep(rung) else "، والستوب مش مؤكد (جوه السحب)"
            rows.append("%s نازل %s: سحب %s ورجع جوه، اتجاه %s%s" % (
                rung["htf"], rung["ltf"], "فوق" if rung["sweep_side"] == "high" else "تحت",
                side_word(rung["direction"]), tail))
        elif rung["sweep_side"]:
            rows.append("%s نازل %s: الكاندل التانية سحبت %s ولسه مفتوحة" % (
                rung["htf"], rung["ltf"], "فوق" if rung["sweep_side"] == "high" else "تحت"))
    return rows


def crt_alert(rung, levels=None, now_ts=None, price_his=None):
    """Five short lines for a CRT signal: the direction line names the CRT frame.

    One entry per message, and it is the one he can act on at the moment of
    sending: a gap that price is inside, or that price has not reached yet and
    is therefore a resting limit (named with its distance from price). Only
    when price has already gone through the gap does the candle-three open
    stand alone. Every point figure belongs to that one entry.
    """
    direction = rung["direction"]
    rows = [dir_line(direction, "CRT %s" % rung["htf"])]
    age = bar_age(rung.get("candle2_ts"), rung["htf"], now_ts)
    tail = (" (الكاندل ٢ قفلت %s)" % age) if age else ""
    fvg = rung.get("fvg")
    ref = None
    gap_line = None
    if fvg:
        bot_p, top_p = float(fvg["bot"]), float(fvg["top"])
        at_price = price_his is not None and bot_p <= float(price_his) <= top_p
        ahead = price_his is None or (float(price_his) < bot_p if direction == "short"
                                      else float(price_his) > top_p)
        if at_price or ahead:
            ref = bot_p if direction == "short" else top_p
            where = ""
            if ahead and price_his is not None:
                dist = abs(bot_p - float(price_his)) if direction == "short" else abs(float(price_his) - top_p)
                where = (" (فوق السعر %.1f نقطة)" if direction == "short" else " (تحت السعر %.1f نقطة)") % dist
            gap_line = "دخول: فجوة %s %s-%s%s%s" % (rung["ltf"], p(bot_p), p(top_p), where, tail)
    if gap_line:
        rows.append(gap_line)
    else:
        # price already went through the gap: the only entry left is the open,
        # and the points must come from that open, not from wherever price is
        if rung.get("candle3_open") is not None:
            ref = float(rung["candle3_open"])
        elif price_his is not None:
            ref = float(price_his)
        rows.append("دخول: افتتاح الكاندل ٣ على %s%s" % (rung["ltf"], tail))
    edge = "CRL" if direction == "long" else "CRH"
    # a stop level with no distance beats a zero or negative one: within the
    # measured feed gap the entry and the stop are the same number, and "0.0
    # نقطة" reads as a broken message rather than a tight stop
    from .crt import CRT_CLOSE_SLACK
    show = ref is not None and abs(float(ref) - float(rung["stop"])) > CRT_CLOSE_SLACK
    rows.append("ستوب: %s (%s%s)" % (p(rung["stop"]), edge,
                                     "، %s نقطة" % pts(ref, rung["stop"]) if show else ""))
    target = float(rung["target"])
    rows.append("هدف ١: %s (الضفة التانية%s)" % (
        p(target), "، %s نقطة" % pts(ref, target) if ref else ""))
    return "\n".join(rows)


def crt_alert_full(rung, levels=None):
    side = "فوق" if rung["sweep_side"] == "high" else "تحت"
    rows = [dir_line(rung["direction"], "CRT %s" % rung["htf"]),
            "CRT على %s اتقفل، والدخول من %s" % (rung["htf"], rung["ltf"]),
            "الكاندل التانية سحبت %s %s ورجعت جوه الرينج بجسمها كله." % (
                side, p(rung["crh"] if rung["sweep_side"] == "high" else rung["crl"]))]
    fvg = rung.get("fvg")
    if fvg:
        rows.append("الدخول: الفجوة على %s بين %s و %s، أو افتتاح الكاندل التالتة." % (
            rung["ltf"], p(fvg["bot"]), p(fvg["top"])))
    else:
        rows.append("الدخول: افتتاح الكاندل التالتة، مفيش فجوة على %s." % rung["ltf"])
    stop_edge = "CRL" if rung["direction"] == "long" else "CRH"
    rows.append("الستوب: %s (%s بتاع الرينج)" % (p(rung["stop"]), stop_edge))
    rows.append("الهدف الأول: %s (الضفة التانية)" % p(rung["target"]))
    return "\n".join(rows)


def retest_alert(event):
    lv = event["level"]
    if event["type"] == "asia_touch":
        side = "فوق" if lv.get("side") == "high" else "تحت"
        return "\n".join(["السعر لمس %s %s" % (lv["label"], p(lv["price"])),
                          "ده أول لمس للرينج بعد ما اتقفل، ومن هنا بتبدأ حركة الجلسة. %s" % (
                              "لو اغلق فوقها بجسمه تبقى قوة، ولو رجع تحتها تبقى فخ." if side == "فوق"
                              else "لو اغلق تحتها بجسمه تبقى ضعف، ولو رجع فوقها تبقى فخ.")])
    up = lv.get("up")
    return "\n".join(["السعر رجع على %s" % lv["label"],
                      "المنطقة بين %s و %s، وهي لسه ماتغطتش بالكامل." % (p(lv.get("bot")), p(lv.get("top"))),
                      "لو اغلق جوه الفجوة وارتد منها، ده مكان الدخول اللي انت بتدور عليه. %s" % (
                          "الفجوة صاعدة، يعني الدعم تحت." if up else "الفجوة هابطة، يعني المقاومة فوق.")])


def _reason_line(ev, price_his):
    kind = ev["type"]
    lv = ev.get("level") or {}
    if kind == "near_level":
        return "قرب من %s (%s)، الفرق %.1f نقطة" % (lv.get("label"), p(lv.get("price")),
                                                    abs(price_his - float(lv.get("price", 0))))
    if kind == "fvg_retest":
        return "رجع على %s بين %s و %s" % (lv.get("label"), p(lv.get("bot")), p(lv.get("top")))
    if kind == "fvg_filled":
        return "فجوة %s اتغطت بالكامل" % ("صاعدة" if lv.get("up") else "هابطة")
    if kind == "near_stop":
        return "قرب من الستوب %s، باقي %.1f نقطة" % (p(ev.get("price")), abs(price_his - float(ev.get("price", 0))))
    if kind == "near_target":
        return "قرب من الهدف %s، باقي %.1f نقطة" % (p(ev.get("price")), abs(price_his - float(ev.get("price", 0))))
    if kind == "asia_touch":
        return "لمس %s (%s)" % (lv.get("label"), p(lv.get("price")))
    if kind == "sweep":
        return "سحب %s %s ورجع جوه" % ("فوق" if lv.get("kind") == "high" else "تحت", lv.get("label"))
    if kind == "break":
        return "كسر %s (%s)" % (lv.get("label"), p(lv.get("price")))
    return lv.get("label") or kind


FRAME_ORDER = ["1w", "1d", "4h", "1h", "30m", "15m", "5m", "1m"]


MIN_TARGET_POINTS = 2.0   # sanity margin only: a target must sit clear of the zone, not on its edge


def event_price(ev):
    lv = ev.get("level")
    if isinstance(lv, dict) and lv.get("price") is not None:
        return float(lv["price"])
    if ev.get("price") is not None:
        return float(ev["price"])
    return None


def zone_band(cluster):
    """The zone's two edges: event prices plus the far edge of any gap in it."""
    prices = []
    for ev in cluster.get("events", []):
        p0 = event_price(ev)
        if p0 is not None:
            prices.append(p0)
        lv = ev.get("level") or {}
        for k in ("bot", "top"):
            if lv.get(k) is not None:
                prices.append(float(lv[k]))
    if not prices:
        return None, None
    return min(prices), max(prices)


def targets_beyond(levels, band_low, band_high, direction, count=2, margin=MIN_TARGET_POINTS,
                   price_his=None):
    """Real numbers from his own ladder, clear of the zone and still ahead of price."""
    out = []
    for lv in (levels or []):
        price = float(lv.get("price") or 0)
        # a target has to be worth the trade, not a hair in front of price: a
        # level 0.4 points ahead is where price already is, not a target
        if direction == "long" and price >= band_high + margin:
            if price_his is None or price > price_his + margin:
                out.append((price, lv.get("label") or ""))
        elif direction == "short" and price <= band_low - margin:
            if price_his is None or price < price_his - margin:
                out.append((price, lv.get("label") or ""))
    out.sort(key=lambda item: item[0], reverse=(direction == "short"))
    seen, unique = set(), []
    for price, label in out:
        key = round(price, 2)
        if key in seen:
            continue
        seen.add(key)
        unique.append((price, label))
    return unique[:count]


def zone_entry_frame(cluster):
    """The finest frame inside the zone: the one a close has to happen on."""
    frames = []
    for ev in cluster.get("events", []):
        lv = ev.get("level") or {}
        tf = ev.get("tf") or lv.get("tf") or lv.get("watch_tf")
        if tf and tf not in frames:
            frames.append(tf)
    if not frames:
        return None
    frames.sort(key=lambda f: FRAME_ORDER.index(f) if f in FRAME_ORDER else len(FRAME_ORDER))
    return frames[-1]


FRAME_SECONDS = {"1w": 604800, "1d": 86400, "4h": 14400, "1h": 3600,
                 "30m": 1800, "15m": 900, "5m": 300, "1m": 60}


def age_words(seconds):
    """How old a closed candle is, in the shortest honest words."""
    if seconds is None:
        return ""
    minutes = seconds / 60.0
    if minutes < 2:
        return "قبل ثواني"
    if minutes < 60:
        return "قبل %d د" % int(minutes)
    return "قبل %d س" % int(minutes / 60)


def bar_age(ts, tf, now_ts=None):
    """Age of a closed candle: now minus the moment that candle closed."""
    import time
    if not ts or not tf:
        return ""
    step = FRAME_SECONDS.get(tf)
    if not step:
        return ""
    now_ts = now_ts or time.time()
    age = now_ts - (float(ts) + step)
    if age < 0:            # candle has not closed yet: no honest age to give
        return ""
    return age_words(age)


def stop_moved_line(entry, new_stop, side):
    """One line when the trailed level changes: the level, and the points from
    his entry. It is the record's level, so the line says so and names his own
    stop as untouched."""
    move = (float(new_stop) - float(entry)) * (1 if side == "long" else -1)
    return "الستوب المتحرك في سجلي: %s (%s%.1f نقطة من دخولك).\nده مستوى السجل، مش ستوبك على المنصة." % (
        p(new_stop), "+" if move >= 0 else "-", abs(move))


def trail_touched_line(level, entry, side, typed_stop):
    """The trailed level was touched: a touch on this record, not his exit."""
    move = (float(level) - float(entry)) * (1 if side == "long" else -1)
    return "\n".join([
        "الستوب المتحرك اتمس: %s (%s%.1f نقطة من دخولك)." % (
            p(level), "+" if move >= 0 else "-", abs(move)),
        "ده مستوى سجلي مش تنفيذ على المنصة، وستوبك اللي كتبته %s ممكن يكون لسه شغال." % p(typed_stop),
        "لو خرجت من الصفقة ابعت /close والسعر.",
    ])


def pts(a, b):
    """Distance between two of his numbers, in points, one decimal."""
    return "%.1f" % abs(float(a) - float(b))


def short_target_line(n, price, label=None):
    """هدف ١: 3793.94 - the number alone unless a short label fits."""
    label = (label or "").strip()
    tail = " (%s)" % label if label and len(label) <= 12 else ""
    return "هدف %s: %s%s" % (n, p(price), tail)


def zone_alert(cluster, price_his, levels=None, now_ts=None, rung=None):
    """Five short lines: side, entry, stop, two targets. The why lives behind /why."""
    direction, dir_note = zone_direction(cluster, price_his)
    band_low, band_high = zone_band(cluster)
    if direction not in ("long", "short"):
        return dir_line(None, "مفيش اتجاه")
    if band_low is None or (band_high - band_low) <= 0:
        # one price is not a zone: there is no stop to place, so nothing to say
        return dir_line(None, "مستوى واحد، مفيش ستوب")
    band = "%s-%s" % (p(band_low), p(band_high))
    frame = zone_entry_frame(cluster)
    # the price he actually acts at, never the zone range: a long triggers on a
    # close above the top edge, a short on a close below the bottom edge
    trigger = band_high if direction == "long" else band_low
    stop = band_low if direction == "long" else band_high
    already = zone_missed(cluster, price_his)
    if already:
        entry = "دخول: فات، السعر خرج من %s" % band
    else:
        age = ""
        if frame:
            newest = 0
            for ev in cluster.get("events", []):
                # only a candle-close event has an age worth quoting. A gap
                # retest or fill is a live price event: its "born" stamp is
                # when the gap appeared, not when the signal fired.
                bar = ev.get("bar")
                if not bar:
                    continue
                lv = ev.get("level") or {}
                ts = bar[0]
                ev_tf = ev.get("tf") or lv.get("tf") or lv.get("watch_tf")
                if ts and ev_tf == frame and float(ts) > newest:
                    newest = float(ts)
            age = bar_age(newest, frame, now_ts)
        entry = "دخول: إغلاق %s%s %s%s" % (
            (frame + " ") if frame else "",
            "فوق" if direction == "long" else "تحت",
            p(trigger), (" (%s)" % age) if age else "")
    if rung:
        # inside a CRT the frame is its own trade: its CRH/CRL is the stop and the
        # opposite edge is the target, never the zone edge or another frame's level
        stop, target = float(rung["stop"]), float(rung["target"])
        edge = "CRL" if direction == "long" else "CRH"
        return "\n".join([dir_line(direction, dir_note or "CRT %s" % rung["htf"]), entry,
                           "ستوب: %s (%s، %s نقطة)" % (p(stop), edge, pts(trigger, stop)),
                           "هدف ١: %s (الضفة التانية، %s نقطة)" % (p(target), pts(trigger, target))])
    tg = targets_beyond(levels, band_low, band_high, direction, price_his=price_his)
    rows = [dir_line(direction, dir_note), entry,
            "ستوب: %s (%s نقطة)" % (p(stop), pts(trigger, stop))]
    if tg:
        rows.append("هدف ١: %s (%s نقطة)" % (p(tg[0][0]), pts(trigger, tg[0][0])))
        rows.append("هدف ٢: %s (%s نقطة)" % (p(tg[1][0]), pts(trigger, tg[1][0])) if len(tg) > 1
                    else "هدف ٢: مفيش مستوى قدامه")
    else:
        rows.append("هدف ١: مفيش مستوى قدامه")
        rows.append("هدف ٢: مفيش مستوى قدامه")
    return "\n".join(rows)


def zone_alert_full(cluster, price_his, levels=None, rung=None):
    """One message for everything that happened inside the same zone: side, entry, stop, targets."""
    direction, dir_note = zone_direction(cluster, price_his)
    band_low, band_high = zone_band(cluster)
    if band_low is not None and (band_high - band_low) >= 0.05:
        head = "منطقة %s - %s | السعر %s" % (p(band_low), p(band_high), p(price_his))
    else:
        head = "مستوى %s | السعر %s" % (p(cluster["low"]), p(price_his))
    rows = [dir_line(direction, dir_note), head]
    entry_frame = zone_entry_frame(cluster)
    entry_tf = ("شمعة %s" % entry_frame) if entry_frame else "شمعة"

    if any(ev["type"] == "near_stop" for ev in cluster["events"]):
        rows.append("")
        rows.append("ده ستوبك. لو الفكرة اتلغت اقفلها بإيدك بدل ما تسيبها تاخدك.")
    elif any(ev["type"] == "near_target" for ev in cluster["events"]):
        rows.append("")
        rows.append("ده هدفك. القرار قرارك، بس متسيبهاش ترجع عليك.")
    else:
        rows.append("")
        rows.append("دي منطقة شغل، يعني مكان بيتاخد منه قرار، مش دخول على أول لمس.")
        if direction in ("long", "short") and band_low is not None \
                and (band_high - band_low) > 0:
            if direction == "long":
                stop, trigger, edge = band_low, "فوق %s" % p(band_high), "حدها الوطي"
            else:
                stop, trigger, edge = band_high, "تحت %s" % p(band_low), "حدها العالي"
            already = (direction == "long" and price_his > band_high) or \
                      (direction == "short" and price_his < band_low)
            if already:
                rows.append("الدخول: الإغلاق اللي %s حصل خلاص والسعر دلوقتي %s، فالدخول من هنا متأخر. "
                            "استنى رجوعه جوه المنطقة (%s - %s)." % (
                                trigger, p(price_his), p(band_low), p(band_high)))
            else:
                rows.append("الدخول: %s تقفل بجسمها جوه المنطقة، وبعدها شمعة تقفل %s." % (
                    entry_tf, trigger))
            if rung:
                stop = float(rung["stop"])
                edge = "%s بتاع CRT %s" % ("CRL" if direction == "long" else "CRH", rung["htf"])
            rows.append("الستوب: %s (%s)" % (p(stop), edge))
            tg = targets_beyond(levels, band_low, band_high, direction, price_his=price_his)
            if rung:
                rows.append("الهدف: %s (الضفة التانية بتاعة CRT %s)" % (p(float(rung["target"])), rung["htf"]))
            elif tg:
                rows.append("الهدف الأول: %s (%s)" % (p(tg[0][0]), tg[0][1]))
                if len(tg) > 1:
                    rows.append("الهدف التاني: %s (%s)" % (p(tg[1][0]), tg[1][1]))
                else:
                    rows.append("مفيش مستوى تاني على الشارت في الاتجاه ده، الهدف الأول هو الأخير.")
            else:
                rows.append("الهدف: مفيش مستوى على الشارت قدام السعر في الاتجاه ده، "
                            "فمفيش رقم أهداف أديهولك.")
        elif direction in ("long", "short"):
            rows.append("مش محدد: المنطقة دي مستوى واحد مش منطقة ليها حدين، "
                        "فمفيش ستوب من الموديل عليها. استنى CRT أو فجوة ليها ضفتين.")
        else:
            rows.append("مش محدد: مفيش اتجاه من الموديل على المنطقة دي، "
                        "فمفيش ستوب ولا هدف أديهولك من غير ما أخترع أرقام.")

    rows.append("")
    rows.append("الأسباب:")
    for ev in cluster["events"]:
        rows.append("- " + _reason_line(ev, price_his))
    return "\n".join(rows)

def against_position(rung_dir, pos_side):
    """Say it plainly when a fresh CRT points the other way from his open trade."""
    rung = side_word(rung_dir)
    pos = side_word(pos_side)
    return ("خد بالك: الإشارة الجديدة %s وانت %s. الموديل بقى عكس صفقتك، "
            "يعني السيت أب اللي دخلت بيه مابقاش موجود. مش بقولك اقفل، القرار قرارك." % (rung, pos))

def news_bundle(events, when):
    """One release time can carry several releases: say it once, list them all."""
    titles = [e.get("title", "") for e in events if e.get("title")]
    rows = ["خبر مهم بعد نص ساعة: %d أخبار في نفس الميعاد." % len(titles)]
    rows.insert(0, dir_line(None, "الأخبار دي بتضرب في الاتجاهين، مفيش جهة قبل ما تطلع"))
    rows.extend("- %s" % title for title in titles)
    rows.append("الميعاد %s بتوقيت القاهرة." % when)
    facts = ["%s: متوقع %s | سابق %s" % (e.get("title", ""), e.get("forecast") or "-",
                                        e.get("previous") or "-")
             for e in events if e.get("forecast") or e.get("previous")]
    if facts:
        rows.append(" | ".join(facts))
    rows.append("أخبار زي دي بتحرك السوق بعنف في ثواني. أحسن حاجة إنك تكون بره السوق أو بحجم صغير.")
    return "\n".join(rows)
