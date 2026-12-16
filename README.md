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
