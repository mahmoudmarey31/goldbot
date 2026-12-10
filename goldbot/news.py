"""High-impact economic events from Forex Factory's public weekly calendar.

The JSON endpoint rate-limits hard; the XML one answers. Times in that feed are
US Eastern with no offset attached, so they are localised to New York before
being converted. Every read goes through a cache in the bot store: one network
fetch at most every 15 minutes, and the last good copy is reused for hours.
"""
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) goldbot/1.0"}
FF = "https://nfs.faireconomy.media/ff_calendar_thisweek.xml"
KEEP_COUNTRIES = ("USD", "ALL")
CACHE_KEY = "news_cache"
CACHE_TTL = 900
STALE_OK = 8 * 3600
# Forex Factory's XML clock is GMT. The JSON feed carries an explicit offset
# (-05:00 for the same event), which is how this was checked: 14:00-05:00 there
# equals 7:00pm in this file, so the wall clock here is UTC.


def _text(node, tag):
    found = node.find(tag)
    return (found.text or "").strip() if found is not None else ""


def _fetch():
    raw = urllib.request.urlopen(urllib.request.Request(FF, headers=UA), timeout=20).read()
    root = ET.fromstring(raw.decode("cp1252", "replace"))
    out = []
    for node in root.findall("event"):
        if _text(node, "impact") != "High":
            continue
        country = _text(node, "country")
        if country not in KEEP_COUNTRIES:
            continue
        date_s = _text(node, "date")
        time_s = _text(node, "time").lower().replace(" ", "")
        try:
            day = datetime.strptime(date_s, "%m-%d-%Y")
            clock = datetime.strptime(time_s, "%I:%M%p")
        except Exception:
            continue
        local = day.replace(hour=clock.hour, minute=clock.minute, tzinfo=timezone.utc)
        out.append({"title": _text(node, "title"), "country": country,
                    "date": date_s, "time": time_s, "ts": local.timestamp(),
                    "forecast": _text(node, "forecast"), "previous": _text(node, "previous")})
    return sorted(out, key=lambda e: e["ts"])


def events(store=None, log=None):
    cached = (store.get(CACHE_KEY) if store else None) or {}
    age = time.time() - float(cached.get("fetched_at") or 0)
    if cached.get("events") and age < CACHE_TTL:
        return cached["events"]
    try:
        fresh = _fetch()
        if store:
            store.set(CACHE_KEY, {"fetched_at": time.time(), "events": fresh})
        return fresh
    except Exception as exc:  # noqa: BLE001
        if log:
            log("news fetch failed: %r" % (exc,))
        if cached.get("events") and age < STALE_OK:
            return cached["events"]
        return []


def upcoming(store=None, minutes_from=25, minutes_to=40, log=None):
    now = time.time()
    return [e for e in events(store, log)
            if minutes_from * 60 <= e["ts"] - now <= minutes_to * 60]


def blackout(store=None, now=None, minutes=30, log=None):
    """The high-impact event whose window we are inside, if any."""
    now = now or time.time()
    for event in events(store, log):
        if abs(event["ts"] - now) <= minutes * 60:
            return event
    return None
