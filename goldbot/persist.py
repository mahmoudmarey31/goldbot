"""State that survives a restart.

Render's free web service has no disk: the container is thrown away and a new
one starts from the repo. Everything the bot knows about him lives in the
SQLite file (calibration, the open trade, the ledger, the alert dedupe, the
bar caches), so the file itself is copied to Postgres on a timer and read back
at boot.

Only the file is copied, as one row. That keeps the store code and its tests
untouched, and a restart resumes exactly where the last copy was taken.
"""
import hashlib
import os
import shutil
import sqlite3
import tempfile
import threading
import time

TABLE = "goldbot_state"


class FileBlob:
    """A blob store on disk, for tests and for running without Postgres."""

    def __init__(self, path):
        self.path = str(path)

    def load(self):
        if not os.path.exists(self.path):
            return None
        with open(self.path, "rb") as fh:
            return fh.read()

    def save(self, data):
        tmp = self.path + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, self.path)


class PgBlob:
    """The same blob in Postgres, one row, replaced in place."""

    def __init__(self, dsn, table=TABLE):
        self.dsn = dsn
        self.table = table
        self._ready = False

    def _connect(self):
        import psycopg2
        conn = psycopg2.connect(self.dsn, connect_timeout=15)
        if not self._ready:
            with conn.cursor() as cur:
                cur.execute(
                    "CREATE TABLE IF NOT EXISTS %s (id TEXT PRIMARY KEY, "
                    "bytes BYTEA NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"
                    % self.table)
            conn.commit()
            self._ready = True
        return conn

    def load(self):
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT bytes FROM %s WHERE id = 'live'" % self.table)
                row = cur.fetchone()
                return bytes(row[0]) if row and row[0] is not None else None
        finally:
            conn.close()

    def save(self, data):
        import psycopg2.extensions
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                # the table name is concatenated, not %-formatted: a second %s
                # in the same string made psycopg2 read the query as a format
                # with a missing argument, so every save failed
                sql = ("INSERT INTO " + self.table + " (id, bytes, updated_at) "
                       "VALUES ('live', %s, now()) ON CONFLICT (id) DO UPDATE "
                       "SET bytes = EXCLUDED.bytes, updated_at = EXCLUDED.updated_at")
                cur.execute(sql, (psycopg2.Binary(data),))
            conn.commit()
        finally:
            conn.close()


def dump(db_path):
    """A consistent copy of the SQLite file, as bytes."""
    if not os.path.exists(db_path):
        return None
    tmp = os.path.join(tempfile.mkdtemp(), "state.sqlite")
    src = sqlite3.connect(db_path)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)          # safe while the bot is writing
        finally:
            dst.close()
    finally:
        src.close()
    with open(tmp, "rb") as fh:
        data = fh.read()
    shutil.rmtree(os.path.dirname(tmp), ignore_errors=True)
    return data


def looks_healthy(data):
    """Refuse a blob that is not a usable database: a broken restore is worse
    than a cold start, because a cold start still runs."""
    if not data or len(data) < 1024:
        return False
    tmp = os.path.join(tempfile.mkdtemp(), "check.sqlite")
    with open(tmp, "wb") as fh:
        fh.write(data)
    try:
        conn = sqlite3.connect(tmp)
        try:
            row = conn.execute("PRAGMA quick_check").fetchone()
            ok = bool(row and row[0] == "ok")
            if ok:
                conn.execute("SELECT k FROM kv LIMIT 1").fetchall()
            return ok
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return False
    finally:
        shutil.rmtree(os.path.dirname(tmp), ignore_errors=True)


def restore(db_path, blob, log=print):
    """Put the saved state back before anything opens the store."""
    try:
        data = blob.load()
    except Exception as exc:  # noqa: BLE001
        log("state restore failed, starting cold: %r" % (exc,))
        return False
    if not data:
        log("no saved state, starting cold")
        return False
    if not looks_healthy(data):
        log("saved state did not pass its check, starting cold")
        return False
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    tmp = db_path + ".restore"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, db_path)
    for side in (db_path + "-wal", db_path + "-shm"):
        if os.path.exists(side):
            os.remove(side)
    log("state restored (%d bytes)" % len(data))
    return True


class StateSync(threading.Thread):
    """Copy the SQLite file to the blob store when it has changed.

    Debounced to one copy a minute at most: the file is around a megabyte and
    the store is a free Postgres.
    """

    def __init__(self, db_path, blob, every=60, log=print):
        super().__init__(daemon=True)
        self.db_path = db_path
        self.blob = blob
        self.every = every
        self.log = log
        self.stop = threading.Event()
        self.last_mtime = None
        self.last_ts = 0.0
        self.saves = 0
        self.failures = 0
        self.last_error = None

    def _mtime(self):
        """Fingerprint of the database as it is actually being written.

        The store runs SQLite in WAL mode, so a write lands in the -wal sidecar
        and the main file's mtime does not move until a checkpoint. Watching the
        main file alone read as "nothing changed" for the whole life of the
        process: the copier saved once at boot and never again, and every deploy
        restored a state from hours back.
        """
        stamp = []
        for path in (self.db_path, self.db_path + "-wal"):
            try:
                st = os.stat(path)
            except OSError:
                continue
            stamp.append((os.path.basename(path), st.st_mtime_ns, st.st_size))
        return tuple(stamp) or None

    def flush(self, force=True):
        mtime = self._mtime()
        if mtime is None:
            return False
        if not force and mtime == self.last_mtime:
            return False
        if not force and (time.time() - self.last_ts) < self.every:
            return False
        try:
            data = dump(self.db_path)
            if not data:
                return False
            self.blob.save(data)
            self.last_mtime = mtime
            self.last_ts = time.time()
            self.saves += 1
            self.log("state saved (%d bytes)" % len(data))
            return True
        except Exception as exc:  # noqa: BLE001
            self.failures += 1
            self.last_error = repr(exc)[:300]
            self.log("state save failed: %r" % (exc,))
            return False

    def run(self):
        while not self.stop.wait(self.every):
            self.flush(force=False)


def sha(data):
    return hashlib.sha256(data or b"").hexdigest()[:12]
