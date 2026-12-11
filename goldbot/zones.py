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


def find_rejection_blocks(bars, tf, lookback=40):
    """Rejection blocks: the candle that swept the prior candle's extreme and closed back inside it.

    RB is his third zone type (11 Dec 21:10). One line: the rejection candle
    itself, the one whose wick took the previous candle's high or low and whose
    body closed back inside that previous candle's range; the wick edge it swept
    is the block, and the block dies when a later close trades through the
    candle's other side.
    """
    out = []
    start = max(1, len(bars) - lookback)
    for i in range(start, len(bars) - 1):
        bar, prev = bars[i], bars[i - 1]
        if bar[2] > prev[2] and bar[4] < prev[2]:
            edge = bar[2]
            if not any(b[4] > edge for b in bars[i + 1:]):
                out.append({"kind": "rb_high", "tf": tf, "edge": edge, "top": edge,
                            "bottom": prev[2], "born": bar[0]})
        elif bar[3] < prev[3] and bar[4] > prev[3]:
            edge = bar[3]
            if not any(b[4] < edge for b in bars[i + 1:]):
                out.append({"kind": "rb_low", "tf": tf, "edge": edge, "top": prev[3],
                            "bottom": edge, "born": bar[0]})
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
