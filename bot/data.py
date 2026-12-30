"""Download closed 4h candles from Binance's public market-data API (no account or keys needed)."""
import time

import pandas as pd
import requests

HOSTS = ["https://data-api.binance.vision", "https://api.binance.com"]
FIRST_CANDLE_MS = 1502928000000          # 17 Aug 2017
BAR_MS = 4 * 3600 * 1000


def _get(path, params):
    last = None
    for attempt in range(4):
        for host in HOSTS:
            try:
                r = requests.get(host + path, params=params, timeout=30)
                if r.status_code == 200:
                    return r.json()
                last = f"{host}: HTTP {r.status_code}"
            except requests.RequestException as e:      # network trouble: try the next host, then wait
                last = f"{host}: {e}"
        time.sleep(2 + 3 * attempt)
    raise RuntimeError(f"Binance market data not reachable ({last})")


def candles(symbol, now_ms=None):
    """All closed 4h candles for `symbol` as a DataFrame indexed by open time (UTC), columns o h l c."""
    now_ms = now_ms or int(time.time() * 1000)
    rows, start = [], FIRST_CANDLE_MS
    while True:
        part = _get("/api/v3/klines", {"symbol": symbol, "interval": "4h", "startTime": start, "limit": 1000})
        if not part:
            break
        rows += part
        start = part[-1][0] + 1
        if len(part) < 1000:
            break
        time.sleep(0.15)
    d = pd.DataFrame([r[:7] for r in rows], columns=["t", "o", "h", "l", "c", "v", "close_t"]).astype(float)
    d = d[d.close_t < now_ms].drop_duplicates("t")                    # keep finished candles only
    d.index = pd.to_datetime(d.t.astype("int64"), unit="ms")
    return d[["o", "h", "l", "c"]]


def with_next_open(d):
    """Add one placeholder candle priced at the last close, so orders decided on the last closed candle can be shown.
    Their real fill price is the next candle's open, which the next run will use."""
    last = d.iloc[-1]
    nxt = pd.DataFrame({"o": [last.c], "h": [last.c], "l": [last.c], "c": [last.c]}, index=[d.index[-1] + pd.Timedelta(hours=4)])
    return pd.concat([d, nxt])
