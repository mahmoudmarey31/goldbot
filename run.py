#!/usr/bin/env python3
"""Gold market-eye bot.

    python3 run.py             run the bot (needs token.txt)
    python3 run.py --poll      answer his commands only, from the bars on disk
    python3 run.py --poll --seconds 100   same, for a bounded stretch
    python3 run.py --demo      render a chart and print the plan, no Telegram
    python3 run.py --selftest  check token, feeds and stored bars
"""
import argparse
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from goldbot import chart as chart_mod
from goldbot import feed, text_ar
from goldbot.bot import GoldBot
from goldbot.config import Config
from goldbot.store import Store

ROOT = Path(__file__).resolve().parent


def open_env():
    cfg = Config(ROOT / "config.json")
    store = Store(ROOT / "data" / "goldbot.sqlite")
    feed.configure(cfg)
    if feed.ensure_symbol(store, cfg):
        print("[bot] bar cache was for another instrument: wiped")
    return cfg, store


def cmd_demo(cfg, store, out, tf):
    tz = ZoneInfo(cfg["timezone"])
    print("pulling bars from the futures feed...")
    feed.warm_cache(store, cfg)
    bot = GoldBot(cfg, store, log=lambda m: print("[bot]", m))
    snap = bot.snapshot()
    text = text_ar.plan_text(cfg, tz, snap["quote"], snap["price_his"], snap["lvl"]["levels"],
                             snap["lvl"], snap["struct"], snap["pos"], snap["calib"])
    print("=" * 70)
    print(text)
    print("=" * 70)
    path = chart_mod.render_chart(snap["bundle"], snap["lvl"]["levels"], cfg, tz,
                                  snap["price_his"], bars_offset=snap["offset"],
                                  pos=snap["pos"], tf=tf, out=out)
    print("chart written to", path)
    print("bars cached per timeframe (see below)")
    last = store.last_bar_ts()
    if last:
        print("last bar:", datetime.fromtimestamp(last, tz).strftime("%Y-%m-%d %H:%M"), cfg["timezone"])
    for name in ("5m", "15m", "1h", "4h", "1d", "1w"):
        print("  %-4s bars: %d" % (name, len(snap["bundle"].get(name) or [])))
    return 0


def cmd_selftest(cfg, store):
    ok = True
    print("token:", "found" if cfg.token() else "MISSING")
    bot = GoldBot(cfg, store, log=lambda m: print("[bot]", m))
    if bot.tg:
        me = bot.tg.get_me()
        if me.get("ok"):
            print("telegram: @%s (%s)" % (me["result"].get("username"), me["result"].get("id")))
        else:
            ok = False
            print("telegram: FAILED", me.get("error"))
    quote = feed.live_price()
    if quote:
        print("live price: %.3f from %s" % (quote["price"], quote["source"]))
    else:
        ok = False
        print("live price: FAILED")
    print("bars cached per timeframe (see below)")
    last = store.last_bar_ts()
    if last:
        tz = ZoneInfo(cfg["timezone"])
        print("last bar:", datetime.fromtimestamp(last, tz).strftime("%Y-%m-%d %H:%M"))
    print("chat id:", cfg.get("chat_id") or "not seen yet (send /start to the bot)")
    return 0 if ok else 1


def cmd_poll(cfg, store, seconds):
    """Answer his messages on a ten-second poll, spending no provider credits.

    The market cycle stays on its own five-minute schedule and owns the bar
    fetches; here a command is answered from the bars already on disk, and the
    reply says so when the newest closed bar is one behind.
    """
    bot = GoldBot(cfg, store, log=lambda m: print("[poll]", m, flush=True))
    bot.cache_only = True
    deadline = time.time() + seconds if seconds else None
    answered = 0
    while deadline is None or time.time() < deadline:
        answered += bot.poll_once(wait_seconds=10)
    print("poll done, answered=%d" % answered)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="gold market-eye bot")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--out", default=str(ROOT / "data" / "demo_chart.png"))
    parser.add_argument("--tf", default=None)
    parser.add_argument("--push", choices=("plan", "eod", "alerts"), default=None)
    parser.add_argument("--poll", action="store_true",
                        help="only answer his commands, from cached bars, every 10s")
    parser.add_argument("--seconds", type=int, default=0,
                        help="stop --poll after this many seconds (0 = forever)")
    args = parser.parse_args(argv)
    cfg, store = open_env()
    if args.push:
        bot = GoldBot(cfg, store, log=lambda m: print("[push]", m, flush=True))
        if args.push == "plan":
            bot.do_plan()
            print("plan pushed")
        elif args.push == "eod":
            bot.do_eod()
            print("eod pushed")
        else:
            # alerts first: the Telegram long-poll used to burn up to 15s
            # before an alert was even composed
            sent = bot.alerts_check()
            handled = bot.poll_once(wait_seconds=2)
            print("handled_updates=%d alerts_sent=%d" % (handled, sent))
        return 0
    if args.poll:
        return cmd_poll(cfg, store, args.seconds)
    if args.demo:
        return cmd_demo(cfg, store, args.out, args.tf)
    if args.selftest:
        return cmd_selftest(cfg, store)
    bot = GoldBot(cfg, store)
    print("starting bot, ctrl+c to stop")
    try:
        bot.start()
    except KeyboardInterrupt:
        bot.stop.set()
        print("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
