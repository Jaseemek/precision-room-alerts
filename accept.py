"""Acceptance week (Dec 23 2026): the trader's markings for Dec 14-18 as checks. Finished = all of them pass.

    python3 accept.py --export      writes week.json (candles + the bot's reads) for the marking page
    python3 accept.py [marks.json]  compares what the bot reads now with the markings

Markings (one object each): {"id", "verdict": "right" | "gone" | "fix" | "missed", "tf", "kind": "OB" | "OF" | "CT", "side",
and the levels: OB t, lo, hi, idm · OF b, c · CT x}. Prices are the bot's own feed, so the tolerance is small.
Markings and prices stay out of this public repo (../analysis/marking).
"""
import json
import os
import sys
from datetime import datetime

import replay
import run
from engine import Candle, Context

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(HERE, "..", "analysis", "marking")
PRICES = os.path.join(DIR, "prices.json")       # frozen, so a price refresh can't move the test
KINDS = {"order block": "OB", "order flow": "OF", "counter-trade": "CT"}
LEVELS = {"OB": ("lo", "hi", "idm"), "OF": ("b", "c"), "CT": ("x",)}
TOL = 0.5


def _ms(s):
    return int(datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=run.IST).timestamp() * 1000)


START, END = _ms("2026-12-14 03:30"), _ms("2026-12-19 04:30")


def load():
    if not os.path.exists(PRICES):
        c5, c1h = replay.load()
        with open(PRICES, "w") as f:
            json.dump({"c5": [[k.t, k.o, k.h, k.l, k.c] for k in c5], "c1h": [[k.t, k.o, k.h, k.l, k.c] for k in c1h]}, f)
    with open(PRICES) as f:
        js = json.load(f)
    return [Candle(*x) for x in js["c5"]], [Candle(*x) for x in js["c1h"]]


def reads(c5, c1h):
    """Everything the bot read in the week on 15m and 1H, one entry per OB / order flow / counter confirmation."""
    engines, runs = replay.build(c5, c1h)
    ctx = Context(engines, c5)
    px = {k.t + 300000: k.c for k in c5}
    r = lambda v: None if v is None else round(v, 2)
    out = []
    for tf, evs in runs:
        if tf not in ("15m", "1H"):
            continue
        seen = set()
        for e in evs:
            if not START <= e.close_t <= END or e.what in ("held", "entry") or e.what.startswith("early"):
                continue
            w, kind = e.why or {}, KINDS[e.kind]
            key = (kind, e.d, w["ob_t"] if kind == "OB" else round(e.entry, 2))
            if key in seen:
                continue
            seen.add(key)
            b = ctx.block(tf, e.d, e.close_t, e.counter, px.get(e.close_t)) if kind != "CT" else None
            x = dict(tf=tf, kind=kind, side="buy" if e.d == 1 else "sell", at=e.close_t, counter=bool(e.counter),
                     held=b[0] if b else None, traded=True)
            if kind == "OB":
                x.update(t=w["ob_t"], lo=r(w["zone_lo"]), hi=r(w["zone_hi"]), idm=r(w["idm"]), bos=r(w["bos"]))
            elif kind == "OF":
                x.update(t=w["of_t"], a=r(w["a"]), b=r(w["b"]), c=r(w["c"]))
            else:
                x.update(t=e.t, x=r(e.entry))
            out.append(x)
        if tf == "1H":      # the OBs the chart draws ("OB holds") but the bot does not trade
            cs = run.aggregate(c5, 60)
            for t, d, lo, hi in engines[tf].obsInfo:
                if not START <= t <= END or not any(z["lo"] == lo and z["hi"] == hi for z in ctx.ob_info(d, t) if z["tf"] == tf):
                    continue
                k = next((k for k in reversed(cs) if k.t < t and abs(k.l - lo) < .01 and abs(k.h - hi) < .01), None)
                side = "buy" if d == 1 else "sell"
                if k is None or any(x["tf"] == tf and x["kind"] == "OB" and x["side"] == side and x["t"] == k.t for x in out):
                    continue
                out.append(dict(tf=tf, kind="OB", side=side, at=t, counter=False, held=None, traded=False, t=k.t,
                                lo=r(lo), hi=r(hi), idm=None, bos=None))
    out.sort(key=lambda x: (x["tf"] != "1H", x["at"]))
    used = {}
    for x in out:
        i = f"{x['tf']}-{x['kind']}-{x['side']}-{x['t'] // 60000}"
        used[i] = used.get(i, 0) + 1
        x["id"] = i if used[i] == 1 else f"{i}-{used[i]}"
    return out


def same(m, x):
    """does the bot's read x match the marking m? OBs are matched on their candle, then on the levels that were marked."""
    if any(m[k] != x[k] for k in ("tf", "kind", "side")):
        return False
    if m["kind"] == "OB" and m.get("t") is not None and m["t"] != x["t"]:
        return False
    keys = LEVELS[m["kind"]] if m["verdict"] != "gone" else {"OB": (), "OF": ("b",), "CT": ("x",)}[m["kind"]]
    return all(m.get(k) is None or (x.get(k) is not None and abs(m[k] - x[k]) <= TOL) for k in keys)


def check(marks, xs):
    rows = []
    for m in marks:
        hit = any(same(m, x) for x in xs)
        rows.append((hit != (m["verdict"] == "gone"), m))
    return rows


def main():
    c5, c1h = load()
    xs = reads(c5, c1h)
    if "--export" in sys.argv:
        r = lambda v: round(v, 2)
        cs = {tf: [[k.t, r(k.o), r(k.h), r(k.l), r(k.c)] for k in run.aggregate(c5, run.TIMEFRAMES[tf])
                   if START - 3 * 86400000 <= k.t <= END] for tf in ("1H", "15m")}
        with open(os.path.join(DIR, "week.json"), "w") as f:
            json.dump({"candles": cs, "reads": xs}, f, separators=(",", ":"))
        print(len(xs), "reads exported")
        return
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    with open(args[0] if args else os.path.join(DIR, "marks.json")) as f:
        marks = [m for m in json.load(f) if m.get("verdict") in ("right", "gone", "fix", "missed")]
    rows = check(marks, xs)
    for ok, m in rows:
        if not ok:
            lv = " ".join(f"{k} {m[k]}" for k in LEVELS[m["kind"]] if m.get(k) is not None)
            t = datetime.fromtimestamp(m["t"] / 1000, run.IST).strftime("%a %d %b %H:%M") if m.get("t") else ""
            print(f"FAIL {m['verdict']:6} {m['tf']} {m['side']} {m['kind']} {t} {lv}  {m.get('note') or ''}")
    n = sum(ok for ok, _ in rows)
    print(f"{n} of {len(rows)} markings pass")
    sys.exit(0 if rows and n == len(rows) else 1)


if __name__ == "__main__":
    main()
