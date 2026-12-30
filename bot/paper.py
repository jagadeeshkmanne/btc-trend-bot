"""Paper trading run:  python -m bot.paper

Downloads closed 4h candles, replays the strategy from history (so there is no state to corrupt),
and writes the paper account's results since PAPER_START into paper/ and PAPER.md.
No orders are sent anywhere. No exchange keys are used.
"""
import json
import pathlib
import time

import pandas as pd

from . import data, strategy

PAPER_START = pd.Timestamp("2026-12-30 16:00")      # first 4h candle traded by the paper account (UTC)
START_VALUE = 10_000.0                               # pretend USDT
OUT = pathlib.Path("paper")
IST = pd.Timedelta(hours=5, minutes=30)


def ist(t):
    return (t + IST).strftime("%d %b %Y %H:%M") + " IST"


def fmt_pct(x):
    return f"{x:+.2%}"


def merge(rows, keys):
    """The two sub-accounts take the same ETH shorts; show those once, for the whole account."""
    out = {}
    for r in rows:
        k = tuple(r[x] for x in keys)
        if k in out:
            out[k]["account_share"] += r["account_share"]
        else:
            out[k] = dict(r)
    return list(out.values())


def build(now_ms=None):
    btc = data.with_next_open(data.candles("BTCUSDT", now_ms))
    eth = data.with_next_open(data.candles("ETHUSDT", now_ms))
    eth = eth[eth.index <= btc.index[-1]]
    res = strategy.run_strategy(btc, eth)
    idx = res["index"]
    last = idx[-2]                                   # last closed candle (its open time)
    pending_time = idx[-1]                           # orders decided on `last` fill at this candle's open
    eq = res["equity"].iloc[:-1]
    started = last >= PAPER_START
    base = eq[eq.index < PAPER_START].iloc[-1]
    value = START_VALUE * eq[eq.index >= PAPER_START] / base if started else pd.Series(dtype=float)
    sig = res["signals"]
    state = "uptrend" if sig["up"][-2] else "downtrend" if sig["down"][-2] else "waiting"

    positions, trades = [], []
    for sym, acc in res["accounts"].items():
        w = acc["weight"]
        p = acc["position"]
        if p:
            positions.append({
                "account_share": w, "side": "long" if p["side"] == "L" else "short", "coin": p["sym"],
                "size_x": round(float(p["size_x"]), 3), "entry_price": round(float(p["entry0"]), 2), "stop_price": round(float(p["stop"]), 2),
                "opened": str(p["time"]), "pending": bool(p["time"] == pending_time),
            })
        for t in acc["trades"]:
            if t["exit_time"] >= PAPER_START:
                trades.append({**t, "account_share": w, "pending": bool(t["exit_time"] == pending_time)})
    positions, trades = merge(positions, ("side", "coin", "opened", "entry_price")), merge(trades, ("entry_time", "exit_time", "side", "coin"))
    kelt = {s: round(float(v.iloc[-2]), 3) for s, v in res["keltner_position"].items()}
    kelt = {s: v * strategy.KELT_WEIGHT / 2 for s, v in kelt.items() if v != 0}

    d = sig["detail"].iloc[-2]
    gap = lambda a, b: float(a / b - 1)
    drop = gap(d.price, d.high35)
    conditions = {
        "long": [
            {"name": "4-hour trend is up", "what": "4-hour EMA 50", "met": bool(d.ema50_4h > d.ema200_4h),
             "now": f"{d.ema50_4h:,.0f}", "need": f"above {d.ema200_4h:,.0f} (the 4-hour EMA 200)"},
            {"name": "Daily trend is up", "what": "Daily EMA 50", "met": bool(d.ema50_1d > d.ema200_1d),
             "now": f"{d.ema50_1d:,.0f}", "need": f"above {d.ema200_1d:,.0f} (the daily EMA 200)"},
            {"name": "Price is above its 9-month average", "what": "BTC price", "met": bool(d.price > d.macro_avg),
             "now": f"{d.price:,.0f}", "need": f"above {d.macro_avg:,.0f} (the 9-month average)"},
        ],
        "short": [
            {"name": "BTC has fallen from its recent high", "what": "Fall from the 35-day high", "met": bool(drop < -strategy.DROP_FROM_HIGH),
             "now": f"{-drop:.1%} (price {d.price:,.0f}, high {d.high35:,.0f})", "need": f"more than {strategy.DROP_FROM_HIGH:.0%}"},
            {"name": "Daily momentum is falling", "what": "Daily MACD", "met": bool(d.macd_1d < d.macd_signal_1d),
             "now": f"{d.macd_1d:,.0f}", "need": f"below {d.macd_signal_1d:,.0f} (its signal line)"},
        ],
    }
    assert all(c["met"] for c in conditions["long"]) == bool(sig["up"][-2])
    assert all(c["met"] for c in conditions["short"]) == bool(sig["down"][-2])

    status = {
        "updated_utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime()),
        "last_closed_candle_utc": str(last + pd.Timedelta(hours=4)),
        "paper_start_utc": str(PAPER_START),
        "started": bool(started),
        "state": state,
        "value": round(float(value.iloc[-1]), 2) if started else START_VALUE,
        "return_since_start": float(value.iloc[-1] / START_VALUE - 1) if started else 0.0,
        "worst_fall_since_start": float((value / value.cummax().clip(lower=START_VALUE) - 1).min()) if started else 0.0,
        "btc_price": float(btc.c.iloc[-2]),
        "eth_price": float(eth.c.iloc[-2]),
        "btc_since_start": float(btc.c.iloc[-2] / btc.c[btc.index < PAPER_START].iloc[-1] - 1) if started else 0.0,
        "conditions": conditions,
        "positions": positions,
        "keltner_positions_x": kelt,
    }
    equity = pd.DataFrame({"value": value.round(2), "btc": btc.c.reindex(value.index), "eth": eth.c.reindex(value.index)}) if started else pd.DataFrame()
    return status, equity, sorted(trades, key=lambda t: t["exit_time"])


def write(status, equity, trades):
    OUT.mkdir(exist_ok=True)
    (OUT / "status.json").write_text(json.dumps(status, indent=2) + "\n")
    if len(equity):
        equity.rename_axis("candle_open_utc").to_csv(OUT / "equity.csv")
    pd.DataFrame(trades).to_csv(OUT / "trades.csv", index=False)

    L = ["# Paper account", "",
         "Pretend money only. No orders are sent and no exchange keys are used.", "",
         f"Updated {ist(pd.Timestamp(status['updated_utc']))}, using candles closed up to {ist(pd.Timestamp(status['last_closed_candle_utc']))}.", ""]
    if not status["started"]:
        L += [f"The paper account starts at {ist(PAPER_START)}. Nothing to show yet.", ""]
    L += ["| | |", "|---|---|",
          f"| Started | {ist(PAPER_START)} with {START_VALUE:,.0f} USDT |",
          f"| Value now | {status['value']:,.2f} USDT |",
          f"| Return since start | {fmt_pct(status['return_since_start'])} |",
          f"| Worst fall since start | {status['worst_fall_since_start']:.2%} |",
          f"| BTC since start | {fmt_pct(status['btc_since_start'])} |",
          f"| Market state | {status['state']} |",
          f"| BTC / ETH price | {status['btc_price']:,.0f} / {status['eth_price']:,.0f} |", ""]
    for side, title in (("long", "Conditions to go long BTC and ETH"), ("short", "Conditions to short ETH")):
        rows = status["conditions"][side]
        L += [f"## {title} ({sum(c['met'] for c in rows)} of {len(rows)} met)", "", "| Met | Condition | Now | Needed |", "|---|---|---|---|"]
        L += [f"| {'yes' if c['met'] else 'no'} | {c['name']} | {c['what']}: {c['now']} | {c['need']} |" for c in rows] + [""]
    L += ["## Open positions", ""]
    if status["positions"] or status["keltner_positions_x"]:
        L += ["| Part of account | Side | Coin | Size | Entry | Stop | Opened | Note |", "|---|---|---|---|---|---|---|---|"]
        for p in status["positions"]:
            note = "decided on the last candle; fills at the next open" if p["pending"] else ""
            L.append(f"| {p['account_share']:.0%} | {p['side']} | {p['coin']} | {p['size_x']:.2f}x | {p['entry_price']:,.2f} | {p['stop_price']:,.2f} | {ist(pd.Timestamp(p['opened']))} | {note} |")
        for s, v in status["keltner_positions_x"].items():
            L.append(f"| whole | {'long' if v > 0 else 'short'} | {s} | {abs(v):.2f}x | | | | Keltner trade while waiting |")
    else:
        L.append("None. The account is in cash.")
    L += ["", "## Closed trades since the start", ""]
    if trades:
        L += ["| Closed | Part of account | Side | Coin | Size | Entry | Exit | Result on that part | Reason |", "|---|---|---|---|---|---|---|---|---|"]
        for t in reversed(trades):
            note = " (fills at the next open)" if t["pending"] else ""
            L.append(f"| {ist(t['exit_time'])} | {t['account_share']:.0%} | {t['side']} | {t['coin']} | {t['size_x']:.2f}x | {t['entry_price']:,.2f} | {t['exit_price']:,.2f} | {fmt_pct(t['account_result'])} | {'trailing stop' if t['reason'] == 'stop' and t['account_result'] > 0 else t['reason']}{note} |")
    else:
        L.append("None yet.")
    L += ["", "Keltner trades while waiting are included in the account value but not listed one by one.",
          "Files: `paper/status.json`, `paper/equity.csv`, `paper/trades.csv`.", ""]
    pathlib.Path("PAPER.md").write_text("\n".join(L))


def pos_key(p):
    return (p["side"], p["coin"], str(p["opened"]))


def trade_key(t):
    return (str(t["entry_time"]), str(t["exit_time"]), str(t["side"]), str(t["coin"]))


def previous():
    """Positions and closed trades written by the last run, so that only new ones raise an alert."""
    try:
        old_pos = {pos_key(p) for p in json.loads((OUT / "status.json").read_text())["positions"]}
    except (OSError, ValueError, KeyError):
        return None, None
    try:
        old_trades = {trade_key(t) for t in pd.read_csv(OUT / "trades.csv").to_dict("records")}
    except (OSError, ValueError):
        old_trades = set()
    return old_pos, old_trades


def alerts(status, trades, old_pos, old_trades):
    """One line per trade opened or closed since the last run."""
    lines = []
    for p in status["positions"]:
        if pos_key(p) not in old_pos:
            when = "opens at the next 4-hour candle" if p["pending"] else f"opened {ist(pd.Timestamp(p['opened']))}"
            lines.append(f"OPENED {p['side']} {p['coin']}: {p['account_share']:.0%} of the account at {p['size_x']:.2f}x, "
                         f"entry {p['entry_price']:,.2f}, stop {p['stop_price']:,.2f} ({when})")
    for t in trades:
        if trade_key(t) not in old_trades:
            why = "trailing stop" if t["reason"] == "stop" and t["account_result"] > 0 else t["reason"]
            when = "closes at the next 4-hour candle" if t["pending"] else f"closed {ist(t['exit_time'])}"
            lines.append(f"CLOSED {t['side']} {t['coin']}: {fmt_pct(t['account_result'])} on {t['account_share']:.0%} of the account, "
                         f"entry {t['entry_price']:,.2f}, exit {t['exit_price']:,.2f}, reason: {why} ({when})")
    return lines


def main():
    old_pos, old_trades = previous()
    status, equity, trades = build()
    write(status, equity, trades)
    lines = alerts(status, trades, old_pos, old_trades) if old_pos is not None else []
    note = OUT / "alert.md"
    if lines:
        title = ("Paper trade: " + "; ".join(x.split(":")[0].title() for x in lines))[:120]
        body = "\n".join("- " + x for x in lines) + (
            f"\n\nAccount value {status['value']:,.2f} USDT ({fmt_pct(status['return_since_start'])} since the start). "
            "Pretend money only, no orders are sent.\n\nDashboard: https://jagadeeshkmanne.github.io/btc-trend-bot/\n")
        note.write_text(title + "\n" + body)
    elif note.exists():
        note.unlink()
    print(json.dumps({k: status[k] for k in ("last_closed_candle_utc", "state", "value", "return_since_start", "positions", "keltner_positions_x")}, indent=2))
    print("alerts:", lines or "none")


if __name__ == "__main__":
    main()
