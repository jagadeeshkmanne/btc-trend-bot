"""BTC trend bot: strategy rules.

One signal (from BTC, on closed 4h candles) decides the state:
  UPTREND   -> long 75% BTC + 25% ETH, each sized by ATR (5% risk per trade, max 2x)
  DOWNTREND -> short ETH, sized by ETH volatility (max 1x)
  otherwise -> cash, with small Keltner breakout trades on BTC and ETH

Decisions are made on a closed candle and filled at the next candle's open.
Stops are checked inside each candle. Costs: fee + slippage on every fill, funding on longs.
"""
import numpy as np
import pandas as pd

BARS_PER_DAY = 6                      # 4h candles
BARS_PER_YEAR = 2191.5
FEE = 0.00055                         # per fill
SLIP = 0.0005                         # per fill
FUNDING_PER_BAR = 0.0001 / 2          # 0.01% per 8h, charged on longs
WARMUP_BARS = 12 * 30 * BARS_PER_DAY + 10

# long side
LONG_WEIGHTS = {"BTC": 0.75, "ETH": 0.25}
LONG_STOP_ATR = 3.5
LONG_STOP_MAX = 0.12
LONG_RISK = 0.05                      # account share lost if a long is stopped
LONG_MAX_SIZE = 2.0
SELL_THIRD_AT_R = 10.0
PARABOLIC_MULT = 2.2                  # sell half when price > 2.2 x 20-week average
# short side
SHORT_SYMBOL = "ETH"
SHORT_STOP_ATR = 6.0
SHORT_STOP_MAX = 0.20
SHORT_TRAIL_ATR = 3.5
SHORT_VOL_TARGET = 0.42
# trend rule
DROP_FROM_HIGH = 0.10
DROP_LOOKBACK_DAYS = 35
MACRO_MONTHS = 9
# Keltner trades while waiting
KELT_WEIGHT = 0.5
KELT_FEE = 0.00105
KELT_BAND = 0.2


def ema(x, n):
    return x.ewm(span=n, adjust=False).mean()


def true_range(d):
    pc = d.c.shift()
    return pd.concat([d.h - d.l, (d.h - pc).abs(), (d.l - pc).abs()], axis=1).max(axis=1)


def atr(d, n=14):
    return true_range(d).ewm(span=n, adjust=False).mean()


def atr_wilder(d, n):
    return true_range(d).ewm(alpha=1 / n, adjust=False).mean()


def trend_signals(btc):
    """Uptrend / downtrend flags from BTC 4h candles. Daily values come from the last finished day."""
    c = btc.c
    e50, e200 = ema(c, 50), ema(c, 200)
    macro = c.rolling(MACRO_MONTHS * 30 * BARS_PER_DAY).mean().shift(1)
    week20 = c.rolling(140 * BARS_PER_DAY).mean().shift(1)
    high35 = c.rolling(DROP_LOOKBACK_DAYS * BARS_PER_DAY).max().shift(1)
    high180 = c.rolling(180 * BARS_PER_DAY).max().shift(1)
    daily = c.resample("1D").last().dropna()
    day = btc.index.normalize()
    d_up = (ema(daily, 50) > ema(daily, 200)).shift(1).reindex(day).values
    macd = ema(daily, 12) - ema(daily, 26)
    d_down = (macd < ema(macd, 9)).shift(1).reindex(day).values
    up = (e50 > e200).values & (d_up == True) & (c > macro).values            # noqa: E712
    down = (c / high35 - 1 < -DROP_FROM_HIGH).values & (d_down == True)        # noqa: E712
    deep = (c / high180 - 1).fillna(0).values <= -0.20
    signal = ema(macd, 9)
    detail = pd.DataFrame({
        "price": c, "ema50_4h": e50, "ema200_4h": e200, "macro_avg": macro, "high35": high35,
        "ema50_1d": ema(daily, 50).shift(1).reindex(day).values, "ema200_1d": ema(daily, 200).shift(1).reindex(day).values,
        "macd_1d": macd.shift(1).reindex(day).values, "macd_signal_1d": signal.shift(1).reindex(day).values,
    }, index=btc.index)
    return {
        "detail": detail,
        "up": up,
        "down": down,
        "short_tier": np.where(deep, 1.0, 0.5),
        "parabolic": (c > PARABOLIC_MULT * week20).values,
    }


def long_size(coin, idx):
    """ATR sizing: a stopped long costs about LONG_RISK of the account."""
    d = coin.reindex(idx)
    a = atr(coin).reindex(idx).values
    stop_dist = np.minimum(LONG_STOP_ATR * a / d.c.values, LONG_STOP_MAX)
    return np.nan_to_num(np.clip(LONG_RISK / stop_dist, 0, LONG_MAX_SIZE), nan=1.0)


def short_size(eth, idx):
    vol = (eth.c.pct_change().rolling(180).std() * np.sqrt(BARS_PER_YEAR)).reindex(idx)
    return (SHORT_VOL_TARGET / vol).clip(upper=1).fillna(1).values


def run_account(btc, coins, long_sym, sig, lsize, ssize):
    """One sub-account: longs in `long_sym`, shorts in ETH. Returns (equity Series, trades list, open position or None)."""
    idx = btc.index
    px = {s: {k: coins[s][k].reindex(idx).values for k in "ohlc"} for s in coins}
    at = {s: atr(coins[s]).reindex(idx).values for s in coins}
    up, down, tier, parab = sig["up"], sig["down"], sig["short_tier"], sig["parabolic"]
    n = len(idx)
    bal = 1.0
    pos = None
    arm_long = arm_short = True
    eq = np.ones(n)
    trades = []

    def close(price, i, why):
        nonlocal bal, pos
        d = 1 if pos["side"] == "L" else -1
        bal += d * pos["qty"] * (price - pos["entry"]) - FEE * pos["qty"] * price
        trades.append({
            "entry_time": pos["time"], "exit_time": idx[i], "side": "long" if d == 1 else "short", "coin": pos["sym"],
            "entry_price": pos["entry0"], "exit_price": price, "size_x": pos["size_x"],
            "account_result": bal / pos["bal0"] - 1, "reason": why,
        })
        pos = None

    def sell_part(frac, price):
        nonlocal bal
        q = pos["qty"] * frac
        bal += q * (price - pos["entry"]) - FEE * q * price
        pos["qty"] -= q

    for i in range(WARMUP_BARS, n - 1):
        # 1. inside candle i: funding and stops
        if pos:
            X = px[pos["sym"]]
            if pos["side"] == "L":
                bal -= pos["qty"] * X["c"][i] * FUNDING_PER_BAR
                if X["l"][i] <= pos["stop"]:
                    close(min(pos["stop"], X["o"][i]) * (1 - SLIP), i, "stop")
            elif X["h"][i] >= pos["stop"]:
                close(max(pos["stop"], X["o"][i]) * (1 + SLIP), i, "stop")
        if not up[i]:
            arm_long = True
        if not down[i]:
            arm_short = True
        # 2. at the close of candle i: manage the open trade (orders fill at the open of i+1)
        if pos:
            X = px[pos["sym"]]
            d = 1 if pos["side"] == "L" else -1
            last, nxt = X["c"][i], X["o"][i + 1]
            gain_r = d * (last - pos["entry"]) / pos["R"]
            if (d == 1 and not up[i]) or (d == -1 and not down[i]):
                close(nxt * (1 - SLIP * d), i + 1, "trend ended")
            else:
                if gain_r >= 1:                                   # break-even: stop to entry +1%
                    v = pos["entry"] * (1 + 0.01 * d)
                    pos["stop"] = max(pos["stop"], v) if d == 1 else min(pos["stop"], v)
                if d == -1:
                    pos["low"] = min(pos["low"], X["l"][i])
                    if gain_r >= 1:
                        pos["stop"] = min(pos["stop"], pos["low"] + SHORT_TRAIL_ATR * at[pos["sym"]][i])
                if d == 1 and not pos["sold_third"] and gain_r >= SELL_THIRD_AT_R:
                    sell_part(0.33, nxt * (1 - SLIP))
                    pos["sold_third"] = True
                if d == 1 and not pos["sold_half"] and parab[i]:
                    sell_part(0.5, nxt * (1 - SLIP))
                    pos["sold_half"] = True
        # 3. at the close of candle i: new entries
        if not pos:
            start_bal = bal
            if up[i] and arm_long:
                c0, a0 = px[long_sym]["c"][i], at[long_sym][i]
                stop = max(c0 - LONG_STOP_ATR * a0, c0 * (1 - LONG_STOP_MAX)) if c0 == c0 and a0 == a0 else np.nan
                if c0 > stop:
                    fill = px[long_sym]["o"][i + 1] * (1 + SLIP)
                    notional = start_bal * lsize[i]
                    bal -= FEE * notional
                    pos = dict(side="L", sym=long_sym, qty=notional / fill, entry=fill, entry0=fill, stop=stop, R=fill - stop,
                               sold_third=False, sold_half=False, bal0=start_bal, time=idx[i + 1], size_x=lsize[i])
                    arm_long = False
            elif down[i] and arm_short:
                s = SHORT_SYMBOL
                c0, a0 = px[s]["c"][i], at[s][i]
                if c0 == c0 and a0 == a0:
                    stop = min(c0 + SHORT_STOP_ATR * a0, c0 * (1 + SHORT_STOP_MAX))
                    fill = px[s]["o"][i + 1] * (1 - SLIP)
                    size = tier[i] * ssize[i]
                    notional = start_bal * size
                    bal -= FEE * notional
                    pos = dict(side="S", sym=s, qty=notional / fill, entry=fill, entry0=fill, stop=stop, R=stop - fill,
                               sold_third=False, sold_half=False, low=c0, bal0=start_bal, time=idx[i + 1], size_x=size)
                    arm_short = False
        mark = bal
        if pos:
            mark += (1 if pos["side"] == "L" else -1) * pos["qty"] * (px[pos["sym"]]["c"][i] - pos["entry"])
        eq[i] = mark
    eq[-1] = eq[-2]
    return pd.Series(eq, index=idx), trades, pos


def keltner_returns(coin, idx, flat):
    """Keltner 4h breakout with the 200-day filter and volatility size, traded only while the main strategy is in cash."""
    c = coin.c
    mid = ema(c, 20)
    width = 2 * atr_wilder(coin, 10)
    le, se, lx, sx = (c > mid + width).values, (c < mid - width).values, (c < mid).values, (c > mid).values
    state = np.zeros(len(c))
    s = 0
    for i in range(len(c)):
        if s == 1 and lx[i]:
            s = 0
        if s == -1 and sx[i]:
            s = 0
        if le[i]:
            s = 1
        elif se[i]:
            s = -1
        state[i] = s
    daily = c.resample("1D").last().dropna()
    ma = daily.rolling(200).mean()
    day = coin.index.normalize()
    ok_long = (daily > ma).shift(1).reindex(day).set_axis(coin.index)
    ok_short = ((daily < ma) & (ma < ma.shift(5))).shift(1).reindex(day).set_axis(coin.index)
    size = (0.4 / (daily.pct_change().rolling(30).std() * np.sqrt(365))).clip(upper=1).shift(1).reindex(day).set_axis(coin.index)
    t = pd.Series(state, index=coin.index)
    t = t.where(~((t > 0) & ~(ok_long == True)), 0).where(~((t < 0) & ~(ok_short == True)), 0)   # noqa: E712
    t = (t * size).fillna(0)
    waiting = flat.reindex(coin.index, method="ffill").fillna(False)
    want = (t * waiting).values
    held = np.zeros(len(want))
    cur = 0.0
    for i in range(len(want)):
        if abs(want[i] - cur) > KELT_BAND or (want[i] == 0 and cur != 0) or want[i] * cur < 0:
            cur = want[i]
        held[i] = cur
    target = pd.Series(held, index=coin.index)           # position decided at each close
    p = target.shift(1).fillna(0)                        # held from the next open
    r = (p * (coin.o.shift(-1) / coin.o - 1) - p.diff().abs().fillna(0) * KELT_FEE - p.clip(lower=0) * FUNDING_PER_BAR).fillna(0)
    return r.reindex(idx).fillna(0), target.reindex(idx).fillna(0)


def run_strategy(btc, eth):
    """Full strategy on 4h candles. Returns a dict with the combined equity curve and all details."""
    idx = btc.index
    coins = {"BTC": btc, "ETH": eth}
    sig = trend_signals(btc)
    ssz = short_size(eth, idx)
    accounts = {}
    main_ret = 0
    for sym, w in LONG_WEIGHTS.items():
        e, trades, pos = run_account(btc, coins, sym, sig, long_size(coins[sym], idx), ssz)
        accounts[sym] = {"equity": e, "trades": trades, "position": pos, "weight": w}
        main_ret = main_ret + w * e.pct_change().fillna(0)
    flat = (main_ret == 0) & (main_ret.shift(1).fillna(0) == 0)
    kb, kb_pos = keltner_returns(btc, idx, flat)
    ke, ke_pos = keltner_returns(eth, idx, flat)
    kelt_ret = (kb + ke) / 2
    total = (1 + main_ret + KELT_WEIGHT * kelt_ret).cumprod()
    return {"equity": total, "main_ret": main_ret, "kelt_ret": kelt_ret, "accounts": accounts, "signals": sig,
            "keltner_position": {"BTC": kb_pos, "ETH": ke_pos}, "index": idx}
