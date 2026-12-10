"""SQLite store: 1-minute bars, fetched-hour bookkeeping, key/value state, alert dedupe."""
import json
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS bars_1m (ts INTEGER PRIMARY KEY, o REAL, h REAL, l REAL, c REAL, ticks INTEGER);
CREATE TABLE IF NOT EXISTS hours (k TEXT PRIMARY KEY, status TEXT, ts INTEGER);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS alerts (k TEXT PRIMARY KEY, ts INTEGER);
CREATE TABLE IF NOT EXISTS tf_bars (tf TEXT, ts INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, PRIMARY KEY(tf,ts));
CREATE TABLE IF NOT EXISTS tf_meta (tf TEXT PRIMARY KEY, fetched_at INTEGER);
"""


class Store:
    def __init__(self, path):
        self.path = str(path)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.db.commit()

    # ---- bars -------------------------------------------------------------
    def insert_bars(self, rows):
        if not rows:
            return
        with self.lock:
            self.db.executemany(
                "INSERT OR REPLACE INTO bars_1m (ts,o,h,l,c,ticks) VALUES (?,?,?,?,?,?)", rows)
            self.db.commit()

    def bars(self, start_ts, end_ts):
        with self.lock:
            cur = self.db.execute(
                "SELECT ts,o,h,l,c,ticks FROM bars_1m WHERE ts >= ? AND ts < ? ORDER BY ts",
                (int(start_ts), int(end_ts)))
            return [tuple(r) for r in cur.fetchall()]

    def last_bar_ts(self):
        with self.lock:
            row = self.db.execute("SELECT MAX(ts) FROM bars_1m").fetchone()
            return row[0] if row else None

    def count_bars(self):
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM bars_1m").fetchone()[0]

    # ---- timeframe bars (Yahoo / futures cache) ---------------------------
    def tf_bars(self, tf, max_age_seconds):
        with self.lock:
            row = self.db.execute("SELECT fetched_at FROM tf_meta WHERE tf=?", (tf,)).fetchone()
            if not row or (time.time() - row[0]) > max_age_seconds:
                return None
            cur = self.db.execute(
                "SELECT ts,o,h,l,c,v FROM tf_bars WHERE tf=? ORDER BY ts", (tf,))
            return [tuple(r) for r in cur.fetchall()]

    def save_tf_bars(self, tf, rows):
        with self.lock:
            self.db.execute("DELETE FROM tf_bars WHERE tf=?", (tf,))
            if rows:
                self.db.executemany(
                    "INSERT OR REPLACE INTO tf_bars (tf,ts,o,h,l,c,v) VALUES (?,?,?,?,?,?,?)",
                    [(tf,) + tuple(r) for r in rows])
            self.db.execute("INSERT OR REPLACE INTO tf_meta (tf,fetched_at) VALUES (?,?)",
                            (tf, int(time.time())))
            self.db.commit()

    # ---- hour bookkeeping ------------------------------------------------
    def hour_status(self, key):
        with self.lock:
            row = self.db.execute("SELECT status FROM hours WHERE k=?", (key,)).fetchone()
            return row[0] if row else None

    def mark_hour(self, key, status):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO hours (k,status,ts) VALUES (?,?,?)",
                            (key, status, int(time.time())))
            self.db.commit()

    # ---- key/value -------------------------------------------------------
    def get(self, key, default=None):
        with self.lock:
            row = self.db.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row[0])
        except Exception:
            return default

    def set(self, key, value):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO kv (k,v) VALUES (?,?)",
                            (key, json.dumps(value, ensure_ascii=False)))
            self.db.commit()

    def wipe_prices(self, keep_prefixes=()):
        """Drop everything that describes another instrument's prices.

        A gold bar next to a Nasdaq quote is worse than no bar: the ladder would
        print levels 3000 points off his chart and the alerts would fire on them.
        Only price state goes; his trade ledger and the day stamps stay.
        """
        with self.lock:
            for table in ("bars_1m", "tf_bars", "tf_meta", "alerts", "hours"):
                self.db.execute("DELETE FROM %s" % table)
            for (key,) in self.db.execute("SELECT k FROM kv").fetchall():
                if not any(key.startswith(p) for p in keep_prefixes):
                    self.db.execute("DELETE FROM kv WHERE k=?", (key,))
            self.db.commit()

    # ---- alert dedupe ----------------------------------------------------
    def alert_seen(self, key, cooldown_seconds):
        with self.lock:
            row = self.db.execute("SELECT ts FROM alerts WHERE k=?", (key,)).fetchone()
            if not row:
                return False
            return (time.time() - row[0]) < cooldown_seconds

    def alert_mark(self, key):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO alerts (k,ts) VALUES (?,?)",
                            (key, int(time.time())))
            self.db.commit()

    def alert_prune(self, older_than_seconds=7 * 86400):
        with self.lock:
            self.db.execute("DELETE FROM alerts WHERE ts < ?", (int(time.time()) - older_than_seconds,))
            self.db.commit()
