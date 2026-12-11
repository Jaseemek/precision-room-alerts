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
    return f"{p:,.3f}"


def message(tf, ev):
    side = "BUY" if ev.d == 1 else "SELL"
    when = datetime.fromtimestamp(ev.close_t / 1000, IST).strftime("%d %b %H:%M IST")
    if ev.what == "confirmed":
        return (f"COUNTER-TRADE {side} confirmed · {SYMBOL} {tf}\n"
                f"A candle closed {'above' if ev.d == 1 else 'below'} {fmt(ev.entry)} (the IDM move's {'high' if ev.d == 1 else 'low'}).\n"
                f"Watching for a {'bullish' if ev.d == 1 else 'bearish'} OB / order flow.\nCandle closed {when}")
    head = ("COUNTER-TREND " if ev.counter else "") + f"{side} {SYMBOL} {tf} · {ev.kind} " + ("ENTRY" if ev.what == "entry" else "ready")
    body = f"Entry {fmt(ev.entry)} · SL {fmt(ev.sl)} · TP {fmt(ev.tp)} (1:{2 if ev.counter else 3})"
    note = "Price reached the entry." if ev.what == "entry" else "Every condition met. Waiting for price at the entry."
    return f"{head}\n{body}\n{note}\nCandle closed {when}"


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
            if ev.close_t > seen:
                send(message(tf, ev))
                sent += 1
        state[tf] = max(last_close, seen)
        print(f"{tf}: {len(candles)} candles, last closed {datetime.fromtimestamp(last_close/1000, IST):%d %b %H:%M IST}, "
              f"structure {eng.status()['trend']}, {len(events)} events in history")
    with open(state_file, "w") as f:
        json.dump(state, f)
    print(f"sent {sent}")


if __name__ == "__main__":
    sys.exit(main())
