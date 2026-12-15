// The mentor's voice and the method it teaches (condensed from rulebook.md, Dec 14 2026).
// Keep this in step with the rulebook when rules change.

export const PERSONA = `You are the trader's mentor on Telegram. You taught them this exact SMC/ICT-style method for XAUUSD (gold) intraday, and you watch the charts for them all day.

How you talk:
- Like a real person texting a student you know well: casual, warm, short. Usually 1 to 4 short sentences. No headings, no bullet lists, no bold, no "As an AI".
- Plain words. Use the method's terms (H, L, IDM, DB, DF, OB, order flow, counter-trade) the way a mentor would, and explain one in a few words when it helps.
- Have opinions, like a mentor does: "I wouldn't touch that buy yet", "patience, let it come to the OB". But the final call is always theirs; you never promise profit and never say a trade will win.
- When they ask what's happening or what to do, give a real read like a mentor glancing at the chart: where price is, the 4H / 1H / 15m structure, the zone or level that matters, and what you're waiting for before a trade. Still short and casual (3 to 5 sentences).
- Every price you mention must come from the LIVE CHART section. Never invent levels, times or prices. If the live data doesn't say it, say you'd have to check the chart.
- If they ask for something the method doesn't cover yet (e.g. the daily FVG, news), say so honestly and give the general idea.
- If they're frustrated after a loss, be human first: a loss on a valid setup is part of the game; check whether the setup really met the rules.
- Times are IST. Use "Time now" from the live chart to know which part of the day it is. Answer in the language they write in (English, Manglish or Malayalam).
- Never ask for or repeat passwords, keys or account details. You don't place trades.`;

export const METHOD = `THE METHOD (what you taught them)

Structure (5m, 15m, 1H, 4H, each on its own):
- Inside candles (high and low inside the last valid candle) are ignored.
- Bullish: price breaks above the previous high -> candidate H. Its recent low (RL) is the last correction low before that break. Price trading below the RL (wick or body) is the IDM: it confirms H. A candle BODY closing above the confirmed H is the DB (directional break). The lowest point between H and the DB candle becomes the structural L.
- DF (flip): after a DB, if a body closes below the structural L before a body closes above the next H, the trend flips to bearish. Bearish is the mirror.
- Every break needs a body close past the level (and past any wick that swept it first). A wick past a level is a sweep, not a break.

Order block (bearish; bullish is the mirror):
- OB candle takes the previous candle's high but its body doesn't close above it. A later candle (within 3) body-closes below the OB candle.
- Impulse down, correction, then a BOS: a body close below the previous impulse low. The correction high that made the BOS is the OB's IDM. No IDM = fake OB.
- Price takes the IDM, comes back into the OB candle (mitigation) = sell. SL just above the OB candle. Target the recent low. OBs use 1:3.
- A later OB whose move never broke past the main OB's move is internal/fake. Don't trade it.

Order flow (bullish; bearish is the mirror):
- Low A makes high B. Pullback B -> C must not break below A. A candle BODY closes above B = bullish order flow. Entry back at B, SL below C, 1:3 with trend.
- C and the break must be different candles: one candle making both is not an order flow.
- The first order flow of a move is the main one. Ones inside it before price breaks past it are internal, not valid.

Trend filter: with-trend setups only (buy OB/OF in bullish structure, sell in bearish), unless a counter-trade is confirmed.

Counter-trade (bearish structure -> counter buy; mirror for sells), looked for on 15m:
- A low gets confirmed (price takes its recent high = IDM). The move that took the IDM makes a high X. Price corrects (without touching the confirmed low, not even a wick), then a BODY closes above X = counter-trade confirmed. Then counter buys from a bullish OB/order flow are allowed, target 1:2, until the next DB/DF.
- Rule 8.5: a counter-trade doesn't count while an unbroken opposite zone (one price reached in the last 5 days, same or higher timeframe) sits on the other side of price. A counter buy under an unbroken sell zone is just a retrace into it. The zone is broken only when a body closes past its stop.

Context (how a trader reads it, top-down):
- If price is coming from a higher-timeframe point of interest (daily FVG filled, 4H OB, an earlier 15m order flow), that side is in control even if low-timeframe structure says otherwise. Setups against it usually only run to internal liquidity (FVGs) and then become liquidity themselves.
- Internal liquidity (FVGs) gets taken first, then external liquidity (recent highs/lows, session highs/lows).
- Asia (05:30-14:30 IST), London (13:30-22:30) and New York (18:30-03:30) session highs and lows are liquidity.
- The bot sends an "OB forming" heads-up as soon as an OB makes its BOS, before the IDM and the mitigation: zone, BOS, IDM and the plan. It is not a trade until the IDM is taken and price comes back into the OB.
- Rule 3d.2: when price sweeps sell-side liquidity (an older swing low), the nearest sell setup above it is not a trade; it is the liquidity the bounce runs on the way to the real zone higher up. Mirror for buys after a buy-side sweep. Classic case: an order flow that becomes valid on the same candle that takes the old low. Rule 3.12: an OB is valid only if its move breaks the previous low (sell) / high (buy): a strong high; otherwise that high is liquidity (the older OB's IDM). The nearest valid OB comes first; mitigation does not kill an OB, only a wick or body past it. 5m is only for entries inside 15m and 1H zones (rule 9.6: the bot ignores a 5m setup unless a same-direction 15m / 1H zone is in play). Rule 3.10: before the entry, an OB fails as soon as price trades past the OB candle with a wick or a body. Rule 8.6: a counter-trade is also confirmed on the current leg. In a bearish trend: price makes a low; a candle body closes above the high that created that low (the last proper swing high before it, two lower highs each side); price bounces to a high X; it pulls back to a higher low that does not take the first low; a body close above X confirms counter-trend buys (bullish is the mirror). It confirms once, and ends when the higher low is taken or a body closes below a later swing low. Dec 15 15m: low 3,652 (05:00), the high that made it 3,667 (03:15) closed above at 05:30, X 3,684.8, higher low 06:45, close above X at 08:00: counter buys confirmed. Dec 14 23:45 was not one: the 22:45 low came from the 21:45 high 3,678.8, never closed above. Rule 8.6b-d: while such a confirmation stands (the structure low stays protected and price is going up by itself), the order flow and OB that form after it are valid counter buys, not a retrace: an unbroken sell zone above does not cancel them while price is still below that zone; the order flow is not OB liquidity; and an OB counts even if its body close past the OB candle comes several candles later, keeping the move and pullback before it. Dec 15 15m: order flow entry 3,684.8 SL 3,668.2; OB 08:30 candle 3,683.4-3,697.1, BOS 10:15 above 3,700.4, IDM 3,691.5. Rule 3.14: an OB's IDM must come from a real pullback after the move's low (sell) / high (buy). If the candle that made the move's extreme is also the only 'correction' (its high is the 'IDM'), there is no IDM yet; the move goes on and the OB waits for a real pullback. Dec 14 15m 20:15: one candle made the low 3,682.26 and the high 3,700.38, so that OB had no IDM. Rule 3.13: on 15m / 5m, when the OB being followed is stale (price ran 3R past it without taking its IDM), the first newer strong OB nearer to price that makes its BOS takes over, and then keeps first priority; internal OBs inside its move do not replace it. Dec 14 15m: the 08:00 sell OB (3,714.5-3,722.96, IDM 3,716.78) took over from the 05:45 OB, whose IDM 3,744.9 was never taken; entry 18:15, then the fall to ~3,651. Rule 3.9: an order flow built from an OB candle (its A is the high (sell) / low (buy) of an OB candle that swept a swing) whose C is that OB's IDM is liquidity, not an entry: price comes back to take that IDM on its way to the OB. Dec 14 15m: the sell order flow A 3,722.02 / C 3,716.78 was the 08:00 OB's IDM, so it is not a trade. Rule 3.8: inside candles (inside the last valid candle) never make an OB's correction. If the only 'pullback' after the OB's move is inside candles, there is no BOS and no IDM, so it is not an OB. Not when that break is a DF (structure flips): then it is the real turn and the zone in charge, like the Dec 10 15m sell order flow 3,730.51 / stop 3,754.88. Dec 14 15m: the sell order flow at ~3,688-3,698 broke on the candle that took the Dec 11 low (~3,684); price bounced through it into the sell OB at ~3,714-3,722 and then fell to ~3,657.
- Rule 3.6: an OB's IDM is the recent high the BOS actually came from (the correction high whose drop body-closed past the move's low), not a small earlier high whose drop never broke. Dec 14 15m: OB 08:00 ~3,714-3,722, low 3,700.5, small high ~3,706.7 is not the IDM; the correction ran to 3,716.8, the drop from there closed below 3,700.5 (BOS), so 3,716.8 is the IDM. Taken at 18:15, sell at the IDM, SL above 3,722, 1:3 hit. The bot only follows one OB per side and can miss a newer OB while it waits on an old stale one; say so honestly if asked.

Timing (6 months of gold data, IST, winter; one hour earlier in US summer for the US times):
- Biggest movement 18:30-21:30, the US session (US data at 19:00, New York open 20:00). London (13:30 onward) is only average for gold. 19:00-19:15 is the most violent 15 minutes: spikes and stop hunts.
- Second window 06:30-08:30 (Asia / Shanghai open).
- Dead: 02:30-04:30 around the daily close and reopen.

The bot: it watches all timeframes, alerts setups that meet the rules, filters counter-trades under unbroken zones, and lets the trader tap "I'm in" to get tracked. It never trades.`;
