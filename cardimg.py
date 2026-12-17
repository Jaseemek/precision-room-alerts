"""The top-down / daily brief as an image card for Telegram (a PNG drawn with matplotlib)."""
import io
from datetime import datetime, timedelta, timezone

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt                     # noqa: E402
from matplotlib.patches import FancyBboxPatch, Rectangle   # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
BG, PANEL, LINE = "#0E1117", "#161B24", "#232A36"
TXT, DIM = "#E8ECF2", "#8B95A7"
GREEN, RED, GOLD, BLUE = "#22C55E", "#EF4444", "#F5B841", "#60A5FA"
W, H = 1080, 1500   # pixels at dpi 100


def _pill(ax, x, y, text, color, size=15, pad=0.012):
    t = ax.text(x, y, text, fontsize=size, color=BG, fontweight="bold", va="center", ha="left",
                bbox=dict(boxstyle=f"round,pad=0.45,rounding_size=0.9", fc=color, ec="none"))
    return t


def _box(ax, x, y, w, h, fc=PANEL, ec=LINE):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=0.018",
                                fc=fc, ec=ec, lw=1.2, transform=ax.transAxes, mutation_aspect=W / H))


def _wrap(s, n):
    out, line = [], ""
    for w in s.split():
        if len(line) + len(w) + 1 > n:
            out.append(line)
            line = w
        else:
            line = (line + " " + w).strip()
    return out + [line] if line else out


def render(b, td, candles, price, t, title="DAILY BRIEF"):
    """b: engine.brief(), td: engine.topdown(), candles: recent 1H candles. Returns PNG bytes."""
    fig = plt.figure(figsize=(W / 100, H / 100), dpi=100, facecolor=BG)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    L = 0.055
    # header
    ax.text(L, 0.962, "XAUUSD", fontsize=34, color=TXT, fontweight="bold", va="center")
    ax.text(L + 0.235, 0.962, title, fontsize=17, color=GOLD, fontweight="bold", va="center")
    when = datetime.fromtimestamp(t / 1000, IST).strftime("%a %d %b · %H:%M IST")
    ax.text(L, 0.928, f"{price:,.2f}", fontsize=22, color=TXT, va="center")
    ax.text(L + 0.235, 0.928, when, fontsize=15, color=DIM, va="center")
    f = b["favour"]
    _pill(ax, 0.74, 0.955, {1: " BUY BIAS ", -1: " SELL BIAS ", 0: " NO BIAS "}[f], {1: GREEN, -1: RED, 0: DIM}[f], 18)

    # mini chart: 1H candles with the zones that matter
    cax = fig.add_axes([L, 0.61, 1 - 2 * L - 0.075, 0.28], facecolor=PANEL)
    for s in cax.spines.values():
        s.set_color(LINE)
    cs = candles[-60:]
    lo = min(k.l for k in cs)
    hi = max(k.h for k in cs)
    zones = []
    rows = {r["tf"]: r for r in td["rows"]}
    z4 = (rows.get("4H") or {}).get("zone")
    if z4:
        zones.append((z4["lo"], z4["hi"], GREEN if z4["d"] == 1 else RED, f"4H {'buy' if z4['d'] == 1 else 'sell'} OB", 0.16))
    for w in td["walls"]:
        c = RED if w["d"] == 1 else GREEN
        if w["h1"]:
            zones.append((w["h1"][0], w["h1"][1], c, f"1H {'sell' if w['d'] == 1 else 'buy'} OB", 0.13))
        zones.append((w["lo"], w["hi"], c, f"15m {'sell' if w['d'] == 1 else 'buy'} OB", 0.28))
    for a, z, *_ in zones:
        lo, hi = min(lo, a), max(hi, z)
    tgt = z4["tg"] if z4 and z4["tg"] is not None and not z4["tg_hit"] else None
    if tgt:
        lo, hi = min(lo, tgt), max(hi, tgt)
    pad = (hi - lo) * 0.06
    lo, hi = max(lo, min(k.l for k in cs) - (hi - lo) * 0.6), hi + pad
    lo -= pad
    n = len(cs)
    for a, z, c, name, al in zones:
        a2, z2 = max(a, lo), min(z, hi)
        if z2 > a2:
            cax.add_patch(Rectangle((-0.5, a2), n + 6, z2 - a2, fc=c, alpha=al, ec=c, lw=0.8))
            top = name.startswith("1H")
            cax.text(n + 5.2, z2 - (hi - lo) * 0.008 if top else (a2 + z2) / 2 - (hi - lo) * (0.012 if any(x[3].startswith("1H") for x in zones) else 0),
                     name, color=c, fontsize=11, ha="right", va="top" if top else "center", fontweight="bold")
    for i, k in enumerate(cs):
        up = k.c >= k.o
        col = GREEN if up else RED
        cax.plot([i, i], [k.l, k.h], color=col, lw=1.1, solid_capstyle="round")
        cax.add_patch(Rectangle((i - 0.32, min(k.o, k.c)), 0.64, max(abs(k.c - k.o), (hi - lo) * 0.002), fc=col, ec=col))
    if td["wait"]:
        cax.axhline(td["wait"][1], color=GOLD, lw=1.6, ls=(0, (5, 4)))
        cax.text(1, td["wait"][1], f" wait for a trade {'above' if td['wait'][0] == 1 else 'below'} {td['wait'][1]:,.2f}",
                 color=GOLD, fontsize=11.5, va="bottom", fontweight="bold")
    if tgt:
        cax.axhline(tgt, color=BLUE, lw=1.2, ls=(0, (2, 3)))
        cax.text(1, tgt, f" 4H target {tgt:,.0f}", color=BLUE, fontsize=11.5, va="bottom")
    cax.axhline(price, color=TXT, lw=0.8, alpha=0.5)
    cax.set_xlim(-1, n + 6)
    cax.set_ylim(lo, hi)
    cax.set_xticks([])
    cax.yaxis.tick_right()
    cax.tick_params(colors=DIM, labelsize=10, length=0)
    cax.grid(axis="y", color=LINE, lw=0.6)
    cax.text(0.012, 0.03, "1H chart", transform=cax.transAxes, color=DIM, fontsize=11, va="bottom", fontweight="bold")
    cax.text(n + 5.6, price, f"{price:,.2f}", color=BG, fontsize=10, va="center", ha="left", fontweight="bold",
             bbox=dict(boxstyle="round,pad=0.25", fc=TXT, ec="none"), clip_on=False)

    # one row per timeframe
    trends = {r["tf"]: r["trend"] for r in td["rows"]}
    key = {"Daily": "1D", "4H": "4H", "1H": "1H", "15m": "15m"}
    y = 0.585
    for tf, s in b["tfs"]:
        lines = _wrap(s, 68)[:4]
        h = 0.048 + 0.0205 * len(lines)
        _box(ax, L, y - h, 1 - 2 * L, h)
        ax.text(L + 0.03, y - 0.026, tf.upper(), fontsize=16, color=TXT, fontweight="bold", va="center")
        d = trends.get(key[tf], 0)
        _pill(ax, L + 0.17, y - 0.026, " BULLISH " if d == 1 else " BEARISH ", GREEN if d == 1 else RED, 11)
        for i, ln in enumerate(lines):
            ax.text(L + 0.03, y - 0.056 - 0.0205 * i, ln, fontsize=13.5, color=DIM, va="center")
        y -= h + 0.010

    # plan
    lines = _wrap(b["plan"], 58)[:3]
    h = 0.055 + 0.024 * len(lines)
    col = {1: GREEN, -1: RED, 0: DIM}[f]
    _box(ax, L, y - h, 1 - 2 * L, h, fc="#13261A" if f == 1 else "#2A1416" if f == -1 else PANEL, ec=col)
    ax.text(L + 0.03, y - 0.026, "PLAN", fontsize=14, color=col, fontweight="bold", va="center")
    for i, ln in enumerate(lines):
        ax.text(L + 0.03, y - 0.058 - 0.024 * i, ln, fontsize=15.5, color=TXT, va="center")
    ax.text(0.5, 0.018, "Precision Room · not financial advice", fontsize=11, color=DIM, ha="center", alpha=0.8)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=BG)
    plt.close(fig)
    return buf.getvalue()
