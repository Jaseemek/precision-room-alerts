# Precision Room alert bot

Checks XAUUSD on 15m, 5m and 1H every 5 minutes and sends a Telegram message when an order block or
order flow from the rulebook is **ready** (every condition met) or **entered**. Same rules as the
Precision Room TradingView indicator (`engine.py` is a line-by-line port). Analysis only: it never trades.

Runs free on GitHub Actions, started on time by a free cron-job.org job (every 5 minutes, 20 seconds after each candle closes). Prices come from a free Twelve Data account (XAU/USD 5m; 15m and 1H are built from it).

## Settings (GitHub → repository → Settings → Secrets and variables → Actions)
- `TWELVEDATA_KEY`: twelvedata.com → sign up (free) → API keys
- `TELEGRAM_TOKEN`: from @BotFather
- `TELEGRAM_CHAT_ID`: your chat id with the bot

## Local test
    TWELVEDATA_KEY=... DRY_RUN=1 python3 run.py

## On-time trigger (cron-job.org)
POST `https://api.github.com/repos/<owner>/<repo>/actions/workflows/alerts.yml/dispatches`
with body `{"ref":"main"}` and headers `Authorization: Bearer <fine-grained token, Actions: read and write, this repo only>`,
`Accept: application/vnd.github+json`. Schedule: every 5 minutes, at second 20 if offered.

## Chart watch list (`watch.json`)
An OB you see on the TradingView chart that the bot's own price feed did not form (Dec 16: the 13:00 sell OB). Add it to
`watch.json` with its IDM, entry, stop and target (IST times); the bot then sends "IDM taken", "entry" and the result to
Telegram, like its own setups. Prices are the chart's.

## The trader's chart checks (`golden.py`)
Every OB the trader marked on a chart is a check: `python3 golden.py` (saved prices) or `python3 golden.py --refresh`.
GitHub runs it on every push. PASS = the bot finds the trader's OB, candle, zone and IDM; KNOWN = a difference we
understand (reported, not failing); FAIL = a change broke something the trader taught.

## Top-down note (Dec 17)
Every run the bot reads the daily and 4H the way the trader does: structure, IDM taken or not, and the 4H / daily zone
price is coming from (reached, not broken) with its target. Both stories are kept; the side they point to is the side to
look for on 15m / 5m. Rule 9.7: a 15m OB the other way that sits inside a 1H OB and is not broken by a wick or a body
holds back counter-trend setups toward it. The bot sends a 🧭 note when the favoured side, the zones or the level to wait
for change, and answers "top-down?" in the chat.

## Replay
`python3 replay.py` replays the last 12 weeks (`--one` one position at a time, `--set NAME=value` to try an engine
setting, `--list` every trade). Prices are cached in `.replay_prices.json` (`--refresh` downloads them again).

## Daily brief (Dec 17)
Once a trading day (first run after 12:00 IST) the bot sends a 📊 image card: a 1H chart with the zones that matter, one
short sentence each for Daily, 4H, 1H and 15m, and the plan. The same card is used for the 🧭 top-down note when the
picture changes. Drawn by `cardimg.py` (matplotlib, see `requirements.txt`); if drawing fails, the text card goes out.
Extra recipients: the `BRIEF_CHATS` secret (comma-separated Telegram chat ids).
