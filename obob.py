"""OB formed from an OB (trader, Dec 18): sent to everyone, in a trade or not.

Price reaches a higher-timeframe zone (1H / 4H / daily) and, from there, cannot make a new high (for a sell zone;
a buy zone is the mirror). A 15m body close past the first correction low is a BOS the other way: the highest
candle since that low is a sell OB formed from the zone, and the highest high after it up to the BOS is its IDM.
If price takes that IDM and comes back into the OB, the sellers take over.

Dec 18: the 1H sell OB 3,703-3,723 was reached at 23:30, high 3,719.88, correction 3,703.11, lower high 3,716.48
(01:30, the OB), IDM 3,712.50 (02:00), BOS 02:30; IDM taken 07:15 on OANDA, then the fall.
"""
TF_MS = 900000                  # read on 15m
ZONE_TFS = ("1H", "4H", "1D")
LOOK_MS = 3 * 86400000          # a zone reached in the last 3 days
DONE_MS = 2 * 86400000          # an OB whose IDM is not taken within 2 days is dropped


def bars15(c5, start, now):
    bars = {}
    for k in c5:
        st = k.t // TF_MS * TF_MS
        if st < start or st + TF_MS > now:
            continue
        b = bars.get(st)
        bars[st] = [k.o, k.h, k.l, k.c] if b is None else [b[0], max(b[1], k.h), min(b[2], k.l), k.c]
    return [(st, *bars[st]) for st in sorted(bars)]


def read(bars, d):
    """Events for a zone of direction d (-1 sell zone) reached at the first bar. Works in the space of the move
    into the zone (m = -d: up into a sell zone)."""
    m = -d
    P = C = Ch = K = LH = ob = None
    after, out = [], []
    for st, O, H, L, Cl in bars:
        h, l, cl, end = (H, L, Cl, st + TF_MS) if m == 1 else (-L, -H, -Cl, st + TF_MS)
        if ob is not None:
            if h > ob["hi"] or end - ob["bos"] > DONE_MS:
                return out                               # traded through, or it never came: done
            if h > ob["idm"]:
                out.append(("mitigated", end, ob))
                return out
            continue
        if P is None or h > P:
            P, C, Ch, K, LH, after = h, None, None, None, None, []
            continue
        if C is None or l < C:
            C, Ch = l, h
            if K is not None and LH is not None and cl < K and after:
                idm = max(after, key=lambda x: x[0])
                ob = {"t": LH[0], "hi": LH[1], "lo": LH[2], "idm": idm[0], "idmAt": idm[1], "P": P, "K": K, "bos": end}
                out.append(("formed", end, ob))
            continue
        if K is None and cl > Ch:
            K = C                                        # the first correction low: price bounced from it
        if K is not None and (LH is None or h > LH[1]):
            LH, after = [st, h, l], []                   # the lower high: its candle is the OB
        elif LH is not None:
            after.append([h, st])
    return out


def run(c5, zones, state, send, fmt, hhmm, open_cards=()):
    """Called every run; sends each event once (keys in state["obob"])."""
    if not c5:
        return 0
    now = c5[-1].t + 300000
    sent_keys, n = state.setdefault("obob", []), 0
    for z in zones or []:
        if z["tf"] not in ZONE_TFS or now - z["t"] > LOOK_MS + DONE_MS:
            continue
        d = z["d"]
        for kind, end, ob in read(bars15(c5, z["t"] // TF_MS * TF_MS, now), d):
            key = f"{z['tf']}|{d}|{z['entry']:.2f}|{ob['t']}|{kind}"
            if key in sent_keys or now - end > 3600000:  # only fresh events (and never twice)
                continue
            sent_keys.append(key)
            m = -d
            P, K, idm = m * ob["P"], m * ob["K"], m * ob["idm"]
            lo, hi = sorted((m * ob["lo"], m * ob["hi"]))
            side, against = ("sell", "buy") if d == -1 else ("buy", "sell")
            zn = f"{z['tf']} {side} {'OB' if z['kind'] == 'order block' else 'order flow'} {fmt(min(z['entry'], z['sl']))}–{fmt(max(z['entry'], z['sl']))}"
            mine = [c for c in open_cards if c["d"] == -d]
            hold = f"\nIf you're in a {against}, protect it." if mine else ""
            if kind == "formed":
                send(f"🧠 Market read · {hhmm(end)}\n"
                     f"Price reached the {zn} ({hhmm(z['t'])}) and could not make a new {'high above' if m == 1 else 'low below'} "
                     f"{fmt(P)} (only {fmt(m * ob['hi'])} at {hhmm(ob['t'])}). A 15m body closed {'below' if m == 1 else 'above'} "
                     f"the correction {'low' if m == 1 else 'high'} {fmt(K)}: a BOS the other way.\n"
                     f"So a {side} OB formed from that {z['tf']} zone: OB {hhmm(ob['t'])} {fmt(lo)}–{fmt(hi)}, "
                     f"IDM {fmt(idm)} ({hhmm(ob['idmAt'])}).\n"
                     f"If price takes that IDM and comes back into the OB, the {side}ers take over." + hold)
            else:
                send(f"⚠️ OB from an OB mitigated · {hhmm(end)}\n"
                     f"The IDM {fmt(idm)} ({hhmm(ob['idmAt'])}) of the 15m {side} OB {fmt(lo)}–{fmt(hi)} ({hhmm(ob['t'])}), "
                     f"formed from the {zn}, is taken and price is back in the OB.\n"
                     f"This is where price turns {'down' if d == -1 else 'up'}: look for 15m / 5m {side} setups." + hold)
            n += 1
    state["obob"] = sent_keys[-200:]
    return n
