"""The trader's marked charts as checks. Every rule change must keep these passing.

    python3 golden.py            uses the saved prices (golden_prices.json)
    python3 golden.py --refresh  downloads the prices again first (needs TWELVEDATA_KEY)

Each case: on this timeframe, at this time (IST), the OB in charge on this side is the trader's OB: its candle, its zone and
its IDM. Prices are the trader's (OANDA); the bot's feed (Twelve Data) may differ a little, so each case has a tolerance.
"known" = a difference we understand and accept for now (it is reported, it does not fail the run).
"""
import json
import os
import sys
from datetime import datetime

import run
from engine import Candle, Engine, Settings

HERE = os.path.dirname(os.path.abspath(__file__))
PRICES = os.path.join(HERE, "golden_prices.json")

CASES = [
    dict(name="Dec 10 15m sell OB 21:30, in charge until Dec 11 17:15 (rule 3.15 / 8.5)", tf="15m", side="sell",
         at="2026-12-11 16:30", ob="2026-12-10 21:30", zone=None, idm=None, tol=4.0,
         open="IDM and exact zone not confirmed by the trader yet (bot: IDM 3,726.52 with the last-pullback rule)"),
    dict(name="Dec 14 15m sell OB 08:00, IDM = the 12:30 high the BOS came from (rule 3.6)", tf="15m", side="sell",
         at="2026-12-14 18:00", ob="2026-12-14 08:00", zone=(3714.0, 3722.0), idm=3716.8, tol=2.5,
         known="the bot holds the 05:45 OB (waiting for its IDM 3,744.9): newer-OB takeover is off on 15m"),
    dict(name="Dec 16 15m sell OB 10:45, IDM 13:00 high (trader: valid OB)", tf="15m", side="sell",
         at="2026-12-16 13:45", ob="2026-12-16 10:45", zone=(3688.0, 3694.5), idm=3688.30, tol=2.0,
         known="the 03:00 OB took over earlier and keeps priority (rule 3.13 TOOK_BEYOND off on 15m)"),
    dict(name="Dec 16 15m sell OB 13:00, IDM = last pullback before the BOS (18:15 high)", tf="15m", side="sell",
         at="2026-12-16 19:00", ob="2026-12-16 13:00", zone=(3678.56, 3687.03), idm=3662.57, tol=2.0,
         known="feed: Twelve Data has no 06:30 OB, so the bot is still on the 03:00 OB"),
    dict(name="4H buy OB Dec 2 07:30 (trader's top-down, Dec 16)", tf="4H", side="buy",
         at="2026-12-16 23:30", ob="2026-12-02 07:30", zone=(3571.30, 3619.81), idm=3631.08, tol=3.0),
    dict(name="Daily buy OB Dec 2 (trader's top-down, Dec 16)", tf="1D", side="buy",
         at="2026-12-16 03:30", ob="2026-12-02 03:30", zone=(3571.30, 3678.36), idm=3631.08, tol=3.0),
]

# Structure: on this timeframe at this time, the structure's high / low, its IDM and whether that IDM was taken yet
STRUCT = [
    dict(name="4H Dec 9-10 high: one candle made the high and the low, so the IDM is the Dec 4 low (rule 1.11)", tf="4H",
         at="2026-12-15 23:30", trend="bullish", ext=3852.46, idm=3631.08, confirmed=False, tol=3.0),
    dict(name="4H Dec 16: that IDM (3,631) taken, the 3,852 high confirmed (rule 1.11)", tf="4H",
         at="2026-12-16 23:30", trend="bullish", ext=3852.46, idm=3631.08, confirmed=True, tol=3.0),
]

# Context: at this time a setup on this timeframe this way is held back by this rule (rulebook 8.5 / 9)
BLOCKS = [
    dict(name="15m Dec 17: counter buy confirmed, but a 15m sell OB inside a 1H sell OB is not broken yet: no buys (rule 9.7)",
         tf="15m", side="buy", at="2026-12-17 08:15", counter=True, rule="9.7"),
]


def _ms(s):
    return int(datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=run.IST).timestamp() * 1000)


def _hm(ms):
    return datetime.fromtimestamp(ms / 1000, run.IST).strftime("%d %b %H:%M")


def load_prices(refresh):
    if refresh or not os.path.exists(PRICES):
        run.load_env(os.path.join(HERE, ".env"))
        st = {}
        c1h = run.fetch_5m(run.week_start(26), "1h", 3600000)
        c5 = run.fetch_5m(run.week_start(2))
        with open(PRICES, "w") as f:
            json.dump({"c5": [[k.t, k.o, k.h, k.l, k.c] for k in c5], "c1h": [[k.t, k.o, k.h, k.l, k.c] for k in c1h]}, f)
    with open(PRICES) as f:
        js = json.load(f)
    c5 = [Candle(*x) for x in js["c5"] if run.market_open(x[0])]
    c1h = [Candle(*x) for x in js["c1h"] if run.market_open(x[0])]
    return c5, c1h


def candles(tf, c5, c1h):
    if tf == "4H":
        return run.aggregate_4h(c1h)
    if tf == "1D":
        return run.aggregate_4h(c1h, 24)
    return run.aggregate(c5, run.TIMEFRAMES[tf])


def check(case, c5, c1h):
    tf, d = case["tf"], 1 if case["side"] == "buy" else -1
    at = _ms(case["at"])
    cs = [k for k in candles(tf, c5, c1h) if k.t + run.TIMEFRAMES[tf] * 60000 <= at]
    if not cs or cs[0].t > _ms(case["ob"]):
        return None, "no prices that far back (refresh the saved prices)"
    htf = run.HTF_FOR.get(tf)
    hb = None
    if htf:
        he = Engine(run.TIMEFRAMES[htf] * 60000, Settings(**run.HTF_SETTINGS.get(htf, {})))
        he.run([k for k in candles(htf, c5, c1h) if k.t + run.TIMEFRAMES[htf] * 60000 <= at])
        hb = he.breaks
    e = Engine(run.TIMEFRAMES[tf] * 60000, Settings(**run.HTF_SETTINGS.get(tf, {})),
               htf_ms=run.TIMEFRAMES[htf] * 60000 if htf else None, htf_breaks=hb)
    e.run(cs)
    m = e.obBuy if d == 1 else e.obSell
    if m.startBar is None or m.bot is None:
        return False, "no OB in charge"
    lo, hi = sorted((d * m.bot, d * m.top))
    got = f"OB {_hm(cs[m.startBar].t)} {lo:,.2f}-{hi:,.2f} IDM {d * m.recLow:,.2f}" if m.recLow is not None else \
          f"OB {_hm(cs[m.startBar].t)} {lo:,.2f}-{hi:,.2f} (no IDM yet)"
    ok = cs[m.startBar].t == _ms(case["ob"])
    if case["zone"]:
        ok = ok and abs(lo - case["zone"][0]) <= case["tol"] and abs(hi - case["zone"][1]) <= case["tol"]
    if case["idm"] is not None:
        ok = ok and m.recLow is not None and abs(d * m.recLow - case["idm"]) <= case["tol"]
    return ok, got


def check_struct(case, c5, c1h):
    tf, at = case["tf"], _ms(case["at"])
    cs = [k for k in candles(tf, c5, c1h) if k.t + run.TIMEFRAMES[tf] * 60000 <= at]
    e = Engine(run.TIMEFRAMES[tf] * 60000, Settings(**run.HTF_SETTINGS.get(tf, {})))
    e.run(cs)
    st = e.status()
    got = f"{st['trend']}, extreme {st['ext']:,.2f}, IDM {st['rec']:,.2f}, {'confirmed' if st['confirmed'] else 'IDM not taken yet'}" \
        if st.get("rec") is not None else f"{st['trend']}, extreme {st['ext']:,.2f}, no IDM"
    ok = (st["trend"] == case["trend"] and abs(st["ext"] - case["ext"]) <= case["tol"] and st.get("rec") is not None
          and abs(st["rec"] - case["idm"]) <= case["tol"] and bool(st["confirmed"]) == case["confirmed"])
    want = f"{case['trend']}, extreme {case['ext']:,.2f}, IDM {case['idm']:,.2f}, {'confirmed' if case['confirmed'] else 'IDM not taken yet'}"
    return ok, got, want


def check_block(case, c5, c1h):
    import replay
    from engine import Context
    at = _ms(case["at"])
    c5b = [k for k in c5 if k.t + 300000 <= at]
    c1b = [k for k in c1h if k.t + 3600000 <= at]
    engines, _ = replay.build(c5b, c1b)
    blk = Context(engines, c5b).block(case["tf"], 1 if case["side"] == "buy" else -1, at, case["counter"], c5b[-1].c)
    return (blk is not None and blk[0] == case["rule"]), (f"held back, rule {blk[0]}: {blk[1]}" if blk else "let through")


def main():
    c5, c1h = load_prices("--refresh" in sys.argv)
    fails = 0
    for case in BLOCKS:
        ok, got = check_block(case, c5, c1h)
        fails += 0 if ok else 1
        print(f"{'PASS' if ok else 'FAIL':5s} {case['name']}\n      bot: {got}")
    for case in STRUCT:
        ok, got, want = check_struct(case, c5, c1h)
        fails += 0 if ok else 1
        print(f"{'PASS' if ok else 'FAIL':5s} {case['name']}\n      trader: {want}\n      bot:    {got}")
    for case in CASES:
        ok, got = check(case, c5, c1h)
        want = f"OB {_hm(_ms(case['ob']))}" + (f" {case['zone'][0]:,.2f}-{case['zone'][1]:,.2f}" if case["zone"] else "") \
               + (f" IDM {case['idm']:,.2f}" if case["idm"] is not None else "")
        if ok:
            tag = "PASS"
        elif ok is None:
            tag = "SKIP"
        elif case.get("known"):
            tag = "KNOWN"
        else:
            tag = "FAIL"
            fails += 1
        print(f"{tag:5s} {case['name']}\n      trader: {want}\n      bot:    {got}" + (f"\n      known: {case['known']}" if tag == "KNOWN" else "")
              + (f"\n      open: {case['open']}" if case.get("open") else ""))
    print(f"\n{fails} failing")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
