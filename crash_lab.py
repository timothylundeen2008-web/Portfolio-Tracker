"""
crash_lab.py  (v1.0.1 — 2026-12-15; review fixes, no rule or bar change)
─────────────────────────────────
LONG-TERM book only. Pre-registered test CM, "crash mode" (claude/crash_lab_2026-12-14.md, draft v2 approved by
Matt 2026-12-14: "yes, build please"). Bars are fixed BEFORE any run on real prices; a FAIL is final.

CM = the R2 machine (r2_lab.states_r2, L = 20: Defense only on a FALLING 200-day) with three changes:
  1. Crash flag fires on close d when BOTH hold (data through d only):
       speed:      SPY's total-return level is >= 10% below its highest close of the last 20 sessions (incl. d);
       volatility: VIX's close is >= 1.5x its own average over the PREVIOUS 63 sessions.
     Armed on d and the next 9 sessions (10 in all); a new firing restarts the count.
  2. Crash-mode entry: SPY 2 closes below its 200-day AND (falling 200-day -> ordinary Defense, as R2;
     or flag armed -> crash-mode Defense). Both -> ordinary.
  3. Crash-mode exit (crash-mode Defense only): to BALANCED when, on 2 consecutive closes, VIX is below its own
     previous-63-session average AND SPY's level is above its 50-day. If SPY's 200-day turns falling during a
     crash-mode spell it becomes ordinary Defense (ordinary exit only). After a crash-mode exit, Defense needs a
     falling 200-day or a NEW firing after the exit day. The ordinary exit (SPY 2 closes above its 200-day ->
     Balanced) applies to both kinds of spell.
Everything else is O11/R2 as tested: Offense entry and cooldown, the QQQ Balanced rule, the 50-day/credit fast
exit and the -8% stop, the 1-session lag, 5 bp costs, fixed C3 Balanced, Defense 60 SGOV / 20 GLD / 20 TLT.

Reported, not trials: CM-TS (the volatility legs use VIX vs VIX3M on 2 closes; reference only), and the
"entry only" diagnostic (crash entry without the crash-mode exit). "Exit only" equals R2 by construction (the
crash-mode exit can only act on crash-mode spells), so R2's column is that diagnostic.

Guards (abort with nothing written; no trial spent): flag off reproduces R2's states exactly; slope off + flag
off reproduces O11 (states and NAV); VIX present on >= 99% of sessions from 2000-01-03; every required input
ends within 3 sessions of SPY; every ticker downloaded. A second dispatch writes only a re-run report.

Run:  python crash_lab.py            (Actions; needs yfinance)
      python crash_lab.py --selftest (offline)
"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

import hedge_lab as hl
import offense_lab as ol
import r2_lab as r2

VERSION = "1.0.1"
OUT_DIR, LOG_DIR = Path("data/crash_lab"), Path("logs/crash_lab")
TRIALS_BEFORE = 56
TRIAL_CM = 57
L_SLOPE = 20                                   # R2's decision lookback
SPEED, VMULT = 0.10, 1.5                       # decision thresholds
NEIGHBOURS = {"loose": (0.08, 1.3), "tight": (0.12, 1.7)}
SPEED_WIN, VIX_AVG, ARM, EXIT_SMA = 20, 63, 10, 50
VIX, VIX3M = "^VIX", "^VIX3M"
REQUIRED = ("SPY", "QQQ", VIX, "^IRX", "GLD", "TLT", *ol.CREDIT_PAIR)
END_TOL = 3
MAX_HOLE = 3                                   # guard 5: no signal input missing > 3 sessions in a row (the fill limit)
SIGNALS = ("SPY", "QQQ", VIX, *ol.CREDIT_PAIR)
VIX_COVER = 0.99
BAR = {"full_gain": 0.50, "h1_tol": 0.0, "h2_tol": 0.25, "max_dd": -20.0, "y2020_tol": 2.0, "max_lags": 2}
FALSE_ALARMS = [("Flash crash 2010", "2010-04-23", "2010-07-02"), ("US downgrade 2011", "2011-07-22", "2011-10-03"),
                ("China devaluation 2015", "2015-08-17", "2015-09-29"), ("Oil/China 2016", "2015-12-29", "2016-02-11"),
                ("Volmageddon 2018", "2018-01-26", "2018-04-02"), ("Q4 2018", "2018-09-20", "2018-12-24"),
                ("Rate shock 2022", "2022-01-03", "2022-10-12"), ("Tariff shock 2025", "2025-02-19", "2025-04-08")]
COVID = ("2020 crash and recovery", "2020-02-19", "2020-06-30")


# ── signals (value at d uses data through d only) ───────────────────────────

def vix_avg(vix: pd.Series) -> pd.Series:
    """VIX's own average over the PREVIOUS 63 sessions (excludes d)."""
    return vix.shift(1).rolling(VIX_AVG, min_periods=VIX_AVG).mean()


def crash_fire(spy: pd.Series, vix: pd.Series, speed: float = SPEED, vmult: float = VMULT) -> pd.Series:
    """True on close d when SPY is >= `speed` below its 20-session high (incl. d) AND VIX >= vmult x its average."""
    hi = spy.rolling(SPEED_WIN, min_periods=SPEED_WIN).max()
    fast = (spy / hi - 1) <= -speed + 1e-12
    spike = vix >= vmult * vix_avg(vix)
    return (fast & spike).fillna(False).astype(bool)


def crash_fire_ts(spy: pd.Series, vix: pd.Series, vix3m: pd.Series, speed: float = SPEED) -> pd.Series:
    """CM-TS (reference): speed leg as CM; volatility leg = VIX >= VIX3M on 2 consecutive closes."""
    hi = spy.rolling(SPEED_WIN, min_periods=SPEED_WIN).max()
    fast = (spy / hi - 1) <= -speed + 1e-12
    inv = (vix >= vix3m) & vix3m.notna() & vix.notna()
    return (fast & inv & inv.shift(1, fill_value=False)).fillna(False).astype(bool)


def crash_exit2(spy: pd.Series, vix: pd.Series) -> pd.Series:
    """True on the 2nd consecutive close with VIX below its average AND SPY above its 50-day (unknown = False)."""
    calm = (vix < vix_avg(vix)) & vix_avg(vix).notna() & vix.notna()
    a50 = ol.above_ma(spy, EXIT_SMA)
    ok = calm & (a50 == True) & a50.notna()                                  # noqa: E712
    return (ok & ok.shift(1, fill_value=False)).astype(bool)


def crash_exit2_ts(spy: pd.Series, vix: pd.Series, vix3m: pd.Series) -> pd.Series:
    calm = (vix < vix3m) & vix3m.notna() & vix.notna()
    a50 = ol.above_ma(spy, EXIT_SMA)
    ok = calm & (a50 == True) & a50.notna()                                  # noqa: E712
    return (ok & ok.shift(1, fill_value=False)).astype(bool)


# ── state machine ───────────────────────────────────────────────────────────

def machine(levels: pd.DataFrame, rets: pd.DataFrame, falling: np.ndarray, fire: np.ndarray, cexit2: np.ndarray,
            entry_on: bool = True, exit_on: bool = True, arm: int = ARM, ma: int = ol.MA,
            fast_sma: int = ol.FAST_SMA, fast_stop: float = ol.FAST_STOP, cooldown: int = ol.COOLDOWN) -> tuple:
    """r2_lab.states_r2 with the crash flag. Returns (states, modes, blocked, crash-exit days). modes: 'ORD' / 'CRASH' on DEF days,
    '' elsewhere. `falling`, `fire`, `cexit2` are boolean arrays aligned to levels.index."""
    spy_up, qqq_up = ol.above_ma(levels["SPY"], ma), ol.above_ma(levels["QQQ"], ma)
    q50 = ol.above_ma(levels["QQQ"], fast_sma)
    known = (spy_up.notna() & qqq_up.notna() & q50.notna()).to_numpy()
    spy_dn2, qqq_dn2, q50_dn2 = ol._two_down(spy_up).to_numpy(), ol._two_down(qqq_up).to_numpy(), ol._two_down(q50).to_numpy()
    entry = (ol._two_up(spy_up) & ol._two_up(qqq_up) & ol._two_up(q50)).to_numpy()
    spy_up2 = ol._two_up(spy_up).to_numpy()
    c_up = ol.above_ma(levels["CREDIT"], ol.CREDIT_SMA) if "CREDIT" in levels else pd.Series(np.nan, index=levels.index)
    c_ok = (ol._two_down(c_up) | c_up.isna()).to_numpy()
    r = rets.reindex(levels.index)
    idx = (1 + 0.5 * r["SPY"].fillna(0.0) + 0.5 * r["QQQ"].fillna(0.0)).cumprod().to_numpy()
    out, modes, blocked, cexits = [], [], [], []
    state, mode, peak, out_i = "BAL", "", None, -10 ** 9
    last_fire, last_cexit = -10 ** 9, -10 ** 9
    for i in range(len(levels)):
        if fire[i]:
            last_fire = i                                       # restarts the arming count
        if not known[i]:
            out.append(state); modes.append(mode if state == "DEF" else ""); continue
        armed = entry_on and (i - last_fire < arm) and last_fire > last_cexit
        if state == "DEF" and mode == "CRASH" and falling[i]:
            mode = "ORD"                                         # a crash that becomes a bear is a bear
        if spy_dn2[i] and falling[i]:                            # ordinary Defense (R2)
            if state != "DEF":
                mode = "ORD"
            state = "DEF"
        elif spy_dn2[i] and armed and state != "DEF":            # crash-mode Defense
            state, mode = "DEF", "CRASH"
        elif state == "DEF" and mode == "CRASH" and exit_on and cexit2[i] and not spy_up2[i]:
            state, mode, last_cexit = "BAL", "", i               # crash-mode exit -> Balanced
            cexits.append(levels.index[i])                       # (a coincident ordinary exit takes precedence)
        else:
            if spy_dn2[i] and state != "DEF":
                blocked.append(levels.index[i])
            if state == "OFF":
                peak = max(peak, idx[i])
                if (q50_dn2[i] and c_ok[i]) or (idx[i] / peak - 1) * 100 <= fast_stop:
                    state, out_i = "OUT", i
                elif qqq_dn2[i]:
                    state = "BAL"
            elif entry[i] and (state != "OUT" or i - out_i >= cooldown):
                state, peak = "OFF", idx[i]
            elif state == "DEF" and spy_up2[i]:
                state = "BAL"
        if state != "DEF":
            mode = ""
        out.append(state)
        modes.append(mode)
    ix = levels.index
    return pd.Series(out, index=ix, dtype=object), pd.Series(modes, index=ix, dtype=object), blocked, cexits


def signals(data: dict, speed: float = SPEED, vmult: float = VMULT, ts: bool = False) -> dict:
    lv = data["levels"]
    vix = data["vix"]
    if ts:
        v3 = data.get("vix3m")
        if v3 is None:
            v3 = pd.Series(np.nan, index=lv.index)
        fire, cx = crash_fire_ts(lv["SPY"], vix, v3, speed), crash_exit2_ts(lv["SPY"], vix, v3)
    else:
        fire, cx = crash_fire(lv["SPY"], vix, speed, vmult), crash_exit2(lv["SPY"], vix)
    return {"fire": fire, "cexit2": cx}


def states_cm(data: dict, lookback: Optional[int] = L_SLOPE, speed: float = SPEED, vmult: float = VMULT,
              entry_on: bool = True, exit_on: bool = True, ts: bool = False) -> tuple:
    lv = data["levels"]
    falling = r2.ma_falling(lv["SPY"], ol.MA, lookback).to_numpy()
    sg = signals(data, speed, vmult, ts)
    st, md, bl, cx = machine(lv, data["rets"], falling, sg["fire"].to_numpy(), sg["cexit2"].to_numpy(), entry_on, exit_on)
    return st, md, bl, sg["fire"], cx


def run_states(data: dict, balanced: dict, st: pd.Series) -> pd.Series:
    cand = ol.CANDIDATES["O11"]
    days = data["cal"][data["cal"] >= pd.Timestamp(ol.EVAL_START) - pd.Timedelta(days=10)]
    return hl.simulate(days, data["rets"], ol.weights_fn(st, cand, balanced), None, breaker=False,
                       cost_bps=ol.COST_BPS)["nav"]


# ── judging ─────────────────────────────────────────────────────────────────

def _raw(nav: pd.Series, start, end=None) -> dict:
    """Unrounded CAGR and max drawdown on the same windows and base as ol.window_stats."""
    s = nav[nav.index >= pd.Timestamp(start)]
    if end is not None:
        s = s[s.index <= pd.Timestamp(end)]
    if len(s) < 2:
        return {}
    s = s / s.iloc[0]
    yrs = (s.index[-1] - s.index[0]).days / 365.25
    return {"cagr_pct": (s.iloc[-1] ** (1 / yrs) - 1) * 100 if yrs >= 1 else None,
            "max_dd_pct": float((s / s.cummax() - 1).min()) * 100}


def judge(nav: pd.Series, spy_nav: pd.Series, st: pd.Series) -> dict:
    j = r2.judge(nav, spy_nav, st)                               # years, spells, down years, lags, losing years
    raw = {"full": _raw(nav, ol.EVAL_START)}
    for k, a, b in ol.HALVES:
        raw[k] = _raw(nav, a, b)
    yrs = j["years"]
    y20 = yrs[yrs.index.year == 2020]
    j["raw"] = raw
    j["y2020"] = float(y20["book"].iloc[0]) if len(y20) else None
    j["ep10"], j["ep15"] = ol.dd_episodes(nav, -10.0), ol.dd_episodes(nav, -15.0)
    return j


def bar(c: dict, base: dict, full_only: bool = False) -> list:
    """Reasons CM misses the bar (empty = meets it). full_only: bars 1-4 (the neighbour test)."""
    why = []
    s, b = c["raw"], base["raw"]
    cf, bf = s["full"].get("cagr_pct"), b["full"].get("cagr_pct")
    if cf is None or bf is None or cf < bf + BAR["full_gain"] - 1e-9:
        why.append(f"1: full CAGR {cf:.3f}% < O11 {bf:.3f}% + {BAR['full_gain']}" if None not in (cf, bf) else "1: full CAGR missing")
    c1, b1 = s["2005-15"].get("cagr_pct"), b["2005-15"].get("cagr_pct")
    if c1 is None or b1 is None or c1 < b1 - BAR["h1_tol"] - 1e-9:
        why.append(f"2: 2005-15 CAGR {c1:.3f}% < O11 {b1:.3f}%" if None not in (c1, b1) else "2: 2005-15 missing")
    c2, b2 = s["2016-26"].get("cagr_pct"), b["2016-26"].get("cagr_pct")
    if c2 is None or b2 is None or c2 < b2 - BAR["h2_tol"] - 1e-9:
        why.append(f"3: 2016-26 CAGR {c2:.3f}% < O11 {b2:.3f}% - {BAR['h2_tol']}" if None not in (c2, b2) else "3: 2016-26 missing")
    dd = s["full"].get("max_dd_pct")
    if dd is None or not dd > BAR["max_dd"]:
        why.append(f"4: max DD {dd:.2f}% not shallower than {BAR['max_dd']}%" if dd is not None else "4: max DD missing")
    if full_only:
        return why
    cy, by = c.get("y2020"), base.get("y2020")
    if cy is None or by is None or cy < by - BAR["y2020_tol"] - 1e-9:
        why.append(f"5: 2020 {cy:.2f}% worse than O11 {by:.2f}% by more than {BAR['y2020_tol']}" if None not in (cy, by) else "5: 2020 missing")
    if c["down_years_beaten"] < c["down_years"]:
        why.append(f"6: beat SPY in {c['down_years_beaten']} of {c['down_years']} down years (needs all)")
    if len(c["up_lags_gt10"]) > BAR["max_lags"]:
        why.append(f"7: {len(c['up_lags_gt10'])} up years trailing SPY by >10 pts ({', '.join(map(str, c['up_lags_gt10']))}); max {BAR['max_lags']}")
    if len(c["losing_years"]) > len(base["losing_years"]):
        why.append(f"8: {len(c['losing_years'])} losing years vs O11's {len(base['losing_years'])}")
    return why


# ── reports ─────────────────────────────────────────────────────────────────

def _fwd(spy_nav: pd.Series, d, n: int) -> Optional[float]:
    i = spy_nav.index.searchsorted(d)
    if i >= len(spy_nav) or i + n >= len(spy_nav):
        return None
    return round(float(spy_nav.iloc[i + n] / spy_nav.iloc[i] - 1) * 100, 2)


def firings(fire: pd.Series, spy_nav: pd.Series) -> list:
    """Each firing streak's first day, with SPY's return over the next 20 and 60 sessions."""
    f = fire[fire.index >= pd.Timestamp(ol.EVAL_START)]
    starts = f[f & ~f.shift(1, fill_value=False)].index
    return [{"date": d.date().isoformat(), "spy_next20": _fwd(spy_nav, d, 20), "spy_next60": _fwd(spy_nav, d, 60)}
            for d in starts]


def crash_spells(st: pd.Series, md: pd.Series, nav: pd.Series, spy_nav: pd.Series, cexit_days: list) -> list:
    """Each crash-mode Defense spell (by signal date) and how it ended. Returns are measured over the days its
    weights earned: from the session after entry + LAG to the session after exit + LAG."""
    rows, i, ix = [], 0, st.index
    n = len(st)
    cxs = set(cexit_days)
    while i < n:
        if st.iloc[i] == "DEF" and md.iloc[i] == "CRASH" and (i == 0 or st.iloc[i - 1] != "DEF"):
            j, conv = i, False
            while j + 1 < n and st.iloc[j + 1] == "DEF":
                j += 1
                conv = conv or md.iloc[j] == "ORD"
            how = ("still open" if j + 1 >= n else "converted to ordinary Defense, ordinary exit" if conv else
                   "crash-mode exit" if ix[j + 1] in cxs else "ordinary exit (SPY 2 closes above its 200-day)")
            a = ix[min(i + 1 + ol.LAG, n - 1)]
            b = ix[min(j + 1 + ol.LAG, n - 1)]
            p = nav.index[max(nav.index.searchsorted(a) - 1, 0)]
            rows.append({"from": ix[i].date().isoformat(), "to": ix[j].date().isoformat(), "sessions": j - i + 1, "how": how,
                         "book_pct": round(float(nav.asof(b) / nav.asof(p) - 1) * 100, 2) if ix[i] >= pd.Timestamp(ol.EVAL_START) else None,
                         "spy_pct": round(float(spy_nav.asof(b) / spy_nav.asof(p) - 1) * 100, 2) if ix[i] >= pd.Timestamp(ol.EVAL_START) else None})
            i = j + 1
        else:
            i += 1
    return rows


def window_ret(nav: pd.Series, a, b) -> Optional[float]:
    s = nav[(nav.index >= pd.Timestamp(a)) & (nav.index <= pd.Timestamp(b))]
    i = nav.index.searchsorted(pd.Timestamp(a))
    if len(s) < 2 or i == 0:
        return None
    return round(float(s.iloc[-1] / nav.iloc[i - 1] - 1) * 100, 2)


def windows(navs: dict, spy_nav: pd.Series) -> list:
    out = []
    for name, a, b in [*FALSE_ALARMS, COVID]:
        e = pd.Timestamp(b)
        i = spy_nav.index.searchsorted(e)
        e60 = spy_nav.index[min(i + 60, len(spy_nav) - 1)] if len(spy_nav) else e
        row = {"window": name, "from": a, "to": b, "plus60_to": e60.date().isoformat()}
        for k, nv in {**navs, "SPY": spy_nav}.items():
            row[k] = window_ret(nv, a, b)
            row[f"{k}+60"] = window_ret(nv, a, e60)
        out.append(row)
    return out


# ── analysis ────────────────────────────────────────────────────────────────

def analyse(data: dict, balanced: dict) -> dict:
    lv = data["levels"]
    o11 = ol.run_candidate("O11", data, balanced)
    # guard 2: slope off + flag off == O11 (states and NAV)
    g2_st, _m, _b, _f, _x = states_cm(data, None, entry_on=False)
    g2_nav = run_states(data, balanced, g2_st)
    g2 = int((g2_st != o11["states"]).sum()) == 0 and float((g2_nav / o11["nav"] - 1).abs().max()) < 1e-9
    # guard 1: flag off == R2 (states)
    r2_st, r2_bl = r2.states_r2(lv, data["rets"], L_SLOPE)
    g1_st, _m, _b, _f, _x = states_cm(data, L_SLOPE, entry_on=False)
    g1 = bool(g1_st.equals(r2_st))
    guard = {"ok": bool(g1 and g2), "flag_off_equals_R2": g1, "slope_and_flag_off_equals_O11": g2,
             "o11_state_diffs": int((g2_st != o11["states"]).sum()),
             "o11_nav_gap": float((g2_nav / o11["nav"] - 1).abs().max())}
    if not guard["ok"]:
        return {"guard": guard}
    spy_nav = (1 + data["rets"]["SPY"].reindex(o11["nav"].index).fillna(0.0)).cumprod()
    res = {"O11": {**judge(o11["nav"], spy_nav, o11["states"]), "nav": o11["nav"]}}
    r2_nav = run_states(data, balanced, r2_st)
    res["R2"] = {**judge(r2_nav, spy_nav, r2_st), "nav": r2_nav}
    st, md, bl, fire, cxd = states_cm(data)
    nav = run_states(data, balanced, st)
    res["CM"] = {**judge(nav, spy_nav, st), "nav": nav, "fire": firings(fire, spy_nav),
                 "crash_spells": crash_spells(st, md, nav, spy_nav, cxd)}
    n_new = 1
    why = bar(res["CM"], res["O11"])
    nb = {}
    if not why:
        for k, (sp, vm) in NEIGHBOURS.items():
            s2, _m2, _b2, _f2, _x2 = states_cm(data, L_SLOPE, sp, vm)
            n2 = run_states(data, balanced, s2)
            n_new += 1
            nb[k] = bar(judge(n2, spy_nav, s2), res["O11"], full_only=True)
            res[f"CM-{k}"] = {**judge(n2, spy_nav, s2), "nav": n2}
    verdict = "FAIL" if why else ("PASS (robust)" if all(not v for v in nb.values()) else "PASS (fragile) — not adopted")
    # diagnostics, not trials
    se, me, _be, _fe, _xe = states_cm(data, exit_on=False)
    ne = run_states(data, balanced, se)
    res["entry-only"] = {**judge(ne, spy_nav, se), "nav": ne}
    if data.get("vix3m") is not None and data["vix3m"].notna().any():
        stt, mdt, _bt, ft, _xt = states_cm(data, ts=True)
        nt = run_states(data, balanced, stt)
        res["CM-TS"] = {**judge(nt, spy_nav, stt), "nav": nt, "fire": firings(ft, spy_nav),
                        "first": str(data["vix3m"].first_valid_index().date())}
    navs = {k: res[k]["nav"] for k in ("O11", "R2", "CM")}
    return {"version": VERSION, "verdict": verdict, "fails": why, "neighbours": nb, "guard": guard, "res": res,
            "spy": ol.summary(spy_nav), "spy_nav": spy_nav, "windows": windows(navs, spy_nav), "n_new": n_new,
            "r2_blocked": sorted({d.date().isoformat()[:7] for d in r2_bl}),
            "cm_blocked": sorted({d.date().isoformat()[:7] for d in bl})}


def _p(x, nd=2):
    return "—" if x is None or (isinstance(x, float) and x != x) else f"{x:.{nd}f}%"


def render(a: dict, stamp: str, rerun: bool = False) -> str:
    res = a["res"]
    cols = [c for c in ("O11", "R2", "CM", "CM-loose", "CM-tight", "entry-only", "CM-TS") if c in res]
    head = f"# Crash lab {VERSION} — R2 + crash mode — {stamp}" + (" — RE-RUN (information only; the first run's verdict stands)" if rerun else "")
    L = [head, "",
         f"Pre-registered in `claude/crash_lab_2026-12-14.md` (draft v2, approved 2026-12-14). Long-term trials "
         f"{TRIALS_BEFORE} → {TRIALS_BEFORE + (0 if rerun else a['n_new'])}. Research, not personalized advice.", "",
         f"## CM (trial {TRIAL_CM}): **{a['verdict']}**", "",
         f"- Fails: {'; '.join(a['fails']) or 'none'}",
         "- Neighbours (bars 1–4): " + ("; ".join(f"{k}: {'meets' if not v else '; '.join(v)}" for k, v in a["neighbours"].items())
                                       or "not run (CM did not meet every bar)"),
         f"- Guards: flag off = R2 {'yes' if a['guard']['flag_off_equals_R2'] else 'NO'}; slope + flag off = O11 "
         f"{'yes' if a['guard']['slope_and_flag_off_equals_O11'] else 'NO'} ({a['guard']['o11_state_diffs']} state diffs, "
         f"NAV gap {a['guard']['o11_nav_gap']:.1e})",
         "- *entry-only* and *CM-TS* are diagnostics, not trials. Exit-only equals R2 by construction.", "",
         "| | " + " | ".join(cols) + " | SPY |", "|---" * (len(cols) + 2) + "|"]
    for h in ("full", "2005-15", "2016-26"):
        L.append(f"| CAGR {h} | " + " | ".join(_p(res[c]["raw"][h].get("cagr_pct")) for c in cols) +
                 f" | {_p(a['spy'][h].get('cagr_pct'))} |")
    L.append("| Max DD | " + " | ".join(_p(res[c]["raw"]["full"].get("max_dd_pct")) for c in cols) + " | — |")
    L.append("| 2020 | " + " | ".join(_p(res[c]["y2020"]) for c in cols) + " | — |")
    L.append("| Down years beaten | " + " | ".join(f"{res[c]['down_years_beaten']} of {res[c]['down_years']}" for c in cols) + " | — |")
    L.append("| Up years >10 pts behind | " + " | ".join(", ".join(map(str, res[c]["up_lags_gt10"])) or "none" for c in cols) + " | — |")
    L.append("| Losing years | " + " | ".join(", ".join(map(str, res[c]["losing_years"])) or "none" for c in cols) + " | — |")
    L.append("| Defense spells (≤ 40 sessions) | " + " | ".join(f"{res[c]['def_spells']} ({res[c]['short_spells']})" for c in cols) + " | — |")
    L.append("| Short spells' cost vs SPY, pts | " + " | ".join(f"{res[c]['short_spell_cost_pts']:+.1f}" for c in cols) + " | — |")
    L.append("| Episodes past −10% / −15% | " + " | ".join(f"{res[c]['ep10']} / {res[c]['ep15']}" for c in cols) + " | — |")
    L += ["", "### Every crash-flag firing (CM)", "", "| First day | SPY next 20 sessions | SPY next 60 sessions |", "|---|---|---|"]
    L += [f"| {x['date']} | {_p(x['spy_next20'])} | {_p(x['spy_next60'])} |" for x in res["CM"]["fire"]] or ["| none | | |"]
    L += ["", "### Crash-mode Defense spells (CM)", "", "| From | To | Sessions | How it ended | Book | SPY |", "|---|---|---|---|---|---|"]
    L += [f"| {x['from']} | {x['to']} | {x['sessions']} | {x['how']} | {_p(x['book_pct'])} | {_p(x['spy_pct'])} |"
          for x in res["CM"]["crash_spells"]] or ["| none | | | | | |"]
    L += ["", "### Named windows (return over the window, then through 60 sessions after it)", "",
          "| Window | O11 | R2 | CM | SPY | O11 +60 | R2 +60 | CM +60 | SPY +60 |", "|---|---|---|---|---|---|---|---|---|"]
    for w in a["windows"]:
        L.append(f"| {w['window']} ({w['from']} → {w['to']}) | " + " | ".join(_p(w[k]) for k in ("O11", "R2", "CM", "SPY")) +
                 " | " + " | ".join(_p(w[f'{k}+60']) for k in ("O11", "R2", "CM", "SPY")) + " |")
    yb, yk = res["O11"]["years"], res["CM"]["years"]
    diff = (yk["book"] - yb["book"])
    moved = diff[diff.abs() >= 0.1]
    if len(moved):
        L += ["", "**Years that changed, CM vs O11 (points):** " + ", ".join(f"{d.year} {v:+.1f}" for d, v in moved.items())]
    if "CM-TS" in res:
        L += ["", f"**CM-TS (reference; VIX3M from {res['CM-TS']['first']}):** firings " +
              (", ".join(x["date"] for x in res["CM-TS"]["fire"]) or "none")]
    L += ["", f"*crash_lab.py {VERSION}*"]
    return "\n".join(L) + "\n"


def write_outputs(a: dict, stamp: str, out_dir: Path = OUT_DIR, log_dir: Path = LOG_DIR) -> str:
    out_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    tl = out_dir / "trial_log.csv"
    rerun = tl.exists()
    md = render(a, stamp, rerun=rerun)
    if rerun:                                                    # a FAIL is final; the first verdict stands
        (log_dir / f"rerun_{stamp}.md").write_text(md)
        row = pd.DataFrame([{"date": stamp, "version": VERSION, "trials": 0, "note": "re-run, report only"}])
        pd.concat([pd.read_csv(tl), row]).to_csv(tl, index=False)
        return md
    res = a["res"]
    pd.DataFrame({k: v["nav"] for k, v in res.items()}).round(4).to_csv(out_dir / "nav.csv")
    yrs = pd.DataFrame({k: v["years"]["book"] for k, v in res.items()})
    yrs["SPY"] = res["O11"]["years"]["spy"]
    yrs.round(2).to_csv(out_dir / "years.csv")
    js = {"version": VERSION, "asof": stamp, "trial": TRIAL_CM, "verdict": a["verdict"], "fails": a["fails"],
          "neighbours": a["neighbours"], "guard": a["guard"], "trials_after": TRIALS_BEFORE + a["n_new"],
          "windows": a["windows"],
          "books": {k: {kk: (vv.to_dict("records") if isinstance(vv, pd.DataFrame) else vv)
                        for kk, vv in v.items() if kk not in ("nav", "years")} for k, v in res.items()}}
    (out_dir / "summary.json").write_text(json.dumps(js, indent=1, default=str))
    (log_dir / f"{stamp}_report.md").write_text(md)
    (log_dir / "latest.md").write_text(md)
    pd.DataFrame([{"date": stamp, "version": VERSION, "trials": a["n_new"], "verdict": a["verdict"]}]).to_csv(tl, index=False)
    return md                                                    # trial log last (review)


# ── data checks and main ────────────────────────────────────────────────────

def held_tickers(balanced: dict) -> list:
    """Every sleeve's own ticker held by any book (Offense, Balanced, Defense), proxies excluded (review M2)."""
    sleeves = set(balanced) | {"SGOV", "GLD", "TLT", "SPY", "QQQ"}
    return sorted({ol.CHAINS.get(t, [t])[0] for t in sleeves})


def check_inputs(closes: dict, cal: pd.DatetimeIndex, held: tuple = ()) -> list:
    bad = []
    last = cal[-1]
    for t in sorted(set(REQUIRED) | set(held)):
        s = closes.get(t)
        if s is None or not len(s):
            bad.append(f"{t} missing")
            continue
        e = hl._norm(s).index.max()
        behind = int(((cal > e) & (cal <= last)).sum())
        if behind > END_TOL:
            bad.append(f"{t} ends {e.date()}, {behind} sessions before SPY")
    k0 = max(int(cal.searchsorted(pd.Timestamp(ol.EVAL_START))) - VIX_AVG, 0)
    ev = cal[k0:]                                                # review: the VIX average needs 63 sessions before 2000
    for t in SIGNALS:
        s = closes.get(t)
        if s is None or not len(s) or not len(ev):
            continue
        have = hl._norm(s).reindex(ev).notna().to_numpy()
        run_, worst = 0, 0
        for h in have:
            run_ = 0 if h else run_ + 1
            worst = max(worst, run_)
        if worst > MAX_HOLE:
            bad.append(f"{t} missing {worst} sessions in a row inside the window (max {MAX_HOLE})")
    v = closes.get(VIX)
    if v is not None and len(v):
        ev = cal[cal >= pd.Timestamp(ol.EVAL_START)]
        cov = float(hl._norm(v).reindex(ev).notna().mean()) if len(ev) else 0.0
        if cov < VIX_COVER:
            bad.append(f"VIX present on {cov:.3f} of sessions from {ol.EVAL_START} (needs {VIX_COVER})")
    return bad


def add_vix(data: dict, closes: dict) -> dict:
    cal = data["cal"]
    data["vix"] = hl._norm(closes[VIX]).reindex(cal).ffill(limit=3)
    v3 = closes.get(VIX3M)
    data["vix3m"] = hl._norm(v3).reindex(cal).ffill(limit=3) if v3 is not None and len(v3) else None
    return data


def main(fetch: Optional[Callable] = None, balanced: Optional[dict] = None,
         out_dir: Path = OUT_DIR, log_dir: Path = LOG_DIR) -> int:
    stamp = date.today().isoformat()
    tickers = sorted(set(hl.all_tickers()) | set(ol.EXTRA_TICKERS) | {VIX})
    get = fetch or hl.yf_fetch
    closes = get(tickers, start=ol.HISTORY_START)
    missing = [t for t in tickers if t not in closes]
    print(f"[crash_lab] {VERSION}: {len(closes)} of {len(tickers)} tickers; missing: {missing}")
    if missing:
        print("[crash_lab] DATA FAILURE: an input did not download; nothing written, no trial spent. Re-run.")
        return 1
    try:                                                         # reference only: never blocks the trial
        extra = get([VIX3M], start=ol.HISTORY_START)
        if VIX3M in extra:
            closes[VIX3M] = extra[VIX3M]
    except Exception as e:
        print(f"[crash_lab] VIX3M not available ({type(e).__name__}); CM-TS not reported")
    data = ol.build_data(closes)
    if balanced is None:
        import regime_classifier as rc
        balanced = {k: float(v) for k, v in rc.target_weights(hl.REGIME, gate=False).items()}
    bad = check_inputs(closes, data["cal"], held_tickers(balanced))
    if bad:
        print("[crash_lab] DATA FAILURE: " + "; ".join(bad) + ". Nothing written, no trial spent.")
        return 1
    add_vix(data, closes)
    a = analyse(data, balanced)
    if not a["guard"]["ok"]:
        print(f"[crash_lab] GUARD FAILED {a['guard']}; nothing written, no trial spent.")
        return 1
    print(write_outputs(a, stamp, out_dir, log_dir))
    return 0


# ── selftest ────────────────────────────────────────────────────────────────

def _syn(seed: int = 11) -> dict:
    """offense_lab's synthetic history + every other ticker + a VIX that spikes when SPY falls fast."""
    closes = ol._synthetic()
    cal = pd.DatetimeIndex(hl._norm(closes["SPY"]).index)
    rng = np.random.default_rng(seed)
    for t in sorted(set(hl.all_tickers()) | set(ol.EXTRA_TICKERS)):
        if t not in closes:
            closes[t] = pd.Series(100 * np.cumprod(1 + rng.normal(0.0002, 0.008, len(cal))), index=cal)
    spy = closes["SPY"]
    dd20 = (spy / spy.rolling(20, min_periods=1).max() - 1).clip(upper=0)
    closes[VIX] = (15 * (1 - 8 * dd20) * np.exp(rng.normal(0, 0.03, len(cal)))).rename(VIX)
    return closes


def selftest() -> dict:
    import contextlib, io, os, tempfile
    f = []
    closes = _syn()
    data = add_vix(ol.build_data(closes), closes)
    balanced = {"SGOV": 40.0, "TLT": 30.0, "GLD": 30.0}
    lv = data["levels"]

    # 1. the flag uses data through d only (changing the future never changes the past)
    fire = crash_fire(lv["SPY"], data["vix"])
    cut = len(lv) // 2
    lv2, vx2 = lv["SPY"].copy(), data["vix"].copy()
    lv2.iloc[cut:] *= 0.5
    vx2.iloc[cut:] *= 3.0
    if not crash_fire(lv2, vx2).iloc[:cut].equals(fire.iloc[:cut]):
        f.append("flag: future data changed a past flag")
    if not crash_exit2(lv2, vx2).iloc[:cut].equals(crash_exit2(lv["SPY"], data["vix"]).iloc[:cut]):
        f.append("exit signal: future data changed a past value")
    if not fire.any():
        f.append("fixture: the flag should fire somewhere")

    # 2. both legs required; exact thresholds; VIX average excludes d
    ix = pd.bdate_range("2001-01-01", periods=120)
    spy = pd.Series(100.0, index=ix)
    vix = pd.Series(10.0, index=ix)
    spy.iloc[100:] = 89.9                                        # 10.1% below the 20-session high
    if crash_fire(spy, vix).iloc[100]:
        f.append("flag: speed alone must not fire")
    vix2 = vix.copy(); vix2.iloc[100] = 15.0                     # exactly 1.5x the previous 63-session average
    if not crash_fire(spy, vix2).iloc[100]:
        f.append("flag: speed + VIX at exactly 1.5x must fire")
    vix3 = vix.copy(); vix3.iloc[100] = 14.9
    if crash_fire(spy, vix3).iloc[100]:
        f.append("flag: VIX at 1.49x must not fire")
    spy2 = spy.copy(); spy2.iloc[100:] = 90.5                    # 9.5% below
    if crash_fire(spy2, vix2).iloc[100]:
        f.append("flag: 9.5% fall must not fire")
    if not np.isclose(vix_avg(vix2).iloc[100], 10.0):
        f.append("VIX average must exclude the current close")
    spy3 = pd.Series(100.0, index=ix); spy3.iloc[81] = 112.0; spy3.iloc[100] = 100.0   # high 19 sessions back: in the window
    spy4 = pd.Series(100.0, index=ix); spy4.iloc[80] = 112.0; spy4.iloc[100] = 100.0   # 20 sessions back: outside
    if not crash_fire(spy3, vix2).iloc[100] or crash_fire(spy4, vix2).iloc[100]:
        f.append("flag: the speed high is the last 20 sessions including d")
    if not crash_fire(spy, vix2, 0.08, 1.3).iloc[100] or crash_fire(spy, vix2, 0.12, 1.7).iloc[100]:
        f.append("flag: neighbour thresholds")

    # 3. exit signal needs 2 closes on BOTH legs
    n = 320
    ix = pd.bdate_range("2001-01-01", periods=n)
    s = pd.Series(np.linspace(100, 130, n), index=ix)            # above its 50-day throughout the tail
    v = pd.Series(20.0, index=ix)
    v.iloc[300] = 10.0                                           # one calm close only
    e = crash_exit2(s, v)
    if e.iloc[300] or e.iloc[301]:
        f.append("exit: one calm close is not enough")
    v.iloc[305:307] = 10.0
    if not crash_exit2(s, v).iloc[306]:
        f.append("exit: two calm closes above the 50-day must exit")
    s2 = s.copy(); s2.iloc[306] = 50.0                           # below the 50-day on the 2nd close
    if crash_exit2(s2, v).iloc[306]:
        f.append("exit: the 50-day leg is required")

    # 4. machine on hand-built signals
    def hand(fire_at=(), cexit_at=(), falling_from=None, dn_from=250, up_at=None, n=420, entry_on=True, exit_on=True,
             falling_to=None):
        ix = pd.bdate_range("2001-01-01", periods=n)
        px = np.linspace(100, 200, n)
        px[dn_from:] = px[dn_from - 1] * 0.7                     # SPY drops below its (rising) 200-day
        if up_at is not None:
            px[up_at:] = px[dn_from - 1] * 1.5
        lvx = pd.DataFrame({"SPY": px, "QQQ": px, "CREDIT": np.linspace(100, 120, n)}, index=ix)
        rx = pd.DataFrame({"SPY": 0.0, "QQQ": 0.0}, index=ix)
        fall = np.zeros(n, bool)
        if falling_from is not None:
            fall[falling_from:falling_to] = True
        fr, cx = np.zeros(n, bool), np.zeros(n, bool)
        fr[list(fire_at)] = True
        cx[list(cexit_at)] = True
        st_, md_, bl_, cx_ = machine(lvx, rx, fall, fr, cx, entry_on, exit_on)
        hand.cexits = cx_
        return st_, md_, bl_
    st, md, bl = hand()
    if "DEF" in set(st):
        f.append("machine: below a rising 200-day with no flag stays out of Defense (R2)")
    st, md, bl = hand(fire_at=(249,))                            # fires the day before SPY's 2nd close below
    d0 = st[st == "DEF"]
    if not len(d0) or md[d0.index[0]] != "CRASH" or st.index.get_loc(d0.index[0]) != 251:
        f.append(f"machine: armed flag + 2 closes below -> crash-mode Defense on the 2nd close: {d0.index[:1]}")
    st, md, bl = hand(fire_at=(241,))                            # 10 sessions before the 2nd close: expired
    if "DEF" in set(st):
        f.append("machine: the arming window is 10 sessions (d and the next 9)")
    st, md, bl = hand(fire_at=(242,))                            # 9 sessions before the 2nd close below (251)
    if "DEF" not in set(st):
        f.append("machine: a firing 9 sessions earlier is still armed")
    st, md, bl = hand(fire_at=(230, 245))                        # second firing restarts the count
    if "DEF" not in set(st):
        f.append("machine: a new firing restarts the arming count")
    st, md, bl = hand(fire_at=(249,), cexit_at=(301,))       # cexit2 is already the 2nd-close signal
    if st.iloc[301] != "BAL" or md.iloc[301] != "" or st.iloc[300] != "DEF":
        f.append(f"machine: crash-mode exit -> Balanced on the exit day: {st.iloc[299:303].tolist()}")
    if (st.iloc[302:] == "DEF").any():
        f.append("machine: no re-entry after a crash exit without a new firing")
    st, md, bl = hand(fire_at=(249,), cexit_at=(254,))         # exit while the flag is still armed
    if st.iloc[254] != "BAL" or (st.iloc[255:] == "DEF").any():
        f.append(f"machine: no re-entry after a crash exit, even inside the arming window: {st.iloc[252:258].tolist()}")
    st, md, bl = hand(fire_at=(249, 275), cexit_at=(301,), falling_from=260, falling_to=270)
    if st.iloc[301] != "DEF" or md.iloc[290] != "ORD":
        f.append("machine: a converted (ordinary) spell is never re-tagged as crash mode by a later firing")
    st, md, bl = hand(fire_at=(249, 254), cexit_at=(254,))         # firing ON the exit day does not re-arm
    if (st.iloc[255:] == "DEF").any():
        f.append("machine: a firing on the crash-exit day does not re-arm")
    st, md, bl = hand(fire_at=(249, 310), cexit_at=(301,))
    if not (st.iloc[311:] == "DEF").any():
        f.append("machine: a NEW firing after the exit allows Defense again")
    st, md, bl = hand(fire_at=(249,), cexit_at=(301,), falling_from=280)
    if st.iloc[301] != "DEF" or md.iloc[290] != "ORD":
        f.append("machine: a falling 200-day converts the spell; the crash exit no longer applies")
    st, md, bl = hand(fire_at=(249,), cexit_at=(301,), exit_on=False)
    if st.iloc[301] != "DEF":
        f.append("machine: entry-only diagnostic ignores the crash exit")
    st, md, bl = hand(fire_at=(249,), entry_on=False)
    if "DEF" in set(st) or not bl:
        f.append("machine: flag off = R2 (blocked, no Defense)")
    st, md, bl = hand(falling_from=200)
    if "DEF" not in set(st) or set(md[st == "DEF"]) != {"ORD"}:
        f.append("machine: falling 200-day -> ordinary Defense")
    st, md, bl = hand(fire_at=(249,), up_at=330)
    ex = [i for i in range(1, len(st)) if st.iloc[i - 1] == "DEF" and st.iloc[i] != "DEF"]
    if not ex or ex[0] != 331:                                   # O11 order: may go straight to Offense
        f.append(f"machine: the ordinary exit (SPY 2 closes above its 200-day) applies to crash-mode spells: {ex[:1]}")

    # 4b. spell report: how each crash-mode spell ended, and the earned-return window
    def hpx(up_at=None, n=420, dn_from=250):
        px = np.linspace(100, 200, n)
        px[dn_from:] = px[dn_from - 1] * 0.7
        if up_at is not None:
            px[up_at:] = px[dn_from - 1] * 1.5
        return px
    st, md, bl = hand(fire_at=(249,), cexit_at=(301,))
    nv = pd.Series(np.arange(1, len(st) + 1, dtype=float), index=st.index)     # nav = 1, 2, 3, ...
    sp = crash_spells(st, md, nv, nv, hand.cexits)
    if len(sp) != 1 or sp[0]["how"] != "crash-mode exit" or sp[0]["sessions"] != 50:
        f.append(f"crash_spells: one crash-mode spell of 50 sessions ending on the crash exit: {sp}")
    elif abs(sp[0]["book_pct"] - round((303 / 253 - 1) * 100, 2)) > 1e-9:  # signal 251..300 earns 253..302 (base: close 252)
        f.append(f"crash_spells: earned window = prior close at i+1 to close at j+2: {sp[0]['book_pct']}")
    st, md, bl = hand(fire_at=(249,), up_at=330)
    sp = crash_spells(st, md, nv, nv, hand.cexits)
    if not sp or not sp[0]["how"].startswith("ordinary exit"):
        f.append(f"crash_spells: an ordinary exit is labelled as such: {sp}")
    st, md, bl = hand(fire_at=(249,), cexit_at=(331,), up_at=330)   # crash exit and ordinary exit on the same day
    sp = crash_spells(st, md, nv, nv, hand.cexits)
    if st.iloc[331] != "OFF" or hand.cexits or not sp or not sp[0]["how"].startswith("ordinary exit"):
        f.append(f"machine: on a coincident day the ordinary exit takes precedence (O11 path): {st.iloc[330:333].tolist()} {sp}")
    st, md, bl = hand(fire_at=(249,), cexit_at=(301,), falling_from=280, up_at=330)
    sp = crash_spells(st, md, nv, nv, hand.cexits)
    if not sp or not sp[0]["how"].startswith("converted"):
        f.append(f"crash_spells: a converted spell is labelled as such: {sp}")

    # 4c. firings list each streak's first day; window returns use the prior close as base
    fx = pd.bdate_range("2003-01-01", periods=200)
    fs = pd.Series(False, index=fx); fs.iloc[[50, 51, 52, 90]] = True
    nv2 = pd.Series(np.arange(1, 201, dtype=float), index=fx)
    if [x["date"] for x in firings(fs, nv2)] != [fx[50].date().isoformat(), fx[90].date().isoformat()]:
        f.append("firings: one row per streak, its first day")
    if firings(fs, nv2)[0]["spy_next20"] != round((71 / 51 - 1) * 100, 2):
        f.append("firings: next-20 return from the firing close")
    if window_ret(nv2, fx[10], fx[19]) != round((20 / 10 - 1) * 100, 2):
        f.append("window_ret: base is the close before the window")

    # 5. guards on the full fixture
    g1, _m, _b, _f, _x = states_cm(data, L_SLOPE, entry_on=False)
    if not g1.equals(r2.states_r2(lv, data["rets"], L_SLOPE)[0]):
        f.append("guard 1: flag off must reproduce R2")
    g2, _m, _b, _f, _x = states_cm(data, None, entry_on=False)
    if not g2.equals(ol.states_fast(lv, data["rets"], credit=True)):
        f.append("guard 2: slope off + flag off must reproduce O11")

    # 6. bar logic
    def fake(c05, cf, c16, dd, y20=24.2, dyb=6, lags=2, losing=6):
        return {"raw": {"full": {"cagr_pct": cf, "max_dd_pct": dd}, "2005-15": {"cagr_pct": c05}, "2016-26": {"cagr_pct": c16}},
                "y2020": y20, "down_years_beaten": dyb, "down_years": 6, "up_lags_gt10": list(range(lags)),
                "losing_years": list(range(losing))}
    o = fake(5.38, 9.35, 14.36, -19.34, lags=3)
    if bar(fake(5.4, 9.86, 14.2, -19.9, y20=22.3), o):
        f.append("bar: a clean pass must pass")
    for bad, why in ((fake(5.4, 9.84, 14.2, -19.9), "full +0.49"), (fake(5.37, 9.9, 14.2, -19.9), "05-15 below"),
                     (fake(5.4, 9.9, 14.10, -19.9), "16-26 −0.26"), (fake(5.4, 9.9, 14.2, -20.0), "DD at −20.0"),
                     (fake(5.4, 9.9, 14.2, -19.9, y20=22.1), "2020 −2.1"), (fake(5.4, 9.9, 14.2, -19.9, dyb=5), "down year"),
                     (fake(5.4, 9.9, 14.2, -19.9, lags=3), "3 lags"), (fake(5.4, 9.9, 14.2, -19.9, losing=7), "7 losing")):
        if not bar(bad, o):
            f.append(f"bar must fail: {why}")
    if bar(fake(5.4, 9.9, 14.2, -19.9, y20=0.0, dyb=0, lags=9, losing=9), o, full_only=True):
        f.append("bar: neighbours are judged on bars 1–4 only")

    # 7. full analysis, writer, re-run protection, main's stops
    tmp = Path(tempfile.mkdtemp())
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            a = analyse(data, balanced)
        if not a["guard"]["ok"]:
            f.append(f"analyse: guards must hold on the fixture {a['guard']}")
        else:
            md1 = write_outputs(a, "2026-12-15", tmp / "d", tmp / "l")
            js = json.loads((tmp / "d" / "summary.json").read_text())
            if js["trial"] != TRIAL_CM or "CM (trial 57)" not in md1 or not (tmp / "l" / "2026-12-15_report.md").exists():
                f.append("writer: outputs incomplete")
            before = (tmp / "d" / "summary.json").read_text()
            md2 = write_outputs(a, "2026-12-16", tmp / "d", tmp / "l")
            if (tmp / "d" / "summary.json").read_text() != before or not (tmp / "l" / "rerun_2026-12-16.md").exists() \
                    or (tmp / "l" / "2026-12-16_report.md").exists() or "RE-RUN" not in md2:
                f.append("re-run must write only a re-run report")
            if a["n_new"] not in (1, 3):
                f.append(f"trial count: {a['n_new']}")
        cwd = os.getcwd()
        os.chdir(tmp)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                _drop = sorted(set(hl.all_tickers()) - set(REQUIRED))[0]      # a non-signal sleeve
                rc1 = main(fetch=lambda tks, start=None: {k: v for k, v in closes.items() if k != _drop},
                           balanced=balanced, out_dir=tmp / "m1", log_dir=tmp / "n1")
                st3 = dict(closes); st3[VIX] = closes[VIX].iloc[:-3]
                rc7 = main(fetch=lambda tks, start=None: st3, balanced=balanced, out_dir=tmp / "m7", log_dir=tmp / "n7")
                st4 = dict(closes); st4[VIX] = closes[VIX].iloc[:-4]
                rc8 = main(fetch=lambda tks, start=None: st4, balanced=balanced, out_dir=tmp / "m8", log_dir=tmp / "n8")
                st5 = dict(closes); st5["KMLM"] = closes["KMLM"].iloc[:-5]           # a held Balanced sleeve ends early
                rc9 = main(fetch=lambda tks, start=None: st5, balanced={"KMLM": 50.0, "SGOV": 50.0},
                           out_dir=tmp / "m9", log_dir=tmp / "n9")
                stale = dict(closes); stale[VIX] = closes[VIX].iloc[:-6]
                rc2 = main(fetch=lambda tks, start=None: stale, balanced=balanced, out_dir=tmp / "m2", log_dir=tmp / "n2")
                holes = dict(closes); hv = closes[VIX].copy(); hv.iloc[400::40] = np.nan; holes[VIX] = hv.dropna()   # 1-day gaps, ~2.5%
                gap4 = dict(closes); g4 = closes["QQQ"].copy(); g4.iloc[700:704] = np.nan; gap4["QQQ"] = g4.dropna()
                rc5 = main(fetch=lambda tks, start=None: gap4, balanced=balanced, out_dir=tmp / "m5", log_dir=tmp / "n5")
                gap3 = dict(closes); g3 = closes["QQQ"].copy(); g3.iloc[700:703] = np.nan; gap3["QQQ"] = g3.dropna()
                rc6 = main(fetch=lambda tks, start=None: gap3, balanced=balanced, out_dir=tmp / "m6", log_dir=tmp / "n6")
                rc3 = main(fetch=lambda tks, start=None: holes, balanced=balanced, out_dir=tmp / "m3", log_dir=tmp / "n3")
                rc4 = main(fetch=lambda tks, start=None: closes, balanced=balanced, out_dir=tmp / "m4", log_dir=tmp / "n4")
            if rc1 != 1 or (tmp / "m1").exists():
                f.append("main: a missing ticker stops with nothing written")
            if rc2 != 1 or (tmp / "m2").exists():
                f.append("main: VIX ending 6 sessions early stops with nothing written")
            if rc3 != 1 or (tmp / "m3").exists():
                f.append("main: VIX missing on >1% of sessions (scattered 1-day gaps) stops with nothing written")
            if rc7 != 0:
                f.append("main: an input ending 3 sessions early is tolerated")
            if rc8 != 1 or (tmp / "m8").exists():
                f.append("main: an input ending 4 sessions early stops with nothing written")
            if rc9 != 1 or (tmp / "m9").exists():
                f.append("main: a held Balanced sleeve ending early stops with nothing written")
            if rc5 != 1 or (tmp / "m5").exists():
                f.append("main: a signal input missing 4 sessions in a row stops with nothing written")
            if rc6 != 0:
                f.append("main: a 3-session hole is tolerated")
            if rc4 != 0 or not (tmp / "m4" / "summary.json").exists():
                f.append("main: clean data must run and write")
        finally:
            os.chdir(cwd)
    except Exception as e:
        import traceback
        f.append(f"analyse/writer crashed: {type(e).__name__}: {e} {traceback.format_exc()[-400:]}")
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r_ = selftest()
        print(json.dumps(r_, indent=2, default=str))
        sys.exit(0 if r_["ok"] else 1)
    sys.exit(main())
