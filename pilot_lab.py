"""
pilot_lab.py  (v1.0 — 2026-12-20)
──────────────────────────────────
LONG-TERM book only. Pre-registered trial 60, "pilot then add" (claude/pilot_lab_2026-12-20.md; Matt 2026-12-20:
"test a small amount first and then add if the price goes up with strong evidence it is a rebound … build the test
pilot and let's get hard evidence on performance"). Bars fixed BEFORE any run on real prices; a FAIL is final.
Research, not personalized advice.

O11 is unchanged (states, entries, exits, books). Only what the book holds WHILE O11 IS IN DEFENSE changes:
  episode = O11's Defense spell; low = SPY's lowest close in it; VIX peak = VIX's highest close in it;
  credit start/peak = BAA10Y (FRED, lagged 1 session) at the episode's first session / its highest in the episode.
  PILOT 25%: VIX <= (1 - retreat) x VIX peak AND VIX < its 20-day average AND SPY not a new episode low, on 3
    consecutive closes -> book = 75% Defense + 25% Offense (50 QQQ / 50 SPY). retreat = 25% (decision), 20%/30%.
  ADD to 50%: pilot held AND credit widened >= 0.10 pt start->peak AND retraced >= 20% of it AND BAA10Y below its
    20-day average AND SPY >= the episode low -> 50% Defense + 50% Offense.
  STOP: SPY closes below the episode low as of the prior close -> full Defense. One re-arm per episode (<= 2 pilots).
  End: O11 leaves Defense -> its own book; pilot state resets.
Reported, not trials: PL25-P (pilot only, no add); PL25-TS (VIX/VIX3M term-structure trigger, from the first VIX3M date).
Windows: 2000-26 (blocks 2000-07, 2008-26) on real ETF prices; 1990-99 on oos_lab's translation (states from 1963).

Guards (abort, nothing written, no trial spent): pilot off == O11 NAV exactly in both windows; inputs end within 3
sessions of SPY; VIX on >= 99% of sessions and BAA10Y with no gap > 5 sessions in both windows; oos_lab's data checks.

v1.0.1 (independent review, before any run): every bar on unrounded values (1990-99 CAGR, the 2000-02 window,
episode differences); the 1990-99 guard ties O11-R to oos_lab's own full-history O11-R; oos_lab's source checks
(French/size/DGS10/gold) run here too; the VIX series used is end-checked; an episode open before the first VIX date
takes no pilot; a missing VIX3M is said in the report; the TS backwardation count resets after a stop.

Run:  python pilot_lab.py            (Actions; yfinance + FRED_API_KEY)
      python pilot_lab.py --selftest (offline)
"""
from __future__ import annotations

import io
import json
import sys
from datetime import date
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

import hedge_lab as hl
import offense_lab as ol
import crash_lab as cl
import oos_lab as oos

VERSION = "1.0.1"
OUT_DIR, LOG_DIR = Path("data/pilot_lab"), Path("logs/pilot_lab")
TRIALS_BEFORE, TRIAL = 59, 60
RETREAT, RETREAT_NEIGHBOURS = 0.25, (0.20, 0.30)
PILOT, FULL = 0.25, 0.50
CONFIRM = 3
VIX_AVG = 20
CREDIT_MIN_WIDEN, CREDIT_RETRACE, CREDIT_AVG = 0.10, 0.20, 20
MAX_PILOTS = 2
TS_HIGH, TS_LOW = 1.0, 0.95
VIX, VIX3M, BAA = "^VIX", "^VIX3M", "BAA10Y"
END_TOL, VIX_COVER, MAX_GAP = 3, 0.99, 5
BLOCKS = (("2000-07", "2000-01-03", "2007-12-31"), ("2008-26", "2008-01-01", None))
H_START, H_END = "1990-01-02", "1999-12-31"
BAR = {"full_gain": 0.25, "block_tol": 0.0, "hold_tol": 0.10, "max_dd": -20.0, "dd_vs_o11": 1.0,
       "bear_tol": 2.0, "episode_floor": -3.0}
BEAR_WINDOW = ("2000-03-24", "2002-10-09")
BEAR_YEARS = (2008, 2022)
FRED_API = "https://api.stlouisfed.org/fred/series/observations"
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="


# ── the pilot machine ───────────────────────────────────────────────────────

def pilot_path(states: pd.Series, spy: pd.Series, vix: pd.Series, baa: pd.Series, retreat: Optional[float] = RETREAT,
               credit: bool = True, vix3m: Optional[pd.Series] = None, first: Optional[str] = None) -> tuple:
    """Daily exposure p (0, PILOT or FULL) on top of O11's Defense days, and the event list.
    retreat None = pilot off (p == 0 everywhere). vix3m given = term-structure trigger (reported variant).
    `baa` must already be lagged (value known at the close). Everything at i uses data <= i."""
    ix = states.index
    st = states.to_numpy()
    s = spy.reindex(ix).to_numpy(dtype=float)
    v = vix.reindex(ix).to_numpy(dtype=float)
    v20 = vix.reindex(ix).rolling(VIX_AVG, min_periods=VIX_AVG).mean().to_numpy()
    b = baa.reindex(ix).to_numpy(dtype=float)
    b20 = baa.reindex(ix).rolling(CREDIT_AVG, min_periods=CREDIT_AVG).mean().to_numpy()
    ratio = (vix.reindex(ix) / vix3m.reindex(ix)).to_numpy(dtype=float) if vix3m is not None else None
    p_out, events = np.zeros(len(ix)), []
    p, low, vpk, cs, cpk, used, run, hits, ep = 0.0, np.nan, np.nan, np.nan, np.nan, 0, 0, 0, None
    first_ts = pd.Timestamp(first) if first else None
    for i in range(len(ix)):
        in_def = st[i] == "DEF"
        if not in_def:
            if ep is not None:
                ep["end"] = ix[i - 1].date().isoformat()
                events.append(ep)
                ep = None
            p = 0.0
            p_out[i] = 0.0
            continue
        if ep is None:                                                       # a new Defense episode
            ep = {"start": ix[i].date().isoformat(), "actions": []}
            p, low, vpk, cs, cpk, used, run, hits = 0.0, s[i], v[i], b[i], b[i], 0, 0, 0
            if first_ts is not None and ix[i] < first_ts:
                used = MAX_PILOTS                                            # began before VIX existed: no pilot
            p_out[i] = 0.0
            continue
        low_prev = low
        newlow = bool(np.isfinite(s[i]) and np.isfinite(low_prev) and s[i] < low_prev)
        stopped = False
        if p > 0 and newlow:
            p, run, hits, stopped = 0.0, 0, 0, True
            ep["actions"].append((ix[i].date().isoformat(), "stop"))
        if np.isfinite(s[i]):
            low = s[i] if not np.isfinite(low) else min(low, s[i])
        if np.isfinite(v[i]):
            vpk = v[i] if not np.isfinite(vpk) else max(vpk, v[i])
        if np.isfinite(b[i]):
            cs = b[i] if not np.isfinite(cs) else cs
            cpk = b[i] if not np.isfinite(cpk) else max(cpk, b[i])
        if retreat is None:
            p_out[i] = 0.0
            continue
        if ratio is not None:
            r_ = ratio[i]
            if np.isfinite(r_) and r_ >= TS_HIGH:
                hits += 1
            cond = bool(hits >= 3 and np.isfinite(r_) and r_ < TS_LOW and not newlow)
        else:
            cond = bool(np.isfinite(v[i]) and np.isfinite(v20[i]) and v[i] <= (1 - retreat) * vpk and v[i] < v20[i]
                        and not newlow)
        run = run + 1 if cond else 0
        if p == 0 and not stopped and used < MAX_PILOTS and run >= CONFIRM:
            p, used = PILOT, used + 1
            ep["actions"].append((ix[i].date().isoformat(), "pilot"))
        elif p == PILOT and credit and not stopped:
            widen = cpk - cs if np.isfinite(cpk) and np.isfinite(cs) else np.nan
            if (np.isfinite(widen) and widen >= CREDIT_MIN_WIDEN - 1e-12 and np.isfinite(b[i]) and np.isfinite(b20[i])
                    and b[i] <= cpk - CREDIT_RETRACE * widen + 1e-12 and b[i] < b20[i]
                    and np.isfinite(s[i]) and s[i] >= low_prev):
                p = FULL
                ep["actions"].append((ix[i].date().isoformat(), "add"))
        p_out[i] = p
    if ep is not None:
        ep["end"] = None
        events.append(ep)
    return pd.Series(p_out, index=ix), events


def blend(defense: dict, offense: dict, p: float) -> dict:
    out = {k: w * (1 - p) for k, w in defense.items()}
    for k, w in offense.items():
        out[k] = out.get(k, 0.0) + w * p
    return out


def weights_fn(st: pd.Series, p: pd.Series, cand: dict, balanced: dict) -> Callable:
    """O11's weights_fn with the Defense book blended by p; state and p both lagged one session."""
    ls, lp = st.shift(ol.LAG), p.shift(ol.LAG)
    ls.iloc[:ol.LAG], lp.iloc[:ol.LAG] = st.iloc[0], 0.0
    sm, pm = ls.to_dict(), lp.fillna(0.0).to_dict()

    def w(d):
        base = ol.book_for(sm[d], cand, balanced)
        if sm[d] == "DEF" and pm[d] > 0:
            return blend(ol.DEFENSE, cand["off"], pm[d])
        return dict(base)
    return w


# ── 2000-26 ─────────────────────────────────────────────────────────────────

def lag1(s: pd.Series, cal: pd.DatetimeIndex) -> pd.Series:
    """Align to the calendar (fill <= 3 sessions) and lag one session: FRED posts the day's value the next day."""
    return s.reindex(cal.union(s.index)).ffill(limit=3).reindex(cal).shift(1)


def run_nav(data: dict, balanced: dict, st: pd.Series, p: pd.Series) -> pd.DataFrame:
    days = data["cal"][data["cal"] >= pd.Timestamp(ol.EVAL_START) - pd.Timedelta(days=10)]
    return hl.simulate(days, data["rets"], weights_fn(st, p, ol.CANDIDATES["O11"], balanced), None, breaker=False,
                       cost_bps=ol.COST_BPS)


def window_raw(nav: pd.Series, a, b) -> Optional[float]:
    """crash_lab.window_ret without rounding (base = the close before `a`)."""
    s = nav[(nav.index >= pd.Timestamp(a)) & (nav.index <= pd.Timestamp(b))]
    i = nav.index.searchsorted(pd.Timestamp(a))
    if len(s) < 2 or i == 0:
        return None
    return float(s.iloc[-1] / nav.iloc[i - 1] - 1) * 100


def hold_cagr(nav: pd.Series) -> Optional[float]:
    """Unrounded CAGR over 1990-01-02 .. 1999-12-31 on oos_lab's window base (the prior close)."""
    s = oos.window(nav, H_START, H_END)
    if len(s) < 2:
        return None
    yrs = (s.index[-1] - s.index[0]).days / 365.25
    return float((s.iloc[-1] / s.iloc[0]) ** (1 / yrs) - 1) * 100


def bear_figs(j: dict, nav: pd.Series) -> dict:
    yrs = j["years"]
    out = {"2000-02": window_raw(nav, *BEAR_WINDOW)}
    for y in BEAR_YEARS:
        s = yrs[yrs.index.year == y]
        out[str(y)] = float(s["book"].iloc[0]) if len(s) else None
    return out


def episode_table(events: list, nav: pd.Series, base: pd.Series, mkt: pd.Series, start: str, end: Optional[str] = None) -> list:
    """Each Defense episode inside the window: book vs O11 over the days its weights earned (start+1+LAG .. end+1+LAG)."""
    rows, ix = [], nav.index
    for e in events:
        a = pd.Timestamp(e["start"])
        if a < pd.Timestamp(start) or (end and a > pd.Timestamp(end)):
            continue
        b = pd.Timestamp(e["end"]) if e.get("end") else ix[-1]
        ia, ib = ix.searchsorted(a), ix.searchsorted(b)
        p0 = ix[min(ia + ol.LAG, len(ix) - 1)]
        p1 = ix[min(ib + 1 + ol.LAG, len(ix) - 1)]
        f = lambda s_: float(s_.asof(p1) / s_.asof(p0) - 1) * 100
        rows.append({"start": e["start"], "end": e.get("end"), "actions": "; ".join(f"{d} {k}" for d, k in e["actions"]) or "none",
                     "book_pct": round(f(nav), 2), "o11_pct": round(f(base), 2), "mkt_pct": round(f(mkt), 2),
                     "vs_o11_pts": round(f(nav) - f(base), 2), "vs_o11_raw": f(nav) - f(base), "pilots": sum(1 for _, k in e["actions"] if k == "pilot"),
                     "stops": sum(1 for _, k in e["actions"] if k == "stop")})
    return rows


def judge(nav: pd.Series, spy_nav: pd.Series, st: pd.Series) -> dict:
    j = cl.judge(nav, spy_nav, st)
    j["bears"] = bear_figs(j, nav)
    j["blocks"] = {k: cl._raw(nav, a, b) for k, a, b in BLOCKS}
    return j


def analyse(data: dict, balanced: dict) -> dict:
    lv, cal = data["levels"], data["cal"]
    o11 = ol.run_candidate("O11", data, balanced)
    st = o11["states"]
    spy, vix = lv["SPY"], data["vix"]
    baa = data["baa"]
    p0, _e0 = pilot_path(st, spy, vix, baa, None)
    g = run_nav(data, balanced, st, p0)["nav"]
    guard = {"nav_gap": float((g / o11["nav"] - 1).abs().max())}
    guard["ok"] = guard["nav_gap"] < 1e-9
    if not guard["ok"]:
        return {"guard": guard}
    spy_nav = (1 + data["rets"]["SPY"].reindex(o11["nav"].index).fillna(0.0)).cumprod()
    res = {"O11": {**judge(o11["nav"], spy_nav, st), "nav": o11["nav"], "turnover": float(run_nav(data, balanced, st, p0)["turnover"].sum())}}
    fails = {}
    runs = [(f"PL{int(round(r * 100))}", r, True, None) for r in (RETREAT, *RETREAT_NEIGHBOURS)]
    runs.append(("PL25-P", RETREAT, False, None))
    if data.get("vix3m") is not None and data["vix3m"].notna().any():
        runs.append(("PL25-TS", RETREAT, True, data["vix3m"]))
    for k, r, cr, v3 in runs:
        p, ev = pilot_path(st, spy, vix, baa, r, cr, v3)
        sim = run_nav(data, balanced, st, p)
        nav = sim["nav"]
        res[k] = {**judge(nav, spy_nav, st), "nav": nav, "p": p, "turnover": float(sim["turnover"].sum()),
                  "episodes": episode_table(ev, nav, o11["nav"], spy_nav, ol.EVAL_START)}
        if k in ("PL25", "PL20", "PL30"):
            fails[k] = bar(res[k], res["O11"], full_only=(k != "PL25"))
    return {"guard": guard, "res": res, "fails": fails, "spy": ol.summary(spy_nav), "spy_nav": spy_nav}


def bar(c: dict, base: dict, full_only: bool = False, hold: Optional[tuple] = None) -> list:
    """Reasons a candidate misses (empty = meets). full_only: bars 1, 2, 4 (neighbours). hold = (cand, base) 1990-99 rows."""
    why = []
    cf, bf = c["raw"]["full"].get("cagr_pct"), base["raw"]["full"].get("cagr_pct")
    if cf is None or bf is None or cf < bf + BAR["full_gain"] - 1e-9:
        why.append(f"1: 2000-26 CAGR {_r(cf)}% < O11 {_r(bf)}% + {BAR['full_gain']}")
    for k, _a, _b in BLOCKS:
        x, y = c["blocks"][k].get("cagr_pct"), base["blocks"][k].get("cagr_pct")
        if x is None or y is None or x < y - BAR["block_tol"] - 1e-9:
            why.append(f"2: {k} CAGR {_r(x)}% below O11 {_r(y)}%")
    dd, bdd = c["raw"]["full"].get("max_dd_pct"), base["raw"]["full"].get("max_dd_pct")
    if dd is None or bdd is None or not dd > BAR["max_dd"] or dd < bdd - BAR["dd_vs_o11"] - 1e-9:
        why.append(f"4: max DD {_r(dd)}% (O11 {_r(bdd)}%): must be shallower than {BAR['max_dd']}% and within {BAR['dd_vs_o11']} pt of O11")
    if full_only:
        return why
    for k in c["bears"]:
        x, y = c["bears"][k], base["bears"][k]
        if x is None or y is None or x < y - BAR["bear_tol"] - 1e-9:
            why.append(f"5: {k} {_r(x)}% worse than O11 {_r(y)}% by more than {BAR['bear_tol']}")
    if c["down_years_beaten"] < c["down_years"]:
        why.append(f"6: beat SPY in {c['down_years_beaten']} of {c['down_years']} down years (needs all)")
    worst = min([e.get("vs_o11_raw", e["vs_o11_pts"]) for e in c.get("episodes", [])] or [0.0])
    if worst < BAR["episode_floor"] - 1e-9:
        why.append(f"7: worst Defense episode {worst:+.3f} pts vs O11 (floor {BAR['episode_floor']})")
    return why


def _r(x, nd=3):
    return None if x is None else round(float(x), nd)


# ── 1990-99 ─────────────────────────────────────────────────────────────────

def holdout(d: dict, vix: pd.Series, baa: pd.Series) -> dict:
    """oos_lab translation; states from 1963; the pilot can act once VIX exists; judged 1990-01-02 .. 1999-12-31."""
    cal = d["cal"]
    st = ol.states_fast(d["levels"], d["eng_rets"], credit=True)
    spy = d["levels"]["SPY"]
    v = vix.reindex(cal.union(vix.index)).ffill(limit=3).reindex(cal)
    b = lag1(baa, cal)
    days = cal[cal >= pd.Timestamp(H_START) - pd.Timedelta(days=10)]
    base_w = oos.make_weights(st, d["rets"], "o11")
    ls = st.shift(ol.LAG)
    ls.iloc[:ol.LAG] = st.iloc[0]
    sm = ls.to_dict()

    def wf(p):
        lp = p.shift(ol.LAG).fillna(0.0).to_dict()

        def w(dd):
            if sm[dd] == "DEF" and lp[dd] > 0:
                return blend(oos.avail(oos.DEF_BOOK, dd, d["rets"]), oos.OFF_BOOK, lp[dd])
            return base_w(dd)
        return w

    def sim(p):
        o = hl.simulate(days, d["rets"], wf(p), None, breaker=False, cost_bps=ol.COST_BPS)
        short = o.index[(o["coverage"] < 1.0 - 1e-12) & (o.index >= pd.Timestamp(H_START))]
        if len(short):
            raise oos.DataFailure(f"a held sleeve had no return on {len(short)} days (first {short[0].date()})")
        return o["nav"]
    first = vix.dropna().index.min()
    first = first.date().isoformat() if first is not None and first == first else H_START
    p0, _ = pilot_path(st, spy, v, b, None)
    base = sim(p0)
    mk = hl.simulate(days, d["rets"], lambda dd: dict(oos.OFF_BOOK), None, breaker=False, cost_bps=ol.COST_BPS)["nav"]
    full_days = cal[cal >= pd.Timestamp(oos.EVAL_START) - pd.Timedelta(days=10)]       # oos_lab's own O11-R run
    o_full = hl.simulate(full_days, d["rets"], base_w, None, breaker=False, cost_bps=ol.COST_BPS)["nav"]
    k0 = days[1]
    rb = base.loc[k0:] / base.loc[k0]
    ro = o_full.reindex(rb.index) / o_full.loc[k0]
    state_open = str(st.asof(pd.Timestamp(H_START) - pd.Timedelta(days=1)))
    guard = {"nav_gap": float((rb / ro - 1).abs().max()), "state_before_1990": state_open, "first_vix": first}
    guard["ok"] = bool(np.isfinite(guard["nav_gap"]) and guard["nav_gap"] < 1e-9)
    if not guard["ok"]:
        return {"guard": guard}
    res = {"O11-R": {"stats": oos.stats(base, H_START, H_END), "cagr_raw": hold_cagr(base), "nav": base},
           "Market": {"stats": oos.stats(mk, H_START, H_END), "cagr_raw": hold_cagr(mk), "nav": mk}}
    for k, r, cr in (("PL25-R", RETREAT, True), ("PL20-R", 0.20, True), ("PL30-R", 0.30, True), ("PL25-P-R", RETREAT, False)):
        p, ev = pilot_path(st, spy, v, b, r, cr, first=first)
        nav = sim(p)
        res[k] = {"stats": oos.stats(nav, H_START, H_END), "cagr_raw": hold_cagr(nav), "nav": nav,
                  "episodes": episode_table(ev, nav, base, mk, H_START, H_END)}
    return {"guard": guard, "res": res}


def hold_fails(h: dict) -> dict:
    out = {}
    b = h["res"]["O11-R"]["cagr_raw"]
    for k in ("PL25-R", "PL20-R", "PL30-R"):
        x = h["res"][k]["cagr_raw"]
        why = []
        if x is None or b is None or x < b - BAR["hold_tol"] - 1e-9:
            why.append(f"3: 1990-99 CAGR {_r(x)}% more than {BAR['hold_tol']} below O11-R {_r(b)}%")
        if k == "PL25-R":
            worst = min([e.get("vs_o11_raw", e["vs_o11_pts"]) for e in h["res"][k]["episodes"]] or [0.0])
            if worst < BAR["episode_floor"] - 1e-9:
                why.append(f"7: worst 1990-99 Defense episode {worst:+.3f} pts vs O11-R (floor {BAR['episode_floor']})")
        out[k] = why
    return out


def verdict(fails: dict, hfails: dict) -> tuple:
    why = fails["PL25"] + hfails["PL25-R"]
    if why:
        return "FAIL", why
    nb = not fails["PL20"] and not fails["PL30"]
    return ("PASS (robust)" if nb else "PASS (fragile) — not adopted"), []


# ── report and outputs ──────────────────────────────────────────────────────

def _p(x, nd=2):
    return "—" if x is None or (isinstance(x, float) and x != x) else f"{x:.{nd}f}%"


def render(a: dict, h: dict, hf: dict, v: tuple, stamp: str, rerun: bool = False) -> str:
    res, hr = a["res"], h["res"]
    keys = [k for k in ("O11", "PL25", "PL20", "PL30", "PL25-P", "PL25-TS") if k in res]
    L = [f"# Pilot lab (trial {TRIAL}) — {stamp}", "", ("**RE-RUN: report only. The first run's verdict stands.**\n" if rerun else ""),
         f"*pilot_lab.py v{VERSION}. Pre-registration: claude/pilot_lab_2026-12-20.md. Research, not personalized advice.*", "",
         f"## Verdict: **{v[0]}**", ""]
    L += [f"- {w}" for w in v[1]]
    for k in ("PL20", "PL30"):
        L.append(f"- Neighbour {k}: " + ("meets bars 1, 2, 4" if not a["fails"][k] else "; ".join(a["fails"][k]))
                 + " · 1990-99: " + ("meets bar 3" if not hf[k + "-R"] else "; ".join(hf[k + "-R"])))
    L += ["", f"Guards: pilot off = O11 (2000-26 NAV gap {a['guard']['nav_gap']:.1e}; 1990-99 vs oos_lab's own O11-R "
          f"{h['guard']['nav_gap']:.1e}). O11-R state on the last session before 1990: {h['guard'].get('state_before_1990')} "
          f"(an episode open then takes no pilot); first VIX {h['guard'].get('first_vix')}. "
          f"Long-term trials {TRIALS_BEFORE} → {TRIALS_BEFORE + 3}. PL25-P and PL25-TS are reported, not trials.", "",
          "## 2000–26", "", "| | " + " | ".join(keys) + " | SPY |", "|---" * (len(keys) + 2) + "|"]
    sp = a["spy"]
    g = lambda k, f: res[k]["raw"]["full"].get(f)
    L.append("| CAGR 2000–26 | " + " | ".join(_p(g(k, "cagr_pct")) for k in keys) + f" | {_p(sp['full'].get('cagr_pct'))} |")
    for bk, _x, _y in BLOCKS:
        L.append(f"| CAGR {bk} | " + " | ".join(_p(res[k]["blocks"][bk].get("cagr_pct")) for k in keys) + " | |")
    L.append("| Max drawdown | " + " | ".join(_p(g(k, "max_dd_pct")) for k in keys) + f" | {_p(sp['full'].get('max_dd_pct'))} |")
    for b in ("2000-02", "2008", "2022"):
        L.append(f"| {b} | " + " | ".join(_p(res[k]["bears"][b]) for k in keys) + " | |")
    L.append("| Down years beaten | " + " | ".join(f"{res[k]['down_years_beaten']} of {res[k]['down_years']}" for k in keys) + " | |")
    L.append("| Up years >10 pts behind SPY | " + " | ".join(", ".join(map(str, res[k]["up_lags_gt10"])) or "none" for k in keys) + " | |")
    L.append("| Turnover (one-way, ×book) | " + " | ".join(f"{res[k]['turnover']:.1f}" for k in keys) + " | |")
    yrs = pd.DataFrame({k: res[k]["years"]["book"] for k in keys})
    diff = (yrs["PL25"] - yrs["O11"]).round(2)
    ch = diff[diff.abs() >= 0.25]
    L += ["", "**Years where PL25 differs from O11 by ≥ 0.25 pt:** " + (", ".join(f"{d.year} {x:+.2f}" for d, x in ch.items()) or "none")]
    if "PL25-TS" not in res:
        L += ["", "PL25-TS not reported: VIX3M was unavailable (report-only variant; no staleness check)."]
    if "PL25-TS" in res:
        L += ["", f"PL25-TS (term structure, from the first VIX3M date) 2008–26 CAGR {_p(res['PL25-TS']['blocks']['2008-26'].get('cagr_pct'))} "
              f"vs PL25 {_p(res['PL25']['blocks']['2008-26'].get('cagr_pct'))} vs O11 {_p(res['O11']['blocks']['2008-26'].get('cagr_pct'))} (report only)."]
    for k in ("PL25",):
        L += ["", f"### Defense episodes with a pilot — {k} (2000–26)", "",
              "| Episode | Ended | Actions | Book | O11 | SPY | vs O11 |", "|---|---|---|---|---|---|---|"]
        for e in res[k]["episodes"]:
            if e["actions"] != "none":
                L.append(f"| {e['start']} | {e['end'] or 'open'} | {e['actions']} | {_p(e['book_pct'])} | {_p(e['o11_pct'])} | "
                         f"{_p(e['mkt_pct'])} | {e['vs_o11_pts']:+.2f} |")
        n_ep = len(res[k]["episodes"])
        n_pil = sum(e["pilots"] for e in res[k]["episodes"])
        n_stop = sum(e["stops"] for e in res[k]["episodes"])
        L.append(f"\n{n_ep} Defense episodes; {n_pil} pilots; {n_stop} stops. Sum of episode differences vs O11: "
                 f"{sum(e['vs_o11_pts'] for e in res[k]['episodes']):+.2f} pts.")
    hk = ["O11-R", "PL25-R", "PL20-R", "PL30-R", "PL25-P-R", "Market"]
    L += ["", "## 1990–99 (oos_lab translation)", "", "| | " + " | ".join(hk) + " |", "|---" * (len(hk) + 1) + "|",
          "| CAGR | " + " | ".join(_p(hr[k]["stats"].get("cagr_pct")) for k in hk) + " |",
          "| Max drawdown | " + " | ".join(_p(hr[k]["stats"].get("max_dd_pct")) for k in hk) + " |", "",
          "| Episode | Ended | Actions | Book | O11-R | Market | vs O11-R |", "|---|---|---|---|---|---|---|"]
    for e in hr["PL25-R"]["episodes"]:
        L.append(f"| {e['start']} | {e['end'] or 'open'} | {e['actions']} | {_p(e['book_pct'])} | {_p(e['o11_pct'])} | "
                 f"{_p(e['mkt_pct'])} | {e['vs_o11_pts']:+.2f} |")
    return "\n".join(L) + "\n"


def write_outputs(a: dict, h: dict, hf: dict, v: tuple, stamp: str, out_dir: Path = OUT_DIR, log_dir: Path = LOG_DIR) -> str:
    out_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    tl = out_dir / "trial_log.csv"
    rerun = tl.exists()
    md = render(a, h, hf, v, stamp, rerun)
    if rerun:
        (log_dir / f"rerun_{stamp}.md").write_text(md)
        pd.concat([pd.read_csv(tl), pd.DataFrame([{"date": stamp, "version": VERSION, "trials": 0,
                                                    "verdict": "re-run, report only"}])]).to_csv(tl, index=False)
        return md
    res, hr = a["res"], h["res"]
    pd.DataFrame({k: res[k]["nav"] for k in res}).round(4).to_csv(out_dir / "nav.csv")
    pd.DataFrame({k: res[k]["p"] for k in res if "p" in res[k]}).to_csv(out_dir / "exposure.csv")
    pd.DataFrame({k: hr[k]["nav"] for k in hr}).round(4).to_csv(out_dir / "nav_1990_99.csv")
    yrs = pd.DataFrame({k: res[k]["years"]["book"] for k in res})
    yrs["SPY"] = res["O11"]["years"]["spy"]
    yrs.round(2).to_csv(out_dir / "years.csv")
    ep = [{"window": "2000-26", "candidate": k, **e} for k in res if "episodes" in res[k] for e in res[k]["episodes"]]
    ep += [{"window": "1990-99", "candidate": k, **e} for k in hr if "episodes" in hr[k] for e in hr[k]["episodes"]]
    pd.DataFrame(ep).to_csv(out_dir / "episodes.csv", index=False)
    js = {"version": VERSION, "asof": stamp, "trial": TRIAL, "verdict": v[0], "fails": v[1],
          "fails_2000_26": a["fails"], "fails_1990_99": hf, "guards": {"2000-26": a["guard"], "1990-99": h["guard"]},
          "trials_after": TRIALS_BEFORE + 3,
          "summary": {k: {"raw": res[k]["raw"], "blocks": res[k]["blocks"], "bears": res[k]["bears"],
                          "down_years_beaten": res[k]["down_years_beaten"], "turnover": res[k]["turnover"]} for k in res},
          "holdout": {k: {**hr[k]["stats"], "cagr_raw": hr[k].get("cagr_raw")} for k in hr}}
    (out_dir / "summary.json").write_text(json.dumps(js, indent=1, default=str))
    (log_dir / f"{stamp}_report.md").write_text(md)
    (log_dir / "latest.md").write_text(md)
    pd.DataFrame([{"date": stamp, "version": VERSION, "trials": 3, "verdict": v[0]}]).to_csv(tl, index=False)
    return md                                                                 # trial log last


# ── data ────────────────────────────────────────────────────────────────────

def load_fred(series: str, get, key: str, pause: float = 10.0) -> pd.Series:
    """A FRED daily series via the API (key) or the keyless CSV; the key is scrubbed from every message."""
    if key:
        url = f"{FRED_API}?series_id={series}&observation_start=1986-01-01&file_type=json&api_key={key}"
        raw = oos.fetch_source(get, series, pause=pause, url=url, label=f"{FRED_API}?series_id={series} (key hidden)", secret=key)
        obs = json.loads(raw.decode("utf-8"))["observations"]
        return pd.Series(pd.to_numeric([o["value"] for o in obs], errors="coerce"),
                         index=pd.to_datetime([o["date"] for o in obs])).dropna()
    dg = pd.read_csv(io.BytesIO(oos.fetch_source(get, series, pause=pause, url=FRED_CSV + series)))
    dg.columns = [c.strip().upper() for c in dg.columns]
    dcol = [c for c in dg.columns if "DATE" in c][0]
    return pd.Series(pd.to_numeric(dg[series], errors="coerce").to_numpy(), index=pd.to_datetime(dg[dcol])).dropna()


def source_problems(ff3: pd.DataFrame, size: pd.DataFrame, dgs10: pd.Series, gold: pd.Series) -> list:
    """oos_lab.main's own source checks (coverage, spans, gold months contiguous and unique)."""
    probs = []
    ev = ff3.index[(ff3.index >= "1962-01-01") & (ff3.index <= oos.EVAL_END)]
    if ff3.index.min() > pd.Timestamp("1960-01-01") or ff3.index.max() < pd.Timestamp(oos.EVAL_END) or ff3.loc[ev].isna().any().any():
        probs.append("French factors do not cover 1962-99 cleanly")
    if size["Lo 30"].reindex(ev).isna().any():
        probs.append("French size portfolio has gaps in 1962-99")
    if dgs10.index.min() > pd.Timestamp("1962-01-31") or dgs10.index.max() < pd.Timestamp(oos.EVAL_END) - pd.Timedelta(days=5):
        probs.append("DGS10 does not cover 1962-99")
    need = pd.period_range("1971-07", "1999-12", freq="M")
    have = set(gold.index.to_period("M"))
    if any(m not in have for m in need) or gold.index.to_period("M").duplicated().any():
        probs.append("gold monthly series not contiguous 1971-07 to 1999-12")
    return probs


def max_gap(s: pd.Series, cal: pd.DatetimeIndex) -> int:
    have = s.reindex(cal).notna().to_numpy()
    run_, worst = 0, 0
    for x in have:
        run_ = 0 if x else run_ + 1
        worst = max(worst, run_)
    return worst


def check_inputs(closes: dict, cal: pd.DatetimeIndex, held: list, vix: pd.Series, baa: pd.Series,
                 h_cal: Optional[pd.DatetimeIndex] = None) -> list:
    bad = []
    if len(vix):
        vb = int(((cal > vix.index.max()) & (cal <= cal[-1])).sum())
        if vb > END_TOL:
            bad.append(f"VIX history ends {vix.index.max().date()}, {vb} sessions before SPY")
    else:
        bad.append("VIX history empty")
    for t in sorted({"SPY", "QQQ", VIX, *ol.CREDIT_PAIR, *held}):
        s = closes.get(t)
        if s is None or not len(s):
            bad.append(f"{t} missing"); continue
        e = hl._norm(s).index.max()
        behind = int(((cal > e) & (cal <= cal[-1])).sum())
        if behind > END_TOL:
            bad.append(f"{t} ends {e.date()}, {behind} sessions before SPY")
    for name, c in (("2000-26", cal[cal >= pd.Timestamp(ol.EVAL_START)]),
                    ("1990-99", h_cal[(h_cal >= pd.Timestamp(H_START)) & (h_cal <= pd.Timestamp(H_END))] if h_cal is not None else None)):
        if c is None or not len(c):
            continue
        cov = float(vix.reindex(c).notna().mean())
        if cov < VIX_COVER:
            bad.append(f"VIX present on {cov:.3f} of {name} sessions (needs {VIX_COVER})")
        gp = max_gap(baa, c)
        if gp > MAX_GAP:
            bad.append(f"{BAA} missing {gp} sessions in a row in {name} (max {MAX_GAP})")
    behind = int(((cal > baa.index.max()) & (cal <= cal[-1])).sum()) if len(baa) else 10 ** 6
    if behind > END_TOL + 1:
        bad.append(f"{BAA} ends {baa.index.max().date() if len(baa) else '—'}, {behind} sessions before SPY")
    return bad


def main(fetch: Optional[Callable] = None, get=None, balanced: Optional[dict] = None, pause: float = 10.0,
         fred_key: Optional[str] = None, out_dir: Path = OUT_DIR, log_dir: Path = LOG_DIR) -> int:
    import os
    stamp = date.today().isoformat()
    yf = fetch or hl.yf_fetch
    tickers = sorted(set(hl.all_tickers()) | set(ol.EXTRA_TICKERS) | {VIX})
    closes = yf(tickers, start=ol.HISTORY_START)
    missing = [t for t in tickers if t not in closes]
    print(f"[pilot_lab] {VERSION}: {len(closes)} of {len(tickers)} tickers; missing: {missing}")
    if missing:
        print("[pilot_lab] DATA FAILURE: an input did not download; nothing written, no trial spent. Re-run.")
        return 1
    try:
        vlong = yf([VIX], start="1989-06-01").get(VIX)
    except Exception as e:
        print(f"[pilot_lab] DATA FAILURE: VIX history ({type(e).__name__}); nothing written, no trial spent.")
        return 1
    try:                                                     # report-only variant: never blocks the trial
        extra = yf([VIX3M], start=ol.HISTORY_START)
    except Exception as e:
        print(f"[pilot_lab] VIX3M unavailable ({type(e).__name__}); PL25-TS not reported")
        extra = {}
    if vlong is None or not len(vlong):
        print("[pilot_lab] DATA FAILURE: VIX history from 1990 did not download; nothing written, no trial spent.")
        return 1
    fk = os.environ.get("FRED_API_KEY", "").strip() if fred_key is None else fred_key
    g = get or oos.http_get
    try:
        baa = load_fred(BAA, g, fk, pause)
        d = None
        ff3, size, dgs10, gold = oos.load_all(g, pause, fk)
        probs = source_problems(ff3, size, dgs10, gold)
        d = oos.build(ff3, size, dgs10, gold)
        probs += oos.check_returns(d)
        if probs:
            raise oos.DataFailure("; ".join(probs))
    except Exception as e:
        print(f"[pilot_lab] DATA FAILURE: {type(e).__name__}: {oos._scrub(str(e), fk)}; nothing written, no trial spent.")
        return 1
    data = ol.build_data(closes)
    if balanced is None:
        import regime_classifier as rc
        balanced = {k: float(v) for k, v in rc.target_weights(hl.REGIME, gate=False).items()}
    vix_all = hl._norm(vlong)
    bad = check_inputs(closes, data["cal"], cl.held_tickers(balanced), vix_all, baa, d["cal"])
    if bad:
        print("[pilot_lab] DATA FAILURE: " + "; ".join(bad) + ". Nothing written, no trial spent.")
        return 1
    data["vix"] = vix_all.reindex(data["cal"].union(vix_all.index)).ffill(limit=3).reindex(data["cal"])
    data["baa"] = lag1(baa, data["cal"])
    v3 = extra.get(VIX3M) if isinstance(extra, dict) else None
    data["vix3m"] = hl._norm(v3).reindex(data["cal"]).ffill(limit=3) if v3 is not None and len(v3) else None
    try:
        h = holdout(d, vix_all, baa)
    except oos.DataFailure as e:
        print(f"[pilot_lab] DATA FAILURE (1990-99): {e}; nothing written, no trial spent.")
        return 1
    if not h["guard"]["ok"]:
        print(f"[pilot_lab] GUARD FAILED (1990-99) {h['guard']}; nothing written, no trial spent.")
        return 1
    a = analyse(data, balanced)
    if not a["guard"]["ok"]:
        print(f"[pilot_lab] GUARD FAILED (2000-26) {a['guard']}; nothing written, no trial spent.")
        return 1
    hf = hold_fails(h)
    v = verdict(a["fails"], hf)
    print(write_outputs(a, h, hf, v, stamp, out_dir, log_dir))
    return 0


# ── selftest ────────────────────────────────────────────────────────────────

def _episode(n_pre=30, down=None, up=None, tail=None, vix=None, baa=None):
    """A hand-built Defense episode: states DEF on the down/up/tail segment."""
    down = down if down is not None else list(np.linspace(100, 80, 20))
    up = up if up is not None else list(np.linspace(80, 96, 40))
    tail = tail if tail is not None else [96.0] * 10
    seg = down + up + tail
    spy = np.array([100.0] * n_pre + seg)
    ix = pd.bdate_range("2010-01-04", periods=len(spy))
    st = pd.Series(["OFF"] * n_pre + ["DEF"] * len(seg), index=ix, dtype=object)
    st.iloc[-3:] = "BAL"
    if vix is None:
        vix = np.r_[np.full(n_pre, 15.0), np.linspace(15, 45, len(down)), np.linspace(45, 18, len(up)), np.full(len(tail), 17.0)]
    if baa is None:
        baa = np.r_[np.full(n_pre, 2.0), np.linspace(2.0, 3.5, len(down)), np.linspace(3.5, 2.6, len(up)), np.full(len(tail), 2.5)]
    return st, pd.Series(spy, index=ix), pd.Series(vix, index=ix), pd.Series(baa, index=ix)


def selftest() -> dict:
    import contextlib, tempfile
    f = []
    # 1. pilot off -> p == 0 everywhere and no actions
    st, spy, vix, baa = _episode()
    p0, e0 = pilot_path(st, spy, vix, baa, None)
    if (p0 != 0).any() or any(e["actions"] for e in e0):
        f.append("pilot off must give p == 0 with no actions")
    # 2. a V: the pilot comes after 3 qualifying closes, then the credit add; p falls to 0 when Defense ends
    p, ev = pilot_path(st, spy, vix, baa)
    acts = [k for _, k in ev[0]["actions"]]
    if acts[:2] != ["pilot", "add"]:
        f.append(f"V: pilot then add expected, got {acts}")
    else:
        dp = pd.Timestamp(ev[0]["actions"][0][0])
        i = spy.index.get_loc(dp)
        v20 = vix.rolling(VIX_AVG).mean()
        a0 = spy.index.get_loc(pd.Timestamp(ev[0]["start"]))
        for j in (i - 2, i - 1, i):
            pk = vix.iloc[a0:j + 1].max()
            if not (vix.iloc[j] <= 0.75 * pk + 1e-12 and vix.iloc[j] < v20.iloc[j]):
                f.append("the pilot needs VIX <= 75% of the episode peak and below its 20-day on 3 closes")
                break
        if p.loc[dp] != PILOT or p.iloc[i - 1] != 0:
            f.append("p becomes 0.25 on the pilot close, not before")
        da = pd.Timestamp(ev[0]["actions"][1][0])
        if p.loc[da] != FULL or da <= dp:
            f.append("the add comes after the pilot and sets p = 0.50")
        ia = spy.index.get_loc(da)
        widen = baa.iloc[a0:ia + 1].max() - baa.iloc[a0]
        if not (widen >= 0.10 and baa.iloc[ia] <= baa.iloc[a0:ia + 1].max() - 0.2 * widen + 1e-12
                and baa.iloc[ia] < baa.rolling(CREDIT_AVG).mean().iloc[ia]):
            f.append("the add needs widening >= 0.10, 20% retraced and BAA below its 20-day")
    if (p[st != "DEF"] != 0).any():
        f.append("p must be 0 outside Defense")
    # 3. stop at a new episode low, one re-arm, never a third pilot
    down = list(np.linspace(100, 80, 20))
    w = list(np.linspace(80, 88, 20)) + list(np.linspace(88, 78, 10)) + list(np.linspace(78, 86, 25)) + \
        list(np.linspace(86, 75, 10)) + list(np.linspace(75, 84, 25))
    vx = np.r_[np.full(30, 15.0), np.linspace(15, 45, 20), np.linspace(45, 20, 20), np.linspace(20, 40, 10),
               np.linspace(40, 20, 25), np.linspace(20, 42, 10), np.linspace(42, 20, 25), np.full(10, 19.0)]
    st3, spy3, vix3, baa3 = _episode(down=down, up=w, tail=[84.0] * 10, vix=vx,
                                     baa=np.full(30 + 20 + len(w) + 10, 2.0))
    p3, e3 = pilot_path(st3, spy3, vix3, baa3)
    a3 = [k for _, k in e3[0]["actions"]]
    if a3.count("pilot") > MAX_PILOTS or "stop" not in a3:
        f.append(f"stop and re-arm: at most {MAX_PILOTS} pilots, and a new low stops it ({a3})")
    for dd, k in e3[0]["actions"]:
        i = spy3.index.get_loc(pd.Timestamp(dd))
        if k == "stop":
            a0 = spy3.index.get_loc(pd.Timestamp(e3[0]["start"]))
            if not spy3.iloc[i] < spy3.iloc[a0:i].min() or p3.iloc[i] != 0:
                f.append("a stop happens on a close below the prior episode low and sets p = 0")
    if "add" in a3:
        f.append("no add without credit widening (flat BAA)")
    # 4. no look-ahead: changing the future never changes the past
    spy4 = spy.copy(); spy4.iloc[-12:] *= 0.5
    vix4 = vix.copy(); vix4.iloc[-12:] *= 3
    p4, _ = pilot_path(st, spy4, vix4, baa)
    if not p4.iloc[:-12].equals(p.iloc[:-12]):
        f.append("look-ahead: p before the change must not move")
    # 5. lag1: the value for d is the previous session's
    cal = pd.bdate_range("2020-01-01", periods=10)
    lb = lag1(pd.Series(np.arange(10.0), index=cal), cal)
    if not (np.isnan(lb.iloc[0]) and lb.iloc[5] == 4.0):
        f.append("lag1 must shift one session")
    # 6. blend and weights
    bl = blend({"SGOV": 60.0, "GLD": 20.0, "TLT": 20.0}, {"QQQ": 50.0, "SPY": 50.0}, 0.25)
    if abs(sum(bl.values()) - 100) > 1e-9 or abs(bl["SGOV"] - 45) > 1e-9 or abs(bl["QQQ"] - 12.5) > 1e-9:
        f.append(f"blend: 75/25 of Defense/Offense ({bl})")
    # 6b. the book follows state AND p with the one-session lag
    ix6 = pd.bdate_range("2020-01-01", periods=6)
    st6 = pd.Series(["DEF"] * 6, index=ix6, dtype=object)
    p6 = pd.Series([0, 0, 0.25, 0.25, 0.5, 0.5], index=ix6, dtype=float)
    cand = ol.CANDIDATES["O11"]
    w6 = weights_fn(st6, p6, cand, {"SGOV": 100.0})
    if w6(ix6[2]) != dict(ol.DEFENSE) or abs(w6(ix6[3]).get("QQQ", 0) - 12.5) > 1e-9 or abs(w6(ix6[5]).get("QQQ", 0) - 25.0) > 1e-9:
        f.append("weights: p set at d is held from d+1 (one-session lag)")
    # 6c. credit must widen at least 0.10 pt before an add is possible
    bsm = np.r_[np.full(30, 2.0), np.linspace(2.0, 2.08, 20), np.linspace(2.08, 1.9, 50)]
    st7, spy7, vix7, _b = _episode()
    _p7, e7 = pilot_path(st7, spy7, vix7, pd.Series(bsm, index=st7.index))
    if any(k == "add" for _, k in e7[0]["actions"]) or not any(k == "pilot" for _, k in e7[0]["actions"]):
        f.append("no add when credit widened less than 0.10 pt (the pilot still happens)")
    # 7. term-structure variant: needs >= 3 backwardation closes in the episode, then 3 closes < 0.95
    v3 = pd.Series(np.r_[np.full(30, 18.0), np.full(20, 30.0), np.full(len(st) - 50, 25.0)], index=st.index)
    pt, et = pilot_path(st, spy, vix, baa, vix3m=v3)
    if not (et and any(k == "pilot" for _, k in et[0]["actions"])):
        f.append("TS: backwardation followed by 3 closes < 0.95 must pilot")
    else:
        dp = pd.Timestamp([d_ for d_, k in et[0]["actions"] if k == "pilot"][0])
        i = st.index.get_loc(dp)
        r_ = (vix / v3).iloc[i - 2:i + 1]
        if not (r_ < TS_LOW).all():
            f.append("TS pilot needs 3 closes with VIX/VIX3M < 0.95")
    v3b = pd.Series(np.r_[np.full(30, 18.0), np.full(len(st) - 30, 60.0)], index=st.index)
    _p, eb = pilot_path(st, spy, vix, baa, vix3m=v3b)
    if eb and any(k == "pilot" for _, k in eb[0]["actions"]):
        f.append("TS: no pilot without 3 backwardation closes in the episode")
    # 7a. TS: after a stop, a re-armed pilot needs fresh backwardation closes
    r3 = pd.Series(1.0, index=st3.index)
    a0 = st3.index.get_loc(pd.Timestamp(e3[0]["start"]))
    r3.iloc[a0 + 1:a0 + 11] = 1.2
    r3.iloc[a0 + 11:] = 0.8
    _pt3, et3 = pilot_path(st3, spy3, vix3, baa3, vix3m=vix3 / r3)
    a_t = [k for _, k in et3[0]["actions"]]
    if a_t.count("pilot") != 1 or "stop" not in a_t:
        f.append(f"TS: the backwardation count resets after a stop (one pilot, then a stop, no re-arm): {a_t}")
    # 7b. an episode that began before the first VIX date takes no pilot
    pf, ef = pilot_path(st, spy, vix, baa, first="2011-01-03")
    if (pf != 0).any():
        f.append("an episode open before the first VIX date must take no pilot")
    # 7c. source checks: a missing gold month is caught
    ff3s, sz, dg, gd = oos._fixture()
    if source_problems(ff3s, sz, dg, gd) or not source_problems(ff3s, sz, dg, gd.drop(gd.index[200])):
        f.append("source_problems: clean fixture passes; a missing gold month fails")
    # 8. full machinery on synthetic data: guard, analyse, holdout, writer, re-run
    try:
        closes = cl._syn()
        data = ol.build_data(closes)
        cal = data["cal"]
        data["vix"] = hl._norm(closes[VIX]).reindex(cal)
        rng = np.random.default_rng(3)
        bser = pd.Series(2.0 + np.cumsum(rng.normal(0, 0.02, len(cal))), index=cal).clip(lower=0.5)
        data["baa"] = lag1(bser, cal)
        data["vix3m"] = data["vix"] * 1.05
        balanced = {"SGOV": 40.0, "TLT": 30.0, "GLD": 30.0}
        a = analyse(data, balanced)
        if not a["guard"]["ok"]:
            f.append(f"analyse guard on synthetic data: {a['guard']}")
        ff3, size, dgs10, gold = oos._fixture()
        d = oos.build(ff3, size, dgs10, gold)
        hv = pd.Series(15 * np.exp(np.cumsum(rng.normal(0, 0.05, len(d["cal"])))), index=d["cal"])
        hv = hv[hv.index >= "1990-01-02"].clip(10, 80)
        hb = pd.Series(1.5 + np.cumsum(rng.normal(0, 0.02, len(d["cal"]))), index=d["cal"])
        hb = hb[hb.index >= "1986-01-02"]
        h = holdout(d, hv, hb)
        if not h["guard"]["ok"]:
            f.append(f"holdout guard on the oos fixture: {h['guard']}")
        g_ = globals()
        _pp = g_["pilot_path"]
        try:                                                  # a machine that leaks exposure with the pilot off
            def leaky(st_, *a_, **k_):
                p_, e_ = _pp(st_, *a_, **k_)
                return (p_ + 0.25 * (st_ == "DEF")).astype(float), e_
            g_["pilot_path"] = leaky
            if holdout(d, hv, hb)["guard"]["ok"] or analyse(data, balanced)["guard"]["ok"]:
                f.append("guards must catch exposure with the pilot off (both windows)")
        finally:
            g_["pilot_path"] = _pp
        if a["guard"]["ok"] and h["guard"]["ok"]:
            hf = hold_fails(h)
            v = verdict(a["fails"], hf)
            tmp = Path(tempfile.mkdtemp())
            with contextlib.redirect_stdout(io.StringIO()):
                md = write_outputs(a, h, hf, v, "T", tmp / "d", tmp / "l")
            need = {"nav.csv", "exposure.csv", "nav_1990_99.csv", "years.csv", "episodes.csv", "summary.json", "trial_log.csv"}
            if not need <= {q.name for q in (tmp / "d").iterdir()} or "Verdict" not in md or "1990–99" not in md:
                f.append("writer: outputs or report sections incomplete")
            before = (tmp / "d" / "summary.json").read_bytes()
            with contextlib.redirect_stdout(io.StringIO()):
                write_outputs(a, h, hf, v, "T2", tmp / "d", tmp / "l")
            if (tmp / "d" / "summary.json").read_bytes() != before or not (tmp / "l" / "rerun_T2.md").exists():
                f.append("a re-run writes only a re-run report")
    except Exception as e:
        import traceback
        f.append(f"machinery crashed: {type(e).__name__}: {e} {traceback.format_exc()[-500:]}")
    # 9. bars and verdict
    base = {"raw": {"full": {"cagr_pct": 9.0, "max_dd_pct": -19.0}}, "blocks": {"2000-07": {"cagr_pct": 3.0}, "2008-26": {"cagr_pct": 12.0}},
            "bears": {"2000-02": 4.0, "2008": 2.0, "2022": -10.0}, "down_years_beaten": 6, "down_years": 6, "episodes": []}
    good = json.loads(json.dumps(base))
    good["raw"]["full"] = {"cagr_pct": 9.25, "max_dd_pct": -19.99}
    good["bears"] = {"2000-02": 2.0, "2008": 0.0, "2022": -12.0}
    good["episodes"] = [{"vs_o11_pts": -3.0}]
    if bar(good, base):
        f.append(f"bar edges must pass ({bar(good, base)})")
    for mut, code in (((("raw", "full", "cagr_pct"), 9.2499), "1:"), ((("blocks", "2000-07", "cagr_pct"), 2.999), "2:"),
                      ((("blocks", "2008-26", "cagr_pct"), 11.999), "2:"), ((("raw", "full", "max_dd_pct"), -20.0), "4:")):
        c = json.loads(json.dumps(good)); c[mut[0][0]][mut[0][1]][mut[0][2]] = mut[1]
        if not any(w.startswith(code) for w in bar(c, base)):
            f.append(f"bar {code} edge ({mut})")
    c = json.loads(json.dumps(good)); base2 = json.loads(json.dumps(base)); base2["raw"]["full"]["max_dd_pct"] = -15.0
    c["raw"]["full"]["cagr_pct"] = 9.3
    c["raw"]["full"]["max_dd_pct"] = -16.01
    if not any(w.startswith("4:") for w in bar(c, base2)):
        f.append("bar 4: no more than 1.0 pt deeper than O11")
    c = json.loads(json.dumps(good)); c["bears"]["2022"] = -12.01
    if not any(w.startswith("5:") for w in bar(c, base)):
        f.append("bar 5 edge")
    c = json.loads(json.dumps(good)); c["down_years_beaten"] = 5
    if not any(w.startswith("6:") for w in bar(c, base)):
        f.append("bar 6")
    c = json.loads(json.dumps(good)); c["episodes"] = [{"vs_o11_pts": -3.01}]
    if not any(w.startswith("7:") for w in bar(c, base)):
        f.append("bar 7 edge")
    if bar(c, base, full_only=True):
        f.append("neighbours: bars 1, 2, 4 only")
    hh = {"res": {"O11-R": {"cagr_raw": 12.004}, "PL25-R": {"cagr_raw": 11.904, "episodes": []},
                  "PL20-R": {"cagr_raw": 11.900, "episodes": []}, "PL30-R": {"cagr_raw": 12.0, "episodes": []}}}
    hf_ = hold_fails(hh)
    if hf_["PL25-R"] or not hf_["PL20-R"]:
        f.append(f"bar 3 must use unrounded CAGRs: 11.900 vs 12.004 - 0.10 fails ({hf_})")
    c = json.loads(json.dumps(good)); c["episodes"] = [{"vs_o11_pts": -3.0, "vs_o11_raw": -3.004}]
    if not any(w.startswith("7:") for w in bar(c, base)):
        f.append("bar 7 must use the unrounded episode difference")
    hh["res"]["PL25-R"]["episodes"] = [{"vs_o11_pts": -3.0, "vs_o11_raw": -3.004}]
    if not any(w.startswith("7:") for w in hold_fails(hh)["PL25-R"]):
        f.append("1990-99 bar 7 must use the unrounded episode difference")
    nv = pd.Series([100.0, 100.0, 103.0049], index=pd.to_datetime(["2000-03-23", "2000-03-24", "2002-10-09"]))
    if abs(window_raw(nv, *BEAR_WINDOW) - 3.0049) > 1e-9:
        f.append("bar 5 window must be unrounded")
    if verdict({"PL25": [], "PL20": [], "PL30": []}, {"PL25-R": [], "PL20-R": ["x"], "PL30-R": []})[0] != "PASS (robust)":
        f.append("verdict: neighbours are judged on bars 1, 2, 4 (the 1990-99 neighbour rows are reported)")
    if not verdict({"PL25": [], "PL20": ["x"], "PL30": []}, {"PL25-R": [], "PL20-R": [], "PL30-R": []})[0].startswith("PASS (fragile)"):
        f.append("verdict: a neighbour failing = fragile")
    if verdict({"PL25": [], "PL20": [], "PL30": []}, {"PL25-R": ["3"], "PL20-R": [], "PL30-R": []})[0] != "FAIL":
        f.append("verdict: a decision 1990-99 fail = FAIL")
    # 10. main stops with nothing written on a missing ticker or a FRED failure; check_inputs catches gaps
    try:
        tmp = Path(tempfile.mkdtemp())
        closes = cl._syn()
        part = {k: v_ for k, v_ in closes.items() if k != "QQQ"}

        def yf_ok(t, start=None):
            return {k: closes[k] for k in t if k in closes} if t != [VIX3M] else {}

        def bad_get(url):
            raise OSError("offline")
        with contextlib.redirect_stdout(io.StringIO()):
            rc1 = main(fetch=lambda t, start=None: {k: part[k] for k in t if k in part}, balanced={"SGOV": 100.0},
                       out_dir=tmp / "d", log_dir=tmp / "l")
            rc2 = main(fetch=yf_ok, get=bad_get, balanced={"SGOV": 100.0}, pause=0.0, fred_key="", out_dir=tmp / "d", log_dir=tmp / "l")
        if rc1 != 1 or rc2 != 1 or (tmp / "d").exists():
            f.append(f"main: a missing ticker / a FRED failure must stop with nothing written ({rc1}, {rc2})")
        cal = ol.build_data(closes)["cal"]
        vv = hl._norm(closes[VIX])
        bb = pd.Series(2.0, index=cal)
        if check_inputs(closes, cal, ["GLD"], vv, bb):
            f.append(f"check_inputs: clean inputs pass ({check_inputs(closes, cal, ['GLD'], vv, bb)})")
        bg = bb.drop(cal[1000:1006])
        if not any("missing 6" in x for x in check_inputs(closes, cal, ["GLD"], vv, bg)):
            f.append("check_inputs: a 6-session BAA10Y gap must stop the run")
        if not any("VIX history ends" in x for x in check_inputs(closes, cal, ["GLD"], vv.iloc[:-6], bb)):
            f.append("check_inputs: the VIX series used must end within 3 sessions of SPY")
        vthin = vv.drop(vv.index[vv.index >= pd.Timestamp(ol.EVAL_START)][::50])
        if not any("VIX present" in x for x in check_inputs(closes, cal, ["GLD"], vthin, bb)):
            f.append("check_inputs: VIX coverage under 99% must stop the run")
    except Exception as e:
        f.append(f"main checks crashed: {type(e).__name__}: {e}")
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        res_ = selftest()
        print(json.dumps(res_, indent=2))
        sys.exit(0 if res_["ok"] else 1)
    sys.exit(main())
