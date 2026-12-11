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


def setup_spent(setup, price_his):
    """True when the move this setup predicted already reached its target."""
    from .crt import target_passed
    return target_passed(setup, price_his)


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
    if state == "wait" and verdict.get("reason") == "target_reached":
        return None, "الهدف اتحقق خلاص، مفيش حاجة فاضلة على السيت أب ده"
    if state == "wait":
        if verdict.get("reason") == "in_trade":
            return None, "عندك صفقة مفتوحة"
        if verdict.get("reason") == "stop_not_confirmed":
            held = verdict.get("held") or [verdict.get("rung") or {}]
            rung = held[0]
            extreme = rung.get("candle2_low") if rung.get("sweep_side") == "low" else rung.get("candle2_high")
            return rung.get("direction"), "الستوب مش مؤكد: السحب لـ %s والستوب %s جوه السحب" % (
                p(extreme), p(rung.get("stop")))
        if verdict.get("reason") == "bar_refused":
            frames = "، ".join(str(r.get("htf")) for r in verdict.get("refused") or [])
            return None, "بيانات %s مش متسقة، مش هبني عليها" % frames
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
    """One frame's CRT as the same entry-free lines the alert uses."""
    if setup_spent(setup, price_his):
        return [spent_line(setup, price_his)]
    return rung_line(setup, price_his).split("\n")


def signal_block(verdict, crt_data, price_his, levels):
    """The lines the alerts use, for the plan and /dir: one block per frame's CRT."""
    setups = (verdict or {}).get("setups") or []
    if setups and (verdict or {}).get("state") in ("aligned", "turned"):
        rows = []
        for setup in setups:
            if rows:
                rows.append("")
            rows.extend(setup_rows(setup, price_his))
        for done in (verdict or {}).get("spent") or []:
            rows.append(spent_line(done, price_his))
        for dead in (verdict or {}).get("stopped") or []:
            rows.append(stopped_line(dead, price_his))
        return rows
    direction, note = verdict_direction(verdict, crt_data, price_his)
    rows = [dir_line(direction, note)]
    # a finished rung keeps its one line, under the side, never inside it
    for done in (verdict or {}).get("spent") or []:
        rows.append(spent_line(done, price_his))
    for dead in (verdict or {}).get("stopped") or []:
        rows.append(stopped_line(dead, price_his))
    return rows


def plan_text(cfg, tz, quote, price_his, levels, lvl_data, struct, pos, calib,
              crt_data=None, asia=None, verdict=None, now=None):
    now = now or quote["ts"]
    dt = local_dt(now, tz)
    rows = ["خطة النهارده، %s %s" % (DAY_AR[dt.weekday()], dt.strftime("%d/%m"))]
    rows.extend(signal_block(verdict, crt_data, price_his, levels))
    rows.append("شارتك %s (الفيد %s) | %s" % (p(price_his), p(quote["price"]), calib_line(calib, cfg)))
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
    elif state == "wait":
        if verdict.get("reason") == "target_reached":
            for done in verdict.get("spent") or []:
                rows.append(spent_line(done, verdict.get("price_his")))
                rows.append("الهدف ده اتحقق خلاص، فالحركة اللي السيت أب ده كان بيتوقعها حصلت.")
        elif verdict.get("reason") == "in_trade":
            rows.append("الحكم: عندك صفقة مفتوحة، مفيش دخول جديد غير لما تقفلها.")
        elif verdict.get("reason") == "bar_refused":
            for rung in verdict.get("refused") or []:
                fault = rung.get("refused") or {}
                rows.append("الحكم: استنى. شمعة %s مقفولة عندي مش متسقة مع فريم الدخول "
                            "(فرق %s نقطة)، فمش هبني عليها مستوى ولا ستوب." % (
                                rung.get("htf"), p(fault.get("gap") or 0)))
        elif verdict.get("reason") == "stop_not_confirmed":
            for rung in verdict.get("held") or [verdict.get("rung") or {}]:
                extreme = rung.get("candle2_low") if rung.get("sweep_side") == "low" else rung.get("candle2_high")
                rows.append("الحكم: استنى. CRT %s %s لسه قايم بس الستوب مش مؤكد: الكاندل سحبت لـ %s والستوب %s جوه السحب." % (
                    rung.get("htf"), side_word(rung.get("direction")), p(extreme), p(rung.get("stop"))))
                rows.append("مش هعتبره ضرب ستوب غير لما السعر يعدي %s. والهدف %s." % (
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
    for dead in verdict.get("stopped") or []:
        rows.append(stopped_line(dead, verdict.get("price_his")))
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


def rung_line(rung, price_his=None):
    """One rung of the ladder, entry-free.

    The bot is an eye: it names no entry, so the only reward it can state
    honestly is the distance from the stop to the target, which is the whole
    range candle. The fields are the ones he asked for: frame, side, the level
    that was swept, the side the wick took, the body, the stop at the range
    candle's edge, the target at the other edge, and the reward in points.
    """
    from .crt import stop_beyond_sweep
    direction = rung.get("direction")
    htf = rung.get("htf")
    if direction not in ("long", "short") or rung.get("stop") is None \
            or rung.get("target") is None:
        return dir_line(None, "CRT %s لسه مكتملش" % htf)
    high = rung.get("sweep_side") == "high"
    level = rung.get("crh") if high else rung.get("crl")
    extreme = rung.get("candle2_high") if high else rung.get("candle2_low")
    edge = "CRH" if high else "CRL"
    # the stop sits beyond the wick, not on the range edge (the parent's reading)
    from .crt import STOP_BEYOND_WICK
    stop_edge = "بعد %s السحب بـ %s نقطة" % (
        "قاع" if direction == "long" else "قمة", p(STOP_BEYOND_WICK))
    # the reward is what is left from where price is now, the number he can act
    # on. Without a price the line states the structure and no reward at all.
    reward = None if price_his is None else abs(float(rung["target"]) - float(price_his))
    tail = "" if stop_beyond_sweep(rung) else "، والستوب مش مؤكد (جوه السحب)"
    swept = "سحب %s" % ("فوق" if high else "تحت")
    if extreme is not None:
        swept += " لـ %s" % p(extreme)
    head = " | ".join(x for x in ["CRT %s: %s" % (htf, side_word(direction)),
                                  ("المستوى %s (%s)" % (p(level), edge)) if level is not None else "",
                                  swept, "الجسم رجع جوه"] if x)
    numbers = "ستوب %s (%s)%s | هدف %s (الضفة التانية)" % (
        p(rung["stop"]), stop_edge, tail, p(rung["target"]))
    if reward is not None:
        numbers += " | مكافأة %s نقطة" % p(reward)
    return "\n".join([head, numbers])


def spent_line(rung, price_his=None):
    """One line for a rung whose target price has already passed: finished, not live."""
    direction = rung.get("direction")
    rows = ["منتهي: CRT %s %s | الهدف %s" % (rung.get("htf"), side_word(direction),
                                             p(rung.get("target")))]
    if price_his is not None:
        rows[0] += " عدّاه السعر (وصل %s)" % p(price_his)
    return rows[0]


def stopped_line(rung, price_his=None):
    """One line for a rung whose stop price has already been hit: dead, not live."""
    rows = ["منتهي: CRT %s %s | الستوب %s اتضرب" % (rung.get("htf"), side_word(rung.get("direction")),
                                                    p(rung.get("stop")))]
    if price_his is not None:
        rows[0] += " (وصل %s)" % p(price_his)
    return rows[0]


def crt_lines(crt_data, price_his=None):
    """Every rung of the ladder, one entry-free block each. A refused frame is silent."""
    rows = []
    for rung in crt_data.get("rungs", []):
        if rung.get("refused"):
            continue
        if rung.get("complete"):
            rows.append(rung_line(rung, price_his))
        elif rung.get("sweep_side"):
            rows.append("%s نازل %s: الكاندل التانية سحبت %s ولسه مفتوحة" % (
                rung["htf"], rung["ltf"], "فوق" if rung["sweep_side"] == "high" else "تحت"))
    return rows


# his letters for the frames, 11 Dec: M, W, 4H, 1H
FRAME_LABEL = {"1M": "M", "1w": "W", "4h": "4H", "1h": "1H", "1d": "D"}


def frame_label(htf):
    """The frame as he writes it: M, W, 4H, 1H."""
    return FRAME_LABEL.get(htf, (htf or "").upper())


def zone_side(zone_top, zone_bottom, price):
    """The side a zone carries, his rule 11 Dec 23:36.

    A zone above the price is a بيع zone, because a rejection there sells; a
    zone below the price is a شرا zone. The side follows the zone's position
    against the price, so it only changes when price trades through the zone.
    """
    if zone_bottom is not None and float(zone_bottom) > float(price):
        return "بيع"
    if zone_top is not None and float(zone_top) < float(price):
        return "شرا"
    return None


def zone_approach_line(kind_word, price, side=None):
    """His line, 11 Dec: the price is on its way to a zone, and the side it carries."""
    rows = ["السعر رايح لمنطقه %s عند %s" % (kind_word, p(price))]
    if side:
        rows.append("الاتجاه : %s" % side)
    return "\n".join(rows)


# his zone words, 11 Dec 21:10: FVG, OB, RB, and the Asia sweep on its own
ZONE_WORD = {"fvg": "FVG", "ob": "OB", "rb": "RB", "asia": "liquidity sweep (Asia)"}


def zone_rejection_text(kind_word, targets=None, side=None):
    """His rejection alert, corrected 11 Dec 21:13: the one zone that was rejected.

    حصل رفض من FVG
    اهدافك
    X
    Y
    Z

    Price is at one zone, not three, so the line names the single real type.
    """
    rows = ["حصل رفض من %s" % kind_word]
    if side:
        rows.append("الاتجاه : %s" % side)
    rows.append("اهدافك")
    for x in (targets or [])[:3]:
        rows.append(p(x))
    return "\n".join(rows)


def crt_template(rung):
    """His template, 11 Dec 21:03, character for character.

    Six lines, his spacing, the trailing spaces kept and no space after the last
    colon. Only the frame, the side and the two numbers are filled in: the stop
    is the number just beyond candle two's sweep wick, the target is the wick of
    candle one, the side the liquidity was not taken from.
    """
    direction = rung.get("direction")
    side = "بيع" if direction == "short" else ("شرا" if direction == "long" else "مش محدد")
    return "\n".join([
        "نموذج CRT اتحقق ",
        " TIME FRAME %s " % frame_label(rung.get("htf")),
        "الشمعه ٢ سحبت سيولة الشمعه ١ ",
        "الاتجاه : %s " % side,
        "الستوب : %s " % p(rung.get("stop")),
        "الهدف بالرقم :%s" % p(rung.get("target")),
    ])


def crt_alert(rung, levels=None, now_ts=None, price_his=None):
    """The alert for a rung that just closed: his own template, nothing added."""
    return crt_template(rung)


def crt_alert_full(rung, levels=None):
    """The explanation behind /why, entry-free like everything else."""
    from .crt import stop_beyond_sweep
    direction = rung.get("direction")
    high = rung.get("sweep_side") == "high"
    rows = [dir_line(direction, "CRT %s" % rung.get("htf")),
            "الكاندل التانية سحبت %s %s ورجعت جوه الرينج بجسمها كله." % (
                "فوق" if high else "تحت", p(rung.get("crh") if high else rung.get("crl"))),
            "الستوب %s (بعد %s السحب بنقطة) والهدف %s (الضفة التانية)." % (
                p(rung.get("stop")), "قاع" if direction == "long" else "قمة",
                p(rung.get("target")))]
    if not stop_beyond_sweep(rung):
        rows.append("الستوب لسه جوه السحب، فمش هعتبره ضرب ستوب غير لما السعر يعدي %s."
                    % p(rung.get("candle2_low") if high else rung.get("candle2_high")))
    rows.append("ده وصف للفريم وأرقامه بس.")
    return "\n".join(rows)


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


def level_line(ev, price_his):
    """One level and what happened at it: no side, no trade, just the fact."""
    lv = ev.get("level") or {}
    price = lv.get("price")
    label = lv.get("label") or ""
    kind = ev.get("type")
    if kind == "break":
        what = "كسره"
    elif kind == "sweep":
        what = "سحبه ورجع جوه"
    elif kind == "asia_touch":
        what = "اتلمس"
    elif price is not None and price_his is not None:
        what = "قرب منه، الفرق %s نقطة" % p(abs(float(price) - float(price_his)))
    else:
        what = "قرب منه"
    return "%s %s: %s" % (p(price), label, what)


def level_report(events, price_his):
    """Every level that moved in one cycle, in one message, with no direction.

    A side on a level report is a claim the level itself does not make: the same
    level read as a break one minute and a return the next handed him بيع then
    شرا on the same price inside twelve minutes (11 Dec). The side belongs to a
    completed CRT block, where it is the rung's own.
    """
    rows = ["مستويات اتحركت:"]
    for ev in events:
        rows.append("- " + level_line(ev, price_his))
    return "\n".join(rows)


def zone_alert(cluster, price_his, levels=None, now_ts=None, rung=None):
    """Kept for the older call sites: the same level report, no direction."""
    return level_report(cluster.get("events") or [], price_his)


def zone_alert_full(cluster, price_his, levels=None, rung=None):
    """The same report with the price under it."""
    return level_report(cluster.get("events") or [], price_his) + "\nالسعر دلوقتي %s." % p(price_his)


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
