"""
credit_lab.py  (v1.0 — 2026-11-30)
──────────────────────────────────
LONG-TERM book only. O11's credit confirmation on the 50-day fast exit, pre-registered in
claude/credit_lab_2026-11-30.md before any run. Long-term trials 51 -> 54.

Matt 2026-11-30: "less accurate is concerning for timing for me … something less accurate or lagging a bit
can lead to more dollars lost … relentless in our pursuit of profits." The credit probe (2026-11-29) found the
live gate (VWEHX/VFITX below its 50-day on 2 closes) confirmed only 5 of 25 critical spread-widening days;
HYG/IEF tracked the spread a little better. This lab measures the difference in dollars.

Candidates (everything else in O11 unchanged; Balanced = fixed C3, live since trial 51):
  C0  VWEHX/VFITX weak on 2 closes (live; must reproduce offense_lab O11 exactly)
  C1  HYG/IEF weak on 2 closes                               (trial 52)
  C2  VWEHX/VFITX OR HYG/IEF weak, each on 2 closes          (trial 53)
  C3  VWEHX/VFITX weak on 1 close                            (trial 54)
Before HYG/IEF's 50-day is known, C1 and C2 use the VWEHX/VFITX gate (one shared path).
Unknown credit = no confirmation needed (the plain 50-day exit), as in offense_lab.

Decision window E 2007-07-02 -> last session; halves E1 -> 2016-12-30, E2 2017-01-03 ->. Bars in BAR.
Any data failure aborts with nothing written (no trial spent).

v1.0.1 (independent review, before any run): HYG/IEF counts as known only from the 2nd close with its
50-day (C1 = C0 through HYG's first 50 + 1 sessions; text amended to match); whipsaw = back to Offense within
40 sessions (text amended: the 20-session cooldown makes "within 20" empty); abort if either credit RATIO or
its 50-day is NaN anywhere in E (a hole split across the two funds), if a signal input ends more than a
week (about 4 sessions) before SPY, or if HYG/IEF is unchanged for > 10 sessions in a row in E (VWEHX
and VFITX: both together, since a cent-quoted fund NAV can sit still for weeks); E ends on the last session every
signal input has; timing matches same-day exits first and reports n/a when fewer than 20 sessions follow.

Run:  python credit_lab.py            (Actions)
      python credit_lab.py --selftest (offline)
"""
from __future__ import annotations

import io
import json
import os
import sys
from datetime import date
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

import hedge_lab as hl
import offense_lab as ol

VERSION = "1.0.1"
OUT_DIR, LOG_DIR = Path("data/credit_lab"), Path("logs/credit_lab")
TRIALS_BEFORE = 51
TRIALS = {"C1": 52, "C2": 53, "C3": 54}
ALT_PAIR = ("HYG", "IEF")
ALT_LATEST_START = "2007-04-30"
E_START, E1_END, E2_START = "2007-07-02", "2016-12-30", "2017-01-03"
MAX_HOLE = 3
FETCH_TRIES = 3
FOLLOW = 20                                     # sessions after an exit for the $ comparison
MATCH = 20                                      # sessions within which two exits are the same episode
BAR = {"a_cagr_gain": 0.30, "half_tol": 0.05, "b_dd_gain": 2.0, "g_dd_tol": 1.0, "g_year_tol": 1.0,
       "g_stress_tol": 2.0, "tie": 0.05}
TIE_ORDER = ("C1", "C3", "C2")
STRESS = [("gfc_2008", "2007-10-09", "2009-03-09", "GFC"),
          ("euro_2011", "2011-07-22", "2011-10-03", "Euro / US downgrade"),
          ("oil_2015", "2015-07-20", "2016-02-11", "Oil / China"),
          ("q4_2018", "2018-09-20", "2018-12-24", "Q4 2018"),
          ("covid_2020", "2020-02-19", "2020-03-23", "Covid"),
          ("rates_2022", "2022-01-03", "2022-10-12", "Rates 2022"),
          ("carry_2024", "2024-07-16", "2024-08-05", "Yen carry")]
LABELS = {"C0": "VWEHX/VFITX, 2 closes (live)", "C1": "HYG/IEF, 2 closes",
          "C2": "VWEHX/VFITX or HYG/IEF, 2 closes each", "C3": "VWEHX/VFITX, 1 close"}


# ── the credit gates ────────────────────────────────────────────────────────

def _down_n(c_up: pd.Series, n: int) -> np.ndarray:
    """Known weak (below the 50-day) on each of the last n closes."""
    x = ((c_up == False) & c_up.notna()).to_numpy()          # noqa: E712
    out = x.copy()
    for k in range(1, n):
        out &= np.concatenate([np.zeros(k, dtype=bool), x[:-k]])
    return out


def gates(base: pd.Series, alt: pd.Series) -> dict:
    """c_ok arrays (True = credit lets the 50-day exit fire) for C0–C3. base/alt are credit ratio levels."""
    b_up, a_up = ol.above_ma(base, ol.CREDIT_SMA), ol.above_ma(alt, ol.CREDIT_SMA)
    b_unk = b_up.isna().to_numpy()
    k = a_up.notna().to_numpy()
    a_known = k & np.concatenate([[False], k[:-1]])        # 2nd close with HYG/IEF's 50-day (pre-registered)
    b2, a2, b1 = _down_n(b_up, 2), _down_n(a_up, 2), _down_n(b_up, 1)
    c0 = b2 | b_unk
    return {"C0": c0,
            "C1": np.where(a_known, a2, c0),
            "C2": np.where(a_known, b2 | a2 | b_unk, c0),
            "C3": b1 | b_unk}


def states_c(levels: pd.DataFrame, rets: pd.DataFrame, c_ok: np.ndarray, ma: int = ol.MA,
             fast_sma: int = ol.FAST_SMA, fast_stop: float = ol.FAST_STOP, cooldown: int = ol.COOLDOWN) -> pd.Series:
    """offense_lab.states_fast with the credit confirmation passed in (C0's array reproduces credit=True)."""
    spy_up, qqq_up = ol.above_ma(levels["SPY"], ma), ol.above_ma(levels["QQQ"], ma)
    q50 = ol.above_ma(levels["QQQ"], fast_sma)
    known = spy_up.notna() & qqq_up.notna() & q50.notna()
    spy_dn2, qqq_dn2, q50_dn2 = ol._two_down(spy_up).to_numpy(), ol._two_down(qqq_up).to_numpy(), ol._two_down(q50).to_numpy()
    entry = (ol._two_up(spy_up) & ol._two_up(qqq_up) & ol._two_up(q50)).to_numpy()
    spy_up2 = ol._two_up(spy_up).to_numpy()
    r = rets.reindex(levels.index)
    idx = (1 + 0.5 * r["SPY"].fillna(0.0) + 0.5 * r["QQQ"].fillna(0.0)).cumprod().to_numpy()
    out, state, peak, out_i = [], "BAL", None, -10 ** 9
    kn = known.to_numpy()
    for i in range(len(levels)):
        if not kn[i]:
            out.append(state); continue
        if spy_dn2[i]:
            state = "DEF"
        elif state == "OFF":
            peak = max(peak, idx[i])
            if (q50_dn2[i] and c_ok[i]) or (idx[i] / peak - 1) * 100 <= fast_stop:
                state, out_i = "OUT", i
            elif qqq_dn2[i]:
                state = "BAL"
        elif entry[i] and (state != "OUT" or i - out_i >= cooldown):
            state, peak = "OFF", idx[i]
        elif state == "DEF" and spy_up2[i]:
            state = "BAL"
        out.append(state)
    return pd.Series(out, index=levels.index, dtype=object)


# ── statistics ──────────────────────────────────────────────────────────────

def window(nav: pd.Series, a: str, b: Optional[str] = None) -> pd.Series:
    """nav from the last close BEFORE a (the base) through b."""
    before = nav.index[nav.index < pd.Timestamp(a)]
    lo = before[-1] if len(before) else nav.index[0]
    return nav[(nav.index >= lo) & ((nav.index <= pd.Timestamp(b)) if b else True)]


def stats(nav: pd.Series, a: str, b: Optional[str] = None) -> dict:
    s = window(nav, a, b)
    if len(s) < 2:
        return {}
    yrs = (s.index[-1] - s.index[0]).days / 365.25
    tot = s.iloc[-1] / s.iloc[0] - 1
    return {"cagr_pct": round(((1 + tot) ** (1 / yrs) - 1) * 100, 2) if yrs > 0.9 else None,
            "total_pct": round(tot * 100, 2), "max_dd_pct": round(float((s / s.cummax() - 1).min()) * 100, 2)}


def years(nav: pd.Series, a: str, b: str) -> pd.Series:
    """Calendar-year returns inside [a, b]; the first year is partial (from a)."""
    s = window(nav, a, b)
    out = {}
    for y in sorted(set(s.index.year)):
        base = s[s.index < pd.Timestamp(f"{y}-01-01")]
        cur = s[s.index.year == y]
        if not len(cur):
            continue
        b0 = base.iloc[-1] if len(base) else s.iloc[0]
        out[y] = (cur.iloc[-1] / b0 - 1) * 100
    return pd.Series(out, dtype=float)


def exits(st: pd.Series, a: str, end: Optional[str] = None) -> list:
    """Sessions (Timestamps) on which the state turns OUT from OFF, inside the window."""
    s = st[(st.index >= pd.Timestamp(a)) & ((st.index <= pd.Timestamp(end)) if end else True)]
    prev = st.shift(1).reindex(s.index)
    return list(s.index[(s == "OUT") & (prev == "OFF")])


def timing(st0: pd.Series, st: pd.Series, nav0: pd.Series, nav: pd.Series, a: str,
           end: Optional[str] = None) -> list:
    """Fast-exit episodes: each candidate exit matched to C0's nearest within MATCH sessions. lead < 0 = the
    candidate exited earlier. usd = $100k × (candidate − C0) growth over FOLLOW sessions from the earlier exit."""
    cal = st0.index
    pos = {d: i for i, d in enumerate(cal)}
    e0, e1 = exits(st0, a, end), exits(st, a, end)
    used0, rows = set(), []

    def usd(d):
        i = pos[d]
        j = i + FOLLOW
        last = len(cal) - 1 if end is None else int(np.searchsorted(cal, pd.Timestamp(end), side="right")) - 1
        if j > last:
            return None                                  # fewer than FOLLOW sessions after the exit
        lo, hi = cal[i], cal[j]
        if lo not in nav.index or hi not in nav.index:
            return None
        g1 = nav.loc[hi] / nav.loc[lo] - 1
        g0 = nav0.loc[hi] / nav0.loc[lo] - 1
        return round(float((g1 - g0) * 100_000), 0)
    same = [d for d in e1 if d in set(e0)]
    for d in same:
        used0.add(d)
        rows.append({"c0": str(d.date()), "cand": str(d.date()), "lead": 0, "usd": usd(d)})
    for d in [x for x in e1 if x not in set(same)]:
        near = [x for x in e0 if abs(pos[x] - pos[d]) <= MATCH and x not in used0]
        if near:
            x = min(near, key=lambda q: abs(pos[q] - pos[d]))
            used0.add(x)
            rows.append({"c0": str(x.date()), "cand": str(d.date()), "lead": pos[d] - pos[x], "usd": usd(min(x, d))})
        else:
            rows.append({"c0": None, "cand": str(d.date()), "lead": None, "usd": usd(d)})
    for x in e0:
        if x not in used0:
            rows.append({"c0": str(x.date()), "cand": None, "lead": None, "usd": usd(x)})
    return sorted(rows, key=lambda r: r["c0"] or r["cand"])


def whipsaws(st: pd.Series, a: str, within: int = 40, end: Optional[str] = None) -> int:
    """Fast exits followed by a return to Offense within `within` sessions."""
    cal = list(st.index)
    pos = {d: i for i, d in enumerate(cal)}
    n = 0
    for d in exits(st, a):
        if end is not None and d > pd.Timestamp(end):
            continue
        i = pos[d]
        seg = st.iloc[i + 1:i + 1 + within]
        if end is not None:
            seg = seg[seg.index <= pd.Timestamp(end)]
        if (seg == "OFF").any():
            n += 1
    return n


def judge(nav: pd.Series, mkt: pd.Series, st: pd.Series, end: str) -> dict:
    yb, ym = years(nav, E_START, end), years(mkt, E_START, end)
    both = pd.DataFrame({"book": yb, "mkt": ym}).dropna()
    down, up = both[both.mkt < 0], both[both.mkt >= 0]
    ev = st[(st.index >= pd.Timestamp(E_START)) & (st.index <= pd.Timestamp(end))]
    yrs_n = max((ev.index[-1] - ev.index[0]).days / 365.25, 1e-9) if len(ev) else 1.0
    return {"full": stats(nav, E_START, end), "E1": stats(nav, E_START, E1_END), "E2": stats(nav, E2_START, end),
            **{k: stats(nav, s, e) for k, s, e, _ in STRESS},
            "worst_year": round(float(yb.min()), 2) if len(yb) else None,
            "years": {int(k): round(float(v), 2) for k, v in yb.items()},
            "down_beaten": int((down.book > down.mkt).sum()), "down_years": int(len(down)),
            "up_lags": int((up.book - up.mkt < -10).sum()), "losing": int((both.book < 0).sum()),
            "fast_exits": len(exits(st, E_START, end)), "whipsaws": whipsaws(st, E_START, end=end),
            "switches_per_yr": round(float((ev != ev.shift(1)).iloc[1:].sum()) / yrs_n, 2),
            "out_pct": round(float((ev == "OUT").mean()) * 100, 1)}


# ── the bar ─────────────────────────────────────────────────────────────────

def verdict(c: dict, o: dict) -> dict:
    """Pre-registered bar for one candidate vs C0. Returns {"pass", "path", "why"}."""
    def g(d, w, k):
        return (d.get(w) or {}).get(k)
    why_a, why_b, why_g = [], [], []
    cf, of = g(c, "full", "cagr_pct"), g(o, "full", "cagr_pct")
    if cf is None or of is None:
        return {"pass": False, "path": None, "why": ["full-window CAGR unavailable"]}
    halves_ok = all(g(c, h, "cagr_pct") is not None and g(o, h, "cagr_pct") is not None
                    and g(c, h, "cagr_pct") >= g(o, h, "cagr_pct") - BAR["half_tol"] - 1e-9 for h in ("E1", "E2"))
    if cf < of + BAR["a_cagr_gain"] - 1e-9:
        why_a.append(f"A1 CAGR {cf}% < C0 {of}% + {BAR['a_cagr_gain']}")
    if not halves_ok:
        why_a.append(f"A2 a half below C0 − {BAR['half_tol']} (E1 {g(c, 'E1', 'cagr_pct')} vs {g(o, 'E1', 'cagr_pct')}, "
                     f"E2 {g(c, 'E2', 'cagr_pct')} vs {g(o, 'E2', 'cagr_pct')})")
    cd, od = g(c, "full", "max_dd_pct"), g(o, "full", "max_dd_pct")
    if cd < od + BAR["b_dd_gain"] - 1e-9:
        why_b.append(f"B1 max DD {cd}% not {BAR['b_dd_gain']} pts shallower than C0 {od}%")
    if cf < of - 1e-9:
        why_b.append(f"B2 CAGR {cf}% < C0 {of}%")
    if not halves_ok:
        why_b.append("B3 a half below C0 − tolerance")
    if cd < od - BAR["g_dd_tol"] - 1e-9:
        why_g.append(f"G1 max DD {cd}% deeper than C0 {od}% − {BAR['g_dd_tol']}")
    if c["worst_year"] is None or o["worst_year"] is None or c["worst_year"] < o["worst_year"] - BAR["g_year_tol"] - 1e-9:
        why_g.append(f"G2 worst year {c['worst_year']}% vs C0 {o['worst_year']}% − {BAR['g_year_tol']}")
    for k, _, _, lab in STRESS:
        a_, b_ = g(c, k, "total_pct"), g(o, k, "total_pct")
        if a_ is None or b_ is None or a_ < b_ - BAR["g_stress_tol"] - 1e-9:
            why_g.append(f"G3 {lab} {a_}% vs C0 {b_}% − {BAR['g_stress_tol']}")
    path = "A" if not why_a else ("B" if not why_b else None)
    ok = path is not None and not why_g
    return {"pass": ok, "path": path, "why": (why_a + why_b if path is None else []) + why_g}


def choose(js: dict, verdicts: dict) -> Optional[str]:
    passed = [k for k in TIE_ORDER if verdicts[k]["pass"]]
    if not passed:
        return None
    best = max(js[k]["full"]["cagr_pct"] for k in passed)
    near = [k for k in passed if js[k]["full"]["cagr_pct"] >= best - BAR["tie"] - 1e-9]
    return near[0]                                   # TIE_ORDER: simplest first


# ── data ────────────────────────────────────────────────────────────────────

def alt_level(closes: dict, cal: pd.DatetimeIndex) -> pd.Series:
    a, b = (closes.get(t) for t in ALT_PAIR)
    if a is None or b is None or not len(a) or not len(b):
        return pd.Series(np.nan, index=cal)
    return (hl._norm(a) / hl._norm(b)).reindex(cal).ffill(limit=MAX_HOLE)


def common_end(closes: dict, cal: pd.DatetimeIndex) -> pd.Timestamp:
    """The last session every signal input has (E ends here)."""
    ends = [hl._norm(closes[t]).index[-1] for t in ("SPY", "QQQ", *ol.CREDIT_PAIR, *ALT_PAIR)
            if closes.get(t) is not None and len(closes[t])]
    m = min(ends) if ends else cal[-1]
    return cal[cal <= m][-1]


def _flat_run(s: pd.Series, end) -> int:
    """Longest run of sessions inside E on which the series does not change."""
    se = s[(s.index >= pd.Timestamp(E_START)) & (s.index <= pd.Timestamp(end))]
    flat = (se.diff() == 0)
    return int(flat.groupby((~flat).cumsum()).sum().max()) if flat.any() else 0


def check_credit(closes: dict, cal: pd.DatetimeIndex, end, base_lv: Optional[pd.Series] = None) -> list:
    bad = []
    e_all = cal[cal >= pd.Timestamp(E_START)]
    if len(e_all) and pd.Timestamp(end) < e_all[-1] - pd.Timedelta(days=7):
        bad.append(f"a signal input ends {pd.Timestamp(end).date()}, more than a week (about 4 sessions) before SPY "
                   f"({e_all[-1].date()})")
    for name, lv in (("VWEHX/VFITX", base_lv), ("HYG/IEF", alt_level(closes, cal))):
        if lv is None:
            continue
        ma = lv.rolling(ol.CREDIT_SMA, min_periods=ol.CREDIT_SMA).mean()
        w = (lv.index >= pd.Timestamp(E_START)) & (lv.index <= pd.Timestamp(end))
        if lv[w].isna().any() or ma[w].isna().any():
            bad.append(f"the {name} ratio or its 50-day is unknown on {int((lv[w].isna() | ma[w].isna()).sum())} "
                       "sessions inside the window (a hole across the two funds)")
    for t in (*ol.CREDIT_PAIR, *ALT_PAIR):
        s = closes.get(t)
        if s is None or not len(s):
            bad.append(f"{t} did not download")
            continue
        s = hl._norm(s)
        if t in ALT_PAIR and s.index[0] > pd.Timestamp(ALT_LATEST_START):
            bad.append(f"{t} starts {s.index[0].date()} (must start by {ALT_LATEST_START})")
        e = cal[(cal >= pd.Timestamp(E_START)) & (cal <= end)]
        miss = ~e.isin(s.index)
        if miss.any():
            run = pd.Series(miss).groupby((~pd.Series(miss)).cumsum()).sum().max()
            if run > MAX_HOLE:
                bad.append(f"{t} is missing {int(run)} sessions in a row inside the window")
        if t in ALT_PAIR:                                   # ETFs: a cent-quoted NAV fund can sit still for weeks
            fr = _flat_run(s, end)
            if fr > 10:
                bad.append(f"{t} is unchanged for {fr} sessions in a row inside the window (frozen data)")
    if all(closes.get(t) is not None and len(closes[t]) for t in ol.CREDIT_PAIR):
        a_, b_ = (hl._norm(closes[t]) for t in ol.CREDIT_PAIR)
        both = pd.concat([a_.diff() == 0, b_.diff() == 0], axis=1).fillna(False).all(axis=1)
        both = both[(both.index >= pd.Timestamp(E_START)) & (both.index <= pd.Timestamp(end))]
        fr = int(both.groupby((~both).cumsum()).sum().max()) if both.any() else 0
        if fr > 10:
            bad.append(f"VWEHX and VFITX are both unchanged for {fr} sessions in a row inside the window (frozen feed)")
    return bad


def run(closes: dict, balanced: dict) -> dict:
    data = ol.build_data(closes)
    cal = data["cal"]
    gs = gates(data["levels"]["CREDIT"], alt_level(closes, cal))
    cand = ol.CANDIDATES["O11"]
    days = cal[cal >= pd.Timestamp(ol.EVAL_START) - pd.Timedelta(days=10)]
    res = {}
    for k in ("C0", "C1", "C2", "C3"):
        st = states_c(data["levels"], data["rets"], gs[k])
        sim = hl.simulate(days, data["rets"], ol.weights_fn(st, cand, balanced), None, breaker=False,
                          cost_bps=ol.COST_BPS)
        res[k] = {"nav": sim["nav"], "st": st}
    o11 = ol.run_candidate("O11", data, balanced)
    mkt = ol.simulate(days, data["rets"], lambda d: {"SPY": 100.0}, 0.0)
    return {"res": res, "mkt": mkt, "o11_nav": o11["nav"], "o11_st": o11["states"],
            "end": str(common_end(closes, cal).date()), "data": data}


def analyse(R: dict) -> dict:
    res, end = R["res"], R["end"]
    gap = float((res["C0"]["nav"] - R["o11_nav"]).abs().max())
    js = {k: judge(v["nav"], R["mkt"], v["st"], end) for k, v in res.items()}
    js["SPY"] = {"full": stats(R["mkt"], E_START, end), "E1": stats(R["mkt"], E_START, E1_END),
                 "E2": stats(R["mkt"], E2_START, end), **{k: stats(R["mkt"], s, e) for k, s, e, _ in STRESS}}
    ver = {k: verdict(js[k], js["C0"]) for k in TRIALS}
    tim = {k: timing(res["C0"]["st"], res[k]["st"], res["C0"]["nav"], res[k]["nav"], E_START, end) for k in TRIALS}
    guard_ok = gap < 1e-6 and res["C0"]["st"].equals(R["o11_st"])
    win = choose(js, ver) if guard_ok else None
    return {"version": VERSION, "window": [E_START, end], "guard_gap": gap, "guard_ok": guard_ok,
            "judge": js, "verdict": ver, "timing": tim, "winner": win,
            "trials": {"before": TRIALS_BEFORE, "after": TRIALS_BEFORE + len(TRIALS)}}


# ── report ──────────────────────────────────────────────────────────────────

def _usd(x):
    return "n/a" if x is None else f"{x:+,.0f}"


def _p(x, nd=2):
    return "n/a" if x is None else f"{x:.{nd}f}"


def render(a: dict, stamp: str) -> str:
    js, end = a["judge"], a["window"][1]
    L = [f"# Credit lab — {stamp} (v{a['version']})", "",
         "Research, not personalized advice. Pre-registered in claude/credit_lab_2026-11-30.md. "
         f"Long-term trials {a['trials']['before']} → {a['trials']['after']}.", "",
         f"Window E {a['window'][0]} → {end}; halves E1 → {E1_END}, E2 {E2_START} →. "
         f"O11 unchanged except the credit confirmation; Balanced fixed C3; {ol.COST_BPS:g} bp/turnover; "
         f"{ol.LAG}-session lag. Window and stress returns are measured from the close before each start date; "
         "calendar years 2007 (from 07-02) and the current year are partial. The bar is applied to the reported "
         "figures (2 decimals). A whipsaw is a return to Offense within 40 sessions of a fast exit.", ""]
    if not a["guard_ok"]:
        L += [f"**INVALID: C0 does not reproduce offense_lab O11 (max NAV gap {a['guard_gap']:.2e}). No verdict; "
              "trials not spent.**", ""]
    else:
        w = a["winner"]
        L += [f"**RESULT: {'PASS — ' + w + ' (' + LABELS[w] + ')' if w else 'FAIL — no candidate passes; the live gate stays'}.** "
              "Final per the pre-registration.", ""]
    L += ["| | Credit rule | CAGR E | E1 | E2 | Max DD | Worst yr | Fast exits | Whipsaws | Switches/yr | Verdict |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for k in ("C0", "C1", "C2", "C3"):
        j = js[k]
        v = a["verdict"].get(k)
        vt = "baseline" if v is None else (f"PASS ({v['path']})" if v["pass"] else "FAIL")
        L.append(f"| {k} | {LABELS[k]} | {_p(j['full'].get('cagr_pct'))}% | {_p(j['E1'].get('cagr_pct'))}% | "
                 f"{_p(j['E2'].get('cagr_pct'))}% | {_p(j['full'].get('max_dd_pct'))}% | {_p(j['worst_year'])}% | "
                 f"{j['fast_exits']} | {j['whipsaws']} | {_p(j['switches_per_yr'])} | {vt} |")
    s = js["SPY"]
    L.append(f"| SPY | — | {_p(s['full'].get('cagr_pct'))}% | {_p(s['E1'].get('cagr_pct'))}% | "
             f"{_p(s['E2'].get('cagr_pct'))}% | {_p(s['full'].get('max_dd_pct'))}% | | | | | |")
    L += ["", "## Why each candidate passed or failed"]
    for k, v in a["verdict"].items():
        L.append(f"- **{k}**: " + ("passes, path " + v["path"] if v["pass"] else "; ".join(v["why"]) or "fails"))
    L += ["", "## Stress windows (total return)", "",
          "| Window | C0 | C1 | C2 | C3 | SPY |", "|---|---|---|---|---|---|"]
    for k, s_, e_, lab in STRESS:
        L.append(f"| {lab} ({s_} → {e_}) | " + " | ".join(_p(js[c][k].get("total_pct")) + "%" for c in
                                                       ("C0", "C1", "C2", "C3", "SPY")) + " |")
    L += ["", "## Exit timing vs C0 (lead < 0 = earlier; $ = difference on $100k over the next "
          f"{FOLLOW} sessions)"]
    for k, rows in a["timing"].items():
        L += ["", f"**{k}** ({LABELS[k]})", "", "| C0 exit | Candidate exit | Lead (sessions) | $ vs C0 |",
              "|---|---|---|---|"]
        diff = [r for r in rows if r["lead"] != 0]
        for r in diff:
            L.append(f"| {r['c0'] or '— (no exit)'} | {r['cand'] or '— (no exit)'} | "
                     f"{'' if r['lead'] is None else r['lead']} | {_usd(r['usd'])} |")
        same = len(rows) - len(diff)
        L.append(f"| *{same} exits on the same day as C0* | | | |")
    L += ["", "## Charter checks (E, calendar years; 2007 partial)", "",
          "| | Down years beaten | Up years > 10 pts behind | Losing years |", "|---|---|---|---|"]
    for k in ("C0", "C1", "C2", "C3"):
        j = js[k]
        L.append(f"| {k} | {j['down_beaten']} of {j['down_years']} | {j['up_lags']} | {j['losing']} |")
    return "\n".join(L) + "\n"


def _clean(x):
    if isinstance(x, dict):
        return {str(k): _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, (np.floating, float)):
        return None if x != x else float(x)
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.bool_,)):
        return bool(x)
    return x


def write_outputs(a: dict, R: dict, stamp: str, out_dir: Path = OUT_DIR, log_dir: Path = LOG_DIR) -> str:
    md = render(a, stamp)
    out_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / f"{stamp}.md").write_text(md)
    (log_dir / "latest.md").write_text(md)
    (out_dir / "summary.json").write_text(json.dumps(_clean(a), indent=1, allow_nan=False))
    nav = pd.DataFrame({k: v["nav"] for k, v in R["res"].items()})
    nav[nav.index >= pd.Timestamp(E_START) - pd.Timedelta(days=10)].round(2).to_csv(out_dir / "nav.csv")
    st = pd.DataFrame({k: v["st"] for k, v in R["res"].items()})
    st[st.index >= pd.Timestamp(E_START) - pd.Timedelta(days=10)].to_csv(out_dir / "states.csv")
    return md


# ── main ────────────────────────────────────────────────────────────────────

def main(yahoo_fetch=None, balanced: Optional[dict] = None, pause: float = 10.0) -> int:
    stamp = date.today().isoformat()
    tickers = sorted(set(hl.all_tickers()) | set(ol.EXTRA_TICKERS) | set(ALT_PAIR))
    fetch = yahoo_fetch or hl.yf_fetch
    closes: dict = {}
    for attempt in range(FETCH_TRIES):
        want = [t for t in tickers if t not in closes]
        if not want:
            break
        try:
            got = fetch(want, start=ol.HISTORY_START)
            closes.update({k: v for k, v in got.items() if v is not None and len(v)})
        except Exception as e:
            print(f"[credit_lab] Yahoo attempt {attempt + 1}: {type(e).__name__}: {e}")
        left = [t for t in tickers if t not in closes]
        if left and attempt < FETCH_TRIES - 1:
            print(f"[credit_lab] Yahoo attempt {attempt + 1}: {len(left)} missing ({', '.join(left[:8])}); retrying")
            if pause:
                import time
                time.sleep(pause * (attempt + 1))
    bad = []
    missing = [t for t in ("SPY", "QQQ", *ol.SECTORS9, "^IRX", *ol.CREDIT_PAIR, *ALT_PAIR) if t not in closes]
    if missing:
        bad.append(f"signal inputs missing: {', '.join(missing)}")
    if bad:
        print("[credit_lab] DATA FAILURE: " + "; ".join(bad) + "; nothing written; no trial spent.")
        return 1
    if balanced is None:
        import regime_classifier as rc
        balanced = {k: float(v) for k, v in rc.target_weights(hl.REGIME, gate=False).items()}
    import g_lab
    data = ol.build_data(closes)
    bad += g_lab.check_L(data, balanced, closes)
    bad += check_credit(closes, data["cal"], common_end(closes, data["cal"]), data["levels"]["CREDIT"])
    if bad:
        print("[credit_lab] DATA FAILURE: " + "; ".join(bad) + "; nothing written; no trial spent.")
        return 1
    R = run(closes, balanced)
    a = analyse(R)
    if not a["guard_ok"]:
        print(f"[credit_lab] INVALID: C0 differs from offense_lab O11 (gap {a['guard_gap']:.2e}); nothing written; "
              "no trial spent.")
        return 1
    print(write_outputs(a, R, stamp))
    return 0


# ── selftest ────────────────────────────────────────────────────────────────

def _syn_closes() -> dict:
    syn = ol._synthetic()
    syn["AGG"], syn["TLT"], syn["GLD"] = syn["VBMFX"], syn["VUSTX"], syn["GC=F"]
    syn["SGOV"] = pd.Series(100 * np.exp(np.cumsum(np.full(len(syn["SPY"]), 0.0001))), index=syn["SPY"].index)
    r = np.random.default_rng(7)
    ix = syn["SPY"].index
    hy = pd.Series(100 * np.exp(np.cumsum(r.normal(0.0001, 0.004, len(ix)))), index=ix)
    syn["HYG"] = hy[hy.index >= "2007-04-11"]
    syn["IEF"] = syn["VFITX"].copy()
    return syn


def selftest() -> dict:
    import contextlib
    import tempfile
    f = []
    # 1. C0's gate through states_c reproduces offense_lab.states_fast(credit=True) exactly; C0 = O11
    for seed in (1, 2, 3):
        r_ = np.random.default_rng(seed)
        n = 2600
        reg = np.where((np.arange(n) // 300) % 3 == 0, -0.0008, 0.0006)
        cal = pd.bdate_range("2000-01-03", periods=n)
        lv = pd.DataFrame({"SPY": 100 * np.exp(np.cumsum(r_.normal(reg, 0.011))),
                           "QQQ": 100 * np.exp(np.cumsum(r_.normal(1.2 * reg, 0.014))),
                           "CREDIT": 100 * np.exp(np.cumsum(r_.normal(0, 0.003, n)))}, index=cal)
        alt = pd.Series(100 * np.exp(np.cumsum(r_.normal(0, 0.004, n))), index=cal)
        alt[:1500] = np.nan                                           # the alternate pair starts late
        rt = lv.pct_change()
        gs = gates(lv["CREDIT"], alt)
        if not states_c(lv, rt, gs["C0"]).equals(ol.states_fast(lv, rt, credit=True)):
            f.append(f"guard: C0 must equal states_fast(credit=True) (seed {seed})")
        # before the alternate pair's 50-day is known, C1 and C2 are C0
        known_from = 1500 + ol.CREDIT_SMA        # the 2nd close with HYG/IEF's 50-day (review v1.0.1)
        for k in ("C1", "C2"):
            if not np.array_equal(gs[k][:known_from], gs["C0"][:known_from]):
                f.append(f"{k} must equal C0 before HYG/IEF's 50-day is known (seed {seed})")
        # C2 can only add confirmations to C1 and to C0 once both are known; C3 only adds to C0
        if np.any(gs["C1"][known_from:] & ~gs["C2"][known_from:]) or np.any(gs["C0"] & ~gs["C2"]):
            f.append(f"C2 (either pair) must confirm whenever C0 or C1 does (seed {seed})")
        if np.any(gs["C0"] & ~gs["C3"]):
            f.append(f"C3 (1 close) must confirm whenever C0 (2 closes) does (seed {seed})")
        if np.array_equal(gs["C3"], gs["C0"]) or np.array_equal(gs["C1"], gs["C0"]):
            f.append(f"fixture seed {seed}: candidates should differ from C0 somewhere")
    # 1b. review T7: on the first close with HYG/IEF's 50-day, C1 must still be C0 (it cannot have 2 closes yet)
    cal7 = pd.bdate_range("2005-01-03", periods=140)
    base7 = pd.Series(np.r_[np.full(100, 100.0), np.linspace(99, 90, 40)], index=cal7)      # weak from ~100
    alt7 = pd.Series(np.r_[np.full(70, np.nan), np.full(70, 100.0)], index=cal7)
    alt7.iloc[119:] = 120.0                                                                     # alt strong
    g7 = gates(base7, alt7)
    first = 70 + ol.CREDIT_SMA - 1                                                             # 50-day first known
    if not (g7["C1"][first] == g7["C0"][first] and g7["C2"][first] == g7["C0"][first]):
        f.append(f"T7: C1/C2 must equal C0 on HYG/IEF's first 50-day close ({g7['C1'][first]} vs {g7['C0'][first]})")
    # 2. 1-close vs 2-close: a single weak close confirms C3 only
    up = pd.Series([np.nan] * 3 + [True, False, True, False, False], dtype=object)
    if _down_n(up, 1).tolist() != [False, False, False, False, True, False, True, True] \
            or _down_n(up, 2).tolist() != [False] * 7 + [True]:
        f.append(f"_down_n: {_down_n(up, 1).tolist()} / {_down_n(up, 2).tolist()}")
    # 3. calendar years: the first year is partial from the window start
    ix = pd.bdate_range("2007-06-01", "2009-12-31")
    nav = pd.Series(np.linspace(100, 130, len(ix)), index=ix)
    y = years(nav, "2007-07-02", "2009-12-31")
    base07 = nav[nav.index < "2007-07-02"].iloc[-1]
    if list(y.index) != [2007, 2008, 2009] or abs(y[2007] - (nav[nav.index.year == 2007].iloc[-1] / base07 - 1) * 100) > 1e-9:
        f.append(f"years: 2007 must run from the window start: {y.to_dict()}")
    # 4. timing: a candidate that exits 3 sessions earlier
    cal = pd.bdate_range("2010-01-04", periods=120)
    s0 = pd.Series(["OFF"] * 120, index=cal, dtype=object); s0.iloc[50:] = "OUT"
    s1 = s0.copy(); s1.iloc[47:] = "OUT"
    n0 = pd.Series(np.linspace(100, 90, 120), index=cal); n1 = n0 * 1.0; n1.iloc[48:] = n1.iloc[48:] * 1.01
    t = timing(s0, s1, n0, n1, "2010-01-04")
    if len(t) != 1 or t[0]["lead"] != -3 or t[0]["c0"] != str(cal[50].date()) or not t[0]["usd"]:
        f.append(f"timing: an exit 3 sessions earlier must read lead −3 with a $ figure: {t}")
    # review T5: a same-day exit is matched first
    s5 = pd.Series(["OFF"] * 120, index=cal, dtype=object); s5.iloc[50:60] = "OUT"; s5.iloc[60:70] = "OFF"; s5.iloc[70:] = "OUT"
    s6 = pd.Series(["OFF"] * 120, index=cal, dtype=object); s6.iloc[62:70] = "OFF"; s6.iloc[70:] = "OUT"
    s6.iloc[55:62] = "OUT"
    t5 = timing(s5, s6, n0, n0, "2010-01-04")
    if not any(r["lead"] == 0 and r["c0"] == str(cal[70].date()) for r in t5):
        f.append(f"T5: an exit on the same day as C0 must be matched as lead 0: {t5}")
    # review T4: an exit with fewer than 20 sessions left reports n/a
    s7 = pd.Series(["OFF"] * 120, index=cal, dtype=object); s7.iloc[110:] = "OUT"
    if timing(s7, s7, n0, n0, "2010-01-04")[0]["usd"] is not None:
        f.append("T4: an exit within 20 sessions of the end must report n/a")
    if timing(s0, s0, n0, n0, "2010-01-04", end=str(cal[60].date()))[0]["usd"] is not None:
        f.append("review 2: the 20 sessions after an exit must lie inside the window end")
    ws = pd.Series(["OFF"] * 10 + ["OUT"] * 20 + ["OFF"] * 10, index=pd.bdate_range("2010-01-04", periods=40), dtype=object)
    if whipsaws(ws, "2010-01-04", end=str(ws.index[25].date())) != 0:
        f.append("review 2: a return to Offense after the window end must not count")
    s2 = s0.copy(); s2.iloc[:] = "OFF"
    t2 = timing(s0, s2, n0, n0, "2010-01-04")
    if len(t2) != 1 or t2[0]["cand"] is not None:
        f.append(f"timing: a C0 exit the candidate skips must be listed: {t2}")
    if whipsaws(pd.Series(["OFF"] * 10 + ["OUT"] * 25 + ["OFF"] * 5, index=pd.bdate_range("2010-01-04", periods=40),
                          dtype=object), "2010-01-04") != 1:
        f.append("whipsaw: a return to Offense within 40 sessions must count")
    # 5. the bar
    def J(c, dd, e1, e2, wy=-10.0, stress=0.0):
        return {"full": {"cagr_pct": c, "max_dd_pct": dd}, "E1": {"cagr_pct": e1}, "E2": {"cagr_pct": e2},
                "worst_year": wy, **{k: {"total_pct": stress} for k, *_ in STRESS}}
    o = J(9.0, -20.0, 8.0, 10.0)
    cases = [(J(9.30, -20.0, 8.0, 10.0), True, "A"), (J(9.29, -20.0, 8.0, 10.0), False, None),
             (J(9.5, -20.0, 7.94, 11.0), False, None), (J(9.0, -18.0, 8.0, 10.0), True, "B"),
             (J(9.0, -18.01, 8.0, 10.0), False, None), (J(9.5, -21.01, 8.0, 10.0), False, "A"),
             (J(9.5, -20.0, 8.0, 10.0, wy=-11.01), False, "A"), (J(9.5, -20.0, 8.0, 10.0, stress=-2.01), False, "A"),
             (J(8.99, -17.0, 8.0, 10.0), False, None)]
    for i, (c, ok, path) in enumerate(cases):
        v = verdict(c, o)
        if v["pass"] != ok or v["path"] != path:
            f.append(f"bar case {i}: want pass={ok} path={path}, got {v}")
    jsx = {"C1": {"full": {"cagr_pct": 9.40}}, "C2": {"full": {"cagr_pct": 9.44}}, "C3": {"full": {"cagr_pct": 9.30}}}
    vv = {"C1": {"pass": True}, "C2": {"pass": True}, "C3": {"pass": True}}
    if choose(jsx, vv) != "C1":
        f.append("choose: within 0.05 pt the simpler candidate (C1) wins")
    jsx["C2"]["full"]["cagr_pct"] = 9.46
    if choose(jsx, vv) != "C2":
        f.append("choose: more than 0.05 pt ahead wins")
    if choose(jsx, {k: {"pass": False} for k in vv}) is not None:
        f.append("choose: no pass, no winner")
    # 6. end to end on synthetic data, and every data failure aborts with nothing written
    syn = _syn_closes()
    bal = {"SPY": 45.0, "AGG": 30.0, "SGOV": 20.0, "GLD": 5.0}
    tmp = Path(tempfile.mkdtemp())
    cwd = os.getcwd()
    try:
        os.chdir(tmp)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_ok = main(yahoo_fetch=lambda t, start=None: {k: v for k, v in syn.items() if k in t}, balanced=bal, pause=0)
        if rc_ok != 0:
            f.append("main: a clean synthetic run must succeed: " + buf.getvalue()[-600:])
        else:
            js = json.loads((tmp / "data" / "credit_lab" / "summary.json").read_text())
            md = (tmp / "logs" / "credit_lab" / "latest.md").read_text()
            if not js["guard_ok"] or js["guard_gap"] > 1e-6:
                f.append(f"guard: C0 must reproduce offense_lab O11 ({js['guard_gap']})")
            if "RESULT:" not in md or "Exit timing vs C0" not in md or js["trials"]["after"] != 54:
                f.append("writer: report incomplete")
            if js["window"][0] != E_START:
                f.append("window must start at E_START")
        import shutil
        shutil.rmtree(tmp / "data", ignore_errors=True)
        shutil.rmtree(tmp / "logs", ignore_errors=True)
        with contextlib.redirect_stdout(io.StringIO()):
            no_hyg = {k: v for k, v in syn.items() if k != "HYG"}
            rc_a = main(yahoo_fetch=lambda t, start=None: {k: v for k, v in no_hyg.items() if k in t}, balanced=bal, pause=0)
            late = dict(syn); late["HYG"] = syn["HYG"][syn["HYG"].index >= "2007-05-15"]    # after the start rule, before E
            rc_b = main(yahoo_fetch=lambda t, start=None: {k: v for k, v in late.items() if k in t}, balanced=bal, pause=0)
            holey = dict(syn); h = syn["IEF"]; holey["IEF"] = h.drop(h[h.index >= "2009-03-02"].index[:5])
            rc_c = main(yahoo_fetch=lambda t, start=None: {k: v for k, v in holey.items() if k in t}, balanced=bal, pause=0)
            split = dict(syn)                                          # review T2: 2 + 2 sessions, one per fund
            hh, ii = syn["HYG"], syn["IEF"]
            d0 = hh[hh.index >= "2009-03-02"].index
            split["HYG"], split["IEF"] = hh.drop(d0[:2]), ii.drop(d0[2:4])
            rc_split = main(yahoo_fetch=lambda t, start=None: {k: v for k, v in split.items() if k in t}, balanced=bal, pause=0)
            calm = dict(syn); vw = syn["VWEHX"].copy()                  # one mutual fund still for 20 sessions: OK
            vw[(vw.index >= "2010-06-01") & (vw.index < "2010-07-01")] = float(vw[vw.index < "2010-06-01"].iloc[-1])
            calm["VWEHX"] = vw
            frozen = dict(syn); fz = syn["HYG"].copy(); fz[(fz.index >= "2010-06-01") & (fz.index < "2010-07-01")] = 50.0
            frozen["HYG"] = fz
            rc_frozen = main(yahoo_fetch=lambda t, start=None: {k: v for k, v in frozen.items() if k in t}, balanced=bal, pause=0)
            ended = dict(syn); ended["VFITX"] = syn["VFITX"][syn["VFITX"].index < "2011-03-01"]
            rc_end = main(yahoo_fetch=lambda t, start=None: {k: v for k, v in ended.items() if k in t}, balanced=bal, pause=0)
            no_vw = {k: v for k, v in syn.items() if k != "VWEHX"}
            rc_d = main(yahoo_fetch=lambda t, start=None: {k: v for k, v in no_vw.items() if k in t}, balanced=bal, pause=0)
        with contextlib.redirect_stdout(io.StringIO()):
            import shutil as _sh
            rc_calm = main(yahoo_fetch=lambda t, start=None: {k: v for k, v in calm.items() if k in t}, balanced=bal, pause=0)
            _sh.rmtree(tmp / "data", ignore_errors=True); _sh.rmtree(tmp / "logs", ignore_errors=True)
            both = dict(calm); vf = syn["VFITX"].copy()
            vf[(vf.index >= "2010-06-01") & (vf.index < "2010-07-01")] = float(vf[vf.index < "2010-06-01"].iloc[-1])
            both["VFITX"] = vf
            rc_both = main(yahoo_fetch=lambda t, start=None: {k: v for k, v in both.items() if k in t}, balanced=bal, pause=0)
        if rc_calm != 0 or rc_both != 1:
            f.append(f"review 2: one quiet mutual fund must run ({rc_calm}); both frozen together must abort ({rc_both})")
        if (rc_split, rc_frozen, rc_end) != (1, 1, 1):
            f.append(f"main: a ratio hole split across the funds / frozen prices / a fund ending early must abort "
                     f"({rc_split}, {rc_frozen}, {rc_end})")
        if (rc_a, rc_b, rc_c, rc_d) != (1, 1, 1, 1) or (tmp / "data" / "credit_lab").exists() \
                or (tmp / "logs" / "credit_lab").exists():
            f.append(f"main: missing HYG / late HYG / 5-session hole / missing VWEHX must abort with nothing written "
                     f"({rc_a}, {rc_b}, {rc_c}, {rc_d})")
        with contextlib.redirect_stdout(io.StringIO()):
            small = dict(syn); h2 = syn["HYG"]; small["HYG"] = h2.drop(h2[h2.index >= "2009-03-02"].index[:3])
            rc_e = main(yahoo_fetch=lambda t, start=None: {k: v for k, v in small.items() if k in t}, balanced=bal, pause=0)
        if rc_e != 0:
            f.append(f"main: a 3-session gap is within the carry limit and must run ({rc_e})")
    except Exception as e:
        import traceback
        f.append(f"pipeline crashed: {type(e).__name__}: {e} {traceback.format_exc()[-700:]}")
    finally:
        os.chdir(cwd)
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r_ = selftest()
        print(json.dumps(r_, indent=2, default=str))
        sys.exit(0 if r_["ok"] else 1)
    sys.exit(main())
