"""Precision Room alert bot: checks XAUUSD on several timeframes and sends new setups to Telegram.

Environment:
  TWELVEDATA_KEY    API key of a free Twelve Data account (twelvedata.com)
  TELEGRAM_TOKEN    bot token from @BotFather
  TELEGRAM_CHAT_ID  your chat id with the bot
  STATE_FILE        where to remember what was already sent (default state.json)
  DRY_RUN=1         print instead of sending

Run every few minutes (GitHub Actions does this, see .github/workflows/alerts.yml).
"""
import html
import json
import re
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from engine import Context, Candle, Engine, Settings, topdown, brief
from cards import Cards, tg
import watch
import obob
import fvg

SYMBOL = "XAUUSD"
# timeframe -> minutes. Every timeframe is built from the same 5m candles, so one data request per run is enough.
TIMEFRAMES = {"15m": 15, "5m": 5, "1H": 60, "4H": 240, "1D": 1440}
HTF_FOR = {"5m": "15m"}          # rulebook 3.4: 5m setups need a 15m break first
# Dec 17 (trader's 4H / daily Dec 2 bullish OB): on 4H and daily a newer OB with a later BOS takes over (rule 3.13), and
# replaces one that took over when its move goes past it (rule 3.1). On 15m / 5m these cost money in replays: off there.
HTF_SETTINGS = {"4H": dict(ob_shadow_take=3, took_beyond=1), "1D": dict(ob_shadow_take=3, took_beyond=1)}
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


OANDA_API = "https://api-fxpractice.oanda.com/v3/instruments/XAU_USD/candles"


def source():
    """Where the candles come from: OANDA (the same prices as the TradingView chart) when OANDA_TOKEN is set."""
    return "oanda" if os.environ.get("OANDA_TOKEN") else "twelvedata"


def fetch_oanda(start, interval="5min", step_ms=300000):
    """XAU/USD candles from OANDA (free practice account API token). OANDA_PRICE: B (bid, like TradingView's
    OANDA chart), M (mid) or A (ask)."""
    gran = {"5min": "M5", "1h": "H1"}[interval]
    px = os.environ.get("OANDA_PRICE", "B").upper()
    key = {"B": "bid", "M": "mid", "A": "ask"}[px]
    now_ms = datetime.now(timezone.utc).timestamp() * 1000
    out, frm = [], int(start.timestamp())
    for _ in range(6):   # 5,000 candles a request
        q = urllib.parse.urlencode({"granularity": gran, "price": px, "from": frm, "count": 5000})
        js = http_json(f"{OANDA_API}?{q}", headers={"Authorization": "Bearer " + os.environ["OANDA_TOKEN"],
                                                     "Accept-Datetime-Format": "UNIX",
                                                     "User-Agent": "precision-room-bot"})
        cs = js.get("candles") or []
        for v in cs:
            t = int(float(v["time"]) * 1000)
            if v.get("complete") and t + step_ms <= now_ms and market_open(t) and (not out or t > out[-1].t):
                b = v[key]
                out.append(Candle(t, float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"])))
        if len(cs) < 5000:
            break
        frm = int(float(cs[-1]["time"])) + 1
    return out


def fetch_5m(start, interval="5min", step_ms=300000):
    """XAU/USD candles: OANDA when OANDA_TOKEN is set, else Twelve Data."""
    if source() == "oanda":
        try:
            return fetch_oanda(start, interval, step_ms)
        except Exception as e:   # never go silent: fall back to Twelve Data for this run
            print("OANDA failed, using Twelve Data this run:", type(e).__name__, str(e)[:200])
            os.environ.pop("OANDA_TOKEN", None)
    return fetch_twelve(start, interval, step_ms)


def fetch_twelve(start, interval="5min", step_ms=300000):
    """XAU/USD candles from Twelve Data (free plan: 800 requests a day; 5min uses 1 per run, 1h about 6 a day)."""
    q = urllib.parse.urlencode({"symbol": "XAU/USD", "interval": interval, "outputsize": 5000, "timezone": "UTC",
                                "order": "ASC", "start_date": start.strftime("%Y-%m-%d %H:%M:%S"),
                                "apikey": os.environ["TWELVEDATA_KEY"]})
    js = http_json(f"{API}?{q}")
    if js.get("status") != "ok":
        raise SystemExit("Twelve Data error: " + str(js.get("message", js)))
    now_ms = datetime.now(timezone.utc).timestamp() * 1000
    out = []
    for v in js["values"]:
        t = int(datetime.strptime(v["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp() * 1000)
        if t + step_ms <= now_ms and market_open(t):   # closed candles only, no weekend filler candles
            out.append(Candle(t, float(v["open"]), float(v["high"]), float(v["low"]), float(v["close"])))
    return out


NY = None
try:
    from zoneinfo import ZoneInfo
    NY = ZoneInfo("America/New_York")
except Exception:
    pass


def market_open(t):
    """Gold trades from Sunday 17:00 to Friday 17:00 New York. The data feed also publishes flat candles over the
    weekend; they are not real trading and they change the structure (they made a false 4H DB / DF in Dec 2026)."""
    dt = datetime.fromtimestamp(t / 1000, timezone.utc)
    ny = dt.astimezone(NY) if NY else dt - timedelta(hours=5)
    wd, h = ny.weekday(), ny.hour
    # Dec 17: also the week's first trading hour (Sunday 18:00-19:00 New York): the feed starts it at Friday's price and
    # draws the gap to the real open as trading (Nov 23: a false low 3,521.75, ~37 below OANDA's 3,558.63).
    # 12 weeks: +99R / +67R -> +99R / +65R. (The daily break 17:00-18:00 is kept: dropping it cost -12R / -9R.)
    return not (wd == 5 or (wd == 4 and h >= 17) or (wd == 6 and h < 19))


def aggregate_4h(c1, hours=4):
    """4H candles from 1H ones, aligned like OANDA on TradingView: the day starts 17:00 New York,
    so 4H candles open at 22, 02, 06 ... UTC in winter (21, 01, 05 ... in US summer). Only finished candles."""
    ms, out, cur = hours * 3600000, [], None
    for k in c1:
        dt = datetime.fromtimestamp(k.t / 1000, timezone.utc)
        off = int(dt.astimezone(NY).utcoffset().total_seconds() // 3600) if NY else -5
        anchor = ((17 - off) % 24) * 3600000
        start = k.t - ((k.t - anchor) % ms)
        if cur is None or cur.t != start:
            if cur is not None:
                out.append(cur)
            cur = Candle(start, k.o, k.h, k.l, k.c)
        else:
            cur.h, cur.l, cur.c = max(cur.h, k.h), min(cur.l, k.l), k.c
    if cur is not None and c1 and c1[-1].t + 3600000 >= cur.t + ms:
        out.append(cur)
    return out


def candles_1d(state):
    """Daily candles from the same cached 1H history as 4H (the day starts 17:00 New York, like OANDA on TradingView)."""
    candles_4h(state)
    return aggregate_4h([Candle(*x) for x in state.get("c1h") or [] if market_open(x[0])], 24)


def candles_4h(state):
    """4H history from 1H candles, fetched only when a new 4H candle has closed (about 6 requests a day), cached."""
    now = int(time.time() * 1000)
    cache = state.get("c1h") or []
    if state.get("c1h_src", "twelvedata") != source():
        cache = []   # the feed changed: the 4H history must come from the same prices
    c4 = aggregate_4h([Candle(*x) for x in cache if market_open(x[0])])
    # refetch when nothing is cached, or a 4H candle has closed since the last cached one (+1 min for the data)
    if not c4 or now >= c4[-1].t + 2 * 4 * 3600000 + 60000:
        c1 = fetch_5m(week_start(26), "1h", 3600000)
        state["c1h"] = [[k.t, k.o, k.h, k.l, k.c] for k in c1]
        state["c1h_src"] = source()
        c4 = aggregate_4h(c1)
    return c4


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
            cur.ht = cur.lt = k.t
            cur.hf = k.c < k.o   # rule 3.14b: high made before low (both in one 5m candle: a down candle)
        else:
            if k.h > cur.h:
                cur.ht = k.t
            if k.l < cur.l:
                cur.lt = k.t
            cur.h, cur.l, cur.c = max(cur.h, k.h), min(cur.l, k.l), k.c
            cur.hf = cur.ht < cur.lt if cur.ht != cur.lt else (k.c < k.o if cur.ht == k.t else cur.hf)
    if cur is not None and c5 and c5[-1].t + 300000 >= cur.t + ms:
        out.append(cur)   # the last one only if its final 5m candle has closed
    return out


def fmt(p):
    return f"{p:,.2f}"


def hhmm(ms):
    return datetime.fromtimestamp(ms / 1000, IST).strftime("%H:%M")


TF_ORDER = ("1D", "4H", "1H", "15m", "5m")


# ───────────── Why a setup is valid, in the rulebook's words ─────────────
def why_lines(tf, kind, d, counter, w):
    w = w or {}
    up = d == 1
    side = "buy" if up else "sell"
    out = []
    if counter and w.get("ct_x") is not None:
        out.append(f"✓ Counter-trade {side.upper()} confirmed: a body closed {'above' if up else 'below'} X {fmt(w['ct_x'])} (rule 8), so a counter {side} is allowed (1:2)")
    else:
        out.append(f"✓ {tf} structure is {'bullish' if up else 'bearish'}: trading with the trend (1:3)")
    if kind == "order block" and "zone_hi" in w:
        out.append(f"✓ OB candle {hhmm(w['ob_t'])}: took the previous candle's {'low' if up else 'high'} and did not close beyond it; "
                   f"the next body closed {'above' if up else 'below'} it → OB {fmt(w['zone_lo'])}–{fmt(w['zone_hi'])}")
        out.append(f"✓ BOS: impulse, correction, then a body close {'above' if up else 'below'} {fmt(w['bos'])}")
        out.append(f"✓ IDM taken: price traded {'below' if up else 'above'} {fmt(w['idm'])}, the correction {'low' if up else 'high'} that made the BOS")
        if w.get("idm_inside"):
            out.append("• The IDM is inside the OB, so the entry moves to the IDM (better price)")
    elif kind == "order flow" and "b" in w:
        out.append(f"✓ Order flow: {'low' if up else 'high'} A {fmt(w['a'])} made {'high' if up else 'low'} B {fmt(w['b'])}; "
                   f"pullback to C {fmt(w['c'])} held {'above' if up else 'below'} A; then a body closed {'above' if up else 'below'} B")
    if w.get("ctx"):
        out.append(f"• {w['ctx']}" if isinstance(w["ctx"], str) else "✓ No unbroken opposite zone in the way (rule 8.5)")
    if tf in HTF_FOR:
        if w.get("htfOk", True):
            out.append(f"✓ {HTF_FOR[tf]} broke in the same direction")
        else:
            out.append(f"✗ {HTF_FOR[tf]} has not broken yet: early / aggressive only")
    return out


def plan_line(d, entry, sl, tp, counter, kind):
    where = "at B, the retest" if kind == "order flow" else "OB mitigation"
    return (f"Entry {fmt(entry)} ({where}) · SL {fmt(sl)} ({'below' if d == 1 else 'above'} "
            f"{'C' if kind == 'order flow' else 'the OB'}) · TP {fmt(tp)} (1:{2 if counter else 3})")


# ───────────── Alerts ─────────────
def ct_hold(ctx, tf, d, t, price):
    """Dec 17 (trader): a confirmed counter-trade still waits while an opposite zone stands in the way: the 8.5 zone
    (unbroken until a body closes past its stop) and / or the 9.7 OB (a 15m OB inside a 1H OB, until price trades past
    it). Returns (lines, level to wait for) or None."""
    if ctx is None:
        return None
    up, lines, lvl = d == 1, [], None
    if ctx.counter_block(tf, d, t, price):
        w = ctx.wall(tf, d, t, price)
        if w:
            zn = f"{w['tf']} {'sell' if w['d'] == -1 else 'buy'} {'OB' if w['kind'] == 'order block' else 'order flow'}"
            lines.append(f"• the {zn} {fmt(w['entry'])}–{fmt(w['sl'])} is still unbroken {'above' if up else 'below'} "
                         f"(rule 8.5): wait for a body close {'above' if up else 'below'} {fmt(w['sl'])}")
            lvl = w["sl"]
    ob = ctx.ob_wall(tf, d, t)
    if ob:
        edge = ob["hi"] if up else ob["lo"]
        inside = f", inside the 1H {'sell' if up else 'buy'} OB {fmt(ob['h1']['lo'])}–{fmt(ob['h1']['hi'])}" if "h1" in ob else ""
        lines.append(f"• the {ob['tf']} {'sell' if up else 'buy'} OB {fmt(ob['lo'])}–{fmt(ob['hi'])}{inside} is not broken "
                     f"(rule 9.7): wait for price to trade {'above' if up else 'below'} {fmt(edge)} (wick or body)")
        lvl = edge if lvl is None else (max(lvl, edge) if up else min(lvl, edge))
    return (lines, lvl) if lines else None


GAPS = []   # this run's FVGs (fvg.py), set in main


def _fvg_line(t, price):
    try:
        s = fvg.sides(GAPS, t, price, fmt, hhmm)
        return "\n" + s if s else ""
    except Exception:
        return ""


def counter_wait(tf, ev, why):
    """Dec 20 (trader): a counter OB / order flow under a zone that still stands (8.5 / 9.7) is shown, not dropped:
    not a trade yet, and why."""
    side, up = ("BUY" if ev.d == 1 else "SELL"), ev.d == 1
    w = ev.why or {}
    kind = "OB" if ev.kind == "order block" else "order flow"
    if ev.kind == "order block":
        lvl = f"OB {fmt(w.get('zone_lo', ev.entry))}–{fmt(w.get('zone_hi', ev.sl))}"
    else:
        lvl = f"B {fmt(w.get('b', ev.entry))} · C {fmt(w.get('c', ev.sl))}"
    return (f"⏳ {tf} counter {side} {kind} · {hhmm(ev.close_t)} (waiting)\n{lvl}\n"
            f"Not a trade yet: {why}\n"
            f"Respect the trend: don't take it until that zone breaks.")


def message(tf, ev, hold=None):
    side = "BUY" if ev.d == 1 else "SELL"
    up = ev.d == 1
    if ev.what == "confirmed":
        return (f"🔄 {tf} counter-trade {side} confirmed · {hhmm(ev.close_t)}\n"
                f"After the IDM, price corrected and a body closed {'above' if up else 'below'} X {fmt(ev.entry)}: "
                f"price is reluctant to go {'down' if up else 'up'}.\n"
                + (f"Counter {side.lower()}s (1:2) are allowed until the next DB / DF. I'll send the setups." if not hold else
                   f"⚠️ But respect the trend: {side.lower()}ing straight from an order flow / OB is risky while\n"
                   + "\n".join(hold[0]) + "\n"
                   f"{side.capitalize()}s only once price is {'above' if up else 'below'} {fmt(hold[1])}: wait for that break.")
                + _fvg_line(ev.close_t, ev.entry))
    if ev.what == "watch":
        w = ev.why or {}
        lines = [f"👀 {side} · {tf} OB forming · {hhmm(ev.close_t)}" + (" (counter-trend)" if ev.counter else ""),
                 f"OB {fmt(w['zone_lo'])}–{fmt(w['zone_hi'])} · BOS {'above' if up else 'below'} {fmt(w['bos'])} · IDM {fmt(w['idm'])}",
                 f"Not a trade yet. If price takes the IDM ({'below' if up else 'above'} {fmt(w['idm'])}) and comes back into the OB:",
                 plan_line(ev.d, ev.entry, ev.sl, ev.tp, ev.counter, ev.kind),
                 "I'll message again when the IDM is taken."]
        if w.get("ctx"):
            lines.append(f"• {w['ctx']}")
        return "\n".join(lines)
    dot = "🟢" if up else "🔴"
    kind = "OB" if ev.kind == "order block" else "order flow"
    head = {"entry": f"{dot} {side} · {tf} {kind} · ENTRY NOW",
            "ready": f"{dot} {side} · {tf} {kind} · ready, wait for price",
            "early entry": f"⚡ EARLY {side} · {tf} {kind} · price at entry",
            "early ready": f"⚡ EARLY {side} · {tf} {kind} · valid"}[ev.what]
    if ev.counter:
        head += " (counter-trend)"
    lines = [f"{head} · {hhmm(ev.close_t)}", plan_line(ev.d, ev.entry, ev.sl, ev.tp, ev.counter, ev.kind), "", "Why:"]
    lines += why_lines(tf, ev.kind, ev.d, ev.counter, ev.why)
    return "\n".join(lines)


# ───────────── Chat: understand the question, answer from the latest reading ─────────────
def build_view(engines, price, close_t, ctx=None):
    tfs = {tf: engines[tf].status() for tf in TF_ORDER if tf in engines}
    for tf, st in tfs.items():
        if ctx and st["ctPhase"] == 3 and st["ctDir"]:
            cb = ctx.counter_block(tf, st["ctDir"], close_t, price)
            st["ctBlock"] = cb[1] if cb else None
            h = ct_hold(ctx, tf, st["ctDir"], close_t, price)
            st["ctWait"] = (f"{'buys' if st['ctDir'] == 1 else 'sells'} wait until price is "
                            f"{'above' if st['ctDir'] == 1 else 'below'} {fmt(h[1])}: " + "; ".join(x[2:] for x in h[0])) if h else None
        for z in st["setups"]:
            if z["stage"] == "valid" and ctx:
                blk = ctx.block(tf, z["d"], close_t, z.get("counter"), price)
                z["blocked"] = blk[1] if blk else None
    try:
        td = topdown(ctx, close_t, price)["lines"] if ctx else None
    except Exception:
        td = None
    return {"price": price, "t": close_t, "tfs": tfs, "bias": ctx.bias(close_t, price) if ctx else None, "td": td}


def parse(text):
    t = text.lower().strip()
    pats = (("1D", r"\bdaily|\b1\s?d\b|\bd1\b|\bday\b"), ("4H", r"\b4\s?h|four hour|\b240\b"), ("1H", r"\b1\s?h|(?<!4 )(?<!four )\bhour|\b60\b"), ("15m", r"\b15"), ("5m", r"(?<!1)\b5\s?m|(?<!\d)5\s?min|five"))
    tfs = [tf for tf, p in pats if re.search(p, t)]
    side = "buy" if re.search(r"\b(buy|long|bull)", t) else "sell" if re.search(r"\b(sell|short|bear)", t) else "any"
    if re.fullmatch(r"\W*(thanks?( you)?|thx|ok(ay)?|great|nice|cool|got it)\W*", t):
        intent = "thanks"
    elif t in ("/help", "help", "?") or "what can you" in t:
        intent = "help"
    elif re.search(r"without (me )?asking|by (your|it)self|automatic|notif|will you (message|alert|send|tell)|do you (message|alert|send)|send me (an )?alert|alert me|are you (working|running|alive|there|on)|you there|how do you work|who are you|what do you do", t):
        intent = "about"
    elif re.search(r"top.?down|\bhtf\b|higher time|big picture|\boverall\b", t):
        intent = "topdown"
    elif re.search(r"\b(why|explain|reason|valid\?)", t):
        intent = "why"
    elif re.search(r"full|status|everything|overview|all tf", t):
        intent = "full"
    elif re.search(r"setup|trade|entry|enter|opportunit|signal|zone|\bob\b|order ?block|order ?flow", t) or side != "any":
        intent = "setups"
    elif "counter" in t:
        intent = "counter"
    elif re.search(r"\bidm\b|\bdf\b|\bdb\b|level|liquidity", t):
        intent = "levels"
    elif re.search(r"price|where is", t):
        intent = "price"
    elif tfs or re.search(r"trend|bias|structure|direction|scenario|market|doing|going|view|plan", t):
        intent = "structure"
    else:
        intent = "summary"
    return intent, tfs, side


def _structure_text(tf, st):
    bull = st["trend"] == "bullish"
    hl, lh = ("high", "low") if bull else ("low", "high")
    below, above = ("below", "above") if bull else ("above", "below")
    out = [f"{tf} is {'BULLISH' if bull else 'BEARISH'}."]
    if st["ext"] is not None:
        if st["confirmed"] and st.get("swIdm") is not None:
            out.append(f"New {hl} {fmt(st['ext'])}: a wick went past the confirmed {hl}. It is confirmed when price trades "
                       f"{below} its IDM {fmt(st['swIdm'])}. A body close {above} {fmt(st['ext'])} is the next DB.")
        elif st["confirmed"]:
            out.append(f"The {hl} {fmt(st['ext'])} is confirmed (IDM taken). A body close {above} it is the next DB.")
        else:
            idm = f" It is confirmed when price trades {below} the IDM {fmt(st['rec'])}." if st["rec"] is not None else ""
            out.append(f"Candidate {hl} {fmt(st['ext'])}.{idm}")
    if st["prot"] is not None:
        out.append(f"DF (flip to {'bearish' if bull else 'bullish'}) if a candle closes {below} {fmt(st['prot'])}.")
    c = _counter_text(tf, st)
    if c:
        out.append(c.split(": ", 1)[1][0].upper() + c.split(": ", 1)[1][1:])
    return " ".join(out)


def _counter_text(tf, st):
    bull = st["trend"] == "bullish"
    if st["ctPhase"] == 3 and st["ctDir"]:
        s = "BUY" if st["ctDir"] == 1 else "SELL"
        if st.get("ctWait"):
            return f"{tf}: counter-trade {s} is confirmed, but respect the trend: {st['ctWait']}."
        return f"{tf}: counter-trade {s} is confirmed, so counter {s.lower()}s are allowed (1:2) until the next DB / DF."
    if st["ctPhase"] in (1, 2) and st["ctX"] is not None:
        return (f"{tf}: IDM taken. If a candle body closes {'below' if bull else 'above'} X {fmt(st['ctX'])}, "
                f"a counter-trade {'SELL' if bull else 'BUY'} is confirmed.")
    return ""


def _setups(tf, st, side, with_why):
    """Valid setups (every rule met), plus near-complete ones in an allowed direction.
    Bare OB candidates without a BOS are not shown: by the rulebook they are not OBs yet."""
    out = []
    for z in st["setups"]:
        if side != "any" and z["d"] != (1 if side == "buy" else -1):
            continue
        s = "BUY" if z["d"] == 1 else "SELL"
        k = "OB" if z["kind"] == "order block" else "order flow"
        up = z["d"] == 1
        if z["stage"] == "valid":
            ct = " (counter-trend)" if z["counter"] else ""
            early = "" if z["htfOk"] else " · early, 15m not broken"
            block = [f"{'🟢' if up else '🔴'} {tf} {s} {k}{ct}{early}",
                     plan_line(z["d"], z["entry"], z["sl"], z["tp"], z["counter"], z["kind"])]
            if z.get("blocked"):
                block.append(f"⛔ Filtered, no alert: {z['blocked']}")
            if with_why:
                block += why_lines(tf, z["kind"], z["d"], z["counter"], dict(z.get("why") or {}, htfOk=z["htfOk"]))
            out.append("\n".join(block))
        elif z.get("allowed") and z["kind"] == "order block" and z.get("state") == 3:
            out.append(f"⏳ {tf} {s} OB {fmt(z['bot'])}–{fmt(z['top'])}: BOS done ({'above' if up else 'below'} {fmt(z['bos'])}), "
                       f"waiting for the IDM: price must trade {'below' if up else 'above'} {fmt(z['idm'])}. Not valid yet.")
        elif z.get("allowed") and z["kind"] == "order flow" and z.get("pullOk"):
            swept = z.get("brk") is not None and abs(z["brk"] - z["b"]) > 1e-9
            lvl = (f"the wick {fmt(z['brk'])} (a wick already went {'above' if up else 'below'} B {fmt(z['b'])} without a body close)"
                   if swept else f"B {fmt(z['b'])}")
            out.append(f"⏳ {tf} possible {s} order flow: needs a body close {'above' if up else 'below'} {lvl}. Not valid yet.")
    return out


def _none_text(tf, st, side):
    """Why there is no setup on this timeframe, in rulebook terms."""
    bull = st["trend"] == "bullish"
    want = side if side != "any" else None
    if want and (want == "buy") != bull and not (st["ctPhase"] == 3 and st["ctDir"] == (1 if want == "buy" else -1)):
        x = f" (a body close {'above' if want == 'buy' else 'below'} X {fmt(st['ctX'])})" if st["ctPhase"] in (1, 2) and st["ctX"] is not None else ""
        return (f"No valid {want} OB / order flow on {tf}. {tf} is {st['trend']}, so {want}s need a counter-trade "
                f"{want.upper()} confirmation first{x}.")
    return f"No valid {want + ' ' if want else ''}OB / order flow on {tf} right now."


def answer(intent, tf, side, view):
    """tf: one timeframe or 'all'."""
    V = view["tfs"]
    tfs = list(V) if tf == "all" else [tf]
    price = f"Gold {fmt(view['price'])} · last close {hhmm(view['t'])}"
    head = f"🧭 {view['bias']}\n\n" if view.get("bias") else ""
    if intent == "thanks":
        return "👍"
    if intent == "help":
        return ("Ask me anything about the chart, for example:\n• what's the scenario on 15m?\n• any buy setup?\n"
                "• why is this setup valid?\n• top-down?\n• IDM / DF levels?\n• counter-trade?\n• price?\n"
                "I also alert you by myself when a setup is ready or price reaches the entry.")
    if intent == "price":
        return price
    if intent == "topdown":
        return f"🧭 Top-down · {price}\n" + "\n".join(view.get("td") or ["Not ready yet: ask again after the next 5m close."])
    if intent == "about":
        return ("Yes. I stay quiet and only message you when there's a trade setup. I check Daily, 4H, 1H, 15m and 5m silently at every 5m close, and I message only for:\n"
                "• 🟢/🔴 a setup that is ready (every rule met) and when price reaches its entry\n"
                "• 🔄 a counter-trade confirmation\n"
                "• ⚡ early counter-trend setups (before the 15m break)\n"
                "• 🧭 a top-down note when the daily / 4H picture or the level to wait for changes\n"
                f"Each alert says why, rule by rule. Last check: {hhmm(view['t'])}, gold {fmt(view['price'])}. "
                "No setup, no message. Ask me anytime and I'll reply.")
    if intent in ("structure", "levels"):
        return "\n\n".join(_structure_text(x, V[x]) for x in tfs)
    if intent == "counter":
        return "\n".join(_counter_text(x, V[x]) or f"{x}: no counter-trade in play." for x in tfs)
    if intent in ("setups", "why"):
        blocks = [b for x in tfs for b in _setups(x, V[x], side, True)]
        if intent == "why":
            blocks = [b for b in blocks if not b.startswith("⏳")]
        if not blocks:
            return head + "\n".join(_none_text(x, V[x], side) for x in tfs) + "\nI'll message you the moment one is valid."
        return head + "\n\n".join(blocks)
    if intent == "full":
        parts = [price] + ([head.strip()] if head else []) + [_structure_text(x, V[x]) for x in tfs]
        parts += [b for x in tfs for b in _setups(x, V[x], "any", False)]
        return "\n\n".join(parts)
    # summary / greeting
    bias = " · ".join(f"{x} {'↑' if V[x]['trend'] == 'bullish' else '↓'}" for x in V)
    valid = [b for x in V for b in _setups(x, V[x], "any", False) if not b.startswith("⏳") and "⛔" not in b]
    tail = (f"{len(valid)} valid setup{'s' if len(valid) != 1 else ''} — ask \"any setup?\"" if valid
            else "No valid setup right now. Ask \"15m?\" or \"levels?\" for details.")
    return f"{price}\n{bias}\n{head.strip()}\n{tail}" if head else f"{price}\n{bias}\n{tail}"


def reply(text, view):
    intent, tfs, side = parse(text)
    if len(tfs) > 1:
        return "\n\n".join(answer(intent, x, side, view) for x in tfs)
    out = answer(intent, tfs[0] if tfs else "all", side, view)
    if intent == "summary" and re.match(r"\W*(hi|hey|hello|yo|gm|good (morning|afternoon|evening))\b", text.lower()):
        out = "Hey 👋 " + out
    return out


def build_answers(view):
    """Every answer the instant-reply helper may need, keyed intent|tf|side."""
    out = {}
    for intent in ("summary", "help", "about", "price", "topdown", "structure", "levels", "counter", "setups", "why", "full", "thanks"):
        for tf in ("all",) + tuple(view["tfs"]):
            for side in (("any", "buy", "sell") if intent in ("setups", "why") else ("any",)):
                out[f"{intent}|{tf}|{side}"] = answer(intent, tf, side, view)
    return out


def answer_messages(state, view):
    """Fallback (no instant helper): reply to messages sent since the last check (only your own chat)."""
    if os.environ.get("DRY_RUN") or not view or os.environ.get("WORKER_URL"):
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


def helper(path, payload=None):
    """Talk to the reply helper (Cloudflare Worker). Returns its JSON answer, or None."""
    url, key = os.environ.get("WORKER_URL"), os.environ.get("WORKER_KEY")
    if not url or not key:
        return None
    body = json.dumps(payload or {}).encode()
    try:
        return http_json(url.rstrip("/") + path, headers={"Content-Type": "application/json", "X-Key": key,
                                                         "User-Agent": "precision-room-bot"}, data=body)
    except Exception as e:   # never let the reply helper stop the alerts
        print(f"reply helper {path} failed:", e)
        return None


def push_answers(view, cards=None, keep=None):
    """Send the latest answers (and the setup cards) to the instant-reply helper, if one is set up."""
    url, key = os.environ.get("WORKER_URL"), os.environ.get("WORKER_KEY")
    if not url or not key or os.environ.get("DRY_RUN"):
        return
    body = json.dumps({"t": view["t"], "price": view["price"], "answers": build_answers(view),
                       "cards": cards.for_helper() if cards else {}, "keep": keep or {}}).encode()
    try:
        http_json(url.rstrip("/") + "/update", headers={"Content-Type": "application/json", "X-Key": key,
                                                      "User-Agent": "precision-room-bot"}, data=body)
    except Exception as e:   # never let the reply helper stop the alerts
        print("reply helper update failed:", e)


def send(text, html=False):
    if html:
        tg("sendMessage", text=text, parse_mode="HTML", disable_web_page_preview=True)
    else:
        tg("sendMessage", text=text)


BRIEF_AT = (12, 0)   # IST: the daily brief goes out at the first run after this time, once a trading day
TD_GAP = 30 * 60000   # at most one top-down update per 30 minutes


def send_photo(png, caption, chat_id=None):
    """A picture with an HTML caption (multipart upload)."""
    if os.environ.get("DRY_RUN"):
        print(f"--- sendPhoto ({len(png)} bytes) {caption[:300]}")
        return True
    import uuid
    bnd = uuid.uuid4().hex
    parts = []
    for k, v in (("chat_id", str(chat_id or os.environ["TELEGRAM_CHAT_ID"])), ("caption", caption), ("parse_mode", "HTML")):
        parts.append(f"--{bnd}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
    parts.append(f"--{bnd}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"brief.png\"\r\n"
                 f"Content-Type: image/png\r\n\r\n".encode() + png + b"\r\n")
    parts.append(f"--{bnd}--\r\n".encode())
    req = urllib.request.Request(f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/sendPhoto", data=b"".join(parts),
                                 headers={"Content-Type": f"multipart/form-data; boundary={bnd}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r).get("ok")


MEMBERS = []   # approved members (chat ids), read from the reply helper each run


def brief_chats():
    """Who gets the brief: you, the members you approved in Telegram, plus BRIEF_CHATS (comma-separated chat ids)."""
    ids = [os.environ.get("TELEGRAM_CHAT_ID")] + [str(x) for x in MEMBERS] + [x.strip() for x in os.environ.get("BRIEF_CHATS", "").split(",")]
    return [x for i, x in enumerate(ids) if x and x not in ids[:i]]


def send_all(text):
    """A market read for you and every approved member (like the brief)."""
    for chat in brief_chats():
        try:   # a member who blocked the bot must never stop the others
            tg("sendMessage", text=text, **({"chat_id": chat} if chat else {}))
        except Exception as e:
            print("read not delivered to one chat:", type(e).__name__)


def send_card(ctx, c5, days, title, caption, fallback, chats=None):
    """The image card (cardimg.py) with a caption; the text card if drawing fails."""
    t, p = c5[-1].t + 300000, c5[-1].c
    try:
        import cardimg
        png = cardimg.render(brief(ctx, t, p, days), topdown(ctx, t, p), aggregate(c5, 60), p, t, title)
    except Exception as e:
        print("image card skipped:", e)
        png = None
    n = 0
    for chat in chats or [None]:
        try:
            if png and send_photo(png, caption, chat):
                n += 1
                continue
        except Exception as e:
            print("photo failed:", type(e).__name__)
        try:   # a member who blocked the bot must never stop the others
            tg("sendMessage", text=fallback, parse_mode="HTML", disable_web_page_preview=True, **({"chat_id": chat} if chat else {}))
            n += 1
        except Exception as e:
            print("brief not delivered to one chat:", type(e).__name__)
    return n


def brief_caption(b):
    return (f"📊 <b>Daily brief · XAUUSD</b>\n\n" + "\n".join(f"<b>{tf}:</b> {s}" for tf, s in b["tfs"])
            + f"\n\n{'🟢' if b['favour'] == 1 else '🔴' if b['favour'] == -1 else '⚪'} <b>Plan:</b> {b['plan']}")[:1020]


def brief_card(b, price, t):
    """The daily brief as a Telegram card (HTML)."""
    icon = {"Daily": "📅", "4H": "🕓", "1H": "🕐", "15m": "⏱"}
    day = datetime.fromtimestamp(t / 1000, IST).strftime("%a %d %b")
    out = [f"📊 <b>DAILY BRIEF · XAUUSD</b>", f"{day}  ·  <code>{fmt(price)}</code>", ""]
    for tf, s in b["tfs"]:
        out += [f"{icon.get(tf, '•')} <b>{tf}</b>", s, ""]
    out.append(f"{'🟢' if b['favour'] == 1 else '🔴' if b['favour'] == -1 else '⚪'} <b>Plan:</b> {b['plan']}")
    out.append("<i>Not financial advice. Wait for the setup alerts.</i>")
    return "\n".join(out)


def td_card(td, price, t):
    """The top-down note as a Telegram card (HTML)."""
    r0 = lambda p: f"{p:,.0f}"
    trend = lambda d: "🟢 Bullish" if d == 1 else "🔴 Bearish"
    side = lambda d: "buy" if d == 1 else "sell"
    out = [f"🧭 <b>TOP-DOWN · XAUUSD</b>", f"<code>{fmt(price)}</code>  ·  {hhmm(t)} IST", ""]
    if td.get("story"):   # Dec 19 (trader): the chain in plain words first
        out += ["<blockquote>📖 " + html.escape(" ".join(td["story"])) + "</blockquote>", ""]
    for r in td["rows"]:
        name = {"1D": "DAILY", "15m": "15M"}.get(r["tf"], r["tf"])
        if "zone" not in r:
            ct = f"  ·  🔄 counter-{side(r['ct'])} ✓" if r.get("ct") else ""
            out.append(f"<b>{name}</b>  {trend(r['trend'])}{ct}")
            continue
        out.append(f"<b>{name}</b>  {trend(r['trend'])}")
        sub = []
        if r["idm"] is not None:
            sub.append(f"{'✅' if r['idm_taken'] else '⏳'} IDM {r0(r['idm'])} {'taken' if r['idm_taken'] else 'not taken'}")
        z = r["zone"]
        if z:
            inside = z["lo"] <= price <= z["hi"]
            sub.append(f"📦 {'In' if inside else 'From'} {side(z['d'])} {'OB' if 'OB' in z['name'] else 'order flow'} "
                       f"<b>{r0(z['lo'])} – {r0(z['hi'])}</b>")
            if z["tg"] is not None:
                sub.append(f"🎯 Target {r0(z['tg'])}{'  ✓ hit' if z['tg_hit'] else ''}")
        for i, x in enumerate(sub):
            out.append(f"   {'└' if i == len(sub) - 1 else '├'} {x}")
        out.append("")
    if out[-1] != "":
        out.append("")
    for w in td["walls"]:
        h1 = f"\ninside 1H OB {r0(w['h1'][0])} – {r0(w['h1'][1])}" if w["h1"] else ""
        out.append(f"<blockquote>🚧 <b>In the way of {side(w['d'])}s</b>\n"
                   f"15m {side(-w['d'])} OB {r0(w['lo'])} – {r0(w['hi'])}{h1}</blockquote>")
    f = td["favour"]
    if f:
        out.append(f"{'🟢' if f == 1 else '🔴'} <b>BIAS · {side(f).upper()}</b>" + ("  <i>(daily and 4H split)</i>" if td["split"] else ""))
        src = " + ".join({"1D": "daily"}.get(x, x) for x in td["from"])
        out.append(f"<i>coming from the {src} {side(f)} OB{'s' if len(td['from']) > 1 else ''}</i>")
        if td["wait"] and td["wait"][0] == f:
            out.append(f"⏳ Wait for a trade {'above' if f == 1 else 'below'} <b>{fmt(td['wait'][1])}</b>")
            out.append(f"👉 Then look for 15m / 5m {side(f)}s")
        else:
            out.append(f"👉 Look for 15m / 5m {side(f)} setups")
    else:
        out.append("⚪ <b>NO HTF BIAS</b>\n👉 Follow the 15m structure")
    return "\n".join(out)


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
    # Dec 20: market closed (weekend): no candle can come, so don't spend the feed's daily requests waiting for one
    closed = not market_open(latest_close - 300000) and not os.environ.get("FORCE_RUN")
    if state.get("5m", 0) >= latest_close or closed:
        answer_messages(state, state.get("view"))
        with open(state_file, "w") as f:
            json.dump(state, f)
        print("market closed; messages answered" if closed else "no new candle; messages answered")
        return
    # what was already sent lives with the reply helper too, so a repeated or overlapping run never sends twice
    remote = helper("/state") if not os.environ.get("DRY_RUN") else None
    keep = (remote or {}).get("keep") or {}
    MEMBERS[:] = (remote or {}).get("subs") or []
    if keep.get("rev", -1) >= state.get("rev", -1):
        state["cards"] = keep.get("cards", state.get("cards", {}))
        state["ct_sent"] = keep.get("ct_sent", state.get("ct_sent", []))
    for tf, v in (keep.get("seen") or {}).items():
        state[tf] = max(state.get(tf, 0), v)
    cards = Cards(state.get("cards", {}), why_lines, plan_line)
    cards.apply_user((remote or {}).get("user"))
    ct_sent = state.get("ct_sent", [])
    print("price feed:", source())
    try:
        c5 = fetch_5m(week_start(2))
    except urllib.error.HTTPError as e:
        if e.code != 429:
            raise
        # the free plan's requests ran out: answer messages from the last picture and try again next run
        print("price feed rate-limited (429); messages answered from the last picture")
        answer_messages(state, state.get("view"))
        with open(state_file, "w") as f:
            json.dump(state, f)
        return
    # the server wakes up just after each 5m candle closes; if the data source hasn't published it yet, wait a little
    expected = int(time.time() * 1000) // 300000 * 300000
    for _ in range(3):
        if c5 and c5[-1].t + 300000 >= expected:
            break
        time.sleep(15)
        c5 = fetch_5m(week_start(2))
    # higher timeframes first, so lower ones can read their breaks
    runs = []
    for tf in sorted(TIMEFRAMES, key=lambda x: -TIMEFRAMES[x]):
        minutes = TIMEFRAMES[tf]
        if tf in ("4H", "1D"):
            try:
                candles = candles_4h(state) if tf == "4H" else candles_1d(state)
            except Exception as e:   # the 4H / daily feed must never stop the other alerts
                print(tf, "skipped:", e)
                continue
        else:
            candles = aggregate(c5, minutes)
        if not candles:
            continue
        htf = HTF_FOR.get(tf)
        eng = Engine(minutes * 60000, Settings(**HTF_SETTINGS.get(tf, {})),
                     htf_ms=TIMEFRAMES[htf] * 60000 if htf else None,
                     htf_breaks=engines[htf].breaks if htf and htf in engines else None)
        events = eng.run(candles)
        engines[tf] = eng
        runs.append((tf, eng, events, candles[-1].t + minutes * 60000))
    # rulebook 9: the bias, read top-down from every timeframe, before any alert goes out
    ctx = Context(engines, c5) if c5 else None
    global GAPS
    try:
        GAPS = fvg.find(c5) if c5 else []
    except Exception as e:
        print("FVGs skipped:", e)
        GAPS = []
    px = {k.t + 300000: k.c for k in c5}   # 5m close at each close time: where price was when an event fired
    for tf, eng, events, last_close in runs:
        seen = state.get(tf)
        if seen is None:
            # first run: only what happened on the last closed candle
            seen = last_close - 1
        for ev in events:
            # early alerts (before the 15m break) only for counter-trend setups after a confirmed counter-trade
            if ev.what.startswith("early") and not ev.counter:
                continue
            if ev.what == "held":
                continue   # rule 3.16: under an order flow price has not come back to; that one is the trade
            if ev.close_t > seen:
                if ev.what == "watch":
                    # an OB with its BOS, announced before price mitigates it (trader, Dec 14)
                    k = f"w|{tf}|{ev.d}|{ev.entry:.2f}"
                    blk = ctx.block(tf, ev.d, ev.close_t, ev.counter, px.get(ev.close_t)) if ctx else None
                    cw = f"cw|{tf}|{ev.kind}|{ev.d}|{ev.entry:.2f}"   # one note per setup (watch or ready)
                    if blk and ev.counter and tf in ("15m", "1H") and blk[0] in ("8.5", "9.7") and cw not in ct_sent:
                        ct_sent.append(cw)
                        send(counter_wait(tf, ev, blk[1]))
                        sent += 1
                    if k not in ct_sent and not blk and (ev.why.get("htfOk", True) or ev.counter):
                        ct_sent.append(k)
                        if ctx and tf in ("5m", "15m", "1H"):
                            ev.why = dict(ev.why, ctx=ctx.bias(ev.close_t, px.get(ev.close_t)))
                        send(message(tf, ev))
                        sent += 1
                elif ev.kind == "counter-trade":
                    k = f"{tf}|{ev.d}|{ev.entry:.2f}"
                    # Dec 17 (trader): the counter is confirmed either way; a zone still in the way (8.5 / 9.7) only
                    # means its trades wait for the break, and the message says which level
                    if k not in ct_sent:
                        ct_sent.append(k)
                        send(message(tf, ev, ct_hold(ctx, tf, ev.d, ev.close_t, px.get(ev.close_t))))
                        sent += 1
                else:
                    blk = ctx.block(tf, ev.d, ev.close_t, ev.counter, px.get(ev.close_t)) if ctx else None   # rulebook 8.5 / 9
                    if blk:
                        cards.block(tf, ev, blk[1])
                        k = f"cw|{tf}|{ev.kind}|{ev.d}|{ev.entry:.2f}"
                        if (ev.counter and ev.what == "ready" and tf in ("15m", "1H") and blk[0] in ("8.5", "9.7")
                                and k not in ct_sent):
                            ct_sent.append(k)
                            send(counter_wait(tf, ev, blk[1]))
                            sent += 1
                    else:
                        if ctx and tf in ("5m", "15m", "1H"):
                            ev.why = dict(ev.why or {}, ctx=ctx.bias(ev.close_t, px.get(ev.close_t)))
                        cards.on_event(tf, ev)
        state[tf] = max(last_close, seen)
        print(f"{tf}: last closed {datetime.fromtimestamp(last_close/1000, IST):%d %b %H:%M IST}, "
              f"structure {eng.status()['trend']}, {len(events)} events in history")
    if c5 and ctx:
        # top-down (Dec 17, trader): a note whenever the higher-timeframe picture or the level to wait for changes
        try:
            td = topdown(ctx, c5[-1].t + 300000, c5[-1].c)
            # Dec 18: compare as saved (JSON turns tuples into lists): the raw signature never matched the saved one,
            # so a "Top-down changed" note went out every run
            td["sig"] = json.loads(json.dumps(td["sig"]))
            days = candles_1d(state)
            now_ist = datetime.fromtimestamp((c5[-1].t + 300000) / 1000, IST)
            today = now_ist.strftime("%Y-%m-%d")
            if (now_ist.hour, now_ist.minute) >= BRIEF_AT and state.get("brief_day") != today:
                b = brief(ctx, c5[-1].t + 300000, c5[-1].c, days)
                sent += send_card(ctx, c5, days, "DAILY BRIEF", brief_caption(b),
                                  brief_card(b, c5[-1].c, c5[-1].t + 300000), brief_chats())
                state["brief_day"] = today
                state["td_sig"] = td["sig"]   # the brief already shows the picture
            if td["sig"] != state.get("td_sig") and c5[-1].t + 300000 - state.get("td_at", 0) >= TD_GAP:
                f = td["favour"]
                cap = (f"🧭 <b>Top-down changed</b>\n{'🟢' if f == 1 else '🔴' if f == -1 else '⚪'} "
                       f"{brief(ctx, c5[-1].t + 300000, c5[-1].c, days)['plan']}")
                sent += send_card(ctx, c5, days, "TOP-DOWN UPDATE", cap, td_card(td, c5[-1].c, c5[-1].t + 300000))
                state["td_sig"] = td["sig"]
                state["td_at"] = c5[-1].t + 300000
            state["td"] = td["lines"]
        except Exception as e:   # the top-down note must never stop the alerts
            print("top-down skipped:", e)
        # a card still waiting for price is cancelled as soon as the bias turns against it (rulebook 9)
        now = c5[-1].t + 300000
        for c in list(cards.cards.values()):
            if c["stage"] == "ready":
                blk = ctx.block(c["tf"], c["d"], now, c.get("counter"), c5[-1].c)
                if blk:
                    cards.cancel(c, blk[1], now)
    if c5:
        cards.zones = ctx.zones if ctx else []   # trade management: the zones price reached (OB from an OB)
        cards.track(c5)
        cards.prune(c5[-1].t + 300000)
        # OBs from the chart (watch.json) that the bot's own feed did not form (trader, Dec 16)
        try:
            sent += watch.run(c5, ct_sent, send, fmt, hhmm)
        except Exception as e:   # the watch list must never stop the alerts
            print("watch list skipped:", e)
        try:   # OB formed from an OB (trader, Dec 18): a market read for everyone, in a trade or not
            sent += obob.run(c5, ctx.zones if ctx else [], state, send_all, fmt, hhmm,
                             [c for c in cards.cards.values() if c["stage"] == "entry"])
        except Exception as e:   # the read must never stop the alerts
            print("OB-from-OB read skipped:", e)
        try:   # trader video Dec 19: a failed OB and the open FVG on its side
            sent += fvg.run(c5, ctx.zones if ctx else [], state, send_all, fmt, hhmm, GAPS)
        except Exception as e:
            print("FVG read skipped:", e)
        ct_sent = [k for k in ct_sent if k.startswith("m|")][-60:] + [k for k in ct_sent if not k.startswith("m|")][-80:]
        state["cards"], state["ct_sent"] = cards.cards, ct_sent
        state["rev"] = state.get("rev", 0) + 1
        sent += cards.sent
        state.pop("snapshot", None)
        state["view"] = build_view(engines, c5[-1].c, c5[-1].t + 300000, ctx)
        answer_messages(state, state["view"])
        keep = {"rev": state["rev"], "cards": state["cards"], "ct_sent": state["ct_sent"],
                "seen": {tf: state[tf] for tf in TIMEFRAMES if tf in state}}
        push_answers(state["view"], cards, keep)
    with open(state_file, "w") as f:
        json.dump(state, f)
    print(f"sent {sent}")


if __name__ == "__main__":
    sys.exit(main())
