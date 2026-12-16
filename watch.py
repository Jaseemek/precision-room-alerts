"""Chart watch list: OBs the trader sees on the TradingView chart (OANDA) that the bot's own feed did not form.

watch.json holds them, one entry each:
  {"id": "dec16-15m-sell", "tf": "15m", "side": "sell", "ob": "13:00", "idm": 3662.57,
   "entry": 3678.56, "sl": 3687.03, "tp": 3653.15, "from": "2026-12-16 18:45", "until": "2026-12-19 03:30"}
Times are IST. The bot follows each one on its 5m candles and sends:
  1. IDM taken (price went past the IDM): ready, wait for price
  2. entry (price came back to the entry)
  3. the result: target or stop
Prices are the chart's. The bot's feed (Twelve Data) can differ by a little: it follows the chart's levels (trader, Dec 16).
"""
import json
import os
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def _ms(s):
    return int(datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=IST).timestamp() * 1000)


def load(path=None):
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "watch.json")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return json.load(f)


def step(w, c5, stage):
    """Walk the 5m candles after the watch started. Returns the list of (stage, close_t, price) reached, in order."""
    d = 1 if w["side"] == "buy" else -1
    start, end = _ms(w["from"]), _ms(w["until"]) if w.get("until") else None
    out, st = [], 0
    for k in c5:
        if k.t < start:
            continue
        if end and k.t >= end and st < 2:
            out.append(("expired", k.t, None))
            break
        close_t = k.t + 300000
        hi, lo = (k.h, k.l) if d == -1 else (-k.l, -k.h)   # sell space: up = toward the IDM and the entry
        idm, en, sl, tp = (w["idm"], w["entry"], w["sl"], w["tp"]) if d == -1 else (-w["idm"], -w["entry"], -w["sl"], -w["tp"])
        if st == 0:
            if hi >= idm:
                st = 1
                out.append(("idm", close_t, w["idm"]))
                # the same candle may also reach the entry
            else:
                continue
        if st == 1:
            if hi >= en:
                st = 2
                out.append(("entry", close_t, w["entry"]))
                if hi >= sl:
                    out.append(("stop", close_t, w["sl"]))
                    break
                continue
            continue   # like the chart: a valid OB waits for price (no cancelling on the target side)
        if st == 2:
            if hi >= sl:
                out.append(("stop", close_t, w["sl"]))
                break
            if lo <= tp:
                out.append(("target", close_t, w["tp"]))
                break
    return out


def text(w, what, close_t, fmt, hhmm):
    side = w["side"].upper()
    dot = "🔴" if w["side"] == "sell" else "🟢"
    head = f"{dot} {side} · {w['tf']} OB {w['ob']} (chart)"
    plan = f"Entry {fmt(w['entry'])} · SL {fmt(w['sl'])} · TP {fmt(w['tp'])}"
    past = "above" if w["side"] == "sell" else "below"
    return {
        "idm": f"{head} · IDM (OB) taken · {hhmm(close_t)}\nPrice went {past} the IDM {fmt(w['idm'])}: the OB is valid. "
               f"Ready, wait for price.\n{plan}\nCheck the 1H on the chart before you take it.",
        "entry": f"{head} · ENTRY · {hhmm(close_t)}\nPrice reached the OB at {fmt(w['entry'])}.\n{plan}",
        "target": f"✅ {side} · {w['tf']} OB {w['ob']} (chart) · target {fmt(w['tp'])} reached · {hhmm(close_t)}",
        "stop": f"❌ {side} · {w['tf']} OB {w['ob']} (chart) · stopped at {fmt(w['sl'])} · {hhmm(close_t)}",
        "expired": f"⚪ {side} · {w['tf']} OB {w['ob']} (chart) · no longer followed (watch ended) · {hhmm(close_t)}",
    }[what]


def run(c5, sent_keys, send, fmt, hhmm, path=None):
    """Send every stage not sent yet. sent_keys is the bot's shared already-sent list (kept across runs)."""
    n = 0
    for w in load(path):
        for what, close_t, _ in step(w, c5, None):
            k = f"m|{w['id']}|{what}"
            if k in sent_keys:
                continue
            sent_keys.append(k)
            send(text(w, what, close_t, fmt, hhmm))
            n += 1
    return n
