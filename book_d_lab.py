"""book_d_lab.py  (v1.0 — 2026-12-29)
─────────────────────────────────────
The history test of Book D ("Small Stake, Big Upside"). Rules, lines and bars are pre-registered in
claude/book_d_lab_2026-12-29.md. The book itself is book_d.simulate, the function the paper record runs.

  D0 starter only · DP press on price alone (controls) · D1 press on proof with shares · D2 with calls (both judged)
  D2F part-contracts, shown only · 4 neighbours of D1 (stability)

A second run writes only logs/book_d_lab/rerun_<date>.md: the first verdict stands. When the data check fails nothing is
written and no trial is spent.

Run:  python book_d_lab.py             (Actions, "Book D Lab", manual)
      python book_d_lab.py --selftest
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

import book_d as bd
import lm1_lab as lm
import stock_lab as sl
import swing_backtest as bt

VERSION = "v1.0"
FETCH = "2010-01-01"
WINDOW, SPLIT = pd.Timestamp("2011-07-01"), pd.Timestamp("2019-01-01")
HALVES = ("2011-18", "2019-26")
NEIGHBOURS = {"step 3 pts": ({"press": "proof"}, 0.03), "step 8 pts": ({"press": "proof"}, 0.08),
              "stop 2 ATR": ({"press": "proof", "press_atr": 2.0}, 0.05), "stop 4 ATR": ({"press": "proof", "press_atr": 4.0}, 0.05)}
TRIALS = 2 + len(NEIGHBOURS)
BAR = {"presses": 30, "per_half": 10, "max_dd": -40.0, "stable": 3}
GOAL = 58.0
WORD = {"D0": "D0 starter only (control)", "DP": "DP press on price (control)", "D1": "**D1 press with shares**",
        "D2": "**D2 press with calls**", "D2F": "D2F part-contracts (shown only)", "SPY": "S&P 500"}
OUT_DATA, OUT_LOGS = Path("data/book_d_lab"), Path("logs/book_d_lab")
MIN_PRICED = 0.60
MIN_SPLIT = 0.10                 # at least one split since 2010 for one stock in ten


def windows(eq: pd.Series) -> dict:
    """Return a year, unrounded, for the full window and each half; worst fall over the whole window."""
    def cagr(x):
        yrs = (x.index[-1] - x.index[0]).days / 365.25
        return ((x.iloc[-1] / x.iloc[0]) ** (1 / yrs) - 1) * 100 if yrs > 0 and x.iloc[0] > 0 else float("nan")
    cut = int(eq.index.searchsorted(SPLIT))                       # the second half starts from the first half's last close
    return {"full": cagr(eq), HALVES[0]: cagr(eq.iloc[:cut]), HALVES[1]: cagr(eq.iloc[max(cut - 1, 0):]), "dd": float((eq / eq.cummax() - 1).min()) * 100}


def five_year(eq: pd.Series) -> dict:
    """Share of five-year windows (one starting each month) that reach 5x and 10x, with the best and the median."""
    m = eq.resample("ME").last()
    r = (m.shift(-60) / m).dropna()
    return {"n": len(r), "x5": float((r >= 5).mean()) if len(r) else 0.0, "x10": float((r >= 10).mean()) if len(r) else 0.0,
            "best": float(r.max()) if len(r) else float("nan"), "median": float(r.median()) if len(r) else float("nan")}


def judge(ln: str, sims: dict, W: dict) -> dict:
    s, w = sims[ln], W[ln]
    ph = {h: sum((p["date"] >= SPLIT) == (h == HALVES[1]) for p in s["presses"]) for h in HALVES}
    why = []
    if len(s["presses"]) < BAR["presses"] or min(ph.values()) < BAR["per_half"]:
        why.append(f"too few presses ({len(s['presses'])}: {ph[HALVES[0]]} and {ph[HALVES[1]]})")
    for ctl, nm, spans in (("D0", "never pressing", HALVES), ("DP", "pressing on price alone", HALVES), ("SPY", "the S&P 500", ("full",) + HALVES)):
        bad = [h for h in spans if not w[h] > W[ctl][h]]
        if bad:
            why.append(f"does not beat {nm} in {', '.join(bad)}")
    if not w["dd"] > BAR["max_dd"]:
        why.append(f"worst fall {w['dd']:.1f}% is not shallower than {BAR['max_dd']:.0f}%")
    if s["life"]["closed"]:
        why.append("the book lost its four lives")
    return {"pass": not why, "why": why, "presses": ph}


def choose(d1: bool, d2: bool, d2_beats_d1: bool) -> Optional[str]:
    """Calls replace shares only when they pass AND beat shares in both halves."""
    return "D2" if d2 and d2_beats_d1 else ("D1" if d1 else None)


def run(P: dict, vix: pd.Series, filings: dict, splits: dict, uncovered: dict, k0: int) -> dict:
    """filings: company_reports() -> every line, judged."""
    pf = {st: {t: proofs_of(v, st, splits.get(t)) for t, v in filings.items()} for st in sorted({bd.SALES_STEP} | {s for _, s in NEIGHBOURS.values()})}
    base = pf[bd.SALES_STEP]
    c, frac = bd.Calls(P, vix), bd.Calls(P, vix, whole=False)
    frac._iv = c._iv
    sims = {"D0": bd.simulate(P, bd.LINES["D0"], {}, k0=k0), "DP": bd.simulate(P, {"press": "price"}, {}, k0=k0),
            "D1": bd.simulate(P, bd.LINES["D1"], base, k0=k0), "D2": bd.simulate(P, bd.LINES["D2"], base, c, k0=k0),
            "D2F": bd.simulate(P, bd.LINES["D2"], base, frac, k0=k0)}
    nb = {n: bd.simulate(P, cfg, pf[st], k0=k0) for n, (cfg, st) in NEIGHBOURS.items()}
    spy = P["spy"].iloc[k0:]
    W = {n: windows(s["equity"]) for n, s in {**sims, **nb}.items()}
    W["SPY"] = windows(spy)
    J = {ln: judge(ln, sims, W) for ln in ("D1", "D2")}
    steady = sum(all(W[n][h] > W["D0"][h] for h in HALVES) for n in nb)
    st = {}
    for ln in ("D1", "D2"):
        by = {}
        for t in sims[ln]["trades"]:
            if not t["open"]:
                by.setdefault(int(t["entry_date"].year), []).append(t["r"])
        st[ln] = sl.stress(by, uncovered)
    beats = all(W["D2"][h] > W["D1"][h] for h in HALVES)
    use = choose(J["D1"]["pass"], J["D2"]["pass"], beats)
    return {"sims": sims, "nb": nb, "W": W, "J": J, "steady": steady, "stress": st, "d2_beats_d1": beats, "use": use,
            "five": {n: five_year(s["equity"]) for n, s in sims.items()}, "spy": spy}


def press_table(s: dict) -> dict:
    p = [t for t in s["trades"] if t["pressed"] in ("shares", "calls") and not t["open"]]
    o = {}
    for kind in ("shares", "calls"):
        q = [t for t in p if t["pressed"] == kind]
        if q:
            x = np.array([t["press_pnl"] / t["press_risk"] for t in q])
            o[kind] = {"n": len(q), "win": float((x > 0).mean() * 100), "avg": float(x.mean()), "best": float(x.max()), "usd": float(sum(t["press_pnl"] for t in q))}
    return o


def render(R: dict, cov: pd.DataFrame, note: str, stamp: str, rerun: bool) -> str:
    W, J = R["W"], R["J"]
    pc = lambda v: "—" if not np.isfinite(v) else f"{v:.1f}%"
    head = {None: "FAIL: neither version passed", "D1": "D1 PASSES (press with shares)", "D2": "D2 PASSES (press with calls)"}[R["use"]]
    L = [f"# Book D lab: Small Stake, Big Upside ({stamp}, {VERSION})", ""]
    if rerun:
        L += ["**RE-RUN: the first run's verdict stands. This page is for information only.**", ""]
    L += [f"## {head}", ""]
    for ln in ("D1", "D2"):
        L.append(f"- **{ln}: {'PASS' if J[ln]['pass'] else 'FAIL'}.** " + ("Meets every bar." if J[ln]["pass"] else "; ".join(J[ln]["why"]) + "."))
    L += [f"- Stability: {R['steady']} of 4 nearby settings beat never pressing in both halves ({'STABLE' if R['steady'] >= BAR['stable'] else 'NOT STABLE'}).",
          f"- Calls beat shares in both halves: {'yes' if R['d2_beats_d1'] else 'no'}.", "",
          "| Line | Return a year | 2011-18 | 2019-26 | Worst fall | $10,000 became | Lives lost | Average invested |", "|---|---|---|---|---|---|---|---|"]
    for n in ("D0", "DP", "D1", "D2", "D2F"):
        s, w = R["sims"][n], W[n]
        L.append(f"| {WORD[n]} | {pc(w['full'])} | {pc(w[HALVES[0]])} | {pc(w[HALVES[1]])} | {pc(w['dd'])} | ${s['equity'].iloc[-1]:,.0f} | {s['life']['n']} | {s['exposure'].mean() * 100:.0f}% |")
    w = W["SPY"]
    L.append(f"| {WORD['SPY']} | {pc(w['full'])} | {pc(w[HALVES[0]])} | {pc(w[HALVES[1]])} | {pc(w['dd'])} | ${1e4 * R['spy'].iloc[-1] / R['spy'].iloc[0]:,.0f} | | 100% |")
    L += ["", "## Nearby settings", "", "| Setting | Return a year | 2011-18 | 2019-26 | Worst fall |", "|---|---|---|---|---|"]
    L += [f"| {n} | {pc(W[n]['full'])} | {pc(W[n][HALVES[0]])} | {pc(W[n][HALVES[1]])} | {pc(W[n]['dd'])} |" for n in R["nb"]]
    L += ["", "## Did the press itself pay?", "", "Result of the added part only, per dollar it put at risk.", "", "| Line | Kind | Presses | Won | Average | Best | Total |", "|---|---|---|---|---|---|---|"]
    for n in ("DP", "D1", "D2", "D2F"):
        for kind, x in press_table(R["sims"][n]).items():
            L.append(f"| {n} | {kind} | {x['n']} | {x['win']:.0f}% | {x['avg']:+.2f} | {x['best']:+.1f} | ${x['usd']:,.0f} |")
    L += ["", "## Trades (closed)", "", "| Line | Trades | Won | Average win | Average loss | Average | Best | Longest losing run | Harsh stress |", "|---|---|---|---|---|---|---|---|---|"]
    for n in ("D0", "DP", "D1", "D2"):
        s = bt.trade_stats([t["r"] for t in R["sims"][n]["trades"] if not t["open"]])
        h = R["stress"].get(n, {}).get("harsh_exp_R")
        L.append(f"| {n} | {s.get('n', 0)} | {s.get('win_rate', 0)}% | {s.get('avg_win_R', 0)}R | {s.get('avg_loss_R', 0)}R | {s.get('expectancy_R', 0)}R | {s.get('best_R', 0)}R | {s.get('max_consec_losses', 0)} | {'' if h is None else f'{h}R'} |")
    L += ["", f"## The goal: 10x in five years ({GOAL:.0f}% a year)", "", "| Line | Five-year windows | Reached 5x | Reached 10x | Best | Middle |", "|---|---|---|---|---|---|"]
    L += [f"| {n} | {x['n']} | {x['x5'] * 100:.0f}% | {x['x10'] * 100:.0f}% | {x['best']:.1f}x | {x['median']:.1f}x |" for n, x in R["five"].items()]
    top = sorted((t for t in R["sims"]["D1"]["trades"]), key=lambda t: -t["r"])[:8]
    L += ["", "## D1's biggest trades", "", "| Stock | Bought | Result | Pressed | Proof |", "|---|---|---|---|---|"]
    L += [f"| {t['ticker']} | {t['entry_date'].date()} | {t['r']:+.1f}R | {t['pressed'] or 'no'} | {t.get('proof', '')} |" for t in top]
    yr = pd.DataFrame({**{n: R["sims"][n]["equity"] for n in ("D0", "D1", "D2")}, "SPY": R["spy"]})
    y = pd.concat([yr.iloc[:1], yr.resample("YE").last()]).pct_change().iloc[1:] * 100
    L += ["", "## Calendar years", "", "| Year | D0 | D1 | D2 | S&P 500 |", "|---|---|---|---|---|"]
    L += [f"| {i.year} | " + " | ".join(f"{r[c]:+.1f}%" for c in ("D0", "D1", "D2", "SPY")) + " |" for i, r in y.iterrows()]
    L += ["", "## Data", "", f"- {note}"]
    L += ["", "| Year | Member-days with prices |", "|---|---|"] + [f"| {x.year} | {x.covered_pct}% |" for x in cov.itertuples()]
    L += ["", "## Limits", "", "- This history was used by earlier tests and by the study that gave the idea. Only the paper record from 2026-12-31 is clean evidence.",
          "- Call prices are modelled, not real quotes, with dividends reinvested on both sides. Missing stocks flatter the early years. Idle cash earns nothing.", "", f"Book D trials: {TRIALS} in this run. Research, not personalized advice.", ""]
    return "\n".join(L)


def company_reports(tickers: list, months: pd.DataFrame, rev: dict, eps: dict, empty: pd.DataFrame) -> dict:
    """{ticker: [(sales, earnings, months, last)]}: one entry per company that has traded under the ticker, with the exact
    months in which it did, so one company's report can never be proof for another's stock. last = the company in the
    newest mapped month: it stays the ticker's company in the months after the map ends."""
    out = {}
    for t, g in months[months["ticker"].isin(tickers)].groupby("ticker"):
        now = int(g.sort_values("month")["cik"].iloc[-1])
        out[t] = [(rev.get(int(c), empty), eps.get(int(c), empty), {int(m) for m in x["month"]}, int(c) == now) for c, x in g.groupby("cik")]
    return out


def proofs_of(entries: list, step: float, splits: Optional[pd.Series] = None) -> list:
    import edgar_data as ed
    end = max(max(m) for _, _, m, _ in entries)
    got = []
    for r, e, m, newest in entries:                               # one company: all its reports; several: only its own months
        got += [x for x in bd.proofs_for(r, e, step, splits) if len(entries) == 1 or ed.month_no(x[0]) in m or (newest and ed.month_no(x[0]) > end)]
    return sorted(got)


def main() -> int:
    import edgar_data
    import universe_probe as up
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    _, iv = sl.load_membership()
    members = sl.members_in_window(iv, WINDOW)
    syms = sorted({up.yahoo_symbol(t) for t in members} | {v for k, v in up.RENAMES.items() if k in members} | {"SPY"})
    print(f"[book_d_lab] {VERSION}: {len(members)} members since {WINDOW.date()}; {len(syms)} symbols")
    o, sp = bd.fetch_prices(syms, FETCH)
    print(f"[book_d_lab] {len(o)} symbols with prices, {sum(len(x) > 0 for x in sp.values())} with splits")
    vix = bd._vix(FETCH)
    if "SPY" not in o or vix is None or not len(vix):
        print("[book_d_lab] DATA FAILURE: SPY or VIX missing. Nothing written, no trial spent.")
        return 1
    spy = o["SPY"]
    spy_first, vix_ok = spy.index[0], vix.reindex(spy.index).notna().mean()
    have = set(o)
    sym = {t: sl.symbol_for(t, have) for t in members}
    series = {t: o[y] for t, y in sym.items() if y}
    splits = {t: sp[y] for t, y in sym.items() if y}
    n_split = sum(len(x) > 0 for x in splits.values())
    if n_split < MIN_SPLIT * len(series):
        print(f"[book_d_lab] DATA FAILURE: share splits for only {n_split} of {len(series)} stocks, too few to be right. Nothing written, no trial spent.")
        return 1
    if len(series) < MIN_PRICED * len(members) or spy_first > pd.Timestamp("2010-02-01") or vix_ok < 0.98:
        print(f"[book_d_lab] DATA FAILURE: {len(series)} of {len(members)} stocks priced, SPY from {spy_first.date()}, VIX on {vix_ok:.0%} of days. Nothing written, no trial spent.")
        return 1
    import engine_shadow as es
    end = es.expected_session()
    if end:
        series = {t: s[s.index <= pd.Timestamp(end)] for t, s in series.items()}
        series, spy = {t: s for t, s in series.items() if len(s)}, spy[spy.index <= pd.Timestamp(end)]
    live = [t for t in series if any(e is None for _, e in iv[t])]
    fresh = np.mean([len(series[t]) and series[t].index[-1] == spy.index[-1] for t in live])
    if fresh < 0.90:                                              # Yahoo blanks closes overnight
        print(f"[book_d_lab] DATA FAILURE: only {fresh:.0%} of today's members have the close for {spy.index[-1].date()} (run it between 4:30 and 7:45 PM ET, or on a weekend). Nothing written.")
        return 1
    sector_of, sec_note = sl.sector_map(sorted(series), lookup=sl.yahoo_sector)
    P = bd.panel(series, {t: sl.member_mask(pd.DatetimeIndex(s.index), iv[t]) for t, s in series.items()}, spy, sector_of)
    k0 = int(P["cal"].searchsorted(WINDOW))
    D = edgar_data.load()
    rev_, eps_ = {c: g for c, g in D.rev.groupby("cik")}, {c: g for c, g in D.eps.groupby("cik")}
    mm = D.months.dropna(subset=["cik"])
    mm = mm[mm["month"] >= edgar_data.month_no(WINDOW)]
    fil = company_reports(sorted(series), mm, rev_, eps_, D.rev.iloc[:0])
    n_fil = sum(any(len(x[0]) + len(x[1]) for x in v) for v in fil.values())
    if n_fil < 0.85 * len(series):
        print(f"[book_d_lab] DATA FAILURE: SEC figures for only {n_fil} of {len(series)} stocks. Nothing written, no trial spent.")
        return 1
    cov = lm.coverage(iv, series, P["cal"], WINDOW, P["cal"][-1] + pd.Timedelta(days=1))
    uncovered = {int(r.year): 1 - r.covered_pct / 100 for r in cov.itertuples()}
    last_filed = max(D.rev["filed"].max(), D.eps["filed"].max()).date()
    R = run(P, vix, fil, splits, uncovered, k0)
    note = f"{len(series)} of {len(members)} members priced; {sec_note}; SEC figures for {n_fil} (filed up to {last_filed}: no proof can appear after that date); last session {P['cal'][-1].date()}."
    rerun = (OUT_DATA / "summary.json").exists()
    md = render(R, cov, note, stamp, rerun)
    OUT_LOGS.mkdir(parents=True, exist_ok=True)
    if rerun:
        (OUT_LOGS / f"rerun_{stamp}.md").write_text(md)
        print(md)
        return 0
    OUT_DATA.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({**{n: s["equity"] for n, s in {**R["sims"], **R["nb"]}.items()}, "SPY": R["spy"]}).round(2).to_csv(OUT_DATA / "equity.csv", index_label="date")
    pd.concat([pd.DataFrame(s["trades"]).assign(line=n) for n, s in R["sims"].items()]).to_csv(OUT_DATA / "trades.csv", index=False)
    pd.DataFrame([{"date": stamp, "version": VERSION, "trials": TRIALS, "verdict": R["use"] or "FAIL"}]).to_csv(OUT_DATA / "trial_log.csv", index=False)
    (OUT_LOGS / f"{stamp}_report.md").write_text(md)
    (OUT_DATA / "summary.json").write_text(json.dumps({"version": VERSION, "date": stamp, "use": R["use"], "judge": R["J"], "windows": R["W"], "stable": R["steady"] >= BAR["stable"],
        "steady": R["steady"], "d2_beats_d1": R["d2_beats_d1"], "stress": R["stress"], "five": R["five"], "end": {n: float(s["equity"].iloc[-1]) for n, s in R["sims"].items()}, "note": note}, indent=1, default=str))
    print(md)
    return 0


# ── selftest ────────────────────────────────────────────────────────────────

def selftest() -> dict:
    f = []
    ck = lambda ok, m: None if ok else f.append(m)
    idx = pd.bdate_range("2011-07-01", "2026-12-24")
    yrs = (idx[-1] - idx[0]).days / 365.25
    eq = pd.Series(1e4 * 1.10 ** (np.array([(d - idx[0]).days for d in idx]) / 365.25), index=idx)
    w = windows(eq)
    ck(all(abs(w[h] - 10) < 1e-6 for h in ("full",) + HALVES) and abs(w["dd"]) < 1e-9, f"10% a year is 10% in every window: {w}")
    ck(abs(five_year(eq)["median"] - 1.1 ** 5) < 0.02 and five_year(eq)["x5"] == 0 and five_year(eq * 1.6 ** ((np.arange(len(idx))) / 261))["x10"] > 0.99, "five-year windows")
    jump = pd.Series(np.where(idx < SPLIT, 100.0, 200.0), index=idx)
    ck(windows(jump)[HALVES[0]] == 0 and windows(jump)[HALVES[1]] > 5, "the first move of 2019 belongs to the second half")
    pr = lambda a, b: [{"date": pd.Timestamp("2015-01-02")}] * a + [{"date": pd.Timestamp("2021-01-04")}] * b
    good = {"full": 15.0, HALVES[0]: 14.0, HALVES[1]: 16.0, "dd": -30.0}
    lo = {"full": 10.0, HALVES[0]: 10.0, HALVES[1]: 10.0, "dd": -20.0}
    S = lambda a=20, b=20, closed=False: {"D1": {"presses": pr(a, b), "life": {"closed": closed}}}
    base = {"D0": lo, "DP": lo, "SPY": lo}
    ck(judge("D1", S(), {**base, "D1": good})["pass"], "a line that meets every bar passes")
    for nm, s, W in (("too few presses", S(15, 14), {**base, "D1": good}), ("too few presses", S(35, 9), {**base, "D1": good}), ("four lives", S(closed=True), {**base, "D1": good}),
                     ("worst fall", S(), {**base, "D1": {**good, "dd": -40.0}}), ("never pressing", S(), {**base, "D1": good, "D0": {**lo, HALVES[1]: 16.0}}),
                     ("price alone", S(), {**base, "D1": good, "DP": {**lo, HALVES[0]: 14.5}}), ("S&P 500", S(), {**base, "D1": good, "SPY": {**lo, "full": 15.5}})):
        j = judge("D1", s, W)
        ck(not j["pass"] and len(j["why"]) == 1 and nm in j["why"][0], f"bar '{nm}' on its own fails the line: {j}")
    # a small made-up market, end to end
    rng = np.random.default_rng(11)
    cal = pd.bdate_range("2010-01-04", "2026-12-24")
    n = len(cal)
    mk = rng.normal(0.0004, 0.006, n)
    def stock(i):
        reg = np.repeat(rng.normal(0.0005, 0.0012, n // 250 + 1), 250)[:n]
        c = (12 + i) * np.exp(np.cumsum(mk + reg + rng.normal(0, 0.013, n)))
        c = np.maximum(c, 11.0)
        o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.002, n))
        return pd.DataFrame({"Open": o, "High": np.maximum(o, c) * 1.007, "Low": np.minimum(o, c) * 0.993, "Close": c, "Volume": 6e6, "Traded": c}, index=cal)
    ser = {f"S{i:02d}": stock(i) for i in range(24)}
    sc = 100 * np.exp(np.cumsum(mk))
    spy = pd.DataFrame({"Open": sc, "High": sc, "Low": sc, "Close": sc, "Volume": 1e8}, index=cal)
    P = bd.panel(ser, {t: np.ones(n, bool) for t in ser}, spy, {t: f"X{i % 8}" for i, t in enumerate(ser)})
    ends = pd.date_range("2009-03-31", "2026-09-30", freq="QE")
    fil = {t: [(pd.DataFrame({"end": ends, "filed": ends + pd.Timedelta(days=35), "val": 100 * np.exp(np.cumsum(rng.normal(0.03, 0.06, len(ends))))}), None, {0}, True)] for t in ser}
    k0 = int(cal.searchsorted(WINDOW))
    R = run(P, pd.Series(18.0, index=cal), fil, {}, {y: 0.1 for y in range(2011, 2027)}, k0)
    kinds = {t["pressed"] for t in R["sims"]["D2"]["trades"]}
    ck(len(R["sims"]["D1"]["presses"]) > 5 and "calls" in kinds and set(R["nb"]) == set(NEIGHBOURS), f"fixture: presses and calls happen: {len(R['sims']['D1']['presses'])}, {kinds}")
    ck(R["sims"]["D0"]["equity"].index[0] == cal[k0] and all(t["entry_date"] > cal[k0] for t in R["sims"]["D0"]["trades"]), "nothing is bought before the window")
    ck(not R["sims"]["D0"]["presses"] and all(s["cash"] >= -1e-6 for s in R["sims"].values()), "controls and cash")
    for ln, s in R["sims"].items():
        tot = 1e4 + sum(t["pnl"] for t in s["trades"])
        ck(abs(tot - s["equity"].iloc[-1]) < 0.01, f"{ln}: profits of all trades add up to the account: {tot:.2f} vs {s['equity'].iloc[-1]:.2f}")
    ck([choose(*x) for x in ((1, 1, 1), (1, 1, 0), (0, 1, 0), (0, 1, 1), (1, 0, 1), (0, 0, 1))] == ["D2", "D1", None, "D2", "D1", None], "calls need a pass and a win over shares")
    one = fil["S00"][0][0]
    import edgar_data as ed
    allp = proofs_of([(one, None, {0}, True)], 0.05)
    ms = [ed.month_no(x[0]) for x in allp]
    mine_ = set(ms[: len(ms) // 2]) - {ms[2]}                     # a hole in the middle: that month belonged to the other company
    two = [ed.month_no(x[0]) for x in proofs_of([(one, None, mine_, False), (None, None, {ms[-2]}, True)], 0.05)]
    ck(set(two) == mine_ and ms[2] not in two, "two companies on one ticker: each counts only in its own months")
    ck([ed.month_no(x[0]) for x in proofs_of([(one, None, {ms[1]}, True), (None, None, {ms[0]}, False)], 0.05)] == ms[1:], "the newest company goes on after the map ends")
    cr = company_reports(["Z"], pd.DataFrame({"ticker": ["Z", "Z", "Y"], "month": [5, 6, 7], "cik": [1.0, 2.0, 3.0]}), {1: one}, {}, one.iloc[:0])
    ck(list(cr) == ["Z"] and [x[2:] for x in cr["Z"]] == [({5}, False), ({6}, True)] and len(cr["Z"][0][0]) and not len(cr["Z"][1][0]), "company reports by ticker and month")
    cov = pd.DataFrame([{"year": 2020, "covered_pct": 97.0}])
    md = render(R, cov, "note", "2026-12-29", False)
    ck("nan" not in md and "RE-RUN" not in md and "RE-RUN" in render(R, cov, "note", "2026-12-29", True) and "Did the press itself pay" in md, "report renders")
    # main(), end to end, on made-up prices: writes once, a second run never replaces the verdict, bad data writes nothing
    import contextlib, io, os, tempfile
    import edgar_data
    import engine_shadow as es
    keep = (sl.load_membership, bd.fetch_prices, bd._vix, es.expected_session, edgar_data.load, sl.sector_map)
    g = globals()
    dirs = (g["OUT_DATA"], g["OUT_LOGS"])
    try:
        with tempfile.TemporaryDirectory() as td:
            g["OUT_DATA"], g["OUT_LOGS"] = Path(td) / "d", Path(td) / "l"
            sl.load_membership = lambda: (None, {t: [(pd.Timestamp("2005-01-03"), None)] for t in ser})
            one_split = pd.Series([1.0], index=[pd.Timestamp("2010-02-01")])
            raw = {**ser, "SPY": spy.assign(Traded=spy["Close"])}
            bd.fetch_prices = lambda s_, st: ({t: raw[t] for t in s_}, {t: one_split for t in s_})
            bd._vix = lambda st: pd.Series(18.0, index=cal)
            es.expected_session = lambda: cal[-1].date()
            sl.sector_map = lambda t, **k: ({x: f"X{i % 8}" for i, x in enumerate(t)}, "made-up sectors")
            mon = [edgar_data.month_no(d) for d in pd.date_range("2010-01-01", "2026-03-01", freq="MS")]
            months = pd.DataFrame([{"ticker": t, "month": m, "cik": float(i + 1)} for i, t in enumerate(ser) for m in mon])
            revs = pd.concat([fil[t][0][0].assign(cik=i + 1) for i, t in enumerate(ser)])
            edgar_data.load = lambda *a: type("D", (), {"months": months, "rev": revs, "eps": revs.iloc[:0].copy()})()
            def go():
                with contextlib.redirect_stdout(io.StringIO()):
                    return main()
            bd._vix = lambda st: pd.Series(dtype=float)
            ck(go() == 1 and not (Path(td) / "d").exists(), "no VIX: nothing written")
            bd._vix = lambda st: pd.Series(18.0, index=cal)
            old = bd.fetch_prices
            bd.fetch_prices = lambda s_, st: ({t: (raw[t] if t == "SPY" else raw[t].iloc[:-1]) for t in s_}, {t: one_split for t in s_})
            ck(go() == 1 and not (Path(td) / "d").exists(), "blank last closes: nothing written")
            bd.fetch_prices = lambda s_, st: ({t: raw[t] for t in s_}, {t: one_split.iloc[:0] for t in s_})
            ck(go() == 1 and not (Path(td) / "d").exists(), "no splits at all: nothing written")
            bd.fetch_prices = old
            rc = go()
            sm = json.loads((Path(td) / "d/summary.json").read_text()) if rc == 0 else {}
            ck(rc == 0 and set(sm["judge"]) == {"D1", "D2"} and abs(sm["windows"]["D1"]["full"] - R["W"]["D1"]["full"]) < 1e-6 and (Path(td) / "d/trades.csv").exists(), "a full run writes its result")
            first = (Path(td) / "d/summary.json").read_text()
            ck(go() == 0 and (Path(td) / "d/summary.json").read_text() == first and list((Path(td) / "l").glob("rerun_*.md")), "a second run writes only a re-run page")
    finally:
        sl.load_membership, bd.fetch_prices, bd._vix, es.expected_session, edgar_data.load, sl.sector_map = keep
        g["OUT_DATA"], g["OUT_LOGS"] = dirs
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r = selftest()
        print(json.dumps(r, indent=1))
        sys.exit(0 if r["ok"] else 1)
    sys.exit(main())
