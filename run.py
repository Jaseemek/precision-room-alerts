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
    early = ev.what.startswith("early")
    label = {"entry": "ENTRY", "ready": "ready", "early entry": "price at entry", "early ready": "valid"}[ev.what]
    head = (("EARLY · " if early else "") + ("COUNTER-TREND " if ev.counter else "")
            + f"{side} {SYMBOL} {tf} · {ev.kind} {label}")
    body = f"Entry {fmt(ev.entry)} · SL {fmt(ev.sl)} · TP {fmt(ev.tp)} (1:{2 if ev.counter else 3})"
    note = {"entry": "Price reached the entry.",
            "ready": "Every condition met. Waiting for price at the entry.",
            "early entry": "Price reached a valid zone, but the 15m has not broken yet. Early / aggressive entry only.",
            "early ready": "Valid zone on this timeframe. The 15m has not broken yet, so it is early."}[ev.what]
    return f"{head}\n{body}\n{note}\nCandle closed {when}"


def snapshot(engines, last_price, last_close):
    """Plain-text picture of what the bot is watching right now (sent when you message the bot)."""
    when = datetime.fromtimestamp(last_close / 1000, IST).strftime("%d %b %H:%M IST")
    out = [f"Precision Room · {SYMBOL}", f"Price {fmt(last_price)} (candle closed {when})"]
    for tf in ("1H", "15m", "5m"):
        if tf not in engines:
            continue
        st = engines[tf].status()
        bull = st["trend"] == "bullish"
        out.append("")
        line = f"{tf}: {st['trend'].upper()}{' (confirmed)' if st['confirmed'] else ''}"
        if st["ext"] is not None:
            line += f" · {'high' if bull else 'low'} {fmt(st['ext'])}"
        out.append(line)
        if st["rec"] is not None:
            out.append(f"  IDM if price trades {'below' if bull else 'above'} {fmt(st['rec'])}")
        if st["prot"] is not None:
            out.append(f"  DF if a candle closes {'below' if bull else 'above'} {fmt(st['prot'])}")
        if st["ctPhase"] == 3 and st["ctDir"]:
            out.append(f"  Counter-trade {'BUY' if st['ctDir'] == 1 else 'SELL'} confirmed (closed beyond {fmt(st['ctX'])})")
        elif st["ctPhase"] in (1, 2) and st["ctX"] is not None:
            out.append(f"  IDM taken · counter-trade if a candle closes {'above' if not bull else 'below'} {fmt(st['ctX'])}")
        for z in st["setups"]:
            side = "Buy" if z["d"] == 1 else "Sell"
            if z["stage"] == "valid":
                extra = "" if z["htfOk"] else " (15m not broken yet: early)"
                ct = " counter-trend" if z["counter"] else ""
                out.append(f"  {side}{ct} {z['kind']} valid: entry {fmt(z['entry'])} · SL {fmt(z['sl'])} · TP {fmt(z['tp'])}{extra}")
            else:
                need = "needs IDM + BOS" if z["kind"] == "order block" else "needs pullback + break"
                out.append(f"  {side} {z['kind']} forming at {fmt(z['bot'])} – {fmt(z['top'])} ({need})")
    out.append("")
    out.append("Analysis only, not advice. Check your chart before trading.")
    return "\n".join(out)


HELP = ("Send me any message (or /status) and I'll reply with what I'm watching: structure, IDM and DF levels, "
        "counter-trade state and valid setups on 1H, 15m and 5m. I reply within a few minutes.")


def answer_messages(state, snap):
    """Reply to messages you sent the bot since the last check (only your own chat)."""
    if os.environ.get("DRY_RUN") or not snap:
        return
    tok, me = os.environ["TELEGRAM_TOKEN"], str(os.environ["TELEGRAM_CHAT_ID"])
    q = urllib.parse.urlencode({"offset": state.get("tg_offset", 0), "timeout": 0, "allowed_updates": '["message"]'})
    js = http_json(f"https://api.telegram.org/bot{tok}/getUpdates?{q}")
    asked = False
    for u in js.get("result", []):
        state["tg_offset"] = u["update_id"] + 1
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) != me:
            continue
        text = (m.get("text") or "").strip().lower()
        if text in ("/help", "help"):
            send(HELP)
        elif text != "/start":
            asked = True
    if asked:
        send(snap)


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
        answer_messages(state, state.get("snapshot"))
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
        state["snapshot"] = snapshot(engines, c5[-1].c, c5[-1].t + 300000)
        if os.environ.get("DRY_RUN"):
            print("--- snapshot\n" + state["snapshot"])
        answer_messages(state, state["snapshot"])
    with open(state_file, "w") as f:
        json.dump(state, f)
    print(f"sent {sent}")


if __name__ == "__main__":
    sys.exit(main())
