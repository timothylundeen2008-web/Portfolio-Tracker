"""book_d_lab2.py  (v1.0 — 2026-12-29)
───────────────────────────────────────
Book D, round 2: early press with calls (E1), judged on 1998-07-01 to 2011-06-30. Rules, lines and bars are pre-registered in
claude/book_d_lab2_2026-12-29.md. Same engine as the paper record (book_d.simulate).

  D0 starter only · DP early press with shares (controls) · E1 early press with calls (judged) · E1F part-contracts, shown only
  4 neighbours of E1 · S&P 500 · an equal-weight mix of the same priced stocks (the counterweight to survivor bias)

A second run writes only logs/book_d_lab2/rerun_<date>.md. When the data check fails nothing is written and no trial is spent.

Run:  python book_d_lab2.py             (Actions, "Book D Lab 2", manual)
      python book_d_lab2.py --selftest
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

import book_d as bd
import book_d_lab as l1
import lm1_lab as lm
import stock_lab as sl
import swing_backtest as bt

VERSION = "v1.0"
FETCH = "1996-06-03"
WINDOW, SPLIT, END = pd.Timestamp("1998-07-01"), pd.Timestamp("2005-01-01"), pd.Timestamp("2011-07-01")
HALVES = ("1998-04", "2005-11")
OLD = {"cost": 0.0010, "call_spread": 0.06}
E1 = {"press": "price", "calls": True, **OLD}
CFG = {"D0": {"press": None, **OLD}, "DP": {"press": "price", **OLD}, "E1": E1}
NEIGHBOURS = {"press at 1R": {**E1, "price_r": 1.0}, "press at 2R": {**E1, "price_r": 2.0}, "calls: 75-day": {**E1, "call_ma": 75}, "calls: 150-day": {**E1, "call_ma": 150}}
TRIALS = 1 + len(NEIGHBOURS)
BAR = {"presses": 30, "per_half": 10, "max_dd": -40.0, "stable": 3}
WORD = {"D0": "D0 starter only", "DP": "DP early press, shares", "E1": "**E1 early press, calls**", "E1F": "E1F part-contracts (shown only)", "SPY": "S&P 500", "EW": "Same stocks, equal weight"}
OUT_DATA, OUT_LOGS = Path("data/book_d_lab2"), Path("logs/book_d_lab2")
MIN_PRICED, MIN_SPLIT, MIN_REF = 0.30, 0.25, 0.95
REF = Path("data/universe/ticker_coverage.csv")                   # which members Yahoo priced for 2005 on, from the July probe
# Whose prices are they? Many tickers of companies that left the index were later given to somebody else (CB was Chubb and is now
# the former ACE). A membership that ended before 2012 counts only for the companies listed here, which still trade under the same
# ticker (or a known new one); NOT_SAME are later leavers and present members whose old prices belong to another company.
LEFT_BEFORE = pd.Timestamp("2012-01-01")
SAME = set("ASH BC CAR CIEN CCK CLF DDS DLX EHC FMC FMCC FNMA HP HRS ITT KBH LPX MBI MTG MTW NC NYT OI OKE PTC RIG SANM SCI SLM SNV SSP TEL TEX TKR UIS WOR".split())
NOT_SAME = {"CB", "PLD", "CPWR", "EP", "WLP"}
FORCE = {"BBT": "TFC"}                                            # BB&T is Truist; the ticker BBT is now a small bank


# After these mergers the ticker may carry the partner's old prices instead. A split only the member itself had settles it.
PROOF_SPLIT = {"DD": (1997, 2.0), "JCI": (2007, 3.0), "FTI": (2007, 2.0)}


def own_history(t: str, splits) -> bool:
    if t not in PROOF_SPLIT:
        return True
    y, r = PROOF_SPLIT[t]
    return splits is not None and any(d.year == y and abs(float(v) - r) < 0.01 for d, v in splits.items())


def identity(iv: dict) -> dict:
    """The memberships whose prices can be trusted to be that company's."""
    out = {}
    for t, spans in iv.items():
        keep = [] if t in NOT_SAME else [(a, b) for a, b in spans if b is None or b >= LEFT_BEFORE or t in SAME]
        if keep:
            out[t] = keep
    return out


def one_each(masks: dict, sym: dict) -> dict:
    """Two members can share one price series (a renamed company): on any day only the first of them counts."""
    used, out = {}, {}
    for t in sorted(masks):
        before = used.get(sym[t])
        out[t] = masks[t] if before is None else masks[t] & ~before
        used[sym[t]] = out[t] if before is None else before | out[t]
    return out


def windows(eq: pd.Series) -> dict:
    def cagr(x):
        yrs = (x.index[-1] - x.index[0]).days / 365.25
        return ((x.iloc[-1] / x.iloc[0]) ** (1 / yrs) - 1) * 100 if yrs > 0 and x.iloc[0] > 0 else float("nan")
    cut = int(eq.index.searchsorted(SPLIT))
    return {"full": cagr(eq), HALVES[0]: cagr(eq.iloc[:cut]), HALVES[1]: cagr(eq.iloc[max(cut - 1, 0):]), "dd": float((eq / eq.cummax() - 1).min()) * 100}


def equal_weight(P: dict, masks: dict, k0: int) -> pd.Series:
    """$10,000 spread evenly every day over the stocks that were members the day before and have both closes. No costs."""
    C = pd.DataFrame(P["C"], index=P["cal"], columns=P["tick"])
    M = pd.DataFrame({t: pd.Series(m, index=C.index).astype(bool) if len(m) == len(C) else m for t, m in masks.items()}, index=C.index)[P["tick"]].fillna(False).astype(bool)
    r = (C / C.shift(1) - 1).where(M.shift(1, fill_value=False)).clip(-0.9, 1.0)
    d = r.mean(axis=1).fillna(0.0).iloc[k0:].copy()
    d.iloc[0] = 0.0
    return bd.START * (1 + d).cumprod()


def judge(s: dict, W: dict) -> dict:
    w = W["E1"]
    ph = {h: sum((p["date"] >= SPLIT) == (h == HALVES[1]) for p in s["presses"]) for h in HALVES}
    why = []
    if len(s["presses"]) < BAR["presses"] or min(ph.values()) < BAR["per_half"]:
        why.append(f"too few presses ({len(s['presses'])}: {ph[HALVES[0]]} and {ph[HALVES[1]]})")
    for ctl, nm, spans in (("D0", "never pressing", HALVES), ("DP", "pressing with shares", HALVES), ("SPY", "the S&P 500", ("full",) + HALVES), ("EW", "the same stocks at equal weight", ("full",))):
        bad = [h for h in spans if not w[h] > W[ctl][h]]
        if bad:
            why.append(f"does not beat {nm} in {', '.join(bad)}")
    if not w["dd"] > BAR["max_dd"]:
        why.append(f"worst fall {w['dd']:.1f}% is not shallower than {BAR['max_dd']:.0f}%")
    if s["life"]["closed"]:
        why.append("the book lost its four lives")
    return {"pass": not why, "why": why, "presses": ph}


def run(P: dict, vix: pd.Series, masks: dict, uncovered: dict, k0: int) -> dict:
    c, frac = bd.Calls(P, vix), bd.Calls(P, vix, whole=False)
    frac._iv = c._iv
    sims = {n: bd.simulate(P, g, {}, c, k0=k0) for n, g in CFG.items()}
    sims["E1F"] = bd.simulate(P, E1, {}, frac, k0=k0)
    nb = {n: bd.simulate(P, g, {}, c, k0=k0) for n, g in NEIGHBOURS.items()}
    spy, ew = P["spy"].iloc[k0:], equal_weight(P, masks, k0)
    W = {n: windows(s["equity"]) for n, s in {**sims, **nb}.items()}
    W.update(SPY=windows(spy), EW=windows(ew))
    by = {}
    for t in sims["E1"]["trades"]:
        if not t["open"]:
            by.setdefault(int(t["entry_date"].year), []).append(t["r"])
    return {"sims": sims, "nb": nb, "W": W, "J": judge(sims["E1"], W), "steady": sum(all(W[n][h] > W["D0"][h] for h in HALVES) for n in nb),
            "stress": sl.stress(by, uncovered), "five": {n: l1.five_year(s["equity"]) for n, s in sims.items()}, "spy": spy, "ew": ew}


def render(R: dict, cov: pd.DataFrame, note: str, stamp: str, rerun: bool) -> str:
    W, J = R["W"], R["J"]
    pc = lambda v: "—" if not np.isfinite(v) else f"{v:.1f}%"
    L = [f"# Book D lab 2: early press with calls, 1998 to 2011 ({stamp}, {VERSION})", ""]
    if rerun:
        L += ["**RE-RUN: the first run's verdict stands. This page is for information only.**", ""]
    L += [f"## E1 {'PASSES' if J['pass'] else 'FAILS'}", "", "- " + ("Meets every bar." if J["pass"] else "; ".join(J["why"]) + "."),
          f"- Stability: {R['steady']} of 4 nearby settings beat never pressing in both halves ({'STABLE' if R['steady'] >= BAR['stable'] else 'NOT STABLE'}).",
          f"- Harsh missing-stock stress: {R['stress'].get('harsh_exp_R')}R a trade (not a bar).", "",
          f"| Line | Return a year | {HALVES[0]} | {HALVES[1]} | Worst fall | $10,000 became | Lives lost | Average invested |", "|---|---|---|---|---|---|---|---|"]
    for n in ("D0", "DP", "E1", "E1F"):
        s, w = R["sims"][n], W[n]
        L.append(f"| {WORD[n]} | {pc(w['full'])} | {pc(w[HALVES[0]])} | {pc(w[HALVES[1]])} | {pc(w['dd'])} | ${s['equity'].iloc[-1]:,.0f} | {s['life']['n']} | {s['exposure'].mean() * 100:.0f}% |")
    for n, x in (("SPY", R["spy"]), ("EW", R["ew"])):
        w = W[n]
        L.append(f"| {WORD[n]} | {pc(w['full'])} | {pc(w[HALVES[0]])} | {pc(w[HALVES[1]])} | {pc(w['dd'])} | ${1e4 * x.iloc[-1] / x.iloc[0]:,.0f} | | 100% |")
    L += ["", "## Nearby settings", "", f"| Setting | Return a year | {HALVES[0]} | {HALVES[1]} | Worst fall |", "|---|---|---|---|---|"]
    L += [f"| {n} | {pc(W[n]['full'])} | {pc(W[n][HALVES[0]])} | {pc(W[n][HALVES[1]])} | {pc(W[n]['dd'])} |" for n in R["nb"]]
    L += ["", "## Did the press itself pay?", "", "| Line | Kind | Presses | Won | Average, per dollar at risk | Best | Total |", "|---|---|---|---|---|---|---|"]
    for n in ("DP", "E1", "E1F"):
        for kind, x in l1.press_table(R["sims"][n]).items():
            L.append(f"| {n} | {kind} | {x['n']} | {x['win']:.0f}% | {x['avg']:+.2f} | {x['best']:+.1f} | ${x['usd']:,.0f} |")
    L += ["", "## Trades (closed)", "", "| Line | Trades | Won | Average win | Average loss | Average | Best | Longest losing run |", "|---|---|---|---|---|---|---|---|"]
    for n in ("D0", "DP", "E1"):
        s = bt.trade_stats([t["r"] for t in R["sims"][n]["trades"] if not t["open"]])
        L.append(f"| {n} | {s.get('n', 0)} | {s.get('win_rate', 0)}% | {s.get('avg_win_R', 0)}R | {s.get('avg_loss_R', 0)}R | {s.get('expectancy_R', 0)}R | {s.get('best_R', 0)}R | {s.get('max_consec_losses', 0)} |")
    L += ["", "## The goal: 10x in five years", "", "| Line | Five-year windows | Reached 5x | Reached 10x | Best | Middle |", "|---|---|---|---|---|---|"]
    L += [f"| {n} | {x['n']} | {x['x5'] * 100:.0f}% | {x['x10'] * 100:.0f}% | {x['best']:.1f}x | {x['median']:.1f}x |" for n, x in R["five"].items()]
    L += ["", "## E1's biggest trades (check these against real price history)", "", "| Stock | Bought | At | Sold | Result | Dollars | Pressed |", "|---|---|---|---|---|---|---|"]
    L += [f"| {t['ticker']} | {t['entry_date'].date()} | {t['entry']:.2f} | {t['exit_date'].date() if 'exit_date' in t else 'open'} | {t['r']:+.1f}R | ${t['pnl']:,.0f} | {t['pressed'] or 'no'} |" for t in sorted(R["sims"]["E1"]["trades"], key=lambda t: -t["pnl"])[:12]]
    yr = pd.DataFrame({**{n: R["sims"][n]["equity"] for n in ("D0", "DP", "E1")}, "SPY": R["spy"], "EW": R["ew"]})
    y = pd.concat([yr.iloc[:1], yr.resample("YE").last()]).pct_change().iloc[1:] * 100
    L += ["", "## Calendar years", "", "| Year | D0 | DP | E1 | S&P 500 | Same stocks |", "|---|---|---|---|---|---|"]
    L += [f"| {i.year} | " + " | ".join(f"{r[c]:+.1f}%" for c in yr) + " |" for i, r in y.iterrows()]
    L += ["", "## Data", "", f"- {note}", "", "| Year | Member-days with prices |", "|---|---|"] + [f"| {x.year} | {x.covered_pct}% |" for x in cov.itertuples()]
    L += ["", "## Limits", "", "- Free prices exist mainly for companies that lasted, which flatters every line here except the S&P 500. The equal-weight mix has the same flaw, so it is the fairer yardstick.",
          "- Call prices are modelled. One-year calls did not exist for every stock then. Idle cash earns nothing.", "", f"Trials: {TRIALS} in this run; {6 + TRIALS} for Book D. Research, not personalized advice.", ""]
    return "\n".join(L)


def main() -> int:
    import universe_probe as up
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    _, iv = sl.load_membership()
    members = sorted(t for t, spans in iv.items() if any(a < END and (b is None or b > WINDOW) for a, b in spans))
    known = {t: s for t, s in identity(iv).items() if t in members}
    ref = pd.read_csv(REF, keep_default_na=False)
    ref = sorted(set(ref[(ref["year"] < END.year) & ((ref["yahoo"] > 0) | (ref["renames"] > 0))]["ticker"]) & set(known))
    syms = sorted({FORCE.get(t, up.yahoo_symbol(t)) for t in known} | {v for k, v in up.RENAMES.items() if k in known} | {"SPY"})
    print(f"[book_d_lab2] {VERSION}: {len(members)} members between {WINDOW.date()} and {END.date()}; {len(syms)} symbols")
    o, sp = bd.fetch_prices(syms, FETCH)
    vix = bd._vix(FETCH)
    if "SPY" not in o or vix is None or not len(vix):
        print("[book_d_lab2] DATA FAILURE: SPY or VIX missing. Nothing written, no trial spent.")
        return 1
    spy = o["SPY"][o["SPY"].index < END]                          # the window's end is fixed; splits after it still set the price as traded
    have = {t for t, b in o.items() if len(b[b.index < END])}
    sym = {t: FORCE[t] if FORCE.get(t) in have else sl.symbol_for(t, have) for t in known if t not in FORCE or FORCE[t] in have}
    other = [t for t, y in sym.items() if y and not own_history(t, sp.get(y))]
    ref, sym = [t for t in ref if t not in other], {t: y for t, y in sym.items() if t not in other}
    series = {t: o[y][o[y].index < END] for t, y in sym.items() if y}
    masks = one_each({t: pd.Series(sl.member_mask(pd.DatetimeIndex(s.index), known[t]), index=s.index) for t, s in series.items()}, sym)
    masks = {t: m.to_numpy() for t, m in masks.items()}
    series = {t: s for t, s in series.items() if masks[t][s.index >= WINDOW].any()}
    masks = {t: masks[t] for t in series}
    n_split, vix_ok = sum(len(sp[sym[t]]) > 0 for t in series), vix.reindex(spy.index).notna().mean() if len(spy) else 0
    got = sum(t in series for t in ref)
    if got < MIN_REF * len(ref) or len(series) < MIN_PRICED * len(members) or not len(spy) or spy.index[0] > pd.Timestamp("1996-07-01") or spy.index[-1] < pd.Timestamp("2011-06-30") or vix_ok < 0.98 or n_split < MIN_SPLIT * len(series):
        print(f"[book_d_lab2] DATA FAILURE: {len(series)} of {len(members)} stocks priced ({got} of the {len(ref)} expected), {n_split} with splits, SPY {spy.index[0].date() if len(spy) else '-'} to {spy.index[-1].date() if len(spy) else '-'}, "
              f"VIX on {vix_ok:.0%} of days. Nothing written, no trial spent.")
        return 1
    sector_of, sec_note = sl.sector_map(sorted(series), lookup=sl.yahoo_sector)
    P = bd.panel(series, masks, spy, sector_of)
    k0 = int(P["cal"].searchsorted(WINDOW))
    full_masks = {t: pd.Series(masks[t], index=series[t].index).reindex(P["cal"]).ffill().fillna(False).astype(bool).to_numpy() for t in P["tick"]}
    cov = lm.coverage(iv, {t: s[masks[t]] for t, s in series.items()}, P["cal"], WINDOW, END)
    uncovered = {int(r.year): 1 - r.covered_pct / 100 for r in cov.itertuples()}
    R = run(P, vix, full_masks, uncovered, k0)
    note = f"{len(series)} of {len(members)} members priced under their own company's prices; {sec_note}; left out because the ticker carries a merger partner's history: {', '.join(other) or 'none'}; sessions {P['cal'][k0].date()} to {P['cal'][-1].date()}."
    rerun = (OUT_DATA / "summary.json").exists()
    md = render(R, cov, note, stamp, rerun)
    OUT_LOGS.mkdir(parents=True, exist_ok=True)
    if rerun:
        (OUT_LOGS / f"rerun_{stamp}.md").write_text(md)
        print(md)
        return 0
    OUT_DATA.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({**{n: s["equity"] for n, s in {**R["sims"], **R["nb"]}.items()}, "SPY": R["spy"], "EW": R["ew"]}).round(2).to_csv(OUT_DATA / "equity.csv", index_label="date")
    pd.concat([pd.DataFrame(s["trades"]).assign(line=n) for n, s in R["sims"].items()]).to_csv(OUT_DATA / "trades.csv", index=False)
    pd.DataFrame([{"date": stamp, "version": VERSION, "trials": TRIALS, "verdict": "PASS" if R["J"]["pass"] else "FAIL"}]).to_csv(OUT_DATA / "trial_log.csv", index=False)
    (OUT_LOGS / f"{stamp}_report.md").write_text(md)
    (OUT_DATA / "summary.json").write_text(json.dumps({"version": VERSION, "date": stamp, "pass": R["J"]["pass"], "judge": R["J"], "windows": R["W"], "halves": HALVES, "steady": R["steady"], "stress": R["stress"], "five": R["five"],
        "end": {**{n: float(s["equity"].iloc[-1]) for n, s in R["sims"].items()}, "SPY": 1e4 * float(R["spy"].iloc[-1] / R["spy"].iloc[0]), "EW": float(R["ew"].iloc[-1])}, "note": note}, indent=1, default=bd._plain))
    print(md)
    return 0


# ── selftest ────────────────────────────────────────────────────────────────

def selftest() -> dict:
    import contextlib
    import io
    import tempfile
    f = []
    ck = lambda ok, m: None if ok else f.append(m)
    idx = pd.bdate_range("1998-07-01", "2011-06-30")
    eq = pd.Series(1e4 * 1.10 ** (np.array([(d - idx[0]).days for d in idx]) / 365.25), index=idx)
    ck(all(abs(windows(eq)[h] - 10) < 1e-6 for h in ("full",) + HALVES), "10% a year is 10% in every window")
    jump = pd.Series(np.where(idx < SPLIT, 100.0, 200.0), index=idx)
    ck(windows(jump)[HALVES[0]] == 0 and windows(jump)[HALVES[1]] > 5, "the first move of 2005 belongs to the second half")
    pr = lambda a, b: {"presses": [{"date": pd.Timestamp("2001-01-02")}] * a + [{"date": pd.Timestamp("2008-01-04")}] * b, "life": {"closed": False}}
    good, lo = {"full": 15.0, HALVES[0]: 14.0, HALVES[1]: 16.0, "dd": -30.0}, {"full": 10.0, HALVES[0]: 10.0, HALVES[1]: 10.0, "dd": -20.0}
    W = {"E1": good, "D0": lo, "DP": lo, "SPY": lo, "EW": lo}
    ck(judge(pr(20, 20), W)["pass"], "a line that meets every bar passes")
    for nm, s, w in (("too few presses", pr(15, 14), {}), ("too few presses", pr(35, 9), {}), ("four lives", {**pr(20, 20), "life": {"closed": True}}, {}), ("worst fall", pr(20, 20), {"E1": {**good, "dd": -40.0}}),
                     ("never pressing", pr(20, 20), {"D0": {**lo, HALVES[1]: 16.0}}), ("with shares", pr(20, 20), {"DP": {**lo, HALVES[0]: 14.5}}), ("S&P 500", pr(20, 20), {"SPY": {**lo, "full": 15.5}}),
                     ("equal weight", pr(20, 20), {"EW": {**lo, "full": 15.0}})):
        j = judge(s, {**W, **w})
        ck(not j["pass"] and len(j["why"]) == 1 and nm in j["why"][0], f"bar '{nm}' on its own fails the line: {j}")
    # whose prices are they?
    T = pd.Timestamp
    got = identity({"CB": [(T("1996-01-02"), None)], "KG": [(T("2000-01-03"), T("2010-12-30"))], "AN": [(T("1996-01-02"), T("1999-01-04")), (T("2003-02-24"), T("2017-08-08"))], "RIG": [(T("1999-12-31"), T("2008-12-19"))], "KO": [(T("1996-01-02"), None)]})
    ck(set(got) == {"AN", "RIG", "KO"} and got["AN"] == [(T("2003-02-24"), T("2017-08-08"))], f"reused tickers are left out, by period: {got}")
    ck(own_history("KO", None) and own_history("JCI", pd.Series([3.0], index=[T("2007-10-03")])) and not own_history("DD", pd.Series([3.0], index=[T("2000-06-19")])) and not own_history("FTI", None), "a merged company's prices need its own split")
    ii = pd.bdate_range("2003-01-01", periods=4)
    o1 = one_each({"NEW": pd.Series([0, 1, 1, 1], index=ii).astype(bool), "ANTM": pd.Series([1, 1, 0, 0], index=ii).astype(bool), "Z": pd.Series([1, 1, 1, 1], index=ii).astype(bool)}, {"NEW": "ELV", "ANTM": "ELV", "Z": "Z"})
    ck(list(o1["ANTM"]) == [1, 1, 0, 0] and list(o1["NEW"]) == [0, 0, 1, 1] and o1["Z"].all(), "one member a day for one price series")
    # equal weight by hand: two members, one that joins later, one missing close
    cal = pd.bdate_range("1998-07-01", periods=5)
    P0 = {"cal": cal, "tick": ["A", "B"], "C": np.array([[10, 10], [11, 20], [11, 20], [np.nan, 30], [22, 30.0]])}
    e = equal_weight(P0, {"A": np.ones(5, bool), "B": np.array([0, 1, 1, 1, 1], bool)}, 0)
    ck(np.allclose(e / 1e4, [1, 1.1, 1.1, 1.65, 1.65]), f"equal weight, members of the day before only: {list(e)}")
    # end to end on made-up prices, through main()
    rng = np.random.default_rng(4)
    cal = pd.bdate_range("1996-06-03", "2012-06-29")
    n = len(cal)
    mk = rng.normal(0.0003, 0.007, n)
    def stock(i):
        reg = np.repeat(rng.normal(0.0005, 0.0012, n // 250 + 1), 250)[:n]
        c = np.maximum((12 + i) * np.exp(np.cumsum(mk + reg + rng.normal(0, 0.013, n))), 11.0)
        op = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.002, n))
        return pd.DataFrame({"Open": op, "High": np.maximum(op, c) * 1.007, "Low": np.minimum(op, c) * 0.993, "Close": c, "Volume": 6e6, "Traded": c}, index=cal)
    raw = {f"S{i:02d}": stock(i) for i in range(24)}
    raw["LATE"] = stock(3).loc["2011-08-01":]                      # a member whose prices only start after the window: not usable
    raw["KG"], raw["FTI"] = stock(5), stock(6)                    # another company's prices under a member's ticker
    sc = 100 * np.exp(np.cumsum(mk))
    raw["SPY"] = pd.DataFrame({"Open": sc, "High": sc, "Low": sc, "Close": sc, "Volume": 1e8, "Traded": sc}, index=cal)
    keep = (sl.load_membership, bd.fetch_prices, bd._vix, sl.sector_map)
    g = globals()
    dirs = (g["OUT_DATA"], g["OUT_LOGS"], g["REF"])
    sp1 = pd.Series([1.0], index=[pd.Timestamp("1997-02-03")])
    try:
        with tempfile.TemporaryDirectory() as td:
            g["OUT_DATA"], g["OUT_LOGS"], g["REF"] = Path(td) / "d", Path(td) / "l", Path(td) / "ref.csv"
            pd.DataFrame([{"ticker": f"S{i:02d}", "year": 2006, "yahoo": 250, "renames": 0} for i in range(24)]).to_csv(g["REF"], index=False)
            sl.load_membership = lambda: (None, {**{t: [(pd.Timestamp("1996-01-02"), None)] for t in raw if t not in ("SPY", "KG", "FTI")}, "GONE": [(pd.Timestamp("1996-01-02"), pd.Timestamp("1999-01-04"))], "KG": [(pd.Timestamp("1996-01-02"), pd.Timestamp("2010-12-30"))], "FTI": [(pd.Timestamp("1996-01-02"), None)], "OLD": [(pd.Timestamp("1996-01-02"), pd.Timestamp("1997-01-02"))]})
            sl.sector_map = lambda t, **k: ({x: f"X{i % 8}" for i, x in enumerate(t)}, "made-up sectors")
            bd.fetch_prices = lambda s_, st: ({t: raw[t] for t in s_ if t in raw}, {t: sp1 for t in s_ if t in raw})
            def go():
                with contextlib.redirect_stdout(io.StringIO()) as so:
                    return main(), so.getvalue()
            bd._vix = lambda st: pd.Series(dtype=float)
            ck(go()[0] == 1 and not (Path(td) / "d").exists(), "no VIX: nothing written")
            bd._vix = lambda st: pd.Series(18.0, index=cal[::2])
            ck(go()[0] == 1 and not (Path(td) / "d").exists(), "gaps in the VIX: nothing written")
            bd._vix = lambda st: pd.Series(18.0, index=cal)
            good_ = bd.fetch_prices
            bd.fetch_prices = lambda s_, st: ({t: raw[t] for t in s_ if t in raw}, {t: sp1.iloc[:0] for t in s_ if t in raw})
            ck(go()[0] == 1 and not (Path(td) / "d").exists(), "no splits: nothing written")
            bd.fetch_prices = lambda s_, st: ({t: raw[t] for t in s_ if t in raw and t in ("SPY", "S01", "S02")}, {t: sp1 for t in s_})
            ck(go()[0] == 1 and not (Path(td) / "d").exists(), "too few stocks: nothing written")
            bd.fetch_prices = lambda s_, st: ({t: raw[t] for t in s_ if t in raw and t not in ("S01", "S02")}, {t: sp1 for t in s_})
            ck(go()[0] == 1 and not (Path(td) / "d").exists(), "a download that lost a twelfth of the expected stocks: nothing written")
            bd.fetch_prices = good_
            rc, out = go()
            sm = json.loads((Path(td) / "d/summary.json").read_text())
            eqv = pd.read_csv(Path(td) / "d/equity.csv", index_col=0, parse_dates=True)
            tr = pd.read_csv(Path(td) / "d/trades.csv")
            ck(rc == 0 and "24 of 28 members priced" in sm["note"] and eqv.index[0] == pd.Timestamp("1998-07-01") and eqv.index[-1] == pd.Timestamp("2011-06-30") and abs(eqv["EW"].iloc[0] - 1e4) < 1e-6, f"window and members: {sm['note']} {eqv.index[-1]}")
            ck(set(sm["windows"]) >= {"E1", "EW", "SPY", *NEIGHBOURS} and "calls" in set(tr["pressed"]) and (tr["entry_date"] > "1998-07-01").all() and "nan" not in out, "a full run writes its result, with calls in it")
            ck(all(abs(1e4 + tr[tr.line == k]["pnl"].sum() - v) < 0.01 for k, v in sm["end"].items() if k in ("D0", "DP", "E1", "E1F")), "profits of all trades add up to the account")
            ck(sm["end"]["E1F"] != sm["end"]["E1"], "part-contracts are a different line")
            d0 = tr[tr.line == "D0"].iloc[0]
            ck(abs(d0["paid"] - d0["shares0"] * d0["entry"] * 1.001) < 0.01, "the era's higher cost is charged")
            first = (Path(td) / "d/summary.json").read_text()
            ck(go()[0] == 0 and (Path(td) / "d/summary.json").read_text() == first and list((Path(td) / "l").glob("rerun_*.md")), "a second run writes only a re-run page")
    finally:
        sl.load_membership, bd.fetch_prices, bd._vix, sl.sector_map = keep
        g["OUT_DATA"], g["OUT_LOGS"], g["REF"] = dirs
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r = selftest()
        print(json.dumps(r, indent=1))
        sys.exit(0 if r["ok"] else 1)
    sys.exit(main())
