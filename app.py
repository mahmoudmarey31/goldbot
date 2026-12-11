"""Render entrypoint: one process, a health endpoint, the poller and the cycles.

The bot answers his Telegram commands from this process, so the command poll and
the market cycle run together here and nowhere else. Only one process may read a
bot token at a time; while this runs, nothing else polls.
"""
import json
import os
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from goldbot.bot import GoldBot
from goldbot.config import Config
from goldbot import persist
from goldbot.persist import FileBlob, PgBlob, StateSync, restore
from goldbot.store import Store

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DB = DATA / "goldbot.sqlite"
STARTED = time.time()


def log(msg):
    print("[app] %s" % msg, flush=True)


def build_config():
    # config.json is his machine's copy and never leaves it (it holds his key).
    # The repo ships config.render.json with the same tuning and no secret.
    local = ROOT / "config.json"
    cfg = Config(local if local.exists() else ROOT / "config.render.json")
    for env, key in (("TWELVEDATA_KEY", "twelvedata_key"), ("CHAT_ID", "chat_id")):
        value = (os.environ.get(env) or "").strip()
        if value:
            cfg.data[key] = int(value) if key == "chat_id" else value
    if not cfg.token() and os.environ.get("GOLDBOT_TOKEN"):
        cfg.data["token"] = os.environ["GOLDBOT_TOKEN"].strip()
    return cfg


def health(bot, store, sync):
    """No provider calls: the numbers here come from the store the bot keeps."""
    calib = store.get("calibration") or {}
    last_bar = store.last_bar_ts()
    pos = store.get("position") or {}
    calib_ts = calib.get("ts")
    return {
        "ok": True,
        "service": "goldbot",
        "uptime_s": round(time.time() - STARTED, 1),
        "price_source": (store.get("last_quote") or {}).get("source"),
        "last_bar_age_s": round(time.time() - last_bar, 0) if last_bar else None,
        "calibration_age_h": round((time.time() - calib_ts) / 3600.0, 1) if calib_ts else None,
        "position": bool(pos),
        "position_side": pos.get("side"),
        "trail": pos.get("trail"),
        "state_saves": sync.saves if sync else None,
        "state_failures": sync.failures if sync else None,
        "state_error": sync.last_error if sync else None,
        "state_backend": type(sync.blob).__name__ if sync else None,
        "telegram_offset": store.get("tg_offset"),
        "alerts": "muted" if bot.cfg["muted"] else "on",
        # whether anything at all can leave the process: the switch that keeps a
        # deploy silent while its output is reviewed
        "pushes": "off" if bot.cfg.get("pushes_off") else "on",
    }


def selftest(bot):
    """Prove this instance can build a snapshot and render the chart, from cache.

    Deliberately cache-only: it answers from the bars the instance already
    holds and never refreshes twelve data, so a check costs no paid credit.
    """
    bot.cache_only = True
    try:
        snap = bot.snapshot()
        from goldbot import chart as chart_mod
        path = chart_mod.render_chart(snap["bundle"], snap["lvl"]["levels"], bot.cfg, bot.tz,
                                      snap["price_his"], bars_offset=snap["offset"],
                                      pos=snap["pos"], tf="15m",
                                      out=str(DATA / "selftest.png"))
        return {
            "ok": True,
            "price": round(snap["price_his"], 2),
            "levels": len(snap["lvl"]["levels"]),
            "asia": {"high": round(snap["asia"]["high"], 2), "low": round(snap["asia"]["low"], 2)}
            if snap.get("asia") else None,
            "verdict": (snap.get("verdict") or {}).get("state"),
            "chart_bytes": os.path.getsize(path),
            "cache_note": snap.get("cache_note"),
        }
    finally:
        bot.cache_only = False


def td_usage(store):
    """Today's Twelve Data credits and this key's limits, straight from the provider.

    /api_usage and /account cost no credits; probe_5m costs one if the key still
    has any, and its body is the exact error when it does not. The key stays in
    the environment and is never returned.
    """
    from goldbot import feed as feed_mod
    key = (os.environ.get("TWELVEDATA_KEY") or "").strip()
    if not key:
        return {"ok": False, "error": "no TWELVEDATA_KEY in the environment"}
    led = feed_mod.td_ledger(store)
    out = {"ok": True,
           "credits": {"day": led.get("day"), "used": led.get("total"),
                       "cap": feed_mod.TD_DAILY_CAP,
                       "reserve_for_pushes": feed_mod.TD_PUSH_RESERVE,
                       "left_for_cycles": max(0, feed_mod.TD_DAILY_CAP
                                              - feed_mod.TD_PUSH_RESERVE
                                              - int(led.get("total") or 0)),
                       "by_frame": led.get("frames"), "by_caller": led.get("callers")}}
    for name, url in (
            ("api_usage", "https://api.twelvedata.com/api_usage?apikey=%s" % key),
            ("account", "https://api.twelvedata.com/account?apikey=%s" % key),
            ("probe_5m", "https://api.twelvedata.com/time_series?symbol=XAU/USD&interval=%s"
                         "&outputsize=1&timezone=UTC&apikey=%s"
                         % (feed_mod.TD_INTERVAL["5m"], key))):
        try:
            body = feed_mod._get(url, timeout=20, tries=1) or "{}"
            try:
                out[name] = json.loads(body)
            except ValueError:
                out[name] = body[:400]
        except Exception as exc:  # noqa: BLE001
            # the provider's own words are the diagnosis: a 429 body says which
            # limit was hit (per minute or per day) and when it resets
            detail = None
            try:
                raw = exc.read() if hasattr(exc, "read") else b""
                detail = raw.decode("utf-8", "replace")[:400]
            except Exception:  # noqa: BLE001
                detail = None
            out[name] = {"error": repr(exc), "body": detail}
    return out


def plaintext(bot, store):
    """The plan as it would go out, built and not sent.

    A format check must not need a push to his phone to see the words: this
    renders the same text do_plan would send, from the bars already in cache.
    """
    bot.cache_only = True
    try:
        from goldbot import text_ar
        snap = bot.snapshot()
        plan = text_ar.plan_text(bot.cfg, bot.tz, snap["quote"], snap["price_his"],
                                 snap["lvl"]["levels"], snap["lvl"], snap["struct"],
                                 snap["pos"], snap["calib"], crt_data=snap["crt"],
                                 asia=snap["asia"], verdict=snap["verdict"])
        verdict = snap.get("verdict") or {}
        bundle = snap.get("bundle") or {}
        side, why = text_ar.verdict_direction(verdict, snap.get("crt"), snap["price_his"])
        return {"ok": True, "price": round(snap["price_his"], 2),
                "verdict": verdict.get("state"),
                "reason": verdict.get("reason"),
                "dir": side, "why": why,
                "open_candle": text_ar.live_line(verdict),
                "setups": [{"htf": r.get("htf"), "direction": r.get("direction"),
                            "stop": r.get("stop"), "target": r.get("target")}
                           for r in (verdict.get("setups") or [])],
                "stressed": bool(bundle.get("_stressed")),
                "stress_reason": bundle.get("_stress_reason"),
                "last_plan_day": store.get("last_plan_day"),
                "last_eod_day": store.get("last_eod_day"),
                "last_plan": store.get("last_plan"),
                "last_eod": store.get("last_eod"),
                "stress_active": store.get("stress_active"),
                "td_down_until": store.get("td_down_until"),
                "futures_down_until": store.get("futures_down_until"),
                "level_report_next": bot.level_report_next(snap),
                "plan": plan}
    finally:
        bot.cache_only = False


def bars_report(bot, store):
    """A live pull of every frame from this machine's address, with its gaps."""
    from collections import Counter
    from goldbot import feed as feed_mod
    bundle = feed_mod.bars_bundle(store, bot.cfg, cache_only=False, caller="probe")
    frames = {}
    for tf in ("5m", "15m", "1h", "4h", "1d", "1w", "1M"):
        rows = bundle.get(tf) or []
        step = feed_mod.TF_SECONDS[tf]
        gaps = Counter(rows[i + 1][0] - rows[i][0] for i in range(len(rows) - 1))
        frames[tf] = {"bars": len(rows),
                      "first": rows[0][0] if rows else None,
                      "last": rows[-1][0] if rows else None,
                      "last_close": rows[-1][4] if rows else None,
                      "gaps_over_step": {str(k): v for k, v in sorted(gaps.items()) if k != step}}
    quote = bundle.get("_quote") or {}
    return {"ok": True, "provider": feed_mod.STATE["provider"], "symbol": feed_mod.STATE["feed_symbol"],
            "quote": quote, "stressed": bundle.get("_stressed"),
            "stress_reason": bundle.get("_stress_reason"), "frames": frames,
            "feed_suspect": bot.feed_suspect()}


def audit_report(bot, store):
    """Read-only: what was sent, and the last CRT candle pairs with the rule applied."""
    from goldbot import feed as feed_mod
    from goldbot import crt as crt_mod
    calib = bot.calib() or {}
    off = float(calib.get("offset", 0.0))
    bundle = feed_mod.bars_bundle(store, bot.cfg, cache_only=True)
    frames = {}
    for htf, _ltf in crt_mod.LADDER:
        bars = feed_mod.closed_bars(bundle, htf)
        pairs = []
        for i in range(max(1, len(bars) - 8), len(bars)):
            c1, c2 = bars[i - 1], bars[i]
            crh, crl = c1[2] + off, c1[3] + off
            o, h, l, c = (x + off for x in c2[1:5])
            pairs.append({"c1_ts": c1[0], "c2_ts": c2[0], "crh": round(crh, 2), "crl": round(crl, 2),
                          "c2": [round(o, 2), round(h, 2), round(l, 2), round(c, 2)],
                          "open_inside": crl <= o <= crh, "wick_out": h > crh or l < crl,
                          "swept_both": h > crh and l < crl,
                          "close_inside": crt_mod.close_inside(c, crl, crh)})
        frames[htf] = {"crt_frame": htf in crt_mod.CRT_FRAMES, "pairs": pairs}
    # what the bar guard did with each rung: a refused frame is dropped from the
    # verdict, the plan, the alerts and the chart, so this is where to see why
    rungs = []
    for rung in crt_mod.analyse(bundle).get("rungs", []):
        rungs.append({"htf": rung.get("htf"), "ltf": rung.get("ltf"),
                      "complete": rung.get("complete"),
                      "direction": rung.get("direction"),
                      "refused": rung.get("refused")})

    return {"ok": True, "offset": off, "sent_log": store.get("sent_log") or [],
            "missed_log": store.get("missed_log") or [], "frames": frames,
            "rungs": rungs}


def make_handler(bot, store, sync, blob):
    admin = (os.environ.get("ADMIN_KEY") or "").strip()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send(self, code, body, ctype="application/json"):
            raw = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):  # noqa: N802
            path, _, query = self.path.partition("?")
            key = ""
            for part in query.split("&"):
                if part.startswith("k="):
                    key = part[2:]
            # who is calling: the keepalive pings leave no other trace, and a
            # dead alert cycle looked healthy for three hours without this line.
            # Only the path and the user agent, never the query: the admin key
            # travels there.
            ua = (self.headers.get("User-Agent") or "")[:60]
            if path not in ("/audit", "/plaintext", "/bars", "/rawbars", "/tdusage"):
                bot.log("req %s | %s" % (path, ua))
            if path in ("/", "/health"):
                return self._send(200, health(bot, store, sync))
            if path == "/bars":
                if not admin or key != admin:
                    return self._send(404, {"ok": False, "error": "not found"})
                try:
                    return self._send(200, bars_report(bot, store))
                except Exception as exc:  # noqa: BLE001
                    return self._send(500, {"ok": False, "error": repr(exc)})
            if path == "/tdusage":
                if not admin or key != admin:
                    return self._send(404, {"ok": False, "error": "not found"})
                try:
                    return self._send(200, td_usage(store))
                except Exception as exc:  # noqa: BLE001
                    return self._send(500, {"ok": False, "error": repr(exc)})
            if path == "/plaintext":
                if not admin or key != admin:
                    return self._send(404, {"ok": False, "error": "not found"})
                try:
                    return self._send(200, plaintext(bot, store))
                except Exception as exc:  # noqa: BLE001
                    return self._send(500, {"ok": False, "error": repr(exc)})
            if path == "/audit":
                if not admin or key != admin:
                    return self._send(404, {"ok": False, "error": "not found"})
                try:
                    return self._send(200, audit_report(bot, store))
                except Exception as exc:  # noqa: BLE001
                    return self._send(500, {"ok": False, "error": repr(exc)})
            if path == "/calibrate":
                if not admin or key != admin:
                    return self._send(404, {"ok": False, "error": "not found"})
                try:
                    q = dict(x.split("=", 1) for x in query.split("&") if "=" in x)
                    ref, fp = float(q["ref"]), float(q["feed"])
                    import time as _t
                    if abs(ref - fp) > float(bot.cfg["calibration_sane_band"]):
                        return self._send(400, {"ok": False, "error": "offset outside sane band"})
                    store.set("calibration", {"offset": ref - fp, "ref_price": ref, "feed_price": fp,
                                              "symbol": bot.cfg["symbol"], "ts": _t.time(),
                                              "method": q.get("method", "screenshot, same-minute feed bar")})
                    bot.send_text("تمت المعايرة على شاشتك. الفرق بين الفيد وشارتك %+.2f نقطة، "
                                  "وكل الأرقام من دلوقتي على مقياس شارتك." % (ref - fp))
                    return self._send(200, {"ok": True, "offset": ref - fp})
                except Exception as exc:  # noqa: BLE001
                    return self._send(500, {"ok": False, "error": repr(exc)})
            if path == "/pushplan":
                if not admin or key != admin:
                    return self._send(404, {"ok": False, "error": "not found"})
                try:
                    text = bot.do_plan()
                    return self._send(200, {"ok": True, "sent": bool(text), "text": text})
                except Exception as exc:  # noqa: BLE001
                    return self._send(500, {"ok": False, "error": repr(exc)})
            if path == "/reset":
                if not admin or key != admin:
                    return self._send(404, {"ok": False, "error": "not found"})
                try:
                    q = dict(x.split("=", 1) for x in query.split("&") if "=" in x)
                    name = (q.get("key") or "").strip()
                    # only the day markers a stale value could misfire on
                    if name not in ("last_eod_day", "last_plan_day"):
                        return self._send(400, {"ok": False, "error": "not a day marker"})
                    was = store.get(name)
                    store.set(name, None)
                    return self._send(200, {"ok": True, "key": name, "was": was,
                                            "now": store.get(name)})
                except Exception as exc:  # noqa: BLE001
                    return self._send(500, {"ok": False, "error": repr(exc)})
            if path == "/rawbars":
                if not admin or key != admin:
                    return self._send(404, {"ok": False, "error": "not found"})
                try:
                    from datetime import datetime as _dt
                    from goldbot import feed as feed_mod
                    q = dict(x.split("=", 1) for x in query.split("&") if "=" in x)
                    tf = (q.get("tf") or "1h").strip()
                    if tf not in feed_mod.TF_SECONDS:
                        return self._send(400, {"ok": False, "error": "unknown frame"})
                    n = max(1, min(400, int(q.get("n") or 6)))
                    bundle = feed_mod.bars_bundle(store, bot.cfg, cache_only=True)
                    rows = (bundle.get(tf) or [])[-n:]
                    closed = {int(b[0]) for b in feed_mod.closed_bars(bundle, tf)}
                    out = [{"ts": int(b[0]),
                            "time": _dt.fromtimestamp(b[0], bot.tz).strftime("%d/%m %H:%M"),
                            "o": round(float(b[1]), 2), "h": round(float(b[2]), 2),
                            "l": round(float(b[3]), 2), "c": round(float(b[4]), 2),
                            "closed": int(b[0]) in closed} for b in rows]
                    return self._send(200, {"ok": True, "tf": tf, "count": len(out),
                                            "bars": out})
                except Exception as exc:  # noqa: BLE001
                    return self._send(500, {"ok": False, "error": repr(exc)})
            if path == "/feedtest":
                if not admin or key != admin:
                    return self._send(404, {"ok": False, "error": "not found"})
                try:
                    from goldbot import feed as feed_mod
                    return self._send(200, {"ok": True, "sources": feed_mod.probe_sources()})
                except Exception as exc:  # noqa: BLE001
                    return self._send(500, {"ok": False, "error": repr(exc)})
            if path in ("/selftest", "/chart.png"):
                if not admin or key != admin:
                    return self._send(404, {"ok": False, "error": "not found"})
                try:
                    if path == "/selftest":
                        return self._send(200, selftest(bot))
                    selftest(bot)
                    with open(str(DATA / "selftest.png"), "rb") as fh:
                        return self._send(200, fh.read(), "image/png")
                except Exception as exc:  # noqa: BLE001
                    return self._send(500, {"ok": False, "error": repr(exc)})
            return self._send(404, {"ok": False, "error": "not found"})

        def do_POST(self):  # noqa: N802
            # Seeding state at first deploy: the copy of the SQLite file that the
            # sandbox was running on. Gated by ADMIN_KEY, and refused unless it
            # passes the same check a restore does.
            path, _, query = self.path.partition("?")
            key = ""
            for part in query.split("&"):
                if part.startswith("k="):
                    key = part[2:]
            if path != "/putstate" or not admin or key != admin:
                return self._send(404, {"ok": False, "error": "not found"})
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 64 * 1024 * 1024:
                return self._send(400, {"ok": False, "error": "bad length"})
            try:
                data = self.rfile.read(length)
            except Exception as exc:  # noqa: BLE001
                return self._send(400, {"ok": False, "error": repr(exc)[:200]})
            if not persist.looks_healthy(data):
                return self._send(400, {"ok": False, "error": "not a database"})
            blob.save(data)
            self._send(200, {"ok": True, "bytes": len(data),
                             "note": "saved; restarting to load it"})
            # the state only loads at boot, so exit once the answer is out:
            # Render restarts the service and the new process restores this copy
            def bounce():
                time.sleep(1.5)
                os._exit(0)
            threading.Thread(target=bounce, daemon=True).start()
            return None

        def log_message(self, fmt, *args):
            return

    return Handler


def main():
    DATA.mkdir(parents=True, exist_ok=True)
    dsn = (os.environ.get("DATABASE_URL") or "").strip()
    blob = PgBlob(dsn) if dsn else FileBlob(str(DATA / "state.blob"))
    log("state backend: %s" % type(blob).__name__)
    restore(str(DB), blob, log=log)
    cfg = build_config()
    store = Store(DB)
    from goldbot import feed
    feed.configure(cfg)
    if feed.ensure_symbol(store, cfg):
        log("bar cache was for another instrument: wiped")
    sync = StateSync(str(DB), blob, every=int(os.environ.get("STATE_SYNC_SECONDS", "60")), log=log)
    sync.start()
    sync.flush(force=True)     # push the wiped cache up before a restart can restore it
    bot = GoldBot(cfg, store, log=lambda m: print("[bot] %s" % m, flush=True))
    bot.flush_state = sync.flush
    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(bot, store, sync, blob))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log("listening on %d" % port)

    def bye(signum, frame):  # noqa: ARG001
        log("stopping, flushing state")
        try:
            sync.flush(force=True)
        finally:
            os._exit(0)

    signal.signal(signal.SIGTERM, bye)
    signal.signal(signal.SIGINT, bye)
    try:
        bot.start()
    except SystemExit as exc:
        log("telegram refused the token: %s" % exc)
        while True:
            time.sleep(3600)


if __name__ == "__main__":
    main()
