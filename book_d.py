"""book_d.py  (v1.1 — 2026-12-29)
─────────────────────────────────
BOOK D — "SMALL STAKE, BIG UPSIDE", PAPER ONLY. Separate from Books A, B, C and the swing book; nothing here writes to
them, the brief, alerts or orders. Rules and bars: claude/book_d_lab_2026-12-29.md (fixed before any run).

Idea: start small, wait for proof, then press with profits. Proof is a quarterly report FILED after the entry that shows
a clear step-up in sales or earnings while the price holds its gain.

  D0  starter only (control)
  D1  press on proof with shares
  D2  press on proof with a long-dated call where one whole contract fits, otherwise shares
  DP  press early, at the first close 1.5R up, with shares          (v1.1, claude/book_d_lab2_2026-12-29.md)
  E1  press early with calls where one contract fits, otherwise shares
book_d_wide.py runs the same record on all US stocks, in its own folder.

simulate() is the whole book; book_d_lab.py runs the same function on history. The paper record is kept forward only: each
session is booked once and saved in state.json; the next night continues from there and never recomputes the past. Dividends
and splits only rescale what is held (its value does not change). Call prices are modelled; when Yahoo has a quote for a
held call it is recorded beside the model price as a check.

Data failure is not a signal: when prices for the session are not complete, or a held stock has no price, nothing is booked;
the next run books every missed session in order.

Run:  python book_d.py             (Book D workflow, after the daily brief)
      python book_d.py --selftest
"""
from __future__ import annotations

import json
import math
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

import lever_lab as ll
import lm1_lab as lm

VERSION = "v1.1"
RECORD_START = "2026-12-31"                        # first decisions; first possible trade is the next session
FETCH_START = "2025-03-01"                         # a year of strength ranks and a rising 200-day before the start
START = 10_000.0
SLOTS, SECTOR_MAX = 6, 3
STARTER_PCT, RISK_PCT, MAX_STOP_PCT = 10.0, 1.0, 10.0
STOP_ATR, DISASTER_ATR, RS_MIN, RS_EXIT, TICK = 2.0, 1.0, 80.0, 50.0, 0.01
PROOF_R, PRICE_R, PRESS_ATR, POS_CAP_PCT = 1.0, 1.5, 3.0, 30.0
SALES_MIN, SALES_STEP, EPS_MIN, PROOF_AGE = 0.10, 0.05, 0.25, 60
CALL_DAYS, CALL_MIN_DAYS, CALL_PCT, CALL_TOTAL_PCT, CALL_SPREAD = 365, 90, 5.0, 15.0, 0.04
CALL_MA = 100
CALL_OTM = (0.0, 0.05, 0.10, 0.15, 0.20, 0.25, 0.30)
COST, SLIP = 5.0 / 1e4, 10.0 / 1e4
LIFE_USD, LIFE_PCT, LIVES, FLOOR_KEEP, REST = 2_500.0, 25.0, 4, 0.65, 20
LINES = {"D0": {"press": None}, "D1": {"press": "proof"}, "D2": {"press": "proof", "calls": True}, "DP": {"press": "price"}, "E1": {"press": "price", "calls": True}}
WORDS = {"D0": "Starter only", "D1": "Press on proof, shares", "D2": "Press on proof, calls", "DP": "Press early, shares", "E1": "Press early, calls"}
OUT_DIR, LOG_DIR = Path("data/book_d"), Path("logs/book_d")
MIN_COVER = 0.90
GAP = 5                         # a stock without a price for this many sessions is sold at its last price
MIN_PRICE = 10.0                # as traded
JUMP = 0.35                     # a bigger move on the newest day waits one session: Yahoo can apply a split a day late


# ── proof ───────────────────────────────────────────────────────────────────

def _yoy(q: pd.DataFrame, splits: Optional[pd.Series] = None) -> list:
    """[(end, filed, value, year-earlier value)] for each quarter, using only what was filed by its own filing date."""
    out = []
    q = q.sort_values("end")
    ends, filed, vals = list(q["end"]), list(q["filed"]), list(q["val"].astype(float))
    for i, e in enumerate(ends):
        b = [j for j in range(i) if abs((ends[j] - (e - pd.Timedelta(days=365))).days) <= 20 and filed[j] <= filed[i]]
        if b:
            j, f_ = b[-1], 1.0
            if splits is not None and len(splits):                # per-share figures: put the older one on today's share count
                f_ = float(np.prod(splits[(splits.index > filed[j]) & (splits.index <= filed[i])]))
            out.append((e, filed[i], vals[i], vals[j] / f_))
    return out


def proofs_for(rev: pd.DataFrame, eps: pd.DataFrame, step: float = SALES_STEP, splits: Optional[pd.Series] = None) -> list:
    """[(filed, quarter end, text)] of the reports that count as proof, oldest first."""
    found = {}
    for kind, q in (("sales", rev), ("earnings", eps)):
        if q is None or len(q) == 0:
            continue
        if kind == "earnings" and splits is not None and len(splits) and "derived" in q:       # full year minus nine months, reported on two different share counts
            mixed = [bool(d) and bool(((splits.index > e - pd.Timedelta(days=95)) & (splits.index <= f)).any()) for d, e, f in zip(q["derived"], q["end"], q["filed"])]
            q = q[~np.array(mixed)]
        g = _yoy(q, splits if kind == "earnings" else None)
        for (e0, f0, v0, b0), (e1, f1, v1, b1) in zip(g, g[1:]):
            if not 60 <= (e1 - e0).days <= 120 or f0 > f1 or not 0 <= (f1 - e1).days <= 140 or b0 <= 0 or b1 <= 0:
                continue                                          # consecutive quarters, prompt filing, real bases
            g0, g1 = v0 / b0 - 1, v1 / b1 - 1
            ok = (g1 >= SALES_MIN - 1e-12 and g1 - g0 >= step - 1e-12) if kind == "sales" else (v1 > 0 and g1 >= EPS_MIN - 1e-12 and g1 > g0)
            if ok:
                found.setdefault((f1, e1), []).append(f"{kind} {g1:+.0%} after {g0:+.0%}")
    return [(f, e, "; ".join(t)) for (f, e), t in sorted(found.items())]


DATES = ("entry_date", "exit_date", "call_exit_date", "press_date", "expiry")


# ── prices ──────────────────────────────────────────────────────────────────

def split_adjust(sub: pd.DataFrame) -> Optional[tuple]:
    """One ticker of Yahoo's raw download -> (dividend- and split-adjusted bars with Traded = the close as it really traded, splits)."""
    need = ["Open", "High", "Low", "Close", "Adj Close", "Volume"]
    if not all(c in sub.columns for c in need):
        return None
    if "Stock Splits" not in sub:
        return None
    sp = sub["Stock Splits"].fillna(0.0)
    d = sub[need].dropna(subset=need[:5])
    d = d[(d["Low"] > 0) & (d["Close"] > 0) & (d["Adj Close"] > 0)]
    if not len(d):
        return None
    f = d["Adj Close"] / d["Close"]
    out = pd.DataFrame({"Open": d["Open"] * f, "High": d["High"] * f, "Low": d["Low"] * f, "Close": d["Adj Close"], "Volume": d["Volume"].fillna(0.0)})
    s1 = sp.where(sp > 0, 1.0)
    later = s1[::-1].cumprod()[::-1] / s1                         # splits after each day (Yahoo's close is already adjusted for them)
    out["Traded"] = d["Close"] * later.reindex(d.index)
    idx = pd.DatetimeIndex(out.index)
    out.index = (idx.tz_localize(None) if idx.tz is not None else idx).normalize()
    si = pd.DatetimeIndex(sp.index)
    sp.index = (si.tz_localize(None) if si.tz is not None else si).normalize()
    return out[~out.index.duplicated(keep="last")].sort_index().astype(float), sp[sp > 0]


def fetch_prices(syms: list, start: str, download: Optional[Callable] = None, batch: int = 100, singles: int = 10 ** 6, must: tuple = ()) -> tuple:
    """-> ({ticker: bars}, {ticker: splits}). Whatever a batch missed is asked for once more, one at a time (at most `singles`,
    those in `must` first)."""
    if download is None:
        import yfinance as yf
        download = lambda t: yf.download(t, start=start, auto_adjust=False, actions=True, progress=False, group_by="ticker", threads=True)
    import market_time as mt
    bars, splits = {}, {}

    def take(df, t):
        if df is None or not len(df):
            return
        if isinstance(df.columns, pd.MultiIndex):
            lv = 0 if t in df.columns.get_level_values(0) else (-1 if t in df.columns.get_level_values(-1) else None)
            if lv is None:
                return
            df = df.xs(t, axis=1, level=lv)
        r = split_adjust(df)
        if r is not None:
            bars[t], splits[t] = mt.clip_future_bars(r[0]), r[1]

    for i in range(0, len(syms), batch):
        try:
            df = download(syms[i:i + batch])
            for t in syms[i:i + batch]:
                take(df, t)
        except Exception as e:
            print(f"[book_d] a price batch failed ({type(e).__name__})")
    for t in sorted([t for t in syms if t not in bars], key=lambda t: t not in must)[:singles]:
        try:
            take(download([t]), t)
        except Exception as e:
            print(f"[book_d] {t}: no prices ({type(e).__name__})")
    return bars, splits


def panel(series: dict, masks: dict, spy: pd.DataFrame, sector_of: dict) -> dict:
    """lm1_lab's panel, with the $10 minimum judged on the price as traded that day, plus tf = traded / panel price."""
    import leader_screen as ls
    was = ls.MIN_PRICE
    try:
        ls.MIN_PRICE = 0.0
        P = lm.build_panels(series, {t: m & (series[t]["Traded"].to_numpy() > MIN_PRICE) for t, m in masks.items()}, spy, sector_of)
    finally:
        ls.MIN_PRICE = was
    tr = pd.DataFrame({t: series[t]["Traded"].reindex(P["cal"]) for t in P["tick"]}).to_numpy(dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        P["tf"] = pd.DataFrame(tr / P["C"]).ffill().to_numpy()
    nd = len(P["cal"])
    P["last_k"] = np.where(P["last_k"] >= nd - GAP - 1, nd - 1, P["last_k"])      # a few missing days at the end is a gap, not a delisting
    return P


# ── the book ────────────────────────────────────────────────────────────────

class Calls:
    """Model prices for long-dated calls, in the same (adjusted) price units as the panel. P["tf"] = price as traded /
    panel price, so a contract is 100 shares at the price of the day. Stock and call are both valued with dividends
    reinvested, at purchase and at sale alike."""

    def __init__(self, P: dict, vix: pd.Series, rate: float = 0.04, whole: bool = True):
        self.P, self.vix, self.rate, self.whole, self._iv = P, vix, rate, whole, {}

    def iv(self, j: int, k: int) -> float:
        if j not in self._iv:
            c = pd.Series(self.P["C_ff"][:, j], index=self.P["cal"])
            self._iv[j] = ll.iv_series(c, self.P["spy"], self.vix).to_numpy(dtype=float)
        return float(self._iv[j][k])

    def price(self, S: float, K: float, days: float, iv: float) -> float:
        return ll.bs_call(S, K, max(days, 0) / 365.0, self.rate, iv)

    def pick(self, j: int, k: int, S: float, budget: float, spread: float = CALL_SPREAD) -> Optional[dict]:
        """The call to buy at price S on day k, with the volatility known the night before."""
        iv, tf = self.iv(j, k - 1), float(self.P["tf"][k, j])
        if not (np.isfinite(iv) and iv > 0 and np.isfinite(tf) and tf > 0):
            return None
        unit = 100.0 * tf                                         # one contract, in panel shares
        for o in CALL_OTM if self.whole else (0.10,):
            K = S * (1 + o)
            ask = self.price(S, K, CALL_DAYS, iv) * (1 + spread)
            n = budget / (ask * unit) if ask > 0 else 0.0
            n = math.floor(n + 1e-9) if self.whole else n
            if n > 0 and ask > 0.05 / tf:
                return {"K": K, "n": n, "units": n * unit, "cost": n * unit * ask, "otm": o, "iv": iv,
                        "expiry": self.P["cal"][k] + pd.Timedelta(days=CALL_DAYS), "k": k, "strike_traded": K * tf}
        return None


def simulate(P: dict, cfg: dict, proofs: dict, calls: Optional[Calls] = None, k0: int = 1, state: Optional[dict] = None,
             start: float = START) -> dict:
    """One line of Book D, day by day from session k0 (without a state, k0's close makes the first decisions).
    Order of a day: (1) open: last night's exits, presses, then starter orders; (2) intraday: disaster stops;
    (3) close: exits, presses, the floor; (4) tonight's orders. state: what an earlier call returned after session k0 - 1."""
    O, H, L, C, Cf, atr, hh, rs, ma, tf = (P[x] for x in ("O", "H", "L", "C", "C_ff", "atr", "hh", "rs", "sma50", "tf"))
    cost, spread, price_r, call_ma = cfg.get("cost", COST), cfg.get("call_spread", CALL_SPREAD), cfg.get("price_r", PRICE_R), cfg.get("call_ma", CALL_MA)
    ma_call = pd.DataFrame(Cf).rolling(call_ma).mean().to_numpy()
    cal, secs, tick, last_k = P["cal"], P["sector"], P["tick"], P["last_k"]
    nd = len(cal)
    seen = pd.DataFrame(np.where(np.isfinite(C), np.arange(nd)[:, None], np.nan)).ffill().to_numpy()      # last session with a price
    ix = {t: j for j, t in enumerate(tick)}
    lead = P["lead_base"] & (np.nan_to_num(rs, nan=-1.0) >= RS_MIN)
    mode, use_calls = cfg.get("press"), bool(cfg.get("calls")) and calls is not None
    press_atr = cfg.get("press_atr", PRESS_ATR)
    cash, eq_prev = start, start
    pos, opt, todo, trades, presses = {}, {}, {}, [], []
    life = {"start": start, "peak": start, "n": 0, "rest_left": 0, "closed": False, "restart": False, "events": []}
    if state:
        cash, eq_prev, todo, life = state["cash"], state["equity"], json.loads(json.dumps(state["todo"])), json.loads(json.dumps(state["life"]))
        trades = [{x: pd.Timestamp(v) if x in DATES and v else v for x, v in t.items()} for t in state["trades"]]
        presses = [{**p, "date": pd.Timestamp(p["date"])} for p in state["presses"]]
        scale = lambda t: state["ref"][t]["tf"] / tf[k0 - 1, ix[t]]  # dividends and splits since the state was saved, never a corrected price
        for t, p in state["pos"].items():
            z = scale(t)
            pos[ix[t]] = {**p, "trade": trades[p["trade"]], **{x: p[x] * z for x in ("entry", "stop", "rps", "atr", "add_px")}, **{x: p[x] / z for x in ("sh", "add_sh")}}
        for t, c in state["opt"].items():
            z = scale(t)
            split = z if abs(z - 1) > 0.15 else 1.0
            opt[ix[t]] = {**c, "trade": trades[c["trade"]], "expiry": pd.Timestamp(c["expiry"]), "K": c["K"] * z, "units": c["units"] / z,
                          "strike_traded": c["strike_traded"] * split, "n": c["n"] / split}
    curve, expo, call_w = [], [], []

    def call_mark(j, k, S=None, open_=False):
        c = opt[j]
        days, iv = (c["expiry"] - cal[k]).days, calls.iv(j, k - 1 if open_ else k)
        return c["units"] * calls.price(Cf[k, j] if S is None else S, c["K"], days, iv if np.isfinite(iv) and iv > 0 else c["iv"]) * (1 - spread)

    def whole(x, j, k):
        """Panel shares equal to a whole number of shares as traded that day."""
        return max(math.floor(x / tf[k, j] + 1e-9), 0) * tf[k, j]

    def finish(t):
        """A trade ends when both its shares and its call are gone."""
        j = ix[t["ticker"]]
        if j in pos or (j in opt and opt[j]["trade"] is t):
            return
        t["r"], t["open"] = (t["got"] - t["paid"]) / t["risk0"], False
        t["pnl"] = t["got"] - t["paid"]

    def sell_shares(j, k, px, reason, stop_fill=False):
        nonlocal cash
        p = pos.pop(j)
        v = p["sh"] * px * (1 - cost - (SLIP if stop_fill else 0.0))
        cash += v
        t = p["trade"]
        t["got"] += v
        t.update(exit_date=cal[k], exit=px * tf[k, j], reason=reason, bars=k - int(cal.searchsorted(t["entry_date"])))
        if t["pressed"] == "shares":
            t["press_pnl"] = p["add_sh"] * (px * (1 - cost - (SLIP if stop_fill else 0.0)) - p["add_px"] * (1 + cost))
        finish(t)

    def sell_call(j, k, v, reason):
        nonlocal cash
        c = opt.pop(j)
        cash += v
        t = c["trade"]
        t["got"] += v
        t.update(call_exit_date=cal[k], call_reason=reason, press_pnl=v - c["cost"], call_got=v)
        finish(t)

    def press(j, k, why):
        nonlocal cash
        p, o = pos[j], O[k, j]
        t = p["trade"]
        p["done"] = True                                          # the one press is spent, whatever happens next
        t["pressed"], t["press_date"], t["press_px"], t["proof"] = "none", cal[k], o * tf[k, j], why
        new_stop = max(p["stop"], p["entry"], o - press_atr * atr[k - 1, j])
        if not np.isfinite(new_stop) or o <= new_stop:
            return
        p["stop"] = new_stop
        if use_calls and j not in opt:
            held = sum(call_mark(i, k, open_=True) for i in opt)
            budget = min(eq_prev * CALL_PCT / 100, eq_prev * CALL_TOTAL_PCT / 100 - held, cash)
            c = calls.pick(j, k, o, budget, spread) if budget > 0 else None
            if c:
                cash -= c["cost"]
                opt[j] = {**c, "trade": t}
                t["paid"] += c["cost"]
                t.update(pressed="calls", strike_traded=round(c["strike_traded"], 2), contracts=c["n"],
                         expiry=c["expiry"], call_cost=c["cost"], call_iv=round(c["iv"], 3), press_risk=c["cost"])
                presses.append({"ticker": tick[j], "date": cal[k], "kind": "calls"})
                return
        room = p["sh"] * (new_stop - p["entry"]) + p["sh"] * p["rps"]          # profit locked by the stop + the first risk
        n = whole(min(room / (o - new_stop), eq_prev * POS_CAP_PCT / 100 / o - p["sh"], cash / (o * (1 + cost))), j, k)
        if n <= 0:
            return
        cash -= n * o * (1 + cost)
        t["paid"] += n * o * (1 + cost)
        p["sh"] += n
        p["add_sh"], p["add_px"] = n, o
        t.update(pressed="shares", add_shares=n / tf[k, j], press_risk=n * (o - new_stop))
        presses.append({"ticker": tick[j], "date": cal[k], "kind": "shares"})

    for k in range(k0, nd):
        # (1) open
        for t in sorted(todo.get("exit", {})):
            j = ix.get(t)
            if j in pos:
                pos[j]["late"] = todo["exit"][t]                  # no bar today: at the next bar
        for j in [j for j in pos if pos[j].get("late") and np.isfinite(O[k, j])]:
            sell_shares(j, k, O[k, j], pos[j]["late"])
        for t in sorted(todo.get("call_exit", {})):
            j = ix.get(t)
            if j in opt:
                S = O[k, j] if np.isfinite(O[k, j]) else Cf[k - 1, j]
                sell_call(j, k, call_mark(j, k, S, True), todo["call_exit"][t])
        for t in sorted(todo.get("press", {})):
            j = ix.get(t)
            if j in pos and not pos[j]["done"] and not pos[j].get("late") and np.isfinite(O[k, j]):
                press(j, k, todo["press"][t])
        for t in todo.get("orders", []):
            j = ix.get(t)
            if j is None or j in pos or j in opt or len(pos) >= SLOTS or k < 1:
                continue
            level, a, o, h = hh[k - 1, j] + TICK / tf[k - 1, j], atr[k - 1, j], O[k, j], H[k, j]
            if not all(np.isfinite(x) for x in (level, a, o, h, tf[k, j])) or h < level:
                continue
            fill = max(o, level)
            stop = fill - STOP_ATR * a
            if stop <= 0 or a <= 0 or (fill - stop) / fill * 100 > MAX_STOP_PCT:
                continue
            sh = whole(min(eq_prev * STARTER_PCT / 100 / fill, eq_prev * RISK_PCT / 100 / (fill - stop), cash / (fill * (1 + cost))), j, k)
            if sh <= 0:
                continue
            cash -= sh * fill * (1 + cost)
            t_ = {"ticker": tick[j], "sector": secs[j], "entry_date": cal[k], "entry": fill * tf[k, j], "stop0": stop * tf[k, j], "shares0": sh / tf[k, j],
                  "risk0": sh * (fill - stop), "paid": sh * fill * (1 + cost), "got": 0.0, "pressed": "", "press_pnl": 0.0,
                  "press_risk": 0.0, "open": True, "reason": "", "bars": 0}
            trades.append(t_)
            pos[j] = {"entry": fill, "stop": stop, "rps": fill - stop, "atr": a, "sh": sh, "done": False, "trade": t_,
                      "add_sh": 0, "add_px": 0.0}
        # (2) intraday disaster stops (on the entry day a touch counts: the worse outcome)
        for j in list(pos):
            p = pos[j]
            d, lo, o = p["stop"] - DISASTER_ATR * p["atr"], L[k, j], O[k, j]
            if np.isfinite(lo) and lo <= d:
                sell_shares(j, k, d if (p["trade"]["entry_date"] == cal[k] or not np.isfinite(o) or o > d) else o, "disaster stop", True)
        # (3) close
        for j in [j for j in set(pos) | set(opt) if (k >= last_k[j] and k < nd - 1) or k - seen[k, j] >= GAP]:     # acquired, delisted or halted: out at the last price
            if j in opt:
                sell_call(j, k, call_mark(j, k), "prices ended")
            if j in pos:
                sell_shares(j, k, Cf[k, j], "prices ended")
        mv = sum(p["sh"] * Cf[k, j] for j, p in pos.items())
        cv = sum(call_mark(j, k) for j in opt)
        eq = cash + mv + cv
        day = str(cal[k].date())
        life["rest_left"] = max(life["rest_left"] - 1, 0)
        now = {"exit": {}, "press": {}, "call_exit": {}, "orders": []}
        for j, p in pos.items():
            c, t = C[k, j], tick[j]
            if not np.isfinite(c) or p.get("late"):
                continue
            if c <= p["stop"]:
                now["exit"][t] = "stop"
            elif (np.isfinite(ma[k, j]) and c < ma[k, j]) or (np.isfinite(rs[k, j]) and rs[k, j] < RS_EXIT):
                now["exit"][t] = "trend ended"
            elif mode and not p["done"]:
                if mode == "price":
                    if c >= p["entry"] + price_r * p["rps"]:
                        now["press"][t] = "price"
                elif c >= p["entry"] + PROOF_R * p["rps"]:
                    lo_ = cal[max(k - PROOF_AGE + 1, 0)]
                    hit = [x for x in proofs.get(t, []) if p["trade"]["entry_date"] < x[0] <= cal[k] and x[0] >= lo_]
                    if hit:
                        now["press"][t] = f"{hit[-1][2]} (quarter to {hit[-1][1].date()}, filed {hit[-1][0].date()})"
        for j, c in opt.items():
            if Cf[k, j] < ma_call[k, j]:
                now["call_exit"][tick[j]] = f"below the {call_ma}-day average"
            elif (c["expiry"] - cal[k]).days <= CALL_MIN_DAYS:
                now["call_exit"][tick[j]] = "90 days to expiry"
        if life["restart"] and not life["rest_left"] and not life["closed"]:      # the rest is over: a new life starts here
            life["start"], life["peak"], life["restart"] = eq, eq, False
        life["peak"] = max(life["peak"], eq)
        doubled = life["peak"] >= 2 * life["start"]
        floor = max(life["start"], FLOOR_KEEP * life["peak"]) if doubled else life["start"] - max(LIFE_USD, life["start"] * LIFE_PCT / 100)
        resting = life["rest_left"] > 0 or life["closed"]
        if not resting and eq <= floor + 1e-9 and (floor > 0 or eq < 1):
            now["press"] = {}
            now["exit"] = {tick[j]: "floor" for j in pos}
            now["call_exit"] = {tick[j]: "floor" for j in opt}
            lost = eq < life["start"]
            life["n"] += int(lost)
            life["events"].append({"date": day, "equity": round(eq, 2), "life_lost": bool(lost)})
            life["rest_left"], life["restart"], life["closed"], resting = REST, True, life["n"] >= LIVES, True
        # (4) tonight's orders
        if not resting and P["mkt"][k]:
            slots = SLOTS - len([j for j in pos if tick[j] not in now["exit"]])
            count = {}
            for j in pos:
                count[secs[j]] = count.get(secs[j], 0) + 1
            cand = [j for j in np.nonzero(lead[k])[0] if j not in pos and j not in opt and np.isfinite(hh[k, j]) and np.isfinite(atr[k, j]) and np.isfinite(tf[k, j])
                    and STOP_ATR * atr[k, j] / (hh[k, j] + TICK / tf[k, j]) * 100 <= MAX_STOP_PCT]
            for j in sorted(cand, key=lambda j: (-rs[k, j], tick[j])):
                if len(now["orders"]) >= slots:
                    break
                if count.get(secs[j], 0) < SECTOR_MAX:
                    count[secs[j]] = count.get(secs[j], 0) + 1
                    now["orders"].append(tick[j])
        todo = now
        curve.append(eq)
        expo.append((mv + cv) / eq if eq > 0 else 0.0)
        call_w.append(cv / eq if eq > 0 else 0.0)
        eq_prev = eq
    k = nd - 1
    holdings = []
    for j in sorted(set(pos) | set(opt), key=lambda j: tick[j]):
        p, c = pos.get(j), opt.get(j)
        t = (p or c)["trade"]
        val = (p["sh"] * Cf[k, j] if p else 0.0) + (call_mark(j, k) if c else 0.0)
        t["r"], t["pnl"] = (t["got"] + val - t["paid"]) / t["risk0"], t["got"] + val - t["paid"]
        t["bars"] = k - int(cal.searchsorted(t["entry_date"])) if t["open"] else t["bars"]
        h = {"ticker": tick[j], "entry_date": str(t["entry_date"].date()), "entry": p["entry"] if p else None, "close": float(Cf[k, j]),
             "value": val, "r": t["r"], "pressed": t["pressed"], "proof": t.get("proof", "")}
        if p:
            h.update(shares=round(p["sh"], 4), stop=p["stop"], disaster_stop=p["stop"] - DISASTER_ATR * p["atr"])
        if c:
            h.update(call={"strike": c["K"], "strike_traded": c["strike_traded"], "expiry": str(c["expiry"].date()), "contracts": c["n"],
                           "model_value": call_mark(j, k), "model_mid": call_mark(j, k) / (1 - spread) / c["units"], "cost": c["cost"]})
        holdings.append(h)
    keep = lambda d: {x: v for x, v in d.items() if x != "trade"}
    num = {id(t): i for i, t in enumerate(trades)}
    out = {"cash": cash, "equity": eq_prev, "todo": todo, "life": life, "presses": [{**p, "date": str(p["date"].date())} for p in presses],
           "trades": [{x: str(v.date()) if isinstance(v, pd.Timestamp) else v for x, v in t.items()} for t in trades],
           "pos": {tick[j]: {**keep(p), "trade": num[id(p["trade"])]} for j, p in pos.items()},
           "opt": {tick[j]: {**keep(c), "expiry": str(c["expiry"].date()), "trade": num[id(c["trade"])]} for j, c in opt.items()},
           "ref": {tick[j]: {"tf": float(tf[k, j]), "traded": float(Cf[k, j] * tf[k, j])} for j in set(pos) | set(opt)}}
    ix_ = cal[k0:]
    return {"equity": pd.Series(curve, index=ix_), "exposure": pd.Series(expo, index=ix_), "call_weight": pd.Series(call_w, index=ix_), "trades": trades,
            "presses": presses, "holdings": holdings, "cash": cash, "todo": todo, "life": {**life, "floor": floor, "resting": bool(resting)}, "state": out}


# ── paper runner ────────────────────────────────────────────────────────────

def _json(p: Path) -> dict:
    """{} when the file does not exist; an unreadable file is an error (it holds the book's own decisions)."""
    if not p.exists():
        return {}
    d = json.loads(p.read_text())
    if not isinstance(d, dict):
        raise ValueError(f"{p.name} is not a record")
    return d


def _plain(v):
    return v.item() if isinstance(v, np.generic) else str(v)


def _put(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, default=_plain))
    tmp.replace(p)


def fetch_filings(tickers: list, splits: dict, sec) -> tuple:
    """-> ({ticker: proofs}, [tickers that could not be checked])."""
    import edgar_data as ed
    import edgar_probe as ep
    raw = sec.get(ep.TICKERS_URL)
    if not raw:
        return {}, list(tickers)
    cik = {str(r["ticker"]).upper(): int(r["cik_str"]) for r in json.loads(raw).values()}
    out, bad = {}, []
    for t in tickers:
        try:
            f = json.loads(sec.get(ep.FACTS_URL.format(cik=cik[t.upper()])))
            rev, eps = ed.quarters_pit(f, ed.REV_TAGS), ed.quarters_pit(f, ed.EPS_TAGS)
            if not len(rev) and not len(eps):
                raise ValueError("no quarterly figures")
            out[t] = proofs_for(rev, eps, splits=splits.get(t))
        except Exception as e:
            print(f"[book_d] {t}: SEC filings not read ({type(e).__name__})")
            bad.append(t)
    return out, bad


def call_quote(t: str, strike: float, expiry: str) -> Optional[dict]:
    """Yahoo's quote for the listed call nearest to the modelled one. A check on the model only; never used in the book."""
    import yfinance as yf
    y = yf.Ticker(t)
    near = min(y.options, key=lambda d: abs((pd.Timestamp(d) - pd.Timestamp(expiry)).days))
    c = y.option_chain(near).calls
    r = c.iloc[(c["strike"] - strike).abs().argmin()]
    return {"expiry": near, "strike": float(r["strike"]), "bid": float(r.get("bid") or 0), "ask": float(r.get("ask") or 0), "last": float(r.get("lastPrice") or 0)}


def main(expected: Optional[date] = None, out_dir: Path = OUT_DIR, log_dir: Path = LOG_DIR, fetch: Optional[Callable] = None,
         universe: Optional[Callable] = None, vix_fetch: Optional[Callable] = None, filings: Optional[Callable] = None,
         quote: Callable = call_quote, record_start: str = RECORD_START, lines_cfg: dict = LINES, words: dict = WORDS,
         regroup: Optional[Callable] = None, title: str = "Book D: Small Stake, Big Upside") -> int:
    import engine_shadow as es
    expected = expected or es.expected_session()
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        state, prev = _json(out_dir / "state.json"), {}
        booked = state["asof"] if state else None
        if state and (set(state["lines"]) != set(lines_cfg) or state["nav"][-1]["date"] != booked):
            raise ValueError("incomplete")
    except Exception as e:
        print(f"[book_d] the saved record is unreadable ({type(e).__name__}): restore {out_dir}/state.json from its GitHub history. Nothing written.")
        return 1
    try:
        prev = _json(out_dir / "status.json")
    except Exception:
        pass                                                      # only a display copy; rebuilt below

    def fail(msg: str) -> int:
        print(f"[book_d] {VERSION} NOT BOOKED: {msg}")
        _put(out_dir / "status.json", {**prev, "error": msg, "error_at": stamp, "last_good": booked})
        return 1

    if expected is None:
        return fail("the current session could not be worked out")
    if booked and booked >= expected.isoformat():
        if prev.get("error"):
            _put(out_dir / "status.json", {**prev, "error": None})
        print(f"[book_d] {VERSION}: {booked} is already booked; nothing to do")
        return 0
    if expected.isoformat() < record_start:
        if prev.get("start") != record_start or prev.get("error"):
            S = {"version": VERSION, "error": None, "asof": None, "start": record_start, "started": False, "generated_at": stamp}
            _put(out_dir / "status.json", S)
            _write_md(log_dir, S, title)
        print(f"[book_d] {VERSION}: waiting; the record starts at the {record_start} close")
        return 0
    mine = sorted({t for v in (state.get("lines") or {}).values() for t in (*v["pos"], *v["opt"])})
    asked = sorted({t for v in (state.get("lines") or {}).values() for t in v["todo"].get("orders", [])})
    try:
        uni = (universe or _universe)()
        sector_of = {u["ticker"]: u["sector"] for u in uni}
        kept = state.get("sectors") or {}                         # a held stock keeps the group it was bought under
        sectors = {**sector_of, **{t: kept.get(t) or sector_of.get(t) or f"OTHER:{t}" for t in {*mine, *asked}}}
        bars, splits = (fetch or _fetch)(sorted(sectors) + ["SPY"])
        vix = (vix_fetch or _vix)()
    except Exception as e:
        return fail(f"market data could not be read ({type(e).__name__})")
    e_, spy = pd.Timestamp(expected), bars.get("SPY")
    if spy is None or not len(spy) or spy.index[-1] < e_:
        return fail(f"SPY has no close for {expected} yet")
    spy = spy[spy.index <= e_]
    if spy.index[-1] != e_:
        return fail(f"SPY has no close for {expected}")
    if vix is None or not len(vix) or vix.index[-1] < e_ - pd.Timedelta(days=7):
        return fail("the VIX is missing or more than a week old")
    series = {t: df[df.index <= e_] for t, df in bars.items() if t != "SPY" and len(df[df.index <= e_])}
    have = sum(1 for t in sector_of if t in series and series[t].index[-1] == e_)
    if have < MIN_COVER * len(sector_of):
        return fail(f"only {have} of {len(sector_of)} stocks have a close for {expected}")
    since = spy.index[-1] if not booked else pd.Timestamp(booked)
    if booked and since not in spy.index:
        return fail(f"SPY's prices no longer include the last booked session ({booked})")
    warn, gone = [], []
    for t in sorted({*mine, *asked}):
        s = series.get(t)
        ref = next((v["ref"][t] for v in state["lines"].values() if t in v["ref"]), None)
        if s is not None and s.index[-1] == e_:
            if ref and since not in s.index:                      # Yahoo dropped the last booked day: put the book's own price back
                was_ = s[s.index < since]
                if not len(was_):
                    return fail(f"{t} is held but its history before {booked} is missing")
                sp_ = splits.get(t)
                f_ = float(was_["Traded"].iloc[-1] / was_["Close"].iloc[-1])
                f_ /= 1.0 if sp_ is None else float(np.prod(sp_[(sp_.index > was_.index[-1]) & (sp_.index <= since)]))
                row = pd.DataFrame({x: ref["traded"] / f_ for x in ("Open", "High", "Low", "Close")} | {"Volume": 0.0, "Traded": ref["traded"]}, index=[since])
                s = series[t] = pd.concat([s, row]).sort_index()
            elif ref and abs(s["Traded"][since] / ref["traded"] - 1) > 0.01:
                warn.append(f"Yahoo has changed {t}'s close for {booked}: the booked figure stays, and the difference shows in the next session")
            if maybe_split(s, since if booked else None):
                return fail(f"{t} had a very large move that may be a share split Yahoo has not applied yet, so the book waits")
            continue
        last = s.index[-1] if s is not None else since
        dark = int((spy.index > last).sum())
        if dark < GAP:
            return fail(f"{t} is {'held' if t in mine else 'on order'} but has no price for {expected}")
        if t in mine:                                             # acquired, delisted or halted: sold at the last price the book knows
            gone.append(t)
            if s is None or since not in s.index:
                series[t] = pd.DataFrame({x: ref["traded"] / ref["tf"] for x in ("Open", "High", "Low", "Close")} | {"Volume": 0.0, "Traded": ref["traded"]}, index=[since])
        else:
            series.pop(t, None)
    if gone:
        warn.append(f"No price for {', '.join(gone)} in {GAP} sessions: sold at the last known price")
    P = panel(series, {t: np.full(len(s), t in sector_of) for t, s in series.items()}, spy, sectors)
    k0 = int(P["cal"].searchsorted(since)) + 1 if booked else int(P["cal"].searchsorted(pd.Timestamp(record_start)))
    if P["cal"][-1] != e_ or k0 >= len(P["cal"]) or k0 < 1:
        return fail(f"the price calendar does not reach {expected}")
    if regroup:                                                   # industry groups for the stocks that could be ordered
        try:
            sectors.update({t: g for t, g in regroup(P, k0).items() if t not in mine or sectors.get(t, "").startswith(("OTHER:", "UNREAD"))})
            P["sector"] = [sectors.get(t) or f"OTHER:{t}" for t in P["tick"]]
        except Exception as e:
            warn.append(f"Industry groups could not be read ({type(e).__name__}): the limit of {SECTOR_MAX} per industry was not checked for new stocks")
    calls, was = Calls(P, vix), state.get("lines") or {}
    go = lambda pf: {ln: simulate(P, c, pf, calls, k0, was.get(ln)) for ln, c in lines_cfg.items()}
    proof_lines = [ln for ln, c in lines_cfg.items() if c.get("press") == "proof"]
    try:
        first = go({})
        need = sorted({t["ticker"] for ln in proof_lines for t in first[ln]["trades"] if t["open"] or t["exit_date"] >= P["cal"][k0]})
        proofs, bad = {}, []
        if need:
            try:
                proofs, bad = (filings or _filings)(need, splits)
            except Exception as e:
                bad = need
                print(f"[book_d] SEC filings unavailable ({type(e).__name__})")
        if bad:
            warn.append(f"SEC filings could not be read for {', '.join(bad)}: a press may come a day or more late")
        res = go(proofs) if proofs else first
    except Exception as e:
        return fail(f"the book could not be worked out ({type(e).__name__}: {e})")
    rows = list(state.get("nav") or [])
    spy_v = rows[-1]["SPY"] if rows else START
    base = float(spy["Close"].iloc[k0 - 1 if rows else k0])
    for i, d in enumerate(P["cal"][k0:]):
        rows.append({"date": str(d.date()), **{ln: round(float(r["equity"].iloc[i]), 2) for ln, r in res.items()}, "SPY": round(spy_v * float(spy["Close"].iloc[k0 + i]) / base, 2)})
    if not all(np.isfinite(v) for r in rows for x, v in r.items() if x != "date"):
        return fail("a value could not be worked out")
    checks = list(state.get("quotes") or [])
    for ln, r in res.items():
        for h in r["holdings"]:
            if h.get("call"):
                try:
                    h["call"]["quote"] = quote(h["ticker"], h["call"]["strike_traded"], h["call"]["expiry"])
                    checks.append({"date": expected.isoformat(), "line": ln, "ticker": h["ticker"], "model": round(h["call"]["model_mid"], 3), **h["call"]["quote"]})
                except Exception as e:
                    print(f"[book_d] {h['ticker']}: no option quote ({type(e).__name__})")
    nav = pd.DataFrame(rows).set_index("date")
    lines = {}
    for ln, r in res.items():
        eq, done = nav[ln], [t for t in r["trades"] if not t["open"]]
        lines[ln] = {"word": words[ln], "equity": float(eq.iloc[-1]), "return_pct": round((eq.iloc[-1] / START - 1) * 100, 2),
                     "worst_fall_pct": round(float((eq / eq.cummax() - 1).min()) * 100, 2), "invested_pct": round(float(r["exposure"].iloc[-1]) * 100, 1),
                     "cash": round(r["cash"], 2), "closed": len(done), "wins": sum(t["r"] > 0 for t in done), "avg_r": round(float(np.mean([t["r"] for t in done])), 2) if done else None,
                     "presses": len(r["presses"]), "lives_lost": r["life"]["n"], "floor": round(r["life"]["floor"], 2), "resting": r["life"]["resting"],
                     "closed_book": r["life"]["closed"], "events": r["life"]["events"], "holdings": r["holdings"], "tomorrow": {x: v for x, v in r["todo"].items() if v}}
    S = {"version": VERSION, "error": None, "asof": expected.isoformat(), "start": record_start, "started": True, "generated_at": stamp, "warnings": warn,
         "market_open": bool(P["mkt"][-1]), "spy_return_pct": round((nav["SPY"].iloc[-1] / START - 1) * 100, 2), "covered": f"{have} of {len(sector_of)}", "lines": lines}
    held = {t for r in res.values() for t in (*r["state"]["pos"], *r["state"]["opt"], *r["state"]["todo"].get("orders", []))}
    _put(out_dir / "state.json", {"version": VERSION, "asof": expected.isoformat(), "nav": rows, "sectors": {t: sectors[t] for t in sorted(held)},      # the record itself: written first, in one step
                                  "quotes": checks, "lines": {ln: r["state"] for ln, r in res.items()}})
    nav.to_csv(out_dir / "nav.csv", index_label="date")
    pd.concat([pd.DataFrame(r["state"]["trades"]).assign(line=ln) for ln, r in res.items()]).to_csv(out_dir / "trades.csv", index=False)
    _put(out_dir / "status.json", S)
    _write_md(log_dir, S, title)
    print(f"[book_d] {VERSION} booked {len(P['cal']) - k0} session(s) to {expected}: " + ", ".join(f"{ln} ${v['equity']:,.0f}" for ln, v in lines.items()))
    return 0


def maybe_split(s: pd.DataFrame, since: Optional[pd.Timestamp]) -> bool:
    """True while a big unbooked move could be a split Yahoo has not applied yet: any move over JUMP on the newest session, or for up
    to GAP sessions one that is close to a usual split ratio. A real fall is booked on its own date once the wait is over."""
    c, o, n = s["Close"].to_numpy(), s["Open"].to_numpy(), len(s)
    for i in range(max(n - GAP, 1), n):
        if since is not None and s.index[i] <= since:
            continue
        r = o[i] / c[i - 1]
        if i == n - 1 and max(abs(r - 1), abs(c[i] / c[i - 1] - 1)) > JUMP:
            return True
        if any(abs(r * x - 1) < 0.06 for q in (2, 3, 4, 5, 6, 8, 10, 15, 20) for x in (q, 1 / q)):
            return True
    return False


def _universe() -> list:
    import leader_screen as ls
    rows, note = ls.load_universe()
    ls.apply_sectors(rows, ls.load_sectors()[0])
    print(f"[book_d] universe: {note}")
    return [{"ticker": u["ticker"], "sector": ls.SECTOR_ETF.get(str(u.get("sector") or "").lower(), f"OTHER:{u['ticker']}")} for u in rows]


def _fetch(syms: list) -> tuple:
    return fetch_prices(syms, FETCH_START)


def _vix(start: str = FETCH_START) -> pd.Series:
    import hedge_lab as hl
    s = hl.yf_fetch(["^VIX"], start=start)["^VIX"]
    s.index = (pd.DatetimeIndex(s.index).tz_localize(None) if getattr(s.index, "tz", None) else pd.DatetimeIndex(s.index)).normalize()
    return s


def _filings(tickers: list, splits: dict) -> tuple:
    import edgar_probe as ep
    return fetch_filings(tickers, splits, ep.SEC(os.environ.get("SEC_CONTACT_EMAIL", "").strip()))


def _write_md(log_dir: Path, S: dict, title: str) -> None:
    L = [f"# {title} (paper only)", ""]
    if not S.get("started"):
        L.append(f"Waiting. The record starts at the {S['start']} close with $10,000 on paper.")
    else:
        L += [f"Session {S['asof']}. SPY since the start: {S['spy_return_pct']:+.2f}%.", "", "| Line | Value | Return | Worst fall | Invested | Closed trades | Presses | Lives lost |", "|---|---|---|---|---|---|---|---|"]
        L += [f"| {v['word']} | ${v['equity']:,.2f} | {v['return_pct']:+.2f}% | {v['worst_fall_pct']:.1f}% | {v['invested_pct']:.0f}% | {v['closed']} | {v['presses']} | {v['lives_lost']} of {LIVES} |"
              for v in S["lines"].values()]
        L += [""] + [f"- ⚠ {w}" for w in S["warnings"]]
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "latest.md").write_text("\n".join(L + ["", "Research, not personalized advice.", ""]))


# ── selftest (offline) ──────────────────────────────────────────────────────

def _q(rows: list) -> pd.DataFrame:
    return pd.DataFrame([{"end": pd.Timestamp(e), "filed": pd.Timestamp(f), "val": v} for e, f, v in rows])


def _panel(n: int, px: dict, **kw) -> dict:
    P = lm._panel(n, px, **kw)
    P["spy"] = pd.Series(100 + np.sin(np.arange(n)), index=P["cal"])
    P["C_ff"] = P["C_ff"].copy()
    P["tf"] = np.ones_like(P["C"])
    return P


def _bars(c) -> list:
    c = np.asarray(c, float)
    return [np.r_[c[0], c[:-1]], np.maximum(c, np.r_[c[0], c[:-1]]) + 0.5, np.minimum(c, np.r_[c[0], c[:-1]]) - 0.5, c]


def bd_min() -> float:
    import leader_screen as ls
    return ls.MIN_PRICE


def selftest() -> dict:
    import tempfile
    f = []
    ck = lambda ok, msg: None if ok else f.append(msg)
    near = lambda a, b, e=1e-6: a is not None and abs(a - b) <= e
    # ── proof ──
    ends = ["2023-03-31", "2023-06-30", "2023-09-30", "2023-12-31", "2024-03-31", "2024-06-30"]
    fil = ["2023-05-01", "2023-08-01", "2023-11-01", "2024-02-01", "2024-05-01", "2024-08-01"]
    rev = lambda a, b: _q(list(zip(ends, fil, [100, 100, 100, 100, a, b])))
    p = proofs_for(rev(105, 112), None)
    ck(len(p) == 1 and p[0][0] == pd.Timestamp("2024-08-01") and "sales +12% after +5%" in p[0][2], f"sales +12% after +5% is proof, dated by its filing: {p}")
    ck(not proofs_for(rev(108, 112), None), "a 4-point step is not proof")
    ck(not proofs_for(rev(101, 109), None), "sales growth under 10% is not proof")
    ck(len(proofs_for(rev(108, 112), None, step=0.03)) == 1, "the step setting is used")
    ck(len(proofs_for(None, rev(110, 130))) == 1 and not proofs_for(None, rev(130, 128)) and not proofs_for(None, rev(100, 120)), "earnings need +25% and to be speeding up")
    half_ = pd.Series([2.0], index=[pd.Timestamp("2023-12-01")])  # 2:1 between the year-earlier reports and these
    ck(not proofs_for(None, rev(65, 65)) and len(proofs_for(None, rev(55, 65), splits=half_)) == 1 and not proofs_for(None, rev(65, 65), splits=half_), "earnings per share are compared on the same share count across a split")
    ck(proofs_for(rev(105, 112), None, splits=half_) == p, "a share split does not touch sales growth")
    q4 = rev(65, 65).assign(derived=[False, False, False, False, False, True])
    late2 = pd.Series([2.0], index=[pd.Timestamp("2024-07-20")])
    q4.loc[5, "val"] = 150.0
    ck(proofs_for(None, q4) and not proofs_for(None, q4, splits=late2) and proofs_for(None, q4.assign(derived=False), splits=pd.Series([1.0], index=late2.index)), "a fourth quarter worked out across a split is not used")
    back = pd.Series([0.1], index=[pd.Timestamp("2023-12-01")])
    ck(len(proofs_for(None, rev(1050, 1150))) == 1 and not proofs_for(None, rev(1050, 1150), splits=back), "a reverse split is not earnings growth")
    late = rev(105, 112); late.loc[1, "filed"] = pd.Timestamp("2024-09-01")
    ck(not proofs_for(late, None), "a year-earlier figure filed later cannot be used")
    old = rev(105, 112); old.loc[5, "filed"] = pd.Timestamp("2025-02-01")
    ck(not proofs_for(old, None), "a report filed more than 140 days after its quarter is not news")
    neg = rev(105, 112); neg.loc[1, "val"] = -5
    ck(not proofs_for(None, neg), "a negative base is not a growth rate")
    # ── entry, size, stop, exits ──
    n = 160
    lead1 = np.zeros(n, bool); lead1[29] = True
    flat = np.full(n, 100.0)
    up = np.r_[flat[:30], 100 + np.arange(1, n - 29) * 0.8]
    P = _panel(n, {"A": _bars(up)}, lead={"A": lead1})
    r = simulate(P, LINES["D0"], {})
    t = r["trades"][0] if r["trades"] else {}
    ck(len(r["trades"]) == 1 and t["entry_date"] == P["cal"][30] and near(t["entry"], 100.51) and near(t["stop0"], 98.51), f"starter: buy order at the 20-day high + 1c the next session, stop 2 ATR: {t}")
    ck(t.get("shares0") == 9, f"starter size: 10% of $10,000 at 100.51 = 9 shares: {t.get('shares0')}")
    P6 = _panel(n, {"A": _bars(up)}, lead={"A": lead1}, atr=4.9)
    ck(simulate(P6, LINES["D0"], {})["trades"][0]["shares0"] == 9 and near(simulate(P6, LINES["D0"], {})["trades"][0]["risk0"], 9 * 9.8), "1% risk at a 9.8 stop allows 10 shares; 10% of equity allows 9")
    PR = _panel(n, {"A": _bars(np.r_[np.full(30, 20.0), np.full(n - 30, 21.0)])}, lead={"A": lead1}, atr=1.02)
    ck(simulate(PR, LINES["D0"], {})["trades"][0]["shares0"] == math.floor(min(1000 / 20.51, 100 / 2.04)), "the smaller of 10% of equity and 1% risk")
    ck(not simulate(_panel(n, {"A": _bars(up)}, lead={"A": lead1}, mkt=np.zeros(n, bool)), LINES["D0"], {})["trades"], "no starter while the market switch is off")
    ck(not simulate(_panel(n, {"A": _bars(up)}, lead={"A": lead1}, rs={"A": np.full(n, 79.0)}), LINES["D0"], {})["trades"], "no starter below strength 80")
    dn = up.copy(); dn[40:] = 97.9
    P2 = _panel(n, {"A": _bars(dn)}, lead={"A": lead1}); P2["L"][40:, 0] = 97.6
    t2 = simulate(P2, LINES["D0"], {})["trades"][0]
    ck(t2["reason"] == "stop" and t2["exit_date"] == P2["cal"][41] and near(t2["exit"], P2["O"][41, 0]), f"a close at or below the stop sells at the next open: {t2['reason']}")
    P3 = _panel(n, {"A": _bars(up)}, lead={"A": lead1}); P3["L"][35, 0] = 90.0
    t3 = simulate(P3, LINES["D0"], {})["trades"][0]
    ck(t3["reason"] == "disaster stop" and near(t3["exit"], 97.51), f"the disaster stop fills intraday at stop - 1 ATR: {t3['reason']} {t3.get('exit')}")
    ck(near(t3["got"], 9 * 97.51 * (1 - 0.0015)) and near(t3["paid"], 9 * 100.51 * 1.0005), "5 bp a side, 10 bp more on an intraday stop")
    P5 = _panel(n, {"A": _bars(up)}, lead={"A": lead1}); P5["O"][30, 0], P5["H"][30, 0] = 101.4, 101.6
    ck(near(simulate(P5, LINES["D0"], {})["trades"][0]["entry"], 101.4), "a gap above the order fills at the open")
    P4 = _panel(n, {"A": _bars(up)}, lead={"A": lead1}); P4["sma50"][60:, 0] = 1e6
    ck(simulate(P4, LINES["D0"], {})["trades"][0]["exit_date"] == P4["cal"][61], "a close below the 50-day average sells at the next open")
    big = {x: _bars(up) for x in "ABCDEFGHI"}
    r9 = simulate(_panel(n, big, lead={x: lead1 for x in big}), LINES["D0"], {})
    ck(len(r9["trades"]) == SLOTS and r9["exposure"].max() < 0.75, "at most six starters")
    ck(len(simulate(_panel(n, big, lead={x: lead1 for x in big}, sectors={x: "XLK" for x in big}), LINES["D0"], {})["trades"]) == SECTOR_MAX, "three to a sector")
    # ── the press ──
    d = P["cal"]
    pr = {"A": [(d[45], d[20], "sales +30% after +5%")]}
    r1 = simulate(P, LINES["D1"], pr)
    t = r1["trades"][0]
    o46 = P["O"][46, 0]
    ns = max(100.51, o46 - 3.0)
    want = math.floor(min((9 * (ns - 100.51) + 9 * 2.0) / (o46 - ns), 3000 * r1["equity"].iloc[44] / 1e4 / o46 - 9))
    ck(t["pressed"] == "shares" and t["press_date"] == d[46] and t["add_shares"] == want and want > 9, f"press at the open after the filing, sized from locked profit: {t.get('add_shares')} vs {want}")
    ck(9 * (ns - 100.51) - t["add_shares"] * (o46 - ns) >= -9 * 2.0 - 1e-6, "a sale at the new stop never loses more than the starter first risked")
    te = simulate(P, LINES["D1"], {"A": [(d[33], d[20], "x")]})["trades"][0]
    o34, ns = P["O"][34, 0], max(100.51, P["O"][34, 0] - 3.0)
    ck(te["press_date"] == d[34] and te["add_shares"] == math.floor((9 * (ns - 100.51) + 18.0) / (o34 - ns)) and te["add_shares"] < 17, f"an early press is limited by the starter's own risk: {te.get('add_shares')}")
    ck("filed" in t["proof"] and simulate(P, LINES["D0"], pr)["trades"][0]["pressed"] == "", "the proof is recorded; the control never presses")
    ck(simulate(P, LINES["D1"], {"A": [(d[30], d[20], "x")]})["trades"][0]["pressed"] == "", "a report filed on or before the entry day is not proof")
    slow = np.r_[flat[:30], np.full(70, 101.0), 101 + np.arange(1, n - 99) * 0.8]
    PS = _panel(n, {"A": _bars(slow)}, lead={"A": lead1})
    ck(simulate(PS, LINES["D1"], {"A": [(PS["cal"][35], d[20], "x")]})["trades"][0]["pressed"] == "", "proof more than 60 sessions old has expired")
    tw = simulate(PS, LINES["D1"], {"A": [(PS["cal"][95], d[20], "x")]})["trades"][0]
    ck(tw["pressed"] and tw["press_date"] == PS["cal"][int(np.argmax(slow >= 102.51)) + 1], f"proof waits until the price is 1R up: {tw.get('press_date')}")
    tp = simulate(P, {"press": "price"}, {})["trades"][0]
    ck(tp["pressed"] and tp["press_date"] == d[int(np.argmax(up >= 100.51 + 3.0)) + 1], "price control: first close 1.5R up")
    ck(simulate(P, {"press": "price", "price_r": 3.0}, {})["trades"][0]["press_date"] > tp["press_date"], "the early-press setting is used")
    dear = simulate(P, {"press": None, "cost": 0.001}, {})["trades"][0]
    ck(near(dear["paid"], 9 * 100.51 * 1.001), "a line's own cost is used")
    dr = simulate(P, {"press": "price", "cost": 0.02}, {})
    ck(near(dr["equity"].iloc[-1], 10000 + sum(x["pnl"] for x in dr["trades"]), 1e-4), "a line's own cost leaves the cash too")
    ck(simulate(P, {"press": "proof", "press_atr": 2.0}, pr)["trades"][0]["add_shares"] >= t["add_shares"], "the press stop setting is used")
    ck(all(simulate(_panel(n, big, lead={x: lead1 for x in big}), LINES[ln], {x: pr["A"] for x in big})["cash"] >= -1e-6 for ln in ("D0", "D1")), "never borrows")
    # ── calls ──
    vix = pd.Series(18.0, index=d)
    cl = Calls(P, vix)
    r2 = simulate(P, LINES["D2"], pr, cl)
    ck(r2["trades"][0]["pressed"] == "shares", "at $112 a share one contract costs more than 5% of $10,000: shares instead")
    cheap = lambda k_: {x: ([a * k_ for a in v]) for x, v in {"A": _bars(up)}.items()}
    PC = _panel(n, cheap(0.2), lead={"A": lead1}, atr=0.2)
    wob = 0.012 * np.sin(np.arange(n) * 1.7) * PC["C"][:, 0]
    PC["C"][:, 0] += wob; PC["C_ff"] = PC["C"].copy(); PC["O"][:, 0] = PC["C"][:, 0]; PC["H"][:, 0] = PC["C"][:, 0] + .05; PC["L"][:, 0] = PC["C"][:, 0] - .05
    PC["hh"] = pd.DataFrame(PC["H"]).rolling(20, min_periods=1).max().to_numpy()
    PC["atr"][:] = 0.7
    r3 = simulate(PC, LINES["D2"], {"A": [(d[70], d[20], "x")]}, Calls(PC, vix))
    t = r3["trades"][0]
    ck(t["pressed"] == "calls" and t["contracts"] == int(t["contracts"]) >= 1 and t["call_cost"] <= 0.05 * r3["equity"].iloc[69] + 1e-6, f"a whole contract within 5% of equity: {t.get('pressed')} {t.get('contracts')} {t.get('call_cost')}")
    if t["pressed"] == "calls":
        k_ = int(np.searchsorted(d, t["press_date"]))
        iv = Calls(PC, vix).iv(0, k_ - 1)
        ck(near(t["call_cost"], t["contracts"] * 100 * ll.bs_call(PC["O"][k_, 0], t["strike_traded"], 1.0, 0.04, iv) * 1.04, 0.5), "the call costs the model price + 4%, with the volatility known the night before")
        ck((t["expiry"] - t["press_date"]).days == 365, "a year to expiry")
        drop = PC["C"][k_ + 5:, 0].copy()
        PX = {**PC, **{x: PC[x].copy() for x in ("O", "H", "L", "C", "C_ff")}}
        for x in ("O", "H", "L", "C", "C_ff"):
            PX[x][k_ + 5:, 0] = 21.4
        rx = simulate(PX, LINES["D2"], {"A": [(d[70], d[20], "x")]}, Calls(PX, vix))
        tx = rx["trades"][0]
        ck(tx["exit_date"] < tx["call_exit_date"] and tx["call_reason"] == "below the 100-day average" and not tx["open"], f"the call outlives the shares and is sold under its own rule: {tx.get('call_reason')}")
        ck(near(tx["r"] * tx["risk0"], tx["got"] - tx["paid"]) and near(rx["equity"].iloc[-1], 10000 + sum(x["got"] - x["paid"] for x in rx["trades"] if not x["open"]) + sum(x["pnl"] for x in rx["trades"] if x["open"]), 1e-4), "money in equals money out plus profit")
        s8 = simulate(PC, {**LINES["D2"], "call_spread": 0.08, "call_ma": 50}, {"A": [(d[70], d[20], "x")]}, Calls(PC, vix))["trades"][0]
        ck(near(s8["call_cost"] / s8["contracts"], t["call_cost"] / t["contracts"] / 1.04 * 1.08, 0.5) if s8["strike_traded"] == t["strike_traded"] else s8["call_cost"] > 0, "a line's own call spread is used")
        cm = simulate(PX, {**LINES["D2"], "call_ma": 50}, {"A": [(d[70], d[20], "x")]}, Calls(PX, vix))["trades"][0]
        few = {**PX, **{x: PX[x].copy() for x in ("C", "C_ff")}}   # a dip that ends above the 100-day average and below the 5-day one
        for x in ("C", "C_ff"):
            few[x][k_ + 1:k_ + 5, 0] = PC["C"][k_, 0] * 0.99
        fa, fb = (simulate(few, {**LINES["D2"], "call_ma": m_}, {"A": [(d[70], d[20], "x")]}, Calls(few, vix))["trades"][0] for m_ in (5, 100))
        ck(fa["call_exit_date"] < fb["call_exit_date"], f"a shorter average sells the call sooner: {fa['call_exit_date']} {fb['call_exit_date']}")
        ck(cm["call_exit_date"] <= tx["call_exit_date"] and cm["call_reason"] == "below the 50-day average", "a line's own call exit average is used")
        ep = simulate(PC, {**LINES["E1"], "price_r": 4.5}, {}, Calls(PC, vix))["trades"][0]
        ck(ep["pressed"] == "calls" and ep["proof"] == "price", f"early press with a call: {ep['pressed']}")
        PC2 = {**PC, "tf": np.full_like(PC["C"], 2.0)}
        half = simulate(PC2, LINES["D2"], {"A": [(d[70], d[20], "x")]}, Calls(PC2, vix))["trades"][0]
        ck(half["pressed"] == "calls" and near(half["call_cost"], half["contracts"] * 200 * ll.bs_call(PC["O"][k_, 0], half["strike_traded"] / 2, 1.0, 0.04, iv) * 1.04, 0.5) and half["contracts"] <= t["contracts"], f"a contract covers 100 shares at the price really traded (split since): {half.get('contracts')}")
        ck(half["shares0"] == math.floor(1000 / half["entry"] + 1e-9) and near(half["entry"], 2 * t["entry"]) or near(half["entry"], 2 * t["entry"] - 0.01), "whole shares and the 1 cent step at the traded price")
        PC9 = {**PC, "tf": np.full_like(PC["C"], 9.0)}
        PS4 = {**PC, "tf": np.where(np.arange(n)[:, None] < k_, 2.0, 1.0)}
        ex = simulate(PS4, LINES["D2"], {"A": [(d[70], d[20], "x")]}, Calls(PS4, vix))["trades"][0]
        ck(ex["pressed"] == "calls" and near(ex["call_cost"], t["call_cost"], 0.5), "a call bought on the day of a split covers 100 new shares")
        fr = simulate(PC9, LINES["D2"], {"A": [(d[70], d[20], "x")]}, Calls(PC9, vix, whole=False))["trades"][0]
        ck(fr["pressed"] == "calls" and 0 < fr["contracts"] < 1, "part-contracts only in the shown-only line")
    # ── accounting, and carrying the book forward from a saved state ──
    cutP = lambda Q, m, z=1.0: {**Q, **{x: Q[x][:m] * (z if x in ("O", "H", "L", "C", "C_ff", "atr", "hh", "sma50") else 1 / z if x == "tf" else 1) if Q[x].dtype != bool else Q[x][:m]
                                for x in ("O", "H", "L", "C", "C_ff", "atr", "hh", "rs", "sma50", "tf", "lead_base", "mkt")}, "cal": d[:m], "last_k": np.full(len(Q["tick"]), m - 1), "spy": Q["spy"][:m]}
    pfx = {"A": [(d[70], d[20], "x")]}
    for ln in LINES:
        z = simulate(PC, LINES[ln], pfx, Calls(PC, vix))
        ck(near(z["equity"].iloc[-1], z["cash"] + sum(h["value"] for h in z["holdings"]), 1e-6), f"{ln}: equity = cash + holdings")
        st_, eqs = None, []
        for m in range(2, n + 1):                                 # one session a night, through JSON, with a price rescale (split, dividend) along the way
            Q = cutP(PC, m, 1.0 if m < 80 else 0.5 if m < 90 else 0.497)
            r_ = simulate(Q, LINES[ln], pfx, Calls(Q, vix), k0=m - 1, state=st_)
            st_ = json.loads(json.dumps(r_["state"], default=_plain))
            eqs += list(r_["equity"])
        ends_ = {**(ends_ if ln != "D0" else {}), ln: st_}
        ck(np.allclose(eqs, z["equity"], atol=1e-4), f"{ln}: night by night, with a split and a dividend, equals one run: {np.abs(np.array(eqs) - z['equity'].to_numpy()).max():.4f}")
    if r3["holdings"] and r3["holdings"][0].get("call"):
        st_ = ends_["D2"]
        ck(st_["opt"]["A"]["n"] == 2 * r3["state"]["opt"]["A"]["n"] and near(st_["opt"]["A"]["strike_traded"], r3["state"]["opt"]["A"]["strike_traded"] / 2, 0.01), "a 2:1 split doubles the contracts and halves the strike shown")
    # a held stock that stops trading is sold at its last price
    PG = {**PC, **{x: PC[x].copy() for x in ("O", "H", "L", "C")}}
    for x in ("O", "H", "L", "C"):
        PG[x][100:, 0] = np.nan
    PG["C_ff"] = pd.DataFrame(PG["C"]).ffill().to_numpy()
    zg = simulate(PG, LINES["D2"], pfx, Calls(PG, vix))
    ck(not zg["holdings"] and all(t["reason"] == "prices ended" or t["exit_date"] < d[100] for t in zg["trades"]) and near(zg["equity"].iloc[-1], zg["cash"]) and max(t["exit_date"] for t in zg["trades"]) <= d[99 + GAP], "no price for five sessions: shares and call are sold at the last price")
    cut = simulate(cutP(P, 100), LINES["D1"], pr)
    ck(np.allclose(cut["equity"], r1["equity"].iloc[:99]), "no look-ahead: later days change nothing earlier")
    # ── floor and lives ──
    crash = {x: _bars(up) for x in "ABCDEF"}
    PK = _panel(n, crash, lead={x: np.r_[np.zeros(29, bool), np.ones(n - 29, bool)] for x in crash})
    for x in ("O", "H", "L", "C", "C_ff"):
        PK[x][50:] = 40.0
    PK["H"][50:] = 1e4                                            # orders after the fall do fill
    z = simulate(PK, LINES["D0"], {})
    ck(z["life"]["n"] == len(z["life"]["events"]) >= 1 and z["life"]["events"][0]["life_lost"] and z["life"]["events"][0]["date"] == str(PK["cal"][50].date()), f"a 25% loss costs one life: {z['life']}")
    kf = PK["cal"].get_loc(pd.Timestamp(z["life"]["events"][0]["date"])) if z["life"]["events"] else 0
    after = sorted({t["entry_date"] for t in z["trades"] if t["entry_date"] > PK["cal"][kf]})
    ck(after and after[0] == PK["cal"][kf + REST + 1], f"after a floor the book rests 20 sessions, then starts again: {after[:1]}")
    rise = np.r_[flat[:30], 100 * 1.06 ** np.arange(1, 60), np.full(n - 89, 100 * 1.06 ** 59)]
    PD = _panel(n, {"A": _bars(rise)}, lead={"A": lead1}, atr=1.0)
    z = simulate(PD, LINES["D1"], {"A": [(d[33], d[20], "x")]})
    if z["equity"].max() >= 20000:
        ck(near(z["life"]["floor"], max(10000, .65 * z["equity"].max()), 1e-6), "after a double the floor is 65% of the high")
    else:
        f.append(f"fixture: the doubling case did not double ({z['equity'].max():.0f})")
    PD2 = {**PD, **{x: PD[x].copy() for x in ("O", "H", "L", "C", "C_ff")}}
    for x in ("O", "H", "L", "C", "C_ff"):
        PD2[x][120:] = PD[x][119] * 0.45
    z2 = simulate(PD2, LINES["D1"], {"A": [(d[33], d[20], "x")]})
    ck(z2["life"]["events"] and not z2["life"]["events"][0]["life_lost"] and z2["life"]["n"] == 0, f"giving back a doubled account to the floor stops the book without costing a life: {z2['life']['events']}")
    # ── prices ──
    ix4 = pd.DatetimeIndex(["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"])
    rawd = pd.DataFrame({"Open": [10.0, 10, 10, 10], "High": 11.0, "Low": 9.0, "Close": [10.0, 10, 10, 10], "Adj Close": [9.0, 9, 10, 10], "Volume": 1e6, "Stock Splits": [0, 0, 4.0, 0]}, index=ix4)
    b4, s4 = split_adjust(rawd)
    ck(list(b4["Traded"]) == [40, 40, 10, 10] and list(b4["Close"]) == [9, 9, 10, 10] and near(b4["Open"].iloc[0], 9.0) and list(s4) == [4.0], f"traded price before a 4:1 split is four times Yahoo's: {list(b4['Traded'])}")
    got = []
    def dl(t):
        got.append(list(t))
        return pd.concat({x: rawd for x in t if not (len(t) > 1 and x == "BB")}, axis=1)
    bb, _ = fetch_prices(["AA", "BB", "CC"], "2025-01-01", dl)
    ck(set(bb) == {"AA", "BB", "CC"} and got == [["AA", "BB", "CC"], ["BB"]], f"a ticker the batch missed is asked for once more: {got}")
    c9 = 9.0 + np.arange(300) * 0.02                              # 9 to 15 on today's share count
    b9 = lambda k_: pd.DataFrame({"Open": c9, "High": c9 + .1, "Low": c9 - .1, "Close": c9, "Volume": 1e8, "Traded": c9 * k_}, index=pd.bdate_range("2024-01-01", periods=300))
    spy9 = b9(1.0)
    q9 = {k_: panel({"A": b9(k_)}, {"A": np.ones(300, bool)}, spy9, {"A": "XLK"}) for k_ in (1.0, 0.5, 4.0)}
    ck(q9[1.0]["lead_base"][-1, 0] and not q9[0.5]["lead_base"][-1, 0] and np.allclose(q9[4.0]["tf"], 4.0) and bd_min() == 10.0, "the $10 minimum is judged on the price as traded, and the screen's own setting is put back")
    PT = {**P, "tf": np.full_like(P["C"], 4.0)}
    ck(np.isfinite(q9[1.0]["rs"][-1, 0]) and np.isnan(q9[0.5]["rs"][-1, 0]), "a stock under $10 is not in the strength ranking either")
    ck(near(simulate(PT, LINES["D0"], {})["trades"][0]["entry"], (100.5 + 0.0025) * 4), "one cent above the high, as traded")
    got.clear()
    dl0 = lambda t: (got.append(list(t)), None)[1]
    fetch_prices(["AA", "BB", "CC", "DD"], "2025-01-01", dl0, singles=2, must=("DD",))
    ck(got[1:] == [["DD"], ["AA"]], f"only so many single requests, held stocks first: {got}")
    # ── paper runner ──
    rng = np.random.default_rng(5)
    idx = pd.bdate_range("2025-03-03", "2027-02-26")
    def mk(dr, sd, s0=50.0):
        c = s0 * np.exp(np.cumsum(rng.normal(dr, sd, len(idx))))
        o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.002, len(idx)))
        return pd.DataFrame({"Open": o, "High": np.maximum(o, c) * 1.006, "Low": np.minimum(o, c) * 0.994, "Close": c, "Volume": 5e6, "Traded": c}, index=idx)
    names = [f"T{i:02d}" for i in range(24)]
    full = {t: mk(0.0022 - i * 0.00015, 0.011, 30.0 + i) for i, t in enumerate(names)}
    full["SPY"] = mk(0.0011, 0.002, 500.0)
    uni = lambda: [{"ticker": t, "sector": f"S{i % 8}"} for i, t in enumerate(names)]
    adj = {}                                                      # {ticker: (date, factor)}: earlier bars are rescaled from that date on, as Yahoo does
    def view(t, d_):
        x = full[t][full[t].index <= pd.Timestamp(d_)].copy()
        if t in adj and pd.Timestamp(d_) >= pd.Timestamp(adj[t][0]):
            x[["Open", "High", "Low", "Close"]] *= adj[t][1]
        return x
    upto = lambda d_, drop=(): (lambda syms: ({t: view(t, d_) for t in syms if t in full and t not in drop}, {}))
    fil_ = lambda ts, sp: ({t: [(pd.Timestamp(x), pd.Timestamp("2026-12-31"), "sales +40% after +10%") for x in ("2027-01-14", "2027-02-04")] for t in ts}, [])
    import contextlib, io
    def quiet(fn, *a, **k):
        with contextlib.redirect_stdout(io.StringIO()):
            return fn(*a, **k)
    with tempfile.TemporaryDirectory() as tdir:
        def go(d_, box="o", **kw):
            o_ = Path(tdir) / box
            return quiet(main, expected=date.fromisoformat(d_), out_dir=o_, log_dir=Path(tdir) / "l", **{**dict(fetch=upto(d_), universe=uni,
                         vix_fetch=lambda: pd.Series(17.0, index=idx[idx <= pd.Timestamp(d_)]), filings=fil_, quote=lambda *a: {"bid": 1.0, "ask": 1.2}), **kw})
        o_ = Path(tdir) / "o"
        rd = lambda box="o": pd.read_csv(Path(tdir) / box / "nav.csv", index_col=0)
        files = lambda box="o", skip=("status.json",): {x.name: x.read_text() for x in (Path(tdir) / box).iterdir() if x.name not in skip}
        ck(go("2026-12-30") == 0 and _json(o_ / "status.json").get("started") is False and not (o_ / "nav.csv").exists(), "before the start the book only waits")
        one = files(skip=())
        ck(go("2026-12-29") == 0 and files(skip=()) == one, "waiting writes nothing new")
        days = [str(x.date()) for x in idx if "2026-12-31" <= str(x.date()) <= "2027-02-25"]
        rcs, last = [], None
        for x in days:
            rcs.append(go(x))
            if x == days[14]:                                     # from here on: a 10:1 split and a dividend in stocks the book holds
                H_ = sorted(_json(o_ / "state.json")["lines"]["D1"]["pos"])
                adj.update({H_[0]: (days[15], 0.1), H_[-1]: (days[15], 0.99)})
            now_ = rd()
            if last is not None:
                ck(now_.iloc[:len(last)].equals(last), f"{x}: an earlier night's figures changed")
            last = now_
        ck(set(rcs) == {0} and list(last.index) == days and near(last["D1"].iloc[0], START), f"nightly runs succeed and start at $10,000: {set(rcs)}")
        S = _json(o_ / "status.json")
        tr = pd.read_csv(o_ / "trades.csv")
        ck(len(tr[tr.line == "D0"]) >= 3 and S["lines"]["D1"]["presses"] >= 1 and (tr.entry_date >= "2027-01-01").all(), f"fixture: trades and presses happen, none before the start: {len(tr)}, {S['lines']['D1']['presses']}")
        adj2 = dict(adj); adj.clear()
        for x in days:
            go(x, "plain")
        ck(np.allclose(rd("plain").to_numpy(), last.to_numpy(), atol=0.05) and len(adj2) == 2, f"a split and a dividend rescale do not change the book's value: {np.abs(rd('plain').to_numpy() - last.to_numpy()).max():.3f}")
        adj.update(adj2)
        # its own lines and industry groups (as book_d_wide uses them)
        two = {"W0": {"press": None}, "WE": {"press": "price", "calls": True}}
        for x in days[:12]:
            rc = go(x, "wide", lines_cfg=two, words={"W0": "a", "WE": "b"}, filings=lambda *a: 1 / 0, regroup=lambda P_, k_: {t: "SIC1" for t in P_["tick"]})
        wst = _json(Path(tdir) / "wide/state.json")
        ck(rc == 0 and set(wst["lines"]) == {"W0", "WE"} and 0 < len(wst["lines"]["W0"]["pos"]) <= SECTOR_MAX and not _json(Path(tdir) / "wide/status.json")["warnings"], f"three to an industry; no filings are asked for without a proof line: {len(wst['lines']['W0']['pos'])}")
        ck(go(days[12], "wide", lines_cfg=two, words={"W0": "a", "WE": "b"}, regroup=lambda P_, k_: 1 / 0) == 0 and "Industry" in _json(Path(tdir) / "wide/status.json")["warnings"][0], "unread industry groups are said")
        ck(go(days[13], "wide") == 1, "another set of lines cannot continue this record")
        # missed nights are caught up in order
        for x in days[:10] + days[13:]:
            go(x, "gap")
        ck(np.allclose(rd("gap").to_numpy(), last.to_numpy(), atol=0.05) and list(rd("gap").index) == days, "three missed nights are booked later, same result")
        # the same session again, with other data: nothing moves
        snap = files(skip=())
        ck(go(days[-1], universe=lambda: uni()[5:], filings=lambda ts, sp: 1 / 0, fetch=lambda s: 1 / 0) == 0 and files(skip=()) == snap, "a booked session is never touched again")
        # Yahoo's price quirks
        hd = sorted(_json(o_ / "state.json")["lines"]["D1"]["pos"])[0]
        nx = str(pd.bdate_range(days[-1], periods=2)[1].date())
        def odd(d_, fn):
            def f_(syms):
                b_ = {t: view(t, d_) for t in syms if t in full}
                b_[hd] = fn(b_[hd].copy())
                return b_, {}
            return f_
        import shutil
        def box(name):
            shutil.copytree(o_, Path(tdir) / name)
            return name
        def fixbar(x):                                            # the booked close was 10% too high and has been corrected since
            x.loc[pd.Timestamp(days[-1]), ["Open", "High", "Low", "Close", "Traded"]] /= 1.10
            return x
        go(nx, box("a")); go(nx, box("b"), fetch=odd(nx, fixbar))
        ck(near(rd("a")["D1"].iloc[-1], rd("b")["D1"].iloc[-1], 0.02) and any("changed" in w for w in _json(Path(tdir) / "b/status.json")["warnings"]), "a corrected close is not mistaken for a split: same shares, and it is said")
        go(nx, box("c"), fetch=odd(nx, lambda x: x.drop(pd.Timestamp(days[-1]))))
        ck(list(rd("c").index)[-1] == nx and near(rd("a")["D1"].iloc[-1], rd("c")["D1"].iloc[-1], 0.05), "a last booked day that Yahoo dropped does not stop the book")
        def latesplit(x):
            x.loc[pd.Timestamp(nx), ["Open", "High", "Low", "Close", "Traded"]] /= 4
            return x
        ck(go(nx, box("e"), fetch=odd(nx, latesplit)) == 1 and "the book waits" in _json(Path(tdir) / "e/status.json")["error"] and rd("e").equals(last), "a split Yahoo has not applied yet waits a session instead of being booked as a crash")
        def booked_day_split(syms):                               # 4:1 on the last booked day, whose bar then disappears
            b_ = {t: view(t, nx) for t in syms if t in full}
            x = b_[hd].copy()
            x["Traded"] = np.where(x.index < pd.Timestamp(days[-1]), x["Traded"] * 4, x["Traded"])
            b_[hd] = x.drop(pd.Timestamp(days[-1]))
            return b_, {hd: pd.Series([4.0], index=[pd.Timestamp(days[-1])])}
        go(nx, box("g"), fetch=booked_day_split)
        ck(list(rd("g").index)[-1] == nx and near(rd("a")["D1"].iloc[-1], rd("g")["D1"].iloc[-1], 0.05), "a dropped day that was itself a split day")
        bar = lambda c: pd.DataFrame({"Open": np.asarray(c, float), "Close": np.asarray(c, float)}, index=pd.bdate_range("2027-01-04", periods=len(c)))
        ms = [maybe_split(bar([100] * 5 + [25.5] * k), None) for k in range(1, 8)]
        mc = [maybe_split(bar([100] * 5 + [58] * k), None) for k in range(1, 4)]
        ck(ms == [True] * 5 + [False] * 2 and mc == [True, False, False] and not maybe_split(bar([100, 80, 75, 90]), None)
           and not maybe_split(bar([100, 25, 25]), pd.Timestamp("2027-01-05")), f"a split-like move waits up to five sessions, any other big move one: {ms} {mc}")
        go(days[-1], "late")                                      # a first run that comes 40 sessions late
        ck(np.allclose(rd("late").to_numpy(), last.to_numpy(), atol=0.05), f"a first run that comes late books the same record: {np.abs(rd('late').to_numpy() - last.to_numpy()).max():.2f}")
        # failures book nothing
        nxt = str(pd.bdate_range(days[-1], periods=2)[1].date())
        snap = files()
        held = sorted({t for v in _json(o_ / "state.json")["lines"].values() for t in v["pos"]})
        blank = lambda t: (lambda syms: ({**upto(nxt)(syms)[0], t: view(t, days[-1])}, {}))
        half_ = lambda syms: ({t: (view(t, nxt) if t == "SPY" or i % 2 else view(t, days[-1])) for i, t in enumerate(syms)}, {})
        for kw, word in ((dict(fetch=upto(days[-1])), "SPY has no close"), (dict(vix_fetch=lambda: pd.Series(dtype=float)), "VIX"), (dict(universe=lambda: 1 / 0), "market data"),
                         (dict(fetch=half_), "stocks have a close"), (dict(fetch=upto(nxt, drop=(held[0],))), "no price"), (dict(fetch=blank(held[0])), "no price")):
            rc, st = go(nxt, **kw), _json(o_ / "status.json")
            ck(rc == 1 and word in (st.get("error") or "") and st["lines"] == S["lines"] and st["last_good"] == days[-1] and files() == snap, f"failure '{word}' keeps the last record: {rc} {st.get('error')}")
        ck(go(nxt, filings=lambda ts, sp: 1 / 0) == 0 and any("SEC filings" in w for w in _json(o_ / "status.json")["warnings"]), "unread filings are said, not hidden")
        ck(_json(o_ / "status.json")["error"] is None and rd().iloc[:-1].equals(last), "a good night clears the error and adds one row")
        # a held stock disappears for good
        for x in days[:8]:
            go(x, "dead")
        hd = sorted({t for v in _json(Path(tdir) / "dead/state.json")["lines"].values() for t in v["pos"]})[0]
        rc = [go(x, "dead", fetch=upto(x, drop=(hd,))) for x in days[8:14]]
        st = _json(Path(tdir) / "dead/state.json")
        t_ = [t for t in st["lines"]["D0"]["trades"] + st["lines"]["D1"]["trades"] if t["ticker"] == hd and t["reason"] == "prices ended"]
        ck(rc[:4] == [1] * 4 and rc[4:] == [0, 0] and t_ and list(rd("dead").index) == days[:14], f"a vanished stock stops the book for up to four sessions, then is sold at its last price: {rc} {len(t_)}")
        (o_ / "state.json").write_text("{broken")
        ck(go(nxt) == 1 and (o_ / "state.json").read_text() == "{broken", "an unreadable record stops the run and is left alone")
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r = selftest()
        print(json.dumps(r, indent=1))
        sys.exit(0 if r["ok"] else 1)
    sys.exit(main())
