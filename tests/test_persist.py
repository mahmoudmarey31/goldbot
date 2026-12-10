"""State that survives a restart: the copy out, the copy back, and the refusal
of a copy that is not a database."""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from goldbot import persist  # noqa: E402
from goldbot.store import Store  # noqa: E402


def tmpdir():
    return tempfile.mkdtemp(prefix="gbpersist-")


def test_dump_and_restore_keeps_his_state():
    d = tmpdir()
    db = os.path.join(d, "goldbot.sqlite")
    store = Store(db)
    store.set("calibration", {"offset": 2.947, "ref": 3787.192})
    store.set("position", {"side": "short", "entry": 3791.0, "stop": 3794.93})
    blob = persist.FileBlob(os.path.join(d, "state.blob"))
    data = persist.dump(db)
    assert data and len(data) > 1024
    blob.save(data)

    fresh = os.path.join(d, "new", "goldbot.sqlite")
    assert persist.restore(fresh, blob, log=lambda m: None) is True
    store2 = Store(fresh)
    assert store2.get("calibration")["offset"] == 2.947
    assert store2.get("position")["stop"] == 3794.93


def test_restore_refuses_garbage_instead_of_starting_broken():
    d = tmpdir()
    blob = persist.FileBlob(os.path.join(d, "state.blob"))
    blob.save(b"this is not a database" * 100)
    db = os.path.join(d, "goldbot.sqlite")
    assert persist.restore(db, blob, log=lambda m: None) is False
    assert not os.path.exists(db)


def test_restore_with_nothing_saved_starts_cold():
    d = tmpdir()
    blob = persist.FileBlob(os.path.join(d, "state.blob"))
    db = os.path.join(d, "goldbot.sqlite")
    assert persist.restore(db, blob, log=lambda m: None) is False
    assert not os.path.exists(db)


def test_sync_writes_only_when_the_file_changed():
    d = tmpdir()
    db = os.path.join(d, "goldbot.sqlite")
    store = Store(db)
    store.set("calibration", {"offset": 1.0})
    blob = persist.FileBlob(os.path.join(d, "state.blob"))
    sync = persist.StateSync(db, blob, every=60, log=lambda m: None)
    assert sync.flush(force=True) is True
    first = blob.load()
    assert sync.flush(force=False) is False          # nothing new to copy
    time.sleep(0.01)
    store.set("calibration", {"offset": 2.0})
    assert sync.flush(force=True) is True
    assert blob.load() != first
    assert persist.sha(blob.load()) == persist.sha(persist.dump(db))


def test_sync_survives_a_store_that_cannot_be_reached():
    d = tmpdir()
    db = os.path.join(d, "goldbot.sqlite")
    Store(db).set("k", 1)

    class Broken:
        def save(self, data):
            raise RuntimeError("postgres is down")

    sync = persist.StateSync(db, Broken(), every=60, log=lambda m: None)
    assert sync.flush(force=True) is False
    assert sync.failures == 1        # counted, and the bot keeps running


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
