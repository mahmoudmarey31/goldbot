"""Chart rendering: candles plus numbered level marks. Explanation lives in the message."""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from datetime import datetime
from matplotlib.patches import Rectangle

BG = "#0d1117"
FG = "#c9d1d9"
GRID = "#21262d"
UP = "#26a69a"
DOWN = "#ef5350"
COLOR_BY_WEIGHT = {5: "#f0c419", 4: "#58a6ff", 3: "#a371f7", 2: "#8b949e", 1: "#3fb950"}


def render_chart(bundle, levels, cfg, tz, price_his, bars_offset=0.0, pos=None,
                 tf=None, bars_n=None, out="/tmp/goldbot_chart.png"):
    tf = tf or cfg["chart_tf"]
    bars_n = int(bars_n or cfg["chart_bars"])
    series = (bundle.get(tf) or [])[-bars_n:]
    if not series:
        raise RuntimeError("no bars for timeframe %s" % tf)

    n = len(series)
    highs = [b[2] + bars_offset for b in series] + [price_his]
    lows = [b[3] + bars_offset for b in series] + [price_his]
    hi, lo = max(highs), min(lows)
    pad = max((hi - lo) * 0.08, 4.0)
    hi += pad
    lo -= pad

    fig, ax = plt.subplots(figsize=(10.6, 6.3), dpi=140)
    fig.patch.set_facecolor(BG)
    ax.set_facecolor(BG)
    for spine in ax.spines.values():
        spine.set_color(GRID)
    ax.tick_params(colors="#8b949e", labelsize=8)
    ax.grid(True, color=GRID, lw=0.5, alpha=0.6)
    ax.set_axisbelow(True)

    for i, b in enumerate(series):
        o, h, l, c = b[1] + bars_offset, b[2] + bars_offset, b[3] + bars_offset, b[4] + bars_offset
        color = UP if c >= o else DOWN
        ax.plot([i, i], [l, h], color=color, lw=0.8, solid_capstyle="round", zorder=2)
        body_lo, body_hi = min(o, c), max(o, c)
        ax.add_patch(Rectangle((i - 0.33, body_lo), 0.66, max(body_hi - body_lo, 0.06),
                               facecolor=color, edgecolor=color, lw=0.5, zorder=3))

    visible = [lv for lv in levels if lo - 1 <= lv["price"] <= hi + 1]
    # labels never sit on top of each other: close levels get pushed into a second column
    min_gap = (hi - lo) * 0.030
    column_x = {0: n + 0.8, 1: n + 2.2}
    last_y = None
    column = 0
    for lv in sorted(visible, key=lambda item: -item["price"]):
        color = COLOR_BY_WEIGHT.get(int(lv["weight"]), "#8b949e")
        ax.axhline(lv["price"], color=color, lw=0.9, ls=(0, (5, 3)), alpha=0.9, zorder=1)
        if last_y is not None and abs(lv["price"] - last_y) < min_gap:
            column = 1 - column
        else:
            column = 0
        x = column_x[column]
        ax.text(x, lv["price"], str(lv["n"]), color="#0d1117", fontsize=9,
                fontweight="bold", ha="center", va="center", zorder=6,
                bbox=dict(boxstyle="circle,pad=0.32", facecolor=color, edgecolor="none"))
        last_y = lv["price"]

    ax.axhline(price_his, color="#ffffff", lw=1.1, ls=(0, (2, 2)), alpha=0.9, zorder=4)
    ax.annotate("%.2f" % price_his, xy=(0.0, price_his), xycoords=("axes fraction", "data"),
                xytext=(6, 0), textcoords="offset points", color="#0d1117", fontsize=8.5,
                fontweight="bold", ha="left", va="center", zorder=9,
                bbox=dict(boxstyle="round,pad=0.28", facecolor="#ffffff", edgecolor="none"))

    if pos:
        marks = [(pos["entry"], "#ffffff", "E"), (pos["stop"], "#f85149", "SL")]
        if pos.get("trail") is not None:
            # the trailed level is the record's, not his platform's: its own tag
            marks.append((float(pos["trail"]), "#d29922", "T"))
        if pos.get("target"):
            marks.append((pos["target"], "#3fb950", "TP"))
        # his levels live on the empty left margin: the numbered level marks own
        # the right edge, and a tag dropped there landed on top of them
        marks.sort(key=lambda m: -m[0])
        crowd = max((hi - lo) * 0.012, 0.5)
        last = None
        for value, color, tag in marks:
            ax.axhline(value, color=color, lw=1.0, ls="-", alpha=0.75, zorder=4)
            x = -0.95 if last is None or abs(value - last) > crowd else -0.25
            last = value
            ax.text(x, value, tag, color="#0d1117", fontsize=7.5, fontweight="bold",
                    ha="center", va="center", zorder=8,
                    bbox=dict(boxstyle="round,pad=0.22", facecolor=color, edgecolor="none"))

    ticks = list(range(0, n, max(1, n // 7)))
    ax.set_xticks(ticks)
    ax.set_xticklabels([datetime.fromtimestamp(series[i][0], tz).strftime("%d/%m %H:%M") for i in ticks],
                       fontsize=7.5, color="#8b949e")
    ax.set_xlim(-1.2, n + 3.2)
    ax.set_ylim(lo, hi)
    ax.yaxis.tick_right()
    ax.yaxis.set_label_position("right")

    scale_note = "broker scale" if bars_offset else "feed scale, not calibrated yet"
    ax.set_title("%s  %s  |  %d bars  |  %s" % (cfg.get("symbol", "XAUUSD"), tf, n, scale_note),
                 color=FG, fontsize=10,
                 loc="left", pad=8)
    fig.tight_layout()
    fig.savefig(out, facecolor=BG, bbox_inches="tight")
    plt.close(fig)
    return out
