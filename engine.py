"""Precision Room rules, ported line by line from precision-room.pine (version 23).

Feed it closed candles oldest first. It replays the same structure (IDM / DB / DF), order block and
order flow logic as the TradingView indicator and returns the setup events: "ready" (every condition
met, waiting for price at the entry) and "entry" (price reached the entry).

Sells use the same trick as the Pine script: prices are negated ("buy space"), so one routine serves both.
"""
import bisect
from dataclasses import dataclass, field


@dataclass
class Candle:
    t: int        # open time, ms since epoch (UTC)
    o: float
    h: float
    l: float
    c: float


@dataclass
class Settings:
    with_trend_only: bool = True
    rr: float = 3.0
    use_counter: bool = True
    ct_rr: float = 2.0
    max_bars: int = 96
    piv_len: int = 3
    use_htf: bool = True
    ob_takeover: bool = False  # rule 3.6: a newer OB with its own BOS replaces one still waiting for its IDM
    stale_r: float = 3.0       # rule 3.6: the old OB is stale once price ran this many R past it
    sweep_piv: int = 3
    ob_multi: bool = False        # Dec 15: follow every OB, each alive until price trades past it (not one per side)
    ob_strong: bool = True        # Dec 15: an OB counts only if its move breaks the previous low (sell) / high (buy): a strong high (12 weeks +52R -> +59R)
    ob_sweep_valid: bool = False  # Dec 15: the OB candle must take the last valid (non-inside) candle's high / low
    ob_cluster: bool = True       # Dec 15: OBs that make their BOS on the same candle: only the deepest BOS, newest OB, counts
    ob_wick_kill: bool = True     # Dec 15: an OB fails on a wick past its candle, not only a body close (12-week replay +45R -> +52R)
    ob_corr_sep: int = 2          # rule 3.14: a correction made by the candle that made the move's extreme is no pullback: no BOS / IDM yet (1: stricter trial)
    took_beyond: int = -1          # -1: the module's TOOK_BEYOND; 4H / daily use 1 (Dec 17, trader's Dec 2 OB)
    ob_shadow_take: int = 5        # rule 3.13: on 15m / 5m, once the waiting OB is stale (price ran 3R past it without its IDM), the oldest newer strong OB nearer to price that makes its BOS takes over, then stays (1-4: trials)
    sweep_prev: bool = True       # rule 3.9: the previous candle's high counts as the swept swing
    of_ob_idm: int = 4            # rule 3.9: an order flow whose A is an OB candle that swept a swing, and whose C is that OB's IDM, is liquidity (1, 2, 3 and 5 are looser trials)
    ob_inside_void: bool = True   # rule 1.1 in the OB: the correction must go past the last valid (non-inside) candle         # rule 3d.2: swing length for the liquidity lows / highs (0 = rule off)


@dataclass
class Event:
    t: int          # open time of the candle that triggered it
    close_t: int    # close time of that candle
    kind: str       # "order block" / "order flow" / "counter-trade"
    what: str       # "ready" / "entry" / "confirmed"
    d: int          # 1 buy, -1 sell
    entry: float
    sl: float
    tp: float
    counter: bool = False
    why: dict = None    # the reasons behind the setup (prices in real terms), for the messages


# ───────────── Market structure (rulebook 1, 1.8, 2, 2.1) ─────────────
class Structure:
    def __init__(self):
        self.started = False
        self.refH = self.refL = None
        self.trend = 1
        self.extP = self.extBar = None
        self.recP = self.recBar = None
        self.recSet = False
        self.confirmed = False
        self.protP = self.protBar = None
        self.runOppP = self.runOppBar = None
        self.lcLowP = self.lcLowBar = None     # last correction low (bullish)
        self.lcHighP = self.lcHighBar = None   # last correction high (bearish)
        self.pLcLowP = self.pLcLowBar = self.pLcHighP = self.pLcHighBar = None
        self.cLowP = self.cLowBar = self.cHighP = self.cHighBar = None
        self.protFloat = False
        # counter-trade confirmation (rulebook 8)
        self.ctPhase = 0
        self.ctDir = 0
        self.ctX = None
        self.ctNow = False
        self.ctLocal = False                    # rule 8.6: the latest confirmation came from a higher low / lower high
        self._bars = []                         # rule 8.6: last 3 candles (h, l)
        self._pl = None                         # rule 8.6: last swing low (bearish) / high (bullish), buy space
        self._ph = None                         # rule 8.6: the swing high between it and now (the X)
        self._arm = None
        self._ctLow = None                      # rule 8.6: the higher low the local confirmation was built on
        self._armLow = None
        self._lastPivL = None
        self._lastPivH = None                   # rule 8.6: the last 2-candle swing high (counter buy space)
        self._ctLocalDir = 0
        self._h0 = None                         # rule 8.6: the high that created the current low
        self._choch = False                     # rule 8.6: a body close above it
        # rule 1.10: a wick past the confirmed high / low makes a new one with its own IDM
        self.extSwBar = None
        self.swSet = False
        self.swIdmP = self.swIdmBar = self.swOppP = self.swOppBar = None
        self.swIdmNow = False
        # per-candle flags
        self.idmNow = self.dbNow = self.dfNow = False
        self.dbFromBar = None

    def step(self, i, h, l, c):
        self.idmNow = self.dbNow = self.dfNow = self.swIdmNow = False
        self.ctNow = False
        self.dbFromBar = None
        if not self.started:
            self.started = True
            self.refH, self.refL = h, l
            self.trend = 1
            self.extP, self.extBar = h, i
            self.runOppP, self.runOppBar = l, i
            self.protP, self.protBar = l, i
            return
        if h <= self.refH and l >= self.refL:
            if CT_LOCAL:
                self._ct_local(i, h, l, c)   # rule 8.6 reads raw swings: it sees inside candles too
            return  # inside candle: void
        if l < self.refL:
            self.pLcLowP, self.pLcLowBar = self.lcLowP, self.lcLowBar
            self.lcLowP, self.lcLowBar = l, i
        if h > self.refH:
            self.pLcHighP, self.pLcHighBar = self.lcHighP, self.lcHighBar
            self.lcHighP, self.lcHighBar = h, i
        # rule 1.8: the candle that makes the new high / low can't be its own recent low / high,
        # so use the correction made before this candle
        self.cLowP, self.cLowBar = (self.pLcLowP, self.pLcLowBar) if self.lcLowBar == i else (self.lcLowP, self.lcLowBar)
        self.cHighP, self.cHighBar = (self.pLcHighP, self.pLcHighBar) if self.lcHighBar == i else (self.lcHighP, self.lcHighBar)
        if self.trend == 1:
            self._bull(i, h, l, c)
        else:
            self._bear(i, h, l, c)
        # rule 2.4: a wick past the structural low / high with no body close moves the DF level to that wick
        if not self.dfNow and not self.idmNow:
            if self.trend == 1 and l < self.protP and c >= self.protP:
                self.protP, self.protBar = l, i
            elif self.trend == -1 and h > self.protP and c <= self.protP:
                self.protP, self.protBar = h, i
        self._counter(i, h, l, c)
        if CT_LOCAL:
            self._ct_local(i, h, l, c)
        self.refH, self.refL = h, l

    def _counter(self, i, h, l, c):
        """Rulebook 8: after the IDM confirms the low (bearish), X = the high of the IDM move. Price corrects,
        then a body closes above X: counter-trend buys are allowed until the next DB / DF. Bullish is the mirror."""
        bear = self.trend == -1
        if self.dbNow or self.dfNow:
            self.ctPhase, self.ctDir = 0, 0
            self.swSet = False
        elif self.swIdmNow:
            # rule 1.10: the new high / low was confirmed by its IDM: watch for a counter-trade again
            # (a counter-trade already confirmed stays on until the next DB / DF)
            if self.ctPhase != 3:
                self.ctPhase, self.ctDir = 1, 0
                self.ctX = self.swOppP
        elif self.idmNow:
            self.ctPhase, self.ctDir = 1, 0
            self.ctX = self.runOppP
        elif self.ctPhase == 1:
            if (h > self.ctX) if bear else (l < self.ctX):
                self.ctX = h if bear else l
            if (l < self.refL) if bear else (h > self.refH):
                self.ctPhase = 2
                self.ctCorr = l if bear else h
        elif self.ctPhase == 2:
            self.ctCorr = min(self.ctCorr, l) if bear else max(self.ctCorr, h)
            if (c > self.ctX) if bear else (c < self.ctX):
                self.ctPhase = 3
                self.ctDir = -self.trend
                self.ctNow = True
            elif (h > self.ctX) if bear else (l < self.ctX):
                self.ctX = h if bear else l   # rule 8.4b: a wick past X: a body must now close past that wick

    def _ct_local(self, i, h, l, c):
        """Rule 8.6 (Dec 15): in a bearish trend, a low (L1), a bounce high (X), then a higher low that does not take
        L1, and a body close above X: counter-trend buys confirmed (Dec 15 15m: L1 3,654.97 05:00, X 3,684.06 06:15,
        higher low 3,668.65 06:45, close above X 07:45). Bullish is the mirror."""
        d = -self.trend                       # the counter direction; buy space below
        H, L, C = (h, l, c) if d == 1 else (-l, -h, -c)
        if self.dbNow or self.dfNow:
            self._pl = self._ph = self._arm = None
            self.ctLocal = False
        b = self._bars
        b.append((H, L))
        if len(b) > 5:
            b.pop(0)
        if len(b) == 5 and b[2][0] > b[1][0] and b[2][0] > b[0][0] and b[2][0] >= b[3][0] and b[2][0] >= H:
            self._lastPivH = b[2][0]           # the high that creates a low: a 2-candle swing high
        if len(b) >= 3:
            (h2, l2), (h1, l1), _ = b[-3:]
            if l1 < l2 and l1 <= L:           # a swing low at the previous candle
                self._lastPivL = l1
                if self._pl is not None and l1 > self._pl and self._ph is not None and (self._choch or not CT_CHOCH):
                    self._arm = self._ph      # a higher low: X = the bounce high between
                    self._armLow = l1
                elif self._pl is None or l1 <= self._pl:
                    self._pl, self._ph, self._arm = l1, None, None
                    self._h0, self._choch = self._lastPivH, False
            if h1 > h2 and h1 >= H and self._pl is not None:
                if self._ph is None or h1 > self._ph:
                    self._ph = h1
        if self.ctLocal and self._lastPivL is not None and C < self._lastPivL:
            self.ctLocal, self._ctLow = False, None          # a body close below a swing low after it: the counter move broke
        if self._ctLow is not None and L < self._ctLow:
            self.ctLocal, self._ctLow = False, None          # the low under the local confirmation was taken: it is over
        if self._pl is not None and L < self._pl:
            self._pl, self._ph, self._arm = L, None, None   # the low was taken: start again
            self._h0, self._choch = self._lastPivH, False
        if self._pl is not None and self._h0 is not None and C > self._h0 and not self._choch:
            self._choch = True
            if CT_AFTER_CHOCH:
                self._ph, self._arm = None, None   # rule 8.6: X is a high made after the CHoCH (Dec 11 12:15: X 3,657.8 came before it)
        if self._arm is not None and C > self._arm:
            if not (self.ctLocal and self._ctLocalDir == d) and not (CT_DEFER8 and self.ctPhase in (1, 2)):
                self._ctLocalDir = d
                self.ctPhase, self.ctDir, self.ctNow, self.ctLocal = 3, d, True, True
                self._ctLow = self._armLow
                self._lastPivL = None
                self.ctX = self._arm if d == 1 else -self._arm
            self._pl, self._ph, self._arm = None, None, None

    def _corr_ok(self, bar, i):
        return bar is not None and bar >= self.extBar and bar < i

    def _bull(self, i, h, l, c):
        if self.protFloat:
            if l < self.protP:
                self.protP, self.protBar = l, i
            if h > self.refH:
                self.protFloat = False
        if c < self.protP:
            # DF: body close below the structural low. Rule 2.1: if the recent low IS the structural low,
            # this close is the IDM (H confirmed) and the DF together.
            self.dfNow = True
            if not self.confirmed and self.recSet and self.recP <= self.protP and self.extBar != i:
                self.idmNow = True
            rhOk = self._corr_ok(self.cHighBar, i)
            self.recP = self.cHighP if rhOk else self.extP
            self.recBar = self.cHighBar if rhOk else self.extBar
            self.recSet = True
            self.protFloat = False
            self.protP, self.protBar = self.extP, self.extBar
            self.trend = -1
            self.confirmed = False
            self.extP, self.extBar = l, i
            self.runOppP, self.runOppBar = h, i
        elif not self.confirmed:
            if h > self.extP:
                # rule 1.11 (Dec 17, trader, 4H Dec 9-10): if the candle making the new high also trades below that
                # correction low, one candle made the high and the low: that low is no IDM, the earlier one stays
                if self._corr_ok(self.cLowBar, i) and not (ONE_CANDLE_IDM and l < self.cLowP):
                    self.recP, self.recBar, self.recSet = self.cLowP, self.cLowBar, True
                self.extP, self.extBar = h, i
                self.runOppP, self.runOppBar = l, i
            elif l < self.runOppP:
                self.runOppP, self.runOppBar = l, i
            if self.recSet and self.extBar != i and l < self.recP:
                self.confirmed = True
                self.idmNow = True
                if self.recP <= self.protP:
                    self.protP, self.protBar = l, i
                    self.protFloat = True
        else:
            if l < self.runOppP:
                self.runOppP, self.runOppBar = l, i
            if self.swSet:
                if l < self.swOppP:
                    self.swOppP, self.swOppBar = l, i
                if l < self.swIdmP and c <= self.extP:
                    # rule 1.10: the IDM of the new high is taken: that high is confirmed
                    self.swSet = False
                    self.swIdmNow = self.idmNow = True
                    # it replaces the old one completely: the next DB starts from it, its L/H is the extreme since it
                    self.extBar = self.extSwBar
                    self.runOppP, self.runOppBar = self.swOppP, self.swOppBar
            if c > self.extP:
                self.dbNow = True
                self.dbFromBar = self.extBar
                self.protFloat = False
                self.protP, self.protBar = self.runOppP, self.runOppBar
                if self._corr_ok(self.cLowBar, i):
                    self.recP, self.recBar, self.recSet = self.cLowP, self.cLowBar, True
                self.confirmed = False
                self.extP, self.extBar = h, i
                self.runOppP, self.runOppBar = l, i
            elif h > self.extP:
                # rule 1.9: a wick above the confirmed high: a body must close above that wick.
                # Rule 1.10: it is also a new high; its IDM = the last correction low made after the previous high.
                last = self.extBar if self.extSwBar is None or self.extSwBar < self.extBar else self.extSwBar
                if self.cLowBar is not None and last < self.cLowBar < i:
                    self.swSet, self.swIdmP, self.swIdmBar = True, self.cLowP, self.cLowBar
                self.extP, self.extSwBar, self.swOppP, self.swOppBar = h, i, l, i

    def _bear(self, i, h, l, c):
        if self.protFloat:
            if h > self.protP:
                self.protP, self.protBar = h, i
            if l < self.refL:
                self.protFloat = False
        if c > self.protP:
            self.dfNow = True
            if not self.confirmed and self.recSet and self.recP >= self.protP and self.extBar != i:
                self.idmNow = True   # rule 2.1 (mirror): IDM + DF together
            rlOk = self._corr_ok(self.cLowBar, i)
            self.recP = self.cLowP if rlOk else self.extP
            self.recBar = self.cLowBar if rlOk else self.extBar
            self.recSet = True
            self.protFloat = False
            self.protP, self.protBar = self.extP, self.extBar
            self.trend = 1
            self.confirmed = False
            self.extP, self.extBar = h, i
            self.runOppP, self.runOppBar = l, i
        elif not self.confirmed:
            if l < self.extP:
                if self._corr_ok(self.cHighBar, i) and not (ONE_CANDLE_IDM and h > self.cHighP):   # rule 1.11
                    self.recP, self.recBar, self.recSet = self.cHighP, self.cHighBar, True
                self.extP, self.extBar = l, i
                self.runOppP, self.runOppBar = h, i
            elif h > self.runOppP:
                self.runOppP, self.runOppBar = h, i
            if self.recSet and self.extBar != i and h > self.recP:
                self.confirmed = True
                self.idmNow = True
                if self.recP >= self.protP:
                    self.protP, self.protBar = h, i
                    self.protFloat = True
        else:
            if h > self.runOppP:
                self.runOppP, self.runOppBar = h, i
            if self.swSet:
                if h > self.swOppP:
                    self.swOppP, self.swOppBar = h, i
                if h > self.swIdmP and c >= self.extP:
                    # rule 1.10 (mirror): the IDM of the new low is taken: that low is confirmed
                    self.swSet = False
                    self.swIdmNow = self.idmNow = True
                    # it replaces the old one completely: the next DB starts from it, its L/H is the extreme since it
                    self.extBar = self.extSwBar
                    self.runOppP, self.runOppBar = self.swOppP, self.swOppBar
            if c < self.extP:
                self.dbNow = True
                self.dbFromBar = self.extBar
                self.protFloat = False
                self.protP, self.protBar = self.runOppP, self.runOppBar
                if self._corr_ok(self.cHighBar, i):
                    self.recP, self.recBar, self.recSet = self.cHighP, self.cHighBar, True
                self.confirmed = False
                self.extP, self.extBar = l, i
                self.runOppP, self.runOppBar = h, i
            elif l < self.extP:
                # rule 1.9 / 1.10 (mirror): a wick below the confirmed low is a new low with its own IDM
                last = self.extBar if self.extSwBar is None or self.extSwBar < self.extBar else self.extSwBar
                if self.cHighBar is not None and last < self.cHighBar < i:
                    self.swSet, self.swIdmP, self.swIdmBar = True, self.cHighP, self.cHighBar
                self.extP, self.extSwBar, self.swOppP, self.swOppBar = l, i, h, i


class Leg:
    """Order-flow legs in buy space (sells use flipped prices): the lowest low (A) since the last A -> B,
    the highest high after it (B); reports a new A -> B when a correction candle (rule 1.2) starts the pullback."""
    def __init__(self):
        self.mn = self.mnBar = self.mx = self.mxBar = self.mxLow = self.mxTime = None
        self.rH = self.rL = None
        self.reg = False
        self.rA = self.rB = self.rBBar = self.rBTime = self.rBLow = self.rC = None

    def _set_low(self, i, t, h, l):
        self.mn, self.mnBar = l, i
        self.mx, self.mxBar, self.mxLow, self.mxTime = h, i, l, t

    def step(self, i, t, h, l):
        self.reg = False
        if self.rH is None:
            self.rH, self.rL = h, l
            self._set_low(i, t, h, l)
            return
        if h <= self.rH and l >= self.rL:
            return  # inside candle: void
        if l < self.rL and self.mxBar < i and self.mxBar > self.mnBar:
            self.reg = True
            self.rA, self.rB, self.rBBar, self.rBTime, self.rBLow, self.rC = self.mn, self.mx, self.mxBar, self.mxTime, self.mxLow, l
            self._set_low(i, t, h, l)
        elif l < self.mn:
            self._set_low(i, t, h, l)
        elif h > self.mx:
            self.mx, self.mxBar, self.mxLow, self.mxTime = h, i, l, t
        self.rH, self.rL = h, l


# ───────────── Order blocks and order flows (rulebook 3, 3.4, 3b) ─────────────
CT_LOCAL_WALL = 2      # rule 8.6b: a higher-low counter confirmation beats the wall while price is below the zone
GUARD_TF = {"5m": "15m"}   # rule 8.7: 5m follows the 15m confirmation
GUARD_TFS = ("15m", "5m")
GUARD_WALL = False   # rule 8.7: True = no guard when 8.5 cancels the confirmation itself
GUARD_LOCAL = 1   # 1: only after a rule 8.6 confirmation
GUARD_OB_RAISE = False   # 8.7 (Dec 16, trader): the guard level is NOT raised to the last counter OB
WALL_C_OB = False   # rule 3.15: an order flow whose C candle is an OB candle stands as that OB in rule 8.5
WALL_READY = True   # rule 8.5: an OB stands as a wall from when its IDM is taken (Dec 11: the 21:30 OB, ready 16:30)
WALL_SPENT = False   # rule 8.5: an order flow that reached its target no longer stands as a wall
DEBUG_EXT = False
ONE_CANDLE_IDM = True   # rule 1.11 (Dec 17, trader): a correction low the new-high candle itself trades through is no IDM
TOOK_BEYOND = False   # rule 3.13 (Dec 16): a newer OB whose move went past the took-over OB's move replaces it
SUB_ORDER = False   # rule 3.14b: use the 5m candles' order inside a 15m / 1H candle for the OB's BOS
GUARD_TGT_LEN = 8   # rule 8.7b: candles each side of the counter's target high / low
OB_IDM_LAST = 1        # Dec 16 (trader, 13:00 OB): the OB's IDM is the last correction leg's extreme before the BOS (rule 1.3), not the whole correction's
TAKE_AFTER_BOS = 1     # Dec 16 (trader): a newer OB takes over only once the old one made its BOS on an earlier candle
OF_EXT = 1             # Nov 11: the A -> B move must first take an earlier low / high (external liquidity)
OF_WEAK = 1            # Nov 11: also need weak (no-strength) liquidity beyond B (1 any, 2 the nearest)
OF_FVG_FILL = 2        # Nov 11 (trader): an order flow whose C filled the move's FVG is not rule 3.9 liquidity (on, Dec 16)
MAIN_LATE = False      # Dec 20 (trader, 1H Dec 19 10:30 sell OB): same for the traded OB: a BOS before the strong break
                       # counts once the move breaks the strong level, before the IDM; the IDM is that BOS's correction
INFO_LATE = True       # Dec 19: a wall scout whose BOS came before the strong break counts once the move breaks it
INFO_OB = True         # rule 9.7 (Dec 19): record every OB at its BOS (independent scouts), not only the one the main OB follows
GUARD_EXT_FVG = True   # rule 8.7b (Dec 16, trader): filling the extreme OB's FVG (OB held) ends the counter guard
OB_CORR_PULL = True   # rule 3.14 (Dec 16, trader): if that candle closed back against the move (made the extreme first, then pulled back), its pullback is the IDM (Dec 16 15m 07:15 sell OB 06:30)
OF_ENTRY_BREAK = 0   # rule 3b.9: order flow entry at B, the broken level (Dec 16, trader: Nov 23, Nov 30, Dec 16 trades; 12 weeks +40R -> +72R). 1 = at the break candle at once, 2 = a limit at its close
CT_GUARD = 2   # rule 8.7: after a counter confirmation, nothing the other way until the decisional OB / low breaks
REFINED_OF = 0   # trader Dec 16: a newer order flow formed after price pulled back into a forming one replaces it (1: any; 2: pullback past half the zone)
PEND_OF = True   # rule 3.16 (trader, Nov 12): a setup under an unmitigated order flow of its side is held; that order flow is the entry
PEND_OF_H = 24 * 3600 * 1000
OF_C_OB = 0   # rule 3.15: an order flow whose C candle is an OB candle (body close past it within this many candles) is that OB
CT_DEFER8 = True   # rule 8.6: while rule 8 (IDM taken, X, correction) is under way, it decides (Dec 11: 17:00, not 14:45)
CT_AFTER_CHOCH = True   # rule 8.6 (Dec 15 evening): the bounce high X must come after the CHoCH
CT_CHOCH = True    # rule 8.6: first a body close above the high that created the low
CT_LOCAL = True    # rule 8.6: a higher low (bearish trend) / lower high (bullish) and a body close past the bounce between confirms a counter-trade
CT_LOCAL_EX = 1  # rule 8.6d: after a higher-low counter confirmation, its OF is not OB liquidity and a newer OB may take over
OB_LATE = 2      # rule 3.0d: after a higher-low counter confirmation, a late OB keeps its earlier move and pullback
OB_WAIT_CT = 8   # rule 3.0d: candles an OB may wait for its body close after a higher-low counter confirmation
OB_WAIT = 3   # rule 3.0c: candles after the OB candle allowed for the body close past it


def lv_since(G, g):
    return G[g][1] if g in G else -1


@dataclass
class Setup:
    kind: str
    state: int = 0
    top: float = None
    bot: float = None
    startBar: int = None
    startTime: int = None
    moveHi: float = None
    moveBar: int = None
    corrLow: float = None
    corrBar: int = None
    recLow: float = None
    recBar: int = None
    bosLvl: float = None
    bosBar: int = None
    entry: float = None
    sl: float = None
    tp: float = None
    swLow: float = None
    swLowBar: int = None
    prevHigh: float = None
    mLow: float = None
    pullOk: bool = False
    brk: float = None       # order flow: B, or the furthest wick past B without a body close (rule 3b.4)
    htfOk: bool = True
    counter: bool = False
    validNow: bool = False
    entryNow: bool = False
    earlyEntryNow: bool = False
    watchNow: bool = False        # OB: BOS made, IDM not taken yet: announce it before price mitigates it (Dec 14)   # price reached the entry before the higher-timeframe break
    info: dict = None             # reasons recorded when the setup became valid
    pTop: float = None            # OB candle waiting for a body close past it (rule 3.0c)
    pBot: float = None
    pBar: int = None
    pTime: int = None
    pMax: float = None
    strongLvl: float = None       # Dec 15: the previous low (sell) / high (buy) the OB's move must break
    strong: bool = False


class Engine:
    def __init__(self, tf_ms, settings=None, htf_ms=None, htf_breaks=None):
        self._obRef = {}
        self._obRefH = {}
        self._obRef1 = {}
        self._HB = {1: [], -1: []}
        self._LB = {1: [], -1: []}
        self.shadow = {1: [], -1: []}           # rule 3.9: every OB followed to its BOS, only to know its IDM
        self.shadowScout = {1: Setup("order block"), -1: Setup("order block")}
        self.obIdm = {1: [], -1: []}            # IDMs (buy space) of OBs that made their BOS
        self.obs = {1: [], -1: []}              # ob_multi: every live OB per side
        self.obScout = {1: Setup("order block"), -1: Setup("order block")}
        # rule 9.7 (Dec 19): every OB is followed on its own, like the chart's info scouts, only to record it at its BOS
        self.infoOB, self.infoScout = {1: [], -1: []}, {1: Setup("order block"), -1: Setup("order block")}
        """htf_breaks: list of (htf_close_time, bullBreakT, bearBreakT) from the higher timeframe, oldest first.
        Pass None when this timeframe has no higher-timeframe check (15m and above)."""
        self.s = settings or Settings()
        self.tf_ms = tf_ms
        self.htf_ms = htf_ms
        self.htf_breaks = htf_breaks
        self.htf_active = self.s.use_htf and htf_breaks is not None
        self.st = Structure()
        self.obBuy, self.obSell = Setup("order block"), Setup("order block")
        self.ofBuy, self.ofSell = Setup("order flow"), Setup("order flow")
        self.legBuy, self.legSell = Leg(), Leg()
        self.obBuy2, self.obSell2 = (Setup("order block"), []), (Setup("order block"), [])   # rule 3.6: (scout, candidates)
        self.openL, self.openH = [], []   # rule 3d.2: swing lows / highs not taken yet: (price, bar)
        self.sweptLBar = self.sweptHBar = None
        self.voidSell = self.voidBuy = 0  # rule 3d.2: candles left in which the next new setup is liquidity
        self.bullBreakT = self.bearBreakT = None
        self.dbs = []   # (close_t, direction, open time of the extreme it broke): DBs, for rule 8.5c
        self.breaks = []   # (close_time, bullBreakT, bearBreakT) of this timeframe, for lower timeframes
        self._hi = 0
        self.htfBullT = self.htfBearT = None
        self.trends = []   # (close_time, structure trend) per candle, for the context filter
        self.taps = []     # (close_time, d, kind, entry, sl, target): zones price reached (setup entries), for the context filter
        self.pivH, self.pivL = [], []      # recent swing highs / lows (pivots): a zone's target is the nearest one past its entry (rulebook 9.3)

    # higher-timeframe value as Pine's request.security (no lookahead) sees it: the last HTF candle closed by now
    def _update_htf(self, close_t):
        if not self.htf_active:
            return
        hb = self.htf_breaks
        while self._hi < len(hb) and hb[self._hi][0] <= close_t:
            _, self.htfBullT, self.htfBearT = hb[self._hi]
            self._hi += 1

    def _check_htf(self, s, d):
        bt = self.htfBullT if d == 1 else self.htfBearT
        was = s.htfOk
        s.htfOk = (not self.htf_active) or (bt is not None and bt + self.htf_ms > s.startTime)
        if s.state == 4 and s.htfOk and not was:
            s.validNow = True

    def _try_enter(self, s):
        if s.htfOk:
            s.entryNow = True
        else:
            s.earlyEntryNow = True
        s.state = 0

    def _ob_bos(self, s, d, i, h, trendOk):
        rr = self.s.rr
        s.bosLvl, s.bosBar = s.moveHi, s.moveBar
        s.bosAt = i
        s.recLow, s.recBar = s.corrLow, s.corrBar
        s.moveHi, s.moveBar = h, i
        s.state = 3
        s._bosNow = True
        if trendOk:
            # the plan if the IDM is taken (same as at state 4), sent ahead of time
            inside = s.bot < s.recLow < s.top
            s.entry = s.recLow if inside else s.top
            s.sl = s.bot
            s.counter = self.st.trend != d
            s.tp = s.entry + (self.s.ct_rr if s.counter else rr) * (s.entry - s.sl)
            s.info = {"zone_hi": d * s.top if d == 1 else d * s.bot, "zone_lo": d * s.bot if d == 1 else d * s.top,
                      "ob_t": s.startTime, "bos": d * s.bosLvl, "idm": d * s.recLow, "idm_inside": inside,
                      "ct_x": self.st.ctX, "ext": self.st.extP}
            self._check_htf(s, d)
            s.watchNow = True

    def _step_ob(self, s, d, i, t, h, l, c, h1, l1, c1, l2, trendOk):
        s.validNow = s.entryNow = s.earlyEntryNow = s.watchNow = False
        s._bosNow = False
        if s.state >= 1 and s.strongLvl is not None and c > s.strongLvl:
            s.strong = True
        rr = self.s.rr
        if s.state >= 1 and (l if (self.s.ob_wick_kill and s.state <= 3) else c) < s.bot:
            s.state = 0
        elif s.state >= 1 and i - s.startBar > self.s.max_bars:
            s.state = 0
        elif s.state == 1 and (SUB_ORDER and h > s.moveHi and c > s.moveHi and self.s.ob_corr_sep == 2
                                and self._corrFirst(d, i) and l < self._obRef.get(d, l1)
                                and not (self.s.ob_strong and not s.strong)):
            # rule 3.14b (Dec 16, trader; bot feed): inside this candle price first pulled back past the last candle
            # (the correction), then broke and body-closed past the move's extreme: the BOS, its IDM that pullback
            # (seen on the 5m candles; Twelve Data Dec 16 15m 07:30: high 3,692.20 first, close 3,671.28 below 3,677.82)
            s.corrLow, s.corrBar = l, i
            self._ob_bos(s, d, i, h, trendOk)
        elif s.state == 1:
            newExt = h > s.moveHi
            if newExt:
                s.moveHi, s.moveBar = h, i
            # rule 3.14 (Dec 15): the candle that makes a new extreme of the move is not its correction
            # (Dec 14 15m 20:15: one candle made the low 3,682.26 and the 'IDM' 3,700.38: no pullback, no IDM)
            if newExt and self.s.ob_corr_sep == 1:
                pass
            # rule 1.1: inside candles are void, so the correction is a low below the last valid candle's low
            # (Dec 14 15m: 23:15 and 23:30 sat inside 23:00, so there was no correction, no BOS, no IDM)
            elif l < self._obRef.get(d, l1):
                s.state = 2
                s.corrLow, s.corrBar = l, i
                s._legOn = False
        elif s.state == 2:
            if c > s.moveHi and self.s.ob_strong and not s.strong and (MAIN_LATE or (getattr(s, "_info", False) and INFO_LATE)):
                # Dec 19 (wall scouts only): the BOS came before the move broke the previous high; it counts once the
                # move breaks it, before the IDM (1H Dec 17: BOS 04:30 close 3,661.20, strong level 3,670.65 broken 07:30)
                self._ob_bos(s, d, i, h, False)
                s._weakBos, s._bosNow = True, False
            elif c > s.moveHi and self.s.ob_strong and not s.strong:
                # Dec 15: the OB's move never broke the previous high / low: a weak high / low, only liquidity
                s.state = 0
            elif (c > s.moveHi and self.s.ob_corr_sep == 2 and s.corrBar == s.moveBar
                  and not (OB_CORR_PULL and self._CB[d][s.corrBar] < self._OB[d][s.corrBar])):
                # rule 3.14 (Dec 15): the 'correction' came from the candle that made the move's extreme: no real
                # pullback, so no IDM yet. The move goes on; the OB waits for a real pullback.
                s.state = 1
                s.moveHi, s.moveBar = h, i
            elif c > s.moveHi:
                self._ob_bos(s, d, i, h, trendOk)
            else:
                if h > s.moveHi:
                    s.moveHi, s.moveBar = h, i   # rule 3.5: a wick above is a sweep, the BOS needs a body past it
                if OB_IDM_LAST and l < self._obRef.get(d, l1):
                    # Dec 16 (trader, 15m 13:00 sell OB): the IDM is the recent high that created the BOS: a correction
                    # candle after the price moved on again starts a new correction leg (rule 1.3), e.g. 3,669.81 (15:30)
                    # -> 3,665.20 (17:00) -> 3,662.57 (18:15), BOS 18:30
                    if getattr(s, "_legOn", False):
                        s.corrLow, s.corrBar = l, i
                        s._legOn = False
                    elif l < s.corrLow:
                        s.corrLow, s.corrBar = l, i
                elif OB_IDM_LAST:
                    if h > self._obRefH.get(d, h1):
                        s._legOn = True
                elif l < s.corrLow:
                    s.corrLow, s.corrBar = l, i
        elif s.state == 3:
            pass
        if s.state == 3 and not s._bosNow:
            if h > s.moveHi:
                s.moveHi, s.moveBar = h, i
            if getattr(s, "_weakBos", False) and not s.strong and l < s.recLow and not getattr(s, "_info", False):
                s.state = 0   # MAIN_LATE: the IDM went before the move broke the strong level: only liquidity
            elif getattr(s, "_weakBos", False) and not s.strong:
                pass
            elif l < s.recLow:
                if trendOk:
                    s.state = 4
                    s.validNow = True
                    inside = s.bot < s.recLow < s.top
                    s.entry = s.recLow if inside else s.top
                    s.sl = s.bot
                    s.counter = self.st.trend != d
                    s.tp = s.entry + (self.s.ct_rr if s.counter else rr) * (s.entry - s.sl)
                    s.info = {"zone_hi": d * s.top if d == 1 else d * s.bot, "zone_lo": d * s.bot if d == 1 else d * s.top,
                              "ob_t": s.startTime, "bos": d * s.bosLvl, "idm": d * s.recLow, "idm_inside": inside,
                              "ct_x": self.st.ctX, "ext": self.st.extP}
                    self._check_htf(s, d)
                    if l <= s.entry:
                        self._try_enter(s)
                else:
                    s.state = 0
        elif s.state == 4:
            self._check_htf(s, d)
            if l <= s.entry:
                self._try_enter(s)
        # a new OB candle (rule 3 step 1), only when nothing else is tracked. Rule 3.0c: the body close past it
        # may come on the next candle or a little later, as long as no candle goes beyond the OB candle first
        if s.state != 0:
            s.pBar = None
        else:
            if self.s.ob_sweep_valid and d in self._obRef1:
                l2 = self._obRef1[d]   # Dec 15: the candle swept must be a valid (non-inside) one (Dec 10 20:00)
            if s.pBar is None and l1 < l2 and c1 >= l2:
                s.pTop, s.pBot, s.pBar, s.pTime, s.pMax = h1, l1, i - 1, t - self.tf_ms, h1
                s.pMaxBar, s.pCorr, s.pCorrBar = i - 1, None, None
            if s.pBar is not None:
                pc, pcb = s.pCorr, s.pCorrBar
                if h > s.pMax:
                    s.pMax, s.pMaxBar, s.pCorr, s.pCorrBar = h, i, None, None
                elif s.pCorr is None or l < s.pCorr:
                    s.pCorr, s.pCorrBar = l, i
                if c > s.pTop:
                    s.state = 1
                    s.top, s.bot = s.pTop, s.pBot
                    s.startBar, s.startTime = s.pBar, s.pTime
                    s.moveHi, s.moveBar = s.pMax, i
                    # rule 3.0d (Dec 15): the move (a wick past the OB candle) and its pullback came before the
                    # body close: keep them (15m 08:30 OB: move 08:45 3,700.98, pullback 09:15 3,691.93, BOS 10:15)
                    if (OB_LATE and s.pMaxBar < i and s.pCorr is not None and s.pCorrBar > s.pMaxBar
                            and s.pCorr < self._LB[d][s.pMaxBar] and (OB_LATE == 1 or (self.st.ctLocal and self.st._ctLocalDir == d))):
                        s.state = 2
                        s.moveBar = s.pMaxBar
                        s.corrLow, s.corrBar = s.pCorr, s.pCorrBar
                    s.pBar = None
                    # the previous high (buy space) before the OB candle: the nearest candle with a higher high than both neighbours
                    HB = self._HB[d]
                    s.strongLvl, s.strong = None, False
                    for j in range(s.startBar - 1, max(0, s.startBar - 40), -1):
                        if HB[j] > HB[j - 1] and HB[j] >= HB[j + 1]:
                            s.strongLvl = HB[j]
                            break
                    if s.strongLvl is None or c > s.strongLvl:
                        s.strong = True
                elif l < s.pBot or i - s.pBar >= (OB_WAIT_CT if (self.st.ctLocal and self.st._ctLocalDir == d) else OB_WAIT):
                    s.pBar = None

    def _step_candidate(self, m, cand, d, waiting, a):
        """Rule 3.6 (Dec 14 2026): while an OB waits for its BOS / IDM (states 1-3), newer OB candles are followed too.
        Once a newer one's move has body-closed past the old move's extreme (rule 3.1) and made its own BOS, it
        replaces the old one, which is stale. If several make the BOS on the same candle, the newest wins: it is the
        candle the move came from."""
        scout, cands = getattr(self, cand)
        # only an OB that is stale: price already ran past where its 1:3 target would be, without its IDM
        stale = m.moveHi is not None and m.moveHi - m.top >= self.s.stale_r * (m.top - m.bot)
        if not (waiting and 1 <= m.state <= 3 and (stale or self.s.stale_r == 0)):
            setattr(self, cand, (Setup("order block"), []))
            return
        for c in cands:
            self._step_ob(c, d, *a)
            if c.state >= 1 and a[4] > c.prevHigh:   # a[4] = this close (buy space)
                c.pullOk = True
        self._step_ob(scout, d, *a)
        if scout.state >= 1:
            scout.prevHigh, scout.pullOk = m.moveHi, False   # the old move's extreme when the new OB started
            cands.append(scout)
            scout = Setup("order block")
        cands = [c for c in cands if 1 <= c.state <= 3][-6:]   # dead ones and ones valid without the break (fake) go
        # rule 3d.2: an OB whose break comes on a candle that takes older liquidity is itself liquidity
        sw = self.nowL if d == -1 else self.nowH
        for c in cands:
            if c.state == 3 and c.bosBar is not None and sw is not None and sw < c.startBar and c.recBar is not None:
                if getattr(c, "_bosI", None) is None:
                    c.state = 0
        for c in cands:
            if c.state == 3 and getattr(c, "_bosI", None) is None:
                c._bosI = a[0]
        cands = [c for c in cands if 1 <= c.state <= 3]
        won = [c for c in cands if c.state == 3 and c.pullOk]
        if won:
            w = max(won, key=lambda c: c.startBar)
            setattr(self, "obBuy" if d == 1 else "obSell", w)
            cands = [c for c in cands if c.startBar > w.startBar]
            for c in cands:
                c.prevHigh, c.pullOk = w.moveHi, False
        setattr(self, cand, (scout, cands))

    def _sweeps(self, i, h, l, pH, pL, P):
        """Rule 3d.2 (Dec 14 2026): price taking out an older swing low (sell-side liquidity) makes the nearest
        sell setup liquidity for the bounce: it is not traded. Buy-side liquidity is the mirror."""
        if pL is not None:
            self.openL.append((pL, i - P))
        if pH is not None:
            self.openH.append((pH, i - P))
        bl = [b for p, b in self.openL if p > l]
        bh = [b for p, b in self.openH if p < h]
        self.openL = [x for x in self.openL if x[0] <= l][-60:]
        self.openH = [x for x in self.openH if x[0] >= h][-60:]
        if bl:
            self.voidSell, self.sweptLBar = 3, min(bl)
            self.nowL = min(bl)
        if bh:
            self.voidBuy, self.sweptHBar = 3, min(bh)
            self.nowH = min(bh)

    def _swept(self, d, x):
        """Dec 15: the OB candle took liquidity: its high (sell) / low (buy) went past a swing high / low of the 48 candles before it."""
        LB = self._LB[d]
        j0 = x.startBar
        if self.s.sweep_prev and j0 >= 2 and LB[j0 - 1] < LB[j0 - 2] and x.bot < LB[j0 - 1]:
            return True   # the high right before the OB candle (a swing whose right side is the OB candle itself)
        return any(LB[j] < LB[j - 1] and LB[j] <= LB[j + 1] and x.bot < LB[j] for j in range(max(1, j0 - 47), j0 - 1))

    def _c_fills_fvg(self, d, s):
        """Nov 11 (trader): the order flow's C high (sell) / low (buy) was made by the raise that filled an FVG the A -> B
        move left: the IDM it sits on was only formed by the FVG fill, so price can leave from there for the lows below.
        OF_FVG_FILL 1: C reached into the gap; 2: C filled it completely."""
        LB, HB = self._LB[d], self._HB[d]
        n = self._i
        ia = next((j for j in range(n, max(0, n - 300), -1) if LB[j] == s.bot), None)
        ic = next((j for j in range(n, max(0, n - 300), -1) if abs(LB[j] - s.sl) < 1e-6), None)
        if ia is None or ic is None or ic <= ia + 2:
            return False
        ib = max(range(ia, ic), key=lambda j: HB[j])
        fvg = OF_FVG_FILL == 9 or any(k + 1 <= n and LB[k + 1] > HB[k - 1] and s.sl <= (HB[k - 1] if OF_FVG_FILL == 2 else LB[k + 1])
                                      for k in range(ia + 1, ib))
        if not fvg:
            return False
        if OF_EXT:
            # Nov 11 (trader): the A -> B move first took an earlier low (sell) / high (buy): external liquidity, made
            # before A and untaken until this move. Then the raise to C only fills the FVG, and price goes on to the lows below.
            bh = HB[ib]
            if not any(HB[j] > HB[j - 1] and HB[j] >= HB[j + 1] and HB[j] < bh and max(HB[j + 1:ia + 1]) < HB[j]
                       for j in range(max(1, ia - 200), ia)):
                return False
        if not OF_WEAK:
            return True
        # Nov 11 (trader): the liquidity beyond B is weak: lows (sell) / highs (buy) that never created a break of the
        # previous high / low have no strength, so price is drawn to them. Swings: 3 candles. Untaken = price has not
        # traded past them since. Weak = the move from the swing never went past the swing before it.
        bh = HB[ib]
        sw = [j for j in range(max(2, n - 400), ic) if HB[j] > HB[j - 1] and HB[j] >= HB[j + 1]]
        lo = [j for j in range(max(2, n - 400), ic) if LB[j] < LB[j - 1] and LB[j] <= LB[j + 1]]
        weak, strong = [], []
        for j in sw:
            if HB[j] <= bh or max(HB[j + 1:n + 1]) >= HB[j]:
                continue
            p = next((q for q in reversed(lo) if q < j), None)
            if p is None:
                continue
            # strong only if it is the recent low that created the break of the high before it (rule 1.3): the last
            # swing before that break. Earlier lows, or lows whose move never broke that high, are weak.
            k = next((q for q in range(j + 1, n + 1) if LB[q] < LB[p]), None)
            sw2 = [q for q in range(j, (k or j) ) if q >= 1 and q + 1 <= n and HB[q] > HB[q - 1] and HB[q] >= HB[q + 1]]
            (strong if k is not None and sw2 and sw2[-1] == j else weak).append(j)
        if OF_WEAK == 1:   # any untaken weak swing beyond B
            return bool(weak)
        near = min(weak + strong, key=lambda j: HB[j], default=None)   # OF_WEAK 2: the nearest untaken swing beyond B is weak
        return near is not None and near in weak

    def _of_from_ob(self, d, s):
        """Rule 3.9, light form (Pine): the order flow's A candle is an OB candle (it took the previous candle's high (sell) /
        low (buy), closed back, and a body closed past it within 3 candles) that also swept a swing of the 48 candles before it."""
        LB, HB, CB = self._LB[d], self._HB[d], self._CB[d]
        ia = next((j for j in range(s.startBar, max(1, s.startBar - 200), -1) if LB[j] == s.bot), None)
        if ia is None or ia < 2 or ia + 1 >= len(CB):
            return False
        if not (LB[ia] < LB[ia - 1] and CB[ia] >= LB[ia - 1]):
            return False
        if not any(CB[k] > HB[ia] for k in range(ia + 1, min(len(CB), ia + 4))):
            return False
        if not any(LB[j] < LB[j - 1] and LB[j] <= LB[j + 1] and LB[ia] < LB[j] for j in range(max(1, ia - 47), ia - 1)):
            return False
        # the OB's IDM (its first correction's extreme before the BOS) must be this order flow's C
        n = len(CB) - 1
        kc = next((k for k in range(ia + 2, n + 1) if LB[k] < LB[k - 1]), None)
        if kc is None or kc >= n or abs(min(LB[kc:n]) - s.sl) > 1e-6:
            return False
        if self.s.ob_strong:
            # strong high (rule 3.12): a body close past the previous high (buy space) before the OB candle, by the break of B
            prev = next((HB[j] for j in range(ia - 1, max(1, ia - 40), -1) if HB[j] > HB[j - 1] and HB[j] >= HB[j + 1]), None)
            if prev is not None and not any(CB[k] > prev for k in range(ia + 1, len(CB))):
                return False
        return True

    def _allOB(self, d):
        if self.s.ob_multi:
            return self.obs[d]
        return [self.obBuy if d == 1 else self.obSell]

    def _void(self, d):
        """Void the nearest setup of direction d that is valid now (state 4), or the next one to become valid."""
        # only liquidity from before the setup started counts (an order flow's own B is not outside liquidity)
        sb = self.sweptHBar if d == 1 else self.sweptLBar
        sts = [s for s in self._allOB(d) + [self.ofBuy if d == 1 else self.ofSell] if s.state == 4 and sb < s.startBar
               and not (REFINED_OF and getattr(s, "_refined", False))]   # a refined order flow is the entry, not liquidity
        if not sts:
            return False
        s = max(sts, key=lambda x: x.entry)   # buy space: the highest entry is the nearest to price
        s.state = 0
        s.validNow = s.entryNow = s.earlyEntryNow = False
        return True

    def _of_forming(self, s, d, i, h, l, c, trendOk):
        """Order flow still forming (state 1): kill it, sweep B, or validate it on a body close past B."""
        rr = self.s.rr
        if l < s.bot or i - s.startBar > self.s.max_bars:
            s.state = 0
            return
        if l < s.corrLow:
            s.corrLow, s.corrBar = l, i
        if l < s.mLow:
            s.pullOk = True
        if c <= s.brk and h > s.brk:
            s.brk = h   # rule 3b.4: a wick swept B: the body must now close past that wick
        elif c > s.brk:
            if OF_C_OB and self._c_is_ob(s, d, i):
                s.state = 0   # rule 3.15: C is an OB candle: that is the OB, not an order flow (Dec 10 21:30)
            elif trendOk and s.pullOk:
                s.state = 4
                s.validNow = True
                # rule 3b.9 (Dec 15): the trade starts on the candle that body-closes past B, from its close
                s.entry = c if OF_ENTRY_BREAK else s.top
                s.sl = s.corrLow
                s.counter = self.st.trend != d
                s.tp = s.entry + (self.s.ct_rr if s.counter else rr) * (s.entry - s.sl)
                s.info = {"a": d * s.bot, "b": d * s.top, "c": d * s.corrLow, "of_t": s.startTime,
                          "ct_x": self.st.ctX, "ext": self.st.extP, "at_break": OF_ENTRY_BREAK == 1}
                self._check_htf(s, d)
                if OF_ENTRY_BREAK == 1:
                    self._try_enter(s)
            else:
                s.state = 0

    def _c_ob_zone(self, d, j, i):
        """The OF's C candle j (buy space: its low) is an OB candle: it took the previous candle's low, closed back above it,
        and a body closed above its high within 3 candles. Returns the OB's entry edge (its high), else None."""
        LB, HB, CB = self._LB[d], self._HB[d], self._CB[d]
        if j is None or j < 1 or j >= i:
            return None
        if not (LB[j] < LB[j - 1] and CB[j] >= LB[j - 1]):
            return None
        if not any(CB[k] > HB[j] for k in range(j + 1, min(i, j + 3) + 1)):
            return None
        return HB[j]

    def _nextSwing(self, g, i, c, n=GUARD_TGT_LEN, back=400):
        """Rule 8.7b: the counter's target, the nearest untaken swing high (buy space) above c: a high with n candles
        lower each side, not traded past since."""
        HB = self._HB[g]
        best, run_max = None, float("-inf")
        for j in range(i - 1, max(n, i - back) - 1, -1):
            if j + n <= i and HB[j] > c and HB[j] > run_max and HB[j] == max(HB[j - n:j + n + 1]):
                if best is None or HB[j] < best:
                    best = HB[j]
            run_max = max(run_max, HB[j])
        return best

    def _corrFirst(self, d, i):
        """From the 5m candles: did this candle's pullback (high for a sell move, low for a buy move) come before its
        extreme? None of the 5m data -> False."""
        hf = self._HF[i] if i < len(self._HF) else None
        if hf is None:
            return False
        return hf if d == -1 else not hf

    def _guardEnd(self, g, t):
        self.ctGuard.pop(g, None)
        for sp in reversed(self.guardSpans):
            if sp[2] == g and sp[1] is None:
                sp[1] = t
                break

    def _c_is_ob(self, s, d, i):
        """Rule 3.15 (Dec 15): the order flow's C candle took the previous candle's low (buy space), closed back above it,
        and a body closed above its high within OB_WAIT candles: an OB candle."""
        LB, HB, CB = self._LB[d], self._HB[d], self._CB[d]
        j = next((k for k in range(i, max(1, s.startBar), -1) if LB[k] == s.corrLow), None)
        if j is None or j < 1:
            return False
        if not (LB[j] < LB[j - 1] and CB[j] >= LB[j - 1]):
            return False
        return any(CB[k] > HB[j] for k in range(j + 1, min(i, j + OF_C_OB) + 1))

    def _step_of(self, s, d, i, t, h, l, c, g, trendOk):
        s.validNow = s.entryNow = s.earlyEntryNow = False
        if s.state == 1:
            self._of_forming(s, d, i, h, l, c, trendOk)
        elif s.state == 4:
            if i - s.startBar > self.s.max_bars:
                s.state = 0
            else:
                self._check_htf(s, d)
                if l <= s.entry:
                    self._try_enter(s)
        # a new A -> B (rule 3b): an up-move from a low (A) made a high (B), then a correction candle started
        # the pullback. Rule 3b.1: a forming one (state 1) is kept; after the main one is broken (state 4) the new one takes over.
        # Dec 11: a forming one whose B was only swept by wicks is replaced by a newer A -> B with its B past the old B
        # (the present order flow); newer ones with B below the old B are internal and ignored.
        # Refined order flow (trader, Dec 16, Nov 19 15m): once price has pulled back into the forming order flow (its C),
        # a newer A -> B made after that pullback, inside it, is the entry and the bigger one is dropped.
        refined = (REFINED_OF and s.state == 1 and s.corrBar is not None and g.rBBar is not None and g.rBBar > s.corrBar
                   and g.rA > s.corrLow and (REFINED_OF == 1 or (s.top - s.corrLow) >= 0.5 * (s.top - s.bot)))
        if g.reg and (s.state in (0, 4) or (s.state == 1 and g.rB > s.top) or refined):
            s._refined = bool(refined)
            s.state = 1
            s.top, s.bot = g.rB, g.rA
            s.brk = g.rB
            s.startBar, s.startTime = g.rBBar, g.rBTime
            s.corrLow, s.corrBar = g.rC, i
            s.mLow = g.rBLow
            s.pullOk = g.rC < g.rBLow
            # rule 3b.8 (Dec 14): if the candle that makes C also closes past B, one candle made both the pullback and
            # the break: there is no order flow. A wick past B on that candle is only a sweep (rule 3b.4).
            if c > s.brk:
                s.state = 0
            else:
                self._of_forming(s, d, i, h, l, c, trendOk)

    def run(self, candles):
        """Replays all candles. Returns the list of events."""
        P = self.s.piv_len
        events = []
        H = [k.h for k in candles]
        L = [k.l for k in candles]
        self._HB = {1: H, -1: [-x for x in L]}
        self._LB = {1: L, -1: [-x for x in H]}
        self._CB = {1: [k.c for k in candles], -1: [-k.c for k in candles]}
        self._OB = {1: [k.o for k in candles], -1: [-k.o for k in candles]}
        self._HF = [getattr(k, "hf", None) for k in candles]   # rule 3.14b: high made before low inside the candle (from 5m)
        self.ctLocalSpans = []
        self.ctGuard = {}
        self.pendOF = {}
        self.extOB = {}
        self.guardTgt = {}          # rule 8.7b: d -> [extreme OB stop side (buy space), FVG fill level (buy space), since]
        self.readyOB = []
        self.obsInfo = []     # Dec 19: every other OB at its BOS (wall scouts): shown, not blocking (12 weeks: blocking with them -7 to -9R)
        self.obsFormed = []   # rule 9.7: (close_t, d, low, high) of every OB when its BOS is made
        self.guardSpans = []     # rule 8.7: [from, to, g, ctX, close, level]   # rule 8.6b: [from, to, dir] while a local counter-trade confirmation stands
        for i, k in enumerate(candles):
            self._i = i
            close_t = k.t + self.tf_ms
            st = self.st
            st.step(i, k.h, k.l, k.c)
            sp = self.ctLocalSpans
            if st.ctLocal and not (sp and sp[-1][1] is None and sp[-1][2] == st._ctLocalDir):
                if sp and sp[-1][1] is None:
                    sp[-1][1] = close_t
                sp.append([close_t, None, st._ctLocalDir])
            elif not st.ctLocal and sp and sp[-1][1] is None:
                sp[-1][1] = close_t
            # higher-timeframe break times (this timeframe's own, for lower timeframes to read)
            if ((st.dbNow or st.dfNow) and st.trend == 1) or (st.ctNow and st.ctDir == 1):
                self.bullBreakT = k.t
            if ((st.dbNow or st.dfNow) and st.trend == -1) or (st.ctNow and st.ctDir == -1):
                self.bearBreakT = k.t
            self.breaks.append((close_t, self.bullBreakT, self.bearBreakT))
            if st.dbNow and st.dbFromBar is not None and 0 <= st.dbFromBar < len(candles):
                self.dbs.append((close_t, st.trend, candles[st.dbFromBar].t))
            self.trends.append((close_t, st.trend))
            self._update_htf(close_t)
            # pivots (ta.pivothigh / ta.pivotlow with pivLen candles each side)
            pH = pL = None
            if i >= 2 * P:
                cidx = i - P
                win_h = H[i - 2 * P:i + 1]
                win_l = L[i - 2 * P:i + 1]
                if H[cidx] == max(win_h) and all(x < H[cidx] for x in H[i - 2 * P:cidx]):
                    pH = H[cidx]
                if L[cidx] == min(win_l) and all(x > L[cidx] for x in L[i - 2 * P:cidx]):
                    pL = L[cidx]
            SP = self.s.sweep_piv
            sH = sL = None
            if SP and i >= 2 * SP:
                cj = i - SP
                if H[cj] == max(H[i - 2 * SP:i + 1]) and all(x < H[cj] for x in H[i - 2 * SP:cj]):
                    sH = H[cj]
                if L[cj] == min(L[i - 2 * SP:i + 1]) and all(x > L[cj] for x in L[i - 2 * SP:cj]):
                    sL = L[cj]
            if pH is not None:
                self.pivH = (self.pivH + [pH])[-60:]
            if pL is not None:
                self.pivL = (self.pivL + [pL])[-60:]
            if i <= 2:
                continue
            ct = self.s.use_counter
            # rule 8.7 (Dec 15/16): after a counter confirmation of direction g, no setups the other way until a body
            # closes past the low (buy) / high (sell) of the move that made the counter's BOS: the trend only returns to
            # the main one when that low breaks (Dec 16: not when the nearest counter OB breaks)
            G = self.ctGuard
            if st.dbNow or st.dfNow:
                for gg in list(G):
                    self._guardEnd(gg, close_t)
            if CT_GUARD and st.ctNow and st.ctDir:
                g = st.ctDir
                lv = st._ctLow if (st.ctLocal and st._ctLocalDir == g and st._ctLow is not None) else (
                    (st.ctCorr if g == 1 else -st.ctCorr) if getattr(st, "ctCorr", None) is not None else None)
                for gg in list(G):
                    self._guardEnd(gg, close_t)
                if lv is not None:
                    G[g] = [lv, i]
                    self.guardTgt[g] = [self._nextSwing(g, i, self._CB[g][i]), False]
                    if GUARD_LOCAL == 0 or (st.ctLocal and st._ctLocalDir == g):
                        self.guardSpans.append([close_t, None, g, st.ctX, k.c, lv])
            for g in list(G):
                lv, since = G[g]
                for x in (self._allOB(g) + self.shadow.get(g, [])) if GUARD_OB_RAISE else []:
                    if x.state >= 3 and x.bosBar is not None and x.bosBar >= since and x.startBar >= since - 8 and x.bot > lv:
                        lv = x.bot
                G[g][0] = lv
                if self.guardSpans and self.guardSpans[-1][2] == g:
                    self.guardSpans[-1][5] = lv
                if self._LB[g][i] < lv:   # Dec 16 (trader): a body or a wick past that low ends it
                    self._guardEnd(g, close_t)
                    continue
                # rule 8.7b (Dec 16, trader): price filled the FVG of the extreme OB on the other side (the stale OB a
                # newer one took over from) while that OB held: the other side is in control again, the counter is over
                # (only once the counter took its target: the next high (buy) / low (sell) when it was confirmed; the
                # zones before that are its liquidity and fail, Dec 15: the 19:15 sell zone)
                if GUARD_EXT_FVG:
                    lb = self._LB[-g][i]
                    tg = self.guardTgt.get(g)
                    if tg and not tg[1] and (tg[0] is None or self._HB[g][i] > tg[0]):
                        tg[1] = True
                    lst = [ex for ex in self.extOB.get(-g, []) if lb >= ex[0]]
                    self.extOB[-g] = lst
                    if tg and tg[1] and any(lb <= ex[1] for ex in lst):
                        if DEBUG_EXT: print('ext release', g, i)
                        self._guardEnd(g, close_t)
                        self.extOB[-g] = [ex for ex in lst if lb > ex[1]]
            # rule 8.6: a higher-low counter confirmation keeps counter setups allowed until it ends (Dec 15)
            buyOk = (not self.s.with_trend_only) or st.trend == 1 or (ct and (st.ctDir == 1 or (st.ctLocal and st._ctLocalDir == 1)))
            sellOk = (not self.s.with_trend_only) or st.trend == -1 or (ct and (st.ctDir == -1 or (st.ctLocal and st._ctLocalDir == -1)))
            if CT_GUARD == 1 and 1 in G:
                sellOk = False
            if CT_GUARD == 1 and -1 in G:
                buyOk = False
            if ct and st.ctNow:
                events.append(Event(k.t, close_t, "counter-trade", "confirmed", st.ctDir, st.ctX, None, None, True))
            if st.dbNow:
                for x in self._allOB(st.trend):
                    if 1 <= x.state <= 3 and x.startBar < st.dbFromBar:
                        x.state = 0
            c0, c1, c2 = candles[i], candles[i - 1], candles[i - 2]
            hiN = max(H[max(0, i - P + 1):i + 1])
            loN = min(L[max(0, i - P + 1):i + 1])
            pBar = i - P
            self.nowL = self.nowH = None
            if self.s.sweep_piv:
                self._sweeps(i, k.h, k.l, sH, sL, SP)
            self._obRef1 = self._obRef
            self._obRef = {}
            self._obRefH = {}
            if self.s.ob_inside_void:
                mH, mL = getattr(self, "obMH", None), getattr(self, "obML", None)
                if mH is not None:
                    self._obRef = {1: mL, -1: -mH}
                    self._obRefH = {1: mH, -1: -mL}
                if mH is None or not (k.h <= mH and k.l >= mL):
                    self.obMH, self.obML = k.h, k.l
            argsB = (i, k.t, c0.h, c0.l, c0.c, c1.h, c1.l, c1.c, c2.l, buyOk)
            argsS = (i, k.t, -c0.l, -c0.h, -c0.c, -c1.l, -c1.h, -c1.c, -c2.h, sellOk)
            if self.s.ob_multi:
                for d, a in ((1, argsB), (-1, argsS)):
                    cl = a[4]
                    lst = [x for x in self.obs[d] if x.state != 0]
                    fresh = []
                    for x in lst:
                        was = x.state
                        self._step_ob(x, d, *a)
                        if was == 2 and x.state >= 3:
                            fresh.append(x)
                        # rule 3.1: an OB that started inside another OB's move is internal (fake) until its own move
                        # body-closes past that move's extreme
                        if x.prevHigh is not None and cl > x.prevHigh:
                            x.pullOk = True
                        if x.state >= 3 and not x.pullOk:
                            x.state = 0
                            x.watchNow = x.validNow = x.entryNow = x.earlyEntryNow = False
                        if x.state == 3 and all(v[0] != x.recLow for v in self.obIdm[d]):
                            if self.s.of_ob_idm != 4 or self._swept(d, x):
                                self.obIdm[d] = (self.obIdm[d] + [(x.recLow, x.bot, x.top)])[-20:]
                    # Dec 14 13:30: OBs 06:30, 08:00, 11:30, 12:30 all broke on one candle. The OB is the one whose move
                    # made the low that broke (deepest BOS), the newest of those; the others are its IDM / liquidity
                    fresh = [x for x in fresh if x.state >= 3]
                    if self.s.ob_cluster and len(fresh) > 1:
                        deep = max(x.bosLvl for x in fresh)
                        keep = max((x for x in fresh if x.bosLvl == deep), key=lambda x: x.startBar)
                        for x in fresh:
                            if x is not keep:
                                x.state = 0
                                x.watchNow = x.validNow = x.entryNow = x.earlyEntryNow = False
                    sc = self.obScout[d]
                    self._step_ob(sc, d, *a)
                    if sc.state >= 1:
                        live = [x.moveHi for x in lst if 1 <= x.state <= 3]
                        sc.prevHigh = max(live) if live else None
                        sc.pullOk = not live
                        lst.append(sc)
                        self.obScout[d] = Setup("order block")
                    self.obs[d] = lst[-8:]
            for m, cand, d, a in (() if self.s.ob_multi else ((self.obBuy, "obBuy2", 1, argsB), (self.obSell, "obSell2", -1, argsS))):
                waiting = 1 <= m.state <= 3
                self._step_ob(m, d, *a)
                if self.s.ob_takeover:
                    self._step_candidate(m, cand, d, waiting, a)
            if INFO_OB:   # Dec 19 (trader, 1H chart): the OB at the Dec 16 23:30 low was missed while the main OB followed a later one
                for d, a in ((1, argsB), (-1, argsS)):
                    lst = self.infoOB[d]
                    for x in lst:
                        self._step_ob(x, d, *a[:-1], False)
                    sc = self.infoScout[d]
                    sc._info = True
                    self._step_ob(sc, d, *a[:-1], False)
                    if sc.state >= 1:
                        lst.append(sc)
                        self.infoScout[d] = Setup("order block")
                    for x in lst:
                        weak = getattr(x, "_weakBos", False)
                        if x.state == 3 and ((x._bosNow and not weak) or (weak and x.strong)):
                            x._weakBos = False
                            self.obsInfo.append((close_t, d, min(d * x.top, d * x.bot), max(d * x.top, d * x.bot)))
                    self.infoOB[d] = [x for x in lst if 1 <= x.state <= 3][-8:]
            if self.s.of_ob_idm and not self.s.ob_multi:
                for d, a in ((1, argsB), (-1, argsS)):
                    lst = self.shadow[d]
                    for x in lst:
                        self._step_ob(x, d, *a[:-1], True)
                    sc = self.shadowScout[d]
                    self._step_ob(sc, d, *a[:-1], True)
                    if sc.state >= 1:
                        lst.append(sc)
                        self.shadowScout[d] = Setup("order block")
                    self.shadow[d] = [x for x in lst if 1 <= x.state <= 3][-12:]
                    m = self.obBuy if d == 1 else self.obSell
                    if m.state == 0:
                        m._took = False
                    stale = m.moveHi is not None and m.top is not None and m.moveHi - m.top >= self.s.stale_r * (m.top - m.bot)
                    took = self.s.ob_shadow_take >= 3 and getattr(m, "_took", False)
                    TOOK_BEYOND = self.s.took_beyond if self.s.took_beyond >= 0 else globals()["TOOK_BEYOND"]
                    if (self.s.ob_shadow_take and 1 <= m.state <= 3 and (not took or TOOK_BEYOND)
                            and (not TAKE_AFTER_BOS or (m.state == 3 and getattr(m, "bosAt", i) < i))
                            and (self.s.ob_shadow_take < 4 or stale or (CT_LOCAL_EX and self.st.ctLocal and self.st._ctLocalDir == d)) and (self.s.ob_shadow_take != 5 or self.tf_ms <= 15 * 60000)):
                        # Dec 15: a newer strong OB nearer to price that made its BOS replaces the one still waiting
                        # (Dec 14 15m: the 08:00 sell OB took over from the 05:45 one, whose IDM was never taken)
                        # TOOK_BEYOND 2: the newer OB's move counts at any time, also after its BOS (Dec 16 15m 10:45 sell OB:
                        # BOS 13:30, past the 03:00 OB's move low 3,668 at 14:00)
                        beyond = lambda x: (TOOK_BEYOND and (x.moveHi if TOOK_BEYOND == 2 else x.bosLvl) is not None
                                            and (x.moveHi if TOOK_BEYOND == 2 else x.bosLvl) > max(self._HB[d][m.startBar:x.startBar + 1]))
                        madeIdm = lambda x: TOOK_BEYOND and m.recLow is not None and abs(x.bot - m.recLow) < 1e-9 and beyond(x)
                        cand = [x for x in self.shadow[d] if x.state == 3 and x.startBar > m.startBar and (x.bot >= m.top or madeIdm(x))
                                and (x.strong or not self.s.ob_strong) and x.recLow is not None
                                and (not TAKE_AFTER_BOS or getattr(x, "bosAt", -1) > getattr(m, "bosAt", 10 ** 9))]
                        if took:
                            # rule 3.1 / 3.13 (Dec 16, trader): an OB that took over keeps priority over internal OBs, but
                            # not over a newer OB whose own move went past its move's low (sell) / high (buy) before the
                            # newer OB's BOS: that one is a real OB (Dec 16 15m 06:30 sell OB past the 03:00 one's 3,686)
                            cand = [x for x in cand if beyond(x)]
                        if self.s.ob_shadow_take >= 2:
                            # the outermost: an OB inside another candidate's move is internal to it
                            cand = [x for x in cand if not any(y is not x and y.startBar < x.startBar for y in cand)]
                        for x in (cand if self.s.ob_shadow_take >= 2 else reversed(cand)):
                            if (x.state == 3 and x.startBar > m.startBar and (x.bot >= m.top or madeIdm(x))
                                    and (x.strong or not self.s.ob_strong) and x.recLow is not None):
                                if GUARD_EXT_FVG and m.startBar is not None:
                                    HBd, LBd, lvx = self._HB[d], self._LB[d], None
                                    for kk in range(m.startBar + 2, min(x.startBar, i) + 1):
                                        if HBd[kk - 2] < LBd[kk] and HBd[kk - 2] < x.bot and (lvx is None or HBd[kk - 2] > lvx):
                                            lvx = HBd[kk - 2]
                                    if lvx is not None:
                                        self.extOB[d] = (self.extOB.get(d, []) + [[m.bot, lvx, i]])[-6:]
                                        if DEBUG_EXT: print('ext set', d, i, m.startBar, x.startBar, -m.bot if d < 0 else m.bot, -lvx if d < 0 else lvx)
                                m.__dict__.update(__import__('copy').deepcopy(x.__dict__))
                                m._took = True
                                self.shadow[d].remove(x)
                                break
                    for x in self.shadow[d]:
                        if x.state == 3 and all(v[0] != x.recLow for v in self.obIdm[d]):
                            if self.s.of_ob_idm != 4 or self._swept(d, x):
                                self.obIdm[d] = (self.obIdm[d] + [(x.recLow, x.bot, x.top)])[-20:]
            self.legBuy.step(i, k.t, c0.h, c0.l)
            self.legSell.step(i, k.t, -c0.l, -c0.h)
            self._step_of(self.ofBuy, 1, i, k.t, c0.h, c0.l, c0.c, self.legBuy, buyOk)
            self._step_of(self.ofSell, -1, i, k.t, -c0.l, -c0.h, -c0.c, self.legSell, sellOk)
            if self.s.of_ob_idm:
                # rule 3.9 (Dec 15): the order flow's C is the IDM of an OB (the recent high / low that created the
                # OB's BOS): price is meant to take it on its way into the OB, so it is liquidity, not an entry
                for s, d in ((self.ofBuy, 1), (self.ofSell, -1)):
                    live = s.state == 4 or s.validNow or s.entryNow or s.earlyEntryNow
                    if live and self.s.of_ob_idm == 5 and self._of_from_ob(d, s):
                        s.state = 0
                        s.validNow = s.entryNow = s.earlyEntryNow = False
                        continue
                    ctl = CT_LOCAL_EX and self.st.ctLocal and self.st._ctLocalDir == d   # rule 8.6d: not liquidity after a counter confirmation
                    if live and not ctl and s.sl is not None and OF_FVG_FILL and self._c_fills_fvg(d, s):
                        s.info = dict(s.info or {}, fvg_chain=True)   # not held under the zone above either (rule 3.16)
                        continue   # Nov 11 (trader): C is the raise that filled the move's FVG, not liquidity
                    if live and not ctl and s.sl is not None and self.s.of_ob_idm != 5 and any(abs(s.sl - v) < 1e-6 and (self.s.of_ob_idm == 1 or (self.s.of_ob_idm == 2 and bo <= v <= tp)
                                                                     or (self.s.of_ob_idm >= 3 and abs(s.bot - bo) < 1e-6)) for v, bo, tp in self.obIdm[d]):
                        s.state = 0
                        s.validNow = s.entryNow = s.earlyEntryNow = False
            if self.s.sweep_piv:
                # a sweep that flips structure (DF) is the real turn, not a liquidity grab: nothing is voided
                # (Dec 10 15m: the sell order flow 3,730.51 broke the low with the DF and was the zone in charge)
                if st.dfNow:
                    self.voidSell = self.voidBuy = 0
                if self.voidSell > 0:
                    self.voidSell = 0 if self._void(-1) else self.voidSell - 1
                if self.voidBuy > 0:
                    self.voidBuy = 0 if self._void(1) else self.voidBuy - 1
            for d in (1, -1):
                pf = self.pendOF.get(d)
                if pf:
                    lo = k.l if d == 1 else -k.h
                    if lo <= pf[1]:
                        self.pendOF[d] = None
                    elif lo <= pf[0]:
                        ob = self._c_ob_zone(d, pf[2], i) if WALL_C_OB else None
                        if ob:
                            # rule 3.15 (Dec 15): C is an OB candle: the zone is that OB (Dec 10 21:30), not an order flow
                            self.taps.append((close_t, d, "order block", d * ob, d * pf[1], self._target(d, d * ob)))
                        else:
                            self.taps.append((close_t, d, "order flow", d * pf[0], d * pf[1], self._target(d, d * pf[0])))
                        self.pendOF[d] = None
            for x, d in [(x, 1) for x in self._allOB(1)] + [(x, -1) for x in self._allOB(-1)]:
                if x.validNow:
                    self.readyOB.append((close_t, d, "order block", d * x.entry, d * x.sl, self._target(d, d * x.entry), True))   # rule 8.5: an OB with its IDM taken stands as a wall
            for s, d in [(x, 1) for x in self._allOB(1)] + [(x, -1) for x in self._allOB(-1)] + [(self.ofBuy, 1), (self.ofSell, -1)]:
                if s.kind == "order block" and getattr(s, "_bosNow", False) and s.state == 3:
                    self.obsFormed.append((close_t, d, min(d * s.top, d * s.bot), max(d * s.top, d * s.bot)))
                if s.kind == "order block" and s.watchNow and s.state == 3:
                    events.append(Event(k.t, close_t, s.kind, "watch", d, d * s.entry, d * s.sl, d * s.tp, s.counter, dict(s.info or {}, htfOk=s.htfOk)))
                if s.entryNow:
                    if s.kind == "order flow" and OF_ENTRY_BREAK:
                        self.pendOF[d] = (s.top, s.sl, s.corrBar, s.startBar)   # rule 3b.9: a zone only once price trades back to B
                    else:
                        self.taps.append((close_t, d, s.kind, d * s.entry, d * s.sl, self._target(d, d * s.entry)))
                    events.append(Event(k.t, close_t, s.kind, "entry", d, d * s.entry, d * s.sl, d * s.tp, s.counter, dict(s.info or {}, htfOk=s.htfOk)))
                elif s.earlyEntryNow:
                    events.append(Event(k.t, close_t, s.kind, "early entry", d, d * s.entry, d * s.sl, d * s.tp, s.counter, dict(s.info or {}, htfOk=s.htfOk)))
                elif s.validNow and s.htfOk:
                    events.append(Event(k.t, close_t, s.kind, "ready", d, d * s.entry, d * s.sl, d * s.tp, s.counter, dict(s.info or {}, htfOk=s.htfOk)))
                elif s.validNow:
                    events.append(Event(k.t, close_t, s.kind, "early ready", d, d * s.entry, d * s.sl, d * s.tp, s.counter, dict(s.info or {}, htfOk=s.htfOk)))
            # a held order flow ends like a setup waiting for B would: past max_bars, or replaced by a new A -> B on that
            # side (Dec 15: the Dec 14 20:15 sell order flow, replaced on its own break candle). After the price-at-B check.
            for d, g, of in ((1, self.legBuy, self.ofBuy), (-1, self.legSell, self.ofSell)):
                pf = self.pendOF.get(d)
                if pf and (g.reg or i - pf[3] > self.s.max_bars):
                    self.pendOF[d] = None
        if PEND_OF:
            events = self._pend_of(events, candles)
        return events

    def _pend_of(self, events, candles):
        """Rule 3.16 (trader, Nov 12 15m): a setup that triggers below (sell) / above (buy) an earlier order flow of the same
        side that price has not come back to yet (ready in the last 24 hours, not stopped) is held: price is expected to go to
        that order flow first (Nov 12: the OB under the 3,998.64 order flow failed). That order flow becomes the trade, entered
        when price reaches it within 24 hours of its ready, before its stop."""
        T = [k.t + self.tf_ms for k in candles]
        def first(d, en, sl, t0, t1):
            for j in range(bisect.bisect_right(T, t0), bisect.bisect_right(T, t1)):
                k = candles[j]
                if (k.h >= sl) if d == -1 else (k.l <= sl):
                    return None, T[j]
                if (k.h >= en) if d == -1 else (k.l <= en):
                    return T[j], None
            return None, None
        ready = [x for x in events if x.what == "ready" and x.kind == "order flow"]
        out, armed = [], set()
        for x in events:
            if x.what == "entry":
                pend = None
                for r in ready:
                    if r.d != x.d or r.close_t >= x.close_t or x.close_t - r.close_t > PEND_OF_H or id(r) in armed:
                        continue
                    if abs(r.entry - x.entry) < 1e-6 or ((r.entry <= x.entry) if x.d == -1 else (r.entry >= x.entry)):
                        continue
                    if first(x.d, r.entry, r.sl, r.close_t, x.close_t) == (None, None):
                        pend = r
                if pend is not None and OF_EXT and (x.why or {}).get("fvg_chain"):
                    pend = None   # Nov 11 (trader): the raise only filled the FVG; the zone above is not going to be mitigated
                if pend is not None:
                    armed.add(id(pend))
                    out.append(Event(x.t, x.close_t, x.kind, "held", x.d, x.entry, x.sl, x.tp, x.counter,
                                     dict(x.why or {}, held_by=pend.entry)))
                    tt, _ = first(x.d, pend.entry, pend.sl, x.close_t, pend.close_t + PEND_OF_H)
                    if tt:
                        out.append(Event(tt - self.tf_ms, tt, pend.kind, "entry", pend.d, pend.entry, pend.sl, pend.tp, pend.counter,
                                         dict(pend.why or {}, pending=True)))
                        self.taps.append((tt, pend.d, pend.kind, pend.entry, pend.sl, None))
                    # the held setup was never traded: it is no zone (8.5 / 9.2)
                    self.taps = [z for z in self.taps if not (z[0] == x.close_t and z[1] == x.d and abs(z[3] - x.entry) < 1e-6)]
                    continue
            out.append(x)
        out.sort(key=lambda e: e.close_t)
        return out

    def _target(self, d, entry):
        """Rulebook 9.3: a zone's target is the recent low (sell) / high (buy): the latest swing past the entry."""
        for p in reversed(self.pivL if d == -1 else self.pivH):
            if (p < entry) if d == -1 else (p > entry):
                return p
        return None

    def status(self):
        st = self.st
        setups = []
        for s, d in [(x, 1) for x in self._allOB(1)] + [(x, -1) for x in self._allOB(-1)] + [(self.ofBuy, 1), (self.ofSell, -1)]:
            if s.state == 4:
                setups.append({"kind": s.kind, "d": d, "stage": "valid", "entry": d * s.entry, "sl": d * s.sl,
                               "tp": d * s.tp, "htfOk": s.htfOk, "counter": s.counter, "why": s.info})
            elif s.state in (1, 2, 3):
                z = {"kind": s.kind, "d": d, "stage": "forming", "state": s.state,
                     "top": d * s.top if d == 1 else d * s.bot, "bot": d * s.bot if d == 1 else d * s.top,
                     "allowed": st.trend == d or (self.s.use_counter and st.ctDir == d)}
                if s.kind == "order block" and s.state == 3:
                    z["idm"], z["bos"] = d * s.recLow, d * s.bosLvl
                if s.kind == "order flow":
                    z["b"], z["pullOk"], z["brk"] = d * s.top, s.pullOk, d * s.brk
                setups.append(z)
        return {"trend": "bullish" if st.trend == 1 else "bearish", "ext": st.extP, "confirmed": st.confirmed,
                "rec": st.recP if st.recSet else None, "prot": st.protP, "swIdm": st.swIdmP if st.swSet else None,
                "ctPhase": st.ctPhase, "ctDir": st.ctDir, "ctX": st.ctX, "setups": setups}


# ───────────── Context: the bias, as a trader reads it top-down (rulebook 9) ─────────────
CTX_TFS = {"5m": 1, "15m": 2, "1H": 3, "4H": 4, "1D": 5}   # zones on these timeframes count as "where price is coming from"
SETUP_TFS = ("5m", "15m", "1H")                    # setups the context filter applies to
TREND_TF = "4H"                                    # 9.1: the 4H structure (shown in the context line)
# Switched off after the replay on clean data (Dec 14 2026, weekend filler candles removed): the trend, origin and
# failed-zone filters blocked more winners than losers. Rule 8.5 (counter-trades under an unbroken zone) stays.
USE_TREND = USE_ORIGIN = USE_FAILED = False
MODE_5M = 1   # Dec 15 (trader): 5m only for entries inside 15m / 1H zones. 0 off · 1 a same-direction 15m/1H zone in play · 2 and price inside it
ORIGIN_CAP = 48 * 3600 * 1000                      # 9.2: a zone stops steering price after 48 hours at most
FAIL_TFS = ("15m",)                                # 9.4: a 15m zone that fails flips the bias ...
FAIL_HOLD = 24 * 3600 * 1000                       # ... for 24 hours
 # rule 8.5c (trader, Dec 16): a zone stands until its target, the structure low (sell) / high (buy) made after it, is
# taken by a DB, or a body closes through its stop; WALL_EXT_CAP days at most. 0 = the old 5-day limit.
WALL_EXT = 2
WALL_EXT_CAP = 30 * 24 * 3600 * 1000
WALL_DAYS = 5 * 24 * 3600 * 1000                   # 8.5: an unbroken opposite zone reached in the last 5 days caps counter-trades
# rule 9.7 (Dec 17, trader): a 15m OB the other way that sits inside a 1H OB, not yet broken by a wick or a body, stands
# in the way: no 15m / 5m setups toward it ("directly going for buy with bullish OF or OB is risky") until price trades
# past it. 0 off · 1 any unbroken 1H OB the other way · 2 a 15m OB inside a 1H OB (the trader's words)
BLOCK_OB = 2
BLOCK_CT = 1          # 1: only for setups against that timeframe's structure (counter-trend)
BLOCK_TFS = ("15m", "5m")
BLOCK_DAYS = 5 * 24 * 3600 * 1000


def _hm(ms):
    from datetime import datetime, timezone, timedelta
    return datetime.fromtimestamp(ms / 1000, timezone(timedelta(hours=5, minutes=30))).strftime("%a %H:%M")


def _last_before(rows, t):
    """The last row whose close time is before t."""
    lo, hi = 0, len(rows)
    while lo < hi:
        m = (lo + hi) // 2
        if rows[m][0] < t:
            lo = m + 1
        else:
            hi = m
    return rows[lo - 1] if lo else None


def _fmt(p):
    return f"{p:,.2f}"


class Context:
    """Rulebook 9, read once per run from every timeframe's engine and the 5m candles.
    zones: every zone price reached (an OB / order flow entry), with when it stopped steering price:
    its target (the recent low for a sell zone, high for a buy zone) was taken, or price went through it."""
    def __init__(self, engines, c5):
        self.engines = engines
        self.zones = []
        T = [k.t for k in c5]
        for tf in CTX_TFS:
            if tf not in engines:
                continue
            for (t, d, kind, entry, sl, tg, *wo) in engines[tf].taps + (getattr(engines[tf], 'readyOB', []) if WALL_READY else []):
                end = fail = hit = None
                lo, hi = 0, len(T)
                while lo < hi:
                    m = (lo + hi) // 2
                    if T[m] < t:
                        lo = m + 1
                    else:
                        hi = m
                for k in c5[lo:]:
                    e = k.t + 300000
                    if e - t > ORIGIN_CAP:
                        end = end or t + ORIGIN_CAP
                        break
                    if tg is not None and ((k.l < tg) if d == -1 else (k.h > tg)):
                        end = end or e
                        hit = e
                        break                                  # the zone did its job
                    if end is None and ((k.h >= sl) if d == -1 else (k.l <= sl)):
                        end = e                                # stopped: no longer steering price
                    if (k.c > sl) if d == -1 else (k.c < sl):
                        fail = e                               # a body closed through it: it failed
                        end = end or e
                        break
                # 8.5: when a body first closed through the zone (its stop), whatever happened to its target
                broken = None
                for k in c5[lo:]:
                    if k.t + 300000 - t > (WALL_EXT_CAP if WALL_EXT else WALL_DAYS):
                        break
                    if (k.c > sl) if d == -1 else (k.c < sl):
                        broken = k.t + 300000
                        break
                # 8.5c: its structure target taken: the first DB its way that breaks an extreme made after it
                done = next((x[0] for x in getattr(engines[tf], "dbs", []) if x[1] == d and x[0] > t and x[2] >= t - engines[tf].tf_ms), None)
                self.zones.append(dict(t=t, d=d, kind=kind, entry=entry, sl=sl, tg=tg, tf=tf, end=end, fail=fail, broken=broken, hit=hit, wall_only=bool(wo), done=done))
        self.zones.sort(key=lambda z: z["t"])
        # rule 9.7: OBs on 15m and 1H, with when a wick or a body first traded past their far edge
        self.obz = []
        for tf in ("15m", "1H"):
            e = engines.get(tf)
            for info, rows in ((False, getattr(e, "obsFormed", [])), (True, getattr(e, "obsInfo", []))) if e else ():
                for (t, d, lo, hi) in rows:
                    i = bisect.bisect_left(T, t)
                    broken = next((k.t + 300000 for k in c5[i:] if (k.h > hi if d == -1 else k.l < lo)
                                   or k.t - t > BLOCK_DAYS), None)
                    self.obz.append(dict(tf=tf, t=t, d=d, lo=lo, hi=hi, broken=broken, info=info))

    def trend(self, t):
        e = self.engines.get(TREND_TF)
        row = _last_before(e.trends, t + 1) if e else None
        return row[1] if row else 0

    def origin(self, tf, t):
        """9.2: the last zone (this timeframe or higher) that price reached and that is still steering price."""
        live = [z for z in self.zones if not z.get("wall_only") and z["t"] < t and CTX_TFS[z["tf"]] >= CTX_TFS[tf] and (z["end"] is None or t < z["end"])]
        return live[-1] if live else None

    def failed(self, tf, d, t):
        """9.4: a zone of this direction (15m, or this timeframe if higher) that failed in the last 24 hours."""
        for z in reversed(self.zones):
            if z.get("wall_only"):
                continue
            if z["d"] == d and z["fail"] and z["tf"] in FAIL_TFS and CTX_TFS[z["tf"]] >= CTX_TFS[tf] \
                    and z["fail"] < t <= z["fail"] + FAIL_HOLD:
                return z
        return None

    def wall(self, tf, d, t, price):
        """8.5: an opposite zone (this timeframe or higher) that price reached in the last 5 days and that no body has
        closed through yet, still on the far side of price: a counter-trade toward it is only a retrace into it."""
        best = None
        for z in self.zones:
            if z["d"] != -d or z["t"] >= t or CTX_TFS[z["tf"]] < CTX_TFS.get(tf, 0):
                continue
            if WALL_EXT:
                spent = z.get("done") is not None and z["done"] <= t
                if t - z["t"] > WALL_EXT_CAP or (spent and (WALL_EXT == 1 or t - z["t"] > WALL_DAYS)):
                    continue   # 2: the 5 days still hold; past them only a zone whose target is not taken stands
            elif t - z["t"] > WALL_DAYS:
                continue
            if z["broken"] is not None and z["broken"] <= t:
                continue
            if WALL_SPENT and z["kind"] == "order flow" and z.get("hit") is not None and z["hit"] <= t:
                continue   # rule 3.12.5: an order flow works until it takes its target; after that it is spent
            if (z["sl"] > price) if d == 1 else (z["sl"] < price):
                if best is None or abs(z["sl"] - price) < abs(best["sl"] - price):
                    best = z
        return best

    def counter_block(self, tf, d, t, price):
        """8.5 for counter-trade confirmations and counter-trend setups: None, or (rule, text)."""
        w = self.wall(tf, d, t, price)
        if w and CT_LOCAL_WALL and tf in self.engines and any(
                x[2] == d and x[0] <= t and (x[1] is None or t < x[1]) for x in getattr(self.engines[tf], "ctLocalSpans", [])):
            # rule 8.6b: after a higher-low counter confirmation, its setups are not a retrace (Dec 15),
            # unless price is already inside the zone (Dec 11 17:30: 3,735 inside the sell zone from 3,730.51)
            if CT_LOCAL_WALL == 1 or (price - w["entry"]) * d < 0:
                w = None
        if w:
            side = "buy" if d == 1 else "sell"
            if w["kind"] == "order flow":
                # Dec 10 21:30: an order flow sharing its stop with a ready OB is that OB (name it as the trader sees it)
                ob = next((z for z in self.zones if z["kind"] == "order block" and z["d"] == w["d"] and z["sl"] == w["sl"]
                           and z["t"] < t and (z["broken"] is None or z["broken"] > t)), None)
                if ob:
                    w = ob
            return ("8.5", f"the {w['tf']} {'sell' if w['d'] == -1 else 'buy'} {'OB' if w['kind'] == 'order block' else 'order flow'} "
                           f"({_fmt(w['entry'])}, stop {_fmt(w['sl'])}) is still unbroken {'above' if d == 1 else 'below'}: "
                           f"this counter {side} is only a retrace into it")
        return None

    def guard_block(self, tf, d, t):
        """Rule 8.7: a counter confirmation the other way (not itself cancelled by 8.5) stands, and price has not
        body-closed past its decisional level (the last OB since, else the confirmation's low)."""
        e = self.engines.get(GUARD_TF.get(tf, tf))
        for a, b, g, x, cl, lv in reversed(getattr(e, "guardSpans", []) if e else []):
            if g == -d and a <= t and (b is None or t < b):
                if GUARD_WALL and self.counter_block(GUARD_TF.get(tf, tf), g, a, cl):
                    return None
                side = "sell" if d == -1 else "buy"
                return ("8.7", f"a counter {'buy' if g == 1 else 'sell'} was confirmed ({_hm(a)}): no {side}s until a close "
                               f"{'below' if g == 1 else 'above'} {_fmt(lv * g)}")
        return None

    def ob_wall(self, tf, d, t):
        """Rule 9.7: the OB the other way that stands in the way of a d setup at t, or None."""
        if not BLOCK_OB or tf not in BLOCK_TFS:
            return None
        live = lambda z: z["d"] == -d and z["t"] <= t and t - z["t"] <= BLOCK_DAYS and (z["broken"] is None or z["broken"] > t) and not z.get("info")
        h1 = [z for z in self.obz if z["tf"] == "1H" and live(z)]
        if BLOCK_OB == 1:
            return min(h1, key=lambda z: z["hi"] if d == 1 else -z["lo"], default=None)
        m15 = [dict(z, h1=h) for z in self.obz if z["tf"] == "15m" and live(z)
               for h in h1 if z["lo"] <= h["hi"] and z["hi"] >= h["lo"]]
        return min(m15, key=lambda z: z["hi"] if d == 1 else -z["lo"], default=None)

    def ob_info(self, d, t, price=None):
        """Dec 19: the 15m / 1H OBs of direction d formed in the last 5 days and not broken at t, from all scouts
        (the chart's 'OB holds' boxes). Information only: rule 9.7 blocks on the main OBs (obsFormed)."""
        seen, out = set(), []
        for z in sorted(self.obz, key=lambda z: -z["t"]):
            k = (z["tf"], round(z["lo"], 1), round(z["hi"], 1))
            if z["d"] != d or z["t"] > t or t - z["t"] > BLOCK_DAYS or (z["broken"] is not None and z["broken"] <= t) or k in seen:
                continue
            if price is not None and (z["lo"] > price if d == 1 else z["hi"] < price):
                continue
            seen.add(k)
            out.append(z)
        # Dec 20 (trader, 1H Dec 19): an OB whose top (sell) / bottom (buy) sits inside an older OB of the same side that
        # still holds, and that reaches past it on the other side, is that OB's correction: its IDM, not a second OB
        def idm_of(z, o):
            if o is z or o["tf"] != z["tf"] or o["t"] > z["t"]:
                return False
            if d == -1:
                return o["lo"] < z["hi"] < o["hi"] and z["lo"] < o["lo"]
            return o["lo"] < z["lo"] < o["hi"] and z["hi"] > o["hi"]
        return [z for z in out if not any(idm_of(z, o) for o in out)]

    def ob_block(self, tf, d, t, counter=False):
        w = self.ob_wall(tf, d, t)
        if not w:
            return None
        if BLOCK_CT and not counter:
            e = self.engines.get(tf)
            row = _last_before(e.trends, t + 1) if e else None
            if row and row[1] == d:
                return None
        side = "buy" if d == 1 else "sell"
        edge = w["hi"] if d == 1 else w["lo"]
        inside = f", inside the 1H {'sell' if d == 1 else 'buy'} OB {_fmt(w['h1']['lo'])}–{_fmt(w['h1']['hi'])}" if "h1" in w else ""
        return ("9.7", f"the {w['tf']} {'sell' if d == 1 else 'buy'} OB {_fmt(w['lo'])}–{_fmt(w['hi'])} ({_hm(w['t'])}){inside} "
                       f"is not broken yet: no {side}s until price trades {'above' if d == 1 else 'below'} {_fmt(edge)}")

    def htf_zone(self, d, t, price=None):
        """Dec 15: the 15m / 1H zone of direction d that price reached and that is still in play at t (latest first)."""
        for z in reversed(self.zones):
            if z.get("wall_only"):
                continue
            if z["t"] >= t or z["d"] != d or z["tf"] not in ("15m", "1H") or (z["end"] is not None and t >= z["end"]):
                continue
            if MODE_5M == 2 and price is not None:
                lo, hi = min(z["entry"], z["sl"]), max(z["entry"], z["sl"])
                pad = (hi - lo) * 0.5
                if not (lo - pad <= price <= hi + pad):
                    continue
            return z
        return None

    def block(self, tf, d, t, counter=False, price=None):
        """None when the setup agrees with the bias, else (rule, text) saying why it is filtered."""
        if tf not in SETUP_TFS:
            return None
        if tf == "5m" and MODE_5M and not self.htf_zone(d, t, price):
            return ("9.6", f"5m is only for entries inside a 15m / 1H {'buy' if d == 1 else 'sell'} zone, and none is in play")
        side = "buy" if d == 1 else "sell"
        tr = self.trend(t)
        if USE_TREND and tr and tr != d:
            return ("9.1", f"{TREND_TF} is {'bearish' if d == 1 else 'bullish'}: no {side}s against it")
        o = self.origin(tf, t) if USE_ORIGIN else None
        if o and o["d"] == -d:
            tg = f", target {_fmt(o['tg'])} not taken yet" if o["tg"] is not None else ""
            return ("9.2", f"price is coming from a {o['tf']} {'buy' if o['d'] == 1 else 'sell'} "
                           f"{'OB' if o['kind'] == 'order block' else 'order flow'} ({_fmt(o['entry'])}, {_hm(o['t'])}){tg}")
        if counter and price is not None:
            cb = self.counter_block(tf, d, t, price)
            if cb:
                return cb
        ob = self.ob_block(tf, d, t, counter)
        if ob:
            return ob
        if not counter and CT_GUARD == 2 and tf in GUARD_TFS:
            gb = self.guard_block(tf, d, t)
            if gb:
                return gb
        f = self.failed(tf, d, t) if USE_FAILED else None
        if f:
            return ("9.4", f"the {f['tf']} {side} {'OB' if f['kind'] == 'order block' else 'order flow'} at {_fmt(f['entry'])} "
                           f"failed at {_hm(f['fail'])}: price reversed, no {side}s for 24 hours")
        return None

    def bias(self, t, price=None):
        """One line for messages: what a trader would look at, the unbroken zones on each side of price (rule 8.5)."""
        if price is None:
            return None
        parts = []
        up, dn = self.wall("5m", 1, t, price), self.wall("5m", -1, t, price)
        if up:
            parts.append(f"above: {up['tf']} sell {'OB' if up['kind'] == 'order block' else 'order flow'} {_fmt(up['entry'])} "
                         f"(unbroken until a close above {_fmt(up['sl'])})")
        if dn:
            parts.append(f"below: {dn['tf']} buy {'OB' if dn['kind'] == 'order block' else 'order flow'} {_fmt(dn['entry'])} "
                         f"(unbroken until a close below {_fmt(dn['sl'])})")
        tr = self.trend(t)
        head = f"{TREND_TF} {'bullish' if tr == 1 else 'bearish' if tr == -1 else '?'}"
        return f"Context: {head} · " + (" · ".join(parts) if parts else "no unbroken zone near price")


# ───────────── Top-down (Dec 17, trader): read every timeframe, keep both higher-timeframe stories, then the lower one ─────────────
TD_ORIGIN_DAYS = 10 * 24 * 3600 * 1000   # a 4H / daily zone price reached counts as "coming from" for this long, unless broken


def story(ctx, t, price, stories):
    """Dec 19 (trader): read it as one chain, like a trader: the 4H / daily zone price mitigated, the 1H OB that formed
    inside that mitigation, the 15m OB inside the 1H one, and where price is moving from now. Plain sentences, or []."""
    if not stories or price is None:
        return []
    lo_hi = lambda z: (min(z["entry"], z["sl"]), max(z["entry"], z["sl"]))
    nm = lambda z: f"{z['tf']} {'buy' if z['d'] == 1 else 'sell'} {'OB' if z['kind'] == 'order block' else 'order flow'}"
    base = min(stories.values(), key=lambda z: CTX_TFS[z["tf"]])        # the lowest higher-timeframe zone (4H before daily)
    d = base["d"]
    up = d == 1
    blo, bhi = lo_hi(base)
    pad = (bhi - blo) * 0.25

    def inside(tf, lo, hi, after):
        """the OB of this side on tf, still holding, that formed in or at the edge of lo-hi after 'after' (the origin of the move: deepest)"""
        c = [z for z in ctx.ob_info(d, t) if z["tf"] == tf and z["t"] >= after and z["lo"] <= hi + pad and z["hi"] >= lo - pad]
        if not c:
            return None
        return min(c, key=lambda z: z["lo"]) if up else max(c, key=lambda z: z["hi"])

    h1 = inside("1H", blo, bhi, base["t"])
    m15 = inside("15m", h1["lo"], h1["hi"], base["t"]) if h1 else None
    side, word = ("buy", "up") if up else ("sell", "down")
    out = [f"Price mitigated the {nm(base)} {_fmt(blo)}–{_fmt(bhi)} ({_hm(base['t'])})."]
    other = [z for tf, z in stories.items() if z is not base and z["d"] == d]
    if other:
        o = other[0]
        out[-1] = out[-1][:-1] + f", which sits in the {nm(o)} {_fmt(lo_hi(o)[0])}–{_fmt(lo_hi(o)[1])}."
    last = None
    if h1:
        out.append(f"Inside that mitigation a 1H {side} OB formed, {_fmt(h1['lo'])}–{_fmt(h1['hi'])} (BOS {_hm(h1['t'])})"
                   + (f", with a 15m {side} OB {_fmt(m15['lo'])}–{_fmt(m15['hi'])} at its {'bottom' if up else 'top'}." if m15 else "."))
        last = h1
    zl, zh = (last["lo"], last["hi"]) if last else (blo, bhi)
    name = "1H OB" if last else base["tf"] + " zone"
    if zl <= price <= zh:
        out.append(f"Price is in that {name} now.")
    elif (price > zh) if up else (price < zl):
        out.append(f"Price is moving {word} from that {name}.")
    else:
        out.append(f"Price is {'below' if up else 'above'} that {name}: it has not held.")
        return out
    keep = zl if up else zh
    tg = base.get("tg")
    out.append(f"So the {side}ers are in control while {_fmt(keep)} holds"
               + (f"; the {base['tf']} target is {_fmt(tg)}." if tg is not None and not (base.get('hit') and base['hit'] <= t) else "."))
    return out


def topdown(ctx, t, price):
    """The picture a trader writes down before looking for an entry: {'lines': [...], 'sig': ..., 'favour': d or 0, 'wait': level}."""
    E = ctx.engines
    nm = lambda z: f"{z['tf']} {'buy' if z['d'] == 1 else 'sell'} {'OB' if z['kind'] == 'order block' else 'order flow'}"
    lines, stories, rows, walls = [], {}, [], []
    for tf in ("1D", "4H"):
        if tf not in E:
            continue
        st = E[tf].status()
        bull = st["trend"] == "bullish"
        idm = st["rec"]
        s = f"{tf}: {'bullish' if bull else 'bearish'}"
        if idm is not None:
            s += f", IDM {_fmt(idm)} {'taken: ' + ('high' if bull else 'low') + ' ' + _fmt(st['ext']) + ' confirmed' if st['confirmed'] else 'not taken yet'}"
        o = None
        for z in reversed(ctx.zones):
            if z["tf"] == tf and not z.get("wall_only") and z["t"] <= t and t - z["t"] <= TD_ORIGIN_DAYS \
                    and (z["broken"] is None or z["broken"] > t):
                o = z
                break
        if o:
            hit = o.get("hit") is not None and o["hit"] <= t
            s += (f" · coming from the {nm(o)} {_fmt(min(o['entry'], o['sl']))}–{_fmt(max(o['entry'], o['sl']))} "
                  f"(reached {_hm(o['t'])}, not broken)")
            if o["tg"] is not None:
                s += f" · target {_fmt(o['tg'])}{' taken' if hit else ''}"
            if not hit:
                stories[tf] = o
        rows.append(dict(tf=tf, trend=1 if bull else -1, idm=idm, idm_taken=bool(st["confirmed"]), ext=st["ext"],
                         zone=(dict(name=nm(o), d=o["d"], lo=min(o["entry"], o["sl"]), hi=max(o["entry"], o["sl"]),
                                    t=o["t"], tg=o["tg"], tg_hit=hit) if o else None)))
        lines.append(s)
    for tf in ("1H", "15m"):
        if tf not in E:
            continue
        st = E[tf].status()
        s = f"{tf}: {st['trend']}"
        if st["ctPhase"] == 3 and st["ctDir"]:
            s += f" · counter {'buy' if st['ctDir'] == 1 else 'sell'} confirmed"
        if tf == "1H" and price is not None:   # Dec 19 (trader): the 1H OBs that still hold, as the chart's 'OB holds' boxes
            for d in (1, -1):
                hold = [z for z in ctx.ob_info(d, t, price) if z["tf"] == "1H"]
                if hold:
                    z = max(hold, key=lambda z: z["hi"]) if d == 1 else min(hold, key=lambda z: z["lo"])
                    s += f" · {'buy' if d == 1 else 'sell'} OB {_fmt(z['lo'])}–{_fmt(z['hi'])} holds {'below' if d == 1 else 'above'}"
        rows.append(dict(tf=tf, trend=1 if st["trend"] == "bullish" else -1,
                         ct=st["ctDir"] if st["ctPhase"] == 3 and st["ctDir"] else 0))
        lines.append(s)
    # both stories are kept; the newest higher-timeframe zone still working toward its target sets the side to look for
    sides = {z["d"] for z in stories.values()}
    favour, why = 0, ""
    if len(sides) == 1:
        favour = next(iter(sides))
        why = (f"{'buys' if favour == 1 else 'sells'} favoured: price is coming from the "
               + " and the ".join(nm(z) for z in sorted(stories.values(), key=lambda z: -CTX_TFS[z["tf"]])))
    elif len(sides) == 2:
        z = max(stories.values(), key=lambda z: z["t"])
        favour = z["d"]
        why = (f"daily and 4H point different ways; the newer one, the {nm(z)}, is in play: "
               f"{'buys' if favour == 1 else 'sells'} first, lower timeframes decide")
    wait = None
    for d in (1, -1):
        w = ctx.ob_wall("15m", d, t)
        if w:
            edge = w["hi"] if d == 1 else w["lo"]
            walls.append(dict(d=d, lo=w["lo"], hi=w["hi"], edge=edge, h1=(w["h1"]["lo"], w["h1"]["hi"]) if "h1" in w else None))
            inside = f" inside the 1H OB {_fmt(w['h1']['lo'])}–{_fmt(w['h1']['hi'])}" if "h1" in w else ""
            lines.append(f"In the way of {'buys' if d == 1 else 'sells'}: 15m {'sell' if d == 1 else 'buy'} OB "
                         f"{_fmt(w['lo'])}–{_fmt(w['hi'])}{inside}, not broken (rule 9.7)")
            if d == favour or not favour:
                wait = (d, edge)
    if favour:
        plan = why[0].upper() + why[1:] + "."
        side = "buy" if favour == 1 else "sell"
        if wait and wait[0] == favour:
            plan += (f" Don't {side} straight away: wait for price to trade {'above' if favour == 1 else 'below'} "
                     f"{_fmt(wait[1])} (wick or body), then look for 15m / 5m {side} setups.")
        else:
            plan += f" Look for 15m / 5m {'buy' if favour == 1 else 'sell'} setups."
    else:
        plan = "No higher-timeframe zone in play: follow the 15m structure."
    lines.append("Plan: " + plan)
    tale = story(ctx, t, price, stories)
    if tale and tale[-1].startswith("So the"):
        d = 1 if "buyers" in tale[-1] else -1
        opp = [z for z in ctx.ob_info(-d, t, None) if z["tf"] == "1H" and ((z["lo"] > price) if d == 1 else (z["hi"] < price))]
        w = next((w for w in walls if w["d"] == d), None)
        if w and wait and wait[0] == d:   # the OB that sets the wait level (rule 9.7), named as it is
            inn = f" inside the 1H {'sell' if d == 1 else 'buy'} OB {_fmt(w['h1'][0])}–{_fmt(w['h1'][1])}" if w["h1"] else ""
            tale.append(f"On the way {'up' if d == 1 else 'down'}, the 15m {'sell' if d == 1 else 'buy'} OB {_fmt(w['lo'])}–{_fmt(w['hi'])}{inn} "
                        f"stands in the way: {'buying' if d == 1 else 'selling'} straight from here is risky until price trades "
                        f"{'above' if d == 1 else 'below'} {_fmt(wait[1])}.")
            opp = []
        if opp:
            z = min(opp, key=lambda z: z["lo"]) if d == 1 else max(opp, key=lambda z: z["hi"])
            s2 = (f"On the way {'up' if d == 1 else 'down'}, the 1H {'sell' if d == 1 else 'buy'} OB {_fmt(z['lo'])}–{_fmt(z['hi'])} "
                  f"stands in the way")
            if wait and wait[0] == d:
                s2 += (f": {'buying' if d == 1 else 'selling'} straight from here is risky until price trades "
                       f"{'above' if d == 1 else 'below'} {_fmt(wait[1])}.")
            else:
                s2 += ": expect a reaction there."
            tale.append(s2)
    if tale:
        lines.insert(0, "Story: " + " ".join(tale))
    sig = (favour, round(wait[1], 1) if wait else None,
           tuple(sorted((tf, z["d"], round(z["entry"], 1)) for tf, z in stories.items())))
    return {"lines": lines, "sig": list(sig), "favour": favour, "wait": wait, "rows": rows, "walls": walls, "story": tale,
            "split": len(sides) == 2, "from": [z["tf"] for z in sorted(stories.values(), key=lambda z: -CTX_TFS[z["tf"]])]}


# ───────────── Daily brief (Dec 17, trader): one short sentence per timeframe, for everyone using the bot ─────────────
def brief(ctx, t, price, days):
    """[(timeframe, sentence)] plus the plan, from the top-down read and the last two closed daily candles."""
    from datetime import datetime, timedelta, timezone
    td = topdown(ctx, t, price)
    rows = {r["tf"]: r for r in td["rows"]}
    side = lambda d: "buy" if d == 1 else "sell"
    r0 = lambda p: f"{p:,.0f}"
    out = []
    days = [k for k in days if k.t + 86400000 <= t]
    if len(days) >= 2 and "1D" in rows:
        y, p = days[-1], days[-2]
        name = lambda k: (datetime.fromtimestamp(k.t / 1000, timezone.utc) + timedelta(hours=7)).strftime("%A")
        when = "Yesterday" if (t - (y.t + 86400000)) < 86400000 else f"On {name(y)}"
        fell = y.c < y.o
        if y.h > p.h and y.l < p.l:
            s = f"{when} gold took both the previous day's high ({r0(p.h)}) and low ({r0(p.l)}), and closed {'down' if fell else 'up'}"
        elif y.h > p.h:
            s = (f"{when} gold took the previous day's high ({r0(p.h)}) and " +
                 (f"fell back below it" if y.c < p.h else "closed above it"))
        elif y.l < p.l:
            s = (f"{when} gold took the previous day's low ({r0(p.l)}) and " +
                 (f"bounced back above it" if y.c > p.l else "closed below it"))
        else:
            s = f"{when} gold stayed inside the previous day's range ({r0(p.l)}–{r0(p.h)})"
        r = rows["1D"]
        z = r.get("zone")
        if z and not z["tg_hit"] and z["d"] != r["trend"]:
            s += (f". The daily is {'bullish' if r['trend'] == 1 else 'bearish'}, but price is coming from the daily "
                  f"{side(z['d'])} OB {r0(z['lo'])}–{r0(z['hi'])}")
        if td["favour"]:
            s += f": today we could expect {side(td['favour'])}s"
        out.append(("Daily", s + "."))
    if "4H" in rows:
        r = rows["4H"]
        z = r.get("zone")
        idm = f" after taking the IDM ({r0(r['idm'])})" if r["idm_taken"] and r["idm"] is not None else ""
        if z and z["lo"] <= price <= z["hi"]:
            s = f"Price is mitigating the 4H {side(z['d'])} OB {r0(z['lo'])}–{r0(z['hi'])}{idm}"
        elif z and not z["tg_hit"]:
            s = (f"Price is {'up' if z['d'] == 1 else 'down'} from the 4H {side(z['d'])} OB {r0(z['lo'])}–{r0(z['hi'])}{idm}"
                 + (f", heading for {r0(z['tg'])}" if z["tg"] is not None else ""))
        else:
            s = f"4H is {'bullish' if r['trend'] == 1 else 'bearish'}{idm}, no 4H zone in play"
        out.append(("4H", s + "."))
    walls = {w["d"]: w for w in td["walls"]}
    if "1H" in rows:
        r = rows["1H"]
        e = ctx.engines["1H"].status()
        s = f"1H is {'bullish' if r['trend'] == 1 else 'bearish'}"
        w = walls.get(td["favour"]) if td["favour"] else None
        if w and w["h1"]:
            s += f"; the 1H {side(-w['d'])} OB {r0(w['h1'][0])}–{r0(w['h1'][1])} is the zone in the way"
        elif e["rec"] is not None and not e["confirmed"]:
            s += f"; its IDM {r0(e['rec'])} is not taken yet"
        out.append(("1H", s + "."))
    if "15m" in rows:
        r = rows["15m"]
        s = f"15m is {'bullish' if r['trend'] == 1 else 'bearish'}"
        if r.get("ct"):
            s += f", but a counter {side(r['ct'])} is confirmed"
        w = walls.get(td["favour"]) if td["favour"] else None
        if w:
            s += f"; a 15m {side(-w['d'])} OB {r0(w['lo'])}–{r0(w['hi'])} sits {'above' if w['d'] == 1 else 'below'}"
        out.append(("15m", s + "."))
    f = td["favour"]
    if f and td["wait"] and td["wait"][0] == f:
        plan = (f"{side(f).capitalize()}s, but only after price trades {'above' if f == 1 else 'below'} "
                f"{td['wait'][1]:,.2f}. Then look for 15m / 5m {side(f)} setups.")
    elif f:
        plan = f"Look for 15m / 5m {side(f)} setups."
    else:
        plan = "No clear higher-timeframe side: follow the 15m structure."
    return {"tfs": out, "plan": plan, "favour": f}
