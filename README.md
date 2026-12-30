# BTC trend bot (paper trading)

**Live dashboard: https://jagadeeshkmanne.github.io/btc-trend-bot/**

A trend-following strategy for BTC and ETH, running as a **paper account**: pretend money, no orders sent, no exchange keys.

**Current paper results: [PAPER.md](PAPER.md)**

## The strategy

Checked every 4 hours, on closed candles. BTC decides the state for both coins.

| State | Rule (all must be true) | What the bot holds |
|---|---|---|
| Uptrend | 4h EMA 50 above EMA 200, yesterday's daily EMA 50 above EMA 200, price above its 9-month average | Long 75% BTC + 25% ETH |
| Downtrend | BTC more than 10% below its 35-day high, yesterday's daily MACD below its signal line | Short ETH |
| Waiting | neither | Cash, plus small Keltner breakout trades |

**Sizes**

- Longs are sized by ATR so that a stopped trade costs about 5% of the account. Maximum 2x.
- Shorts are half size (full size when BTC is 20% or more below its 180-day high), reduced when ETH is very volatile. Maximum 1x.
- Keltner trades (4h, 20 EMA ± 2 ATR, with a 200-day trend filter) use a small volatility-based size.

**Exits**

- Longs: stop 3.5 × ATR below entry (12% at most), moved to entry +1% after a gain of 1R. Sell a third at +10R. Sell half if price is 2.2 × its 20-week average. Close when the uptrend rule fails.
- Shorts: stop 6 × ATR above entry (20% at most), then a trailing stop 3.5 × ATR above the lowest low after a gain of 1R. Close when the downtrend rule fails.

Orders are decided on a closed candle and filled at the next candle's open. Costs used: 0.055% fee and 0.05% slippage per fill, and 0.01% funding per 8 hours on longs.

## Back-test

Binance 4h candles, after fees, slippage and funding. Run it yourself with `python -m bot.backtest`.

| Year | Strategy | Worst fall in the year | Hold BTC |
|---|---|---|---|
| 2019 | +89% | −15% | +94% |
| 2020 | +220% | −16% | +302% |
| 2021 | +62% | −16% | +60% |
| 2022 | +56% | −12% | −64% |
| 2023 | +65% | −14% | +156% |
| 2024 | +114% | −14% | +121% |
| 2025 | +51% | −16% | −6% |
| 2026 | +27% | −18% | −44% |

Growth per year 83%, worst fall 18% (August 2018 to December 2026).

**Read this before trusting those numbers**

- The rules were chosen using these same years, so real results will be lower. A realistic plan is about 25% to 35% a year with a worst fall of 30% or more.
- A few long trades produce much of the growth. About 4 months in 10 lose.
- On older BTC data (2013 to 2017) the same idea made money every year, but with a 66% fall in the April 2013 crash.
- Prices are spot. Real futures funding, spreads and fills are not tested. That is what this paper account is for.
- This is not financial advice.

## How the paper account runs

- A GitHub Actions workflow (`.github/workflows/paper.yml`) runs a few minutes after each 4h candle closes: 05:36, 09:36, 13:36, 17:36, 21:36 and 01:36 IST. GitHub can start scheduled runs late.
- Each run downloads all closed 4h candles from Binance's public market-data API and replays the strategy from history. Nothing is stored between runs, so a missed or late run cannot corrupt the account.
- It writes `PAPER.md`, `paper/status.json`, `paper/equity.csv` and `paper/trades.csv`, and commits them.
- The paper account started on 30 December 2026 at 21:30 IST with 10,000 pretend USDT.

To run one update by hand: open the **Actions** tab, choose **paper-bot**, and press **Run workflow**.

## Run it on your computer

```
pip install -r requirements.txt
python -m bot.backtest     # prints the back-test table
python -m bot.paper        # updates PAPER.md and the paper/ files
```

## Files

| File | What it is |
|---|---|
| `bot/strategy.py` | The rules and the engine |
| `bot/data.py` | Candle download |
| `bot/paper.py` | Paper account report |
| `bot/backtest.py` | Back-test table |

The earlier bots, back-test scripts and dashboard are kept on the `archive-old` branch.
