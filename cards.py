"""One Telegram message ("card") per setup, updated as it moves along: ready -> entry -> TP / SL.

Each card has tap buttons ([I'm in] [Skip] [Why?]). Taps and "I'm in" messages are handled at once by the
reply helper (worker/worker.js), which remembers them; every 5-minute run reads them back here and, for the
trades you are in, messages you at halfway, TP and SL.
"""
import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
OPEN = ("ready", "entry")
KEEP_MS = 3 * 86400000        # forget closed cards after 3 days
EXPIRE_MS = 24 * 3600000      # a ready setup whose entry never comes is dropped after 24 hours
TF_MS = {"5m": 300000, "15m": 900000, "1H": 3600000, "4H": 14400000}
MANAGE = True                 # Dec 18 (trader): trail / exit alerts for a trade in progress
MANAGE_MIN_R = 1.0            # the trade must have run this many R before a correction counts
IMPULSE = 1.5                 # an impulsive candle: body at least this x the average body of the last 20


def fmt(p):
    return f"{p:,.2f}"


def hhmm(ms):
    return datetime.fromtimestamp(ms / 1000, IST).strftime("%H:%M")


# ───────────── Telegram ─────────────
_fake_id = [1000]


def tg(method, **params):
    """Call the Telegram Bot API. DRY_RUN prints instead. Returns the result (or None on a harmless error)."""
    if os.environ.get("DRY_RUN"):
        shown = {k: v for k, v in params.items() if k not in ("chat_id",)}
        print(f"--- {method} {json.dumps(shown, ensure_ascii=False)[:1500]}")
        _fake_id[0] += 1
        return {"message_id": _fake_id[0]}
    data = {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in params.items()}
    data.setdefault("chat_id", os.environ["TELEGRAM_CHAT_ID"])
    url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/{method}"
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(),
                                 headers={"User-Agent": "precision-room-bot"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode()).get("result")
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        if "message is not modified" in body:
            return None
        print(f"telegram {method} failed: {body[:200]}")
        if method == "sendMessage":
            raise
        return None


# ───────────── Card text ─────────────
def card_id(tf, ev):
    key = f"{tf}|{ev.kind}|{ev.d}|{ev.entry:.2f}|{ev.sl:.2f}"
    return hashlib.md5(key.encode()).hexdigest()[:8]


def label(c):
    side = "BUY" if c["d"] == 1 else "SELL"
    kind = "OB" if c["kind"] == "order block" else "order flow"
    return f"{c['tf']} {side} {kind}"


def rr(c):
    return 2 if c["counter"] else 3


def reason(c):
    """One line: why this setup is valid."""
    w, up = c.get("why") or {}, c["d"] == 1
    side = "buy" if up else "sell"
    if c["counter"] and w.get("ct_x") is not None:
        parts = [f"Counter-{side} confirmed (X {fmt(w['ct_x'])})"]
    else:
        parts = [f"{c['tf']} {'bullish' if up else 'bearish'}, with the trend"]
    if c["kind"] == "order flow" and "b" in w:
        parts.append(f"order flow A {fmt(w['a'])} → B {fmt(w['b'])} → C {fmt(w['c'])}, body closed {'above' if up else 'below'} B")
    elif c["kind"] == "order block" and "zone_hi" in w:
        parts.append(f"OB {fmt(w['zone_lo'])}–{fmt(w['zone_hi'])}, BOS {fmt(w['bos'])}, IDM {fmt(w['idm'])} taken")
    if c.get("early"):
        parts.append("⚡ 15m not broken yet (early)")
    return " · ".join(parts)


def render(c):
    up = c["d"] == 1
    head = f"{'⚡' if c.get('early') else '🟢' if up else '🔴'} {'BUY' if up else 'SELL'} · {c['tf']} " \
           f"{'OB' if c['kind'] == 'order block' else 'order flow'}" + (" · counter-trend" if c["counter"] else "")
    lines = [head,
             f"Entry {fmt(c['entry'])} · SL {fmt(c['sl'])} · TP {fmt(c['tp'])} (1:{rr(c)})",
             reason(c), ""]
    lines += [f"{hhmm(t)} {txt}" for t, txt in c["log"]]
    u = c.get("user")
    if u == "in":
        lines.append("✅ You're in. I'll message you at halfway, TP and SL." if c["stage"] in OPEN else "✅ You took this trade.")
    elif u == "skip":
        lines.append("🙈 Skipped")
    return "\n".join(lines)


def keyboard(c):
    i, u = c["id"], c.get("user")
    why = {"text": "❓ Why", "callback_data": f"why|{i}"}
    if c["stage"] not in OPEN or u == "skip":
        row = [why]
    elif u == "in":
        row = [{"text": "🚪 I'm out", "callback_data": f"out|{i}"}, why]
    else:
        row = [{"text": "✅ I'm in", "callback_data": f"in|{i}"}, {"text": "🙈 Skip", "callback_data": f"skip|{i}"}, why]
    return {"inline_keyboard": [row]}


def why_text(c, why_lines, plan_line):
    w = dict(c.get("why") or {}, htfOk=not c.get("early"))
    lines = [f"Why the {label(c)} is valid:", plan_line(c["d"], c["entry"], c["sl"], c["tp"], c["counter"], c["kind"])]
    lines += why_lines(c["tf"], c["kind"], c["d"], c["counter"], w)
    return "\n".join(lines)


# ───────────── Cards ─────────────
class Cards:
    def __init__(self, cards, why_lines, plan_line):
        self.cards = cards            # id -> card
        self.why_lines, self.plan_line = why_lines, plan_line
        self.sent = 0

    def _post(self, c):
        res = tg("sendMessage", text=render(c), reply_markup=keyboard(c))
        c["mid"] = (res or {}).get("message_id")
        c["shown"] = [render(c), c.get("user")]
        self.sent += 1

    def _edit(self, c):
        if c.get("mid") is None or c.get("shown") == [render(c), c.get("user")]:
            return
        tg("editMessageText", message_id=c["mid"], text=render(c), reply_markup=keyboard(c))
        c["shown"] = [render(c), c.get("user")]

    def _ping(self, c, text):
        """A short new message under the card (this one makes your phone buzz)."""
        params = {"text": text}
        if c.get("mid") is not None:
            params["reply_parameters"] = {"message_id": c["mid"], "allow_sending_without_reply": True}
        tg("sendMessage", **params)
        self.sent += 1

    def on_event(self, tf, ev):
        """A ready / entry event from the engine."""
        i = card_id(tf, ev)
        c = self.cards.get(i)
        early = ev.what.startswith("early")
        is_entry = ev.what.endswith("entry")
        if c is None:
            c = {"id": i, "tf": tf, "kind": ev.kind, "d": ev.d, "entry": ev.entry, "sl": ev.sl, "tp": ev.tp,
                 "counter": ev.counter, "why": ev.why, "early": early, "created": ev.close_t,
                 "stage": "entry" if is_entry else "ready", "log": [], "user": None, "chk": ev.close_t}
            if is_entry:
                c["entry_t"] = ev.close_t
                c["log"].append([ev.close_t, "📍 Enter now: this candle body-closed past B" if (ev.why or {}).get("at_break") else "📍 Price is at the entry now"])
            else:
                c["log"].append([ev.close_t, f"🟢 Ready: waiting for price to come back to {fmt(ev.entry)}"])
            c["why_text"] = why_text(c, self.why_lines, self.plan_line)
            self.cards[i] = c
            self._post(c)
        elif is_entry and c["stage"] == "ready":
            c["stage"], c["entry_t"] = "entry", ev.close_t
            c["log"].append([ev.close_t, "📍 Price reached the entry"])
            self._edit(c)
            you = "your " if c.get("user") == "in" else ""
            self._ping(c, f"📍 Price is at the entry of {you}{label(c)} {fmt(c['entry'])} now.")
        # anything else (the same stage again) is a repeat: nothing to send

    def block(self, tf, ev, why):
        """Rulebook 9: the setup goes against the trend or where price is coming from. No new card;
        a card already waiting for price is cancelled."""
        c = self.cards.get(card_id(tf, ev))
        if c is not None and c["stage"] == "ready":
            self.cancel(c, why, ev.close_t)

    def cancel(self, c, why, t):
        c["stage"] = "filtered"
        c["log"].append([t, f"⛔ Cancelled: {why}"])
        self._edit(c)

    def apply_user(self, flags):
        """Taps / messages remembered by the reply helper: id -> in / out / skip."""
        for i, v in (flags or {}).items():
            c = self.cards.get(i)
            if c is not None:
                c["user"] = None if v == "out" else v

    def track(self, c5):
        """Walk the new 5m candles for each open card: TP / SL / halfway, missed or expired."""
        now = c5[-1].t + 300000 if c5 else 0
        for c in self.cards.values():
            if c["stage"] not in OPEN:
                continue
            d, mine = c["d"], c.get("user") == "in"
            for k in c5:
                if k.t < c["chk"]:
                    continue
                fav, adv = (k.h, k.l) if d == 1 else (k.l, k.h)
                end = k.t + 300000
                if c["stage"] == "ready":
                    if d * (fav - c["tp"]) >= 0:
                        c["stage"] = "missed"
                        c["log"].append([end, "💨 Price reached the TP without coming back to the entry: missed"])
                        break
                    continue
                if k.t < c.get("entry_t", 0):
                    continue
                if d * (adv - c["sl"]) <= 0:      # SL first when one candle touches both
                    c["stage"] = "sl"
                    c["log"].append([end, "❌ SL hit (-1R)"])
                    if mine:
                        self._ping(c, f"❌ SL hit on your {label(c)} at {fmt(c['sl'])} (-1R). Part of the game; the next setup will come.")
                    break
                if d * (fav - c["tp"]) >= 0:
                    c["stage"] = "tp"
                    c["log"].append([end, f"🎯 TP hit (+{rr(c)}R)"])
                    if mine:
                        self._ping(c, f"🎯 TP hit on your {label(c)} at {fmt(c['tp'])}: +{rr(c)}R 🎉")
                    break
                if mine and not c.get("half") and d * (fav - (c["entry"] + c["tp"]) / 2) >= 0:
                    c["half"] = True
                    c["log"].append([end, "🔔 Halfway to TP"])
                    self._ping(c, f"🔔 Your {label(c)} is halfway to TP ({fmt((c['entry'] + c['tp']) / 2)}). TP {fmt(c['tp'])} · SL {fmt(c['sl'])}.")
            if MANAGE and c["stage"] == "entry":
                self.manage(c, c5, now)
            c["chk"] = max(c["chk"], now)
            if c["stage"] == "ready" and now - c["created"] > EXPIRE_MS:
                c["stage"] = "expired"
                c["log"].append([now, "⌛ Expired: price never came back to the entry"])
            self._edit(c)

    def manage(self, c, c5, now):
        """Trade management (trader, Dec 18), on the trade's own timeframe, buy space (sells mirrored).
        Trail: after the trade has run MANAGE_MIN_R, price makes a high and corrects; a pullback inside the impulse is
        not a correction to trail. Only once price leaves the correction low with an impulsive candle (body at least
        IMPULSE x the average body of the last 20 candles, closing above the high of the candle that made the low) is
        that low the one to keep: trail the SL below it. The trailed SL is hit when price trades below it.
        OB from an OB: once price has reached an opposite higher-timeframe zone (1H / 4H / daily) during the trade and
        cannot make a new high, a body close below the correction low is a BOS the other way: the highest candle since
        that low is a sell OB formed from the sell zone, and the highest high after it up to the BOS is its IDM. If
        price takes that IDM and comes back into the OB, the sellers take over (Dec 18 01:30 OB, IDM 02:00, 07:15)."""
        ms, d = TF_MS.get(c["tf"], 900000), c["d"]
        risk = abs(c["entry"] - c["sl"])
        if not risk or not c.get("entry_t"):
            return
        m = c.setdefault("mg", {})
        for k0, v0 in (("chk", 0), ("P", None), ("C", None), ("Ct", None), ("Ch", None), ("trail", None),
                       ("bodies", []), ("ob", None), ("htf", None), ("K", None), ("LH", None)):
            m.setdefault(k0, v0)
        bars = {}
        start = max(m["chk"], c["entry_t"])
        for k in c5:
            st = k.t // ms * ms
            if st + ms > now or st + ms <= start - (0 if m["bodies"] else 20 * ms):
                continue
            b = bars.get(st)
            bars[st] = [k.o, k.h, k.l, k.c] if b is None else [b[0], max(b[1], k.h), min(b[2], k.l), k.c]
        if not bars:
            return
        e, mine, R = d * c["entry"], c.get("user") != "skip", lambda x: round((x - d * c["entry"]) / risk, 1)
        side, opp = ("buy", "sell") if d == 1 else ("sell", "buy")
        hi, lo = ("high", "low") if d == 1 else ("low", "high")
        say = lambda end, logtxt, msg: (c["log"].append([end, logtxt]), mine and self._ping(c, msg))
        note = lambda end, logtxt, msg: c["log"].append([end, logtxt])   # obob.py sends the OB-from-an-OB read
        for st in sorted(bars):
            O, H, L, Cl = bars[st]
            o, h, l, cl, end = (O, H, L, Cl, st + ms) if d == 1 else (-O, -L, -H, -Cl, st + ms)
            avg = sum(m["bodies"]) / len(m["bodies"]) if m["bodies"] else None
            m["bodies"] = (m["bodies"] + [abs(Cl - O)])[-20:]
            if end <= start:
                continue                                        # history for the average body only
            m["chk"] = end
            # the trailed SL first
            if m["trail"] is not None and l <= m["trail"]:
                lv = d * m["trail"]
                c["stage"] = "exit"
                say(end, f"🛡️ Trailed SL {fmt(lv)} hit ({R(m['trail']):+}R)",
                    f"🛡️ Your trailed SL on the {label(c)} is hit · {hhmm(end)}\n"
                    f"Price traded {'below' if d == 1 else 'above'} the correction {lo} {fmt(lv)}: {R(m['trail']):+}R kept.")
                break
            # an opposite higher-timeframe zone that price reached during the trade (where the OB can form from)
            for z in getattr(self, "zones", []):
                if z["d"] == -d and z["tf"] in ("1H", "4H", "1D") and c["entry_t"] < z["t"] <= end and m["htf"] is None:
                    m["htf"] = [z["tf"], z["entry"], z["sl"], z["t"]]
            if m["P"] is None or h > m["P"]:
                m.update(P=h, C=None, Ct=None, Ch=None, K=None, LH=None, ob=None)   # a new high: start again
                continue
            ob = m["ob"]
            if ob and not ob.get("done"):
                # the sell OB formed from the sell zone: its IDM taken and price back in it -> the sellers take over
                if h > ob["hi"] or cl > ob["hi"]:
                    ob["done"] = True                            # traded through: that OB is gone
                elif not ob.get("idmT") and h > ob["idm"]:
                    ob["idmT"], ob["done"] = end, True
                    note(end, f"⚠️ OB from an OB mitigated: IDM {fmt(d * ob['idm'])} taken, price in the {opp} OB",
                        f"⚠️ {label(c)} · {hhmm(end)}: the {opp}ers are taking over\n"
                        f"The {c['tf']} {opp} OB {fmt(d * ob['lo'] if d == 1 else d * ob['hi'])}–{fmt(d * ob['hi'] if d == 1 else d * ob['lo'])} "
                        f"({hhmm(ob['t'])}), formed from the {ob['from']}, just had its IDM {fmt(d * ob['idm'])} ({hhmm(ob['idmAt'])}) "
                        f"taken and price is back in it. This is where price turns {'down' if d == 1 else 'up'}.\n"
                        f"Protect your {side} now ({R(cl):+}R at this close) and look for {opp} setups from here.")
            if m["C"] is None or l < m["C"]:
                m.update(C=l, Ct=st, Ch=h)
                if m["K"] is not None and m["LH"] is not None and cl < m["K"] and m["ob"] is None and m["htf"]:
                    # BOS the other way: a body closed past the first correction low without a new high
                    lh = m["LH"]
                    idm = max(m.get("afterLH", []), key=lambda x: x[0], default=None)
                    if idm is not None:
                        tf_, ze, zs, zt = m["htf"]
                        frm = f"{tf_} {opp} zone {fmt(min(ze, zs))}–{fmt(max(ze, zs))} (reached {hhmm(zt)})"
                        m["ob"] = {"t": lh[0], "hi": lh[1], "lo": lh[2], "idm": idm[0], "idmAt": idm[1], "from": frm}
                        note(end, f"🧠 {opp.capitalize()} OB formed from the {tf_} {opp} zone: OB {hhmm(lh[0])}, IDM {fmt(d * idm[0])}",
                            f"🧠 Market read · {label(c)} · {hhmm(end)}\n"
                            f"Price reached the {frm} and could not make a new {hi} above {fmt(d * m['P'])} "
                            f"(only {fmt(d * lh[1])} at {hhmm(lh[0])}). A {c['tf']} body just closed {'below' if d == 1 else 'above'} "
                            f"the correction {lo} {fmt(d * m['K'])}: that is a BOS the other way.\n"
                            f"So a {opp} OB formed from that zone: OB {hhmm(lh[0])} "
                            f"{fmt(min(d * lh[1], d * lh[2]))}–{fmt(max(d * lh[1], d * lh[2]))}, IDM {fmt(d * idm[0])} ({hhmm(idm[1])}).\n"
                            f"Your {side} is still on. If price takes that IDM and comes back into the OB, the {opp}ers take over.")
                continue
            if m["K"] is None and cl > m["Ch"]:
                m.update(K=m["C"])                               # the first correction low: price bounced from it
            if m["K"] is not None and (m["LH"] is None or h > m["LH"][1]) and m["ob"] is None:
                m["LH"], m["afterLH"] = [st, h, l], []           # the lower high (its candle is the OB candle)
            elif m["LH"] is not None and m["ob"] is None:
                m["afterLH"] = m.get("afterLH", []) + [[h, st]]  # highs after it: the highest is its IDM
            # leaving the correction low with an impulsive candle: that low is the one to keep (trail)
            if (m["P"] - e >= MANAGE_MIN_R * risk and avg and cl - o >= IMPULSE * avg and cl > m["Ch"]
                    and m["C"] > d * c["sl"] and (m["trail"] is None or m["C"] > m["trail"])):
                m["trail"] = m["C"]
                lv = d * m["C"]
                say(end, f"🛡️ Trail SL below {fmt(lv)} (correction {lo}, impulse away from it)",
                    f"🛡️ {label(c)} · {hhmm(end)}\nPrice corrected to {fmt(lv)} and is now moving away from it "
                    f"impulsively. Place your SL just {'below' if d == 1 else 'above'} {fmt(lv)} ({R(m['C']):+}R locked): "
                    f"that {lo} must hold if price wants to go {'higher' if d == 1 else 'lower'}.")
        m["bodies"] = m["bodies"][-20:]

    def prune(self, now):
        for i in [i for i, c in self.cards.items() if c["stage"] not in OPEN and now - c["created"] > KEEP_MS]:
            del self.cards[i]

    def for_helper(self):
        """What the reply helper needs to answer taps and "I'm in" messages."""
        return {i: {"label": label(c), "tf": c["tf"], "d": c["d"], "entry": c["entry"], "sl": c["sl"], "tp": c["tp"],
                    "stage": c["stage"], "mid": c.get("mid"), "why_text": c.get("why_text", ""), "created": c["created"],
                    "counter": c["counter"], "kind": c["kind"]}
                for i, c in self.cards.items()}
