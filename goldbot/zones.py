"""Supply and demand zones, on the same frames as the CRT ladder.

His words for the Nasdaq: it moves between supply and demand. So a zone becomes
a numbered level like any other, watched for a break, a sweep and an approach.

The definition, in one line: a demand zone is the last down candle before an up
move that breaks structure, a supply zone is the last up candle before a down
move that breaks structure.

The level itself is the edge that kills the zone, not its middle: a demand zone
is dead once price closes below it, a supply zone once price closes above it. So
the break, the sweep and the approach all read the same way as they do on a CRT
rung, and nothing new has to be taught to the alert code.
"""
from .feed import closed_bars

FRAMES = ("1w", "1d", "4h", "1h")


def swings(bars, k=2):
    """Indices of fractal highs and lows, k bars each side."""
    highs, lows = [], []
    for i in range(k, len(bars) - k):
        window = bars[i - k:i + k + 1]
        if bars[i][2] >= max(b[2] for b in window):
            highs.append(i)
        if bars[i][3] <= min(b[3] for b in window):
            lows.append(i)
    return highs, lows


def swing_lows_after(bars, born_ts, entry, k=2, limit=3):
    """Swing lows of this frame that formed after the zone and sit below the entry.

    His rule, 12 Dec 00:38: a target has to come from the structure the zone
    belongs to, not a low from a different leg years back. A monthly frame whose
    last swing lows are from 2022 and 2023 then has no targets at all, which is
    the honest answer, and the block prints اهدافك with no numbers.
    """
    index_of = {b[0]: n for n, b in enumerate(bars)}
    at = index_of.get(born_ts)
    if at is None:
        return []
    _, lows = swings(bars, k)
    out = [bars[j][3] for j in lows if j > at and bars[j][3] < entry]
    return sorted({round(float(x), 2) for x in out}, reverse=True)[:limit]


def find_liquidity_sweeps(bars, k=2, lookback=60):
    """Where liquidity was taken on this frame: a wick through the prior swing that closed back.

    His course point, 11 Dec 23:40: an FVG that forms after a sweep is mostly
    respected, one that forms before it is mostly disrespected and inverts. This
    is the sweep test the FVG filter needs, with the bar index of the sweep.
    """
    out = []
    start = max(k, len(bars) - lookback)
    for i in range(start, len(bars)):
        o, h, l, c = bars[i][1], bars[i][2], bars[i][3], bars[i][4]
        prev_high = max(b[2] for b in bars[i - k:i])
        prev_low = min(b[3] for b in bars[i - k:i])
        if h > prev_high and c < prev_high:
            out.append({"i": i, "kind": "high", "level": prev_high, "ts": bars[i][0]})
        elif l < prev_low and c > prev_low:
            out.append({"i": i, "kind": "low", "level": prev_low, "ts": bars[i][0]})
    return out


def find_order_blocks(bars, tf, k=2, lookahead=12):
    """Order blocks, his course definition (11 Dec 23:39).

    The last candle against the move before the reversal: the last bullish
    candle before a bearish move is a bearish order block, the last bearish
    candle before a bullish move is a bullish one. The zone is that candle's
    body, not its wick, and it wants displacement behind it: the move that
    follows has to break the last swing, which is the structure break below.
    """
    if len(bars) < 2 * k + 2:
        return []
    highs, lows = swings(bars, k)
    out = []
    for i in range(k, len(bars) - 1):
        candle = bars[i]
        body_top, body_bot = max(candle[1], candle[4]), min(candle[1], candle[4])
        if body_top <= body_bot:
            continue                      # a doji has no body to hold a zone
        leg = bars[i + 1:i + 1 + lookahead]
        if not leg:
            continue
        if candle[4] > candle[1]:
            prior = [h for h in highs if h < i]
            if prior:
                swing_low = min(b[3] for b in bars[prior[-1]:i + 1])
                if any(b[4] < swing_low for b in leg) \
                        and not any(b[4] > body_top for b in bars[i + 1:]):
                    out.append({"kind": "bearish", "tf": tf, "top": body_top,
                                "bottom": body_bot, "edge": body_top, "break_kind": "high",
                                "born": candle[0]})
        else:
            prior = [l for l in lows if l < i]
            if prior:
                swing_high = max(b[2] for b in bars[prior[-1]:i + 1])
                if any(b[4] > swing_high for b in leg) \
                        and not any(b[4] < body_bot for b in bars[i + 1:]):
                    out.append({"kind": "bullish", "tf": tf, "top": body_top,
                                "bottom": body_bot, "edge": body_bot, "break_kind": "low",
                                "born": candle[0]})
    return out


def find_rejection_blocks(bars, tf, k=3, wick_share=0.5, lookback=60):
    """Rejection blocks, his course definition (11 Dec 23:39).

    The big wick that got rejected from a level, not a positional candle: the
    zone runs from the wick tip down to the candle's body on the bearish side,
    and from the body down to the wick tip on the bullish side. Its 50 percent
    is the price it reacts from most. The wick has to be at least half the
    candle's range (my number) and has to have taken out the prior swing.
    """
    out = []
    start = max(k, len(bars) - lookback)
    for i in range(start, len(bars) - 1):
        o, h, l, c = bars[i][1], bars[i][2], bars[i][3], bars[i][4]
        rng = h - l
        if rng <= 0:
            continue
        body_top, body_bot = max(o, c), min(o, c)
        up_wick, dn_wick = h - body_top, body_bot - l
        prev_high = max(b[2] for b in bars[i - k:i])
        prev_low = min(b[3] for b in bars[i - k:i])
        if up_wick >= wick_share * rng and h > prev_high:
            if not any(b[4] > h for b in bars[i + 1:]):
                out.append({"kind": "rb_high", "tf": tf, "edge": h, "top": h,
                            "bottom": body_top, "born": bars[i][0]})
        elif dn_wick >= wick_share * rng and l < prev_low:
            if not any(b[4] < l for b in bars[i + 1:]):
                out.append({"kind": "rb_low", "tf": tf, "edge": l, "top": body_bot,
                            "bottom": l, "born": bars[i][0]})
    return out


def find_zones(bars, tf, k=2, lookahead=12):
    """Live zones in one series of bars, oldest first."""
    if len(bars) < 2 * k + 2:      # enough for one swing and one bar after it
        return []
    highs, lows = swings(bars, k)
    out = []
    for i in range(k, len(bars) - 1):
        candle = bars[i]
        top, bottom = candle[2], candle[3]      # the whole candle, wick to wick
        leg = bars[i + 1:i + 1 + lookahead]
        if not leg:
            continue
        # demand: a down candle, then an up move that closes above the last swing high
        if candle[4] < candle[1]:
            prior = [h for h in highs if h < i]
            if prior:
                ref = bars[prior[-1]][2]
                # dead the moment any later close trades through the far side
                if any(b[4] > ref for b in leg) and not any(b[4] < bottom for b in bars[i + 1:]):
                    out.append({"kind": "demand", "tf": tf, "top": top, "bottom": bottom,
                                "edge": bottom, "break_kind": "low", "born": candle[0]})
        # supply: an up candle, then a down move that closes below the last swing low
        if candle[4] > candle[1]:
            prior = [l for l in lows if l < i]
            if prior:
                ref = bars[prior[-1]][3]
                if any(b[4] < ref for b in leg) and not any(b[4] > top for b in bars[i + 1:]):
                    out.append({"kind": "supply", "tf": tf, "top": top, "bottom": bottom,
                                "edge": top, "break_kind": "high", "born": candle[0]})
    # one zone per frame per kind is enough: the newest one still holding
    newest = {}
    for z in out:
        newest[(z["tf"], z["kind"])] = z
    return list(newest.values())


def from_bundle(bundle, price, per_side=2, now_ts=None):
    """The live zones worth numbering: nearest below for demand, nearest above for supply.

    Ranked by distance to price, then by how fresh the zone is. Two a side by
    default, so the eight numbered slots still belong mostly to the CRT rungs and
    the Asia edges.
    """
    demand, supply = [], []
    for tf in FRAMES:
        for z in find_zones(closed_bars(bundle, tf), tf):
            if z["kind"] == "demand":
                demand.append(z)
            else:
                supply.append(z)
    demand = [z for z in demand if z["edge"] <= price]
    supply = [z for z in supply if z["edge"] >= price]
    demand.sort(key=lambda z: (price - z["edge"], -z["born"]))
    supply.sort(key=lambda z: (z["edge"] - price, -z["born"]))
    return demand[:per_side] + supply[:per_side]
