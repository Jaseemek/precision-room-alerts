"""The top-down / daily brief as an image card for Telegram: a neon HUD look, drawn with matplotlib."""
import io
from datetime import datetime, timedelta, timezone

import matplotlib

matplotlib.use("Agg")
import matplotlib.patheffects as pe                 # noqa: E402
import matplotlib.pyplot as plt                     # noqa: E402
from matplotlib.patches import FancyBboxPatch, Rectangle   # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
BG = "#04060C"
CYAN, MAG, TXT, DIM = "#22E4FF", "#B26BFF", "#E9F6FF", "#6F86A3"
UP, DN, GOLD = "#00FFA3", "#FF3B6B", "#FFC94D"
MONO = "DejaVu Sans Mono"
W, H = 1080, 1500


def glow(color, w=6, a=0.18):
    return [pe.Stroke(linewidth=w * 2.2, foreground=color, alpha=a * 0.5), pe.Stroke(linewidth=w, foreground=color, alpha=a), pe.Normal()]


def _brackets(ax, x, y, w, h, color=CYAN, k=0.022, lw=2.2, alpha=0.9):
    """HUD corner brackets around a panel (axes fractions)."""
    kx, ky = k, k * W / H
    for (cx, cy, dx, dy) in ((x, y, 1, 1), (x + w, y, -1, 1), (x, y + h, 1, -1), (x + w, y + h, -1, -1)):
        ax.plot([cx, cx + dx * kx], [cy, cy], color=color, lw=lw, alpha=alpha, solid_capstyle="butt", path_effects=glow(color, 5, 0.25))
        ax.plot([cx, cx], [cy, cy + dy * ky], color=color, lw=lw, alpha=alpha, solid_capstyle="butt", path_effects=glow(color, 5, 0.25))


def _panel(ax, x, y, w, h, color=CYAN, fill=0.035):
    ax.add_patch(Rectangle((x, y), w, h, fc=color, alpha=fill, ec="none"))
    ax.add_patch(Rectangle((x, y), w, h, fc="none", ec=color, alpha=0.18, lw=1))
    _brackets(ax, x, y, w, h, color)


def _chip(ax, x, y, text, color, size=12):
    ax.text(x, y, text, fontsize=size, color=color, fontweight="bold", va="center", ha="left", family=MONO,
            bbox=dict(boxstyle="round,pad=0.38,rounding_size=0.25", fc=color + "1A", ec=color, lw=1.4),
            path_effects=glow(color, 2, 0.15))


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
    # background: a faint grid, a glow behind the header, scan lines
    for i in range(1, 30):
        ax.axvline(i / 30, color=CYAN, alpha=0.035, lw=0.8)
    for i in range(1, 42):
        ax.axhline(i / 42, color=CYAN, alpha=0.035, lw=0.8)
    for r, a in ((0.46, 0.012), (0.36, 0.014), (0.26, 0.016), (0.17, 0.018), (0.09, 0.02)):
        ax.add_patch(plt.Circle((0.82, 0.97), r, color=MAG, alpha=a, transform=ax.transAxes, ec="none"))
    for i in range(0, 300, 2):
        ax.axhline(i / 300, color="#FFFFFF", alpha=0.012, lw=0.5)
    L = 0.055
    f = b["favour"]
    fc = {1: UP, -1: DN, 0: DIM}[f]

    # header
    ax.text(L, 0.973, f"// PRECISION ROOM · {title}", fontsize=13, color=CYAN, family=MONO, va="center", path_effects=glow(CYAN, 2, 0.15))
    ax.text(L, 0.936, "XAUUSD", fontsize=40, color=TXT, fontweight="bold", va="center", path_effects=glow(CYAN, 4, 0.12))
    ax.text(L + 0.30, 0.941, f"{price:,.2f}", fontsize=26, color=GOLD, family=MONO, fontweight="bold", va="center",
            path_effects=glow(GOLD, 3, 0.15))
    when = datetime.fromtimestamp(t / 1000, IST).strftime("%a %d %b %Y · %H:%M IST").upper()
    ax.text(L + 0.30, 0.912, when, fontsize=11.5, color=DIM, family=MONO, va="center")
    _chip(ax, 0.745, 0.938, {1: "▲ BUY BIAS", -1: "▼ SELL BIAS", 0: "◆ NO BIAS"}[f], fc, 17)

    # chart panel: 1H candles with the zones that matter
    cx0, cy0, cw, ch = L, 0.615, 1 - 2 * L, 0.27
    _panel(ax, cx0, cy0, cw, ch)
    ax.text(cx0 + 0.018, cy0 + ch - 0.016, "1H · LIVE STRUCTURE", fontsize=10.5, color=CYAN, family=MONO, va="center", alpha=0.85)
    cax = fig.add_axes([cx0 + 0.012, cy0 + 0.012, cw - 0.105, ch - 0.042], facecolor="none")
    for s in cax.spines.values():
        s.set_visible(False)
    cs = candles[-60:]
    lo, hi = min(k.l for k in cs), max(k.h for k in cs)
    rows = {r["tf"]: r for r in td["rows"]}
    zones = []
    z4 = (rows.get("4H") or {}).get("zone")
    if z4:
        zones.append((z4["lo"], z4["hi"], UP if z4["d"] == 1 else DN, f"4H {'BUY' if z4['d'] == 1 else 'SELL'} OB"))
    for w in td["walls"]:
        c = DN if w["d"] == 1 else UP
        if w["h1"]:
            zones.append((w["h1"][0], w["h1"][1], c, f"1H {'SELL' if w['d'] == 1 else 'BUY'} OB"))
        zones.append((w["lo"], w["hi"], c, f"15M {'SELL' if w['d'] == 1 else 'BUY'} OB"))
    tgt = z4["tg"] if z4 and z4["tg"] is not None and not z4["tg_hit"] else None
    span0 = hi - lo
    for a, z, *_ in zones:
        lo, hi = min(lo, max(a, lo - span0 * 0.6)), max(hi, z)
    if tgt:
        hi = max(hi, tgt)
    pad = (hi - lo) * 0.07
    lo, hi = lo - pad, hi + pad
    n = len(cs)
    has1h = any(x[3].startswith("1H") for x in zones)
    for a, z, c, name in zones:
        a2, z2 = max(a, lo), min(z, hi)
        if z2 <= a2:
            continue
        cax.add_patch(Rectangle((-0.5, a2), n + 7, z2 - a2, fc=c, alpha=0.09 if name.startswith("1H") else 0.16, ec="none"))
        for yv in (a2, z2):
            cax.plot([-0.5, n + 6.5], [yv, yv], color=c, lw=1, alpha=0.55, path_effects=glow(c, 3, 0.2))
        top = name.startswith("1H")
        yl = z2 - (hi - lo) * 0.012 if top else (a2 + z2) / 2 - ((hi - lo) * 0.014 if has1h else 0)
        cax.text(n + 6.2, yl, name, color=c, fontsize=10, ha="right", va="top" if top else "center",
                 fontweight="bold", family=MONO, path_effects=glow(c, 2, 0.12))
    for i, k in enumerate(cs):
        col = UP if k.c >= k.o else DN
        cax.plot([i, i], [k.l, k.h], color=col, lw=1.1, alpha=0.9, path_effects=glow(col, 3, 0.18))
        cax.add_patch(Rectangle((i - 0.3, min(k.o, k.c)), 0.6, max(abs(k.c - k.o), (hi - lo) * 0.002),
                                fc=col + "55", ec=col, lw=1))
    if td["wait"]:
        cax.axhline(td["wait"][1], color=GOLD, lw=1.6, ls=(0, (6, 4)), path_effects=glow(GOLD, 4, 0.3))
        cax.text(1, td["wait"][1] + (hi - lo) * 0.008, f"TRIGGER {'>' if td['wait'][0] == 1 else '<'} {td['wait'][1]:,.2f}",
                 color=GOLD, fontsize=10.5, va="bottom", fontweight="bold", family=MONO, path_effects=glow(GOLD, 2, 0.12))
    if tgt:
        cax.axhline(tgt, color=CYAN, lw=1.2, ls=(0, (2, 3)), path_effects=glow(CYAN, 3, 0.25))
        cax.text(1, tgt + (hi - lo) * 0.008, f"4H TARGET {tgt:,.0f}", color=CYAN, fontsize=10.5, va="bottom", family=MONO)
    cax.axhline(price, color=TXT, lw=0.8, alpha=0.45)
    cax.text(n + 7.4, price, f"{price:,.2f}", color=BG, fontsize=9.5, va="center", ha="left", fontweight="bold", family=MONO,
             bbox=dict(boxstyle="round,pad=0.25", fc=GOLD, ec="none"), clip_on=False)
    cax.set_xlim(-1, n + 7)
    cax.set_ylim(lo, hi)
    cax.set_xticks([])
    cax.yaxis.tick_right()
    cax.tick_params(colors=DIM, labelsize=9, length=0)
    for lab in cax.get_yticklabels():
        lab.set_family(MONO)
    cax.grid(axis="y", color=CYAN, alpha=0.07, lw=0.6)

    # timeframe rows
    trends = {r["tf"]: r["trend"] for r in td["rows"]}
    key = {"Daily": "1D", "4H": "4H", "1H": "1H", "15m": "15m"}
    y = 0.592
    for tf, s in b["tfs"]:
        lines = _wrap(s, 68)[:4]
        h = 0.05 + 0.0205 * len(lines)
        d = trends.get(key[tf], 0)
        col = UP if d == 1 else DN
        _panel(ax, L, y - h, 1 - 2 * L, h, CYAN, 0.03)
        ax.add_patch(Rectangle((L, y - h), 0.006, h, fc=col, ec="none", alpha=0.9))
        ax.text(L + 0.03, y - 0.026, f"▸ {tf.upper()}", fontsize=16, color=TXT, fontweight="bold", va="center", family=MONO)
        _chip(ax, L + 0.22, y - 0.026, "▲ BULLISH" if d == 1 else "▼ BEARISH", col, 11)
        for i, ln in enumerate(lines):
            ax.text(L + 0.03, y - 0.058 - 0.0205 * i, ln, fontsize=13.5, color="#A9BCD3", va="center")
        y -= h + 0.011

    # plan
    lines = _wrap(b["plan"], 56)[:3]
    h = 0.06 + 0.025 * len(lines)
    ax.add_patch(FancyBboxPatch((L, y - h), 1 - 2 * L, h, boxstyle="round,pad=0,rounding_size=0.012", fc=fc, alpha=0.07,
                                ec="none", transform=ax.transAxes, mutation_aspect=W / H))
    ax.add_patch(FancyBboxPatch((L, y - h), 1 - 2 * L, h, boxstyle="round,pad=0,rounding_size=0.012", fc="none", ec=fc, lw=1.8,
                                transform=ax.transAxes, mutation_aspect=W / H, path_effects=glow(fc, 7, 0.22)))
    ax.text(L + 0.03, y - 0.028, "◉ EXECUTION PLAN", fontsize=13, color=fc, fontweight="bold", va="center", family=MONO,
            path_effects=glow(fc, 2, 0.15))
    for i, ln in enumerate(lines):
        ax.text(L + 0.03, y - 0.064 - 0.025 * i, ln, fontsize=16, color=TXT, va="center")
    ax.text(0.5, 0.02, "PRECISION ROOM  //  SYS.ONLINE  //  NOT FINANCIAL ADVICE", fontsize=10, color=DIM, ha="center",
            family=MONO, alpha=0.9)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=BG)
    plt.close(fig)
    return buf.getvalue()
