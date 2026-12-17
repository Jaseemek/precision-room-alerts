"""Replay the bot over past weeks: every 5m / 15m / 1H setup it would have alerted, and how each ended.

    python3 replay.py                    12 weeks, every trade
    python3 replay.py --one              one position at a time
    python3 replay.py --set BLOCK_OB=0   change an engine setting for this run (repeatable)
    python3 replay.py --list             print each trade
    python3 replay.py --refresh          download the prices again (cache: .replay_prices.json, not in git)

A trade opens when price reaches the entry (the "entry" alert) and the context filter (rulebook 8.5 / 9) lets it
through at that moment; it ends at the stop (-1R) or the target (+R). A candle that touches both counts as a loss.
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import engine
import run
from engine import Candle, Context, Engine, Settings

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, ".replay_prices.json")
WEEKS = 12


def _pages(start, interval, step_ms):
    """Twelve Data gives the latest 5,000 candles after start_date: page backwards with end_date."""
    import time
    import urllib.parse
    out, end = [], None
    while True:
        q = {"symbol": "XAU/USD", "interval": interval, "outputsize": 5000, "timezone": "UTC", "order": "ASC",
             "start_date": start.strftime("%Y-%m-%d %H:%M:%S"), "apikey": os.environ["TWELVEDATA_KEY"]}
        if end:
            q["end_date"] = end.strftime("%Y-%m-%d %H:%M:%S")
        js = run.http_json(f"{run.API}?{urllib.parse.urlencode(q)}")
        if js.get("status") != "ok":
            break
        part = []
        for v in js["values"]:
            t = int(datetime.strptime(v["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp() * 1000)
            part.append(Candle(t, float(v["open"]), float(v["high"]), float(v["low"]), float(v["close"])))
        part = [k for k in part if not out or k.t < out[0].t]
        if not part:
            break
        out = part + out
        if len(js["values"]) < 5000:
            break
        end = datetime.fromtimestamp((out[0].t - step_ms) / 1000, timezone.utc)
        time.sleep(8)   # free plan: 8 requests a minute
    now_ms = datetime.now(timezone.utc).timestamp() * 1000
    return [k for k in out if k.t + step_ms <= now_ms]


def load(refresh=False):
    if refresh or not os.path.exists(CACHE):
        run.load_env(os.path.join(HERE, ".env"))
        c5 = _pages(run.week_start(WEEKS), "5min", 300000)
        c1h = _pages(run.week_start(WEEKS + 30), "1h", 3600000)
        with open(CACHE, "w") as f:
            json.dump({"c5": [[k.t, k.o, k.h, k.l, k.c] for k in c5], "c1h": [[k.t, k.o, k.h, k.l, k.c] for k in c1h]}, f)
    with open(CACHE) as f:
        js = json.load(f)
    return ([Candle(*x) for x in js["c5"] if run.market_open(x[0])],
            [Candle(*x) for x in js["c1h"] if run.market_open(x[0])])


def build(c5, c1h):
    engines, runs = {}, []
    end = c5[-1].t + 300000
    for tf in sorted(run.TIMEFRAMES, key=lambda x: -run.TIMEFRAMES[x]):
        m = run.TIMEFRAMES[tf]
        if tf in ("4H", "1D"):
            cs = [k for k in run.aggregate_4h(c1h, 4 if tf == "4H" else 24) if k.t + m * 60000 <= end]
        else:
            cs = run.aggregate(c5, m)
        htf = run.HTF_FOR.get(tf)
        e = Engine(m * 60000, Settings(**run.HTF_SETTINGS.get(tf, {})),
                   htf_ms=run.TIMEFRAMES[htf] * 60000 if htf else None,
                   htf_breaks=engines[htf].breaks if htf and htf in engines else None)
        runs.append((tf, e.run(cs)))
        engines[tf] = e
    return engines, runs


def replay(c5, c1h, one=False):
    engines, runs = build(c5, c1h)
    ctx = Context(engines, c5)
    px = {k.t + 300000: k.c for k in c5}
    T = [k.t for k in c5]
    evs = sorted(((tf, ev) for tf, evs in runs if tf in engine.SETUP_TFS for ev in evs
                  if ev.what == "entry" or (ev.what == "early entry" and ev.counter)), key=lambda x: x[1].close_t)
    trades, busy_until, seen = [], 0, set()
    for tf, ev in evs:
        key = (tf, ev.d, round(ev.entry, 2), round(ev.sl, 2))
        if key in seen or ev.close_t < c5[0].t + 7 * 86400000:   # first week: structure still warming up
            continue
        seen.add(key)
        blk = ctx.block(tf, ev.d, ev.close_t, ev.counter, px.get(ev.close_t))
        if blk or (one and ev.close_t < busy_until):
            if blk:
                trades.append(dict(tf=tf, ev=ev, r=None, why=blk[0], end=None))
            continue
        risk = abs(ev.entry - ev.sl)
        if risk <= 0:
            continue
        rr = abs(ev.tp - ev.entry) / risk
        import bisect
        i = bisect.bisect_left(T, ev.close_t)
        r = end = None
        for k in c5[i:]:
            lo, hi = (k.l, k.h) if ev.d == 1 else (-k.h, -k.l)
            if lo <= ev.d * ev.sl:
                r, end = -1.0, k.t + 300000
                break
            if hi >= ev.d * ev.tp:
                r, end = rr, k.t + 300000
                break
        trades.append(dict(tf=tf, ev=ev, r=r, why=None, end=end))
        if one:
            busy_until = end or 1 << 62
    return trades


def main():
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a == "--set":
            k, v = args[i + 1].split("=")
            setattr(engine, k, type(getattr(engine, k))(int(v)) if not isinstance(getattr(engine, k), float) else float(v))
    c5, c1h = load("--refresh" in args)
    trades = replay(c5, c1h, "--one" in args)
    done = [x for x in trades if x["r"] is not None]
    blocked = {}
    for x in trades:
        if x["why"]:
            blocked[x["why"]] = blocked.get(x["why"], 0) + 1
    ist = timezone(timedelta(hours=5, minutes=30))
    if "--list" in args:
        for x in trades:
            ev = x["ev"]
            res = f"blocked {x['why']}" if x["why"] else ("open" if x["r"] is None else f"{x['r']:+.1f}R")
            print(f"{datetime.fromtimestamp(ev.close_t / 1000, ist):%a %d %b %H:%M} {x['tf']:>3} {'BUY ' if ev.d == 1 else 'SELL'} "
                  f"{ev.kind:12s} {ev.entry:9.2f} {'counter' if ev.counter else '':7s} {res}")
    wins = sum(1 for x in done if x["r"] > 0)
    print(f"{datetime.fromtimestamp(c5[0].t / 1000, ist):%d %b} - {datetime.fromtimestamp(c5[-1].t / 1000, ist):%d %b}: "
          f"{len(done)} trades, {wins} won, total {sum(x['r'] for x in done):+.1f}R · blocked {blocked}")


if __name__ == "__main__":
    main()
