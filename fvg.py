"""Fair value gaps on 15m / 1H / 4H / daily (rulebook 3d: internal liquidity; trader video Dec 19: "FVG still pending",
"not fully filled", "extremely filled").

FVG: the standard 3-candle gap. Bullish: candle 1 high below candle 3 low, gap = (c1.high, c3.low).
Bearish: candle 1 low above candle 3 high, gap = (c3.high, c1.low).
Each gap records, from the 5m candles after it formed:
  touch: price first traded into the gap (partly filled)
  fill:  price traded through its far side (fully / "extremely" filled)
A gap above price that is not filled is liquidity for buyers to reach; one below, for sellers.
"""
TF_MIN = {"15m": 15, "1H": 60, "4H": 240, "1D": 1440}
CAP_MS = 30 * 86400000      # a gap not filled in 30 days is left open


def find(c5, tfs=("15m", "1H", "4H", "1D"), aggregate=None):
    if aggregate is None:
        from run import aggregate
    import bisect
    T = [k.t for k in c5]
    out = []
    for tf in tfs:
        if tf == "1D":
            ms = 86400000
            bars, cur = [], None
            for k in c5:                     # daily candles, UTC days
                st = k.t - k.t % ms
                if cur is None or cur[0] != st:
                    if cur:
                        bars.append(cur)
                    cur = [st, k.o, k.h, k.l, k.c]
                else:
                    cur[2], cur[3], cur[4] = max(cur[2], k.h), min(cur[3], k.l), k.c
            if cur and cur[0] + ms <= c5[-1].t + 300000:
                bars.append(cur)
        else:
            ms = TF_MIN[tf] * 60000
            bars = [[k.t, k.o, k.h, k.l, k.c] for k in aggregate(c5, TF_MIN[tf])]
        for i in range(2, len(bars)):
            a, c = bars[i - 2], bars[i]
            if c[3] > a[2]:
                d, lo, hi = 1, a[2], c[3]
            elif c[2] < a[3]:
                d, lo, hi = -1, c[2], a[3]
            else:
                continue
            made = c[0] + ms                 # known once candle 3 closed
            g = dict(tf=tf, d=d, lo=lo, hi=hi, t=made, mid=bars[i - 1][0], touch=None, fill=None)
            for k in c5[bisect.bisect_left(T, made):]:
                if k.t - made > CAP_MS:
                    break
                if d == 1:                   # bullish gap sits below price: filled from above
                    if g["touch"] is None and k.l < hi:
                        g["touch"] = k.t + 300000
                    if k.l <= lo:
                        g["fill"] = k.t + 300000
                        break
                else:
                    if g["touch"] is None and k.h > lo:
                        g["touch"] = k.t + 300000
                    if k.h >= hi:
                        g["fill"] = k.t + 300000
                        break
            out.append(g)
    out.sort(key=lambda g: g["t"])
    return out


def pending(gaps, t, price, side, tfs=("1H", "4H", "1D"), max_age=14 * 86400000):
    """Unfilled gaps at time t on one side of price (side 1: above, -1: below), nearest first."""
    res = []
    for g in gaps:
        if g["t"] > t or g["tf"] not in tfs or t - g["t"] > max_age:
            continue
        if (g["fill"] is not None and g["fill"] <= t) or g["d"] != -side:
            continue                     # an open bullish gap is always below price (filled from above), bearish above
        if side == 1 and g["hi"] > price:
            res.append((max(g["lo"], price) - price, g))
        elif side == -1 and g["lo"] < price:
            res.append((price - min(g["hi"], price), g))
    res.sort(key=lambda x: x[0])
    return res


def fmt_gap(g, fmt, hhmm):
    from datetime import datetime, timedelta, timezone
    day = datetime.fromtimestamp(g["mid"] / 1000, timezone(timedelta(hours=5, minutes=30))).strftime("%d %b ")
    return f"{g['tf']} FVG {fmt(g['lo'])}–{fmt(g['hi'])} ({day}{hhmm(g['mid'])})"


def sides(gaps, t, price, fmt, hhmm):
    """'Open FVGs: above … · below …' for messages, or ''."""
    up, dn = pending(gaps, t, price, 1), pending(gaps, t, price, -1)
    parts = []
    if up:
        parts.append("above " + fmt_gap(up[0][1], fmt, hhmm))
    if dn:
        parts.append("below " + fmt_gap(dn[0][1], fmt, hhmm))
    return ("Open FVGs: " + " · ".join(parts)) if parts else ""


def run(c5, zones, state, send, fmt, hhmm, gaps=None):
    """Trader video (Dec 19): a failed OB does not end the move while an FVG on its side is still open.
    12 weeks (to Dec 18): after a 15m / 1H OB failed, the nearest open 1H/4H/daily FVG on the OB's side was fully filled
    before the one on the other side in 23 of 51 cases (45%), where distance alone gives 33%; after any sharp move,
    34% vs 37% (no lean). A pull, not a sure thing. One alert per failure."""
    if not c5:
        return 0
    now = c5[-1].t + 300000
    gaps = gaps if gaps is not None else find(c5)
    keys, n = state.setdefault("fvgfail", []), 0
    for z in zones or []:
        f = z.get("fail")
        if z["tf"] not in ("15m", "1H") or z.get("wall_only") or not f or now - f > 3600000 or z.get("tg") is None:
            continue
        if z.get("hit") and z["hit"] <= f:
            continue                                   # it did its job first: not a failure
        key = f"{z['tf']}|{z['d']}|{z['entry']:.2f}|{f}"
        if key in keys:
            continue
        keys.append(key)
        d = z["d"]
        price = next((k.c for k in reversed(c5) if k.t + 300000 <= f), c5[-1].c)
        own, other = pending(gaps, f, price, d), pending(gaps, f, price, -d)
        side, opp = ("buy", "sell") if d == 1 else ("sell", "buy")
        lo, hi = sorted((z["entry"], z["sl"]))
        lines = [f"💥 {z['tf']} {side} {'OB' if z['kind'] == 'order block' else 'order flow'} {fmt(lo)}–{fmt(hi)} failed · {hhmm(f)}",
                 f"A body closed {'below' if d == 1 else 'above'} it at {hhmm(f)} before it reached its target {fmt(z['tg'])}."]
        if own:
            g = own[0][1]
            lines.append(f"But the {fmt_gap(g, fmt, hhmm)} {'above' if d == 1 else 'below'} is still open. "
                         f"A failed OB doesn't end the move while an FVG on its side is open: over the last 12 weeks "
                         f"price still went and filled that FVG first in 45% of cases, more than its distance alone "
                         f"explains (33%).")
            lines.append(f"So don't flip to {opp}s blindly: {fmt(g['hi'] if d == 1 else g['lo'])} is still a target, "
                         f"and {side} setups toward it can still work.")
            if other:
                lines.append(f"Other side: {fmt_gap(other[0][1], fmt, hhmm)} {'below' if d == 1 else 'above'}.")
        else:
            lines.append(f"No open 1H / 4H / daily FVG left {'above' if d == 1 else 'below'} to pull price back: "
                         f"respect the failure and wait for the next setup.")
            if other:
                lines.append(f"Next {'below' if d == 1 else 'above'}: {fmt_gap(other[0][1], fmt, hhmm)}.")
        send("\n".join(lines))
        n += 1
    state["fvgfail"] = keys[-200:]
    return n
