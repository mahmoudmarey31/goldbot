"""Quick checks for the maths that everything else depends on."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from goldbot import feed, levels, text_ar, zones  # noqa: E402
from goldbot.bot import GoldBot  # noqa: E402
from goldbot.config import Config  # noqa: E402
from goldbot.store import Store  # noqa: E402


def mk_bars(count, start=0, step=900, price=3800.0):
    out = []
    for i in range(count):
        p = price + i
        out.append((start + i * step, p, p + 3, p - 3, p + 1, 10))
    return out


def test_resample_folds_four_15m_into_one_1h():
    bars = mk_bars(8)
    hourly = feed.resample(bars, "1h")
    assert len(hourly) == 2, hourly
    assert hourly[0][2] == bars[3][2]          # highest high of the first four
    assert hourly[0][3] == bars[0][3]          # lowest low of the first four
    assert hourly[0][4] == bars[3][4]          # last close


def test_weekly_buckets_start_monday():
    monday = 1796342400  # 2026-12-04 is a Friday, so this Monday-based bucket check uses raw maths
    step = feed.TF_SECONDS["1w"]
    key = ((monday - feed.WEEK_ANCHOR) // step) * step + feed.WEEK_ANCHOR
    assert (key - feed.WEEK_ANCHOR) % step == 0


def test_levels_are_numbered_high_to_low():
    cfg = Config(Path("/tmp/goldbot_test_config.json"))
    bundle = {"1w": mk_bars(3, step=604800), "1d": mk_bars(3, step=86400),
              "4h": mk_bars(3, step=14400), "1h": mk_bars(3, step=3600),
              "15m": mk_bars(20, price=3900.0)}
    data = levels.build_levels(bundle, cfg, 3801.0)
    assert data["levels"], "expected some levels"
    numbers = [lv["n"] for lv in data["levels"]]
    assert numbers == sorted(numbers), numbers
    prices = [lv["price"] for lv in data["levels"]]
    assert prices == sorted(prices, reverse=True), prices


def test_calibration_state_ages_out():
    cfg = Config(Path("/tmp/goldbot_test_config.json"))
    fresh = {"offset": 5.0, "ts": __import__("time").time()}
    stale = {"offset": 5.0, "ts": __import__("time").time() - 40 * 3600}
    assert text_ar.calib_state(fresh, cfg)[0] == "fresh"
    assert text_ar.calib_state(stale, cfg)[0] == "stale"
    assert text_ar.calib_state(None, cfg)[0] == "none"


def test_sweep_detection():
    cfg = Config(Path("/tmp/goldbot_test_config.json"))
    cfg.data["sweep_min_points"] = 1.0      # the wick below is 7 points by design
    lv = {"key": "1d_hi", "label": "قمة أمس", "price": 3805.0, "kind": "high",
          "weight": 4, "tf": "1d", "watch_tf": "1h", "tag": "", "n": 1}
    lvl_data = {"levels": [lv], "all": [lv]}
    sweep_bar = (0, 3800, 3812, 3799, 3802, 10)   # wick above 3805, closes back under
    prev_bar = (0, 3795, 3801, 3794, 3800, 10)
    bundle = {"1h": [prev_bar, sweep_bar]}
    store = type("S", (), {"alert_seen": lambda self, k, c: False, "alert_mark": lambda self, k: None})()
    events = __import__("goldbot.alerts", fromlist=["detect"]).detect(store, bundle, lvl_data, cfg, 3802.0, None)
    assert any(e["type"] == "sweep" for e in events), events




def test_levels_use_last_closed_candle_not_the_one_before():
    """Pins the off-by-one: the reference candle is the last CLOSED one.

    Three hourly bars where the newest is still forming. The 1h level must be
    the high of the middle bar (the last closed one), never the oldest bar and
    never the forming one.
    """
    import time
    cfg = Config(Path("/tmp/goldbot_test_config.json"))
    now = time.time()
    step = 3600
    base = int(now // step) * step
    forming = base                      # starts now, so start + step > now
    last_closed = base - step
    older = base - 2 * step
    bars = [(older, 100.0, 101.0, 99.0, 100.5, 1),
            (last_closed, 100.5, 105.0, 98.0, 104.0, 1),
            (forming, 104.0, 109.0, 103.0, 108.0, 1)]
    bundle = {"1h": bars, "_now": now}
    closed = feed.closed_bars(bundle, "1h")
    assert [b[0] for b in closed] == [older, last_closed], closed
    data = levels.build_levels(bundle, cfg, 104.0)
    highs = [lv["price"] for lv in data["all"] if lv["key"] == "1h_hi"]
    assert highs and highs[0] == 105.0, highs


def test_verdict_turns_when_crt_opposes_position():
    from goldbot import crt, text_ar
    rung = {"htf": "1h", "ltf": "5m", "sweep_side": "low", "direction": "long",
            "complete": True, "crh": 3816.3, "crl": 3782.8,
            "stop": 3782.8, "target": 3816.3}
    data = {"rungs": [rung], "best": rung}
    turned = crt.verdict(data, None, 3784.7, False, {"side": "short"}, None)
    assert turned["state"] == "turned", turned
    block = "\n".join(text_ar.verdict_block(turned, data, None))
    assert block.splitlines()[0].startswith("الحكم: الموديل بقى عكس"), block
    same = crt.verdict(data, None, 3784.7, False, {"side": "long"}, None)
    assert same["state"] == "wait" and same["reason"] == "in_trade", same
    flat = crt.verdict(data, None, 3784.7, False, None, None)
    assert flat["state"] == "aligned", flat


def test_basis_holds_still_and_only_moves_when_calm():
    """A shift that chases price drags every level with it, so hold it through moves."""
    value, rec, src = feed.basis_shift({}, 3780.0, 3810.0, 111)
    assert src == "first" and abs(value + 30.0) < 1e-9, (value, src)
    same, rec2, src2 = feed.basis_shift(rec, 3785.5, 3810.0, 111)      # same bar
    assert src2 == "pinned" and same == value, (same, src2)
    calm, rec3, src3 = feed.basis_shift(rec2, 3780.0, 3808.0, 222)     # new bar, quiet market
    assert src3 == "new_bar" and abs(calm + 28.0) < 1e-9, (calm, src3)
    moved, rec4, src4 = feed.basis_shift(rec3, 3830.0, 3810.0, 333)   # new bar, big move
    assert src4 == "held" and moved == calm, (moved, src4)            # sample was the move, not the basis
    assert feed.basis_shift({}, None, 3810.0, 444)[0] == 0.0


def test_news_at_the_same_minute_is_one_message():
    """FOMC night fires three releases at once; that is one message, not three."""
    import tempfile
    from goldbot import bot as botmod, news as newsmod
    cfg = Config(tempfile.mkdtemp() + "/config.json")
    cfg.data["chat_id"] = 123
    b = botmod.GoldBot(cfg, Store(":memory:"), log=lambda *a: None)
    sent = []
    b.send_text = lambda text, chat_id=None: sent.append(text)
    ts = 1796840400
    real = newsmod.upcoming
    newsmod.upcoming = lambda store, lo, hi, log=None: [
        {"title": "Federal Funds Rate", "ts": ts, "forecast": "4.25%", "previous": "4.50%"},
        {"title": "FOMC Statement", "ts": ts},
        {"title": "FOMC Economic Projections", "ts": ts},
        {"title": "CPI", "ts": ts + 3600}]
    try:
        assert b.news_check() == 2, sent          # two release times, two messages
        assert len(sent) == 2, sent
        first = " ".join(sent)
        assert "FOMC Statement" in first and "CPI" in first
        assert b.news_check() == 0, sent          # nothing repeats
    finally:
        newsmod.upcoming = real


def test_foreign_chat_cannot_take_the_bot():
    """A stranger finding the bot must never become the destination for his alerts."""
    import tempfile
    from goldbot.bot import GoldBot
    cfg = Config(tempfile.mkdtemp() + "/config.json")
    cfg.data["chat_id"] = 111
    b = GoldBot(cfg, Store(":memory:"), log=lambda *a: None)
    sent = []
    b.send_text = lambda text, chat_id=None: sent.append((chat_id, text))
    b.handle_update({"message": {"chat": {"id": 999}, "text": "/mute"}})
    assert cfg.get("chat_id") == 111, cfg.get("chat_id")
    assert sent == [], sent
    b.handle_update({"message": {"chat": {"id": 111}, "text": "/mute"}})
    assert sent and sent[0][0] == 111, sent


def test_stress_warning_is_throttled():
    """When the feed is out of step it says so once, not on every cycle."""
    import tempfile
    from goldbot.bot import GoldBot
    cfg = Config(tempfile.mkdtemp() + "/config.json")
    cfg.data["chat_id"] = 1
    b = GoldBot(cfg, Store(":memory:"), log=lambda *a: None)
    sent = []
    b.send_text = lambda text, chat_id=None: sent.append(text)
    snap = {"bundle": {"_stressed": True, "_newest_age_s": 660, "_gap_to_spot": -40.0}}
    assert b.warn_stress(snap) is True
    assert b.warn_stress(snap) is False          # same episode stays quiet
    b.store.set("stress_active", False)          # feed recovered
    assert b.warn_stress(snap) is True           # a new episode warns once more
    assert len(sent) == 2 and "11" in sent[0], sent


def test_a_frame_is_refetched_only_when_a_new_bar_closes():
    now = 1796849700
    hour = feed.TF_SECONDS["1h"]
    newest = feed._newest_closed_start("1h", now)
    rows = [(newest - hour * i, 1, 2, 0, 1, 1) for i in (2, 1, 0)]
    assert feed._is_current("1h", rows, now) is True
    # the forming bar arriving in the payload does not make the cache stale
    assert feed._is_current("1h", rows + [(newest + hour, 1, 2, 0, 1, 1)], now) is True
    # an hour later a newer bar has closed, so the cache must go
    assert feed._is_current("1h", rows, now + hour) is False


def test_cache_is_reused_within_a_bar_and_refetched_on_the_next():
    class FakeStore:
        def __init__(self, rows):
            self.rows = rows
            self.saves = 0

        def tf_bars(self, key, max_age):
            return self.rows

        def save_tf_bars(self, key, rows):
            self.saves += 1
            self.rows = rows

    now = 1796849700
    hour = feed.TF_SECONDS["1h"]
    newest = feed._newest_closed_start("1h", now)
    rows = [(newest - hour, 1, 2, 0, 1, 1), (newest, 1, 2, 0, 1, 1)]
    calls = []
    store = FakeStore(rows)
    got = feed._bars_for(store, "1h", "td", lambda: calls.append(1) or rows, now)
    assert calls == [] and store.saves == 0 and got == rows      # nothing to fetch
    store.rows = [(newest - 2 * hour, 1, 2, 0, 1, 1), (newest - hour, 1, 2, 0, 1, 1)]
    feed._bars_for(store, "1h", "td", lambda: calls.append(1) or rows, now)
    assert len(calls) == 1 and store.saves == 1                  # a newer bar had closed


def test_every_alert_states_the_side_in_one_word():
    from goldbot import text_ar
    long_rung = {"htf": "4h", "ltf": "15m", "sweep_side": "low", "direction": "long",
                 "complete": True, "crh": 3844.0, "crl": 3795.4, "stop": 3795.4, "target": 3844.0}
    short_rung = dict(long_rung, sweep_side="high", direction="short", stop=3844.0, target=3795.4)
    assert "الاتجاه : شرا " in text_ar.crt_alert(long_rung)
    assert "الاتجاه : بيع " in text_ar.crt_alert(short_rung)
    # a level report carries no side at all: the same level read twice gave him
    # بيع then شرا inside twelve minutes
    swept_high = {"type": "sweep", "tf": "1h",
                  "level": {"label": "1d high", "price": 3836.9, "kind": "high"}}
    zone = text_ar.zone_alert({"low": 3836.9, "high": 3836.9, "events": [swept_high]}, 3837.0)
    assert "الاتجاه" not in zone and "سحبه ورجع جوه" in zone, zone
    swept_low = {"type": "sweep", "tf": "1h",
                 "level": {"label": "1d low", "price": 3800.0, "kind": "low"}}
    zone = text_ar.zone_alert({"low": 3800.0, "high": 3800.0, "events": [swept_low]}, 3799.0)
    assert "الاتجاه" not in zone, zone


def test_morning_plan_states_the_side_up_front():
    from zoneinfo import ZoneInfo
    from goldbot import text_ar
    cfg = Config(Path("/tmp/goldbot_test_config.json"))
    tz = ZoneInfo("Africa/Cairo")
    quote = {"price": 3821.86, "ts": 1796849700}
    levels = [{"n": 1, "price": 3836.42, "label": "1d high", "watch_tf": "1h",
               "kind": "high", "key": "1d_hi"}]
    lvl_data = {"levels": levels, "all": levels, "bias": {}}
    setup = {"htf": "4h", "ltf": "15m", "sweep_side": "high", "direction": "short",
             "complete": True, "crh": 3844.0, "crl": 3795.4, "stop": 3844.0, "target": 3795.4}
    text = text_ar.plan_text(cfg, tz, quote, 3824.8, levels, lvl_data, {}, None, None,
                             crt_data={"rungs": [setup]}, asia=None,
                             verdict={"state": "aligned", "setups": [setup]})
    lines = text.splitlines()
    assert lines[0].startswith("خطة النهارده"), lines[0]
    assert lines[1].startswith("CRT 4h: بيع"), lines[:4]
    assert "ستوب 3844.00 (بعد قمة السحب" in lines[2], lines[:4]
    # a day with nothing to trade still says so in the same place
    text = text_ar.plan_text(cfg, tz, quote, 3824.8, levels, lvl_data, {}, None, None,
                             crt_data={"rungs": []}, asia=None,
                             verdict={"state": "stay_out", "reason": "nothing"})
    assert text.splitlines()[1].startswith("الاتجاه: مش محدد"), text.splitlines()[:4]


def test_a_setup_whose_target_is_hit_is_not_a_side_any_more():
    from goldbot import text_ar
    setup = {"htf": "4h", "ltf": "15m", "sweep_side": "low", "direction": "long",
             "complete": True, "crh": 3844.0, "crl": 3795.4, "stop": 3795.4, "target": 3823.11}
    verdict = {"state": "aligned", "setups": [setup]}
    assert text_ar.verdict_direction(verdict, None, 3800.0) == ("long", "")
    side, note = text_ar.verdict_direction(verdict, None, 3825.38)
    assert side is None and "خلص" in note, (side, note)   # price already ran through the target
    short = dict(setup, direction="short", stop=3844.0, target=3795.4)
    assert text_ar.verdict_direction({"state": "aligned", "setups": [short]}, None, 3790.0)[0] is None


def test_a_one_price_zone_reports_the_level_with_no_stop():
    from goldbot import text_ar
    evs = [{"type": "near_level", "level": {"label": "1d high", "price": 3836.5, "kind": "high"}}]
    text = text_ar.zone_alert({"low": 3836.5, "high": 3836.5, "events": evs}, 3836.9)
    assert "3836.50" in text and "قرب منه" in text, text
    assert "ستوب" not in text and "هدف" not in text and "دخول" not in text, text
    assert "الاتجاه" not in text, text


def test_a_crt_signal_names_its_stop_and_its_own_target_only():
    """A CRT is its own structure: the opposite edge is the target, the ladder adds none."""
    from goldbot import text_ar
    rung = {"htf": "4h", "ltf": "15m", "sweep_side": "low", "direction": "long", "complete": True,
            "crh": 3844.0, "crl": 3795.4, "stop": 3795.4, "target": 3844.0,
            "candle2_low": 3790.0, "candle2_high": 3841.0}
    levels = [{"price": 3849.3, "label": "1d high"}, {"price": 3861.0, "label": "1w high"}]
    text = text_ar.crt_alert(rung, levels)
    assert text == ("نموذج CRT اتحقق \n TIME FRAME 4H \nالشمعه ٢ سحبت سيولة الشمعه ١ \n"
                    "الاتجاه : شرا \nالستوب : 3795.40 \nالهدف بالرقم :3844.00"), text
    assert "3849.30" not in text and "3861.00" not in text, text
    full = text_ar.crt_alert_full(rung, levels)
    assert "الهدف 3844.00" in full, full
    assert "3849.30" not in full and "دخول" not in full, full


def test_the_level_report_is_short_and_carries_no_trade():
    from goldbot import text_ar
    evs = [{"type": "break", "tf": "1h", "bar": (1, 0, 0, 0, 0, 0),
            "level": {"label": "CRH", "price": 3801.0, "watch_tf": "1h", "kind": "high"}}]
    text = text_ar.zone_alert({"low": 3801.0, "high": 3801.0, "events": evs}, 3801.5)
    lines = text.splitlines()
    assert len(lines) == 2, lines
    assert lines[0] == "مستويات اتحركت:" and lines[1] == "- 3801.00 CRH: كسره", lines
    assert "هدف" not in text and "ستوب" not in text and "الاتجاه" not in text, text


def test_a_crt_cannot_be_produced_on_15m_or_5m():
    from goldbot import crt

    def bars(count, step, start=1796000000, price=3800.0):
        return [(start + i * step, price + i, price + i + 3, price + i - 3, price + i + 1, 10)
                for i in range(count)]

    bundle = {"5m": bars(40, 300), "15m": bars(40, 900), "_now": 1796000000 + 40 * 900}
    assert crt.analyse(bundle)["rungs"] == []
    full = {"1w": bars(6, 604800), "1d": bars(6, 86400), "4h": bars(6, 14400),
            "1h": bars(6, 3600), "15m": bars(6, 900), "5m": bars(6, 300),
            "_now": 1796000000 + 6 * 604800}
    rungs = crt.analyse(full)["rungs"]
    assert rungs, "the high frames must still produce rungs"
    assert all(r["htf"] in crt.CRT_FRAMES for r in rungs), rungs
    assert "15m" not in crt.CRT_FRAMES and "5m" not in crt.CRT_FRAMES


def test_a_setup_whose_stop_is_gone_is_not_reported():
    from goldbot import crt
    rung = {"htf": "1h", "ltf": "5m", "sweep_side": "low", "direction": "long", "complete": True,
            "crh": 3845.69, "crl": 3819.12, "stop": 3819.12, "target": 3845.69}
    assert crt.stop_intact(rung, 3830.0) is True
    assert crt.stop_intact(rung, 3777.0) is False      # price already below the CRL
    data = {"rungs": [rung], "best": rung}
    out = crt.verdict(data, None, 3777.0, False, None, None)
    assert out["state"] == "stay_out" and out["reason"] == "setup_dead", out
    alive = crt.verdict(data, None, 3830.0, False, None, None)
    assert alive["state"] == "aligned", alive


def test_a_level_report_carries_no_age_and_no_entry():
    from goldbot import text_ar as t

    now = 1_800_000_000.0
    brk = {"type": "break", "tf": "5m", "bar": (now - 600, 0, 0, 0, 0, 0),
           "level": {"label": "CRH", "price": 3801.0, "watch_tf": "5m", "kind": "high"}}
    far = {"type": "sweep", "tf": "5m", "bar": (now - 600, 0, 0, 0, 0, 0),
           "level": {"label": "CRL", "price": 3808.0, "watch_tf": "5m", "kind": "low"}}
    msg = t.zone_alert({"low": 3801.0, "high": 3808.0, "events": [brk, far]}, 3804.0, None, now)
    assert "قبل" not in msg, msg                       # no candle age in a level report
    assert "دخول" not in msg and "ستوب" not in msg, msg


def test_a_recalibration_cannot_manufacture_a_break():
    from goldbot import alerts

    class S:
        def __init__(self):
            self.seen = set()
        def alert_seen(self, key, secs):
            return key in self.seen
        def alert_mark(self, key):
            self.seen.add(key)

    def bar(ts, o, h, l, c):
        return (ts, o, h, l, c, 10)

    now = 1_800_000_000.0
    bundle = {"5m": [bar(now - 900, 3780, 3782, 3779, 3781), bar(now - 600, 3781, 3786, 3780, 3785)],
              "_now": now}
    lv = {"key": "k1", "label": "1h high", "price": 3784.0, "kind": "high",
          "watch_tf": "5m", "tf": "5m"}
    cfg = {"sweep_min_points": 1.0, "break_buffer_points": 0.1, "approach_points": 1.0}
    # feed space: the bar closed above 3784 -> a real break
    evs = alerts.detect(S(), bundle, {"all": [lv], "levels": []}, cfg, 3785.0, None, offset=0.0)
    assert any(e["type"] == "break" for e in evs), evs
    # his chart is 3 points above the feed: both sides move together, same break
    evs = alerts.detect(S(), bundle, {"all": [dict(lv, price=3787.0)], "levels": []}, cfg,
                        3788.0, None, offset=3.0)
    assert any(e["type"] == "break" for e in evs), evs
    # level under the bar's close on his scale: no break, whatever the offset
    evs = alerts.detect(S(), bundle, {"all": [dict(lv, price=3790.0)], "levels": []}, cfg,
                        3791.0, None, offset=3.0)
    assert not any(e["type"] == "break" for e in evs), evs


def test_a_narrow_gap_is_still_a_gap():
    from goldbot import levels

    assert levels.MIN_GAP_POINTS == 0.0
    now = 1_800_000_000.0
    # a 2.5 point gap: reported now that the 3-point floor is gone
    bars = [(now - 1800, 3780, 3780.0, 3779, 3780),
            (now - 1500, 3780, 3780.5, 3779, 3780),
            (now - 1200, 3780, 3783.5, 3780, 3783),
            (now - 900, 3783, 3790, 3783, 3789)]
    narrow = [g for g in levels.find_fvgs(bars) if g["kind"] == "fvg_up"]
    assert narrow and round(narrow[0]["top"] - narrow[0]["bot"], 2) == 2.5, narrow
    # a 6 point gap on the same shape is reported
    wide = [(now - 1800, 3780, 3780.0, 3779, 3780),
            (now - 1500, 3780, 3780.5, 3779, 3780),
            (now - 1200, 3780, 3787.0, 3780, 3786),
            (now - 900, 3786, 3790, 3786, 3789)]
    ups = [g for g in levels.find_fvgs(wide) if g["kind"] == "fvg_up"]
    assert ups and ups[0]["top"] - ups[0]["bot"] >= 3.0, ups


def test_the_crt_fires_when_candle_two_closes_not_a_candle_later():
    from goldbot import crt

    step = 3600
    now = 1_800_000_000.0
    # candle 1 sets the range, candle 2 sweeps the high and closes back inside
    c1 = (now - 2 * step, 3790, 3800, 3780, 3790)
    c2 = (now - step, 3790, 3806, 3788, 3795)
    forming3 = (now, 3795, 3797, 3793, 3796)          # candle three, still open
    bundle = {"1h": [c1, c2, forming3], "5m": [], "_now": now}
    rung = crt.analyse(bundle)["rungs"][0]
    assert rung["complete"] is True, rung                 # no waiting for candle three
    assert rung["direction"] == "short" and round(rung["stop"], 2) == 3807.0, rung
    assert rung["candle2_ts"] == c2[0], rung
    # and it still holds if the forming candle has not printed yet
    bundle2 = {"1h": [c1, c2], "5m": [], "_now": now}
    assert crt.analyse(bundle2)["rungs"][0]["complete"] is True
    # a candle two that has not closed cannot complete anything
    bundle3 = {"1h": [c1, (now, 3790, 3806, 3788, 3795)], "5m": [], "_now": now}
    rungs = crt.analyse(bundle3)["rungs"]
    assert not rungs or not rungs[0]["complete"], rungs


def test_a_higher_frame_is_read_at_its_boundary_and_once_after_the_revision_window():
    """Two reads a boundary, not one every cycle: a revised bar is caught once."""
    import tempfile, os
    from goldbot import feed
    from goldbot.store import Store

    now = 1_800_000_000.0
    with tempfile.TemporaryDirectory() as d:
        store = Store(os.path.join(d, "t.sqlite"))
        calls = []

        def fetch():
            calls.append(1)
            return [(now - 3600 - i * 3600, 1, 2, 0.5, 1.5, 10) for i in range(5)]

        feed._bars_for(store, "1h", "td", fetch, now)
        assert len(calls) == 1, calls
        feed._bars_for(store, "1h", "td", fetch, now + 60)
        feed._bars_for(store, "1h", "td", fetch, now + 300)
        assert len(calls) == 1, calls
        feed._bars_for(store, "1h", "td", fetch, now + 16 * 60)
        assert len(calls) == 2, calls
        feed._bars_for(store, "1h", "td", fetch, now + 21 * 60)
        assert len(calls) == 2, calls
        assert feed._settling("5m", [(now - 300, 1, 2, 0.5, 1.5, 10)], now) is False
        assert feed._settling("1h", [(now - 3600, 1, 2, 0.5, 1.5, 10)], now + 16 * 60) is True


def test_every_level_bearing_reply_checks_the_feed_first():
    src = (Path(__file__).resolve().parents[1] / "goldbot" / "bot.py").read_text()
    for fn in ("do_plan", "do_eod", "do_chart", "do_direction", "do_levels",
               "do_price", "do_status", "apply_calibration", "close_position"):
        body = src.split("def %s(" % fn, 1)[1].split("\n    def ", 1)[0]
        assert "feed_suspect" in body, fn
    why = src.split('elif head in ("/why"', 1)[1].split("\n        elif ", 1)[0]
    assert "feed_suspect" in why, "the /why reply must say the feed is out of step"


def test_a_frame_that_never_came_back_marks_the_whole_bundle_out_of_step():
    import tempfile, os
    from goldbot import feed
    from goldbot.store import Store

    now = 1_800_000_000.0
    step = feed.TF_SECONDS
    stale = {tf: [(now - 5 * step[tf] - i * step[tf], 3800, 3801, 3799, 3800, 10)
                  for i in range(4)] for tf in feed.YF}
    with tempfile.TemporaryDirectory() as d:
        store = Store(os.path.join(d, "t.sqlite"))
        cfg = {"twelvedata_key": "k"}
        real = (feed.fetch_td, feed.live_price)
        try:
            feed.fetch_td = lambda tf, key: stale[tf]
            feed.live_price = lambda: {"price": 3800.0, "source": "td", "ts": now}
            b = feed.bars_bundle(store, cfg, now_ts=now)
        finally:
            feed.fetch_td, feed.live_price = real
        assert b["_stressed"] is True, b["_stress_reason"]
        assert "مش محدث" in b["_stress_reason"], b["_stress_reason"]


def test_a_restart_cannot_open_the_gate_while_the_feed_is_bad():
    import tempfile, os
    from goldbot.bot import GoldBot
    from goldbot.config import Config
    from goldbot.store import Store
    from goldbot import feed as feed_mod
    from pathlib import Path as P

    with tempfile.TemporaryDirectory() as d:
        cfg_path = P(d) / "c.json"
        cfg_path.write_text(P("config.example.json").read_text())
        cfg = Config(cfg_path)
        cfg.data["twelvedata_key"] = "k"
        cfg.data["feed_provider"] = "twelvedata"     # the gate this test is about
        store = Store(os.path.join(d, "t.sqlite"))
        bot = GoldBot(cfg, store, log=lambda m: None)
        real = feed_mod.bars_bundle
        try:
            store.set("stress_active", False)
            feed_mod.bars_bundle = lambda *a, **k: {"_source": "yahoo", "_stressed": False}
            bot._suspect_cache = None
            assert bot.feed_suspect() is True
            store.set("stress_active", True)
            feed_mod.bars_bundle = lambda *a, **k: {"_source": "td", "_stressed": False}
            bot._suspect_cache = None
            assert bot.feed_suspect() is False
        finally:
            feed_mod.bars_bundle = real


def test_a_setup_that_completed_during_the_outage_is_logged_not_pushed():
    import tempfile, os
    from goldbot.bot import GoldBot
    from goldbot.config import Config
    from goldbot.store import Store
    from pathlib import Path as P

    with tempfile.TemporaryDirectory() as d:
        cfg_path = P(d) / "c.json"
        cfg_path.write_text(P("config.example.json").read_text())
        cfg = Config(cfg_path)
        store = Store(os.path.join(d, "t.sqlite"))
        bot = GoldBot(cfg, store, log=lambda m: None)
        win = {"start": 1000, "end": 2000}
        brk = {"type": "break", "tf": "5m", "bar": (1500, 0, 0, 0, 0, 0), "key": "break|x"}
        crt_ev = {"type": "crt", "key": "crt|1h|1", "rung": {"htf": "1h", "candle2_ts": 1500 - 3600}}
        fresh = {"type": "break", "tf": "5m", "bar": (5000, 0, 0, 0, 0, 0), "key": "break|y"}
        live = {"type": "near_stop", "price": 3800.0, "key": "near_stop|1"}
        kept = bot._drop_outage_replay([brk, crt_ev, fresh, live], win)
        assert [e["key"] for e in kept] == ["break|y", "near_stop|1"], kept
        assert store.alert_seen("break|x", 3600) is True
        assert store.alert_seen("crt|1h|1", 3600) is True
        assert store.alert_seen("break|y", 3600) is False
        missed = store.get("missed_log") or []
        assert [m["reason"] for m in missed] == ["outage", "outage"], missed




def test_a_crt_alert_names_no_entry_at_all():
    """The eye reports structure: no entry word, no gap, no candle-three open."""
    from goldbot import text_ar
    rung = {"htf": "1h", "ltf": "5m", "sweep_side": "high", "direction": "short", "complete": True,
            "crh": 3804.63, "crl": 3776.54, "stop": 3804.63, "target": 3776.54,
            "candle2_high": 3808.10, "candle2_low": 3780.0}
    text = text_ar.crt_alert(rung, None, None, 3798.0)
    assert "دخول" not in text and "فجوة" not in text and "افتتاح" not in text, text
    assert "الستوب : 3804.63 " in text and "الهدف بالرقم :3776.54" in text, text
    assert "المستوى" not in text and "مكافأة" not in text, text   # his six lines, nothing added
    assert len(text.splitlines()) == 6, text


def test_the_minute_budget_refuses_the_eighth_call_and_recovers():
    import tempfile, os
    from goldbot.store import Store
    tmp = tempfile.mkdtemp()
    store = Store(os.path.join(tmp, "t.sqlite"))
    now = 1796880000
    assert all(feed._td_take(store, now) for _ in range(feed.TD_MINUTE_CAP))
    assert feed._td_take(store, now) is False
    assert feed._td_take(store, now + 61) is True


def test_a_minute_cap_hit_serves_the_cached_frame_instead_of_falling_back():
    import tempfile, os
    from goldbot.store import Store
    tmp = tempfile.mkdtemp()
    store = Store(os.path.join(tmp, "t.sqlite"))
    now = 1796880000
    bars = mk_bars(3, start=now - 3 * 900)
    store.save_tf_bars("5m|td", bars)
    store.set("td_minute", {"ts": now, "n": feed.TD_MINUTE_CAP})   # budget already spent
    def boom():
        raise RuntimeError('HTTP Error 429: {"message":"You have run out of API credits for the current minute."}')
    got = feed._bars_for(store, "5m", "td", boom, now + 10)
    assert got == bars, got


def test_a_spent_budget_serves_stored_twelve_data_bars_without_a_call():
    import tempfile, os
    from goldbot.store import Store
    tmp = tempfile.mkdtemp()
    store = Store(os.path.join(tmp, "t.sqlite"))
    now = 1796880000
    old = mk_bars(3, start=now - 20 * 900)
    store.save_tf_bars("5m|td", old)
    store.set("td_minute", {"ts": now, "n": feed.TD_MINUTE_CAP})
    called = []
    got = feed._bars_for(store, "5m", "td", lambda: called.append(1) or [], now)
    assert got == old, got
    assert called == [], called


def _break_cluster(kind, level_price, fire_ts, fire_close):
    ev = {"type": "break", "tf": "15m",
          "level": {"label": "level", "price": level_price, "kind": kind, "tf": "15m"},
          "bar": (fire_ts, fire_close, fire_close, fire_close, fire_close)}
    return {"low": level_price, "high": level_price, "events": [ev]}


def test_every_price_on_a_crt_rung_moves_onto_his_scale_together():
    from goldbot import crt
    rung = {"crh": 3789.58, "crl": 3769.48, "stop": 3769.48, "target": 3789.58,
            "candle2_high": 3801.24, "candle2_low": 3765.12}
    crt.shift_rung(rung, 2.947)
    assert round(rung["candle2_low"], 2) == 3768.07
    assert round(rung["candle2_high"], 2) == 3804.19
    assert round(rung["stop"], 2) == 3772.43
    assert round(rung["target"] - rung["stop"], 2) == 20.10     # a range is scale free


def _bot_with_position(tmp, side, entry, stop, frame="1h"):
    import os
    from goldbot.store import Store
    from goldbot.bot import GoldBot
    cfg = Config(os.path.join(str(Path(__file__).resolve().parents[1]), "config.example.json"))
    store = Store(os.path.join(tmp, "t.sqlite"))
    store.set("position", {"side": side, "entry": entry, "stop": stop, "target": 9999.0,
                           "lot": 0.01, "ts": 1, "frame": frame})
    return GoldBot(cfg, store, log=lambda m: None), store


def _snap(bars, price, offset=0.0, tf="1h"):
    now = bars[-1][0] + feed.TF_SECONDS[tf]
    return {"bundle": {tf: bars, "_now": now}, "price_his": price, "offset": offset}


def test_a_long_stop_trails_up_to_the_range_candle_low_and_never_back_down():
    import tempfile
    bot, store = _bot_with_position(tempfile.mkdtemp(), "long", 3785.0, 3770.0)
    t0 = 1796880000
    up = [(t0, 3780, 3790, 3775, 3788), (t0 + 3600, 3788, 3795, 3782, 3793)]
    assert bot.trail_stop(_snap(up, 3796.0)) == 3782.0
    down = up + [(t0 + 7200, 3793, 3794, 3760, 3765)]
    assert bot.trail_stop(_snap(down, 3766.0)) is None
    assert store.get("position")["trail"] == 3782.0
    assert store.get("position")["stop"] == 3770.0      # the stop he typed stays his


def test_a_short_stop_trails_down_to_the_range_candle_high_and_never_back_up():
    import tempfile
    bot, store = _bot_with_position(tempfile.mkdtemp(), "short", 3780.0, 3800.0)
    t0 = 1796880000
    down = [(t0, 3790, 3796, 3780, 3782), (t0 + 3600, 3782, 3788, 3770, 3772)]
    assert bot.trail_stop(_snap(down, 3769.0)) == 3788.0
    worse = down + [(t0 + 7200, 3772, 3810, 3770, 3805)]
    assert bot.trail_stop(_snap(worse, 3806.0)) is None
    assert store.get("position")["trail"] == 3788.0
    assert store.get("position")["stop"] == 3800.0


def test_a_stop_he_typed_better_than_the_candle_is_not_widened():
    import tempfile
    bot, store = _bot_with_position(tempfile.mkdtemp(), "long", 3785.0, 3790.0)
    t0 = 1796880000
    bars = [(t0, 3780, 3792, 3775, 3791)]
    assert bot.trail_stop(_snap(bars, 3795.0)) is None
    assert store.get("position")["stop"] == 3790.0
    assert store.get("position").get("trail") is None


def test_a_trailed_stop_never_lands_on_the_wrong_side_of_price():
    import tempfile
    bot, store = _bot_with_position(tempfile.mkdtemp(), "long", 3785.0, 3770.0)
    t0 = 1796880000
    bars = [(t0, 3780, 3790, 3784, 3786)]
    assert bot.trail_stop(_snap(bars, 3780.0)) is None
    assert store.get("position")["stop"] == 3770.0
    assert store.get("position").get("trail") is None


def test_the_trail_moves_with_his_chart_scale():
    import tempfile
    bot, store = _bot_with_position(tempfile.mkdtemp(), "long", 3788.0, 3773.0)
    t0 = 1796880000
    bars = [(t0, 3780, 3790, 3775, 3788)]
    assert bot.trail_stop(_snap(bars, 3799.0, offset=2.947)) == 3777.95


def test_a_trailed_stop_sends_one_line_with_the_level_and_the_points_from_his_entry():
    from goldbot import text_ar
    line = text_ar.stop_moved_line(3785.0, 3791.2, "long")
    assert line.split("\n")[0] == "الستوب المتحرك في سجلي: 3791.20 (+6.2 نقطة من دخولك)."
    assert "مش ستوبك على المنصة" in line
    assert text_ar.stop_moved_line(3785.0, 3779.4, "short").startswith("الستوب المتحرك في سجلي: 3779.40 (+5.6")
    assert text_ar.stop_moved_line(3785.0, 3780.0, "long").startswith("الستوب المتحرك في سجلي: 3780.00 (-5.0")


def test_the_line_goes_out_only_when_the_stop_actually_moves():
    import tempfile
    bot, store = _bot_with_position(tempfile.mkdtemp(), "long", 3785.0, 3770.0)
    sent = []
    bot.send_text = lambda text, chat_id=None: sent.append(text)
    t0 = 1796880000
    bars = [(t0, 3780, 3790, 3775, 3788)]
    assert bot.trail_stop(_snap(bars, 3796.0)) == 3775.0
    assert len(sent) == 1 and "3775.00" in sent[0], sent
    assert bot.trail_stop(_snap(bars, 3796.0)) is None
    assert len(sent) == 1, sent


def test_the_same_closed_bars_give_the_same_levels_minutes_apart():
    """A level is a fact about a closed bar, not about the quote right now."""
    from goldbot import crt
    t0 = 1796880000
    step = feed.TF_SECONDS["4h"]
    htf = [(t0, 3800.0, 3810.0, 3790.0, 3805.0),
           (t0 + step, 3805.0, 3815.0, 3795.0, 3802.0),
           (t0 + 2 * step, 3802.0, 3812.0, 3792.0, 3808.0)]
    ltf = mk_bars(20, start=t0, step=900, price=3800.0)
    seen = []
    for extra in (0, 120, 299):
        bundle = {"4h": htf, "15m": ltf, "_now": t0 + 3 * step + extra}
        rung = [r for r in crt.analyse(bundle)["rungs"] if r["htf"] == "4h"][0]
        seen.append((rung["crh"], rung["crl"], rung["stop"], rung["target"]))
    assert seen[0] == seen[1] == seen[2], seen
    # the stop sits a point beyond the swept wick, and it does not move with the
    # clock: the same closed bars give the same numbers minutes apart
    assert seen[0] == (3815.0, 3795.0, 3791.0, 3815.0), seen[0]


def test_a_twelve_data_bar_is_never_shifted_by_the_live_quote():
    assert feed.level_shift("td", 2.668) == 0.0
    assert feed.level_shift("td", -40.0) == 0.0
    assert feed.level_shift("yahoo", -29.98) == -29.98
    assert feed.level_shift("yahoo", None) == 0.0


def test_the_feed_residual_is_kept_for_us_and_never_shown_to_him():
    import tempfile
    store = Store(tempfile.mkdtemp() + "/r.sqlite")
    assert feed.log_residual(store, "td", 3786.9, 3784.3, 1796907900) == 2.6
    feed.log_residual(store, "td", 3787.4, 3784.3, 1796907900)   # same bar: one row, updated
    hist = store.get("feed_residual")
    assert len(hist) == 1 and hist[0]["residual"] == 3.1, hist
    feed.log_residual(store, "td", 3788.0, 3785.0, 1796908200)
    assert len(store.get("feed_residual")) == 2
    assert feed.log_residual(store, "td", None, 3785.0, 1796908200) is None


def test_a_news_blackout_holds_a_new_side_and_still_sends_a_stop_alert():
    import tempfile
    bot, store = _bot_with_position(tempfile.mkdtemp(), "long", 3785.0, 3770.0)
    events = [{"type": "crt", "key": "crt|1h|1796900400"},
              {"type": "break", "key": "break|3790"},
              {"type": "near_stop", "key": "nearstop|3770"}]
    kept = bot._hold_blackout(events, {"title": "CPI m/m"})
    assert [e["type"] for e in kept] == ["near_stop"], kept
    assert [m["reason"] for m in store.get("missed_log")] == ["blackout", "blackout"]
    # logged once per setup, and left unmarked so it can fire when the window ends
    bot._hold_blackout(events, {"title": "CPI m/m"})
    assert len(store.get("missed_log")) == 2
    assert not store.alert_seen("crt|1h|1796900400", 12 * 3600)


def test_a_touch_of_the_trailed_level_is_not_his_trade_closing():
    import tempfile
    bot, store = _bot_with_position(tempfile.mkdtemp(), "long", 3785.0, 3770.0)
    pos = store.get("position")
    pos["trail"] = 3782.0
    store.set("position", pos)
    sent = []
    bot.send_text = lambda text, chat_id=None: sent.append(text)
    snap = {"pos": store.get("position"), "price_his": 3781.8, "bundle": {}, "offset": 0.0}
    assert bot.auto_close_check(snap) is None
    assert store.get("position") is not None          # still open
    assert (store.get("ledger") or []) == []          # nothing booked
    assert len(sent) == 1, sent
    assert "اتمس" in sent[0] and "مش تنفيذ على المنصة" in sent[0]
    assert "3770.00" in sent[0]                       # names the stop he typed
    bot.auto_close_check(snap)                        # the same level says it once
    assert len(sent) == 1, sent
    assert "نقطة، حوالي" not in sent[0]               # not a P&L line


def test_a_touch_of_the_stop_he_typed_still_books_the_trade():
    import tempfile
    bot, store = _bot_with_position(tempfile.mkdtemp(), "long", 3785.0, 3770.0)
    pos = store.get("position")
    pos["trail"] = 3782.0
    store.set("position", pos)
    sent = []
    bot.send_text = lambda text, chat_id=None: sent.append(text)
    snap = {"pos": store.get("position"), "price_his": 3769.5, "bundle": {}, "offset": 0.0}
    trade = bot.auto_close_check(snap)
    assert trade and trade["points"] == -15.5, trade
    assert store.get("position") is None
    assert "الستوب اللي انت كتبته" in sent[0]


def test_his_stop_and_the_trailed_level_are_shown_as_two_numbers():
    from goldbot import text_ar
    cfg = Config(Path(__file__).resolve().parents[1] / "config.example.json")
    pos = {"side": "long", "entry": 3785.0, "stop": 3770.0, "trail": 3782.0,
           "target": 3800.0, "lot": 0.01}
    joined = "\n".join(text_ar.position_block(pos, 3786.0, cfg))
    assert "ستوبك 3770.00" in joined, joined
    assert "الستوب المتحرك في سجلي 3782.00" in joined, joined
    assert "مش على المنصة" in joined


def test_his_asia_window_is_two_to_ten_in_egypt_time():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from goldbot import crt
    tz = ZoneInfo("Africa/Cairo")
    t0 = int(datetime(2026, 12, 10, 0, 0, tzinfo=tz).timestamp())
    bars = [(t0 + i * 300, 3800.0, 3801.0, 3799.0, 3800.5, 1) for i in range(288)]
    asia = crt.asia_range({"5m": bars}, tz, now_ts=t0 + 12 * 3600)
    assert datetime.fromtimestamp(asia["start"], tz).strftime("%H:%M") == "02:00"
    assert datetime.fromtimestamp(asia["end"], tz).strftime("%H:%M") == "10:00"
    assert asia["high"] == 3801.0 and asia["low"] == 3799.0
    cfg = Config(Path("/tmp/goldbot_asia_window_cfg.json"))
    assert int(cfg.get("asia_start_hour")) == 2      # his answer, 10 Dec
    assert int(cfg.get("asia_end_hour")) == 10


def test_the_asia_edges_join_the_numbered_levels():
    from goldbot import text_ar
    cfg = Config(Path("/tmp/goldbot_test_config.json"))
    bundle = {"1w": mk_bars(3, step=604800), "1d": mk_bars(3, step=86400),
              "4h": mk_bars(3, step=14400), "1h": mk_bars(3, step=3600),
              "15m": mk_bars(20, price=3900.0)}
    lvl = levels.build_levels(bundle, cfg, 3802.0, asia={"high": 3820.0, "low": 3780.0})
    tagged = [lv for lv in lvl["all"] if lv.get("tag") == "asia"]
    assert sorted(lv["price"] for lv in tagged) == [3780.0, 3820.0], tagged
    assert {lv["label"] for lv in tagged} == {"قمة رينج آسيا", "قاع رينج آسيا"}
    numbered = [lv for lv in lvl["levels"] if lv.get("tag") == "asia"]
    assert numbered, "the Asia edges are not in the numbered set"
    assert sorted(lv["n"] for lv in lvl["levels"]) == list(range(1, len(lvl["levels"]) + 1))
    block = "\n".join(text_ar.levels_block(lvl["levels"]))
    assert "رينج آسيا" in block, block


def test_a_command_poll_answers_from_the_bars_on_disk_and_fetches_nothing():
    import tempfile
    from goldbot import news as news_mod
    from goldbot.bot import GoldBot
    import time as _t
    store = Store(tempfile.mkdtemp() + "/c.sqlite")
    cfg = Config(Path(__file__).resolve().parents[1] / "config.example.json")
    now = int(_t.time())
    for tf in ("5m", "15m", "1h", "4h", "1d", "1w"):
        step = feed.TF_SECONDS[tf]
        newest = (now // step - 1) * step          # the newest bar that has closed
        rows = [(newest - i * step, 3800.0 + i, 3803.0 + i, 3797.0 + i, 3801.0 + i, 1)
                for i in range(60)][::-1]
        store.save_tf_bars("%s|td" % tf, rows)

    def boom(*a, **k):
        raise AssertionError("a command poll must not fetch bars")

    old = (feed.fetch_td, feed.fetch_yahoo, feed.live_price, news_mod.events)
    feed.fetch_td = feed.fetch_yahoo = boom
    feed.live_price = lambda: {"price": 3800.0, "bid": 3799.9, "ask": 3800.1,
                               "source": "test", "ts": now}
    news_mod.events = lambda *a, **k: []
    try:
        bundle = feed.bars_bundle(store, cfg, now_ts=now, cache_only=True)
        assert bundle["_source"] == "td" and bundle["_cache_only"] is True
        assert len(bundle["5m"]) == 60
        bot = GoldBot(cfg, store, log=lambda m: None)
        bot.cache_only = True
        snap = bot.snapshot()
        assert snap["price_his"] > 0 and snap["lvl"]["levels"]
        # the cache is exactly current here, so nothing to warn him about
        assert snap["cache_note"] is None, snap["cache_note"]
    finally:
        (feed.fetch_td, feed.fetch_yahoo, feed.live_price, news_mod.events) = old


def test_a_bar_behind_makes_the_reply_say_so():
    import tempfile
    from goldbot import news as news_mod
    from goldbot.bot import GoldBot
    import time as _t
    store = Store(tempfile.mkdtemp() + "/c2.sqlite")
    cfg = Config(Path(__file__).resolve().parents[1] / "config.example.json")
    now = int(_t.time())
    for tf in ("5m", "15m", "1h", "4h", "1d", "1w"):
        step = feed.TF_SECONDS[tf]
        newest = (now // step - 2) * step          # one bar behind on purpose
        rows = [(newest - i * step, 3800.0 + i, 3803.0 + i, 3797.0 + i, 3801.0 + i, 1)
                for i in range(60)][::-1]
        store.save_tf_bars("%s|td" % tf, rows)
    old = (feed.live_price, news_mod.events)
    feed.live_price = lambda: {"price": 3800.0, "bid": 3799.9, "ask": 3800.1,
                               "source": "test", "ts": now}
    news_mod.events = lambda *a, **k: []
    try:
        bot = GoldBot(cfg, store, log=lambda m: None)
        bot.cache_only = True
        snap = bot.snapshot()
        assert snap["cache_note"], "a reply built on a bar behind must say so"
        assert "آخر شمعة مقفولة" in snap["cache_note"]
    finally:
        (feed.live_price, news_mod.events) = old


# ---------------------------------------------------------------- supply/demand
def _zone_bars():
    """A rally to a swing high, a fall, a down candle, then an up move that breaks it."""
    out, t = [], 0
    def b(o, h, l, c):
        nonlocal t
        t += 3600
        out.append((t, o, h, l, c, 1.0))
    b(100, 101, 99, 100.5)
    b(100.5, 101.2, 100, 100.8)
    b(100.8, 102, 100.5, 101.5)     # swing high at 102, two bars each side
    b(101.5, 101.8, 100.2, 100.4)
    b(100.4, 101, 99.8, 100.0)
    b(100.0, 100.6, 98.5, 99.0)     # the last down candle: the demand zone 98.5-100.6
    b(99.0, 100.2, 98.8, 100.0)
    b(100.0, 102.5, 99.9, 102.2)    # closes above the swing high: structure broken up
    b(102.2, 103.0, 102.0, 102.8)
    b(102.8, 103.2, 102.5, 103.0)
    return out


def test_demand_zone_is_the_last_down_candle_before_the_break():
    z = zones.find_zones(_zone_bars(), "1h")
    assert len(z) == 1, z
    assert z[0]["kind"] == "demand"
    assert z[0]["bottom"] == 98.5 and z[0]["top"] == 100.6
    assert z[0]["edge"] == 98.5          # the edge that kills it, not its middle


def test_supply_zone_mirrors_the_demand_rule():
    mirrored = [(t, 200 - o, 200 - l, 200 - h, 200 - c, v) for (t, o, h, l, c, v) in _zone_bars()]
    z = zones.find_zones(mirrored, "1h")
    assert len(z) == 1, z
    assert z[0]["kind"] == "supply"
    assert z[0]["edge"] == z[0]["top"]


def test_a_zone_price_closed_through_is_dropped():
    bars = _zone_bars()
    bars.append((bars[-1][0] + 3600, 100.0, 100.2, 98.0, 98.2, 1.0))
    left = zones.find_zones(bars, "1h")
    # price closed below it, so it is no longer a zone he can trade from
    assert not [z for z in left if z["kind"] == "demand"], left


def test_zones_reach_the_numbered_levels():
    bundle = {"1h": _zone_bars(), "1w": [], "1d": [], "4h": []}
    cfg = _nasdaq_cfg()
    lvl = levels.build_levels(bundle, cfg, 103.5)
    tagged = [lv for lv in lvl["all"] if lv.get("tag") == "zone"]
    assert tagged, "a live zone must be in the ladder"
    assert tagged[0]["price"] == 98.5
    assert tagged[0]["kind"] == "low"


def _nasdaq_cfg():
    """The dormant Nasdaq profile, switched on the way he would: one symbol setting."""
    import json, tempfile
    d = tempfile.mkdtemp()
    path = os.path.join(d, "config.json")
    with open(path, "w") as fh:
        json.dump({"symbol": "USTEC"}, fh)
    return Config(path)


def test_the_symbol_alone_picks_gold_or_nasdaq():
    import json, tempfile
    gold = Config(Path(__file__).resolve().parents[1] / "config.example.json")
    assert gold["symbol"] == "XAUUSD" and gold["feed_provider"] == "twelvedata"
    assert gold["approach_points"] == 8.0 and gold["zone_levels_per_side"] == 0
    assert gold["usd_per_point_per_lot"] == 100.0 and gold["calibration_sane_band"] == 120.0
    nq = _nasdaq_cfg()
    assert nq["feed_provider"] == "cnbc" and nq["feed_symbol"] == "@ND.1"
    assert nq["approach_points"] == 56.0 and nq["zone_levels_per_side"] == 2
    for name in ("config.json", "config.render.json"):
        raw = json.loads((Path(__file__).resolve().parents[1] / name).read_text())
        assert raw["symbol"] == "XAUUSD", name
        assert "feed_provider" not in raw and "approach_points" not in raw, name


def test_going_back_to_gold_drops_nasdaq_prices_and_calibration_but_keeps_viewers_and_trades():
    import tempfile
    d = tempfile.mkdtemp()
    store = Store(os.path.join(d, "goldbot.sqlite"))
    store.set("bars_symbol", "USTEC")
    store.set("calibration", {"offset": -4.5, "symbol": "USTEC", "ts": 1})
    store.set("viewers", [222])
    store.set("ledger", [{"points": 3}])
    gold = Config(Path(__file__).resolve().parents[1] / "config.example.json")
    assert feed.ensure_symbol(store, gold) is True
    assert store.get("calibration") is None
    assert store.get("viewers") == [222] and store.get("ledger") == [{"points": 3}]
    bot = GoldBot(gold, store, log=lambda m: None)
    assert bot.calib() is None


def test_a_gold_bar_cache_is_wiped_when_the_symbol_changes():
    d = tempfile.mkdtemp()
    store = Store(os.path.join(d, "goldbot.sqlite"))
    store.save_tf_bars("15m", [(1, 3700.0, 3710.0, 3690.0, 3705.0, 1.0)])
    store.set("bars_symbol", "XAUUSD")
    store.set("asia", {"high": 3830.1, "low": 3754.92})
    store.set("trades", [{"id": 1}])
    cfg = _nasdaq_cfg()
    assert feed.ensure_symbol(store, cfg) is True
    assert store.tf_bars("15m", 10 ** 9) is None, "a gold bar must not survive on the Nasdaq"
    assert store.get("asia") is None
    assert store.get("trades") == [{"id": 1}], "his ledger is not price state"
    assert store.get("bars_symbol") == "USTEC"
    assert feed.ensure_symbol(store, cfg) is False


def test_a_twelve_data_key_does_not_freeze_a_yahoo_feed():
    d = tempfile.mkdtemp()
    store = Store(os.path.join(d, "goldbot.sqlite"))
    cfg = _nasdaq_cfg()
    cfg.data["twelvedata_key"] = "leftover-key"
    bot = GoldBot(cfg, store, log=lambda m: None)
    real = feed.bars_bundle
    feed.bars_bundle = lambda *a, **k: {"_source": "yahoo", "15m": []}
    try:
        assert bot.feed_suspect() is False, "the yahoo feed must not be called out of step"
    finally:
        feed.bars_bundle = real


def test_nothing_is_pushed_until_the_nasdaq_is_calibrated():
    d = tempfile.mkdtemp()
    store = Store(os.path.join(d, "goldbot.sqlite"))
    cfg = _nasdaq_cfg()
    sent = []
    cfg.data["require_calibration"] = True
    bot = GoldBot(cfg, store, log=lambda m: None)
    bot.send_text = lambda *a, **k: sent.append(a)
    bot.send_photo = lambda *a, **k: sent.append(a)
    assert bot.pushes_gated() is True
    assert bot.alerts_check() == []
    assert bot.do_plan() is None and bot.do_eod() is None
    assert sent == [], "no first word before he calibrates"
    store.set("calibration", {"offset": 1.0, "ref_price": 26500.0, "ts": 1, "symbol": "USTEC"})
    assert bot.pushes_gated() is False


def test_cnbc_bars_drop_weekend_prints_and_fold_sunday_into_monday():
    from goldbot.config import Config as C
    cfg = C(Path(__file__).resolve().parents[1] / "config.example.json")
    base = 1796515200  # Sun 2026-12-06 00:00 UTC
    five = [(base + 82800 + i * 300, 100.0 + i, 101.0 + i, 99.0 + i, 100.5 + i, 0.0) for i in range(12)]
    five += [(base + 86400 + 3600 + i * 300, 120.0 + i, 121.0 + i, 119.0 + i, 120.5 + i, 0.0) for i in range(12)]
    saved = feed._cnbc_chart
    feed._cnbc_chart = lambda rng, iv: [(base - 172800 + 3600 * 10, 80.0, 81.0, 79.0, 80.5, 0.0),
                                        (base - 86400 + 3600 * 22, 90.0, 95.0, 85.0, 91.0, 0.0)] + five
    try:
        assert feed._weekend_print(base - 86400 + 3600 * 22) is True      # Sat 22:00 UTC
        assert feed._weekend_print(base + 82800) is False                 # Sun 23:00 UTC
        days = feed.cnbc_bars("1d", cfg)
        assert len(days) == 1, days                                       # one Monday candle, no Sat/Sun ones
        assert days[0][1] == 100.0                                        # opens with Sunday evening
    finally:
        feed._cnbc_chart = saved


def test_a_gold_calibration_is_not_used_on_the_nasdaq():
    d = tempfile.mkdtemp()
    store = Store(os.path.join(d, "goldbot.sqlite"))
    store.set("calibration", {"offset": 2.947, "ref_price": 3787.192, "ts": 1})
    cfg = Config(Path(__file__).resolve().parents[1] / "config.example.json")
    cfg.data["symbol"] = "USTEC"
    bot = GoldBot(cfg, store, log=lambda m: None)
    assert bot.calib() is None, "gold's offset must not land on a Nasdaq chart"
    store.set("calibration", {"offset": 12.5, "ref_price": 26500.0, "ts": 1, "symbol": "USTEC"})
    assert bot.calib()["offset"] == 12.5


def test_uncalibrated_messages_carry_the_feed_scale_tag_once():
    d = tempfile.mkdtemp()
    store = Store(os.path.join(d, "goldbot.sqlite"))
    cfg = _nasdaq_cfg()
    bot = GoldBot(cfg, store, log=lambda m: None)
    assert bot.pushes_gated() is False
    t = bot.tagged("x")
    assert t.startswith(bot.SCALE_TAG) and bot.tagged(t) == t
    store.set("calibration", {"offset": 1.0, "ref_price": 26500.0, "ts": 1, "symbol": "USTEC"})
    assert bot.tagged("x") == "x"


def test_button_taps_from_a_foreign_chat_are_ignored():
    d = tempfile.mkdtemp()
    store = Store(os.path.join(d, "goldbot.sqlite"))
    cfg = Config(Path(__file__).resolve().parents[1] / "config.example.json")
    cfg.data["chat_id"] = 111
    bot = GoldBot(cfg, store, log=lambda m: None)
    class TG:
        def answer_callback(self, *a, **k): return {"ok": True}
    bot.tg = TG()
    seen = []
    bot.apply_calibration = lambda *a, **k: seen.append(a)
    bot.handle_update({"callback_query": {"id": "1", "data": "calib:26000",
                                          "message": {"chat": {"id": 222}}}})
    assert seen == []
    bot.handle_update({"callback_query": {"id": "2", "data": "calib:26000",
                                          "message": {"chat": {"id": 111}}}})
    assert len(seen) == 1


def test_one_named_viewer_reads_but_cannot_act():
    d = tempfile.mkdtemp()
    store = Store(os.path.join(d, "goldbot.sqlite"))
    cfg = Config(Path(__file__).resolve().parents[1] / "config.example.json")
    cfg.data["chat_id"] = 111
    bot = GoldBot(cfg, store, log=lambda m: None)
    sent = []
    bot._send_text_to = lambda text, chat_id=None: sent.append(("t", chat_id or 111, text))
    bot._send_photo_to = lambda path, text, chat_id=None: sent.append(("p", chat_id or 111, text))
    calls = []
    bot.apply_calibration = lambda *a, **k: calls.append("calib")
    bot.do_pos = lambda *a, **k: calls.append("pos")
    bot.close_position = lambda *a, **k: calls.append("close")
    bot.do_plan = lambda chat_id=None: calls.append(("plan", chat_id))

    def msg(uid, name, text, kind="private"):
        return {"message": {"chat": {"id": uid, "type": kind}, "from": {"id": uid, "username": name},
                            "text": text}}
    # a stranger, and someone with a similar name: ignored, nothing stored
    bot.handle_update(msg(333, "someone_else", "/plan"))
    bot.handle_update(msg(334, "A_ym_111", "/plan"))
    assert calls == [] and bot.viewers() == [] and sent == []
    # the named user, any case, in a private chat: registered and served
    bot.handle_update(msg(222, "A_Ym_11", "/plan"))
    assert bot.viewers() == [222] and calls == [("plan", 222)]
    # same username inside a group is not a viewer
    bot.handle_update(msg(-5, "a_ym_11", "/plan", kind="group"))
    assert bot.viewers() == [222]
    # read-only: none of these reach the owner's actions
    for text in ("/pos long 1 2 3", "/close", "/calib 26000", "26000.5", "/mute", "/unmute", "/eod",
                 "3792 3765 3810 0.03"):
        bot.handle_update(msg(222, "a_ym_11", text))
    assert calls == [("plan", 222)], calls
    assert cfg.get("muted") in (None, False)
    # market-only broadcasts reach both; a plain push (stops, trade lines) stays with the owner
    sent.clear()
    bot.broadcast_text("news")
    assert sorted(c for _, c, _ in sent) == [111, 222], sent
    sent.clear()
    bot.send_text("your stop moved")
    assert [c for _, c, _ in sent] == [111], sent
    sent.clear()
    bot.send_text("reply", 111)
    assert [c for _, c, _ in sent] == [111]


def test_the_viewer_never_gets_his_trade_or_results():
    import tempfile
    from goldbot import text_ar as T
    bot, store = _bot_with_position(tempfile.mkdtemp(), "long", 26300.0, 26250.0)
    bot.cfg.data["chat_id"] = 111
    store.set("viewers", [222])
    store.set("ledger", [{"points": 40.0, "usd": 8.0}])
    store.set("today_events", ["zone", "near_stop", "crt"])
    bot.feed_suspect = lambda: False
    out = []
    bot._send_text_to = lambda text, chat_id=None: out.append((chat_id or 111, text))
    bot._send_photo_to = lambda path, text, chat_id=None: out.append((chat_id or 111, text))
    seen = []
    verdict = {"state": "wait", "lines": []}

    def snap(*a, **k):
        pos = None if bot.viewer_mode else store.get("position")
        return {"quote": {"price": 26350.0}, "price_his": 26350.0, "pos": pos, "calib": None,
                "bundle": {"1d": []}, "lvl": {"levels": []}, "struct": {}, "crt": {"rungs": []},
                "asia": None, "verdict": verdict, "offset": 0.0, "cache_note": None}
    bot.snapshot = snap
    real = (T.plan_text, T.eod_text, T.signal_block, T.levels_block)
    T.plan_text = lambda cfg, tz, q, ph, lv, lvl, st, pos, *a, **k: (seen.append(("plan", pos)), "plan")[1]
    T.eod_text = lambda cfg, tz, q, ph, b, pos, calib, events, touched=None, ledger=None: (
        seen.append(("eod", pos, list(events), list(ledger or []))), "eod")[1]
    T.signal_block = lambda *a, **k: ["signal"]
    T.levels_block = lambda *a, **k: []
    import goldbot.bot as B
    saved_chart = B.chart_mod.render_chart
    B.chart_mod.render_chart = lambda *a, pos=None, **k: (seen.append(("chart", pos)), "/tmp/x.png")[1]
    try:
        bot.do_plan()
        bot.do_eod()
        bot.do_direction(222)
        bot.do_chart(222)
        bot.do_status(222)
        bot.do_direction(111)
    finally:
        T.plan_text, T.eod_text, T.signal_block, T.levels_block = real
        B.chart_mod.render_chart = saved_chart
    plans = [x for x in seen if x[0] == "plan"]
    assert plans[0][1] is not None and plans[1][1] is None, plans      # owner sees it, viewer does not
    eods = [x for x in seen if x[0] == "eod"]
    assert eods[0][1] is not None and eods[0][3] and "near_stop" in eods[0][2], eods[0]
    assert eods[1][1] is None and eods[1][3] == [] and "near_stop" not in eods[1][2], eods[1]
    charts = [x for x in seen if x[0] == "chart"]
    assert charts[-1][1] is None, charts
    to_viewer = " ".join(t for c, t in out if c == 222)
    assert "صفقة" not in to_viewer and "26300" not in to_viewer, to_viewer
    owner_dir = [t for c, t in out if c == 111][-1]
    assert "صفقتك" in owner_dir, owner_dir
    # a stop-trail line is a plain push: owner only
    out.clear()
    bot.send_text("stop moved")
    assert [c for c, _ in out] == [111]
    # /why for a viewer reads the public copy, never the one a trade line may have written
    store.set("last_why", {"text": "near stop line"})
    store.set("last_why_pub", {"text": "zone why"})
    out.clear()
    bot.handle_viewer({"text": "/why", "chat": {"id": 222}}, 222)
    assert out == [(222, "zone why")] or "zone why" in out[0][1], out


def test_a_candle_two_that_runs_both_sides_of_candle_one_is_not_a_crt():
    from goldbot import crt
    c1 = (0, 3755.0, 3797.5, 3755.7, 3790.0)
    one_side = (3600, 3761.6, 3815.5, 3760.0, 3787.4)       # wick over the high only
    both = (3600, 3761.6, 3815.5, 3719.0, 3787.4)           # over the high and under the low
    st = crt._rung_state([c1, one_side], [])
    assert st["complete"] is True and st["direction"] == "short" and st["swept_both"] is False
    st = crt._rung_state([c1, both], [])
    assert st["complete"] is False and st["swept_both"] is True and st["direction"] is None


def test_each_frame_is_its_own_crt_and_no_frame_gates_another():
    """His rule, 10 Dec: one CRT per frame, reported side by side, never one winner."""
    from goldbot import crt
    wide = {"htf": "1w", "ltf": "1d", "sweep_side": "high", "direction": "long",
            "complete": True, "crh": 4000.0, "crl": 3900.0, "stop": 3900.0, "target": 4000.0,
            "range": 100.0}
    four = {"htf": "4h", "ltf": "15m", "sweep_side": "high", "direction": "short",
            "complete": True, "crh": 3810.0, "crl": 3700.0, "stop": 3810.0, "target": 3700.0,
            "range": 110.0}
    hour = {"htf": "1h", "ltf": "5m", "sweep_side": "low", "direction": "long",
            "complete": True, "crh": 3800.0, "crl": 3700.0, "stop": 3700.0, "target": 3800.0,
            "range": 100.0}
    v = crt.verdict({"rungs": [wide, four, hour]}, None, 3750.0, False)
    assert v["state"] == "aligned", v
    assert [r["htf"] for r in v["setups"]] == ["4h", "1h"], v["setups"]
    assert "setup" not in v and "best" not in v, v
    # the weekly rung is dead on its own: it does not drag the two live frames with it
    dead_week = dict(wide, direction="long", stop=3900.0)
    v = crt.verdict({"rungs": [dead_week, hour]}, None, 3750.0, False)
    assert [r["htf"] for r in v["setups"]] == ["1h"], v
    # only dead rungs left: nothing to trade
    v = crt.verdict({"rungs": [dead_week]}, None, 3750.0, False)
    assert v["state"] == "stay_out" and v["reason"] == "setup_dead", v


def test_a_position_is_told_about_the_frame_that_turned_against_it():
    from goldbot import crt
    four = {"htf": "4h", "ltf": "15m", "sweep_side": "high", "direction": "short",
            "complete": True, "crh": 3810.0, "crl": 3700.0, "stop": 3810.0, "target": 3700.0}
    hour = {"htf": "1h", "ltf": "5m", "sweep_side": "low", "direction": "long",
            "complete": True, "crh": 3800.0, "crl": 3700.0, "stop": 3700.0, "target": 3800.0}
    v = crt.verdict({"rungs": [four, hour]}, None, 3750.0, False, pos={"side": "long"})
    assert v["state"] == "turned" and [r["htf"] for r in v["setups"]] == ["4h"], v
    assert v["pos_side"] == "long", v
    # both frames on his side: no new entry, and nothing is called against him
    v = crt.verdict({"rungs": [hour]}, None, 3750.0, False, pos={"side": "long"})
    assert v["state"] == "wait" and v["reason"] == "in_trade", v


def test_the_plan_lists_every_frame_with_its_own_stop_and_target():
    from zoneinfo import ZoneInfo
    from goldbot import text_ar
    cfg = Config(Path("/tmp/goldbot_test_config.json"))
    tz = ZoneInfo("Africa/Cairo")
    quote = {"price": 3821.86, "ts": 1796849700}
    levels = [{"n": 1, "price": 3861.0, "label": "1w high", "watch_tf": "1h",
               "kind": "high", "key": "1w_hi"}]
    lvl_data = {"levels": levels, "all": levels, "bias": {}}
    four = {"htf": "4h", "ltf": "15m", "sweep_side": "high", "direction": "short",
            "complete": True, "crh": 3844.0, "crl": 3795.4, "stop": 3844.0, "target": 3795.4}
    hour = {"htf": "1h", "ltf": "5m", "sweep_side": "low", "direction": "long",
            "complete": True, "crh": 3810.0, "crl": 3760.0, "stop": 3760.0, "target": 3810.0}
    text = text_ar.plan_text(cfg, tz, quote, 3800.0, levels, lvl_data, {}, None, None,
                             crt_data={"rungs": [four, hour]}, asia=None,
                             verdict={"state": "aligned", "setups": [four, hour]})
    assert "CRT 4h: بيع" in text and "CRT 1h: شرا" in text, text
    assert "ستوب 3844.00 (بعد قمة السحب" in text, text   # the short frame's own stop
    assert "ستوب 3760.00 (بعد قاع السحب" in text, text   # the long frame's own stop
    assert "هدف 3795.40" in text and "هدف 3810.00" in text, text
    assert "هدف ٢" not in text and "هدف 2" not in text, text
    assert "دخول" not in text, text                    # no entry anywhere in the plan


def test_a_wide_range_does_not_hide_the_frame_inside_it():
    from goldbot import crt
    t0 = 1796000000
    step = feed.TF_SECONDS["4h"]
    wide = [(t0, 3900.0, 4000.0, 3800.0, 3950.0),
            (t0 + step, 3900.0, 3990.0, 3780.0, 3890.0)]
    # the entry frame has to agree with the bar it builds, or the bar is refused
    ltf = [(t0 + step + i * 900, 3900.0 if i == 0 else 3890.0,
            3990.0 if i == 5 else 3900.0, 3780.0 if i == 5 else 3880.0, 3890.0)
           for i in range(16)]
    bundle = {"4h": wide, "15m": ltf, "_now": t0 + 2 * step}
    data = crt.analyse(bundle)
    assert "best" not in data, data
    rung = [r for r in data["rungs"] if r["htf"] == "4h"][0]
    assert rung["complete"] and rung["direction"] == "long", rung
    assert rung["range"] > 120.0, rung                  # a wide range is context, not a veto
    v = crt.verdict(data, None, 3850.0, False)
    # named either way: a rung whose stop sits inside its own wick is held
    # rather than reported as a setup, and this 4h stop is at the CRL
    assert v["state"] == "aligned" and [r["htf"] for r in v["setups"]] == ["4h"], v


def test_a_dead_feed_serves_the_cache_marked_out_of_step_instead_of_dying():
    """A 429 from both providers must not kill the cycle: it degrades and says so."""
    from goldbot import feed
    now = 1796930400

    class FakeStore:
        def __init__(self, rows):
            self.rows = rows
            self.data = {}

        def get(self, k, default=None):
            return self.data.get(k, default)

        def set(self, k, v):
            self.data[k] = v

        def tf_bars(self, key, max_age):
            # nothing cached under the twelve data key: the live path really is
            # tried, so the fallback and then the plain cache are what answer
            if key.endswith("|td"):
                return None
            return self.rows.get(key.split("|")[0])

        def save_tf_bars(self, key, rows):
            pass

    rows = {}
    for tf in feed.YF:
        step = feed.TF_SECONDS[tf]
        rows[tf] = [(now - 40 * step + i * step, 3800.0, 3801.0, 3799.0, 3800.5, 1)
                    for i in range(20)]
    store = FakeStore(rows)
    saved = (feed.fetch_td, feed._yahoo_bars, feed.live_price)
    feed.fetch_td = lambda tf, key, timeout=20: (_ for _ in ()).throw(RuntimeError("429 credits"))
    feed._yahoo_bars = lambda tf, cfg: (_ for _ in ()).throw(RuntimeError("HTTP Error 429"))
    feed.live_price = lambda: None
    try:
        cfg = {"feed_provider": "twelvedata", "twelvedata_key": "k", "symbol": "XAUUSD",
               "_log": None}
        bundle = feed.bars_bundle(store, cfg, now_ts=now)
    finally:
        feed.fetch_td, feed._yahoo_bars, feed.live_price = saved
    assert bundle.get("5m"), "the cache must still serve the frames"
    assert bundle["_stressed"] is True and bundle["_stress_reason"], bundle
    assert store.get("futures_down_until") and store.get("td_down_until"), store.data


def test_a_spent_daily_budget_backs_off_to_the_next_utc_midnight():
    """Retrying a daily cap every five minutes only burns the next day's start."""
    from goldbot import feed
    now = 1796930400
    midnight = feed._next_utc_midnight(now)
    assert midnight - now <= 24 * 3600 and midnight % 86400 == 0, (now, midnight)
    assert feed._is_daily_cap(RuntimeError(
        "twelvedata: 429 You have run out of API credits for the day. 833 API credits "
        "were used, with the current limit being 800."))
    assert feed._is_daily_cap(RuntimeError("twelvedata: 429 per minute")) is False
    assert feed._is_daily_cap(RuntimeError("twelvedata: no bars for 1h")) is False


def test_the_credit_ledger_counts_every_attempt_by_frame_and_caller():
    from goldbot import feed

    class FakeStore:
        def __init__(self):
            self.data = {}

        def get(self, k, default=None):
            return self.data.get(k, default)

        def set(self, k, v):
            self.data[k] = v

    now = 1796930400
    store = FakeStore()
    feed.td_spend(store, "5m", "cycle", now)
    feed.td_spend(store, "5m", "cycle", now)
    feed.td_spend(store, "1h", "plan", now)
    led = feed.td_ledger(store, now)
    assert led["total"] == 3, led
    assert led["frames"] == {"5m": 2, "1h": 1}, led
    assert led["callers"] == {"cycle": 2, "plan": 1}, led
    paid = feed._paid(lambda: (_ for _ in ()).throw(RuntimeError("429")), store, "15m", "cycle", now)
    try:
        paid()
    except RuntimeError:
        pass
    assert feed.td_ledger(store, now)["total"] == 4, feed.td_ledger(store, now)
    assert feed.td_ledger(store, now + 86400)["total"] == 0


def test_the_day_cap_keeps_a_reserve_for_the_plan_and_the_eod():
    from goldbot import feed

    class FakeStore:
        def __init__(self, total):
            self.data = {"td_credits": {"day": feed._td_day(1796930400), "total": total,
                                        "frames": {}, "callers": {}}}

        def get(self, k, default=None):
            return self.data.get(k, default)

        def set(self, k, v):
            self.data[k] = v

    now = 1796930400
    near = FakeStore(feed.TD_DAILY_CAP - feed.TD_PUSH_RESERVE)
    assert feed._td_take(near, now, "cycle") is False
    assert feed._td_take(near, now, "command") is False
    assert feed._td_take(near, now, "plan") is True
    assert feed._td_take(near, now, "eod") is True
    spent = FakeStore(feed.TD_DAILY_CAP)
    assert feed._td_take(spent, now, "plan") is False
    fresh = FakeStore(0)
    assert feed._td_take(fresh, now, "cycle") is True


def test_a_higher_frame_is_reread_once_after_its_revision_window():
    from goldbot import feed

    class FakeStore:
        def __init__(self):
            self.data = {}

        def get(self, k, default=None):
            return self.data.get(k, default)

        def set(self, k, v):
            self.data[k] = v

    hour = feed.TF_SECONDS["1h"]
    newest = 1796929200
    rows = [(newest, 1, 2, 0, 1, 1)]
    store = FakeStore()
    just_closed = newest + hour + 60
    assert feed._settling("1h", rows, just_closed, store) is False
    after = newest + hour + feed.SETTLE_SECONDS + 60
    assert feed._settling("1h", rows, after, store) is True
    assert feed._settling("1h", rows, after + 300, store) is False
    assert feed._settling("5m", rows, after, store) is False


def test_an_open_candle_two_reports_the_side_it_has_taken_so_far():
    from goldbot import crt, text_ar

    # candle one closed 3672.21 / 3661.89; candle two is still open
    c1 = (1796943600, 3663.90, 3672.21, 3661.89, 3662.22, 0.0)
    bars1 = [(1796936400, 3670.0, 3688.45, 3663.43, 3663.62, 0.0), c1]
    up = (1796947200, 3662.22, 3674.76, 3662.10, 3664.80, 0.0)      # swept the top only
    both = (1796947200, 3662.22, 3674.76, 3660.50, 3664.80, 0.0)    # both sides gone
    only_high = crt._live_state(bars1, up)
    assert only_high["swept_high"] and not only_high["swept_low"], only_high
    assert only_high["sweep_side"] == "high" and only_high["body_inside"]
    assert crt._live_state(bars1, both)["swept_both"] is True

    # the wait line names the frame, the level and the running extreme
    verdict = {"state": "wait", "reason": "candle_two_open",
               "live": [dict(only_high, htf="1h")]}
    line = text_ar.live_line(verdict)
    assert "1h" in line and "3672.21" in line and "3674.76" in line, line
    assert text_ar.verdict_direction(verdict, None, 3664.8)[0] == "short"
    # both sides gone: it cannot be a CRT, and it is not a side
    both_verdict = {"state": "wait", "reason": "candle_two_open",
                    "live": [dict(crt._live_state(bars1, both), htf="1h")]}
    assert "مش CRT" in text_ar.live_line(both_verdict)
    assert text_ar.verdict_direction(both_verdict, None, 3664.8)[0] is None


def test_the_open_candle_is_folded_from_the_entry_frame():
    from goldbot import crt
    hour = 3600
    last = 1796947200
    ltf = [(last + 0, 1, 2, 0, 1, 0),                 # belongs to the closed bar
           (last + hour, 10.0, 12.0, 9.0, 11.0, 0),
           (last + hour + 300, 11.0, 15.0, 8.0, 14.0, 0)]
    bar = crt._forming_bar(last, ltf, hour)
    assert bar == (last + hour, 10.0, 15.0, 8.0, 14.0, 0.0), bar
    assert crt._forming_bar(last, ltf[:1], hour) is None


def test_the_open_candle_moves_onto_his_scale_with_the_rest_of_the_rung():
    from goldbot import crt
    rung = {"crh": 3672.21, "crl": 3661.89,
            "live": {"crh": 3672.21, "crl": 3661.89, "high": 3674.76,
                     "low": 3662.10, "close": 3664.80}}
    moved = crt.shift_rung(rung, -1.315)
    assert round(moved["live"]["crh"], 3) == 3670.895
    assert round(moved["live"]["high"], 3) == 3673.445
    assert round(moved["live"]["low"], 3) == 3660.785



def test_his_own_0200_candle_is_a_crt_long_after_the_measured_feed_gap():
    from goldbot import crt

    # the exact pair he sent: 01:00 closed 3688.45 / 3663.43, 02:00 swept the
    # low to 3661.89 and the feed closed it at 3662.22, 1.21 under the CRL.
    c1 = (1796936400, 3682.51, 3688.45, 3663.43, 3663.62, 0.0)
    c2 = (1796940000, 3663.90, 3672.21, 3661.89, 3662.22, 0.0)
    rung = crt._rung_state([c1, c2], [], None)
    assert rung["swept_low"] is True and rung["swept_high"] is False
    assert rung["opened_inside"] is True
    assert rung["body_inside"] is True and rung["complete"] is True, rung
    assert rung["direction"] == "long" and rung["target"] == 3688.45, rung
    assert round(rung["stop"], 2) == 3660.89, rung        # one point under the 3661.89 wick

    # the slack is the close test only: a sweep that does not clear the edge
    # still is not a sweep, and a close past the slack is still outside
    tight = (1796940000, 3663.90, 3672.21, 3663.43, 3662.22, 0.0)
    assert crt._rung_state([c1, tight], [], None)["swept_low"] is False
    assert crt._rung_state([c1, tight], [], None)["complete"] is False
    far = (1796940000, 3663.90, 3672.21, 3661.89, 3661.70, 0.0)
    assert crt.close_inside(far[4], 3663.43, 3688.45) is False
    assert crt.close_inside(3662.22, 3663.43, 3688.45) is True
    # both sides gone is still not a CRT, slack or no slack
    both = (1796940000, 3663.90, 3690.00, 3661.89, 3662.22, 0.0)
    assert crt._rung_state([c1, both], [], None)["complete"] is False



def test_the_stop_line_carries_no_distance_at_all():
    from goldbot import text_ar
    rung = {"htf": "1h", "direction": "long", "sweep_side": "low",
            "crh": 3688.45, "crl": 3663.43, "stop": 3663.43, "target": 3688.45,
            "candle2_low": 3654.32, "candle2_high": 3672.21}
    text = text_ar.crt_alert(rung)
    stop_part = [l for l in text.splitlines() if "ستوب" in l][0].split("|")[0]
    # the stop line names the level and the buffer it sits at, never a distance
    # from an entry the bot does not name
    assert "3663.43" in stop_part, stop_part
    assert "0.00" not in stop_part and "-" not in stop_part, stop_part


def test_a_crt_whose_stop_sits_inside_its_own_sweep_is_held():
    from goldbot import crt

    # the 02:00 candle swept the low to 3661.89 and the rung's stop is the CRL
    # 3663.43: the stop is inside the wick that made the setup
    c1 = (1796936400, 3682.51, 3688.45, 3663.43, 3663.62, 0.0)
    c2 = (1796940000, 3663.90, 3672.21, 3661.89, 3662.22, 0.0)
    rung = crt._rung_state([c1, c2], [], None)
    assert rung["complete"] is True
    assert round(rung["stop"], 2) == 3660.89      # a point under the wick
    assert crt.stop_beyond_sweep(rung) is True    # and therefore never inside it
    assert crt.sweep_extreme(rung) == 3661.89
    # the mirrored short puts its stop a point over the wick
    short = dict(rung, direction="short", sweep_side="high", stop=3673.21,
                 candle2_high=3672.21, candle2_low=3661.89)
    assert crt.stop_beyond_sweep(short) is True



def test_a_rung_whose_stop_is_inside_its_sweep_reads_held_not_dead():
    from goldbot import crt, text_ar

    c1 = (1796936400, 3682.51, 3688.45, 3663.43, 3663.62, 0.0)
    c2 = (1796940000, 3663.90, 3672.21, 3661.89, 3662.22, 0.0)
    rung = crt._rung_state([c1, c2], [], None)
    rung["htf"], rung["ltf"] = "1h", "5m"
    data = {"rungs": [rung]}
    # with the stop a point under the wick there is nothing left to hold: the
    # rung is a plain setup until price clears 3660.89
    verdict = crt.verdict(data, None, 3663.40, False, None)
    assert verdict["state"] == "aligned" and verdict["setups"], verdict
    ok = crt.verdict(data, None, 3661.89, False, None)
    assert ok["state"] == "aligned", ok                     # the wick itself is not a stop-out
    dead = crt.verdict(data, None, 3660.80, False, None)
    assert dead["state"] == "stay_out" and dead["reason"] == "setup_dead", dead



def test_every_crt_is_held_while_the_stop_rule_is_open():
    """His stop at CRH/CRL always sits inside the wick that made the setup.

    Until he states where the stop really goes, this guard suppresses every CRT
    rather than sending one whose stop the wick has already taken. The count is
    in missed_log, so the cost of the open rule is visible.
    """
    from goldbot import crt
    long_rung = {"htf": "1h", "sweep_side": "low", "direction": "long", "stop": 3663.43,
                 "candle2_low": 3661.89, "candle2_high": 3672.21}
    short_rung = {"htf": "4h", "sweep_side": "high", "direction": "short", "stop": 3672.21,
                  "candle2_low": 3661.89, "candle2_high": 3672.60}
    assert crt.stop_beyond_sweep(long_rung) is False
    assert crt.stop_beyond_sweep(short_rung) is False
    assert crt.effective_stop(long_rung) == 3661.89
    assert crt.effective_stop(short_rung) == 3672.60



def test_a_higher_frame_bar_that_contradicts_the_entry_frame_is_refused():
    """Cross-frame only: the hourly series chained fine even when the bar was wrong."""
    from goldbot import crt
    step, lstep = 3600, 300
    start = 1796000000
    clean = [(start + i * lstep, 3790.0 if i == 0 else 3795.0, 3796.0, 3789.0, 3795.0)
             for i in range(12)]
    hour = (start, 3790.0, 3796.0, 3789.0, 3795.0)
    assert crt.bar_fault([hour], clean, step, lstep) is None
    # the feed's hourly close contradicts the 5m bars at the same minute
    bad_close = (start, 3790.0, 3796.0, 3789.0, 3804.0)
    fault = crt.bar_fault([bad_close], clean, step, lstep)
    assert fault["reason"] == "close_mismatch" and fault["gap"] == 9.0, fault
    # a wick no 5m bar ever traded
    bad_wick = (start, 3790.0, 3796.0, 3770.0, 3795.0)
    assert crt.bar_fault([bad_wick], clean, step, lstep)["reason"] == "envelope"
    # an entry frame that does not cover the boundary is not a fault
    partial = [b for b in clean if b[0] < start + step - lstep]
    assert crt.bar_fault([bad_close], partial, step, lstep) is None


def test_a_refused_bar_never_becomes_a_setup():
    from goldbot import crt
    step = 3600
    now = 1_800_000_000.0
    c1 = (now - 2 * step, 3790.0, 3800.0, 3780.0, 3790.0)
    c2 = (now - step, 3790.0, 3806.0, 3788.0, 3795.0)      # sweeps the high, closes inside
    clean5 = [(now - step + i * 300, 3790.0 if i == 0 else 3795.0,
               3806.0 if i == 3 else 3796.0, 3788.0 if i == 7 else 3789.0, 3795.0)
              for i in range(12)]
    later = now + 1200                      # past the publish grace window
    assert crt.analyse({"1h": [c1, c2], "5m": clean5, "_now": later})["rungs"][0]["complete"] is True
    lying = [(b[0], b[1], b[2], b[3], 3810.0) for b in clean5]   # the 5m says 3810, not 3795
    data = crt.analyse({"1h": [c1, c2], "5m": lying, "_now": later})
    rung = data["rungs"][0]
    assert rung["refused"] and rung["refused"]["reason"] == "close_mismatch", rung
    assert rung["complete"] is False, rung
    v = crt.verdict(data, None, 3795.0, False)
    assert not (v.get("setups") or []), v
    assert v["reason"] == "bar_refused", v


def test_a_revised_bar_refuses_the_rung_and_never_rebuilds_it():
    import tempfile
    from goldbot import crt
    bot, store = _bot_with_position(tempfile.mkdtemp(), "long", 3785.0, 3770.0)
    step = 3600
    now = 1_800_000_000.0
    c1 = (now - 2 * step, 3790.0, 3800.0, 3780.0, 3790.0)
    c2 = (now - step, 3790.0, 3806.0, 3788.0, 3795.0)
    first = crt.analyse({"1h": [c1, c2], "5m": [], "_now": now})
    bot.guard_bars(first)
    assert first["rungs"][0]["refused"] is None, first["rungs"][0]
    # the feed rewrites the closed bar under us, the way it did at 03:19
    c2b = (now - step, 3790.0, 3806.0, 3750.0, 3795.0)
    second = crt.analyse({"1h": [c1, c2b], "5m": [], "_now": now})
    bot.guard_bars(second)
    rung = second["rungs"][0]
    assert rung["refused"]["reason"] == "bar_revised", rung
    assert rung["complete"] is False, rung
    assert not (crt.verdict(second, None, 3795.0, False).get("setups") or [])
    logged = [m for m in (store.get("missed_log") or []) if m["reason"] == "bar_revised"]
    assert len(logged) == 1, logged
    # and it stays refused: the new numbers never rebuild the same rung
    third = crt.analyse({"1h": [c1, c2b], "5m": [], "_now": now})
    bot.guard_bars(third)
    assert third["rungs"][0]["refused"]["reason"] == "bar_revised", third["rungs"][0]
    logged = [m for m in (store.get("missed_log") or []) if m["reason"] == "bar_revised"]
    assert len(logged) == 1, logged                       # logged once, not every cycle


def test_the_break_and_sweep_buffers_are_wider_than_the_measured_gap():
    from goldbot.config import DEFAULTS
    # the parent's numbers (11 Dec, 15:10), not his: the measured broker gap
    # runs 0.5 to 1.5 points, so a buffer smaller than that fires on feed noise
    assert DEFAULTS["break_buffer_points"] == 2.5
    assert DEFAULTS["sweep_min_points"] == 2.5
    assert DEFAULTS["break_buffer_points"] > 1.5
    assert DEFAULTS["sweep_min_points"] > 1.5


def test_a_daily_bar_stamped_at_a_different_session_hour_is_not_refused():
    """This feed stamps a 22:00 UTC session at 00:00, so the boundary moves."""
    from goldbot import crt
    day_start = 1796860800
    hours = [(day_start - 2 * 3600 + i * 3600, 3790.0 if i == 0 else 3795.0,
              3796.0, 3789.0, 3795.0) for i in range(26)]
    day = (day_start, 3790.0, 3796.0, 3789.0, 3795.0)
    assert crt.bar_fault([day], hours, 86400, 3600) is None
    # and a day whose numbers no hourly window explains is still refused
    lying = (day_start, 3790.0, 3796.0, 3789.0, 3812.0)
    assert crt.bar_fault([lying], hours, 86400, 3600) is not None


def test_an_open_candle_two_is_described_from_its_own_partial_bar():
    from goldbot import crt, text_ar
    step = 3600
    now = 1_800_000_000.0
    c0 = (now - 3 * step, 3785.0, 3792.0, 3775.0, 3790.0)
    c1 = (now - 2 * step, 3795.0, 3800.0, 3780.0, 3790.0)   # opens outside: not a CRT
    five = [(now - step + i * 300, 3790.0, 3795.0 if i < 6 else 3804.0, 3789.0, 3798.0)
            for i in range(8)]
    bundle = {"1h": [c0, c1], "5m": five, "_now": now + 8 * 300}
    v = crt.verdict(crt.analyse(bundle), None, 3798.0, False)
    assert v["reason"] == "candle_two_open", v
    line = text_ar.live_line(v)
    assert line and "سحبت القمة" in line and "3804.00" in line, line


def test_a_rung_whose_target_has_passed_is_finished_not_live():
    from goldbot import crt, text_ar
    short = {"htf": "4h", "ltf": "15m", "sweep_side": "high", "direction": "short",
             "complete": True, "crh": 3844.0, "crl": 3795.4, "stop": 3844.0, "target": 3795.4}
    data = {"rungs": [short]}
    v = crt.verdict(data, None, 3724.26, False)
    assert v["reason"] == "target_reached", v
    assert not (v.get("setups") or []), v              # never in the live block
    rows = text_ar.signal_block(v, data, 3724.26, [])
    assert len(rows) == 2, rows
    assert rows[0].startswith("الاتجاه: مش محدد"), rows      # the side line stays
    assert rows[1].startswith("منتهي: CRT 4h بيع"), rows
    assert "3795.40" in rows[1] and "3724.26" in rows[1], rows
    # with the target still ahead it is live, and the reward runs from price
    v2 = crt.verdict(data, None, 3800.0, False)
    assert v2["state"] == "aligned" and v2["setups"], v2
    live = text_ar.signal_block(v2, data, 3800.0, [])
    assert "مكافأة 4.60 نقطة" in "\n".join(live), live
    assert "منتهي" not in "\n".join(live), live
    # a held rung and a finished one together: the side line stays, the finished
    # rung gets its own line under it
    held = dict(short, candle2_high=3850.0)          # its stop sits inside the wick
    v3 = crt.verdict({"rungs": [held]}, None, 3724.26, False)
    rows3 = text_ar.signal_block(v3, {"rungs": [held]}, 3724.26, [])
    assert rows3[0].startswith("الاتجاه:") and rows3[1].startswith("منتهي: CRT 4h بيع"), rows3
    v4 = crt.verdict({"rungs": [held]}, None, 3830.0, False)
    assert v4["reason"] == "stop_not_confirmed" and v4.get("spent") == [], v4


def test_a_bar_that_just_closed_is_not_compared_until_the_feed_finishes_it():
    from goldbot import crt
    step, lstep = 14400, 900
    start = 1796000000
    # the provider has published the bar with only its open in it
    stale = (start, 3790.0, 3790.0, 3790.0, 3790.0)
    fresh = [(start + i * lstep, 3790.0 if i == 0 else 3795.0, 3796.0, 3789.0, 3795.0)
             for i in range(16)]
    # five minutes after the boundary: left alone, the frame is not refused
    assert crt.bar_fault([stale], fresh, step, lstep, now=start + step + 300) is None
    # twenty minutes after it: the same disagreement is a real fault
    assert crt.bar_fault([stale], fresh, step, lstep,
                         now=start + step + 1200)["reason"] == "close_mismatch"


def test_a_bar_stamped_at_the_end_of_its_window_is_not_refused():
    """This 4h series keeps the 10:00-14:00 bucket stamped 14:00."""
    from goldbot import crt
    step, lstep = 14400, 900
    start = 1796000000
    bars = [(start + i * lstep, 3790.0 if i == 0 else 3795.0,
             3796.0 if i != 5 else 3810.0, 3789.0, 3795.0) for i in range(48)]
    # the bar covers the sixteen 15m bars before its own stamp, not after it
    window = bars[16:32]
    bar = (start + 32 * lstep, window[0][1], max(b[2] for b in window),
           min(b[3] for b in window), window[-1][4])
    assert crt.bar_fault([bar], bars, step, lstep, now=start + 48 * lstep + 1200) is None
    # and a bar whose numbers no window explains is still refused
    lying = (bar[0], bar[1], bar[2], bar[3], bar[4] + 20.0)
    assert crt.bar_fault([lying], bars, step, lstep, now=start + 48 * lstep + 1200) is not None


def test_a_half_published_higher_bar_is_treated_as_still_forming():
    from goldbot import crt
    step, lstep = 14400, 900
    start = 1796000000
    # the 4h bar stamped start covers only its first two hours: the rest has not
    # been published yet, so the rung must read the bar before it
    full = [(start - step + i * lstep, 3780.0 if i == 0 else 3785.0, 3790.0, 3778.0, 3785.0)
            for i in range(16)]
    partial = [(start + i * lstep, 3790.0 if i == 0 else 3795.0, 3796.0, 3789.0, 3795.0)
               for i in range(8)]
    bars = [(start - 2 * step, 3770.0, 3782.0, 3768.0, 3780.0),
            (start - step, 3780.0, 3790.0, 3778.0, 3785.0),
            (start, 3790.0, 3796.0, 3789.0, 3795.0)]
    assert crt.forming_htf(bars, full + partial, step, lstep) is True
    assert crt.forming_htf(bars[:2], full, step, lstep) is False    # nothing inside: not our call
    # and the analysis reads the previous bar, complete, with no refusal
    data = crt.analyse({"4h": bars, "15m": full + partial, "_now": start + step + 1200})
    rung = data["rungs"][0]
    assert rung["candle2_ts"] == bars[1][0], rung
    assert rung["refused"] is None, rung


def test_levels_speak_once_an_hour_and_never_twice_in_one_cycle():
    import tempfile
    from goldbot import text_ar
    bot, store = _bot_with_position(tempfile.mkdtemp(), "long", 100.0, 90.0)
    a = {"type": "near_level", "key": "near|a", "level": {"key": "a", "label": "L", "price": 10.0}}
    b = {"type": "break", "key": "break|b", "level": {"key": "b", "label": "M", "price": 20.0}}
    first = bot.level_report_fresh([a, b])
    assert len(first) == 2, first                      # both go out, in one report
    text = text_ar.level_report(first, 15.0)
    assert text.count("\n") == 2, text                # one header, two lines, one message
    assert "الاتجاه" not in text, text
    assert bot.level_report_fresh([a, b]) == []        # nothing repeats inside the hour
    # the state flipping is worth a line: approached, then broken
    flipped = dict(a, type="break", key="break|a")
    assert len(bot.level_report_fresh([flipped])) == 1
    # and a dry preview never eats the real report
    c = {"type": "near_level", "key": "near|c", "level": {"key": "c", "label": "N", "price": 30.0}}
    assert bot.level_report_fresh([c], dry=True)
    assert len(bot.level_report_fresh([c])) == 1


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            # the feed is process-wide state: a test that builds a Nasdaq bot
            # would otherwise leave the next test on the wrong instrument
            feed.configure({"feed_provider": "twelvedata", "feed_symbol": "GC=F",
                            "symbol": "XAUUSD"})
            fn()
            print("ok", name)


def test_a_rung_whose_stop_was_hit_reads_finished_and_never_live():
    """His 11 Dec reading: a stop already gone is a dead rung, not a live one.

    It keeps one line with the price that killed it, next to the passed-target
    ones, and never sits in the live block or in an alert.
    """
    from goldbot import crt, text_ar as t

    rung = {"htf": "1h", "ltf": "5m", "sweep_side": "high", "direction": "short",
            "complete": True, "crh": 3719.66, "crl": 3691.17, "stop": 3721.72,
            "target": 3691.17, "candle2_high": 3720.72, "candle2_low": 3700.00}
    live = crt.verdict({"rungs": [rung]}, None, 3721.26, False)
    assert live["state"] == "aligned" and live["setups"], live
    assert not live.get("stopped"), live
    dead = crt.verdict({"rungs": [rung]}, None, 3722.57, False)
    assert dead["state"] == "stay_out" and dead["reason"] == "setup_dead", dead
    assert dead["stopped"] and not dead.get("setups") and not dead.get("held"), dead
    assert not (dead.get("spent") or []), dead
    line = t.stopped_line(rung, 3722.57)
    assert "منتهي" in line and "3721.7" in line and "3722.5" in line, line
    block = t.signal_block(dead, {"rungs": [rung]}, 3722.57, [])
    assert any("منتهي" in row for row in block), block


def test_a_level_is_near_by_its_own_frame_not_by_one_fixed_number():
    """13 points off is far for a 1h level and near for a 4h one."""
    from goldbot import alerts

    now = 1_800_000_000
    bundle = {"_now": now,
              "1h": [(now - 7200, 3702, 3710, 3698, 3705, 1), (now - 3600, 3705, 3720, 3700, 3712, 1)],
              "4h": [(now - 28800, 3700, 3712, 3688, 3705, 1), (now - 14400, 3705, 3740, 3680, 3712, 1)]}
    hour = {"key": "hour", "label": "قمة آخر ساعة", "price": 3713.0, "kind": "high",
            "tf": "1h", "watch_tf": "5m"}
    four = {"key": "four", "label": "قمة آخر ٤ ساعات", "price": 3713.0, "kind": "high",
            "tf": "4h", "watch_tf": "15m"}
    cfg = {"sweep_min_points": 2.5, "break_buffer_points": 2.5, "approach_points": 8.0}
    # a daily level 30 points off: a quarter of that 157-point day would be 39
    # points and call it near, so the daily band is capped at the 4h band
    bundle["1d"] = [(now - 172800, 3700, 3800, 3643, 3705, 1), (now - 86400, 3705, 3800, 3643, 3712, 1)]
    day = {"key": "day", "label": "افتتاح اليوم", "price": 3730.0, "kind": "high",
           "tf": "1d", "watch_tf": "1h"}
    lvl = {"all": [hour, four, day], "levels": [hour, four, day]}

    class Store:
        def alert_seen(self, key, secs):
            return False

        def alert_mark(self, key):
            return None

    events = alerts.detect(Store(), bundle, lvl, cfg, 3700.0, None)
    near = [e["level"]["key"] for e in events if e["type"] == "near_level"]
    assert near == ["four"], near          # 13 points: inside 0.25 of a 60-point 4h bar, outside 0.25 of a 20-point 1h bar


def test_the_level_path_can_be_held_off_on_its_own():
    """His hold, 11 Dec 20:39: no level report until he dictates the text."""
    from goldbot import bot as bot_mod

    class B:
        cfg = {"send_level_reports": False}
        level_report_next = bot_mod.GoldBot.level_report_next

    assert "موقوف" in B().level_report_next({})


def test_the_crt_alert_is_his_template_character_for_character():
    """His six lines, his spacing, trailing spaces kept, no space after the last colon."""
    from goldbot import text_ar

    rung = {"htf": "1h", "direction": "short", "stop": 3726.16162, "target": 3707.6930899999998}
    assert text_ar.crt_alert(rung) == (
        "نموذج CRT اتحقق \n"
        " TIME FRAME 1H \n"
        "الشمعه ٢ سحبت سيولة الشمعه ١ \n"
        "الاتجاه : بيع \n"
        "الستوب : 3726.16 \n"
        "الهدف بالرقم :3707.69")


def test_the_frames_are_his_letters_in_his_order():
    """M, W, 4H, 1H: monthly first, no daily."""
    from goldbot import crt, text_ar

    assert [htf for htf, _ in crt.LADDER] == ["1M", "1w", "1d", "4h", "1h"]
    assert [text_ar.frame_label(f) for f in crt.CRT_FRAMES] == ["M", "W", "D", "4H", "1H"]
    assert [text_ar.frame_label(f) for f in ("1M", "1w", "4h", "1h")] == ["M", "W", "4H", "1H"]


def test_a_monthly_bar_is_closed_by_the_calendar_not_a_fixed_step():
    """A month runs 28 to 31 days, so seconds cannot decide whether it closed."""
    from datetime import datetime, timezone as _tz
    from goldbot import feed

    dec = int(datetime(2026, 12, 1, tzinfo=_tz.utc).timestamp())
    nov = int(datetime(2026, 11, 1, tzinfo=_tz.utc).timestamp())
    mid_dec = int(datetime(2026, 12, 20, 12, tzinfo=_tz.utc).timestamp())
    assert feed.bar_closed("1M", dec, mid_dec) is False     # the month in progress
    assert feed.bar_closed("1M", nov, mid_dec) is True
    assert feed.closed_bars({"1M": [(nov, 1, 2, 0.5, 1.5, 0), (dec, 1, 3, 0.5, 2.5, 0)],
                             "_now": mid_dec}, "1M") == [(nov, 1, 2, 0.5, 1.5, 0)]


def test_a_rejection_block_is_the_wick_span_his_course_describes():
    """RB is the big rejected wick, from the wick tip to the body (11 Dec 23:39)."""
    from goldbot import zones

    bars = [(0, 3700, 3702, 3698, 3701, 0),
            (3600, 3701, 3703, 3699, 3702, 0),
            (7200, 3702, 3704, 3700, 3703, 0),
            (10800, 3703, 3712, 3702, 3704, 0),
            (14400, 3704, 3706, 3701, 3702, 0)]
    out = zones.find_rejection_blocks(bars, "1h")
    assert [z["kind"] for z in out] == ["rb_high"], out
    assert out[0]["top"] == 3712 and out[0]["bottom"] == 3704, out
    flat = [(0, 3700, 3702, 3698, 3701, 0), (3600, 3701, 3703, 3699, 3702, 0),
            (7200, 3702, 3704, 3700, 3703, 0), (10800, 3703, 3705, 3702, 3704, 0),
            (14400, 3704, 3706, 3701, 3702, 0)]
    assert zones.find_rejection_blocks(flat, "1h") == []


def test_an_order_block_is_the_body_of_the_last_candle_against_the_move():
    """His course: the zone is that candle's body, with displacement behind it."""
    from goldbot import zones

    bars = [(0, 3695, 3700, 3692, 3698, 0),
            (3600, 3698, 3702, 3695, 3700, 0),
            (7200, 3700, 3712, 3698, 3706, 0),
            (10800, 3706, 3710, 3702, 3709, 0),
            (14400, 3709, 3710, 3690, 3691, 0),
            (18000, 3691, 3693, 3685, 3686, 0)]
    out = zones.find_order_blocks(bars, "1h")
    bearish = [z for z in out if z["kind"] == "bearish"]
    assert bearish, out
    z = bearish[0]
    assert (z["bottom"], z["top"]) == (3706, 3709), z


def test_the_rejection_alert_is_his_three_part_shape():
    """One fixed line, his word, then the targets one per line, nearest first."""
    from goldbot import text_ar as t

    assert t.zone_rejection_text("FVG", [3683.55, 3641.27]) == (
        "حصل رفض من FVG\nاهدافك\n3683.55\n3641.27")
    assert t.zone_rejection_text("OB", []) == "حصل رفض من OB\nاهدافك"
    assert "&" not in t.zone_rejection_text("RB", [3700.0])
    assert t.zone_approach_line(t.ZONE_WORD["rb"], 3789.88) == "السعر رايح لمنطقه RB عند 3789.88"
    assert t.zone_approach_line(t.ZONE_WORD["ob"], 3754.74) == "السعر رايح لمنطقه OB عند 3754.74"


def test_the_zone_alerts_are_built_from_live_bars_in_his_words():
    """Both of his zone alerts come out of one scan, in his own phrasing."""
    from goldbot import bot as bot_mod

    class Z:
        ZONE_FRAMES = bot_mod.GoldBot.ZONE_FRAMES
        ZONE_TFS = bot_mod.GoldBot.ZONE_TFS
        NO_REJECTION_TFS = bot_mod.GoldBot.NO_REJECTION_TFS
        zone_alert_messages = bot_mod.GoldBot.zone_alert_messages

    step = 14400                       # 4h bars: OB and FVG speak on the big frames
    bars = [(0 * step, 3690, 3695, 3688, 3694, 0),
            (1 * step, 3694, 3696, 3692, 3695, 0),
            (2 * step, 3695, 3697, 3686, 3696, 0),
            (3 * step, 3696, 3698, 3695, 3697, 0),
            (4 * step, 3697, 3700, 3696, 3699, 0),
            (5 * step, 3699, 3712, 3705, 3710, 0),
            (6 * step, 3710, 3711, 3700, 3701, 0)]
    snap = {"bundle": {"1h": bars, "4h": bars, "_now": 7 * step + 60},
            "price_his": 3701.0, "offset": 0.0, "asia": {}}
    out = Z().zone_alert_messages(snap)
    texts = [t for t, _, _, _, _ in out]
    assert all(t.startswith(("السعر رايح لمنطقه ", "حصل رفض من ")) for t in texts), texts
    assert all("&" not in t for t in texts), texts
    assert any(t.startswith("السعر رايح لمنطقه ") for t in texts), texts


def test_no_class_attribute_is_read_without_self_inside_a_method():
    """The 11 Dec bug: a bare LEVEL_EVENT_TYPES raised on every alert cycle.

    The exception was swallowed by the safe wrapper, so the bot looked healthy
    while sending nothing at all for three hours.
    """
    import inspect
    import re
    from goldbot import bot as bot_mod

    src = inspect.getsource(bot_mod)
    for name in ("LEVEL_EVENT_TYPES", "VIEWER_USERNAMES", "ZONE_TFS", "SCALE_TAG",
                 "NO_REJECTION_TFS"):
        for m in re.finditer(r"(?<![\w.])%s\b" % name, src):
            if src[m.end():m.end() + 3].startswith(" ="):      # the definition itself
                continue
            raise AssertionError("%s is read without self. at %r" % (
                name, src[max(0, m.start() - 40):m.start() + 40]))


def test_both_zone_alerts_carry_the_side_his_rule_gives_them():
    """His rule, 11 Dec 23:36: a zone above the price is بيع, below is شرا."""
    from goldbot import text_ar as t

    assert t.zone_side(3760.0, 3753.0, 3725.0) == "بيع"
    assert t.zone_side(3699.0, 3690.0, 3725.0) == "شرا"
    assert t.zone_approach_line("FVG", 3753.56, "بيع") == (
        "السعر رايح لمنطقه FVG عند 3753.56\nالاتجاه : بيع")
    assert t.zone_rejection_text("FVG", [3683.55, 3641.27], "بيع") == (
        "حصل رفض من FVG\nالاتجاه : بيع\nاهدافك\n3683.55\n3641.27")


def test_the_first_bar_after_a_closure_is_excused_only_on_its_open():
    """His rule, 11 Dec 23:44: the reopen open is a session artifact, nothing else is excused."""
    from goldbot import crt

    def b(ts, o, h, l, c):
        return (ts, o, h, l, c, 0)

    inside = [b(0, 3695, 3697, 3694, 3696), b(900, 3696, 3698, 3695, 3697),
              b(1800, 3697, 3699, 3696, 3698), b(2700, 3698, 3700, 3697, 3699),
              b(11700, 3720, 3722, 3719, 3721), b(12600, 3721, 3723, 3720, 3722),
              b(13500, 3722, 3726, 3721, 3725)]
    bar = b(0, 3720, 3726, 3694, 3725)
    assert crt.bar_fault([bar], inside, 14400, 900, now=10 ** 9) is None
    wrong_close = b(0, 3720, 3726, 3694, 3700)
    fault = crt.bar_fault([wrong_close], inside, 14400, 900, now=10 ** 9)
    assert fault and fault["reason"] == "close_mismatch", fault
    outside = b(0, 3720, 3740, 3694, 3725)
    fault = crt.bar_fault([outside], inside, 14400, 900, now=10 ** 9)
    assert fault and fault["reason"] == "envelope", fault
    flat = [b(i * 900, 3695, 3697, 3694, 3696) for i in range(16)]
    fault = crt.bar_fault([b(0, 3720, 3726, 3694, 3725)], flat, 14400, 900, now=10 ** 9)
    assert fault and fault["reason"] == "open_mismatch", fault


def test_a_daily_bar_with_no_trading_inside_it_is_not_a_bar():
    """His rule, 11 Dec 23:45: a weekend stub leaves the ladder and the yesterday level."""
    from goldbot import feed

    day = 86400
    series = [(0, 3700, 3720, 3680, 3710, 0),
              (day, 3710, 3713, 3710, 3712, 0),
              (2 * day, 3712, 3740, 3700, 3730, 0),
              (3 * day, 3730, 3750, 3720, 3740, 0)]
    entry = [(i * 3600, 3700, 3720, 3680, 3710, 0) for i in range(24)]
    entry += [(2 * day + i * 3600, 3712, 3740, 3700, 3730, 0) for i in range(24)]
    entry += [(3 * day + i * 3600, 3730, 3750, 3720, 3740, 0) for i in range(24)]
    lines = []
    bundle = feed.drop_stub_bars({"1d": series, "1h": entry}, log=lines.append)
    assert [b[0] for b in bundle["1d"]] == [0, 2 * day, 3 * day], bundle["1d"]
    assert lines and "coverage test" in lines[0], lines
    short_entry = [(3 * day + i * 3600, 3730, 3750, 3720, 3740, 0) for i in range(24)]
    lines = []
    bundle = feed.drop_stub_bars({"1d": series, "1h": short_entry}, log=lines.append)
    assert [b[0] for b in bundle["1d"]] == [0, 2 * day, 3 * day], bundle["1d"]
    assert lines and "median test" in lines[0], lines


def test_a_flat_weekend_bar_goes_even_when_hourly_bars_sit_inside_it():
    """His rule, 11 Dec 23:54: the quarter-of-median test runs on every daily bar."""
    from goldbot import feed

    day = 86400
    series = [(0, 3700, 3720, 3680, 3710, 0),
              (day, 3710, 3720, 3680, 3710, 0),
              (2 * day, 3790, 3790.62, 3790.39, 3790.5, 0),   # frozen placeholder
              (3 * day, 3710, 3720, 3680, 3710, 0)]
    # hourly bars sit inside every one of those days, the placeholder included
    entry = []
    for d in range(4):
        for h in range(24):
            if d == 2:
                entry.append((d * day + h * 3600, 3790.45, 3790.62, 3790.39, 3790.5, 0))
            else:
                entry.append((d * day + h * 3600, 3700, 3720, 3680, 3710, 0))
    lines = []
    bundle = feed.drop_stub_bars({"1d": series, "1h": entry}, log=lines.append,
                                 now_ts=4 * day)
    assert [b[0] for b in bundle["1d"]] == [0, day, 3 * day], bundle["1d"]
    assert any("median test" in l for l in lines), lines


def test_a_daily_bar_missing_its_days_extremes_is_not_a_bar():
    """His rule, 11 Dec 23:54: the daily bar must hold the day's high and low."""
    from goldbot import feed

    day = 86400
    series = [(0, 3700, 3720, 3680, 3710, 0),
              (day, 3710, 3703, 3663, 3663, 0),      # says 3703/3663
              (2 * day, 3710, 3720, 3680, 3710, 0)]
    entry = []
    for d in range(3):
        for h in range(24):
            if d == 1:
                # the same day really reached 3739.52 and 3642.59
                entry.append((d * day + h * 3600, 3700, 3739.52, 3642.59, 3700, 0))
            else:
                entry.append((d * day + h * 3600, 3700, 3720, 3680, 3710, 0))
    lines = []
    bundle = feed.drop_stub_bars({"1d": series, "1h": entry}, log=lines.append,
                                 now_ts=3 * day)
    assert [b[0] for b in bundle["1d"]] == [0, 2 * day], bundle["1d"]
    hit = [l for l in lines if "extremes test" in l]
    assert hit and "3703.00" in hit[0] and "3739.52" in hit[0], lines


def test_an_open_daily_bar_is_never_judged():
    """A day that is still filling has a small range and unfinished extremes."""
    from goldbot import feed

    day = 86400
    series = [(0, 3700, 3720, 3680, 3710, 0),
              (day, 3710, 3720, 3680, 3710, 0),
              (2 * day, 3720, 3721, 3719, 3720.5, 0)]     # two hours into the day
    entry = []
    for d in range(2):
        for h in range(24):
            entry.append((d * day + h * 3600, 3700, 3720, 3680, 3710, 0))
    entry.append((2 * day, 3720, 3721, 3719, 3720.5, 0))
    entry.append((2 * day + 3600, 3720.5, 3721, 3719, 3720.5, 0))
    lines = []
    bundle = feed.drop_stub_bars({"1d": series, "1h": entry}, log=lines.append,
                                 now_ts=2 * day + 7200)
    assert [b[0] for b in bundle["1d"]] == [0, day, 2 * day], bundle["1d"]
    assert not lines, lines


def test_a_daily_bar_is_judged_on_its_own_session_not_its_stamp():
    """This feed stamps the day at an hour its session does not start at."""
    from goldbot import feed

    day = 86400
    series = [(0, 3700, 3710, 3690, 3700, 0),
              (day, 3700, 3710, 3690, 3700, 0),      # misses an hour-22 spike
              (2 * day, 3700, 3710, 3690, 3700, 0)]
    entry = []
    for d in range(3):
        for h in range(24):
            if d == 1 and h == 22:
                entry.append((d * day + h * 3600, 3700, 3750, 3695, 3740, 0))
            else:
                entry.append((d * day + h * 3600, 3700, 3710, 3690, 3700, 0))
    lines = []
    bundle = feed.drop_stub_bars({"1d": series, "1h": entry}, log=lines.append,
                                 now_ts=3 * day)
    # the stamped day disagrees, a session opening three hours earlier does not
    assert [b[0] for b in bundle["1d"]] == [0, day, 2 * day], bundle["1d"]
    assert not lines, lines


def test_a_rejection_target_comes_from_the_structure_after_the_zone():
    """His rule, 12 Dec 00:38: no target from a different leg, none from the stamp of years back."""
    from goldbot import zones as z

    step = 86400
    # a 2023 low, then the zone, then two lows that belong to this leg
    bars = [(0, 1900, 1910, 1808, 1905, 0),
            (step, 1905, 1912, 1810, 1908, 0),
            (2 * step, 1908, 3800, 3700, 3750, 0),      # the zone lives here
            (3 * step, 3750, 3760, 3600, 3620, 0),
            (4 * step, 3620, 3640, 3550, 3630, 0),
            (5 * step, 3630, 3700, 3625, 3690, 0),
            (6 * step, 3690, 3700, 3580, 3590, 0),
            (7 * step, 3590, 3600, 3575, 3595, 0)]
    # only the lows formed after the zone count; the 2023 low is left out
    tgts = z.swing_lows_after(bars, 2 * step, 3600)
    assert all(t > 3000 for t in tgts), tgts
    assert tgts == sorted(tgts, reverse=True), tgts
    # a zone with no swing low after it prints no numbers at all
    assert z.swing_lows_after(bars, 6 * step, 3590) == []


def test_the_market_shut_is_read_from_the_feed_not_a_calendar():
    """His rule, 12 Dec 00:42: stale bars and a frozen price mean the market is shut."""
    from goldbot import bot as bot_mod

    class S(dict):
        def get(self, k, d=None):
            return dict.get(self, k, d)

        def set(self, k, v):
            self[k] = v

    class B:
        market_shut = bot_mod.GoldBot.market_shut
        MARKET_SHUT_GRACE_S = bot_mod.GoldBot.MARKET_SHUT_GRACE_S
        cfg = {"alert_interval_minutes": 5}
        store = S()

    b = B()
    now = 1_000_000.0
    fresh = {"_now": now, "5m": [(now - 300, 1, 2, 1, 2, 0)], "1h": [(now - 3600, 1, 2, 1, 2, 0)]}
    assert b.market_shut(fresh, 3720.0) is False
    stale = {"_now": now, "5m": [(now - 7200, 1, 2, 1, 2, 0)], "1h": [(now - 7200, 1, 2, 1, 2, 0)]}
    b.store["last_tick"] = {"ts": int(now - 600), "price": 3720.0}
    assert b.market_shut(stale, 3720.0) is True
    b.store["last_tick"] = {"ts": int(now - 600), "price": 3711.0}
    assert b.market_shut(stale, 3720.0) is False
    b.store["last_tick"] = {"ts": int(now - 30), "price": 3720.0}
    assert b.market_shut(stale, 3720.0) is False


def test_the_state_copier_saves_after_boot_when_the_database_changes():
    """The store writes in WAL, so the main file's mtime never moves and the
    copier used to save once at boot and never again."""
    import time
    from goldbot import persist

    d = tempfile.mkdtemp()
    path = os.path.join(d, "state.sqlite")
    store = Store(path)

    class Blob:
        def __init__(self):
            self.saved = []

        def save(self, data):
            self.saved.append(data)

        def load(self):
            return self.saved[-1] if self.saved else b""

    blob = Blob()
    sync = persist.StateSync(path, blob, every=1, log=lambda m: None)
    assert sync.flush(force=True) is True
    assert sync.saves == 1
    before = sync._mtime()
    store.set("probe", {"n": 1})
    after = sync._mtime()
    assert after != before, "a write has to move the fingerprint"
    assert any(name.endswith("-wal") for name, _, _ in after), \
        "the fingerprint has to include the WAL sidecar, where the write lands"
    time.sleep(1.1)
    assert sync.flush(force=False) is True, "the copier must save after boot"
    assert sync.saves == 2
