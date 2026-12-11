"""Precision Room alert bot: checks XAUUSD on several timeframes and sends new setups to Telegram.

Environment:
  TWELVEDATA_KEY    API key of a free Twelve Data account (twelvedata.com)
  TELEGRAM_TOKEN    bot token from @BotFather
  TELEGRAM_CHAT_ID  your chat id with the bot
  STATE_FILE        where to remember what was already sent (default state.json)
  DRY_RUN=1         print instead of sending

Run every few minutes (GitHub Actions does this, see .github/workflows/alerts.yml).
"""
import json
import re
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from engine import Candle, Engine, Settings

SYMBOL = "XAUUSD"
# timeframe -> minutes. Every timeframe is built from the same 5m candles, so one data request per run is enough.
TIMEFRAMES = {"15m": 15, "5m": 5, "1H": 60}
HTF_FOR = {"5m": "15m"}          # rulebook 3.4: 5m setups need a 15m break first
IST = timezone(timedelta(hours=5, minutes=30))
API = "https://api.twelvedata.com/time_series"


def http_json(url, headers=None, data=None):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "precision-room-bot"}, data=data)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def week_start(weeks_back):
    """A fixed starting point (Monday 00:00 UTC, N weeks back), so every run replays the same history."""
    now = datetime.now(timezone.utc)
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return monday - timedelta(weeks=weeks_back)


def fetch_5m(start):
    """XAU/USD 5-minute candles from Twelve Data (free plan: 800 requests a day; this uses 1 per run)."""
    q = urllib.parse.urlencode({"symbol": "XAU/USD", "interval": "5min", "outputsize": 5000, "timezone": "UTC",
                                "order": "ASC", "start_date": start.strftime("%Y-%m-%d %H:%M:%S"),
                                "apikey": os.environ["TWELVEDATA_KEY"]})
    js = http_json(f"{API}?{q}")
    if js.get("status") != "ok":
        raise SystemExit("Twelve Data error: " + str(js.get("message", js)))
    now_ms = datetime.now(timezone.utc).timestamp() * 1000
    out = []
    for v in js["values"]:
        t = int(datetime.strptime(v["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp() * 1000)
        if t + 300000 <= now_ms:   # closed candles only
            out.append(Candle(t, float(v["open"]), float(v["high"]), float(v["low"]), float(v["close"])))
    return out


def aggregate(c5, minutes):
    """Build 15m / 1H candles from 5m ones (UTC-aligned, like the TradingView chart). Only finished candles."""
    if minutes == 5:
        return c5
    ms = minutes * 60000
    out, cur = [], None
    for k in c5:
        start = k.t - k.t % ms
        if cur is None or cur.t != start:
            if cur is not None:
                out.append(cur)
            cur = Candle(start, k.o, k.h, k.l, k.c)
        else:
            cur.h, cur.l, cur.c = max(cur.h, k.h), min(cur.l, k.l), k.c
    if cur is not None and c5 and c5[-1].t + 300000 >= cur.t + ms:
        out.append(cur)   # the last one only if its final 5m candle has closed
    return out


def fmt(p):
    return f"{p:,.2f}"


def hhmm(ms):
    return datetime.fromtimestamp(ms / 1000, IST).strftime("%H:%M")


# ───────────── Alerts: short, 3 lines ─────────────
def message(tf, ev):
    side = "BUY" if ev.d == 1 else "SELL"
    dot = "🟢" if ev.d == 1 else "🔴"
    kind = "OB" if ev.kind == "order block" else "order flow"
    if ev.what == "confirmed":
        return (f"🔄 Counter {side} confirmed · {tf}\n"
                f"Closed {'above' if ev.d == 1 else 'below'} {fmt(ev.entry)}. Watching for a {side.lower()} OB / order flow.\n"
                f"{hhmm(ev.close_t)}")
    rr = 2 if ev.counter else 3
    head = {"entry": f"{dot} {side} · {tf} {kind} · ENTRY",
            "ready": f"{dot} {side} · {tf} {kind} · ready",
            "early entry": f"⚡ EARLY {side} · {tf} {kind} · price at entry",
            "early ready": f"⚡ EARLY {side} · {tf} {kind} · valid"}[ev.what]
    if ev.counter:
        head += " (counter)"
    tail = {"entry": "Price at entry", "ready": "Waiting for price",
            "early entry": "15m not broken yet", "early ready": "15m not broken yet"}[ev.what]
    return f"{head}\n{fmt(ev.entry)} · SL {fmt(ev.sl)} · TP {fmt(ev.tp)} (1:{rr})\n{tail} · {hhmm(ev.close_t)}"


# ───────────── Chat: answer only what was asked ─────────────
def build_view(engines, price, close_t):
    return {"price": price, "t": close_t, "tfs": {tf: engines[tf].status() for tf in ("1H", "15m", "5m") if tf in engines}}


def _trend_word(st):
    return ("bullish" if st["trend"] == "bullish" else "bearish") + ("" if st["confirmed"] else " (not confirmed)")


def _setup_lines(tf, st, side=None):
    out = []
    for z in st["setups"]:
        if side and z["d"] != side:
            continue
        s = "Buy" if z["d"] == 1 else "Sell"
        k = "OB" if z["kind"] == "order block" else "order flow"
        if z["stage"] == "valid":
            note = "" if z["htfOk"] else " · early, 15m not broken"
            ct = " counter" if z["counter"] else ""
            out.append(f"{tf} {s}{ct} {k}: {fmt(z['entry'])} · SL {fmt(z['sl'])} · TP {fmt(z['tp'])}{note}")
        else:
            out.append(f"{tf} {s} {k} forming {fmt(z['bot'])}–{fmt(z['top'])}")
    return out


def _levels(tf, st):
    bull = st["trend"] == "bullish"
    parts = []
    if st["ext"] is not None:
        parts.append(f"{'high' if bull else 'low'} {fmt(st['ext'])}")
    if st["rec"] is not None:
        parts.append(f"IDM {fmt(st['rec'])}")
    if st["prot"] is not None:
        parts.append(f"DF {fmt(st['prot'])}")
    return f"{tf} {_trend_word(st)}: " + " · ".join(parts)


def _counter(tf, st):
    bull = st["trend"] == "bullish"
    if st["ctPhase"] == 3 and st["ctDir"]:
        return f"{tf}: counter {'BUY' if st['ctDir'] == 1 else 'SELL'} confirmed"
    if st["ctPhase"] in (1, 2) and st["ctX"] is not None:
        return f"{tf}: IDM taken, counter if a candle closes {'below' if bull else 'above'} {fmt(st['ctX'])}"
    return f"{tf}: no counter-trade"


def reply(text, view):
    """A short answer to one message, from the bot's latest reading of the chart."""
    t = text.lower()
    tfs_all = list(view["tfs"])
    pats = (("1H", r"\b1\s?h|hour|\b60\b"), ("15m", r"\b15"), ("5m", r"(?<!1)\b5\s?m|(?<!\d)5\s?min|five"))
    asked = [tf for tf, p in pats if re.search(p, t)]
    tfs = asked or tfs_all
    V = view["tfs"]
    side = 1 if "buy" in t or "long" in t else -1 if "sell" in t or "short" in t else None
    price = f"Gold {fmt(view['price'])} ({hhmm(view['t'])})"
    valid = [ln for tf in tfs_all for ln in _setup_lines(tf, V[tf]) if "forming" not in ln]

    if t in ("/help", "help", "?") or "what can you" in t:
        return ("Ask me things like:\n• 15m? / 5m trend?\n• any setup? / buy setups?\n• levels? (IDM, DF)\n"
                "• counter?\n• price?\n• full (everything)\nAlerts come on their own when a setup is on.")
    if any(k in t for k in ("full", "status", "everything", "all tf", "overview")):
        lines = [price] + [_levels(tf, V[tf]) for tf in tfs]
        lines += [ln for tf in tfs for ln in _setup_lines(tf, V[tf])] or ["No setups right now."]
        return "\n".join(lines)
    if any(k in t for k in ("setup", "trade", "entry", "opportunit", "signal", "zone", " ob", "order")) or side:
        lines = [ln for tf in tfs for ln in _setup_lines(tf, V[tf], side)]
        if not lines:
            what = {1: "buy ", -1: "sell "}.get(side, "")
            return f"No {what}setup on {'/'.join(tfs)} right now. I'll alert you when one forms."
        return "\n".join(lines)
    if "counter" in t:
        return "\n".join(_counter(tf, V[tf]) for tf in tfs)
    if any(k in t for k in ("idm", "df", "level", "high", "low", "liquidity")):
        return "\n".join(_levels(tf, V[tf]) for tf in tfs)
    if "price" in t or "where" in t:
        return price
    if any(k in t for k in ("trend", "bias", "structure", "direction", "scenario", "market", "doing", "going")) or asked:
        return "\n".join(_levels(tf, V[tf]) for tf in tfs)
    if re.fullmatch(r"\W*(thanks?( you)?|thx|ok(ay)?|great|nice|cool|got it)\W*", t):
        return "👍"
    # greeting or anything else: one-line picture
    bias = " · ".join(f"{tf} {'↑' if V[tf]['trend'] == 'bullish' else '↓'}" for tf in tfs_all)
    tail = f"{len(valid)} valid setup{'s' if len(valid) != 1 else ''}." if valid else "No valid setup right now."
    hi = "Hey 👋 " if any(t.startswith(g) for g in ("hi", "hey", "hello", "yo", "gm", "good")) else ""
    return f"{hi}{price}\n{bias}\n{tail}"


def answer_messages(state, view):
    """Reply to messages you sent the bot since the last check (only your own chat)."""
    if os.environ.get("DRY_RUN") or not view:
        return
    tok, me = os.environ["TELEGRAM_TOKEN"], str(os.environ["TELEGRAM_CHAT_ID"])
    q = urllib.parse.urlencode({"offset": state.get("tg_offset", 0), "timeout": 0, "allowed_updates": '["message"]'})
    js = http_json(f"https://api.telegram.org/bot{tok}/getUpdates?{q}")
    for u in js.get("result", []):
        state["tg_offset"] = u["update_id"] + 1
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) != me or not m.get("text") or m["text"].strip() == "/start":
            continue
        send(reply(m["text"].strip(), view))


def send(text):
    if os.environ.get("DRY_RUN"):
        print("---\n" + text)
        return
    url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text}).encode()
    http_json(url, data=data)


def load_env(path=".env"):
    """For local runs: read KEY=value lines from .env (never committed)."""
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                if "=" in line and not line.strip().startswith("#"):
                    k, v = line.strip().split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip())


def main():
    load_env()
    state_file = os.environ.get("STATE_FILE", "state.json")
    state = {}
    if os.path.exists(state_file):
        with open(state_file) as f:
            state = json.load(f)
    engines = {}
    sent = 0
    # nothing new since the last check (no 5m candle has closed): just answer messages from the last picture
    latest_close = int(time.time() * 1000) // 300000 * 300000
    if state.get("5m", 0) >= latest_close:
        answer_messages(state, state.get("view"))
        with open(state_file, "w") as f:
            json.dump(state, f)
        print("no new candle; messages answered")
        return
    c5 = fetch_5m(week_start(2))
    # the server wakes up just after each 5m candle closes; if the data source hasn't published it yet, wait a little
    expected = int(time.time() * 1000) // 300000 * 300000
    for _ in range(3):
        if c5 and c5[-1].t + 300000 >= expected:
            break
        time.sleep(15)
        c5 = fetch_5m(week_start(2))
    # higher timeframes first, so lower ones can read their breaks
    for tf in sorted(TIMEFRAMES, key=lambda x: -TIMEFRAMES[x]):
        minutes = TIMEFRAMES[tf]
        candles = aggregate(c5, minutes)
        if not candles:
            continue
        htf = HTF_FOR.get(tf)
        eng = Engine(minutes * 60000, Settings(),
                     htf_ms=TIMEFRAMES[htf] * 60000 if htf else None,
                     htf_breaks=engines[htf].breaks if htf and htf in engines else None)
        events = eng.run(candles)
        engines[tf] = eng
        last_close = candles[-1].t + minutes * 60000
        seen = state.get(tf)
        if seen is None:
            # first run: only what happened on the last closed candle
            seen = last_close - 1
        for ev in events:
            # early alerts (before the 15m break) only for counter-trend setups after a confirmed counter-trade
            if ev.what.startswith("early") and not ev.counter:
                continue
            if ev.close_t > seen:
                send(message(tf, ev))
                sent += 1
        state[tf] = max(last_close, seen)
        print(f"{tf}: {len(candles)} candles, last closed {datetime.fromtimestamp(last_close/1000, IST):%d %b %H:%M IST}, "
              f"structure {eng.status()['trend']}, {len(events)} events in history")
    if c5:
        state.pop("snapshot", None)
        state["view"] = build_view(engines, c5[-1].c, c5[-1].t + 300000)
        answer_messages(state, state["view"])
    with open(state_file, "w") as f:
        json.dump(state, f)
    print(f"sent {sent}")


if __name__ == "__main__":
    sys.exit(main())
