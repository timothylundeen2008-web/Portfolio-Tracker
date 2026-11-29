"""
rc_replay.py  (v1.0 — 2026-11-28)
─────────────────────────────────
LONG-TERM trial 51: does letting the regime classifier choose O11's Balanced book beat the fixed
C3 Balanced book O11 was validated with? Pre-registered in claude/rc_replay_plan_2026-11-28.md
BEFORE any replay data or returns were looked at. FAIL is final. Research, not personalized advice.

How it works
  * The LIVE code runs every session: regime_classifier.full_assessment (signals, input health,
    classification, gated target weights), target_weights, and — for the reference book RG — the
    Markets growth composite (growth_signals.assess). Only the inputs are historical: each day the
    live code receives a fetch_fred and a fetch_prices that return ONLY what was known that day.
  * Credit: Moody's BAA10Y converted to a high-yield-equivalent series by a quantile map fitted on
    the 2023-11 → 2026-11-27 overlap with the (3-year) ICE HY OAS. Spread data only; no returns.
  * Books: RL (O11 + rotated gated Balanced switching on the FIRST close = the live model book, trial 51),
    FO (O11 + fixed C3 ungated = what O11 was validated on), RO (RL with 2-close confirmation, the
    documented protocol: stability check), FG (O11 + fixed C3 gated), RG (RL with the growth composite, as
    the Markets dashboard runs it), R / F / B (no engine).
  * Same returns, stand-in chains, O11 state machine, lag and costs as offense_lab.

Run:  python rc_replay.py            (Actions; needs FRED_API_KEY and the Markets repo on the path)
      python rc_replay.py --selftest (offline, synthetic)
"""
from __future__ import annotations

import contextlib
import io
import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

import hedge_lab as hl
import offense_lab as ol
import regime_classifier as rc
from rc_probe import ClientError, get_retry, http_get, scrub

VERSION = "1.0.5"
TRIAL = 51
OUT_DIR, LOG_DIR = Path("data/rc_replay"), Path("logs/rc_replay")
FRED = "https://api.stlouisfed.org/fred"
OVERLAP_START = pd.Timestamp("2023-11-28")     # frozen: FRED serves ICE HY as a rolling 3-year window
OVERLAP_END = pd.Timestamp("2026-11-27")
CLASSIFY_START = pd.Timestamp("2004-09-01")
BOOK_START = pd.Timestamp("2005-01-03")
SPLIT = pd.Timestamp("2016-01-01")
DOLLAR_SPLICE = pd.Timestamp("2006-02-01")
MONTHLY_LAG, WEEKLY_LAG = 45, 5                               # days
NORMAL_GAP = {"M": 70, "W": 12}       # a first release later than this after the observation predates ALFRED
MISSING_CORE_MAX = 0.05
FIXED_KEY = "transition_ambiguous"
DAILY = ["DFF", "DFII10", "T10YIE", "DGS10", "DGS2", "BAA10Y", "DTWEXB", "DTWEXBGS", "BAMLH0A0HYM2"]
RELEASES = {"CPIAUCNS": "M", "CPIAUCSL": "M", "PAYEMS": "M", "RSAFS": "M", "UMCSENT": "M", "ICSA": "W"}
TAIL = {"D": 450, "M": 60, "W": 160}
SANITY = {"2007-06-01": 2.4, "2008-12-15": 21.8, "2020-03-23": 10.9, "2022-07-05": 5.8}
CAPE_URL = "http://www.econ.yale.edu/~shiller/data/ie_data.xls"
CAPE_MIN_END = pd.Timestamp("2023-06-01")   # the Yale file stopped in 2023; later months carry the last value
PRICE_WINDOW = 600
CAND = ol.CANDIDATES["O11"]


def _log(m: str) -> None:
    print(f"[rc_replay {datetime.now(timezone.utc):%H:%M:%S}] {m}", flush=True)


# ── data: FRED ──────────────────────────────────────────────────────────────

def _obs(raw: bytes) -> list:
    j = json.loads(raw.decode("utf-8"))
    if "observations" not in j:
        raise RuntimeError(f"no observations ({j.get('error_message') or list(j)[:4]})")
    return j["observations"]


def fred_daily(get: Callable, sid: str, key: str) -> pd.Series:
    url = f"{FRED}/series/observations?series_id={sid}&observation_start=1990-01-01&file_type=json&api_key={key}"
    o = _obs(get_retry(get, url, key))
    s = pd.Series(pd.to_numeric([x["value"] for x in o], errors="coerce"),
                  index=pd.to_datetime([x["date"] for x in o])).dropna()
    return s.sort_index()


def fred_first_release(get: Callable, sid: str, key: str) -> pd.DataFrame:
    """Initial releases (output_type=4): one row per observation with the date it was first published."""
    url = (f"{FRED}/series/observations?series_id={sid}&observation_start=1990-01-01&output_type=4"
           f"&realtime_start=1776-07-04&realtime_end=9999-12-31&file_type=json&api_key={key}")
    o = _obs(get_retry(get, url, key))
    df = pd.DataFrame({"obs": pd.to_datetime([x["date"] for x in o]),
                       "value": pd.to_numeric([x["value"] for x in o], errors="coerce"),
                       "rt": pd.to_datetime([x.get("realtime_start") for x in o], errors="coerce")}).dropna()
    return df.sort_values("obs").reset_index(drop=True)


def fred_snapshot(get: Callable, sid: str, key: str, day: pd.Timestamp) -> pd.Series:
    """The series as FRED published it on `day` (ALFRED vintage)."""
    d = day.date().isoformat()
    url = (f"{FRED}/series/observations?series_id={sid}&observation_start=1990-01-01&realtime_start={d}"
           f"&realtime_end={d}&file_type=json&api_key={key}")
    o = _obs(get_retry(get, url, key))
    return pd.Series(pd.to_numeric([x["value"] for x in o], errors="coerce"),
                     index=pd.to_datetime([x["date"] for x in o])).dropna().sort_index()


def release_series(get: Callable, sid: str, key: str, freq: str) -> pd.DataFrame:
    """First releases where ALFRED has them, plus the observations ALFRED does not return at all.
    FRED's output_type=4 omits observations first published before the series' first archived vintage
    (ICSA: everything before 2009). Those are taken from that FIRST vintage (the series as published on
    the archive's first day: no later benchmark or seasonal revisions, so no false step at the seam) and
    become usable after the pre-registered fixed lag (month end + 45 days / week end + 5 days).
    Usable-from dates are then made non-decreasing in observation order: a later observation is never
    usable before an earlier one (this only ever delays a row; independent review 2026-11-28)."""
    fr = fred_first_release(get, sid, key)
    if not len(fr):
        raise RuntimeError(f"FRED {sid}: no first releases")
    first = fr["obs"].min()
    snap = fred_snapshot(get, sid, key, fr["rt"].min())
    old = snap[snap.index < first]
    out = availability(fr, freq)
    if len(old):
        lag = pd.Timedelta(days=MONTHLY_LAG if freq == "M" else WEEKLY_LAG)
        base = old.index + (pd.offsets.MonthEnd(0) if freq == "M" else pd.Timedelta(0))
        add = pd.DataFrame({"obs": old.index, "value": old.to_numpy(dtype=float), "rt": pd.NaT,
                            "avail": pd.DatetimeIndex(base) + lag, "pre_alfred": True})
        out = pd.concat([add, out], ignore_index=True)
    out = out.sort_values("obs").reset_index(drop=True)
    out["avail"] = pd.to_datetime(out["avail"]).cummax()
    return out


def availability(df: pd.DataFrame, freq: str) -> pd.DataFrame:
    """Usable-from date of each observation. A first release far after the observation date means the
    observation predates ALFRED's archive; it then becomes usable after a fixed publication lag."""
    lag = pd.Timedelta(days=MONTHLY_LAG if freq == "M" else WEEKLY_LAG)
    base = df["obs"] + (pd.offsets.MonthEnd(0) if freq == "M" else pd.Timedelta(0))
    pre = (df["rt"] == df["rt"].min()) & ((df["rt"] - df["obs"]).dt.days > NORMAL_GAP[freq])
    out = df.copy()
    out["avail"] = np.where(pre, base + lag, df["rt"])
    out["avail"] = pd.to_datetime(out["avail"])
    out["pre_alfred"] = pre
    return out


# ── data: credit map ────────────────────────────────────────────────────────

def build_map(hy: pd.Series, baa: pd.Series, end: pd.Timestamp = OVERLAP_END,
              start: pd.Timestamp = OVERLAP_START) -> dict:
    """Monotone quantile map BAA10Y → HY-equivalent on the overlap (through `end`), with straight-line
    tails whose slopes come from OLS of HY on BAA over the top / bottom 20% of BAA days."""
    both = pd.concat([hy.rename("hy"), baa.rename("baa")], axis=1).dropna()
    both = both[(both.index >= start) & (both.index <= end)]
    if len(both) < 400 or (both.index[0] - start).days > 5:
        raise RuntimeError(f"HY/BAA overlap must run from {start.date()} (got "
                           f"{both.index[0].date() if len(both) else None}, {len(both)} days)")
    if len(both) < 400:
        raise RuntimeError(f"HY/BAA overlap too short: {len(both)} days")
    qs = np.linspace(0, 1, 101)
    qb, qh = both["baa"].quantile(qs).to_numpy(), both["hy"].quantile(qs).to_numpy()
    xb, xh = [], []
    for b, h in zip(qb, qh):                     # unique, increasing x for interpolation
        if xb and b <= xb[-1] + 1e-12:
            xh[-1] = max(xh[-1], h)
            continue
        xb.append(float(b)); xh.append(float(h))
    xh = list(np.maximum.accumulate(xh))

    def slope(sub):
        if len(sub) < 20 or sub["baa"].std() <= 0:
            return None
        s = float(np.polyfit(sub["baa"], sub["hy"], 1)[0])
        return s if s > 0 else None
    full = slope(both)
    hi = slope(both[both["baa"] >= both["baa"].quantile(0.8)]) or full
    lo = slope(both[both["baa"] <= both["baa"].quantile(0.2)]) or full
    if hi is None or lo is None:
        raise RuntimeError("HY/BAA map: no positive slope on the overlap")
    return {"xb": xb, "xh": xh, "slope_hi": hi, "slope_lo": lo, "slope_full": full, "n": int(len(both)),
            "first": str(both.index[0].date()), "last": str(both.index[-1].date()),
            "hy_range": [round(float(both["hy"].min()), 2), round(float(both["hy"].max()), 2)],
            "baa_range": [round(float(both["baa"].min()), 2), round(float(both["baa"].max()), 2)]}


def apply_map(m: dict, b) -> np.ndarray:
    b = np.asarray(b, dtype=float)
    xb, xh = np.asarray(m["xb"]), np.asarray(m["xh"])
    out = np.interp(b, xb, xh)
    out = np.where(b > xb[-1], xh[-1] + m["slope_hi"] * (b - xb[-1]), out)
    out = np.where(b < xb[0], xh[0] + m["slope_lo"] * (b - xb[0]), out)
    return out


# ── data: CAPE ──────────────────────────────────────────────────────────────

def parse_shiller(raw: bytes) -> pd.Series:
    """Monthly CAPE from Shiller's ie_data.xls ('Data' sheet), indexed by month start."""
    df = pd.read_excel(io.BytesIO(raw), sheet_name="Data", header=None)
    hdr = None
    for i in range(min(40, len(df))):
        row = [str(x).strip() for x in df.iloc[i].tolist()]
        if row and row[0] == "Date" and "CAPE" in row:
            hdr = i
            break
    if hdr is None:
        raise RuntimeError("Shiller file: no header row with Date and CAPE")
    cols = [str(x).strip() for x in df.iloc[hdr].tolist()]
    body = df.iloc[hdr + 1:, [0, cols.index("CAPE")]]
    body.columns = ["d", "cape"]
    d = pd.to_numeric(body["d"], errors="coerce")
    v = pd.to_numeric(body["cape"], errors="coerce")
    ok = d.notna() & v.notna() & (v > 0)
    yr = np.floor(d[ok]).astype(int)
    mo = np.rint((d[ok] - yr) * 100).astype(int)
    good = (mo >= 1) & (mo <= 12)
    idx = pd.to_datetime({"year": yr[good], "month": mo[good], "day": 1})
    return pd.Series(v[ok][good].to_numpy(), index=pd.DatetimeIndex(idx)).sort_index()


def cape_known(cape: pd.Series, t: pd.Timestamp) -> Optional[float]:
    """CAPE for month m is usable from the end of month m+1."""
    if cape is None or not len(cape):
        return None
    usable = cape.index + pd.offsets.MonthEnd(2)
    s = cape[usable <= t]
    return float(s.iloc[-1]) if len(s) else None


# ── point-in-time views handed to the live code ─────────────────────────────

class PIT:
    """fetch_fred(series_id, api_key, start) as the live code calls it, returning only what was known
    on day t: daily series through the previous session, releases from their usable-from date."""
    ALIAS = {"BAMLH0A0HYM2": "HYEQ", "DTWEXBGS": "DOLLAR"}

    def __init__(self, daily: dict, releases: dict):
        self.daily = {k: (s.index.to_numpy(), s.to_numpy(dtype=float)) for k, s in daily.items()}
        self.rel = {}
        for k, (df, f) in releases.items():
            self.rel[k] = (df["obs"].to_numpy(), df["value"].to_numpy(dtype=float), df["avail"].to_numpy(), f)
        self.requested: set = set()

    def view(self, t: pd.Timestamp) -> Callable:
        t64 = np.datetime64(t)

        def fetch_fred(series_id: str, api_key: str = "", start=None) -> pd.Series:
            self.requested.add(series_id)
            sid = self.ALIAS.get(series_id, series_id)
            if series_id == "BAMLC0A0CM":
                return pd.Series(dtype=float)                 # IG OAS: collected live, never used
            if sid in self.daily:
                d, v = self.daily[sid]
                j = int(np.searchsorted(d, t64, side="left"))   # strictly before t
                i = max(0, j - TAIL["D"])
                return pd.Series(v[i:j], index=pd.DatetimeIndex(d[i:j]))
            if sid in self.rel:
                o, v, a, f = self.rel[sid]
                m = a <= t64
                o, v = o[m], v[m]
                n = TAIL[f]
                return pd.Series(v[-n:], index=pd.DatetimeIndex(o[-n:]))
            raise KeyError(f"replay has no point-in-time series for {series_id}")
        return fetch_fred


class Prices:
    """fetch_prices(ticker, period) through day k's close: sleeves on their stand-in chain index (what
    the book holds), other tickers on their own adjusted close."""

    def __init__(self, data: dict):
        cal = data["cal"]
        self.cal = cal
        self.arr = {}
        for s in data["rets"].columns:
            r = data["rets"][s]
            f = r.first_valid_index()
            p = pd.Series(np.nan, index=cal)
            if f is not None:
                p[f:] = (1 + r[f:].fillna(0.0)).cumprod().to_numpy()
            self.arr[s] = p.to_numpy(dtype=float)
        for t, s in data["closes"].items():
            if t in hl.PROXIES or t.startswith("^"):
                continue
            self.arr[t] = hl._norm(s).reindex(cal).ffill(limit=3).to_numpy(dtype=float)
        self.requested: set = set()

    def view(self, k: int) -> Callable:
        def fetch_prices(ticker: str, period: str = "1y") -> pd.Series:
            self.requested.add(ticker)
            a = self.arr.get(ticker)
            if a is None:
                return pd.Series(dtype=float)
            i = max(0, k + 1 - PRICE_WINDOW)
            s = pd.Series(a[i:k + 1], index=self.cal[i:k + 1])
            return s.dropna()
        return fetch_prices


@contextlib.contextmanager
def sealed():
    """No hidden live fetch and no disk read of a prior regime during the replay."""
    def boom(*a, **k):
        raise RuntimeError("live fetch attempted inside the replay")
    saved = (rc._inline_fetch_prices, rc._inline_fetch_fred, rc.prior_regime_from_disk,
             rc.compute_signals.__defaults__)
    rc._inline_fetch_prices, rc._inline_fetch_fred = boom, boom
    rc.prior_regime_from_disk = lambda *a, **k: None
    d = list(rc.compute_signals.__defaults__)
    rc.compute_signals.__defaults__ = (d[0], boom, boom, d[3])
    try:
        yield
    finally:
        (rc._inline_fetch_prices, rc._inline_fetch_fred, rc.prior_regime_from_disk,
         rc.compute_signals.__defaults__) = saved


# ── the daily replay ────────────────────────────────────────────────────────

def _norm_w(w: dict) -> dict:
    return {k: float(v) for k, v in w.items() if float(v) != 0.0}


def replay(pit: PIT, prices: Prices, cape: pd.Series, growth_fn: Optional[Callable], days, progress=True) -> dict:
    """One row per session: raw and confirmed keys (with and without growth) and the Balanced books."""
    rows = []
    conf = confG = None
    prev_raw = prev_rawG = None
    prev_ok = prev_okG = None
    pos = {d: i for i, d in enumerate(prices.cal)}
    t0 = time.time()
    with sealed():
        for n, t in enumerate(days):
            k = pos[t]
            pf, pp = pit.view(t), prices.view(k)
            cp = cape_known(cape, t)
            A = rc.full_assessment("", fetch_fred=pf, fetch_prices=pp, cape=cp, top20_concentration_pct=None,
                                   growth=None, prior_regime=prev_raw or FIXED_KEY)
            sig, raw = A["signals"], A["regime"]["key"]
            failed = bool(A["data_health"]["failed"])
            if conf is None:
                conf = raw
            elif not failed and raw == prev_ok and raw != conf:
                conf = raw                                   # 2 consecutive healthy prints
            w1 = _norm_w(A["targets"])
            wc = w1 if conf == raw else _norm_w(rc.target_weights(conf, fetch_prices=pp, signals=sig, gate=True))
            wfg = _norm_w(rc.target_weights(FIXED_KEY, fetch_prices=pp, signals=sig, gate=True))
            row = {"date": t, "raw": raw, "conf": conf, "failed": failed, "w1": w1, "wc": wc, "wfg": wfg,
                   "reason": A["regime"].get("transition_reason"),
                   "hy": sig.hy_oas, "cape": cp, "short_real": sig.short_real_rate}
            if growth_fn is not None:
                G = growth_fn(pf)
                if failed:
                    rawG = rc.held_regime(A["data_health"], prev_rawG or FIXED_KEY)["key"]
                else:
                    rawG = rc.classify_regime(sig, fetch_prices=pp, cape=cp, top20_concentration_pct=None,
                                              growth=G)["key"]
                if confG is None:
                    confG = rawG
                elif not failed and rawG == prev_okG and rawG != confG:
                    confG = rawG
                row.update(rawG=rawG, confG=confG, growth=G.get("state"),
                           wg1=_norm_w(rc.target_weights(rawG, fetch_prices=pp, signals=sig, gate=True)))
                prev_rawG = rawG
                prev_okG = None if failed else rawG
            rows.append(row)
            prev_raw = raw
            prev_ok = None if failed else raw
            if progress and n % 500 == 0:
                _log(f"  {t.date()}  {raw:24s} conf {conf:24s} ({time.time() - t0:.0f}s)")
    return {"rows": rows}


# ── books ───────────────────────────────────────────────────────────────────

def make_weights(st: pd.Series, bal_by_day: dict, engine: bool, lag: int = ol.LAG, bal_lag: int = 0) -> Callable:
    """weights_on(d): O11's book for the state seen `lag` sessions before d (offense_lab.weights_fn), with
    the Balanced book of row d - bal_lag. The live model book applies the evening's regime targets the
    same session (model_book.advance books row d with that day's weights) and lags only the engine state,
    so bal_lag = 0 (independent review 2, 2026-11-28). Row d already uses data through d's close only."""
    cal = list(st.index)
    lagged = st.shift(lag)
    lagged.iloc[:lag] = st.iloc[0]
    m = lagged.to_dict()
    back = {cal[i]: cal[max(0, i - bal_lag)] for i in range(len(cal))}

    def w(d):
        b = bal_by_day[back[d]]
        return dict(ol.book_for(m[d], CAND, b)) if engine else dict(b)
    return w


def run_books(data: dict, rep: dict, c3: dict, with_growth: bool) -> dict:
    cal = data["cal"]
    st = ol.states(CAND["kind"], data["levels"], ol.MA, rets=data["rets"], credit=True)
    days = cal[cal >= BOOK_START - pd.Timedelta(days=10)]
    by = {r["date"]: r for r in rep["rows"]}

    def series(field):
        out, last = {}, dict(c3)
        for d in cal:
            if d in by:
                last = by[d][field]
            out[d] = last
        return out
    fixed = {d: dict(c3) for d in cal}
    base = {d: {k: float(v) for k, v in rc.BASE_WEIGHTS.items()} for d in cal}
    books = {"RL": (series("w1"), True), "FO": (fixed, True), "RO": (series("wc"), True),
             "FG": (series("wfg"), True), "R": (series("w1"), False), "F": (fixed, False), "B": (base, False)}
    if with_growth:
        books["RG"] = (series("wg1"), True)
    out = {}
    for k, (bal, eng) in books.items():
        sim = hl.simulate(days, data["rets"], make_weights(st, bal, eng), None, breaker=False, cost_bps=ol.COST_BPS)
        out[k] = sim
    # guard: RL's code path with the fixed C3 book must reproduce offense_lab's own O11 run exactly
    lab = hl.simulate(days, data["rets"], ol.weights_fn(st, CAND, c3, ol.LAG), None, breaker=False,
                      cost_bps=ol.COST_BPS)
    guard = float((out["FO"]["nav"] - lab["nav"]).abs().max())
    spy = data["rets"]["SPY"].reindex(days).fillna(0.0)
    agg = data["rets"]["AGG"].reindex(days).fillna(0.0) if "AGG" in data["rets"] else spy * 0
    navs = {k: v["nav"] for k, v in out.items()}
    navs["SPY"] = (1 + spy).cumprod()
    navs["60/40"] = (1 + 0.6 * spy + 0.4 * agg).cumprod()
    return {"sims": out, "navs": navs, "guard": guard, "states": st, "days": days}


# ── verdict ─────────────────────────────────────────────────────────────────

def full_years(nav: pd.Series, start: pd.Timestamp, end: Optional[pd.Timestamp]) -> pd.Series:
    y = ol.year_returns(nav, BOOK_START)
    last_full = nav.index[-1].year - (0 if (nav.index[-1].month == 12 and nav.index[-1].day >= 28) else 1)
    keep = [d for d in y.index if d.year >= start.year and d.year <= last_full and (end is None or d <= end)]
    return y.loc[keep]


def halves(nav: pd.Series) -> dict:
    end1 = SPLIT - pd.Timedelta(days=1)
    out = {"full": ol.window_stats(nav, BOOK_START), "2005-15": ol.window_stats(nav, BOOK_START, end1),
           "2016-26": ol.window_stats(nav, SPLIT)}
    for h, (a_, b_) in (("2005-15", (BOOK_START, end1)), ("2016-26", (SPLIT, None))):
        y = full_years(nav, a_, b_)
        out[h]["worst_year"] = round(float(y.min()), 2) if len(y) else None
    return out


def bar(ro: dict, fo: dict) -> list:
    why = []
    for h in ("2005-15", "2016-26"):
        a, b = ro[h], fo[h]
        need = ("cagr_pct", "max_dd_pct", "worst_year")
        if any(a.get(k) is None or b.get(k) is None or a.get(k) != a.get(k) or b.get(k) != b.get(k) for k in need):
            why.append(f"{h}: a statistic is missing (RL {a}, FO {b})")
            continue
        better = (a["cagr_pct"] - b["cagr_pct"] >= 0.5) or (a["max_dd_pct"] > b["max_dd_pct"] and a["cagr_pct"] >= b["cagr_pct"])
        if not better:
            why.append(f"{h}: RL CAGR {a['cagr_pct']}% vs FO {b['cagr_pct']}% (needs +0.5) and max DD "
                       f"{a['max_dd_pct']}% vs {b['max_dd_pct']}% (needs shallower at no lower CAGR)")
        if a["worst_year"] < b["worst_year"] - 2.0:
            why.append(f"{h}: worst year {a['worst_year']}% vs FO {b['worst_year']}% (more than 2 pts worse)")
    return why


def regime_stats(rep: dict, field: str) -> dict:
    df = pd.DataFrame(rep["rows"]).set_index("date")
    df = df[df.index >= BOOK_START]
    if field not in df:
        return {}
    s = df[field]
    share = s.value_counts(normalize=True).mul(100).round(1).to_dict()
    changes = int((s != s.shift(1)).iloc[1:].sum())
    spells = []
    for d, k in s[s != s.shift(1)].items():
        if d.year in (2007, 2008, 2009, 2020, 2022):
            spells.append(f"{d.date()} {k}")
    return {"share_pct": share, "changes": changes, "spells": spells}


def analyse(data: dict, rep: dict, c3: dict, hymap: dict, hyeq: pd.Series, with_growth: bool) -> dict:
    df = pd.DataFrame(rep["rows"]).set_index("date")
    in_win = df[df.index >= BOOK_START]
    miss = float(in_win["failed"].mean()) if len(in_win) else 1.0
    B = run_books(data, rep, c3, with_growth)
    stats = {k: halves(v) for k, v in B["navs"].items()}
    fails = bar(stats["RL"], stats["FO"])
    if miss > MISSING_CORE_MAX:
        verdict = f"INVALID (core inputs missing on {miss:.1%} of days > {MISSING_CORE_MAX:.0%})"
    elif B["guard"] > 1e-9:
        verdict = f"INVALID (guard: the replay's O11 path does not reproduce offense_lab, gap {B['guard']:.2e})"
    else:
        verdict = "FAIL" if fails else "PASS"
    a_, b_ = stats["RO"]["full"], stats["FO"]["full"]
    stable = None not in (a_.get("cagr_pct"), b_.get("cagr_pct"), a_.get("max_dd_pct"), b_.get("max_dd_pct")) and (
        (a_["cagr_pct"] - b_["cagr_pct"] >= 0.5) or (a_["max_dd_pct"] > b_["max_dd_pct"] and a_["cagr_pct"] >= b_["cagr_pct"]))
    bal_changes = int(sum(1 for a, b in zip(in_win["w1"].iloc[1:], in_win["w1"].iloc[:-1]) if a != b))
    turnover = {k: round(float(v["turnover"][v.index >= BOOK_START].sum()), 1) for k, v in B["sims"].items()}
    cover = {k: round(float(v["coverage"][v.index >= BOOK_START].min()), 3) for k, v in B["sims"].items()}
    sanity = {d: {"hyeq": round(float(hyeq.asof(pd.Timestamp(d))), 2), "ice_published": v}
              for d, v in SANITY.items()}
    r = {"version": VERSION, "trial": TRIAL, "verdict": verdict, "fails": fails, "stable_2close": bool(stable),
            "stats": stats, "guard_gap": B["guard"], "missing_core_share": round(miss, 4),
            "regimes_RL": regime_stats(rep, "raw"), "regimes_RO": regime_stats(rep, "conf"),
            "regimes_RG": regime_stats(rep, "rawG") if with_growth else {},
            "balanced_changes": bal_changes, "turnover": turnover, "coverage_min": cover, "hy_map": hymap,
            "hy_sanity": sanity, "window": [str(BOOK_START.date()), str(B["days"][-1].date())],
            "growth_states": in_win["growth"].value_counts(normalize=True).mul(100).round(1).to_dict()
            if "growth" in in_win else {}}
    return r, B["navs"]


# ── output ──────────────────────────────────────────────────────────────────

def _p(x):
    return "—" if x is None or (isinstance(x, float) and x != x) else f"{x:.2f}%"


def render(r: dict, stamp: str) -> str:
    S = r["stats"]
    cols = [c for c in ("RL", "FO", "RO", "FG", "RG", "R", "F", "B", "SPY", "60/40") if c in S]
    L = [f"# Regime classifier replay {VERSION} — trial {r['trial']} — {stamp}", "",
         "Pre-registered in `claude/rc_replay_plan_2026-11-28.md`. Research, not personalized advice.", "",
         f"## RL (O11 + classifier-rotated Balanced, as the live model book runs it) vs FO (O11 + fixed C3): **{r['verdict']}**",
         f"- Fails: {'; '.join(r['fails']) or 'none'}",
         f"- Stable (RO, the 2-close protocol, full window): {'yes' if r['stable_2close'] else 'no'}",
         f"- Guard (replay O11 path = offense_lab O11): gap {r['guard_gap']:.2e}; core inputs missing on "
         f"{r['missing_core_share']:.2%} of days", f"- Window {r['window'][0]} → {r['window'][1]}", "",
         "| | " + " | ".join(cols) + " |", "|---" * (len(cols) + 1) + "|"]
    for lab, h, k in (("CAGR full", "full", "cagr_pct"), ("CAGR 2005–15", "2005-15", "cagr_pct"),
                      ("CAGR 2016–26", "2016-26", "cagr_pct"), ("Max DD full", "full", "max_dd_pct"),
                      ("Max DD 2005–15", "2005-15", "max_dd_pct"), ("Max DD 2016–26", "2016-26", "max_dd_pct"),
                      ("Worst year 2005–15", "2005-15", "worst_year"), ("Worst year 2016–25", "2016-26", "worst_year"),
                      ("Sharpe full", "full", "sharpe")):
        L.append(f"| {lab} | " + " | ".join(
            (str(S[c][h].get(k)) if k == "sharpe" else _p(S[c][h].get(k))) for c in cols) + " |")
    L.append("| Turnover (×) | " + " | ".join(str(r["turnover"].get(c, "")) for c in cols) + " |")
    L += ["", "Books: RL = O11 + rotated gated Balanced, switching on the first close (trial 51, the live model "
          "book); FO = O11 + fixed C3 ungated (as validated); RO = RL with 2-close confirmation (the documented "
          "protocol; stability check); FG = O11 + fixed C3 gated; RG = RL with the Markets growth composite "
          "(caveat: first-release payroll and retail levels mix vintages across benchmark revisions); "
          "R / F / B = RL's rotated book / fixed C3 / base with no engine. Rotated Balanced books use that "
          "session's targets (as the live book); the engine state lags one session.",
          "Known deviation: live passes top-20 concentration (manual 50.8% in 2026); no history exists, so the "
          "replay's valuation guard runs on CAPE alone.", "",
          "## Regimes (from 2005)", f"- RL's Balanced book changed on {r['balanced_changes']} days; "
          f"regime changes: RL {r['regimes_RL'].get('changes')}, RO {r['regimes_RO'].get('changes')}",
          "- Share of days (RL): " + ", ".join(f"{k} {v}%" for k, v in r["regimes_RL"].get("share_pct", {}).items())]
    if r["regimes_RG"]:
        L.append("- With growth (RG): " + ", ".join(f"{k} {v}%" for k, v in r["regimes_RG"]["share_pct"].items()))
        L.append("- Growth composite states: " + ", ".join(f"{k} {v}%" for k, v in r["growth_states"].items()))
    L.append("- Spells 2007–09, 2020, 2022 (RO, confirmed): " + "; ".join(r["regimes_RO"].get("spells", [])[:40]))
    m = r["hy_map"]
    L += ["", "## Credit map (BAA10Y → HY-equivalent)",
          f"- Overlap {m['first']} → {m['last']} ({m['n']} days); HY {m['hy_range']}, BAA {m['baa_range']}; "
          f"tail slopes hi {m['slope_hi']:.2f}, lo {m['slope_lo']:.2f} (full {m['slope_full']:.2f})",
          "- Sanity (not a bar): " + "; ".join(f"{d}: HYeq {v['hyeq']} vs ICE ≈ {v['ice_published']}"
                                               for d, v in r["hy_sanity"].items()),
          f"- Minimum daily coverage: " + ", ".join(f"{k} {v}" for k, v in r["coverage_min"].items()),
          (f"- CAPE: Shiller's file ends; the last value ({r['cape_carried']['value']}) is carried forward from "
           f"{r['cape_carried']['from']} ({r['cape_carried']['days']} sessions; RL goldilocks on "
           f"{r['cape_carried']['rl_goldilocks_days']} of them; the guard blocks only at CAPE ≥ 40)"
           if r.get("cape_carried") else ""),
          "- Data notes: " + "; ".join(r.get("gaps", [])),
          "", f"*rc_replay.py {VERSION}*"]
    return "\n".join(L) + "\n"


def _jsonable(v):
    if isinstance(v, dict):
        return {(k.date().isoformat() if isinstance(k, pd.Timestamp) else str(k)): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, np.integer):
        return int(v)
    if isinstance(v, (np.floating, float)):
        return float(v) if np.isfinite(v) else None
    if isinstance(v, pd.Timestamp):
        return v.date().isoformat()
    return v


def write_outputs(r: dict, navs: dict, stamp: str, key: str = "") -> str:
    md = render(r, stamp)
    js = json.dumps(_jsonable(r), indent=1, default=str, allow_nan=False)
    if key and (key in md or key in js):
        raise RuntimeError("refusing to write: the FRED key appears in the output")
    OUT_DIR.mkdir(parents=True, exist_ok=True); LOG_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "summary.json").write_text(js)
    pd.DataFrame(navs).to_csv(OUT_DIR / "navs.csv", float_format="%.6f")
    (LOG_DIR / "latest.md").write_text(md)
    (LOG_DIR / f"{stamp}.md").write_text(md)
    return md


# ── load and run ────────────────────────────────────────────────────────────

def load_inputs(get: Callable, key: str, closes: dict, cape_raw: bytes) -> dict:
    daily = {sid: fred_daily(get, sid, key) for sid in DAILY}
    releases = {sid: (release_series(get, sid, key, f), f) for sid, f in RELEASES.items()}
    gaps = []
    for sid, s in daily.items():
        if not len(s):
            raise RuntimeError(f"FRED {sid}: no data")
    for sid, (df, f) in releases.items():
        if not len(df) or df["obs"].min() > pd.Timestamp("2002-06-30"):
            raise RuntimeError(f"FRED {sid} first releases do not reach 2002 ({len(df)} rows)")
        pre = int(df["pre_alfred"].sum())
        if pre:
            seam = df.index[~df["pre_alfred"].to_numpy()][0] if (~df["pre_alfred"]).any() else None
            step = ""
            if seam is not None and seam > 0:
                a_, b_ = float(df["value"].iloc[seam - 1]), float(df["value"].iloc[seam])
                step = f"; step at the seam {df['obs'].iloc[seam - 1].date()} → {df['obs'].iloc[seam].date()}: {a_:g} → {b_:g}"
            gaps.append(f"{sid}: {pre} observations predate ALFRED (from its first vintage, usable after a fixed lag){step}")
    if daily["DFII10"].index[0] > pd.Timestamp("2003-03-01") or daily["BAA10Y"].index[0] > pd.Timestamp("2003-01-31"):
        raise RuntimeError("DFII10 or BAA10Y does not reach early 2003")
    hymap = build_map(daily["BAMLH0A0HYM2"], daily["BAA10Y"])
    hyeq = pd.Series(apply_map(hymap, daily["BAA10Y"].to_numpy()), index=daily["BAA10Y"].index)
    old, new = daily["DTWEXB"], daily["DTWEXBGS"]
    j = new.index[new.index >= DOLLAR_SPLICE][0]
    scale = float(new.loc[j]) / float(old.asof(j))
    dollar = pd.concat([old[old.index < j] * scale, new[new.index >= j]])
    dd = {k: v for k, v in daily.items() if k not in ("BAMLH0A0HYM2", "DTWEXB", "DTWEXBGS")}
    dd["HYEQ"], dd["DOLLAR"] = hyeq, dollar
    cape = parse_shiller(cape_raw)
    if not len(cape) or cape.index[-1] < CAPE_MIN_END or cape.index[0] > pd.Timestamp("2002-01-01"):
        raise RuntimeError(f"Shiller CAPE coverage {cape.index[0] if len(cape) else None} → "
                           f"{cape.index[-1] if len(cape) else None}")
    # amendment (run 2, 2026-11-28): Shiller's Yale file ends 2023-09. After it, the replay carries the last
    # published CAPE forward (the latest value a point-in-time replay can know); the valuation guard blocks at
    # CAPE 40, a level Shiller CAPE did not reach between 2005 and 2023-09. Reported, with the affected days.
    gaps.append(f"CAPE (Shiller) ends {cape.index[-1].date()} at {float(cape.iloc[-1]):.1f}; "
                f"carried forward after {(cape.index[-1] + pd.offsets.MonthEnd(2)).date()}")
    return {"pit": PIT(dd, releases), "hymap": hymap, "hyeq": hyeq, "cape": cape, "gaps": gaps}


def run(get: Callable, key: str, closes: dict, cape_raw: bytes, growth_fn: Optional[Callable],
        progress: bool = True) -> tuple:
    need = ["SPY", "QQQ", *ol.SECTORS9, "^IRX", *ol.CREDIT_PAIR]
    miss = [t for t in need if t not in closes]
    if miss:
        raise RuntimeError(f"prices missing for {', '.join(miss)}")
    _log("FRED and CAPE ...")
    inp = load_inputs(get, key, closes, cape_raw)
    data = ol.build_data(closes)
    prices = Prices(data)
    c3 = {k: float(v) for k, v in rc.target_weights(hl.REGIME, gate=False).items()}
    days = data["cal"][data["cal"] >= CLASSIFY_START]
    _log(f"replaying {len(days)} sessions ...")
    rep = replay(inp["pit"], prices, inp["cape"], growth_fn, days, progress)
    r, navs = analyse(data, rep, c3, inp["hymap"], inp["hyeq"], growth_fn is not None)
    r["gaps"] = inp["gaps"]
    cut = inp["cape"].index[-1] + pd.offsets.MonthEnd(2)
    after = [x for x in rep["rows"] if x["date"] > cut and x["date"] >= BOOK_START]
    r["cape_carried"] = {"from": str(cut.date()), "value": round(float(inp["cape"].iloc[-1]), 2), "days": len(after),
                         "rl_goldilocks_days": sum(1 for x in after if x["raw"] == "goldilocks"),
                         "rl_valuation_guard_days": sum(1 for x in after if x["raw"] == "transition_ambiguous"
                                                        and "valuation" in str(x.get("reason", "")))}
    r["fred_requested"] = sorted(inp["pit"].requested)
    r["prices_requested"] = sorted(prices.requested)
    unknown = sorted(t for t in prices.requested if t not in prices.arr)
    if unknown:
        r["gaps"].append(f"price requested with no series (failed closed as live): {', '.join(unknown)}")
    return r, navs


def fetch_all(fetch: Callable, tickers: list, tries: int = 3, pause: float = 10.0) -> dict:
    """pause, 3×pause, 6×pause between tries (10 / 30 / 60 s)."""
    """Every ticker or nothing: yfinance's 'database is locked' drops funds at random (seen for AGG on
    2026-11-28), and a missing fund must never fall back to its stand-in silently."""
    closes = fetch(tickers, start=ol.HISTORY_START)
    for i in range(tries):
        miss = [t for t in tickers if t not in closes]
        if not miss:
            break
        _log(f"retry {i + 1}: {', '.join(miss)}")
        time.sleep(pause * (1, 3, 6)[min(i, 2)])
        closes.update(fetch(miss, start=ol.HISTORY_START))
    miss = [t for t in tickers if t not in closes]
    if miss:
        raise RuntimeError(f"prices missing after {tries} retries: {', '.join(miss)}")
    return closes


def main() -> int:
    key = os.environ.get("FRED_API_KEY", "").strip()
    if not key:
        print("[rc_replay] FRED_API_KEY is not set; nothing written.")
        return 1
    try:
        markets = os.environ.get("MARKETS_DIR", "markets/Dashboard/Repression_Dashboard_Claude")
        sys.path.insert(0, markets)
        import growth_signals as gs
        growth_fn = lambda pf: gs.assess(pf, "")
        tickers = sorted(set(hl.all_tickers()) | set(ol.EXTRA_TICKERS))
        _log("prices ...")
        closes = fetch_all(hl.yf_fetch, tickers)
        cape_raw = get_retry(http_get, CAPE_URL, "")
        r, navs = run(http_get, key, closes, cape_raw, growth_fn)
        stamp = datetime.now(timezone.utc).date().isoformat()
        if r["verdict"].startswith("INVALID"):           # no returns are shown for an invalid run
            print(f"[rc_replay] {r['verdict']}; core-input missing share {r['missing_core_share']:.2%}; "
                  f"guard gap {r['guard_gap']:.2e}. Nothing written.")
            return 1
        print(write_outputs(r, navs, stamp, key))
        return 0
    except Exception as e:
        print(f"[rc_replay] DATA FAILURE: {scrub(f'{type(e).__name__}: {e}', key)}; nothing written.")
        return 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        from rc_replay_test import selftest
        out = selftest()
        print(json.dumps(out, indent=2, default=str))
        sys.exit(0 if out["ok"] else 1)
    sys.exit(main())
