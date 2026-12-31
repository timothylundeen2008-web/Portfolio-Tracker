"""panic_lab.py  (v1.0 — 2026-12-31)
─────────────────────────────────────
After a market panic, do the most volatile large stocks beat the market? On data that includes companies that later failed
(Ken French library, monthly from July 1963). Rules and bars are pre-registered in claude/panic_lab_2026-12-31.md.

  SW   in the market; for 12 months after a panic month-end, in the wildest fifth of the two largest size groups (judged)
  LV   the market with borrowed money to the basket's own market sensitivity, same months · CA  the basket, T-bills otherwise (shown)

The library's files are read at run time and never saved. A second run writes only a re-run page.

Run:  python panic_lab.py             (Actions, "Panic Lab", manual)
      python panic_lab.py --selftest
"""
from __future__ import annotations

import io
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

import book_d as bd
import oos_lab as oos

VERSION = "v1.0"
PORTS = oos.FRENCH + "25_Portfolios_ME_VAR_5x5_CSV.zip"
START, SPLIT = pd.Period("1963-07", "M"), pd.Period("1998-01", "M")
BASE = {"line": 0.15, "hold": 12, "sizes": (4, 5), "wait": False}
NEIGHBOURS = {"panic line 10%": {"line": 0.10}, "panic line 20%": {"line": 0.20}, "hold 6 months": {"hold": 6}, "hold 18 months": {"hold": 18}, "largest size fifth only": {"sizes": (5,)},
              "wait for a rising month": {"wait": True}}
SWITCH, MONTHLY = 0.0030, 0.0010
BAR = {"panics": (5, 4), "extra": 0.50, "share": 0.60, "p": 0.10, "dd": 5.0, "stable": 5}
TRIES, SEED = 5000, 12
TRIALS = 1 + len(NEIGHBOURS)
BLOCKS = ("1963-97 (unseen)", "1998 on")
OUT_DATA, OUT_LOGS = Path("data/panic_lab"), Path("logs/panic_lab")


# ── reading ─────────────────────────────────────────────────────────────────

def parse_ports(text: str) -> pd.DataFrame:
    """The monthly value-weighted block of the 25 size x volatility portfolios -> decimals, columns (size 1-5, volatility 1-5)."""
    lines = text.splitlines()
    ats = [i for i, x in enumerate(lines) if re.search(r"value[\s-]+weight", x, re.I) and re.search(r"monthly", x, re.I)]
    if not ats:
        raise ValueError("no monthly value-weighted block")
    hd = next((i for at in ats for i in range(at + 1, min(at + 6, len(lines))) if len([p for p in lines[i].split(",") if p.strip()]) == 25), None)
    if hd is None:
        raise ValueError("the header does not have 25 columns")
    names = [p.strip().upper() for p in lines[hd].split(",") if p.strip()]
    if not (names[0].startswith("SMALL") and "LO" in names[0] and names[4].startswith("SMALL") and "HI" in names[4] and names[20].startswith("BIG") and "LO" in names[20] and names[24].startswith("BIG") and "HI" in names[24] and "VAR" in names[24]):
        raise ValueError(f"unexpected column order: {names[0]}, {names[4]}, {names[20]}, {names[24]}")
    rows = {}
    for ln in lines[hd + 1:]:
        p = [x.strip() for x in ln.split(",")]
        if not re.fullmatch(r"\d{6}", p[0]):
            break
        if len(p) != 26:
            raise ValueError(f"{p[0]}: {len(p) - 1} values")
        rows[pd.Period(p[0], "M")] = [float(x) for x in p[1:]]
    d = pd.DataFrame.from_dict(rows, orient="index", columns=pd.MultiIndex.from_product([range(1, 6), range(1, 6)]))
    return d.where(d > -99.0) / 100.0


def monthly(ff3: pd.DataFrame) -> pd.DataFrame:
    """Daily market and T-bill returns -> by month: market, T-bill, and how far below its 252-session high the market closed."""
    r, rf = (ff3["Mkt-RF"] + ff3["RF"]) / 100.0, ff3["RF"] / 100.0
    lv = (1 + r).cumprod()
    dd = lv / lv.rolling(252, min_periods=1).max() - 1
    m = r.index.to_period("M")
    return pd.DataFrame({"mkt": (1 + r).groupby(m).prod() - 1, "rf": (1 + rf).groupby(m).prod() - 1, "dd": dd.groupby(m).last(), "days": r.groupby(m).size()})


# ── the rule ────────────────────────────────────────────────────────────────

def in_basket(sig: np.ndarray, hold: int, start_ok: np.ndarray = None) -> tuple:
    """sig[t] = panic at the end of month t. -> (True where month t is spent in the basket, [months whose end started a stay])."""
    n = len(sig)
    on, starts, until = np.zeros(n, bool), [], -1
    for t in range(n):
        on[t] = t <= until
        if t >= until and sig[t]:
            starts.append(t)
            until = t + hold
    return on, starts


def signal(M: pd.DataFrame, line: float, wait: bool) -> np.ndarray:
    s = (M["dd"] <= -line).to_numpy()
    if not wait:
        return s
    up, armed, out = (M["mkt"] > 0).to_numpy(), False, np.zeros(len(s), bool)
    for t in range(len(s)):
        if armed and up[t]:                                       # the panic came at an earlier month-end; this month the market rose
            out[t], armed = True, False
        elif s[t]:
            armed = True
    return out


def basket(B: pd.DataFrame, sizes: tuple) -> pd.Series:
    return sum(B[(s, 5)] for s in sizes) / len(sizes)


def book(on: np.ndarray, b: np.ndarray, other: np.ndarray) -> np.ndarray:
    """Monthly returns after costs: the basket when `on`, else `other`."""
    sw = np.r_[on[0], on[1:] != on[:-1]]
    return (1 + np.where(on, b - MONTHLY, other)) * (1 - np.where(sw, SWITCH, 0.0)) - 1


def beta(b: pd.Series, M: pd.DataFrame) -> pd.Series:
    """The basket's market sensitivity over the last 60 months, known the month before (36 at least)."""
    x, y = M["mkt"] - M["rf"], b - M["rf"]
    return (y.rolling(60, min_periods=36).cov(x) / x.rolling(60, min_periods=36).var()).shift(1).fillna(1.5).clip(1.0, 3.0)


def cagr(r: np.ndarray) -> float:
    return float((np.prod(1 + r) ** (12 / len(r)) - 1) * 100) if len(r) else float("nan")


def fall(r: np.ndarray) -> float:
    v = np.r_[1.0, np.cumprod(1 + r)]
    return float((v / np.maximum.accumulate(v) - 1).min() * 100)


def blocks(idx) -> dict:
    cut = int((idx < SPLIT).sum())
    return {"all": slice(None), BLOCKS[0]: slice(0, cut), BLOCKS[1]: slice(cut, None)}


def lucky(on: np.ndarray, b: np.ndarray, m: np.ndarray, tries: int = TRIES, seed: int = SEED) -> float:
    """Share of random shifts of the whole panic calendar that do at least as well. Shifts keep the number, length and spacing of stays."""
    n, real = len(on), np.log1p(book(on, b, m)).sum()
    k = np.random.default_rng(seed).integers(1, n, tries)
    return float((1 + sum(np.log1p(book(np.roll(on, j), b, m)).sum() >= real - 1e-12 for j in k)) / (tries + 1))


def run_line(M: pd.DataFrame, B: pd.DataFrame, cfg: dict) -> dict:
    g = {**BASE, **cfg}
    b, m, rf = basket(B, g["sizes"]).to_numpy(), M["mkt"].to_numpy(), M["rf"].to_numpy()
    on, st = in_basket(signal(M, g["line"], g["wait"]), g["hold"])
    return {"on": on, "starts": st, "b": b, "SW": book(on, b, m), "CA": book(on, b, rf), "hold": g["hold"]}


def episodes(M: pd.DataFrame, r: dict) -> pd.DataFrame:
    rows = []
    for t in r["starts"]:
        s = slice(t + 1, t + 1 + r["hold"])
        if len(M.iloc[s]) == 0:
            continue
        one = lambda x: float(np.prod(1 + x) - 1)
        rows.append({"panic": str(M.index[t]), "block": BLOCKS[int(M.index[t] >= SPLIT)], "below": float(M["dd"].iloc[t]), "months": len(M.iloc[s]), "fresh": bool(not r["on"][t]), "basket": one(r["b"][s] - MONTHLY), "market": one(M["mkt"].to_numpy()[s])})
    return pd.DataFrame(rows, columns=["panic", "block", "below", "months", "fresh", "basket", "market"])


def study(M: pd.DataFrame, B: pd.DataFrame) -> dict:
    M = M.loc[B.index]
    r, bl = run_line(M, B, {}), blocks(M.index)
    m, E = M["mkt"].to_numpy(), episodes(M, run_line(M, B, {}))
    be = beta(pd.Series(r["b"], index=M.index), M).to_numpy()
    lev = book(r["on"], be * m - (be - 1) * M["rf"].to_numpy() + MONTHLY, m)      # no monthly re-forming cost: it is one index
    lines = {"SW": r["SW"], "MKT": m, "LV": lev, "CA": r["CA"], "WILD": r["b"] - MONTHLY}
    stat = {n: {**{k: cagr(x[s]) for k, s in bl.items()}, "fall": fall(x)} for n, x in lines.items()}
    nb = {n: {k: cagr(run_line(M, B, c)["SW"][s]) for k, s in bl.items()} for n, c in NEIGHBOURS.items()}
    p = lucky(r["on"], r["b"], m)
    whole = E[E["months"] == BASE["hold"]]
    u = whole[whole["block"] == BLOCKS[0]]
    share = float((u["basket"] > u["market"]).mean()) if len(u) else 0.0
    n = [int(((E["block"] == x) & E["fresh"]).sum()) for x in BLOCKS]
    why = []
    if n[0] < BAR["panics"][0] or n[1] < BAR["panics"][1]:
        why.append(f"too few panics ({n[0]} and {n[1]})")
    bad = [x for x in BLOCKS if not stat["SW"][x] > stat["MKT"][x]]
    if bad:
        why.append("does not beat the market in " + " or ".join(bad))
    if not stat["SW"]["all"] >= stat["MKT"]["all"] + BAR["extra"]:
        why.append(f"only {stat['SW']['all'] - stat['MKT']['all']:+.2f} points a year against the market over the whole period")
    bad = [x for x in ("all", *BLOCKS) if not stat["SW"][x] > stat["LV"][x]]
    if bad:
        why.append("borrowing to hold more of the market did as well (" + ", ".join("whole period" if x == "all" else x for x in bad) + ")")
    if not share >= BAR["share"]:
        why.append(f"the basket beat the market after only {share:.0%} of the unseen panics")
    if not p < BAR["p"]:
        why.append(f"random dates do as well {p:.0%} of the time")
    if not stat["SW"]["fall"] >= stat["LV"]["fall"] - BAR["dd"]:
        why.append(f"worst fall {stat['SW']['fall']:.0f}% against {stat['LV']['fall']:.0f}% for the market on borrowed money")
    return {"lines": lines, "pass": not why, "why": why, "stat": stat, "nb": nb, "steady": sum(x["all"] > stat["MKT"]["all"] for x in nb.values()), "p": p, "share": share, "panics": n, "episodes": E, "beta": float(be[r["on"]].mean()) if r["on"].any() else float("nan"),
            "months_in": float(r["on"].mean()), "first": str(M.index[0]), "last": str(M.index[-1]), "now": float(M["dd"].iloc[-1])}


def render(R: dict, stamp: str, rerun: bool) -> str:
    S, pc = R["stat"], lambda v: "—" if not np.isfinite(v) else f"{v:.1f}%"
    word = {"SW": "**Market, wild stocks after a panic (judged)**", "MKT": "The whole market, always", "LV": "Market, more market on borrowed money after a panic", "CA": "Wild stocks after a panic, T-bills otherwise", "WILD": "Wild stocks, always"}
    L = [f"# Panic basket test, {R['first']} to {R['last']} ({stamp}, {VERSION})", ""]
    if rerun:
        L += ["**RE-RUN: the first run's verdict stands. This page is for information only.**", ""]
    L += [f"## {'PASSES' if R['pass'] else 'FAILS'}", "", "- " + ("Meets every bar." if R["pass"] else "; ".join(R["why"]) + "."),
          f"- {R['steady']} of {len(NEIGHBOURS)} nearby settings beat the market ({'STABLE' if R['steady'] >= BAR['stable'] else 'NOT STABLE'}). Random dates did as well {R['p']:.1%} of the time.",
          "- " + ("**Borrowing to hold more of the market after a panic did as well or better, so the wild stocks themselves add nothing.**" if S["LV"]["all"] >= S["SW"]["all"] else f"It made {S['SW']['all'] - S['LV']['all']:.1f} points a year more than borrowing to hold more of the market at the same times.") + f" Worst fall {S['SW']['fall']:.0f}%, against {S['MKT']['fall']:.0f}% for the market.",
          f"- {R['panics'][0]} separate panics before 1998, {R['panics'][1]} since. The basket beat the market after {R['share']:.0%} of the earlier ones. In the basket {R['months_in']:.0%} of the time.", "",
          f"| Line | Return a year | {BLOCKS[0]} | {BLOCKS[1]} | Worst fall (month-ends) |", "|---|---|---|---|---|"]
    L += [f"| {word[n]} | {pc(S[n]['all'])} | {pc(S[n][BLOCKS[0]])} | {pc(S[n][BLOCKS[1]])} | {pc(S[n]['fall'])} |" for n in word]
    L += ["", f"After a panic the basket moved about {R['beta']:.1f} times as much as the market. The borrowed-money line pays only the T-bill rate for its loan, which flatters it.", "",
          "## Every panic", "", "| Panic at the end of | Market below its 1-year high | Basket, next 12 months | Market | Difference |", "|---|---|---|---|---|"]
    L += [f"| {e.panic} | {e.below:.0%} | {e.basket:+.0%} | {e.market:+.0%} | {(e.basket - e.market) * 100:+.0f} points{'' if e.months == BASE['hold'] else f' ({e.months} months so far)'}{'' if e.fresh else ', follows straight on from the row above'} |" for e in R["episodes"].itertuples()]
    L += ["", "## Nearby settings", "", f"| Setting | Return a year | {BLOCKS[0]} | {BLOCKS[1]} |", "|---|---|---|---|"] + [f"| {n} | {pc(x['all'])} | {pc(x[BLOCKS[0]])} | {pc(x[BLOCKS[1]])} |" for n, x in R["nb"].items()]
    L += ["", "## Limits", "", "- Companies that failed are included. Costs are estimates; before the 1990s real ones were higher.", "- A dozen or so panics is few. Several came close together, so they are not fully separate cases.",
          "- Month-end data: falls inside a month are not seen.", f"- At {R['last']} the market was {-R['now']:.0%} below its 1-year high (a panic is 15%).", "",
          f"Trials: {TRIALS} in this run. Data: Kenneth R. French Data Library. Research, not personalized advice.", ""]
    return "\n".join(L)


def main(get=None, pause: float = 10.0) -> int:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    get = get or oos.http_get
    try:
        B = parse_ports(oos.unzip_text(oos.fetch_source(get, "ports", pause=pause, url=PORTS)))
        ff = oos.parse_french(oos.unzip_text(oos.fetch_source(get, "ff3", pause=pause)), ("Mkt-RF", "RF"))
        M = monthly(ff)
        idx = B.index[(B.index >= START) & (B.index <= M.index[-1])]
        if M["days"].iloc[-1] < 15 and idx[-1] == M.index[-1]:
            idx = idx[:-1]                                        # a month still in progress
        B = B.loc[idx, [(4, 5), (5, 5)]]
        if idx[0] != START or len(idx) != (idx[-1] - idx[0]).n + 1 or len(idx) < 720 or B.isna().any().any() or M.loc[idx, ["mkt", "rf"]].isna().any().any() or (M["days"].loc[idx] < 14).any():
            raise ValueError(f"months missing between {idx[0]} and {idx[-1]} ({len(idx)})")
        c = np.corrcoef(B[(5, 5)], M["mkt"].loc[idx])[0, 1]
        if not c > 0.75:
            raise ValueError(f"the basket does not move with the market (correlation {c:.2f})")
    except Exception as e:
        print(f"[panic_lab] DATA FAILURE: {type(e).__name__}: {e}. Nothing written, no trial spent.")
        return 1
    R = study(M, B)
    rerun = (OUT_DATA / "summary.json").exists()
    md = render(R, stamp, rerun)
    OUT_LOGS.mkdir(parents=True, exist_ok=True)
    if rerun:
        (OUT_LOGS / f"rerun_{stamp}.md").write_text(md)
        print(md)
        return 0
    OUT_DATA.mkdir(parents=True, exist_ok=True)
    (OUT_LOGS / f"{stamp}_report.md").write_text(md)
    (OUT_DATA / "summary.json").write_text(json.dumps({"version": VERSION, "date": stamp, "trials": TRIALS, **{k: v for k, v in R.items() if k not in ("episodes", "lines")}, "episodes": R["episodes"].to_dict("records")}, indent=1, default=bd._plain))
    print(md)
    return 0


# ── selftest ────────────────────────────────────────────────────────────────

def selftest() -> dict:
    import contextlib
    import tempfile
    f = []
    ck = lambda ok, m: None if ok else f.append(m)
    on, st = in_basket(np.array([0, 1, 1, 0, 0, 1, 0, 0], bool), 3)
    ck(list(on) == [False, False, True, True, True, False, True, True] and st == [1, 5], f"buy the month after, hold three: {list(on)} {st}")
    on, st = in_basket(np.array([1, 0, 0, 1, 0, 0, 0, 0], bool), 3)
    ck(list(on) == [False] + [True] * 6 + [False] and st == [0, 3], f"a panic at the last month-end of a stay carries on: {list(on)}")
    ck(list(in_basket(np.array([1, 1, 0, 0, 0], bool), 2)[0]) == [False, True, True, False, False], "a panic in the middle of a stay changes nothing")
    r = book(np.array([False, True, True, False]), np.array([.1, .1, .1, .1]), np.zeros(4))
    ck(np.allclose(r, [0, 1.099 * 0.997 - 1, 0.099, 0.997 - 1]), f"costs: {r}")
    M0 = pd.DataFrame({"dd": [0, -.2, -.2, -.1, -.1], "mkt": [.01, -.1, -.02, .03, .02]})
    ck(list(signal(M0, .15, False)) == [False, True, True, False, False] and list(signal(M0, .15, True)) == [False, False, False, True, False], "wait for the first rising month")
    ck(abs(cagr(np.full(24, 0.01)) - (1.01 ** 12 - 1) * 100) < 1e-9 and abs(fall(np.array([.1, -.5, .2])) + 50) < 1e-9 and abs(fall(np.array([-.2, .1])) + 20) < 1e-9, "return and worst fall")
    d = pd.bdate_range("2000-01-03", "2001-12-31")
    x = pd.Series(0.05, index=d); x[d == "2001-03-30"] = -20.0
    m = monthly(pd.DataFrame({"Mkt-RF": x - 0.01, "RF": 0.01}))
    lv = (1 + x / 100).cumprod()
    y9 = pd.Series(0.0, index=pd.bdate_range("2000-01-03", periods=600)); y9.iloc[10] = 50.0; y9.iloc[11:300] = -0.05
    ck(monthly(pd.DataFrame({"Mkt-RF": y9, "RF": 0.0}))["dd"].iloc[-1] == 0, "the high is the last 252 sessions', not older")
    ck(abs(m["dd"]["2001-03"] - (lv["2001-03-30"] / lv["2001-03-29"] - 1)) < 1e-12 and abs(m["mkt"]["2001-02"] - (1.0005 ** (d.to_period("M") == "2001-02").sum() - 1)) < 1e-12 and m["dd"]["2001-02"] == 0, "months from days")
    # made-up library files
    per = pd.period_range("1963-07", "2026-10", freq="M")
    g = np.random.default_rng(3)
    days = pd.bdate_range("1962-07-02", "2026-10-30")
    mk = g.normal(0.0005, 0.007, len(days))
    for a in ("1966-05-02", "1970-02-02", "1974-04-01", "1982-03-01", "1987-10-01", "1990-08-01", "1998-08-03", "2001-08-01", "2008-09-01", "2020-03-02", "2022-05-02"):
        k = days.searchsorted(pd.Timestamp(a))
        mk[k:k + 20] -= 0.012
    dm = pd.Series(mk, index=days)
    def files(edge, cut=None):
        M = (1 + dm).groupby(dm.index.to_period("M")).prod() - 1
        lv_ = (1 + dm).cumprod()
        pan = ((lv_ / lv_.rolling(252, min_periods=1).max() - 1).groupby(dm.index.to_period("M")).last() <= -0.15)
        aft = pan.astype(float).rolling(12, min_periods=1).max().shift(1).fillna(0).reindex(per)
        w = 1.4 * M.reindex(per) - 0.004 + edge * aft + np.random.default_rng(5).normal(0, 0.01, len(per))
        names = [f"{'SMALL' if s == 1 else 'BIG' if s == 5 else f'ME{s}'} {'LoVAR' if v == 1 else 'HiVAR' if v == 5 else f'VAR{v}'}" for s in range(1, 6) for v in range(1, 6)]
        rows = [f"{p.strftime('%Y%m')}," + ",".join(f"{(w[p] if (j % 5 == 4 and j > 14) else M[p]) * 100:9.4f}" for j in range(25)) for p in (per if cut is None else per[per != cut])]
        txt = "\n".join(["This file was created by using the 202610 CRSP database.", "", "  Average Value Weighted Returns -- Monthly", "," + ",".join(names), *rows, "", "  Average Equal Weighted Returns -- Monthly", "," + ",".join(names), *[r_.replace(".", "9.", 1) for r_ in rows[:5]]])
        ff_ = "\n".join(["x", ",Mkt-RF,SMB,HML,RF", *[f"{a_.strftime('%Y%m%d')},{v_ * 100 - 0.01:.4f},0,0,0.010" for a_, v_ in dm.items()]])
        return lambda url: oos._zip(txt) if "ME_VAR" in url else oos._zip(ff_)
    P = parse_ports(oos.unzip_text(files(0)("ME_VAR")))
    ck(P.shape == (len(per), 25) and abs(P[(5, 5)].iloc[0] - P[(4, 5)].iloc[0]) < 1e-9 and P[(5, 4)].iloc[0] != P[(5, 5)].iloc[0] and P.index[-1] == per[-1], f"the value-weighted monthly block only: {P.shape}")
    for bad, w_ in ((lambda t: t.replace("BIG HiVAR", "BIG VAR4x"), "column order"), (lambda t: t.replace("Average Value Weighted Returns -- Monthly", "Average Value Weighted Returns -- Annual"), "no monthly block"), (lambda t: t.replace("\n197001,", "\n197001,1.0,"), "too many values")):
        try:
            parse_ports(bad(oos.unzip_text(files(0)("ME_VAR")))); f.append(f"must refuse: {w_}")
        except ValueError:
            pass
    n_ = len(per)
    MM = monthly(pd.DataFrame({"Mkt-RF": dm * 100 - 0.01, "RF": 0.01})).loc[per]
    E1 = episodes(MM, run_line(MM, P, {}))
    e0 = E1.iloc[2]
    i0 = per.get_loc(pd.Period(e0["panic"], "M"))
    ck(abs(e0["market"] - (np.prod(1 + MM["mkt"].to_numpy()[i0 + 1:i0 + 13]) - 1)) < 1e-12 and abs(e0["basket"] - (np.prod(1 + basket(P, (4, 5)).to_numpy()[i0 + 1:i0 + 13] - MONTHLY) - 1)) < 1e-12 and e0["below"] <= -0.15, "one panic by hand")
    be = beta(basket(P, (4, 5)), MM)
    xx, yy = (MM["mkt"] - MM["rf"]).to_numpy()[140:200], (basket(P, (4, 5)) - MM["rf"]).to_numpy()[140:200]
    ck(abs(be.iloc[200] - np.cov(yy, xx)[0, 1] / np.var(xx, ddof=1)) < 1e-9, "sensitivity by hand, from the 60 months before")
    lon = run_line(MM, P, {})["on"]
    q0 = int(np.flatnonzero(lon)[40])
    ck(abs(study(MM, P)["lines"]["LV"][q0] - (be.iloc[q0] * MM["mkt"].iloc[q0] - (be.iloc[q0] - 1) * MM["rf"].iloc[q0])) < 1e-12, "the borrowed-money line by hand")
    ck(list(blocks(per)) == ["all", *BLOCKS] and per[blocks(per)[BLOCKS[1]]][0] == SPLIT and per[blocks(per)[BLOCKS[0]]][-1] == SPLIT - 1, "1998-01 belongs to the later block")
    two = episodes(pd.DataFrame({"dd": [0, -.2] + [-.2] * 13 + [0] * 12, "mkt": 0.01}, index=pd.period_range("1980-01", periods=27, freq="M")), {"starts": [1, 13], "on": np.array([False, False] + [True] * 24 + [False]), "b": np.zeros(27), "hold": 12})
    ck(list(two["fresh"]) == [True, False], "one long bear market counts once")
    ck(NEIGHBOURS["wait for a rising month"] == {"wait": True} and (signal(MM, .15, True) != signal(MM, .15, False)).any(), "the waiting line waits")
    ck(1.25 < be.iloc[100:].mean() < 1.55 and be.iloc[5] == 1.5, f"market sensitivity: {be.iloc[100:].mean():.2f}")
    b2 = basket(P, (4, 5)).copy(); b2.iloc[300:] = 0.5
    ck(np.allclose(beta(b2, MM).iloc[:301], be.iloc[:301]), "sensitivity uses earlier months only")
    good, none = study(MM, parse_ports(oos.unzip_text(files(0.02)("ME_VAR")))), study(MM, P)
    ck(good["pass"] and good["steady"] >= 5 and good["p"] < 0.01, f"a real edge after panics passes: {good['why']} {good['p']}")
    MB = MM.assign(mkt=MM["mkt"] + np.where(good["lines"]["SW"] != MM["mkt"].to_numpy(), 0.03, 0))      # the market itself rebounds; the wild stocks only move more
    PB = parse_ports(oos.unzip_text(files(0.02)("ME_VAR")))
    for v_ in (4, 5):
        for s_ in (4, 5):
            PB[(s_, v_)] = MB["rf"] + 1.7 * (MB["mkt"] - MB["rf"]) if (s_, v_) in PB else 0
    rb = study(MB, PB)
    ck(not rb["pass"] and any("borrowing" in q for q in rb["why"]), f"wild stocks that only move more do not pass: {rb['why']}")
    ck(not none["pass"], f"no edge fails: {none['why']}")
    ck(set(good["stat"]) == {"SW", "MKT", "LV", "CA", "WILD"} and abs(good["stat"]["MKT"]["all"] - cagr(MM["mkt"].to_numpy())) < 1e-9, "the lines")
    # every bar alone
    gg, keep = globals(), dict(BAR)
    for k_, v_, w_ in (("panics", (99, 0), "too few"), ("panics", (0, 99), "too few"), ("extra", 99.0, "over the whole period"), ("share", 1.01, "unseen panics"), ("p", 0.0, "random dates"), ("dd", -99.0, "worst fall")):
        BAR[k_] = v_
        q = study(MM, parse_ports(oos.unzip_text(files(0.02)("ME_VAR"))))
        ck(not q["pass"] and len(q["why"]) == 1 and w_ in q["why"][0], f"bar '{w_}' alone: {q['why']}")
        BAR.update(keep)
    worse = parse_ports(oos.unzip_text(files(0.02)("ME_VAR")))
    worse.loc[worse.index < SPLIT] = P.loc[P.index < SPLIT] - 0.02
    ck(any("does not beat the market in 1963-97 (unseen)" in w_ for w_ in study(MM, worse)["why"]), "an edge only since 1998 fails")
    rng_ = np.random.default_rng(8)
    ps = [lucky(np.roll(in_basket(signal(MM, .15, False), 12)[0], int(s_)), basket(P, (4, 5)).to_numpy(), MM["mkt"].to_numpy(), 200) for s_ in rng_.integers(1, n_, 40)]
    ck(0.25 < np.mean(ps) < 0.75, f"random dates look random: {np.mean(ps):.2f}")
    dirs = (gg["OUT_DATA"], gg["OUT_LOGS"])
    try:
        with tempfile.TemporaryDirectory() as td:
            gg["OUT_DATA"], gg["OUT_LOGS"] = Path(td) / "d", Path(td) / "l"
            def go(get):
                with contextlib.redirect_stdout(io.StringIO()) as so:
                    return main(get, 0), so.getvalue()
            def down(url):
                raise OSError("down")
            ck(go(down)[0] == 1 and go(files(0.02, pd.Period("1980-05", "M")))[0] == 1 and not (Path(td) / "d").exists(), "a failed download or a missing month: nothing written")
            odd = lambda url: files(0.02)(url) if "ME_VAR" not in url else oos._zip("\n".join(z_ if not z_[:6].isdigit() else z_[:7] + ",".join(f"{v_:.2f}" for v_ in np.random.default_rng(int(z_[:6])).normal(0, 5, 25)) for z_ in oos.unzip_text(files(0.02)(url)).splitlines()))
            ck(go(odd)[0] == 1 and not (Path(td) / "d").exists(), "a basket that does not move with the market is refused")
            rc, out = go(files(0.02))
            one = (Path(td) / "d/summary.json").read_text()
            ck(rc == 0 and "## PASSES" in out and "nan" not in out and json.loads(one)["pass"], f"a full run: {rc} {[x_ for x_ in out.splitlines() if 'nan' in x_][:3]}")
            ck(go(files(0.0))[0] == 0 and (Path(td) / "d/summary.json").read_text() == one and list((Path(td) / "l").glob("rerun_*.md")), "a second run writes only a re-run page")
            gg["_demo"] = out
    finally:
        gg["OUT_DATA"], gg["OUT_LOGS"] = dirs
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r = selftest()
        print(json.dumps(r, indent=1))
        sys.exit(0 if r["ok"] else 1)
    sys.exit(main())
