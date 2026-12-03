"""
bar_probe.py  (v1.0 — 2026-12-02, diagnostic only; writes nothing to the repo)
──────────────────────────────────────────────────────────────────────────────
On 2026-12-02 every price read from ~20:50 ET ended at 12-01, while the 19:26 ET brief had the 12-02 bar.
Hypothesis: from ~20:00 ET Yahoo labels the newest daily bar with the NEXT trading date (Nasdaq / NYSE Arca
23/5 trading; the night session carries the next day's date), and market_time.clip_future_bars then drops
it as a future bar. This prints exactly what Yahoo returns, raw, and what our clip keeps.

Run:  python bar_probe.py    (Actions; prints to the log and the run page)
"""
from __future__ import annotations

import os
import sys

import pandas as pd

sys.path.insert(0, ".")
import market_time as mt  # noqa: E402

TICKERS = ["SPY", "QQQ", "AAPL", "VWEHX", "GLD"]


def show(label: str, df) -> list:
    L = [f"### {label}"]
    if df is None or len(df) == 0:
        return L + ["(empty)", ""]
    idx = pd.DatetimeIndex(df.index)
    L.append(f"index tz: {idx.tz}; rows: {len(df)}")
    tail = df.tail(4)
    for ts, row in tail.iterrows():
        c = row.get("Close") if hasattr(row, "get") else None
        v = row.get("Volume") if hasattr(row, "get") else None
        L.append(f"  {pd.Timestamp(ts)!s:32}  Close {c}  Volume {v}")
    kept = mt.clip_future_bars(df)
    L.append(f"clip keeps last: {pd.Timestamp(kept.index[-1]) if len(kept) else None} "
             f"(dropped {len(df) - len(kept)} row(s))")
    return L + [""]


def main() -> int:
    import yfinance as yf
    now = mt.now_et()
    L = [f"## Bar probe — {now:%Y-%m-%d %H:%M %Z}",
         f"latest_opened_session = {mt.latest_opened_session(now)}; yfinance {yf.__version__}", ""]
    for t in TICKERS:
        try:
            d1 = yf.download(t, period="5d", interval="1d", auto_adjust=True, progress=False, threads=False)
            if isinstance(d1.columns, pd.MultiIndex):
                d1.columns = d1.columns.get_level_values(0)
            L += show(f"{t}: yf.download(period=5d, interval=1d)", d1)
        except Exception as e:
            L += [f"### {t}: download failed {type(e).__name__}: {e}", ""]
        try:
            h = yf.Ticker(t).history(period="5d", interval="1d", auto_adjust=True)
            L += show(f"{t}: Ticker.history(period=5d)", h)
        except Exception as e:
            L += [f"### {t}: history failed {type(e).__name__}: {e}", ""]
    try:
        h1 = yf.Ticker("SPY").history(period="2d", interval="60m", prepost=True)
        L += ["### SPY hourly bars incl. pre/post (last 6)"]
        for ts, row in h1.tail(6).iterrows():
            L.append(f"  {pd.Timestamp(ts)!s:32}  Close {row['Close']:.2f}  Volume {row['Volume']}")
    except Exception as e:
        L.append(f"hourly failed {type(e).__name__}: {e}")
    out = "\n".join(L)
    print(out)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write(out + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
