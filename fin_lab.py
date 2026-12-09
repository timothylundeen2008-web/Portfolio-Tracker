"""
fin_lab.py  (v1.0.3 — 2026-12-09)
───────────────────────────────
LONG-TERM book only. Pre-registered in claude/fin_lab_2026-12-08.md before any run on prices.
Matt, 2026-12-08: "I am very interested in holding brk.b, jpmorgan, visa, and amex to the model book ...
yes, test. thinking brk.b on average is better than sgov... but run the tests."

O11's switching rules are NOT changed (states, signals, credit gate, fast exit, cooldown, one-session lag,
5 bp costs). Only what a state holds changes. Balanced = fixed C3 (live since trial 51).

  B0  live O11: Offense 50 QQQ / 50 SPY; Defense 60 SGOV / 20 GLD / 20 TLT    (must reproduce offense_lab O11)
  K1  Defense 40 SGOV / 20 BRK.B / 20 GLD / 20 TLT                              (trial 55)
  K2  Offense 40 QQQ / 40 SPY / 20 F4 (5% each BRK.B, JPM, V, AXP)              (trial 56)
  F4 before V's first return: V's share split equally across the other three.
  Neighbours, only if the decision candidate meets every bar: K1 BRK.B 10 / 30 (SGOV 50 / 30);
  K2 F4 10 / 30 (45/45 and 35/35 QQQ/SPY).

BARS vs B0: (1) full CAGR >= B0 + 0.30; (2) 2005-15 CAGR >= B0 (anti-hindsight); (3) 2016-26 CAGR >= B0 - 0.10;
(4) max DD no deeper than B0 by > 1.0 pt; (5) 2008, 2020, 2022 each no worse than B0 by > 2.0 pts.
PASS (robust) if both neighbours meet 1-4; PASS (fragile) otherwise (not adopted). FAIL is final.
Any data failure aborts with nothing written (no trial spent).

v1.0.1 (independent review, before any run): the Defense-spell table labels each day by the state whose
weights EARNED it (was one session early); a second dispatch never overwrites the first run's verdicts (it writes
a separate re-run report only: a FAIL is final); every required input (not just the four stocks) must reach
SPY's last session within the 3-session fill limit; the gap guard counts missing PRICES (a 3-session gap is
tolerated, as written); bars compare unrounded CAGR and drawdown. No rule, book or bar changed.

v1.0.2 (2026-12-09; the first real run stopped on this check, nothing written, no trial spent): the coverage
check covered EVERY held sleeve, so Balanced sleeves that did not exist yet in 2000-06 (GLD/SLV before 2000-08,
SCHP before 2000-06, PDBC before 2006) aborted it, although they earn 0% identically in every book (offense_lab's
convention; B0 still reproduced O11 exactly). The check now covers only what this lab ADDS: on every day a
candidate holds BRK-B, JPM, V or AXP, that stock has a return (the same separation g_lab v1.0.2 made).
v1.0.3 (2026-12-09, independent review of v1.0.2): every one of the downloaded tickers must arrive (after
yf_fetch's one retry), or the run stops with nothing written. A dropped Balanced sleeve would otherwise
splice to its stand-in or earn 0% silently, in B0 and the candidates alike, so neither guard could see it.
No candidate, bar, window or rule changed.

Run:  python fin_lab.py            (Actions)
      python fin_lab.py --selftest (offline)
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

VERSION = "1.0.3"
OUT_DIR, LOG_DIR = Path("data/fin_lab"), Path("logs/fin_lab")
TRIALS_BEFORE = 54
TRIALS = {"K1": 55, "K2": 56}
STOCKS = ("BRK-B", "JPM", "V", "AXP")
LATE_OK = {"V": "2008-06-30"}                   # the only one allowed to start after EVAL_START
MAX_HOLE = 3
END_TOL = MAX_HOLE                               # review m2: no stall longer than the fill can carry
REQUIRED = ("SPY", "QQQ", "^IRX", "GLD", "TLT")  # plus the credit pair and the four stocks
D0 = {"SGOV": 60.0, "GLD": 20.0, "TLT": 20.0}
BAR = {"full_gain": 0.30, "h1_tol": 0.0, "h2_tol": 0.10, "dd_tol": 1.0, "year_tol": 2.0}
BAR_YEARS = (2008, 2020, 2022)


def defense_k1(brk: float) -> dict:
    return {"SGOV": 60.0 - brk, "BRK-B": brk, "GLD": 20.0, "TLT": 20.0}


def offense_k2(f4: float) -> dict:
    side = (100.0 - f4) / 2
    return {"QQQ": side, "SPY": side, "F4": f4}


CANDIDATES = {
    "K1": {"label": "Defense 40 SGOV / 20 BRK.B / 20 GLD / 20 TLT", "defense": defense_k1(20.0), "offense": None,
           "neighbours": {"BRK.B 10%": {"defense": defense_k1(10.0), "offense": None},
                          "BRK.B 30%": {"defense": defense_k1(30.0), "offense": None}}},
    "K2": {"label": "Offense 40 QQQ / 40 SPY / 20 BRK.B+JPM+V+AXP (5% each)", "defense": D0, "offense": offense_k2(20.0),
           "neighbours": {"F4 10%": {"defense": D0, "offense": offense_k2(10.0)},
                          "F4 30%": {"defense": D0, "offense": offense_k2(30.0)}}},
}
BASE = {"defense": D0, "offense": None}


# ── data ────────────────────────────────────────────────────────────────────

def stock_returns(closes: dict, cal: pd.DatetimeIndex, fill: bool = True) -> pd.DataFrame:
    """Daily total returns on the SPY calendar; NaN before a stock's first bar. fill=True carries a price over a
    gap of up to MAX_HOLE sessions (0% that day, the move booked when it returns), as offense_lab treats its own
    levels; fill=False leaves every missing day NaN (the guard's view)."""
    out = {}
    for t in STOCKS:
        s = closes.get(t)
        if s is None or not len(s):
            out[t] = pd.Series(np.nan, index=cal)
            continue
        lv = hl._norm(s).reindex(cal)
        if fill:
            lv = lv.ffill(limit=MAX_HOLE)
        out[t] = lv / lv.shift(1) - 1
    return pd.DataFrame(out, index=cal)


def _max_hole(r: pd.Series, start, end) -> int:
    """Longest run of missing PRICES between the first price (or start) and end (review m1)."""
    first = r.first_valid_index()
    if first is None:
        return 10 ** 6
    w = r[(r.index >= max(first, pd.Timestamp(start))) & (r.index <= pd.Timestamp(end))]
    run = best = 0
    for v in w.isna().tolist():
        run = run + 1 if v else 0
        best = max(best, run)
    return best


def check_stocks(closes: dict, cal: pd.DatetimeIndex) -> list:
    """Guards from the pre-registration. Empty list = OK."""
    bad = []
    end = cal[-1]
    for t in STOCKS:
        s = closes.get(t)
        if s is None or not len(s):
            bad.append(f"{t}: no prices")
            continue
        s = hl._norm(s)
        latest_start = LATE_OK.get(t, ol.EVAL_START)
        if s.index[0] > pd.Timestamp(latest_start) - (pd.Timedelta(days=1) if t not in LATE_OK else pd.Timedelta(0)):
            bad.append(f"{t}: first price {s.index[0].date()} is after {latest_start}")
        lag = int(((cal > s.index[-1]) & (cal <= end)).sum())
        if lag > END_TOL:
            bad.append(f"{t}: ends {s.index[-1].date()}, {lag} sessions before SPY")
        lv = s.reindex(cal)
        h = _max_hole(lv, ol.EVAL_START, cal[cal <= s.index[-1]][-1] if (cal <= s.index[-1]).any() else end)
        if h > MAX_HOLE:
            bad.append(f"{t}: a gap of {h} sessions inside the window")
    for t in (*REQUIRED, *ol.CREDIT_PAIR):           # review m2: every input reaches SPY's last session
        s = closes.get(t)
        if s is None or not len(s):
            continue                                  # missing inputs are caught by main's required check
        last = hl._norm(s).index[-1]
        lag = int(((cal > last) & (cal <= end)).sum())
        if lag > END_TOL:
            bad.append(f"{t}: ends {last.date()}, {lag} sessions before SPY")
    return bad


# ── weights ─────────────────────────────────────────────────────────────────

def f4_weights(total: float, d, first_ret: dict) -> dict:
    """The F4 sleeve at d: equal weights over the four stocks whose returns exist by d."""
    live = [t for t in STOCKS if first_ret.get(t) is not None and first_ret[t] <= d]
    if not live:
        return {"SGOV": total}
    each = total / len(live)
    return {t: each for t in live}


def expand(book: dict, d, first_ret: dict) -> dict:
    w = {}
    for k, v in book.items():
        parts = f4_weights(v, d, first_ret) if k == "F4" else {k: v}
        for kk, vv in parts.items():
            w[kk] = w.get(kk, 0.0) + vv
    return w


def weights_fn(st: pd.Series, cand: dict, balanced: dict, first_ret: dict, lag: int = ol.LAG) -> Callable:
    """O11's state as seen `lag` sessions before d decides the book held from d (as offense_lab)."""
    s_l = st.shift(lag)
    s_l.iloc[:lag] = st.iloc[0]
    sm = s_l.to_dict()
    off = cand.get("offense") or ol.OFFENSE_1X

    def w(d):
        s = sm[d]
        if s == "OFF":
            return expand(off, d, first_ret)
        if s == "DEF":
            return expand(cand["defense"], d, first_ret)
        return dict(balanced)
    return w


def stock_coverage(weights: pd.Series, rets: pd.DataFrame) -> tuple:
    """Days on which a held added stock had no return: weights set at d-1 earn d's return (hl.simulate)."""
    bad, first = 0, None
    idx = weights.index
    for i in range(1, len(idx)):
        held = weights.iloc[i - 1]
        for t in STOCKS:
            if held.get(t, 0.0) > 0:
                x = rets.at[idx[i], t] if t in rets.columns else np.nan
                if x != x:
                    bad += 1
                    first = first or (idx[i].date(), t)
    return bad, first


def run(data: dict, cand: dict, balanced: dict) -> dict:
    rets = data["rets"]
    st = ol.states_fast(data["levels"], rets, credit=True)
    first_ret = {t: rets[t].first_valid_index() for t in STOCKS if t in rets}
    days = data["cal"][data["cal"] >= pd.Timestamp(ol.EVAL_START) - pd.Timedelta(days=10)]
    sim = hl.simulate(days, rets, weights_fn(st, cand, balanced, first_ret), None, breaker=False,
                      cost_bps=ol.COST_BPS)
    bad, first = stock_coverage(sim["w"], rets)
    return {"nav": sim["nav"], "states": st, "weights": sim["w"], "coverage": sim["coverage"],
            "stock_gaps": bad, "stock_gap_first": first}


# ── judging ─────────────────────────────────────────────────────────────────

def year_ret(nav: pd.Series, y: int) -> Optional[float]:
    yr = ol.year_returns(nav)
    s = yr[yr.index.year == y]
    return round(float(s.iloc[0]), 2) if len(s) else None


def _raw(nav: pd.Series, start, end=None) -> dict:
    """Unrounded CAGR and max drawdown, the same windows and base as ol.window_stats (review m3)."""
    s = nav[nav.index >= pd.Timestamp(start)]
    if end is not None:
        s = s[s.index <= pd.Timestamp(end)]
    if len(s) < 2:
        return {}
    s = s / s.iloc[0]
    yrs = (s.index[-1] - s.index[0]).days / 365.25
    return {"cagr_pct": (s.iloc[-1] ** (1 / yrs) - 1) * 100 if yrs >= 1 else None,
            "max_dd_pct": float((s / s.cummax() - 1).min()) * 100}


def summarise(nav: pd.Series) -> dict:
    raw = {"full": _raw(nav, ol.EVAL_START)}
    for k, a, b in ol.HALVES:
        raw[k] = _raw(nav, a, b)
    yr = ol.year_returns(nav)
    years_raw = {y: (float(yr[yr.index.year == y].iloc[0]) if (yr.index.year == y).any() else None) for y in BAR_YEARS}
    return {"summ": ol.summary(nav), "raw": raw, "years": {y: year_ret(nav, y) for y in BAR_YEARS},
            "years_raw": years_raw, "ep10": ol.dd_episodes(nav, -10.0), "ep15": ol.dd_episodes(nav, -15.0)}


def bar(c: dict, b: dict, full_only: bool = False) -> list:
    """Reasons a candidate misses the bar (empty = meets it). full_only: bars 1-4 (the neighbour test)."""
    why = []
    s, t = c.get("raw", c["summ"]), b.get("raw", b["summ"])
    cf, bf = s["full"].get("cagr_pct"), t["full"].get("cagr_pct")
    if cf is None or bf is None or cf < bf + BAR["full_gain"] - 1e-9:
        why.append(f"full CAGR {cf:.3f}% < B0 {bf:.3f}% + {BAR['full_gain']}" if None not in (cf, bf) else f"full CAGR {cf} vs B0 {bf}")
    c1, b1 = s["2005-15"].get("cagr_pct"), t["2005-15"].get("cagr_pct")
    if c1 is None or b1 is None or c1 < b1 - BAR["h1_tol"] - 1e-9:
        why.append(f"2005-15 CAGR {c1:.3f}% < B0 {b1:.3f}%" if None not in (c1, b1) else f"2005-15 CAGR {c1} vs B0 {b1}")
    c2, b2 = s["2016-26"].get("cagr_pct"), t["2016-26"].get("cagr_pct")
    if c2 is None or b2 is None or c2 < b2 - BAR["h2_tol"] - 1e-9:
        why.append(f"2016-26 CAGR {c2:.3f}% < B0 {b2:.3f}% - {BAR['h2_tol']}" if None not in (c2, b2) else f"2016-26 CAGR {c2} vs B0 {b2}")
    cd, bd = s["full"].get("max_dd_pct"), t["full"].get("max_dd_pct")
    if cd is None or bd is None or cd < bd - BAR["dd_tol"] - 1e-9:
        why.append(f"max DD {cd:.2f}% deeper than B0 {bd:.2f}% by more than {BAR['dd_tol']}" if None not in (cd, bd) else f"max DD {cd} vs B0 {bd}")
    if not full_only:
        for y in BAR_YEARS:
            cy, by = c.get("years_raw", c["years"]).get(y), b.get("years_raw", b["years"]).get(y)
            if cy is None or by is None or cy < by - BAR["year_tol"] - 1e-9:
                why.append(f"{y} {cy:.2f}% worse than B0 {by:.2f}% by more than {BAR['year_tol']}" if None not in (cy, by) else f"{y} {cy} vs B0 {by}")
    return why


def spells(states: pd.Series, nav: pd.Series, state: str = "DEF") -> pd.DataFrame:
    """Book return over each spell, each day labelled by the state whose weights EARNED it: the state seen at
    d-1-LAG sets the weights at d-1, which earn d's return (review M1)."""
    s = states.shift(ol.LAG + 1).reindex(nav.index)
    s = s[s.index >= pd.Timestamp(ol.EVAL_START)]
    rows, cur, a, prev = [], None, None, None
    for d, v in s.items():
        if v != cur:
            if cur == state and a is not None:
                rows.append((a, prev))
            cur, a = v, d
        prev = d
    if cur == state and a is not None:
        rows.append((a, prev))
    out = []
    for a, b in rows:
        i = nav.index.get_loc(a)
        n0 = nav.iloc[i - 1] if i > 0 else nav.iloc[i]
        out.append({"from": a.date(), "to": b.date(), "sessions": int(((nav.index >= a) & (nav.index <= b)).sum()),
                    "return_pct": round((nav.loc[b] / n0 - 1) * 100, 2)})
    return pd.DataFrame(out, columns=["from", "to", "sessions", "return_pct"])


def analyse(data: dict, balanced: dict) -> dict:
    """Every run of the lab, judged. Raises nothing: the caller has already checked the data."""
    o11 = ol.run_candidate("O11", data, balanced)
    b0 = run(data, BASE, balanced)
    gap = float((b0["nav"] / o11["nav"] - 1).abs().max())
    res = {"gap": gap, "B0": {**summarise(b0["nav"]), "nav": b0["nav"], "states": b0["states"]}, "n_new": 0}
    if gap > 1e-6:
        return res
    for k, cand in CANDIDATES.items():
        r = run(data, cand, balanced)
        res["n_new"] += 1
        res[k] = {**summarise(r["nav"]), "nav": r["nav"], "states": r["states"], "coverage": float(r["coverage"].min()),
                  "stock_gaps": r["stock_gaps"], "stock_gap_first": r["stock_gap_first"]}
        res[k]["why"] = bar(res[k], res["B0"])
        if res[k]["why"]:
            res[k]["verdict"] = "FAIL"
            continue
        notes, fragile = [], False
        for name, nb in cand["neighbours"].items():
            rr = run(data, nb, balanced)
            res["n_new"] += 1
            w2 = bar(summarise(rr["nav"]), res["B0"], full_only=True)
            notes.append(f"{name}: {'meets bars 1-4' if not w2 else '; '.join(w2)}")
            fragile = fragile or bool(w2)
        res[k]["verdict"] = "PASS (fragile) — not adopted" if fragile else "PASS (robust)"
        res[k]["robust_note"] = "; ".join(notes)
    return res


# ── report ──────────────────────────────────────────────────────────────────

def _f(x, nd=2):
    return "—" if x is None or (isinstance(x, float) and x != x) else f"{x:.{nd}f}"


def render(res: dict, stamp: str, n_new: int, stocks_first: dict) -> str:
    L = [f"# Financials lab {VERSION} — {stamp}", "",
         "BRK.B / JPM / V / AXP in the long-term book. O11's switching rules unchanged. Rules and bars fixed "
         "before the run (claude/fin_lab_2026-12-08.md). Research, not personalized advice.", "",
         f"Baseline check: B0 reproduces offense_lab O11, max NAV gap {res['gap']:.1e}.", "",
         "| Book | Verdict | CAGR 2000–26 | 2005–15 | 2016–26 | Max DD | 2008 | 2020 | 2022 | GFC 07-10→09-03 | Past −10% / −15% |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for k in ("B0", *CANDIDATES):
        if k not in res:
            continue
        r = res[k]
        s = r["summ"]
        L.append(f"| {k}{' (live O11)' if k == 'B0' else ''} | {r.get('verdict', 'baseline')} | "
                 f"{_f(s['full'].get('cagr_pct'))}% | {_f(s['2005-15'].get('cagr_pct'))}% | {_f(s['2016-26'].get('cagr_pct'))}% | "
                 f"{_f(s['full'].get('max_dd_pct'), 1)}% | {_f(r['years'][2008], 1)}% | {_f(r['years'][2020], 1)}% | "
                 f"{_f(r['years'][2022], 1)}% | {_f(s['gfc_2008'].get('total_pct'), 1)}% | {r['ep10']} / {r['ep15']} |")
    L += [""]
    for k, c in CANDIDATES.items():
        if k not in res:
            continue
        r = res[k]
        L.append(f"- **{k}** — {c['label']} (trial {TRIALS[k]}): **{r['verdict']}**"
                 + (f" ({'; '.join(r['why'])})" if r.get("why") else "")
                 + (f"; neighbours: {r['robust_note']}" if r.get("robust_note") else ""))
    if "K1" in res:
        d0, d1 = spells(res["B0"]["states"], res["B0"]["nav"]), spells(res["K1"]["states"], res["K1"]["nav"])
        L += ["", "## Every Defense spell: B0 vs K1 (book return while in Defense)", "",
              "| From | To | Sessions | B0 | K1 | K1 − B0 |", "|---|---|---|---|---|---|"]
        for i, row in d0.iterrows():
            k1 = d1["return_pct"].iloc[i] if i < len(d1) else None
            L.append(f"| {row['from']} | {row['to']} | {row['sessions']} | {_f(row['return_pct'], 1)}% | {_f(k1, 1)}% | "
                     f"{_f(None if k1 is None else k1 - row['return_pct'], 1)} |")
        if len(d0):
            short = d0["sessions"] <= 40
            dk = d1["return_pct"].reindex(d0.index)
            L.append(f"\nDefense spells of 40 sessions or less: B0 total {d0.loc[short, 'return_pct'].sum():+.1f} pts, "
                     f"K1 {dk[short].sum():+.1f}; longer spells: B0 {d0.loc[~short, 'return_pct'].sum():+.1f}, "
                     f"K1 {dk[~short].sum():+.1f}.")
    L += ["", "## Calendar years vs B0 (points)", ""]
    yrs = pd.DataFrame({k: ol.year_returns(res[k]["nav"]) for k in ("B0", *CANDIDATES) if k in res})
    for k in CANDIDATES:
        if k in yrs:
            d = (yrs[k] - yrs["B0"]).dropna()
            last_y = res["B0"]["nav"].index[-1].year
            L.append(f"- {k}: " + ", ".join(f"{i.year}{' (to date)' if i.year == last_y else ''} {v:+.1f}"
                                          for i, v in d.items()))
    L += ["", "First return used for each stock: " + ", ".join(f"{t} {v}" for t, v in stocks_first.items()),
          f"Long-term trials: {TRIALS_BEFORE} before; {n_new} run(s) this time.", "",
          "Caveats (stated before the run): the four names were chosen knowing their 2016–25 record; bar 2 "
          "(2005–15 not worse) is the main guard against that hindsight. Survivorship: all four survived.", "",
          f"*fin_lab.py {VERSION}*"]
    return "\n".join(L) + "\n"


def main(fetch: Optional[Callable] = None, balanced: Optional[dict] = None,
         out_dir: Path = OUT_DIR, log_dir: Path = LOG_DIR, checks: bool = True) -> int:
    """checks=False only in the selftest: synthetic history is too short for the real start-date guards."""
    stamp = date.today().isoformat()
    tickers = sorted(set(hl.all_tickers()) | set(ol.EXTRA_TICKERS) | set(STOCKS))
    closes = (fetch or hl.yf_fetch)(tickers, start=ol.HISTORY_START)
    need = ("SPY", "QQQ", "^IRX", *ol.CREDIT_PAIR, "GLD", "TLT", *STOCKS)
    missing = [t for t in tickers if t not in closes]    # v1.0.3: every ticker (review: a dropped sleeve
    print(f"[fin_lab] {VERSION}: {len(closes)} of {len(tickers)} tickers; missing: {missing}")   # splices silently)
    if missing:
        print("[fin_lab] DATA FAILURE: an input did not download (after yf_fetch's retry); "
              "nothing written, no trial spent. Re-run.")
        return 1
    data = ol.build_data(closes)
    bad = check_stocks(closes, data["cal"]) if checks else []
    if bad:
        print("[fin_lab] DATA FAILURE: " + "; ".join(bad) + ". Nothing written, no trial spent.")
        return 1
    srets = stock_returns(closes, data["cal"])
    for t in STOCKS:
        data["rets"][t] = srets[t]
    if balanced is None:
        import regime_classifier as rc
        balanced = {k: float(v) for k, v in rc.target_weights(hl.REGIME, gate=False).items()}
    res = analyse(data, balanced)
    print(f"[fin_lab] B0 reproduces offense_lab O11: max NAV gap {res['gap']:.2e}")
    if res["gap"] > 1e-6:
        print("[fin_lab] STOP: the baseline does not reproduce O11; nothing written, no trial spent.")
        return 1
    gaps = {k: (res[k]["stock_gaps"], res[k]["stock_gap_first"]) for k in CANDIDATES if res[k]["stock_gaps"]}
    if gaps:
        print(f"[fin_lab] STOP: a held stock had no return on some day {gaps}; nothing written, no trial spent.")
        return 1
    print("[fin_lab] coverage: every held stock had a return every day; Balanced sleeves that did not exist yet "
          f"earn 0% identically in every book (lowest daily coverage B0-equivalent {min(res[k]['coverage'] for k in CANDIDATES):.2f}).")
    first = {t: str(srets[t].first_valid_index().date()) for t in STOCKS}
    tl = out_dir / "trial_log.csv"
    first_run = not tl.exists()
    n_new = res["n_new"] if first_run else 0
    if not first_run:                                  # review M2: a FAIL is final; the first verdicts stand
        log_dir.mkdir(parents=True, exist_ok=True)
        md = render(res, stamp, 0, first).replace(f"# Financials lab {VERSION}", f"# Financials lab {VERSION} — RE-RUN "
                                                   "(information only; the first run's verdicts stand)", 1)
        (log_dir / f"rerun_{stamp}.md").write_text(md)
        row = pd.DataFrame([{"date": stamp, "version": VERSION, "trials": 0, "note": "re-run, report only"}])
        pd.concat([pd.read_csv(tl), row]).to_csv(tl, index=False)
        print(md)
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    row = pd.DataFrame([{"date": stamp, "version": VERSION, "trials": n_new,
                         "note": "K1, K2 + neighbours for passes"}])
    (pd.concat([pd.read_csv(tl), row]) if tl.exists() else row).to_csv(tl, index=False)
    rows = []
    for k in ("B0", *CANDIDATES):
        for w, s in res[k]["summ"].items():
            rows.append({"book": k, "window": w, **s})
    pd.DataFrame(rows).to_csv(out_dir / "results.csv", index=False)
    pd.DataFrame({k: res[k]["nav"] for k in ("B0", *CANDIDATES)}).round(4).to_csv(out_dir / "nav.csv")
    pd.DataFrame([{"book": k, "trial": TRIALS[k], "verdict": res[k]["verdict"],
                   "reasons": "; ".join(res[k]["why"]) or "meets every bar", "neighbours": res[k].get("robust_note", "")}
                  for k in CANDIDATES]).to_csv(out_dir / "verdicts.csv", index=False)
    md = render(res, stamp, n_new, first)
    (log_dir / f"{stamp}_report.md").write_text(md)
    (log_dir / "latest.md").write_text(md)
    print(md)
    return 0


# ── selftest ────────────────────────────────────────────────────────────────

def _syn_closes(seed: int = 7) -> dict:
    closes = ol._synthetic()
    cal = pd.DatetimeIndex(hl._norm(closes["SPY"]).index)
    rng = np.random.default_rng(seed)
    for t in sorted(set(hl.all_tickers()) | set(ol.EXTRA_TICKERS) | {"GLD", "TLT"}):   # v1.0.3: every ticker
        if t not in closes and t not in STOCKS:
            closes[t] = pd.Series(100 * np.cumprod(1 + rng.normal(0.0002, 0.008, len(cal))), index=cal)
    for i, t in enumerate(STOCKS):
        r = rng.normal(0.0004, 0.015, len(cal))
        s = pd.Series(100 * np.cumprod(1 + r), index=cal)
        if t == "V":
            s = s[s.index >= cal[min(len(cal) - 1, 2000)]]
        closes[t] = s
    return closes


def selftest() -> dict:
    import tempfile
    f = []
    # books
    if defense_k1(20.0) != {"SGOV": 40.0, "BRK-B": 20.0, "GLD": 20.0, "TLT": 20.0}:
        f.append(f"K1 Defense is 40 SGOV / 20 BRK.B / 20 GLD / 20 TLT: {defense_k1(20.0)}")
    if offense_k2(20.0) != {"QQQ": 40.0, "SPY": 40.0, "F4": 20.0}:
        f.append(f"K2 Offense is 40 QQQ / 40 SPY / 20 F4: {offense_k2(20.0)}")
    for k, c in CANDIDATES.items():
        for book in [c["defense"], c["offense"] or ol.OFFENSE_1X] + [v for nb in c["neighbours"].values()
                                                                    for v in (nb["defense"], nb["offense"] or ol.OFFENSE_1X)]:
            if abs(sum(book.values()) - 100) > 1e-9:
                f.append(f"{k}: every book sums to 100: {book}")
    # F4 before and after Visa
    fr = {"BRK-B": pd.Timestamp("1999-01-04"), "JPM": pd.Timestamp("1999-01-04"),
          "AXP": pd.Timestamp("1999-01-04"), "V": pd.Timestamp("2008-03-20")}
    w0 = f4_weights(20.0, pd.Timestamp("2005-06-01"), fr)
    if set(w0) != {"BRK-B", "JPM", "AXP"} or abs(sum(w0.values()) - 20) > 1e-9:
        f.append(f"F4 before Visa: the other three share 20: {w0}")
    w1 = f4_weights(20.0, pd.Timestamp("2008-03-20"), fr)
    if w1 != {"BRK-B": 5.0, "JPM": 5.0, "V": 5.0, "AXP": 5.0}:
        f.append(f"F4 from Visa's first return: 5 each: {w1}")
    if f4_weights(20.0, pd.Timestamp("2008-03-19"), fr).get("V"):
        f.append("Visa is not held the day before its first return")
    # weights lag the state by one session; Balanced untouched
    days = pd.bdate_range("2021-01-04", periods=4)
    st = pd.Series(["BAL", "OFF", "DEF", "DEF"], index=days, dtype=object)
    bal = {"VGT": 50.0, "SGOV": 50.0}
    wk2 = weights_fn(st, CANDIDATES["K2"], bal, fr)
    if wk2(days[1]) != bal:
        f.append("day 2 trades day 1's state (Balanced, unchanged)")
    o = wk2(days[2])
    if o.get("QQQ") != 40.0 or o.get("SPY") != 40.0 or abs(o.get("V", 0) - 5.0) > 1e-9:
        f.append(f"day 3: K2 Offense with F4: {o}")
    if wk2(days[3]) != D0:
        f.append(f"day 4: K2 Defense unchanged: {wk2(days[3])}")
    wk1 = weights_fn(st, CANDIDATES["K1"], bal, fr)
    if wk1(days[2]) != dict(ol.OFFENSE_1X) or wk1(days[3]) != defense_k1(20.0):
        f.append(f"K1 changes Defense only: {wk1(days[2])}, {wk1(days[3])}")
    # stock returns and guards
    cal = pd.bdate_range("1998-01-01", "2026-12-04")
    good = {t: pd.Series(np.linspace(10, 50, len(cal)), index=cal) for t in ("BRK-B", "JPM", "AXP")}
    good["V"] = pd.Series(np.linspace(10, 50, (cal >= "2008-03-19").sum()), index=cal[cal >= "2008-03-19"])
    if check_stocks(good, cal):
        f.append(f"clean stock data passes the guards: {check_stocks(good, cal)}")
    late = dict(good); late["JPM"] = good["JPM"][good["JPM"].index >= "2001-01-02"]
    if not any("JPM" in x for x in check_stocks(late, cal)):
        f.append("JPM starting after 2000-01-03 is a data failure")
    lv = dict(good); lv["V"] = good["V"][good["V"].index >= "2009-01-02"]
    if not any("V" in x for x in check_stocks(lv, cal)):
        f.append("V starting after 2008-06-30 is a data failure")
    holey = dict(good); hh = good["AXP"].copy(); hh = hh.drop(hh.index[3000:3005]); holey["AXP"] = hh
    if not any("AXP" in x and "gap" in x for x in check_stocks(holey, cal)):
        f.append("a 5-session hole is a data failure")
    short = dict(good); short["BRK-B"] = good["BRK-B"][good["BRK-B"].index <= cal[-10]]
    if not any("BRK-B" in x and "ends" in x for x in check_stocks(short, cal)):
        f.append("a stock ending 9 sessions before SPY is a data failure")
    h2 = dict(good); g2 = good["JPM"].copy(); g2 = g2.drop(g2.index[3000:3002]); h2["JPM"] = g2
    if check_stocks(h2, cal):
        f.append(f"a 2-session hole is tolerated: {check_stocks(h2, cal)}")
    fr2 = stock_returns(h2, cal)["JPM"]
    if fr2.iloc[3000:3003].isna().any() or abs(fr2.iloc[3000]) > 1e-12:
        f.append("a tolerated hole is carried (0% on the missing days), never NaN")
    sr = stock_returns(good, cal)
    if not np.isnan(sr["V"].loc[pd.Timestamp("2008-03-19")]) or np.isnan(sr["V"].loc[pd.Timestamp("2008-03-20")]):
        f.append("a stock's first return is the day after its first price")
    # bars
    def mk(full, h1, h2, dd, y08, y20, y22):
        return {"summ": {"full": {"cagr_pct": full, "max_dd_pct": dd}, "2005-15": {"cagr_pct": h1},
                         "2016-26": {"cagr_pct": h2}}, "years": {2008: y08, 2020: y20, 2022: y22}}
    b = mk(10.0, 5.0, 14.0, -19.0, -9.0, 24.0, -11.0)
    if bar(mk(10.31, 5.0, 13.91, -19.9, -10.9, 22.1, -12.9), b):
        f.append(f"meeting every clause at its edge passes: {bar(mk(10.31, 5.0, 13.91, -19.9, -10.9, 22.1, -12.9), b)}")
    for name, c in (("full +0.29", mk(10.29, 5.1, 14.0, -19.0, -9.0, 24.0, -11.0)),
                    ("2005-15 below B0", mk(10.5, 4.99, 14.0, -19.0, -9.0, 24.0, -11.0)),
                    ("2016-26 below B0 - 0.10", mk(10.5, 5.1, 13.89, -19.0, -9.0, 24.0, -11.0)),
                    ("DD 1.1 deeper", mk(10.5, 5.1, 14.0, -20.1, -9.0, 24.0, -11.0)),
                    ("2008 2.1 worse", mk(10.5, 5.1, 14.0, -19.0, -11.1, 24.0, -11.0)),
                    ("2020 2.1 worse", mk(10.5, 5.1, 14.0, -19.0, -9.0, 21.9, -11.0)),
                    ("2022 2.1 worse", mk(10.5, 5.1, 14.0, -19.0, -9.0, 24.0, -13.1))):
        if not bar(c, b):
            f.append(f"bar must fail: {name}")
    if bar(mk(10.5, 5.1, 14.0, -19.0, -15.0, 24.0, -11.0), b, full_only=True):
        f.append("the neighbour test is bars 1-4 only")
    # end to end on synthetic data: B0 reproduces O11; outputs written; a failed guard writes nothing
    closes = _syn_closes()
    balanced = {"SGOV": 40.0, "TLT": 30.0, "GLD": 30.0}
    tmp = Path(tempfile.mkdtemp())
    import contextlib, io
    data = ol.build_data(closes)
    srets = stock_returns(closes, data["cal"])
    for t in STOCKS:
        data["rets"][t] = srets[t]
    res = analyse(data, balanced)
    if res["gap"] > 1e-9:
        f.append(f"B0 must reproduce offense_lab O11 exactly (gap {res['gap']})")
    nv = pd.Series([100.0, 200.0], index=pd.to_datetime(["2001-01-01", "2003-01-01"]))
    want_ = (2 ** (365.25 / 730) - 1) * 100            # same base and year length as offense_lab.window_stats
    if abs(_raw(nv, "2001-01-01")["cagr_pct"] - want_) > 1e-9:
        f.append(f"second review: raw CAGR uses 365.25-day years ({_raw(nv, '2001-01-01')['cagr_pct']} vs {want_})")
    for k_ in ("B0", *CANDIDATES):                 # second review: raw stats round to the reported ones
        if k_ not in res:
            continue
        for w_ in ("full", "2005-15", "2016-26"):
            for m_ in ("cagr_pct", "max_dd_pct"):
                rv, sv = res[k_]["raw"][w_].get(m_), res[k_]["summ"][w_].get(m_)
                if (rv is None) != (sv is None) or (rv is not None and round(rv, 2) != sv):
                    f.append(f"second review: {k_} {w_} {m_} raw {rv} does not round to {sv}")
        for y_ in BAR_YEARS:
            rv, sv = res[k_]["years_raw"].get(y_), res[k_]["years"].get(y_)
            if (rv is None) != (sv is None) or (rv is not None and round(rv, 2) != sv):
                f.append(f"second review: {k_} {y_} raw {rv} does not round to {sv}")
    for k in CANDIDATES:
        if k not in res or res[k]["stock_gaps"]:
            f.append(f"{k}: every held stock has a return every day ({res.get(k, {}).get('stock_gaps')})")
        elif res[k]["verdict"] not in ("FAIL", "PASS (robust)", "PASS (fragile) — not adopted"):
            f.append(f"{k}: a verdict is reached: {res[k].get('verdict')}")
    # v1.0.2: only the ADDED stocks are checked; a Balanced sleeve with no history yet does not abort
    wi = pd.bdate_range("2001-01-01", periods=4)
    wts = pd.Series([{"BRK-B": 20.0, "PDBC": 3.0}, {"SGOV": 97.0, "PDBC": 3.0}, {"SGOV": 100.0}, {"SGOV": 100.0}],
                    index=wi)                        # BRK-B held only from day 0 into day 1
    rx = pd.DataFrame({"BRK-B": [0.01, 0.01, np.nan, 0.0], "PDBC": [np.nan] * 4, "SGOV": [0.0] * 4}, index=wi)
    if stock_coverage(wts, rx)[0] != 0:
        f.append(f"v1.0.2: a missing PDBC return (not added by this lab) is not a stock gap: {stock_coverage(wts, rx)}")
    rx.loc[wi[1], "BRK-B"] = np.nan                    # the day BRK-B's weights earn
    if stock_coverage(wts, rx)[0] != 1 or stock_coverage(wts, rx)[1] != (wi[1].date(), "BRK-B"):
        f.append(f"v1.0.2: BRK-B held into a day with no return is one gap: {stock_coverage(wts, rx)}")
    # review M1: spell returns use the days the Defense weights earned
    idx = pd.bdate_range("2001-01-01", periods=8)
    navx = pd.Series([100, 100, 100, 110, 121, 133.1, 133.1, 133.1], index=idx)
    stx = pd.Series(["BAL", "DEF", "DEF", "DEF", "BAL", "BAL", "BAL", "BAL"], index=idx, dtype=object)
    sp = spells(stx, navx).iloc[0]
    # state DEF seen at days 1-3 -> weights at days 2-4 -> returns earned days 3-5: 100 -> 133.1
    if abs(sp["return_pct"] - 33.1) > 1e-6 or sp["sessions"] != 3:
        f.append(f"review M1: a 3-session Defense spell at +10%/day is +33.1%: {sp.to_dict()}")
    # review m1: a 3-price gap is tolerated, 4 is not
    for k_, want in ((3, False), (4, True)):
        hg = dict(good); x_ = good["AXP"].copy(); x_ = x_.drop(x_.index[3000:3000 + k_]); hg["AXP"] = x_
        if any("AXP" in m and "gap" in m for m in check_stocks(hg, cal)) != want:
            f.append(f"review m1: a {k_}-price gap is {'refused' if want else 'tolerated'}")
    # review P1: the fill never carries past MAX_HOLE
    g5 = dict(good); y_ = good["JPM"].copy(); y_ = y_.drop(y_.index[3000:3005]); g5["JPM"] = y_
    fr5 = stock_returns(g5, cal)["JPM"]
    if not fr5.iloc[3003:3006].isna().any():
        f.append("review P1: the gap fill stops after 3 sessions")
    # second review: the credit fund (VWEHX) at the exact 3-vs-4-session edge
    for lag_, want in ((3, False), (4, True)):
        cs = dict(good); cs["SPY"] = pd.Series(1.0, index=cal); cs["VWEHX"] = pd.Series(1.0, index=cal[:-lag_])
        if any("VWEHX" in m and "ends" in m for m in check_stocks(cs, cal)) != want:
            f.append(f"second review: VWEHX {lag_} sessions behind SPY is {'refused' if want else 'accepted'}")
    # review m2: a non-stock input ending early is a data failure
    stale = dict(good); stale["GLD"] = pd.Series(1.0, index=cal[:-6]); stale["SPY"] = pd.Series(1.0, index=cal)
    if not any("GLD" in m and "ends" in m for m in check_stocks(stale, cal)):
        f.append("review m2: GLD ending 6 sessions before SPY is a data failure")
    # review m3: bars compare unrounded values
    def mkr(full, h1):
        return {"summ": {"full": {"cagr_pct": full, "max_dd_pct": -19.0}, "2005-15": {"cagr_pct": round(h1, 2)},
                         "2016-26": {"cagr_pct": 14.0}},
                "raw": {"full": {"cagr_pct": full, "max_dd_pct": -19.0}, "2005-15": {"cagr_pct": h1},
                        "2016-26": {"cagr_pct": 14.0}},
                "years": {2008: -9.0, 2020: 24.0, 2022: -11.0}, "years_raw": {2008: -9.0, 2020: 24.0, 2022: -11.0}}
    w_ = bar(mkr(11.0, 4.996), mkr(10.5, 5.004))
    if [x for x in w_ if not x.startswith("2005-15")] or not any(x.startswith("2005-15") for x in w_):
        f.append(f"review m3: 4.996 vs 5.004 fails bar 2 (only) although both round to 5.00: {w_}")
    # the neighbour path: a decision pass with a neighbour missing bars 1-4 is fragile (not adopted);
    # both neighbours meeting them is robust; neighbour runs count as trials
    g, real_bar = globals(), bar
    try:
        g["bar"] = lambda c, b_, full_only=False: (["neighbour misses"] if full_only else [])
        rf = analyse(data, balanced)
        if any(not rf[k]["verdict"].startswith("PASS (fragile)") for k in CANDIDATES) or rf["n_new"] != 6:
            f.append(f"a neighbour missing bars 1-4 makes a pass fragile; 6 runs counted: "
                     f"{[rf[k]['verdict'] for k in CANDIDATES]} {rf['n_new']}")
        g["bar"] = lambda c, b_, full_only=False: []
        rr_ = analyse(data, balanced)
        if any(rr_[k]["verdict"] != "PASS (robust)" for k in CANDIDATES):
            f.append(f"both neighbours meeting bars 1-4 makes a pass robust: {[rr_[k]['verdict'] for k in CANDIDATES]}")
    finally:
        g["bar"] = real_bar
    try:
        md = render(res, "2026-12-08", res["n_new"], {t: "x" for t in STOCKS})
        if "B0 (live O11)" not in md or "K1" not in md or "Every Defense spell" not in md:
            f.append("the report shows the baseline, both candidates and the Defense spells")
    except Exception as e:
        f.append(f"render failed: {type(e).__name__}: {e}")
    # review M3: main() end to end, twice: trials counted once, every file written, verdicts never overwritten
    o1, l1 = tmp / "od", tmp / "ol"
    with contextlib.redirect_stdout(io.StringIO()):
        rc1 = main(fetch=lambda tk, start=None: closes, balanced=balanced, out_dir=o1, log_dir=l1,
                   checks=False)
    files = ("trial_log.csv", "results.csv", "nav.csv", "verdicts.csv")
    if rc1 != 0 or any(not (o1 / x).exists() for x in files) or not (l1 / "latest.md").exists():
        f.append(f"review M3: a first run writes every output (rc {rc1})")
    else:
        t1 = pd.read_csv(o1 / "trial_log.csv")
        v1 = (o1 / "verdicts.csv").read_text()
        if int(t1["trials"].sum()) != res["n_new"]:
            f.append(f"review M3: the first run logs its trials: {t1.to_dict('records')}")
        (o1 / "verdicts.csv").write_text(v1 + "# sentinel\n")
        with contextlib.redirect_stdout(io.StringIO()):
            rc2 = main(fetch=lambda tk, start=None: closes, balanced=balanced, out_dir=o1, log_dir=l1, checks=False)
        t2 = pd.read_csv(o1 / "trial_log.csv")
        if rc2 != 0 or int(t2["trials"].sum()) != res["n_new"] or len(t2) != 2:
            f.append(f"review M3/P4: a re-run counts no trials: {t2.to_dict('records')}")
        if not (o1 / "verdicts.csv").read_text().endswith("# sentinel\n") or not list(l1.glob("rerun_*.md")):
            f.append("review M2: a re-run never overwrites the first verdicts; it writes a re-run report")
    # a held sleeve without a return on some day: abort before anything is written (review P5)
    g2, real_an = globals(), analyse
    try:
        def _low_cov(d_, b_):
            r_ = real_an(d_, b_)
            r_["K1"]["stock_gaps"], r_["K1"]["stock_gap_first"] = 3, ("2009-01-02", "BRK-B")
            return r_
        g2["analyse"] = _low_cov
        o3 = tmp / "cov"
        with contextlib.redirect_stdout(io.StringIO()):
            rc3 = main(fetch=lambda tk, start=None: closes, balanced=balanced, out_dir=o3 / "d", log_dir=o3 / "l",
                       checks=False)
        if rc3 != 1 or (o3 / "d").exists() or (o3 / "l").exists():
            f.append("review P5: a held stock without a return aborts with nothing written")
    finally:
        g2["analyse"] = real_an
    with contextlib.redirect_stdout(io.StringIO()):
        miss = dict(closes); miss.pop("AXP")
        rc_ = main(fetch=lambda tk, start=None: miss, balanced=balanced, out_dir=tmp / "d", log_dir=tmp / "l")
    if rc_ != 1 or (tmp / "d").exists():
        f.append("a missing stock aborts with nothing written")
    with contextlib.redirect_stdout(io.StringIO()):
        miss = dict(closes); miss.pop("SCHP")
        rc_ = main(fetch=lambda tk, start=None: miss, balanced=balanced, out_dir=tmp / "d2", log_dir=tmp / "l2",
                   checks=False)
    if rc_ != 1 or (tmp / "d2").exists():
        f.append("v1.0.3: any ticker that did not download (here a Balanced sleeve) aborts with nothing written")
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r = selftest()
        print(json.dumps(r, indent=2, default=str))
        sys.exit(0 if r["ok"] else 1)
    sys.exit(main())
