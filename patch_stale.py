import pathlib

c = pathlib.Path("goldbot/crt.py")
s = c.read_text()

# 1. the entry gap must live inside the CRT range
old_fvg = '''def _entry_fvg(ltf_bars, direction, look=12, min_gap=0.8):
    """Newest unmitigated gap on the entry frame in the trade's direction."""
    if not ltf_bars or len(ltf_bars) < 4 or not direction:
        return None
    start = max(2, len(ltf_bars) - look)
    for i in range(len(ltf_bars) - 1, start - 1, -1):
        b0, b2 = ltf_bars[i - 2], ltf_bars[i]
        if direction == "short" and b2[2] < b0[3] - min_gap:
            top, bot = b0[3], b2[2]
            if not any(b[2] >= top for b in ltf_bars[i + 1:]):
                return {"top": top, "bot": bot, "born": ltf_bars[i][0]}
        if direction == "long" and b2[3] > b0[2] + min_gap:
            top, bot = b2[3], b0[2]
            if not any(b[3] <= bot for b in ltf_bars[i + 1:]):
                return {"top": top, "bot": bot, "born": ltf_bars[i][0]}
    return None'''
new_fvg = '''def _entry_fvg(ltf_bars, direction, crl=None, crh=None, look=12, min_gap=0.8):
    """Newest unmitigated gap on the entry frame, inside the CRT range.

    A gap that sits outside the range belongs to a different move, so it is not
    an entry for this CRT: the entry is then candle three's open.
    """
    if not ltf_bars or len(ltf_bars) < 4 or not direction:
        return None
    start = max(2, len(ltf_bars) - look)
    for i in range(len(ltf_bars) - 1, start - 1, -1):
        b0, b2 = ltf_bars[i - 2], ltf_bars[i]
        gap = None
        if direction == "short" and b2[2] < b0[3] - min_gap:
            gap = {"top": b0[3], "bot": b2[2], "born": ltf_bars[i][0]}
            if any(b[2] >= gap["top"] for b in ltf_bars[i + 1:]):
                gap = None
        elif direction == "long" and b2[3] > b0[2] + min_gap:
            gap = {"top": b2[3], "bot": b0[2], "born": ltf_bars[i][0]}
            if any(b[3] <= gap["bot"] for b in ltf_bars[i + 1:]):
                gap = None
        if not gap:
            continue
        if crl is not None and crh is not None \\
                and not (gap["bot"] >= crl - 0.05 and gap["top"] <= crh + 0.05):
            continue
        return gap
    return None


def stop_intact(rung, price):
    """A completed CRT stops being a setup once price is past its stop."""
    if not rung or rung.get("stop") is None or price is None:
        return True
    if rung.get("direction") == "long":
        return float(price) > float(rung["stop"])
    return float(price) < float(rung["stop"])'''
assert old_fvg in s
s = s.replace(old_fvg, new_fvg, 1)

old_call = '    state["fvg"] = _entry_fvg(ltf_bars, state["direction"])'
new_call = '    state["fvg"] = _entry_fvg(ltf_bars, state["direction"], crl, crh)'
assert old_call in s
s = s.replace(old_call, new_call, 1)

# 2. a breached setup is not the day's setup
old_verdict = '''    best = crt.get("best")
    if pos:'''
new_verdict = '''    best = crt.get("best")
    if best and not stop_intact(best, price):
        alive = [r for r in crt.get("rungs", []) if r.get("complete") and stop_intact(r, price)]
        best = alive[-1] if alive else None
        if best is None:
            return {"state": "stay_out", "reason": "setup_dead"}
    if pos:'''
assert old_verdict in s
s = s.replace(old_verdict, new_verdict, 1)
c.write_text(s)
print("crt.py fixed")

# 3. the alert path must not fire a rung whose stop is already gone
b = pathlib.Path("goldbot/bot.py")
bs = b.read_text()
old_ev = '''        for rung in (snap.get("crt") or {}).get("rungs", []):
            if not rung.get("complete"):
                continue'''
new_ev = '''        for rung in (snap.get("crt") or {}).get("rungs", []):
            if not rung.get("complete"):
                continue
            if not crt_mod.stop_intact(rung, snap["price_his"]):
                continue'''
assert old_ev in bs
bs = bs.replace(old_ev, new_ev, 1)
if "from . import crt as crt_mod" not in bs and "import crt" not in bs:
    # find the module imports
    idx = bs.index("from . import ")
    bs = bs[:idx] + "from . import crt as crt_mod\n" + bs[idx:]
b.write_text(bs)
print("bot.py guarded")

# 4. say it in one short line
t = pathlib.Path("goldbot/text_ar.py")
ts = t.read_text()
old_note = '''    if verdict.get("reason") == "blackout":
        return None, "خبر دلوقتي"'''
new_note = '''    if verdict.get("reason") == "setup_dead":
        return None, "السيت أب اتلغى"
    if verdict.get("reason") == "blackout":
        return None, "خبر دلوقتي"'''
assert old_note in ts
ts = ts.replace(old_note, new_note, 1)
t.write_text(ts)
print("text_ar note")
