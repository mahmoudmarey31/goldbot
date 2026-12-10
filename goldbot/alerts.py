"""Event detection: sweeps, breaks, and proximity to a registered trade."""
import time


def _key(kind, lv_key, tf, bar_ts):
    return "%s|%s|%s|%d" % (kind, lv_key, tf, int(bar_ts))


def detect(store, bundle, lvl_data, cfg, price_his, pos, cooldown_seconds=6 * 3600,
           offset=0.0):
    events = []
    sweep_min = float(cfg["sweep_min_points"])
    buf = float(cfg["break_buffer_points"])

    from .feed import closed_bars
    for lv in lvl_data["all"]:
        tf = lv["watch_tf"]
        series = closed_bars(bundle, tf)
        if len(series) < 2:
            continue
        # levels are on his chart scale, so the bars are moved onto it too:
        # a recalibration must never manufacture or hide a break
        last = (series[-1][0],) + tuple(float(x) + offset for x in series[-1][1:])
        prev = (series[-2][0],) + tuple(float(x) + offset for x in series[-2][1:])
        kind = lv["kind"]
        if kind == "high":
            if last[2] > lv["price"] + sweep_min and last[4] < lv["price"]:
                events.append({"type": "sweep", "level": lv, "tf": tf, "bar": last,
                               "key": _key("sweep", lv["key"], tf, last[0])})
            elif last[4] > lv["price"] + buf and prev[4] <= lv["price"]:
                events.append({"type": "break", "level": lv, "tf": tf, "bar": last,
                               "key": _key("break", lv["key"], tf, last[0])})
        elif kind == "low":
            if last[3] < lv["price"] - sweep_min and last[4] > lv["price"]:
                events.append({"type": "sweep", "level": lv, "tf": tf, "bar": last,
                               "key": _key("sweep", lv["key"], tf, last[0])})
            elif last[4] < lv["price"] - buf and prev[4] >= lv["price"]:
                events.append({"type": "break", "level": lv, "tf": tf, "bar": last,
                               "key": _key("break", lv["key"], tf, last[0])})
        else:
            if last[4] > lv["price"] and prev[4] <= lv["price"]:
                events.append({"type": "break", "level": lv, "tf": tf, "bar": last,
                               "key": _key("break_up", lv["key"], tf, last[0])})
            elif last[4] < lv["price"] and prev[4] >= lv["price"]:
                events.append({"type": "break", "level": lv, "tf": tf, "bar": last,
                               "key": _key("break_dn", lv["key"], tf, last[0])})

    band = float(cfg["approach_points"])
    for lv in lvl_data["levels"]:
        if lv["kind"] == "fvg":
            continue
        if abs(lv["price"] - price_his) <= band:
            bucket = int(time.time() // (4 * 3600))
            events.append({"type": "near_level", "level": lv,
                           "key": "near|%s|%d" % (lv["key"], bucket)})

    if pos:
        hour_bucket = int(time.time() // 3600)
        if abs(price_his - pos["stop"]) <= band:
            events.append({"type": "near_stop", "price": pos["stop"],
                           "key": "near_stop|%d" % hour_bucket})
        # the trailed level is a separate number from the stop he typed, so it
        # gets its own event and its own words
        if pos.get("trail") is not None and abs(price_his - float(pos["trail"])) <= band:
            events.append({"type": "near_trail", "price": float(pos["trail"]),
                           "key": "near_trail|%d" % hour_bucket})
        if pos.get("target") and abs(price_his - pos["target"]) <= band:
            events.append({"type": "near_target", "price": pos["target"],
                           "key": "near_target|%d" % hour_bucket})

    fresh = []
    for ev in events:
        if store.alert_seen(ev["key"], cooldown_seconds):
            continue
        fresh.append(ev)
    return fresh
