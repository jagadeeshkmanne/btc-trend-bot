"""Print the back-test of the strategy on all available Binance candles:  python -m bot.backtest"""
import pandas as pd

from . import data, strategy


def table(equity, btc):
    rows = []
    for y in sorted(set(equity.index.year)):
        e, prev = equity[equity.index.year == y], equity[equity.index.year < y]
        if len(prev) < strategy.WARMUP_BARS:
            continue
        x = pd.concat([prev.iloc[-1:], e])
        b = btc.c[btc.index.year == y].iloc[-1] / btc.c[btc.index.year < y].iloc[-1] - 1
        rows.append((y, x.iloc[-1] / x.iloc[0] - 1, (x / x.cummax() - 1).min(), b))
    return rows


def main():
    btc, eth = data.candles("BTCUSDT"), data.candles("ETHUSDT")
    res = strategy.run_strategy(btc, eth)
    eq = res["equity"].iloc[strategy.WARMUP_BARS:-1]
    years = len(eq) / strategy.BARS_PER_YEAR
    print(f"Back-test {eq.index[0].date()} to {eq.index[-1].date()} (after fees, slippage and funding)")
    print(f"Growth per year: {(eq.iloc[-1] / eq.iloc[0]) ** (1 / years) - 1:.0%}   worst fall: {(eq / eq.cummax() - 1).min():.0%}")
    print(f"{'year':<6}{'strategy':>10}{'worst fall':>12}{'hold BTC':>10}")
    for y, r, d, b in table(res["equity"].iloc[:-1], btc):
        print(f"{y:<6}{r:>+10.0%}{d:>12.0%}{b:>+10.0%}")
    print("These are back-test results on past data. They do not predict future results.")


if __name__ == "__main__":
    main()
