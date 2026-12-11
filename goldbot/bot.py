"""Bot runtime: commands, schedule, alerts, calibration."""
import os
import re
import subprocess
import threading
import time
import traceback
from datetime import datetime
from zoneinfo import ZoneInfo

from . import alerts as alerts_mod
from . import chart as chart_mod
from . import feed
from . import levels as levels_mod
from . import crt as crt_mod
from . import news as news_mod
from . import text_ar
from .telegram import Telegram

# Events that offer him a side. Inside a high-impact news window they are logged
# and left unmarked, not pushed: a stop or target on a trade he already has is
# not in this list, because that is his trade and not a new side.
ENTRY_EVENT_TYPES = ("crt", "sweep", "break", "near_level", "fvg_filled",
                     "fvg_retest", "asia_touch")


def ocr_candidates(path):
    """Pull plausible gold prices out of a chart screenshot with tesseract."""
    try:
        proc = subprocess.run(["tesseract", path, "stdout", "--psm", "11"],
                              capture_output=True, text=True, timeout=45)
    except Exception:
        return []
    found = []
    for token in (proc.stdout or "").replace(",", " ").replace("،", " ").split():
        cleaned = token.strip(".:;()[]{}'\"|")
        try:
            value = float(cleaned)
        except ValueError:
            continue
        if 3000.0 <= value <= 5000.0:
            found.append(value)
    return found


def viewer_aware(fn):
    """Answer a viewer's query with market analysis only: no position, no results."""
    def wrapper(self, chat_id=None, *args, **kwargs):
        prev = getattr(self._tl, "viewer", False)
        self._tl.viewer = bool(chat_id is not None and self.is_viewer(chat_id))
        try:
            return fn(self, chat_id, *args, **kwargs)
        finally:
            self._tl.viewer = prev
    wrapper.__name__ = fn.__name__
    return wrapper


class GoldBot:
    def __init__(self, cfg, store, log=print):
        self._tl = threading.local()
        self.cfg = cfg
        self.store = store
        self.log = log
        # True while only the message poll runs: commands are answered from the
        # bars already on disk, because reading Telegram costs no provider credit
        # and the five-minute market cycle owns that budget
        self.cache_only = False
        # set by the deployed entrypoint: a callable that copies the SQLite file
        # to the state store. Called right after a scheduled push so a restart
        # in the following minute cannot repeat that push.
        self.flush_state = None
        feed.configure(cfg)          # which instrument this process watches
        self.tz = ZoneInfo(cfg["timezone"])
        self.tg = Telegram(cfg.token()) if cfg.token() else None
        self.stop = threading.Event()
        self.data_dir = str(cfg.path.parent / "data")
        os.makedirs(self.data_dir, exist_ok=True)
        self.chart_path = os.path.join(self.data_dir, "last_chart.png")

    # ------------------------------------------------------------------ data
    def snapshot(self, caller="command"):
        bundle = feed.bars_bundle(self.store, self.cfg, cache_only=self.cache_only,
                                  caller=caller)
        quote = feed.live_price()
        if not quote:
            last = self.store.last_bar_ts()
            rows = self.store.bars(last, last + 60) if last else []
            if rows:
                quote = {"price": rows[-1][4], "bid": rows[-1][4], "ask": rows[-1][4],
                         "source": "bars", "ts": rows[-1][0] + 60}
        if not quote:
            raise RuntimeError("no price available from any source")
        calib = self.calib()
        offset = float(calib.get("offset", 0.0)) if calib else 0.0
        asia = crt_mod.asia_range(bundle, self.tz,
                                  int(self.cfg.get("asia_start_hour", 2)),
                                  int(self.cfg.get("asia_end_hour", 10)))
        lvl = levels_mod.build_levels(bundle, self.cfg, quote["price"], asia=asia)
        struct = levels_mod.structure(bundle, lvl["all"], quote["price"])
        for lv in lvl["all"]:  # shift feed-space levels onto the user's chart scale
            lv["price"] += offset
        price_his = quote["price"] + offset
        crt_data = crt_mod.analyse(bundle)
        for rung in crt_data["rungs"]:
            crt_mod.shift_rung(rung, offset)
        if asia:
            asia["high"] += offset
            asia["low"] += offset
        pos = None if self.viewer_mode else self.store.get("position")
        blackout = news_mod.blackout(self.store, log=self.log)
        verdict = crt_mod.verdict(crt_data, asia, price_his, bool(blackout), pos, self.cfg)
        note = None
        if bundle.get("_behind"):
            note = "المستويات دي على آخر شمعة مقفولة عندي، والسعر من الفيد."
        return {"cache_note": note, "bundle": bundle, "quote": quote, "offset": offset,
                "price_his": price_his, "lvl": lvl, "struct": struct,
                "pos": pos, "calib": calib, "crt": crt_data, "asia": asia,
                "verdict": verdict, "blackout": blackout}

    # --------------------------------------------------------------- sending
    SCALE_TAG = "المستويات على سكيل الفيد، مش على شارتك. ابعتلي السعر اللي على شارت Exness وأنا أعاير."

    def tagged(self, text):
        """Until he calibrates, every message says its numbers are not on his chart."""
        if self.calib() is None and self.SCALE_TAG not in text:
            return self.SCALE_TAG + "\n" + text
        return text

    VIEWER_USERNAMES = ("a_ym_11",)
    VIEWER_COMMANDS = ("/start", "/help", "/plan", "/chart", "/price", "/levels",
                       "/dir", "/direction", "/why", "/status", "/ليه")

    @property
    def viewer_mode(self):
        return bool(getattr(self._tl, "viewer", False))

    def is_viewer(self, chat_id):
        try:
            return int(chat_id) in self.viewers()
        except (TypeError, ValueError):
            return False

    def run_as(self, viewer, fn, *args, **kwargs):
        prev = getattr(self._tl, "viewer", False)
        self._tl.viewer = bool(viewer)
        try:
            return fn(*args, **kwargs)
        finally:
            self._tl.viewer = prev

    def viewers(self):
        owner = self.cfg.get("chat_id")
        out = []
        for v in (self.store.get("viewers") or []):
            try:
                v = int(v)
            except (TypeError, ValueError):
                continue
            if v and v != (int(owner) if owner else None) and v not in out:
                out.append(v)
        return out

    def broadcast_text(self, text):
        """Market-only text (news, feed health): the owner and every viewer."""
        res = self.send_text(text)
        for v in self.viewers():
            self.send_text(text, v)
        return res

    def send_text(self, text, chat_id=None):
        return self._send_text_to(text, chat_id)

    def _send_text_to(self, text, chat_id=None):
        chat_id = chat_id or self.cfg.get("chat_id")
        text = self.tagged(text)
        if self.cfg.get("pushes_off"):
            self.log("[paused, not sent] " + text)
            return None
        if not self.tg or not chat_id:
            self.log("[no chat] " + text)
            return None
        chunks = [text[i:i + 3800] for i in range(0, len(text), 3800)] or [text]
        last = None
        for chunk in chunks:
            last = self.tg.send_message(chat_id, chunk)
            if not last.get("ok"):
                self.log("send failed: %s" % last.get("error"))
        return last

    def send_photo(self, path, text, chat_id=None):
        return self._send_photo_to(path, text, chat_id)

    def _send_photo_to(self, path, text, chat_id=None):
        chat_id = chat_id or self.cfg.get("chat_id")
        text = self.tagged(text)
        if self.cfg.get("pushes_off"):
            self.log("[paused, chart not sent] " + text)
            return None
        if not self.tg or not chat_id:
            self.log("[no chat, chart at %s] %s" % (path, text))
            return None
        caption = text if len(text) <= 1000 else text.split("\n")[0] + "\n(التفاصيل في الرسالة اللي بعدها)"
        res = self.tg.send_photo(chat_id, path, caption)
        if not res.get("ok"):
            self.log("photo failed: %s" % res.get("error"))
            self.send_text(text, chat_id)
            return res
        if len(text) > 1000:
            self.send_text(text, chat_id)
        return res

    # ---------------------------------------------------------------- outputs
    NO_NUMBERS = ("الداتا مش متسقة دلوقتي، مش هبعت أرقام مش مضمونة.\n"
                  "هبعتلك أول ما الفيد يرجع يتظبط.")

    def no_numbers(self, chat_id=None, scheduled=False):
        """Say it once, and never from a scheduled push.

        He was getting the same line on every retry; the log is the record, the
        chat is not the place for a status he cannot act on.
        """
        if scheduled:
            self.log("skipped: feed out of step")
            return self.NO_NUMBERS
        now = time.time()
        if now - float(self.store.get("no_numbers_ts") or 0) < 6 * 3600:
            self.log("no-numbers line suppressed (sent within six hours)")
            return self.NO_NUMBERS
        self.store.set("no_numbers_ts", now)
        self.send_text(self.NO_NUMBERS, chat_id)
        return self.NO_NUMBERS

    def feed_suspect(self):
        """True when no number from the feed may be quoted to him right now.

        Derived from the bundle every time, never from stored state, so a
        restart during an outage cannot open the gate.
        """
        now = time.time()
        cached = getattr(self, "_suspect_cache", None)
        if cached and (now - cached[0]) < 45:
            return cached[1]
        try:
            bundle = feed.bars_bundle(self.store, self.cfg, cache_only=self.cache_only)
            suspect = bool(bundle.get("_stressed"))
            if (self.cfg.get("feed_provider", "twelvedata") == "twelvedata"
                    and self.cfg.get("twelvedata_key") and bundle.get("_source") != "td"):
                suspect = True
        except Exception:
            suspect = True
        self._suspect_cache = (now, suspect)
        return suspect

    def do_plan(self, chat_id=None):
        if chat_id is None and self.pushes_gated():
            self.log("plan not sent: no calibration on this symbol yet")
            return None
        text = self.run_as(self.is_viewer(chat_id), self._plan_one, chat_id)
        if text == self.NO_NUMBERS:
            return None            # skipped on a dead feed: nothing reached him
        if chat_id is None:
            for v in self.viewers():
                if not self.feed_suspect():
                    self.run_as(True, self._plan_one, v)
        return text

    def _plan_one(self, chat_id=None):
        snap = self.snapshot("plan")
        if self.feed_suspect():
            # a plan built on the wrong scale is worse than no plan
            return self.no_numbers(chat_id, scheduled=True)
        text = text_ar.plan_text(self.cfg, self.tz, snap["quote"], snap["price_his"],
                                 snap["lvl"]["levels"], snap["lvl"], snap["struct"],
                                 snap["pos"], snap["calib"], crt_data=snap["crt"],
                                 asia=snap["asia"], verdict=snap["verdict"])
        if snap.get("cache_note"):
            text += "\n" + snap["cache_note"]
        path = chart_mod.render_chart(snap["bundle"], snap["lvl"]["levels"], self.cfg,
                                      self.tz, snap["price_his"], bars_offset=snap["offset"],
                                      pos=snap["pos"], out=self.chart_path)
        self.send_photo(path, text, chat_id)
        return text

    def do_eod(self, chat_id=None):
        if chat_id is None and self.pushes_gated():
            self.log("eod not sent: no calibration on this symbol yet")
            return None
        if self.feed_suspect():
            skipped = self.no_numbers(chat_id, scheduled=True)
            return None if chat_id is None else skipped
        viewer_send = self.is_viewer(chat_id)
        text = self.run_as(viewer_send, self._eod_one, chat_id, clear=chat_id is None or not viewer_send)
        if chat_id is None:
            for v in self.viewers():
                self.run_as(True, self._eod_one, v, clear=False)
        if chat_id is None or not viewer_send:
            self.store.set("today_events", [])
        return text

    def _eod_one(self, chat_id=None, clear=True):
        snap = self.snapshot("eod")
        events = self.store.get("today_events", []) or []
        if self.viewer_mode:
            events = [e for e in events if not str(e).startswith("near_")]
        text = text_ar.eod_text(self.cfg, self.tz, snap["quote"], snap["price_his"],
                                snap["bundle"], snap["pos"], snap["calib"],
                                events,
                                touched=self.levels_touched(snap),
                                ledger=[] if self.viewer_mode else (self.store.get("ledger", []) or []))
        if (snap.get("bundle") or {}).get("_stressed"):
            text += "\n\nالداتا كانت مش متسقة وقت الملخص، فأرقام النهارده تقريبية."
        self.send_text(text, chat_id)
        return text

    @staticmethod
    def levels_touched(snap):
        day = snap["bundle"].get("1d") or []
        if not day:
            return []
        current = day[-1]
        hi, lo = current[2], current[3]
        out = []
        for lv in snap["lvl"]["all"]:
            if lo <= lv["price"] <= hi:
                out.append("%s  %s" % (text_ar.p(lv["price"]), lv["label"]))
        return out[:8]

    def fvg_events(self, snap):
        seen = self.store.get("fvg_seen", {}) or {}
        fresh = {}
        for tf in ("1h", "15m"):
            # closed candles only: a gap whose third candle is still forming can
            # repaint before it ever existed, and an alert on it is a guess
            for gap in levels_mod.find_fvgs(feed.closed_bars(snap["bundle"], tf), max_age=90,
                                            min_gap=levels_mod.MIN_GAP_POINTS, keep=6):
                fresh["%s|%d" % (tf, int(gap["born"]))] = {
                    "tf": tf, "top": gap["top"], "bot": gap["bot"],
                    "up": gap["kind"] == "fvg_up"}
        events = []
        price = snap["price_his"]
        for key, info in seen.items():
            if key in fresh:
                continue
            crossed = price <= info["bot"] if info["up"] else price >= info["top"]
            if crossed:
                events.append({"type": "fvg_filled", "level": info, "key": "fvgfill|" + key})
        self.store.set("fvg_seen", fresh)
        return events

    @viewer_aware
    def do_chart(self, chat_id=None, tf=None):
        if self.feed_suspect():
            return self.no_numbers(chat_id)
        snap = self.snapshot()
        path = chart_mod.render_chart(snap["bundle"], snap["lvl"]["levels"], self.cfg,
                                      self.tz, snap["price_his"], bars_offset=snap["offset"],
                                      pos=snap["pos"], tf=tf, out=self.chart_path)
        lines = ["%s %s | السعر %s" % (self.cfg["symbol"], tf or self.cfg["chart_tf"],
                                      text_ar.p(snap["price_his"])),
                 text_ar.calib_line(snap["calib"], self.cfg), ""]
        lines.extend(text_ar.levels_block(snap["lvl"]["levels"]))
        if snap.get("cache_note"):
            lines.append("")
            lines.append(snap["cache_note"])
        self.send_photo(path, "\n".join(lines), chat_id)

    @viewer_aware
    def do_direction(self, chat_id=None):
        """Answer the one question he keeps asking: بيع ولا شرا, in the short shape."""
        if self.feed_suspect():
            return self.no_numbers(chat_id)
        snap = self.snapshot()
        rows = text_ar.signal_block(snap.get("verdict"), snap.get("crt"), snap["price_his"],
                                    snap["lvl"]["levels"])
        pos = snap.get("pos") or {}
        if pos:
            rows.append("صفقتك %s من %s" % (text_ar.side_word(pos.get("side")),
                                            text_ar.p(pos.get("entry"))))
        if snap.get("cache_note"):
            rows.append(snap["cache_note"])
        self.send_text("\n".join(rows), chat_id)

    @viewer_aware
    def do_price(self, chat_id=None):
        if self.feed_suspect():
            return self.no_numbers(chat_id)
        quote = feed.live_price()
        calib = self.calib()
        if not quote:
            self.send_text("مش لاقي سعر من الفيد دلوقتي. جرب بعد دقيقة.", chat_id)
            return
        offset = float(calib.get("offset", 0.0)) if calib else 0.0
        last = self.store.last_bar_ts()
        age = (time.time() - last) / 60.0 if last else None
        lines = ["السعر من الفيد: %s" % text_ar.p(quote["price"]),
                 "على شارتك: %s" % text_ar.p(quote["price"] + offset),
                 "المصدر: %s" % quote["source"],
                 text_ar.calib_line(calib, self.cfg)]
        if age is not None:
            lines.append("آخر شمعة عندي عمرها %.0f دقيقة." % age)
        self.send_text("\n".join(lines), chat_id)

    @viewer_aware
    def do_levels(self, chat_id=None):
        if self.feed_suspect():
            return self.no_numbers(chat_id)
        snap = self.snapshot()
        lines = ["المستويات على مقياس شارتك، والسعر دلوقتي %s:" % text_ar.p(snap["price_his"]), ""]
        lines.extend(text_ar.levels_block(snap["lvl"]["levels"]))
        lines.append("")
        lines.extend(text_ar.watch_block(snap["lvl"]["levels"], snap["price_his"]))
        if snap.get("cache_note"):
            lines.append("")
            lines.append(snap["cache_note"])
        self.send_text("\n".join(lines), chat_id)

    @viewer_aware
    def do_status(self, chat_id=None):
        if self.feed_suspect():
            return self.no_numbers(chat_id)
        calib = self.calib()
        pos = None if self.viewer_mode else self.store.get("position")
        last = self.store.last_bar_ts()
        age = (time.time() - last) / 60.0 if last else None
        lines = ["الحالة:",
                 text_ar.calib_line(calib, self.cfg),
                 "شمعة الفيد الأخيرة: %s" % ("لسه مفيش بيانات" if not last else
                                             datetime.fromtimestamp(last, self.tz).strftime("%d/%m %H:%M")),
                 "عدد الشموع المخزنة: %d" % self.store.count_bars(),
                 "خطة الصبح: %s | ملخص اليوم: %s" % (self.cfg["plan_time"], self.cfg["eod_time"]),
                 "التنبيهات: %s" % ("مقفولة" if self.cfg["muted"] else "شغالة")]
        if age is not None and age > 90:
            lines.append("⚠️ الفيد متأخر %.0f دقيقة، التنبيهات ممكن تكون متأخرة." % age)
        if not self.viewer_mode:
            if pos:
                lines.append("صفقة مسجلة: %s من %s" % (pos["side"], text_ar.p(pos["entry"])))
            else:
                lines.append("مفيش صفقة مسجلة.")
        self.send_text("\n".join(lines), chat_id)

    # ------------------------------------------------------------ calibration
    def apply_calibration(self, ref_price, method, chat_id=None):
        if self.feed_suspect():
            # a wrong offset would persist and move every level he sees
            self.send_text("مش هعاير على فيد مش متسق، لأن الفرق هيفضل محفوظ ويلخبط كل المستويات.\n"
                           "ابعت الرقم تاني بعد ما الفيد يرجع.", chat_id)
            return False
        quote = feed.live_price()
        if not quote:
            self.send_text("مش لاقي سعر من الفيد دلوقتي عشان أعاير. جرب بعد دقيقة.", chat_id)
            return False
        offset = float(ref_price) - float(quote["price"])
        band = float(self.cfg["calibration_sane_band"])
        if abs(offset) > band:
            self.send_text("الرقم %s بعيد عن فيد السوق (%s) بفرق %.0f نقطة، ده مش فرق معايرة. راجع الرقم."
                           % (text_ar.p(ref_price), text_ar.p(quote["price"]), abs(offset)), chat_id)
            return False
        self.store.set("calibration", {"offset": offset, "ref_price": float(ref_price),
                                       "feed_price": float(quote["price"]),
                                       "symbol": self.cfg["symbol"],
                                       "ts": time.time(), "method": method})
        self.send_text("تمت المعايرة. الفرق بين فيد السوق وشارتك %+.2f نقطة، وكل الأرقام من دلوقتي على مقياس شارتك."
                       % offset, chat_id)
        return True

    def calib(self):
        """His calibration, but only for the instrument it was measured on.

        Gold's offset applied to a Nasdaq chart would move every level by a
        number that means nothing, so a calibration made on another symbol (or
        an older one that never recorded its symbol) reads as none, and the bot
        asks for a fresh price instead of guessing.
        """
        calib = self.store.get("calibration")
        if not calib:
            return None
        if calib.get("symbol") != self.cfg["symbol"]:
            return None
        return calib

    def pushes_gated(self):
        """True while nothing may be pushed on his own: no calibration for this symbol.

        Until he gives a price off his USTEC chart every number is on the
        feed's scale, which is not his. His own commands still answer (the
        chart says "feed scale"); the bot just does not speak first.
        """
        return bool(self.cfg.get("require_calibration", False)) and self.calib() is None

    def do_pos(self, args, chat_id=None):
        try:
            side = (args[0] or "").lower()
            side = {"شراء": "long", "بيع": "short", "buy": "long", "sell": "short"}.get(side, side)
            entry, stop, target = float(args[1]), float(args[2]), float(args[3])
            lot = float(args[4]) if len(args) > 4 else 0.01
        except Exception:
            self.send_text("الصيغة: /pos long 3792.0 3765.0 3810.0 0.03\n(النوع، الدخول، الستوب، الهدف، اللوت)", chat_id)
            return
        if side not in ("long", "short"):
            self.send_text("النوع لازم يكون long أو short.", chat_id)
            return
        if (side == "long" and stop >= entry) or (side == "short" and stop <= entry):
            self.send_text("الستوب في الاتجاه الغلط بالنسبة للدخول. راجع الأرقام.", chat_id)
            return
        try:
            current = self.snapshot()["verdict"].get("state")
        except Exception:
            current = None
        # his stop is his: a new /pos clears any trailed level the record had
        self.store.set("trail_touch", {})
        self.store.set("position", {"side": side, "entry": entry, "stop": stop,
                                    "target": target, "lot": lot, "ts": time.time(),
                                    "plan_verdict": current, "trail": None,
                                    "frame": self.trail_frame()})
        quote = feed.live_price()
        calib = self.calib()
        offset = float(calib.get("offset", 0.0)) if calib else 0.0
        price_his = (quote["price"] + offset) if quote else entry
        lines = ["سجلت الصفقة. هتابعها معاك."]
        if self.feed_suspect():
            lines.append("مش هحسبلك موقعها من السعر دلوقتي، الفيد مش متسق.")
        else:
            lines.extend(text_ar.position_block(self.store.get("position"), price_his, self.cfg))
        week_n = self.trades_this_week()
        lines.append("")
        if week_n > 2:
            lines.append("⛔ دي الصفقة رقم %d في الأسبوع، وانت مسموح بـ 2 بس. خلصت حصتك." % week_n)
        elif week_n == 2:
            lines.append("⚠️ دي تاني صفقة في الأسبوع، ودي حصتك كلها. مفيش تالتة.")
        else:
            lines.append("الصفقات في الأسبوع ده: %d من 2." % week_n)
        self.send_text("\n".join(lines), chat_id)

    # ---------------------------------------------------------------- alerts
    @staticmethod
    def _event_price(ev):
        if ev.get("level") and isinstance(ev["level"], dict):
            return ev["level"].get("price")
        if ev.get("price") is not None:
            return ev["price"]
        return None

    def group_events(self, events, cluster_points=6.0):
        """Merge events that sit in the same price zone, keep structural ones apart."""
        singles, priced = [], []
        for ev in events:
            price = self._event_price(ev)
            if ev["type"] == "crt" or price is None:
                singles.append(ev)
                continue
            priced.append((float(price), ev))
        priced.sort(key=lambda item: item[0])
        clusters = []
        for price, ev in priced:
            if clusters and price - clusters[-1]["high"] <= cluster_points:
                clusters[-1]["events"].append(ev)
                clusters[-1]["high"] = price
            else:
                clusters.append({"low": price, "high": price, "events": [ev]})
        return clusters, singles

    def drop_crt_entry_zones(self, clusters, singles, pad=6.0):
        """A CRT message already names its entry gap, so do not repeat it as a zone."""
        bands = []
        for ev in singles:
            if ev.get("type") != "crt":
                continue
            fvg = (ev.get("rung") or {}).get("fvg")
            if fvg:
                bands.append((float(fvg["bot"]) - pad, float(fvg["top"]) + pad))
        if not bands:
            return clusters
        kept = []
        for cluster in clusters:
            types = {e["type"] for e in cluster["events"]}
            inside = all(any(lo <= float(self._event_price(e) or 0) <= hi for lo, hi in bands)
                         for e in cluster["events"])
            if types == {"fvg_retest"} and inside:
                self.log("zone folded into CRT entry: %.1f-%.1f" % (cluster["low"], cluster["high"]))
                continue
            kept.append(cluster)
        return kept

    def drop_repeated_gap_zones(self, clusters, cooldown=45 * 60, pad=2.0):
        """Price grinding inside one gap cluster must not ping him every cycle."""
        last = self.store.get("gap_zone_last") or {}
        if last.get("high") is None or (time.time() - float(last.get("ts") or 0)) >= cooldown:
            return clusters
        kept = []
        for cluster in clusters:
            if {e["type"] for e in cluster["events"]} != {"fvg_retest"}:
                kept.append(cluster)
                continue
            lo, hi = float(cluster["low"]) - pad, float(cluster["high"]) + pad
            if lo <= float(last["high"]) and hi >= float(last["low"]):
                self.log("gap zone inside the last one, held: %.1f-%.1f" % (cluster["low"], cluster["high"]))
                continue
            kept.append(cluster)
        return kept

    def warn_stress(self, snap):
        """Say the feed is out of step once per episode, not every cycle."""
        if self.store.get("stress_active"):
            return False
        bundle = snap.get("bundle") or {}
        age = bundle.get("_newest_age_s") or 0
        gap = bundle.get("_gap_to_spot")
        rows = ["الداتا مش متسقة دلوقتي.",
                "آخر كاندل عمره %d دقيقة، والسعر بعيد عنه %s نقطة." % (age // 60, "%.0f" % gap if gap is not None else "?")]
        rows.append("مش هبعت تنبيهات مستويات لحد ما ترجع تتظبط، عشان ما أديكش مستوى مش موجود على شارتك.")
        text = "\n".join(rows)
        self.broadcast_text(text)
        sent_log = self.store.get("sent_log") or []
        sent_log.append({"ts": int(time.time()), "kind": "stress", "line": "data out of step",
                         "text": text})
        self.store.set("sent_log", sent_log[-30:])
        self.store.set("stress_active", True)
        self.log("stress warning sent: %s" % bundle.get("_stress_reason"))
        return True

    def hold_feed(self, exc):
        """Log a cycle that could not read bars, and say why once per episode."""
        self.log("alerts held: no bars (%r)" % (exc,))
        missed = self.store.get("missed_log") or []
        missed.append({"ts": int(time.time()), "reason": "feed",
                       "line": "مفيش بارات في الدورة", "text": "الفيد مش راد"})
        self.store.set("missed_log", missed[-30:])
        self._outage_note(True)
        self.warn_feed_down()

    def warn_feed_down(self):
        """One line per outage: he should not read silence as a quiet market."""
        if self.store.get("stress_active"):
            return False
        text = "\n".join([
            "الفيد مش راد خالص دلوقتي.",
            "مش هبعت تنبيهات مستويات لحد ما يرجع، عشان ما أديكش مستوى مش موجود على شارتك."])
        self.broadcast_text(text)
        sent_log = self.store.get("sent_log") or []
        sent_log.append({"ts": int(time.time()), "kind": "stress", "line": "feed down", "text": text})
        self.store.set("sent_log", sent_log[-30:])
        self.store.set("stress_active", True)
        return True

    def alerts_check(self, max_messages=2):
        """One alert cycle. Events in the same zone become one message."""
        if self.pushes_gated():
            self.log("alerts held: no calibration on this symbol yet")
            return []
        if not self.cfg.get("chat_id"):
            self.log("no chat id yet")
            return 0
        self.news_check()
        try:
            snap = self.snapshot("cycle")
        except Exception as exc:  # noqa: BLE001
            # a cycle with no bars is a hold, not silence: it is logged where
            # /audit can show it, and he hears the reason once per episode
            self.hold_feed(exc)
            return []
        self.trail_stop(snap)
        self.auto_close_check(snap)
        snap["pos"] = self.store.get("position")
        events = alerts_mod.detect(self.store, snap["bundle"], snap["lvl"], self.cfg,
                                   snap["price_his"], snap["pos"],
                                   offset=snap.get("offset") or 0.0)
        events.extend(self.fvg_events(snap))
        events.extend(self.crt_events(snap))
        events.extend(self.fvg_retest_events(snap))
        events.extend(self.asia_events(snap))
        if not snap["bundle"].get("_stressed") and self.store.get("stress_active"):
            self.store.set("stress_active", False)   # feed is back in step, next episode warns again
            self.log("feed back in step")
        if snap["bundle"].get("_stressed"):
            self._outage_note(True)
            self.warn_stress(snap)
            # the warning already promised him no alerts until the feed is back
            # in step, and a CRT's stop and target come off those same levels
            events = []
        else:
            events = self._drop_outage_replay(events, self._outage_note(False))
        if snap.get("blackout"):
            events = self._hold_blackout(events, snap["blackout"])
        if self.cfg["muted"]:
            for ev in events:
                self.store.alert_mark(ev["key"])
            return 0
        if not events:
            return 0

        today = self.store.get("today_events", []) or []
        clusters, singles = self.group_events(events)

        clusters = self.drop_crt_entry_zones(clusters, singles)
        clusters = self.drop_repeated_gap_zones(clusters)
        messages = []
        viewer_text = {}   # the version a viewer gets, where his position is in the text
        held = []          # missed or gone entries: logged and kept for /why, never pushed
        dropped = []       # a single price is not a zone: no stop to place
        for ev in singles:  # CRT completions stand on their own
            if ev["type"] == "crt":
                body = text_ar.crt_alert(ev["rung"], snap["lvl"]["levels"], time.time(), snap["price_his"])
                full = text_ar.crt_alert_full(ev["rung"], snap["lvl"]["levels"])
                if not crt_mod.stop_beyond_sweep(ev["rung"]):
                    # the stop sits inside the wick that made the setup: his
                    # call at 03:15 is that price never hit it. Held and
                    # counted until he states the exact stop rule.
                    sweep = crt_mod.sweep_extreme(ev["rung"])
                    held.append(("stop_inside_sweep",
                                 "CRT %s %s | entry %s stop %s sweep %s gap %s" % (
                                     ev["rung"]["htf"], ev["rung"].get("direction"),
                                     text_ar.p(crt_mod.entry_price(ev["rung"], snap["price_his"])),
                                     text_ar.p(ev["rung"].get("stop")), text_ar.p(sweep),
                                     text_ar.p(abs(float(ev["rung"]["stop"]) - float(sweep)))),
                                 body, full, [ev["key"]]))
                    continue
                entry = crt_mod.entry_price(ev["rung"], snap["price_his"])
                if not crt_mod.entry_side_ok(ev["rung"].get("direction"), entry,
                                             ev["rung"].get("stop")):
                    # the named entry sits at or past its own stop: the feed's
                    # close gap put it there. Counted in the held log, never sent.
                    held.append(("entry_beyond_stop",
                                 "CRT %s %s | entry %s stop %s gap %s" % (
                                     ev["rung"]["htf"], ev["rung"].get("direction"),
                                     text_ar.p(entry), text_ar.p(ev["rung"].get("stop")),
                                     text_ar.p(abs(float(entry) - float(ev["rung"]["stop"])))),
                                 body, full, [ev["key"]]))
                    continue
                if text_ar.setup_spent(ev["rung"], snap["price_his"]):
                    held.append(("spent_setup",
                                 "CRT %s %s" % (ev["rung"]["htf"], ev["rung"]["direction"]),
                                 text_ar.crt_alert(ev["rung"], snap["lvl"]["levels"], time.time(), snap["price_his"]),
                                 text_ar.crt_alert_full(ev["rung"], snap["lvl"]["levels"]),
                                 [ev["key"]]))
                    continue
                if text_ar.entry_left_nothing(ev["rung"].get("direction"), snap["price_his"],
                                              ev["rung"].get("stop"), ev["rung"].get("target")):
                    # left unmarked on purpose: a return to the entry fires fresh
                    held.append(("entry_gone",
                                 "CRT %s %s" % (ev["rung"]["htf"], ev["rung"]["direction"]),
                                 text_ar.crt_alert(ev["rung"], snap["lvl"]["levels"], time.time(), snap["price_his"]),
                                 text_ar.crt_alert_full(ev["rung"], snap["lvl"]["levels"]),
                                 [ev["key"]]))
                    continue
                plain_body = body
                pos = snap.get("pos") or {}
                rung_dir = ev["rung"].get("direction")
                if pos.get("side") and rung_dir and rung_dir != pos["side"]:
                    body = text_ar.against_position(rung_dir, pos["side"]) + "\n" + body
                self.store.set("last_crt_frame", {"frame": ev["rung"]["htf"], "ts": int(time.time())})
                crt_line = "CRT %s (دخول %s) %s" % (ev["rung"]["htf"], ev["rung"]["ltf"], ev["rung"]["direction"])
                viewer_text[crt_line] = plain_body
                messages.append(("crt", body, crt_line, None, full))
            elif ev["type"] in ("near_stop", "near_target", "near_trail"):
                short = text_ar.alert_text(ev["type"], ev["price"], snap["price_his"], "")
                messages.append((ev["type"], short, short.split("\n")[0], None, short))
        for cluster in clusters:
            priority = "stop" if any(e["type"] in ("near_stop", "near_target", "near_trail")
                                      for e in cluster["events"]) else "zone"
            log_line = "منطقة %.1f - %.1f (%d أحداث)" % (cluster["low"], cluster["high"], len(cluster["events"]))
            band_low, band_high = text_ar.zone_band(cluster)
            if priority == "zone" and (band_low is None or (band_high - band_low) <= 0):
                # a single price is not a zone: there is no stop to place, so
                # there is no message to send. Width is not a rule any more.
                dropped.append(log_line)
                continue
            # an entry already gone is not an alert: it would read as a signal
            # arriving late, which is the complaint we are fixing
            hold = (text_ar.zone_hold_reason(cluster, snap["price_his"], snap["lvl"]["levels"],
                                             snap["bundle"], snap.get("offset") or 0.0,
                                             rungs=(snap.get("crt") or {}).get("rungs"), need_crt=True)
                    if priority == "zone" else None)
            tied = (text_ar.zone_crt_tie(cluster, snap["price_his"], (snap.get("crt") or {}).get("rungs"))
                    if priority == "zone" else None)
            if hold:
                held.append((hold, log_line,
                             text_ar.zone_alert(cluster, snap["price_his"],
                                                snap["lvl"]["levels"], time.time(), rung=tied),
                             text_ar.zone_alert_full(cluster, snap["price_his"], snap["lvl"]["levels"], rung=tied),
                             [e["key"] for e in cluster["events"]]))
                continue
            messages.append((priority, text_ar.zone_alert(cluster, snap["price_his"],
                                                       snap["lvl"]["levels"], time.time(), rung=tied),
                             log_line,
                             cluster,
                             text_ar.zone_alert_full(cluster, snap["price_his"], snap["lvl"]["levels"], rung=tied)))
        # stops and targets first, then structural, then zones
        order = {"near_stop": 0, "near_target": 0, "near_trail": 0, "stop": 0, "crt": 1, "zone": 2}
        messages.sort(key=lambda item: order.get(item[0], 3))

        sent = 0
        held_keys = {k for _, _, _, _, keys in held for k in keys}
        for ev in events:
            today.append(ev["type"])       # the day still tells the story
            if ev["key"] in held_keys:
                continue                   # left unmarked: valid again = new alert
            self.store.alert_mark(ev["key"])
        for kind, text, log_line, cluster, full in messages:
            if sent >= max_messages:
                self.log("alert withheld by cap: %s" % log_line)
                continue
            self.send_text(text)
            self.store.set("last_why", {"ts": time.time(), "text": full})
            if kind not in ("near_stop", "near_target", "near_trail"):
                # his position stays out of what a viewer receives or can ask for
                for v in self.viewers():
                    self.send_text(viewer_text.get(log_line, text), v)
                self.store.set("last_why_pub", {"ts": time.time(), "text": full})
            sent_log = self.store.get("sent_log") or []
            sent_log.append({"ts": int(time.time()), "kind": kind, "line": log_line,
                             "text": text,
                             "events": [{"type": e.get("type"), "tf": e.get("tf") or (e.get("level") or {}).get("tf"),
                                         "label": (e.get("level") or {}).get("label")}
                                        for e in ((cluster or {}).get("events") or [])][:6]})
            self.store.set("sent_log", sent_log[-30:])
            self.log("alert sent: %s" % log_line)
            sent += 1
            if cluster and {e["type"] for e in cluster["events"]} == {"fvg_retest"}:
                self.store.set("gap_zone_last", {"low": cluster["low"], "high": cluster["high"],
                                                 "ts": time.time()})
        for log_line in dropped:
            self.log("dropped, one price is not a zone, no stop to place: %s" % log_line)
        for reason, log_line, text, full, keys in held:
            self.log("held, entry already gone (%s): %s" % (reason, log_line))
            self.store.set("last_why", {"ts": time.time(), "text": full, "held": reason})
            self.store.set("last_why_pub", {"ts": time.time(), "text": full, "held": reason})
            missed = self.store.get("missed_log") or []
            missed.append({"ts": int(time.time()), "reason": reason, "line": log_line,
                           "text": text})
            self.store.set("missed_log", missed[-30:])
        self.store.set("today_events", today[-30:])
        return sent

    # ------------------------------------------------------- outage bookkeeping
    def _hold_blackout(self, events, blackout):
        """No new side inside a high-impact news window: log it, do not push it.

        The keys are left unmarked on purpose, so a setup that is still valid
        when the window closes fires then.
        """
        title = (blackout or {}).get("title") or "news"
        keep = []
        logged = self.store.get("blackout_logged") or {}
        now = int(time.time())
        for ev in events:
            if ev.get("type") not in ENTRY_EVENT_TYPES:
                keep.append(ev)
                continue
            if now - int(logged.get(ev.get("key") or ev.get("type"), 0)) > 12 * 3600:
                logged[ev.get("key") or ev.get("type")] = now
                missed = self.store.get("missed_log") or []
                missed.append({"ts": now, "reason": "blackout",
                               "line": "%s / %s" % (ev.get("type"), title), "text": ""})
                self.store.set("missed_log", missed[-30:])
                self.log("held, news blackout (%s): %s" % (title, ev.get("type")))
        self.store.set("blackout_logged", logged)
        return keep

    def _outage_note(self, active):
        """Remember when the feed was out of step, and hand the window back."""
        win = self.store.get("feed_outage") or {}
        now = int(time.time())
        if active:
            win["start"] = win.get("start") or now
            win["end"] = now
            self.store.set("feed_outage", win)
            return None
        if win:
            self.store.set("feed_outage", None)
        return win or None

    @staticmethod
    def _trigger_ts(ev):
        """When the thing this event reports on actually happened."""
        kind = ev.get("type")
        if kind == "crt":
            rung = ev.get("rung") or {}
            if rung.get("candle2_ts"):
                return float(rung["candle2_ts"]) + feed.TF_SECONDS.get(rung["htf"], 0)
            return None
        bar = ev.get("bar")
        tf = ev.get("tf") or (ev.get("level") or {}).get("watch_tf")
        if bar and tf in feed.TF_SECONDS:
            return float(bar[0]) + feed.TF_SECONDS[tf]
        return None      # a live-price event: fresh whenever it is seen

    def _drop_outage_replay(self, events, win):
        """Setups that completed while the feed was down are logged, not pushed."""
        if not win or not events:
            return events
        start, end = win.get("start"), win.get("end")
        keep = []
        for ev in events:
            ts = self._trigger_ts(ev)
            if ts is not None and start and end and start <= ts <= end:
                self.store.alert_mark(ev["key"])
                missed = self.store.get("missed_log") or []
                missed.append({"ts": int(time.time()), "reason": "outage",
                               "line": ev["type"], "text": ""})
                self.store.set("missed_log", missed[-30:])
                self.log("outage replay dropped: %s" % ev["type"])
                continue
            keep.append(ev)
        return keep

    def crt_events(self, snap):
        """A rung of the ladder that just closed candle two back inside its range."""
        out = []
        for rung in (snap.get("crt") or {}).get("rungs", []):
            if not rung.get("complete"):
                continue
            if not crt_mod.stop_intact(rung, snap["price_his"]):
                continue
            key = "crt|%s|%d" % (rung["htf"], int(rung["candle2_ts"]))
            if self.store.alert_seen(key, 12 * 3600):
                continue
            out.append({"type": "crt", "level": {"label": "%s نازل %s" % (rung["htf"], rung["ltf"]),
                                                 "price": rung["crh"] if rung["sweep_side"] == "high" else rung["crl"]},
                        "rung": rung, "key": key})
        return out

    def fvg_retest_events(self, snap):
        """Price coming back to an unfilled gap on an entry frame."""
        out = []
        band = float(self.cfg["approach_points"])
        price = snap["price_his"]
        for tf in ("15m", "5m"):
            for gap in levels_mod.find_fvgs(feed.closed_bars(snap["bundle"], tf), max_age=90,
                                            min_gap=levels_mod.MIN_GAP_POINTS, keep=6):
                top = gap["top"] + snap["offset"]
                bot_edge = gap["bot"] + snap["offset"]
                if bot_edge - band <= price <= top + band:
                    key = "fvgretest|%s|%d" % (tf, int(gap["born"]))
                    if self.store.alert_seen(key, 12 * 3600):
                        continue
                    out.append({"type": "fvg_retest", "key": key,
                                "level": {"label": "فجوة على %s" % tf, "price": (top + bot_edge) / 2.0,
                                          "top": top, "bot": bot_edge, "tf": tf,
                                          "up": gap["kind"] == "fvg_up"}})
        return out

    def asia_events(self, snap):
        """First touch of the Asia range once it is set."""
        asia = snap.get("asia")
        if not asia or not asia.get("complete"):
            return []
        price = snap["price_his"]
        out = []
        day = datetime.fromtimestamp(asia["start"], self.tz).strftime("%Y-%m-%d")
        if time.time() - asia["end"] > 4 * 3600:
            return []
        if price >= asia["high"]:
            out.append({"type": "asia_touch", "key": "asia|high|%s" % day,
                        "level": {"label": "قمة رينج آسيا", "price": asia["high"], "side": "high"}})
        if price <= asia["low"]:
            out.append({"type": "asia_touch", "key": "asia|low|%s" % day,
                        "level": {"label": "قاع رينج آسيا", "price": asia["low"], "side": "low"}})
        return out

    def poll_once(self, wait_seconds=15):
        if not self.tg:
            return 0
        offset = self.store.get("tg_offset")
        res = self.tg.get_updates(offset=offset, timeout=wait_seconds)
        if not res.get("ok"):
            self.log("poll error: %s" % res.get("error"))
            return 0
        handled = 0
        log = self.store.get("update_log", []) or []
        for upd in res.get("result") or []:
            self.store.set("tg_offset", upd["update_id"] + 1)
            msg = upd.get("message") or {}
            log.append({"ts": int(time.time()), "chat": (msg.get("chat") or {}).get("id"),
                        "text": (msg.get("text") or ("[%s]" % ", ".join(k for k in ("photo", "callback_query") if k in upd or k in msg)))[:200]})
            self.store.set("update_log", log[-30:])
            try:
                self.handle_update(upd)
                handled += 1
            except Exception:
                self.log("update failed:\n" + traceback.format_exc())
        return handled

    # ------------------------------------------------------- ledger and news
    def week_start_ts(self):
        from datetime import timedelta
        now = datetime.now(self.tz)
        monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        return monday.timestamp()

    def trades_this_week(self):
        start = self.week_start_ts()
        ledger = self.store.get("ledger", []) or []
        closed = [t for t in ledger if float(t.get("opened_ts") or 0) >= start]
        pos = self.store.get("position")
        open_now = 1 if pos and float(pos.get("ts") or 0) >= start else 0
        return len(closed) + open_now

    def close_position(self, exit_price, reason, chat_id=None):
        pos = self.store.get("position")
        if not pos:
            self.send_text("مفيش صفقة مسجلة عشان أقفلها.", chat_id)
            return None
        if exit_price is None:
            if self.feed_suspect():
                self.send_text("مش هقفل على سعر مش مضمون. ابعت سعر الخروج: /close 3785.0", chat_id)
                return None
            quote = feed.live_price()
            calib = self.calib()
            offset = float(calib.get("offset", 0.0)) if calib else 0.0
            if not quote:
                self.send_text("مش لاقي سعر عشان أقفل عليه. ابعت سعر الخروج: /close 3785.0", chat_id)
                return None
            exit_price = quote["price"] + offset
        side = 1 if pos["side"] == "long" else -1
        points = (float(exit_price) - pos["entry"]) * side
        risk = abs(pos["entry"] - pos["stop"])
        trade = dict(pos)
        trade.update({"exit": float(exit_price), "points": points,
                      "r": (points / risk) if risk else 0.0, "reason": reason,
                      "opened_ts": pos.get("ts") or time.time(), "closed_ts": time.time()})
        ledger = self.store.get("ledger", []) or []
        ledger.append(trade)
        self.store.set("ledger", ledger)
        self.store.set("position", None)
        per_point = float(self.cfg["usd_per_point_per_lot"] or 0)
        usd = points * float(pos.get("lot", 0.01)) * per_point
        if per_point:
            rows = ["اتقفلت الصفقة (%s)." % reason,
                    "%s نقطة، حوالي %s دولار، و %.2f R." % ("%+.1f" % points, "%.2f" % abs(usd), trade["r"]),
                    "عدد الصفقات في السجل: %d" % len(ledger)]
        else:
            rows = ["اتقفلت الصفقة (%s)." % reason,
                    "%s نقطة، و %.2f R." % ("%+.1f" % points, trade["r"]),
                    "عدد الصفقات في السجل: %d" % len(ledger),
                    "قيمة النقطة على العقد بتاعك لسه مش عندي، فمش هحسبلك دولار غلط."]
        if chat_id is None:
            rows.append("الرقم ده محسوب على مستوى %s، مش على تنفيذك انت. "
                        "لو قفلتها بنفسك ابعت /close والسعر وأنا أصلحه." %
                        ("الهدف" if reason == "الهدف اتضرب" else "الستوب"))
        self.send_text("\n".join(rows), chat_id)
        self.maybe_review(chat_id)
        return trade

    def trail_frame(self):
        """The CRT frame his stop trails on: the last alert's, else the 1h."""
        last = self.store.get("last_crt_frame") or {}
        frame = last.get("frame")
        if frame and (time.time() - float(last.get("ts") or 0)) < 12 * 3600:
            return frame
        return "1h"

    def trail_stop(self, snap):
        """Propose a trailed level from the range candle: below CRL for a long,
        above CRH for a short, rewritten on each closed candle of that frame,
        one way only.

        The level lives in its own field. The stop he typed with /pos stays
        where he put it: this is a level the record proposes, not a change he
        made on his platform, so the two numbers are never mixed.
        """
        pos = self.store.get("position")
        if not pos or pos.get("side") not in ("long", "short"):
            return None
        frame = pos.get("frame") or self.trail_frame()
        bars = feed.closed_bars(snap["bundle"], frame)
        if not bars:
            return None
        off = snap.get("offset") or 0.0
        last = bars[-1]
        price = float(snap["price_his"])
        base = pos.get("trail")
        base = float(base) if base is not None else float(pos["stop"])
        if pos["side"] == "long":
            candidate = float(last[3]) + off      # CRL of the active range candle
            if candidate <= base + 0.01 or candidate >= price:
                return None
        else:
            candidate = float(last[2]) + off      # CRH of the active range candle
            if candidate >= base - 0.01 or candidate <= price:
                return None
        pos["trail"] = round(candidate, 2)
        pos["trail_frame"] = frame
        self.store.set("position", pos)
        moves = self.store.get("stop_moves") or []
        moves.append({"ts": int(time.time()), "side": pos["side"], "from": base,
                      "to": pos["trail"], "frame": frame, "typed": pos["stop"]})
        self.store.set("stop_moves", moves[-40:])
        self.log("trail moved on %s: %.2f -> %.2f (his typed stop %.2f)" % (
            frame, base, pos["trail"], pos["stop"]))
        self.send_text(text_ar.stop_moved_line(pos["entry"], pos["trail"], pos["side"]))
        return pos["trail"]

    def auto_close_check(self, snap):
        pos = snap["pos"]
        if not pos:
            return None
        price = snap["price_his"]
        side = 1 if pos["side"] == "long" else -1
        if (price - pos["stop"]) * side <= 0:
            return self.close_position(price, "الستوب اللي انت كتبته اتمس", None)
        trail = pos.get("trail")
        if trail is not None and (price - float(trail)) * side <= 0:
            return self.trail_touch(pos, float(trail))
        if pos.get("target") and (pos["target"] - price) * side <= 0:
            return self.close_position(price, "الهدف اتضرب", None)
        return None

    def trail_touch(self, pos, level):
        """The trailed level was touched. That is not his trade closing.

        The level is one this record proposed; whether he is out on his platform
        is his to say, so nothing is booked and the position stays open.
        """
        seen = self.store.get("trail_touch") or {}
        key = "%s|%.2f" % (pos.get("side"), level)
        if seen.get(key):
            return None
        seen[key] = int(time.time())
        self.store.set("trail_touch", seen)
        self.send_text(text_ar.trail_touched_line(level, pos["entry"], pos["side"], pos["stop"]))
        today = self.store.get("today_events", []) or []
        today.append("الستوب المتحرك (%s) اتمس في سجلي" % text_ar.p(level))
        self.store.set("today_events", today[-30:])
        self.log("trail touched at %.2f, position kept open, his typed stop %.2f" % (
            level, pos["stop"]))
        return None

    def news_check(self):
        try:
            events = news_mod.upcoming(self.store, 25, 40, log=self.log)
        except Exception as exc:  # noqa: BLE001
            self.log("news feed failed: %r" % (exc,))
            return 0
        groups = {}
        for event in events:
            groups.setdefault(int(event["ts"]) // 60, []).append(event)
        sent = 0
        for _, group in sorted(groups.items()):
            fresh = [e for e in group
                     if not self.store.alert_seen("news|%s|%d" % (e["title"], int(e["ts"])), 12 * 3600)]
            if not fresh:
                continue
            for event in fresh:
                self.store.alert_mark("news|%s|%d" % (event["title"], int(event["ts"])))
            when = datetime.fromtimestamp(fresh[0]["ts"], self.tz).strftime("%H:%M")
            if len(fresh) == 1:
                self.broadcast_text(text_ar.news_text(fresh[0], when))
            else:
                self.broadcast_text(text_ar.news_bundle(fresh, when))
            self.log("news alert: %s" % ", ".join(e["title"] for e in fresh))
            sent += 1
        return sent

    def maybe_review(self, chat_id=None):
        ledger = self.store.get("ledger", []) or []
        done = len(ledger)
        reviewed = int(self.store.get("review_at_count") or 0)
        if done >= 30 and done - reviewed >= 30:
            self.send_text(text_ar.review_text(ledger, self.tz), chat_id)
            self.store.set("review_at_count", done)
            self.log("review sent at %d trades" % done)
            return True
        return False

    # ---------------------------------------------------------------- update
    def asks_direction(self, text):
        """A short question about the side is a question, not a typo."""
        t = (text or "").replace("أ", "ا").replace("إ", "ا").replace("ة", "ه")
        if len(t) > 40:
            return False
        return any(w in t for w in ("اتجاه", "شرا", "شراء", "بيع", "شاري", "بايع"))

    def handle_update(self, upd):
        if "callback_query" in upd:
            cq = upd["callback_query"]
            data = cq.get("data") or ""
            chat_id = ((cq.get("message") or {}).get("chat") or {}).get("id")
            self.tg.answer_callback(cq["id"])
            configured = self.cfg.get("chat_id")
            if not configured or chat_id is None or int(configured) != int(chat_id):
                self.log("ignored button tap from foreign chat %s" % chat_id)
                return
            if data.startswith("calib:"):
                value = data.split(":", 1)[1]
                if value == "no":
                    self.send_text("تمام. ابعت السعر كرقم في رسالة لوحده، زي 3783.45.", chat_id)
                else:
                    self.apply_calibration(float(value), "photo", chat_id)
            return

        msg = upd.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        if chat_id is None:
            return
        configured = self.cfg.get("chat_id")
        if configured and int(configured) != int(chat_id):
            # anyone can find a bot by its username: only the owner's chat is served,
            # plus one named read-only viewer
            if self.is_viewer_message(msg, chat_id):
                self.handle_viewer(msg, chat_id)
                return
            self.log("ignored message from foreign chat %s" % chat_id)
            return
        if not configured:
            self.cfg.set("chat_id", chat_id)

        if msg.get("photo"):
            self.handle_photo(msg, chat_id)
            return

        text = (msg.get("text") or "").strip()
        if not text:
            return

        if not text.startswith("/"):
            numbers = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", text.replace(",", "."))]
            prices = [n for n in numbers if 3000.0 <= n <= 5000.0]
            small = [n for n in numbers if n < 100.0]
            if len(prices) >= 3:
                entry, stop, target = prices[0], prices[1], prices[2]
                side = "long" if stop < entry else "short"
                lot = small[0] if small else 0.01
                self.do_pos([side, entry, stop, target, lot], chat_id)
                return
            if len(prices) == 1:
                self.apply_calibration(prices[0], "typed", chat_id)
                return
            if self.asks_direction(text):
                self.safe(lambda: self.do_direction(chat_id), chat_id)
                return
            self.send_text("مش فاهم. لو دي صفقة ابعت الدخول والستوب والهدف زي: 3792 3765 3810 0.03\n"
                           "ولو معايرة ابعت السعر لوحده زي 3789.45\n/help لكل الأوامر", chat_id)
            return

        parts = text.split()
        head = parts[0].split("@")[0].lower()
        args = parts[1:]

        if head in ("/start", "/help"):
            quote = feed.live_price()
            calib = self.calib()
            self.send_text(text_ar.welcome_text(self.cfg, quote,
                                                (quote["price"] + (calib or {}).get("offset", 0.0)) if quote else None,
                                                calib), chat_id)
        elif head == "/plan":
            self.safe(lambda: self.do_plan(chat_id), chat_id)
        elif head == "/eod":
            self.safe(lambda: self.do_eod(chat_id), chat_id)
        elif head == "/chart":
            tf = args[0] if args else self.cfg["chart_tf"]
            if tf not in feed.TF_SECONDS:
                tf = self.cfg["chart_tf"]
            self.safe(lambda: self.do_chart(chat_id, tf), chat_id)
        elif head == "/price":
            self.safe(lambda: self.do_price(chat_id), chat_id)
        elif head in ("/why", "/ليه"):
            last = self.store.get("last_why") or {}
            body = last.get("text") or "مفيش تنبيه لسه أشرحه."
            if self.feed_suspect():
                body = "ده شرح آخر تنبيه بعته قبل ما الفيد يتلخبط.\n" + body
            self.send_text(body, chat_id)
        elif head in ("/dir", "/direction"):
            self.safe(lambda: self.do_direction(chat_id), chat_id)
        elif head == "/levels":
            self.safe(lambda: self.do_levels(chat_id), chat_id)
        elif head == "/calib":
            if not args:
                self.send_text("ابعت /calib والسعر اللي على شارتك، زي /calib 3783.45", chat_id)
            else:
                try:
                    self.apply_calibration(float(args[0].replace(",", ".")), "typed", chat_id)
                except ValueError:
                    self.send_text("الرقم مش مفهوم. مثال: /calib 3783.45", chat_id)
        elif head == "/pos":
            self.do_pos(args, chat_id)
        elif head == "/close":
            exit_price = None
            if args:
                try:
                    exit_price = float(args[0].replace(",", "."))
                except ValueError:
                    exit_price = None
            self.close_position(exit_price, "يدوي", chat_id)
        elif head == "/status":
            self.safe(lambda: self.do_status(chat_id), chat_id)
        elif head == "/mute":
            self.cfg.set("muted", True)
            self.send_text("قفلت التنبيهات. الخطة والملخص هيفضلوا ييجوا. /unmute للتشغيل.", chat_id)
        elif head == "/unmute":
            self.cfg.set("muted", False)
            self.send_text("شغلت التنبيهات تاني.", chat_id)
        else:
            self.send_text("مش عارف الأمر ده. /help", chat_id)

    def is_viewer_message(self, msg, chat_id):
        """A private chat opened by the one username he named. Nobody else."""
        sender = msg.get("from") or {}
        chat = msg.get("chat") or {}
        name = (sender.get("username") or "").lower()
        if name not in self.VIEWER_USERNAMES:
            return False
        if chat.get("type") != "private" or sender.get("is_bot"):
            return False
        if sender.get("id") is not None and int(sender["id"]) != int(chat_id):
            return False
        if int(chat_id) in self.viewers():
            return True
        self.store.set("viewers", self.viewers() + [int(chat_id)])
        self.log("viewer registered: chat %s" % chat_id)
        return True

    def handle_viewer(self, msg, chat_id):
        """Read-only: the same views he gets, no trades, calibration or mute."""
        text = (msg.get("text") or "").strip()
        head = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""
        args = text.split()[1:] if head else []
        if head not in self.VIEWER_COMMANDS:
            if text or msg.get("photo"):
                self.send_text("إنت متابع للقراءة بس. الأوامر المتاحة: /plan /chart /price /levels /dir /why /status", chat_id)
            return
        if head in ("/start", "/help"):
            self.send_text("ده بوت تحليل ناسداك للقراءة بس. بتوصلك الخطة والتنبيهات والملخص تلقائي.\n"
                           "الأوامر: /plan /chart /price /levels /dir /why /status", chat_id)
        elif head == "/plan":
            self.safe(lambda: self.do_plan(chat_id), chat_id)
        elif head == "/chart":
            tf = args[0] if args else self.cfg["chart_tf"]
            if tf not in feed.TF_SECONDS:
                tf = self.cfg["chart_tf"]
            self.safe(lambda: self.do_chart(chat_id, tf), chat_id)
        elif head == "/price":
            self.safe(lambda: self.do_price(chat_id), chat_id)
        elif head in ("/why", "/ليه"):
            last = self.store.get("last_why_pub") or {}
            self.send_text(last.get("text") or "مفيش تنبيه لسه أشرحه.", chat_id)
        elif head in ("/dir", "/direction"):
            self.safe(lambda: self.do_direction(chat_id), chat_id)
        elif head == "/levels":
            self.safe(lambda: self.do_levels(chat_id), chat_id)
        elif head == "/status":
            self.safe(lambda: self.do_status(chat_id), chat_id)

    def handle_photo(self, msg, chat_id):
        photos = msg["photo"]
        file_id = photos[-1]["file_id"]
        remote = self.tg.get_file_path(file_id)
        if not remote:
            self.send_text("مش عارف أنزل الصورة. جرب تبعتها تاني أو ابعت السعر كرقم.", chat_id)
            return
        local = os.path.join(self.data_dir, "shot_%d.jpg" % int(time.time()))
        try:
            self.tg.download_file(remote, local)
        except Exception:
            self.send_text("تنزيل الصورة فشل. ابعت السعر كرقم زي 3783.45.", chat_id)
            return
        quote = feed.live_price()
        if not quote:
            self.send_text("مش لاقي سعر من الفيد عشان أقارن. جرب بعد دقيقة.", chat_id)
            return
        candidates = ocr_candidates(local)
        band = float(self.cfg["calibration_sane_band"])
        near = [c for c in candidates if abs(c - quote["price"]) <= band]
        if not near:
            self.send_text("مش قادر أقرأ السعر من الصورة بثقة. اكتبلي السعر اللي على الشارت كرقم وأنا أعاير على طول.", chat_id)
            return
        pick = min(near, key=lambda c: abs(c - quote["price"]))
        keyboard = {"inline_keyboard": [[
            {"text": "أيوه، %s" % text_ar.p(pick), "callback_data": "calib:%s" % ("%.2f" % pick)},
            {"text": "لأ", "callback_data": "calib:no"}]]}
        self.tg.send_message(chat_id, "قرأت من الصورة %s. ده السعر اللي على شارتك؟\n(فيد السوق دلوقتي %s)"
                             % (text_ar.p(pick), text_ar.p(quote["price"])), reply_markup=keyboard)

    # ----------------------------------------------------------------- loops
    def safe(self, fn, chat_id=None):
        try:
            return fn()
        except Exception:
            self.log("error:\n" + traceback.format_exc())
            # One apology an hour at most, and none at all while the feed is
            # down: he read the same line three times in seven minutes, which
            # is worse than silence. The log keeps the trace.
            try:
                if self.feed_suspect():
                    return None
                now = time.time()
                if now - float(self.store.get("error_notice_ts") or 0) < 3600:
                    return None
                self.store.set("error_notice_ts", now)
                self.send_text("حصلت مشكلة وأنا بجهز الرد. جرب تاني بعد شوية.", chat_id)
            except Exception:
                pass
            return None

    def bars_loop(self):
        while not self.stop.is_set():
            try:
                if self.cfg.get("feed_provider") != "twelvedata":
                    feed.warm_cache(self.store, self.cfg)
            except Exception:
                self.log("bars refresh failed:\n" + traceback.format_exc())
            self.stop.wait(int(self.cfg["bars_refresh_minutes"]) * 60)

    def alerts_loop(self):
        self.stop.wait(25)
        while not self.stop.is_set():
            self.safe(self.alerts_check)
            self.stop.wait(int(self.cfg["alert_interval_minutes"]) * 60)

    @staticmethod
    def _flush_state(self):
        cb = self.flush_state
        if not callable(cb):
            return
        try:
            cb(force=True)
        except Exception:
            self.log("state flush after a scheduled push failed:\n" + traceback.format_exc())

    @staticmethod
    def _due(now, hhmm, window_minutes):
        try:
            target = now.replace(hour=int(hhmm[:2]), minute=int(hhmm[3:5]),
                                 second=0, microsecond=0)
        except Exception:
            return False
        delta = (now - target).total_seconds() / 60.0
        return 0 <= delta <= window_minutes

    def scheduler_loop(self):
        while not self.stop.wait(30):
            now = datetime.now(self.tz)
            day = now.strftime("%Y-%m-%d")
            if (self.cfg["send_morning_plan"] and self.store.get("last_plan_day") != day
                    and self._due(now, self.cfg["plan_time"], 90)):
                # the day is only claimed once something actually went out, so a
                # push skipped on a dead feed is retried the moment bars are back
                text = self.safe(self.do_plan)
                self.store.set("last_plan", {"ts": int(time.time()), "sent": bool(text)})
                if text:
                    self.store.set("last_plan_day", day)
                self._flush_state()
            if (self.cfg["send_eod"] and self.store.get("last_eod_day") != day
                    and self._due(now, self.cfg["eod_time"], 120)):
                text = self.safe(self.do_eod)
                self.store.set("last_eod", {"ts": int(time.time()), "sent": bool(text)})
                if text:
                    self.store.set("last_eod_day", day)
                self._flush_state()

    def poll_loop(self):
        offset = self.store.get("tg_offset")
        while not self.stop.is_set():
            res = self.tg.get_updates(offset=offset, timeout=25)
            if not res.get("ok"):
                self.log("poll error: %s" % res.get("error"))
                time.sleep(5)
                continue
            for upd in res.get("result", []):
                offset = upd["update_id"] + 1
                self.store.set("tg_offset", offset)
                try:
                    self.handle_update(upd)
                except Exception:
                    self.log("update failed:\n" + traceback.format_exc())

    def start(self):
        if not self.tg:
            raise SystemExit("no bot token: put it in token.txt (next to run.py) or set GOLDBOT_TOKEN")
        me = self.tg.get_me()
        if not me.get("ok"):
            raise SystemExit("telegram rejected the token: %s" % me.get("error"))
        self.log("connected as @%s" % (me["result"] or {}).get("username"))
        threading.Thread(target=self.bars_loop, daemon=True).start()
        threading.Thread(target=self.scheduler_loop, daemon=True).start()
        threading.Thread(target=self.alerts_loop, daemon=True).start()
        self.poll_loop()
