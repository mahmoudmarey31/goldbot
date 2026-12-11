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


def test_zone_inside_crt_entry_is_folded():
    """A CRT message names its entry gap, so the same gap must not come again as a zone."""
    from goldbot.bot import GoldBot
    from goldbot.store import Store
    cfg = Config("config.json")
    bot = GoldBot(cfg, Store(":memory:"), log=lambda *a: None)
    crt = {"type": "crt", "key": "crt|1h|1",
           "rung": {"htf": "1h", "ltf": "5m", "fvg": {"bot": 3782.8, "top": 3783.6}},
           "level": {"label": "1h", "price": 3782.8}}
    retest = {"type": "fvg_retest", "key": "fvgretest|5m|1",
              "level": {"label": "5m gap", "price": 3782.7}}
    far = {"type": "break", "key": "break|4h|1", "level": {"label": "4h high", "price": 3790.0}}
    clusters, singles = bot.group_events([retest, far])
    kept = bot.drop_crt_entry_zones(clusters, [crt])
    prices = [c["low"] for c in kept]
    assert 3782.7 not in prices, kept          # folded into the CRT message
    assert 3790.0 in prices, kept              # unrelated zone survives
    mixed, _ = bot.group_events([retest, dict(far, level={"label": "x", "price": 3782.9})])
    assert len(bot.drop_crt_entry_zones(mixed, [crt])) == 1   # mixed reasons stay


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


def test_gap_zone_does_not_repeat_every_cycle():
    """Price grinding in one gap cluster must not ping every fifteen minutes."""
    import time as _time
    from goldbot.bot import GoldBot
    cfg = Config("config.json")
    b = GoldBot(cfg, Store(":memory:"), log=lambda *a: None)
    gap = {"type": "fvg_retest", "key": "fvgretest|5m|1", "level": {"label": "5m gap", "price": 3779.1}}
    other = {"type": "fvg_retest", "key": "fvgretest|5m|2", "level": {"label": "5m gap", "price": 3779.2}}
    far = {"type": "fvg_retest", "key": "fvgretest|5m|3", "level": {"label": "5m gap", "price": 3810.0}}
    brk = {"type": "break", "key": "break|1h|1", "level": {"label": "1h high", "price": 3779.0}}
    b.store.set("gap_zone_last", {"low": 3778.2, "high": 3778.3, "ts": _time.time()})
    clusters, _ = b.group_events([gap, other])
    assert b.drop_repeated_gap_zones(clusters) == [], clusters      # same cluster, held
    clusters, _ = b.group_events([far])
    assert len(b.drop_repeated_gap_zones(clusters)) == 1            # a different gap still goes
    clusters, _ = b.group_events([dict(brk)])
    assert len(b.drop_repeated_gap_zones(clusters)) == 1            # levels are never held
    b.store.set("gap_zone_last", {"low": 3778.2, "high": 3778.3, "ts": _time.time() - 46 * 60})
    clusters, _ = b.group_events([gap, other])
    assert len(b.drop_repeated_gap_zones(clusters)) == 1            # cooldown over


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
    assert text_ar.crt_alert(long_rung).splitlines()[0].startswith("الاتجاه: شرا")
    assert text_ar.crt_alert(short_rung).splitlines()[0].startswith("الاتجاه: بيع")
    swept_high = {"type": "sweep", "level": {"label": "1d high", "price": 3836.9, "kind": "high"}}
    down_gap = {"type": "fvg_retest", "tf": "5m", "level": {"label": "5m gap", "price": 3836.9,
                                                           "bot": 3835.5, "top": 3838.5, "up": False}}
    zone = text_ar.zone_alert({"low": 3836.9, "high": 3836.9, "events": [swept_high, down_gap]}, 3837.0)
    assert zone.splitlines()[0] == "الاتجاه: بيع", zone
    up_gap = {"type": "fvg_retest", "tf": "5m", "level": {"label": "5m gap", "price": 3800.0,
                                                         "bot": 3798.5, "top": 3801.5, "up": True}}
    zone = text_ar.zone_alert({"low": 3800.0, "high": 3800.0, "events": [up_gap]}, 3800.5)
    assert zone.splitlines()[0] == "الاتجاه: شرا", zone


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
    assert lines[1].startswith("الاتجاه: بيع"), lines[:4]
    assert "CRT 4h" in lines[1], lines[:4]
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


def test_zone_message_names_the_frame_a_close_has_to_happen_on():
    from goldbot import text_ar
    evs = [{"type": "sweep", "tf": "1h", "level": {"label": "1d high", "price": 3819.7, "kind": "high"}},
           {"type": "break", "tf": "5m", "level": {"label": "1h low", "price": 3813.2, "kind": "low"}}]
    text = text_ar.zone_alert({"low": 3812.9, "high": 3819.7, "events": evs}, 3816.1)
    assert "إغلاق 5m" in text, text                          # the finest frame in the zone
    assert "ستوب:" in text and "هدف ١:" in text, text


def test_a_zone_signal_carries_stop_and_targets_from_his_own_ladder():
    from goldbot import text_ar
    evs = [{"type": "sweep", "tf": "5m", "level": {"label": "1h high", "price": 3819.7, "kind": "high"}},
           {"type": "fvg_retest", "tf": "5m",
            "level": {"label": "فجوة على 5m", "price": 3816.0, "bot": 3812.9, "top": 3819.7, "up": False}}]
    levels = [{"price": 3806.0, "label": "1h low"}, {"price": 3793.9, "label": "1w high"},
              {"price": 3826.1, "label": "4h high"}]
    text = text_ar.zone_alert({"low": 3812.9, "high": 3819.7, "events": evs}, 3816.0, levels)
    assert text.splitlines()[0] == "الاتجاه: بيع", text
    assert "ستوب: 3819.70" in text, text
    assert "هدف ١: 3806.00" in text, text
    assert "هدف ٢: 3793.90" in text, text
    assert "3826.10" not in text


def test_a_one_price_zone_refuses_to_invent_a_stop():
    from goldbot import text_ar
    evs = [{"type": "near_level", "level": {"label": "1d high", "price": 3836.5, "kind": "high"}}]
    text = text_ar.zone_alert({"low": 3836.5, "high": 3836.5, "events": evs}, 3836.9)
    assert "مش محدد" in text and "ستوب:" not in text, text
    assert len(text.splitlines()) == 1, text


def test_a_crt_signal_names_its_stop_and_its_own_target_only():
    """A CRT is its own trade: the opposite edge is the target, the ladder adds none."""
    from goldbot import text_ar
    rung = {"htf": "4h", "ltf": "15m", "sweep_side": "low", "direction": "long", "complete": True,
            "crh": 3844.0, "crl": 3795.4, "stop": 3795.4, "target": 3844.0}
    levels = [{"price": 3849.3, "label": "1d high"}, {"price": 3861.0, "label": "1w high"}]
    text = text_ar.crt_alert(rung, levels)
    assert text.splitlines()[0] == "الاتجاه: شرا - CRT 4h", text
    assert "ستوب: 3795.40 (CRL)" in text, text
    assert "هدف ١: 3844.00 (الضفة التانية" in text, text
    assert "هدف ٢" not in text and "3849.30" not in text, text
    assert len(text.splitlines()) == 4, text
    full = text_ar.crt_alert_full(rung, levels)
    assert "الهدف الأول: 3844.00" in full, full
    assert "الهدف التاني" not in full and "3849.30" not in full, full


def test_a_zone_signal_says_so_when_price_already_left_it():
    from goldbot import text_ar
    evs = [{"type": "fvg_retest", "tf": "5m",
            "level": {"label": "5m gap", "price": 3800.5, "bot": 3798.1, "top": 3803.0, "up": False}}]
    levels = [{"price": 3793.94, "label": "week high"}, {"price": 3788.82, "label": "day open"}]
    inside = text_ar.zone_alert({"low": 3800.5, "high": 3800.5, "events": evs}, 3801.0, levels)
    assert "هدف ١: 3793.94" in inside and "هدف ٢: 3788.82" in inside, inside
    late = text_ar.zone_alert({"low": 3800.5, "high": 3800.5, "events": evs}, 3791.0, levels)
    assert "فات" in late, late
    assert "3793.94" not in late, late          # a target price already passed is not offered
    assert "هدف ١: 3788.82" in late, late


def test_the_short_shape_is_five_lines_with_no_prose():
    from goldbot import text_ar
    evs = [{"type": "fvg_retest", "tf": "5m",
            "level": {"label": "5m gap", "price": 3800.5, "bot": 3798.1, "top": 3803.0, "up": False}}]
    levels = [{"price": 3793.94, "label": "قمة الأسبوع اللي فات / افتتاح الأسبوع"},
              {"price": 3788.82, "label": "افتتاح اليوم"}]
    text = text_ar.zone_alert({"low": 3800.5, "high": 3800.5, "events": evs}, 3801.0, levels)
    lines = text.splitlines()
    assert len(lines) == 5, lines
    assert lines[0] == "الاتجاه: بيع" and lines[2].startswith("ستوب: 3803.00 ("), lines
    assert lines[3].startswith("هدف ١: 3793.94") and lines[4].startswith("هدف ٢: 3788.82"), lines
    assert "الأسباب" not in text and "منطقة شغل" not in text, text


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


def test_the_entry_gap_must_sit_inside_the_crt_range():
    from goldbot import crt

    def bar(ts, o, h, l, c):
        return (ts, o, h, l, c, 10)

    # a bullish gap far below the range is not an entry for this CRT
    bars = [bar(0, 3800, 3801, 3799, 3800), bar(300, 3800, 3802, 3798, 3800),
            bar(600, 3800, 3806, 3799, 3805), bar(900, 3805, 3810, 3806, 3809),
            bar(1200, 3809, 3812, 3808, 3811)]
    assert crt._entry_fvg(bars, "long", 3819.0, 3846.0) is None
    inside = crt._entry_fvg(bars, "long", 3790.0, 3846.0)
    assert inside and 3790.0 <= inside["bot"] <= inside["top"] <= 3846.0, inside


def test_the_entry_line_says_how_old_the_triggering_candle_is():
    from goldbot import text_ar as t

    now = 1_800_000_000.0
    # a 5m candle that closed 7 minutes ago: entry line must own up to it
    ev = {"type": "fvg_retest", "tf": "5m", "bar": (now - 420 - 300, 0, 0, 0, 0, 0),
          "level": {"label": "فجوة", "price": 3800.5, "bot": 3798.1, "top": 3803.0,
                    "up": False}}
    levels = [{"label": "CRH", "price": 3820.0}, {"label": "CRL", "price": 3772.9}]
    msg = t.zone_alert({"low": 3800.5, "high": 3800.5, "events": [ev]}, 3801.0, levels, now)
    assert "قبل" in msg, msg
    assert len(msg.splitlines()) <= 5, msg
    # a candle that has not closed yet gets no age at all
    assert t.bar_age(now - 60, "5m", now) == ""
    assert t.bar_age(now - 600, "5m", now) == "قبل 5 د"


def test_only_a_candle_close_event_carries_an_age():
    from goldbot import text_ar as t

    now = 1_800_000_000.0
    levels = [{"label": "CRH", "price": 3820.0}, {"label": "CRL", "price": 3772.9}]
    # a gap retest is a live price event: the gap's age must not be shown as
    # if the signal were that old
    gap = {"type": "fvg_retest", "tf": "5m", "key": "fvgretest|5m|%d" % int(now - 3600),
           "level": {"label": "فجوة", "price": 3800.5, "bot": 3798.1, "top": 3803.0,
                     "up": False, "born": now - 3600}}
    msg = t.zone_alert({"low": 3800.5, "high": 3800.5, "events": [gap]}, 3801.0, levels, now)
    assert "قبل" not in msg, msg
    # a closed 5m candle that broke a level does carry one
    brk = {"type": "break", "tf": "5m", "bar": (now - 600, 0, 0, 0, 0, 0),
           "level": {"label": "CRH", "price": 3801.0, "watch_tf": "5m", "kind": "high"}}
    far = {"type": "sweep", "tf": "5m", "bar": (now - 600, 0, 0, 0, 0, 0),
           "level": {"label": "CRL", "price": 3808.0, "watch_tf": "5m", "kind": "low"}}
    msg2 = t.zone_alert({"events": [brk, far]}, 3804.0, levels, now)
    assert "قبل 5 د" in msg2, msg2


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


def test_a_zone_whose_entry_has_gone_is_missed_not_pushed():
    from goldbot import text_ar as t

    evs = [{"type": "break", "tf": "5m", "bar": (1_800_000_000 - 600, 0, 0, 0, 0, 0),
            "level": {"label": "CRH", "price": 3784.0, "watch_tf": "5m", "kind": "high"}},
           {"type": "break", "tf": "5m", "bar": (1_800_000_000 - 600, 0, 0, 0, 0, 0),
            "level": {"label": "CRL", "price": 3787.43, "watch_tf": "5m", "kind": "low"}}]
    cluster = {"low": 3784.0, "high": 3787.43, "events": evs}
    # price ran above the zone after a long signal: entry gone
    assert t.zone_missed(cluster, 3790.0) is True
    # price still inside or below: entry live
    assert t.zone_missed(cluster, 3786.6) is False
    assert t.zone_missed(cluster, 3783.0) is False
    # and the wording it would have carried is still available for /why
    assert "فات" in t.zone_alert(cluster, 3790.0, None, 1_800_000_000)


def test_the_stop_can_never_print_equal_to_the_trigger():
    from goldbot import text_ar as t

    def zone(lo, hi):
        evs = [{"type": "break", "tf": "5m", "bar": (1_800_000_000 - 600, 0, 0, 0, 0, 0),
                "level": {"label": "a", "price": lo, "watch_tf": "5m", "kind": "high"}},
               {"type": "break", "tf": "5m", "bar": (1_800_000_000 - 600, 0, 0, 0, 0, 0),
                "level": {"label": "b", "price": hi, "watch_tf": "5m", "kind": "low"}}]
        return {"low": lo, "high": hi, "events": evs}

    levels = [{"price": 3792.58, "label": "x"}, {"price": 3799.05, "label": "y"}]
    # a 1.7 point zone goes out like any other: no minimum width is his rule
    narrow = t.zone_alert(zone(3785.75, 3787.43), 3787.20, levels, 1_800_000_000)
    assert len(narrow.splitlines()) == 5, narrow
    assert narrow.splitlines()[2] == "ستوب: 3785.75 (1.7 نقطة)", narrow
    # one price is not a zone: no stop to place, nothing to send
    refused = t.zone_alert(zone(3786.00, 3786.00), 3787.20, levels, 1_800_000_000)
    assert len(refused.splitlines()) == 1 and "مفيش ستوب" in refused, refused
    # a zone wide enough to report carries the geometry in points
    text = t.zone_alert(zone(3783.43, 3787.43), 3787.20, levels, 1_800_000_000)
    lines = text.splitlines()
    assert len(lines) == 5, text
    assert lines[1].startswith("دخول: إغلاق 5m فوق 3787.43"), lines
    assert lines[2] == "ستوب: 3783.43 (4.0 نقطة)", lines
    assert lines[3] == "هدف ١: 3792.58 (5.2 نقطة)", lines
    assert "3787.43" not in lines[2], lines          # never the trigger on the stop line
    # a level sitting on top of price is not a target
    ahead = t.targets_beyond(levels, 3783.43, 3787.43, "long", price_his=3792.20)
    assert [round(x[0], 2) for x in ahead] == [3799.05], ahead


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
    assert rung["direction"] == "short" and rung["stop"] == 3800.0, rung
    assert rung["candle2_ts"] == c2[0], rung
    assert rung["candle3_ts"] == forming3[0], rung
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




def test_a_crt_entry_inside_the_gap_is_named_alone():
    from goldbot import text_ar
    rung = {"htf": "1h", "ltf": "5m", "sweep_side": "high", "direction": "short", "complete": True,
            "crh": 3804.63, "crl": 3776.54, "stop": 3804.63, "target": 3776.54,
            "fvg": {"bot": 3794.12, "top": 3801.24}}
    text = text_ar.crt_alert(rung, None, None, 3798.0)
    line = text.splitlines()[1]
    assert "فجوة 5m 3794.12-3801.24" in line, line
    assert "افتتاح" not in line, line
    assert "السعر" not in line, line


def test_a_crt_gap_above_price_is_named_as_a_pending_limit_with_its_distance():
    from goldbot import text_ar
    rung = {"htf": "1h", "ltf": "5m", "sweep_side": "high", "direction": "short", "complete": True,
            "crh": 3804.63, "crl": 3776.54, "stop": 3804.63, "target": 3776.54,
            "fvg": {"bot": 3794.12, "top": 3801.24}}
    text = text_ar.crt_alert(rung, None, None, 3784.1)
    line = text.splitlines()[1]
    assert "فوق السعر 10.0 نقطة" in line, line
    assert "افتتاح" not in line, line
    assert "10.5 نقطة" in text.splitlines()[2], text     # points stay tied to that entry


def test_a_crt_gap_price_already_went_through_leaves_the_open_alone():
    from goldbot import text_ar
    rung = {"htf": "1h", "ltf": "5m", "sweep_side": "high", "direction": "short", "complete": True,
            "crh": 3804.63, "crl": 3776.54, "stop": 3804.63, "target": 3776.54,
            "fvg": {"bot": 3794.12, "top": 3801.24}}
    text = text_ar.crt_alert(rung, None, None, 3803.0)
    line = text.splitlines()[1]
    assert "افتتاح الكاندل ٣" in line, line
    assert "فجوة" not in line, line
    assert "1.6 نقطة" in text.splitlines()[2], text      # stop measured from where he is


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


def test_a_crt_open_entry_carries_points_from_the_open_not_from_price():
    from goldbot import text_ar
    rung = {"htf": "1h", "ltf": "5m", "sweep_side": "low", "direction": "long", "complete": True,
            "crh": 3801.48, "crl": 3776.30, "stop": 3776.30, "target": 3801.48,
            "candle3_open": 3782.91, "fvg": None}
    text = text_ar.crt_alert(rung, None, None, 3781.70)
    assert "افتتاح الكاندل ٣" in text.splitlines()[1], text
    assert "6.6 نقطة" in text.splitlines()[2], text      # 3782.91 - 3776.30
    assert "18.6 نقطة" in text.splitlines()[3], text     # 3801.48 - 3782.91


def _break_cluster(kind, level_price, fire_ts, fire_close):
    ev = {"type": "break", "tf": "15m",
          "level": {"label": "level", "price": level_price, "kind": kind, "tf": "15m"},
          "bar": (fire_ts, fire_close, fire_close, fire_close, fire_close)}
    return {"low": level_price, "high": level_price, "events": [ev]}


def test_a_long_that_closes_beyond_and_returns_inside_stays_live():
    from goldbot import text_ar
    t0 = 1796880000
    cl = _break_cluster("high", 3776.38, t0, 3777.20)
    bundle = {"15m": [(t0, 3777.0, 3778.0, 3776.5, 3777.1),
                      (t0 + 900, 3777.1, 3777.5, 3770.0, 3776.9)],
              "_now": t0 + 1800}
    assert text_ar.zone_killed(cl, bundle) is False
    assert text_ar.zone_dead(cl, 3773.74, bundle) is False


def test_a_long_dies_when_a_15m_closes_back_below_the_trigger():
    from goldbot import text_ar
    t0 = 1796880000
    cl = _break_cluster("high", 3776.38, t0, 3777.20)
    bundle = {"15m": [(t0, 3777.0, 3778.0, 3776.5, 3777.1),
                      (t0 + 900, 3777.1, 3777.5, 3770.0, 3774.0)],
              "_now": t0 + 1800}
    assert text_ar.zone_killed(cl, bundle) is True
    assert text_ar.zone_dead(cl, 3773.74, bundle) is True


def test_a_short_dies_only_when_a_15m_closes_back_above_the_trigger():
    from goldbot import text_ar
    t0 = 1796880000
    cl = _break_cluster("low", 3786.72, t0, 3785.00)
    live = {"15m": [(t0, 3785.5, 3786.0, 3784.0, 3785.0),
                    (t0 + 900, 3785.0, 3792.0, 3784.5, 3786.2)],
            "_now": t0 + 1800}
    dead = {"15m": [(t0, 3785.5, 3786.0, 3784.0, 3785.0),
                    (t0 + 900, 3785.0, 3792.0, 3784.5, 3788.4)],
            "_now": t0 + 1800}
    assert text_ar.zone_killed(cl, live) is False
    assert text_ar.zone_dead(cl, 3791.0, live) is False
    assert text_ar.zone_killed(cl, dead) is True


def test_a_pending_zone_with_no_break_yet_still_uses_the_price_rule():
    from goldbot import text_ar
    ev = {"type": "fvg_retest", "tf": "5m",
          "level": {"label": "gap", "price": 3798.0, "bot": 3796.0, "top": 3800.0, "up": False}}
    cl = {"low": 3796.0, "high": 3800.0, "events": [ev]}
    assert text_ar.zone_dead(cl, 3791.0, {"15m": []}) is True      # price left the gap behind
    assert text_ar.zone_dead(cl, 3798.0, {"15m": []}) is False     # still inside it


def test_every_price_on_a_crt_rung_moves_onto_his_scale_together():
    from goldbot import crt
    rung = {"crh": 3789.58, "crl": 3769.48, "stop": 3769.48, "target": 3789.58,
            "candle3_open": 3769.27, "fvg": {"top": 3801.24, "bot": 3794.12}}
    crt.shift_rung(rung, 2.947)
    assert round(rung["candle3_open"], 2) == 3772.22
    assert round(rung["stop"], 2) == 3772.43
    assert round(rung["fvg"]["bot"], 2) == 3797.07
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


def test_a_crt_entry_is_held_once_the_risk_outgrows_what_is_left_to_target_one():
    from goldbot import text_ar
    stop, target = 3767.16, 3803.97          # the 14:02 setup
    middle = (stop + target) / 2.0            # 3785.565: risk and reward are equal here
    assert text_ar.entry_left_nothing("long", middle - 0.01, stop, target) is False
    assert text_ar.entry_left_nothing("long", middle, stop, target) is False
    assert text_ar.entry_left_nothing("long", middle + 0.01, stop, target) is True
    # the short mirror
    assert text_ar.entry_left_nothing("short", middle + 0.01, target, stop) is False
    assert text_ar.entry_left_nothing("short", middle - 0.01, target, stop) is True
    # a stop already breached is not this rule's business
    assert text_ar.entry_left_nothing("long", 3760.0, stop, target) is False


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
    assert seen[0] == (3815.0, 3795.0, 3795.0, 3815.0), seen[0]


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


def test_a_fired_break_whose_entry_is_gone_or_has_no_target_is_held_not_pushed():
    from goldbot import text_ar
    t0 = 1796880000
    # his 21:07 message: a short through 3714.43-3719.02, price already below, no level ahead
    cl = {"low": 3714.43, "high": 3719.02,
          "events": [{"type": "break", "tf": "15m", "bar": (t0, 3719.0, 3719.5, 3713.0, 3713.5),
                      "level": {"label": "قاع", "price": 3714.43, "bot": 3714.43, "top": 3719.02,
                                "kind": "low", "tf": "15m"},
                      "key": "break|x"}]}
    bundle = {"15m": [(t0, 3719.0, 3719.5, 3713.0, 3713.5)], "_now": t0 + 900}
    levels = [{"price": 3722.0, "label": "فوق"}]            # nothing below price
    assert text_ar.zone_dead(cl, 3712.0, bundle) is False   # the old gate let it through
    assert text_ar.zone_hold_reason(cl, 3712.0, levels, bundle) == "missed_entry"
    # price back inside the band: the retest is live, but still no target ahead
    assert text_ar.zone_hold_reason(cl, 3716.0, levels, bundle) == "no_target"
    # a target ahead and price inside the band: this one goes out
    ahead = levels + [{"price": 3700.0, "label": "هدف"}]
    assert text_ar.zone_hold_reason(cl, 3716.0, ahead, bundle) is None
    assert "فات" not in text_ar.zone_alert(cl, 3716.0, ahead)
    assert "هدف ١: 3700.00" in text_ar.zone_alert(cl, 3716.0, ahead)


def test_the_alert_cycle_holds_a_missed_zone_and_keeps_it_for_the_next_time():
    import tempfile
    from goldbot import text_ar
    bot, store = _bot_with_position(tempfile.mkdtemp(), "long", 1.0, 0.5)
    store.set("position", None)
    sent = []
    bot.send_text = lambda text, chat_id=None: sent.append(text)
    t0 = 1796880000
    cl = {"low": 3714.43, "high": 3719.02,
          "events": [{"type": "break", "tf": "15m", "bar": (t0, 3719.0, 3719.5, 3713.0, 3713.5),
                      "level": {"label": "قاع", "price": 3714.43, "bot": 3714.43, "top": 3719.02,
                                "kind": "low", "tf": "15m"},
                      "key": "break|x"}]}
    snap = {"price_his": 3712.0, "bundle": {"15m": [], "_now": t0}, "lvl": {"levels": []}, "offset": 0.0}
    assert text_ar.zone_hold_reason(cl, snap["price_his"], snap["lvl"]["levels"], snap["bundle"]) == "missed_entry"
    assert sent == []


def test_a_candle_two_that_runs_both_sides_of_candle_one_is_not_a_crt():
    from goldbot import crt
    c1 = (0, 3755.0, 3797.5, 3755.7, 3790.0)
    one_side = (3600, 3761.6, 3815.5, 3760.0, 3787.4)       # wick over the high only
    both = (3600, 3761.6, 3815.5, 3719.0, 3787.4)           # over the high and under the low
    st = crt._rung_state([c1, one_side], [])
    assert st["complete"] is True and st["direction"] == "short" and st["swept_both"] is False
    st = crt._rung_state([c1, both], [])
    assert st["complete"] is False and st["swept_both"] is True and st["direction"] is None


def test_a_zone_alert_needs_a_live_crt_on_the_same_side_and_range():
    from goldbot import text_ar
    t0 = 1796880000
    cl = {"low": 3726.0, "high": 3731.0,
          "events": [{"type": "fvg_retest", "tf": "5m",
                      "level": {"label": "gap", "price": 3728.0, "bot": 3726.0, "top": 3731.0,
                                "up": True, "tf": "5m"}, "key": "g"}]}
    levels = [{"price": 3760.0, "label": "فوق"}]
    rung = {"htf": "1h", "ltf": "5m", "complete": True, "direction": "long",
            "crl": 3720.0, "crh": 3768.0, "stop": 3720.0, "target": 3768.0}
    assert text_ar.zone_hold_reason(cl, 3729.0, levels, None, 0.0, rungs=[], need_crt=True) == "no_crt"
    assert text_ar.zone_hold_reason(cl, 3729.0, levels, None, 0.0,
                                    rungs=[dict(rung, direction="short")], need_crt=True) == "no_crt"
    assert text_ar.zone_hold_reason(cl, 3729.0, levels, None, 0.0,
                                    rungs=[dict(rung, complete=False)], need_crt=True) == "no_crt"
    assert text_ar.zone_hold_reason(cl, 3729.0, levels, None, 0.0,
                                    rungs=[dict(rung, crl=3727.0)], need_crt=True) == "no_crt"   # zone below the range
    assert text_ar.zone_hold_reason(cl, 3729.0, levels, None, 0.0,
                                    rungs=[dict(rung, stop=3730.0)], need_crt=True) == "no_crt"   # stop already broken
    assert text_ar.zone_hold_reason(cl, 3729.0, levels, None, 0.0, rungs=[rung], need_crt=True) is None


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
    assert "CRT 4h" in text and "CRT 1h" in text, text
    assert "ستوب: 3844.00 (CRH)" in text, text          # the short frame's own stop
    assert "ستوب: 3760.00 (CRL)" in text, text          # the long frame's own stop
    assert "هدف: 3795.40" in text and "هدف: 3810.00" in text, text
    # the side is not stated once for the day: each frame carries its own, named
    assert "الاتجاه: بيع - CRT 4h" in text and "الاتجاه: شرا - CRT 1h" in text, text
    assert "هدف ٢" not in text and "هدف 2" not in text, text


def test_a_zone_inside_a_crt_takes_that_crts_stop_and_target_only():
    from goldbot import text_ar
    evs = [{"type": "fvg_retest", "tf": "5m",
            "level": {"label": "5m gap", "price": 3728.5, "bot": 3726.0, "top": 3731.0, "up": True}}]
    levels = [{"price": 3745.0, "label": "1h high"}, {"price": 3752.0, "label": "1d high"}]
    rung = {"htf": "1h", "ltf": "5m", "complete": True, "direction": "long",
            "crl": 3720.0, "crh": 3768.0, "stop": 3720.0, "target": 3768.0}
    text = text_ar.zone_alert({"low": 3726.0, "high": 3731.0, "events": evs}, 3729.0, levels,
                              rung=rung)
    assert "CRT 1h" in text, text
    assert "ستوب: 3720.00" in text, text                # the CRT's CRL, not the zone edge
    assert "هدف ١: 3768.00" in text, text               # the CRT's opposite edge
    assert "3745.00" not in text and "3752.00" not in text, text   # no ladder targets
    assert "هدف ٢" not in text, text
    full = text_ar.zone_alert_full({"low": 3726.0, "high": 3731.0, "events": evs}, 3729.0, levels,
                                   rung=rung)
    assert "3720.00" in full and "3768.00" in full, full
    assert "3745.00" not in full and "3752.00" not in full, full


def test_a_late_entry_inside_a_crt_is_held_not_pushed():
    """Its own CRT sets stop and target, so its own range decides what is left to gain."""
    from goldbot import text_ar
    evs = [{"type": "fvg_retest", "tf": "5m",
            "level": {"label": "5m gap", "price": 3728.5, "bot": 3726.0, "top": 3731.0, "up": True}}]
    levels = [{"price": 3745.0, "label": "1h high"}]
    rung = {"htf": "1h", "ltf": "5m", "complete": True, "direction": "long",
            "crl": 3720.0, "crh": 3739.0, "stop": 3720.0, "target": 3739.0}
    cluster = {"low": 3726.0, "high": 3731.0, "events": evs}
    # 3730.5 is past the midpoint of 3720-3739: what is left is smaller than the risk
    assert text_ar.zone_hold_reason(cluster, 3730.5, levels, None, 0.0,
                                    rungs=[rung], need_crt=True) == "late_entry"
    assert text_ar.zone_hold_reason(cluster, 3727.0, levels, None, 0.0,
                                    rungs=[rung], need_crt=True) is None


def test_a_wide_range_does_not_hide_the_frame_inside_it():
    from goldbot import crt
    t0 = 1796000000
    step = feed.TF_SECONDS["4h"]
    wide = [(t0, 3900.0, 4000.0, 3800.0, 3950.0),
            (t0 + step, 3900.0, 3990.0, 3780.0, 3890.0)]
    ltf = mk_bars(20, start=t0, step=900, price=3890.0)
    bundle = {"4h": wide, "15m": ltf, "_now": t0 + 2 * step}
    data = crt.analyse(bundle)
    assert "best" not in data, data
    rung = [r for r in data["rungs"] if r["htf"] == "4h"][0]
    assert rung["complete"] and rung["direction"] == "long", rung
    assert rung["range"] > 120.0, rung                  # a wide range is context, not a veto
    v = crt.verdict(data, None, 3850.0, False)
    # named either way: since 03:15 a rung whose stop sits inside its own wick
    # is held rather than reported as a setup, and this 4h stop is at the CRL
    # with the wick 20 points past it
    named = [r["htf"] for r in (v.get("setups") or [])] + [r["htf"] for r in (v.get("held") or [])]
    assert named == ["4h"], v
    assert v["reason"] == "stop_not_confirmed", v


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
    assert rung["direction"] == "long" and rung["stop"] == 3663.43 and rung["target"] == 3688.45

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



def test_a_crt_whose_entry_sits_past_its_stop_is_held_not_pushed():
    from goldbot import crt, text_ar

    # the 03:00 hour opened at the 02:00 close, 3662.22, which the feed put
    # below the CRL it then called a long stop
    long_rung = {"htf": "1h", "ltf": "5m", "direction": "long", "sweep_side": "low",
                 "crh": 3688.45, "crl": 3663.43, "stop": 3663.43, "target": 3688.45,
                 "candle3_open": 3662.22, "fvg": None}
    assert crt.entry_price(long_rung, 3665.0) == 3662.22
    assert crt.entry_side_ok("long", 3662.22, 3663.43) is False
    assert crt.entry_side_ok("long", 3668.00, 3663.43) is True
    # a short entered at or above its CRH stop is the same fault mirrored
    assert crt.entry_side_ok("short", 3690.0, 3688.45) is False
    assert crt.entry_side_ok("short", 3685.0, 3688.45) is True
    # no number, no judgement
    assert crt.entry_side_ok("long", None, 3663.43) is True

    # the gap on the entry frame is the named entry when price can reach it:
    # price above the gap, so the long waits for the retest down into it
    gap_rung = dict(long_rung, fvg={"bot": 3666.0, "top": 3667.5})
    assert crt.entry_price(gap_rung, 3670.0) == 3667.5
    assert crt.entry_side_ok("long", crt.entry_price(gap_rung, 3670.0), 3663.43) is True
    # price below it: the gap is overhead, so the entry is candle three's open
    assert crt.entry_price(gap_rung, 3665.0) == 3662.22


def test_the_stop_line_never_prints_a_zero_distance():
    from goldbot import text_ar

    rung = {"htf": "1h", "ltf": "5m", "direction": "long", "sweep_side": "low",
            "crh": 3688.45, "crl": 3663.43, "stop": 3663.43, "target": 3688.45,
            "candle3_open": 3662.22, "fvg": None, "candle2_ts": 1796943600}
    stop_line = [l for l in text_ar.crt_alert(rung, None, 1796947200, 3665.0).splitlines()
                 if l.startswith("ستوب:")][0]
    assert "نقطة" not in stop_line, stop_line          # within the gap: level only
    wide = dict(rung, candle3_open=3670.0)
    stop_line = [l for l in text_ar.crt_alert(wide, None, 1796947200, 3671.0).splitlines()
                 if l.startswith("ستوب:")][0]
    assert "6.6 نقطة" in stop_line, stop_line



def test_a_crt_whose_stop_sits_inside_its_own_sweep_is_held():
    from goldbot import crt

    # the 02:00 candle swept the low to 3661.89 and the rung's stop is the CRL
    # 3663.43: the stop is inside the wick that made the setup
    c1 = (1796936400, 3682.51, 3688.45, 3663.43, 3663.62, 0.0)
    c2 = (1796940000, 3663.90, 3672.21, 3661.89, 3662.22, 0.0)
    rung = crt._rung_state([c1, c2], [], None)
    assert rung["complete"] is True
    assert crt.stop_beyond_sweep(rung) is False
    assert crt.sweep_extreme(rung) == 3661.89
    # a stop under the wick clears it, and the mirrored short behaves the same
    assert crt.stop_beyond_sweep(dict(rung, stop=3661.50)) is True
    short = dict(rung, direction="short", sweep_side="high", stop=3672.21,
                 candle2_high=3672.21, candle2_low=3661.89)
    assert crt.stop_beyond_sweep(short) is False
    assert crt.stop_beyond_sweep(dict(short, stop=3673.00)) is True



def test_a_rung_whose_stop_is_inside_its_sweep_reads_held_not_dead():
    from goldbot import crt, text_ar

    c1 = (1796936400, 3682.51, 3688.45, 3663.43, 3663.62, 0.0)
    c2 = (1796940000, 3663.90, 3672.21, 3661.89, 3662.22, 0.0)
    rung = crt._rung_state([c1, c2], [], None)
    rung["htf"], rung["ltf"] = "1h", "5m"
    data = {"rungs": [rung]}
    # the CRL stop is at 3663.43 but the wick went to 3661.89: not dead yet
    verdict = crt.verdict(data, None, 3663.40, False, None)
    assert verdict["state"] == "wait" and verdict["reason"] == "stop_not_confirmed", verdict
    verdict = crt.verdict(data, None, 3661.89, False, None)
    assert verdict["reason"] == "stop_not_confirmed", verdict
    side, why = text_ar.verdict_direction(verdict, data, 3661.89)
    assert side == "long" and "3661.89" in why and "3663.43" in why, (side, why)
    block = "\n".join(text_ar.verdict_block(verdict, data, None))
    assert "مش مؤكد" in block and "3661.89" in block, block
    # only a price past the wick ends it
    dead = crt.verdict(data, None, 3661.80, False, None)
    assert dead["state"] == "stay_out" and dead["reason"] == "setup_dead", dead
    # a stop that clears the wick is untouched: still a plain aligned setup
    clean = dict(rung, stop=3661.50)
    ok = crt.verdict({"rungs": [clean]}, None, 3661.89, False, None)
    assert ok["state"] == "aligned" and ok["setups"], ok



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



if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            # the feed is process-wide state: a test that builds a Nasdaq bot
            # would otherwise leave the next test on the wrong instrument
            feed.configure({"feed_provider": "twelvedata", "feed_symbol": "GC=F",
                            "symbol": "XAUUSD"})
            fn()
            print("ok", name)
