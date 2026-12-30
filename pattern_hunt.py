"""pattern_hunt.py  (v1.0 — 2026-12-29)
────────────────────────────────────────
What did charts look like before the big moves? Price and volume only; none of the books' rules. Pre-registered in
claude/pattern_hunt_2026-12-29.md.

  Needle     bought at the next open, closes at double within 252 sessions before closing 25% down
  Lookalikes stocks of the same month and the same tenth of volatility (the last month, quarter and year together). Lift = needles found / needles expected among them
  Search     single measures, pairs, shapes and one blend, on month-ends of 2007-2018 only; at most 20 candidates
  Confirm    1998-07..2005-12 AND 2020..2025, untouched until the candidates are fixed
  Shown only stocks trading today that were never S&P 500 members, 2012-2025

A second run writes only logs/pattern_hunt/rerun_<date>.md. When the data check fails nothing is written.

Run:  python pattern_hunt.py             (Actions, "Pattern Hunt", manual)
      python pattern_hunt.py --selftest
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

import numpy as np
import pandas as pd

import book_d as bd
import book_d_lab2 as l2
import stock_lab as sl

VERSION = "v1.0"
FETCH, FETCH_WIDE = "1993-01-04", "2006-06-01"
SETS = {"discovery": ("2007-01-01", "2018-12-31"), "early": ("1998-07-01", "2005-12-31"), "late": ("2020-01-01", "2025-12-31")}
WIDE = ("2012-01-01", "2025-12-31")
CONFIRM = ("early", "late")
H, UP, DOWN, CAP = 252, 2.0, 0.75, 3.0
HIST, MIN_AHEAD, JUMP = 315, 245, 1.75
SPLITS = (1 / 2, 1 / 3, 1 / 4, 1 / 5, 1 / 10)                     # a one-day fall this exact (within 1%) is taken for an unrecorded split
GROUPS = 10
LONG = ("3 years", "5 years", "5-year", "2-year", "2 years")       # measures that look back more than a year
BAR = {"needles": 40, "lift": 1.3, "stocks": 10, "p": 0.05}
SEND = {"single": 8, "pair": 8, "shape": 3}
SAME = 0.5
SHAPES, SHAPE_PTS, SEED = 30, 51, 7
BLEND_TOP, RIDGE = 0.05, 0.01
MIN_REF, MIN_SPLIT, MIN_WIDE, MIN_OBS = 0.95, 0.25, 0.80, 5000
# Members whose old prices belong to a merger partner count from the date the listed company is the member itself.
OWN_FROM = {"CB": "2016-02-01", "PLD": "2011-07-01", "DD": "2019-07-01", "JCI": "2016-10-01", "FTI": "2017-02-01", "IR": "2020-03-03"}
OUT_DATA, OUT_LOGS, WIDE_LIST = Path("data/pattern_hunt"), Path("logs/pattern_hunt"), Path("data/book_d_wide/universe.csv")


# ── the measures: price and volume up to and including the snapshot day ─────

def measures(O, Hi, L, C, V, m: pd.Series, sector: dict, inside=None) -> Iterator[tuple]:
    """Yields (name, frame of sessions x stocks). Each row uses only that day and earlier. `inside` = who was a
    member that day: sector peers are members only, since later members were often already rising."""
    roll = lambda x, n: x.rolling(n, min_periods=int(n * 0.8))
    lr = np.log(C / C.shift(1))
    mr = np.log(m / m.shift(1))
    for n, w in ((5, "1 week"), (21, "1 month"), (63, "3 months"), (126, "6 months"), (252, "1 year"), (756, "3 years"), (1260, "5 years")):
        yield f"gain over {w}", C / C.shift(n) - 1
    yield "gain over 1 year, last month left out", C.shift(21) / C.shift(252) - 1
    yield "speed-up (3 months against the 9 before)", np.log(C / C.shift(63)) - np.log(C.shift(63) / C.shift(252)) / 3
    hi1, lo1 = roll(C, 252).max(), roll(C, 252).min()
    yield "closeness to the 1-year high", C / hi1
    yield "height above the 1-year low", C / lo1
    yield "closeness to the 5-year high", C / roll(C, 1260).max()
    yield "closeness to the 3-month high", C / roll(C, 63).max()
    yield "sessions since the 1-year high", _since(C, 252, True)
    yield "sessions since the 1-year low", _since(C, 252, False)
    old = C.shift(21)
    yield "width of the 2-year base (last month left out)", np.log(roll(old, 504).max() / roll(old, 504).min())
    yield "break above the 2-year base", C / roll(old, 504).max()
    yield "price against its 50-day average", C / roll(C, 50).mean()
    yield "price against its 200-day average", C / roll(C, 200).mean()
    v21, v252 = roll(lr, 21).std(), roll(lr, 252).std()
    yield "quietness: 1-month against 1-year swings", v21 / v252
    yield "quietness: 1-month swings against its own 2 years", (v21 - roll(v21, 504).min()) / (roll(v21, 504).max() - roll(v21, 504).min())
    tr = np.maximum(Hi, C.shift(1)) - np.minimum(L, C.shift(1))
    yield "daily range: 2 weeks against 3 months", roll(tr / C, 10).mean() / roll(tr / C, 63).mean()
    yield "tightness of the last 5 weekly closes", (pd.concat([np.log(C.shift(5 * i)) for i in range(5)]).groupby(level=0).std() / v252)
    yield "lopsidedness of daily moves (6 months)", roll(lr, 126).skew()
    yield "biggest up day in 3 months", roll(lr, 63).max() / v252
    yield "biggest down day in 3 months", roll(lr, 63).min() / v252
    gap = np.log(O / C.shift(1))
    yield "share of large up gaps in 3 months", roll((gap > v252).astype(float).where(gap.notna()), 63).mean()
    yield "overnight gains over 3 months", roll(gap, 63).sum()
    yield "daytime gains over 3 months", roll(np.log(C / O), 63).sum()
    yield "where it closes in the day's range (1 month)", roll(((C - L) / (Hi - L)).where(Hi > L), 21).mean()
    up = lr > 0
    yield "volume on up days against down days (50 days)", roll(V.where(up, 0.0), 50).sum() / roll(V.where(lr < 0, 0.0), 50).sum()
    v50 = roll(V, 50).mean()
    yield "volume: 2 weeks against 50 days", roll(V, 10).mean() / v50
    yield "volume dry-up: quietest day in 2 weeks", roll(V, 10).min() / v50
    ago = _since(V, 63, True).to_numpy()
    rowk = np.clip(np.arange(len(V))[:, None] - np.where(np.isfinite(ago), ago, 0).astype(int), 0, None)
    yield "move on the busiest day in 3 months", pd.DataFrame(np.where(np.isfinite(ago), np.take_along_axis(lr.to_numpy(), rowk, axis=0), np.nan), index=C.index, columns=C.columns) / v252
    yield "volume: 3 months against 1 year", roll(V, 63).mean() / roll(V, 252).mean()
    yield "price and volume moving together (3 months)", roll(lr, 63).corr(np.log(V.where(V > 0)))
    rs = C.div(m, axis=0)
    yield "strength line: closeness to its 1-year high", rs / roll(rs, 252).max()
    yield "strength line ahead of price", rs / roll(rs, 252).max() - C / hi1
    ex = lr.sub(mr, axis=0)
    yield "beats the market on its down days (3 months)", roll(ex.mul((mr < 0).astype(float), axis=0), 63).sum()
    yield "beats the market on its up days (3 months)", roll(ex.mul((mr >= 0).astype(float), axis=0), 63).sum()
    M = pd.DataFrame({t: mr for t in C.columns})
    yield "moves with the market (1 year)", roll(lr, 252).corr(M)
    pos = pd.Series(_since(m.to_frame("m"), 252, False)["m"].to_numpy(), index=m.index)
    k = np.arange(len(m)) - pos.fillna(0).to_numpy().astype(int)
    yield "gain since the market's 1-year low", (C / C.ffill(limit=5).to_numpy()[k] - 1).mul(pos.notna().map({True: 1.0, False: np.nan}), axis=0)
    g3, at_hi = C / C.shift(63) - 1, (C >= roll(C, 63).max()).astype(float).where(C.notna())
    sec = pd.Series({t: sector.get(t) for t in C.columns}, dtype=object)
    if sec.notna().any():
        known = sec.dropna()

        def peers(x):                                             # the average of the other stocks in the sector, when there are 5 or more
            out = []
            for _, ix in known.groupby(known).groups.items():
                q = x[list(ix)] if inside is None else x[list(ix)].where(inside[list(ix)])
                have, tot = q.notna(), q.sum(axis=1).to_numpy()[:, None]
                n = have.sum(axis=1).to_numpy()[:, None] - have.astype(int)
                out.append((tot - q.fillna(0.0)) / n.where(n >= 5))   # a stock outside the index is compared with all members
            return pd.concat(out, axis=1).reindex(columns=C.columns)
        pg = peers(g3.clip(-0.9, 3.0))
        yield "sector peers' gain over 3 months", pg
        yield "gain over 3 months against sector peers", g3 - pg
        yield "share of sector peers at a 3-month high", peers(at_hi)


def _since(X: pd.DataFrame, n: int, high: bool) -> pd.DataFrame:
    """Sessions since the highest (lowest) close of the last n sessions; the latest one counts when there are ties."""
    A = X.to_numpy(dtype=float)
    A = np.where(np.isnan(A), -np.inf, A if high else -A)
    out = np.full(A.shape, np.nan)
    if len(A) >= n:
        W = np.lib.stride_tricks.sliding_window_view(A, n, axis=0)
        for a in range(0, len(W), 500):
            out[n - 1 + a:n - 1 + a + 500] = np.argmax(W[a:a + 500, :, ::-1], axis=2)
    ok = X.notna().rolling(n, min_periods=1).sum() >= int(n * 0.8)
    return pd.DataFrame(out, index=X.index, columns=X.columns).where(ok & X.notna())


# ── what happened next ──────────────────────────────────────────────────────

def outcome(O: np.ndarray, C: np.ndarray, k: int) -> tuple:
    """For a buy at the open of session k + 1: (needle, return, fell 25% before doubling, usable) for every stock."""
    W, e = C[k + 1:k + 1 + H], O[k + 1]
    with np.errstate(invalid="ignore", divide="ignore"):
        rel = pd.DataFrame(W / e).ffill().to_numpy()              # a stock that stops trading keeps its last price
        first = lambda hit: np.where(hit.any(axis=0), hit.argmax(axis=0), H + 1)
        up, dn = first(rel >= UP), first(rel <= DOWN)
    at = np.where(dn <= H, np.minimum(dn, len(rel) - 1), len(rel) - 1)
    ret = np.minimum(rel[at, np.arange(rel.shape[1])] - 1, CAP)
    return (up < dn), ret, (dn <= H) & (dn < up), np.isfinite(e) & (e > 0) & np.isfinite(rel[0])


def observations(bars: dict, member: dict, mkt: pd.Series, sector: dict, spans: dict, min_price: float, min_dollars: float) -> tuple:
    """-> (one row per stock and month-end, X measures as frame, paths). `member` = {ticker: bool Series}; mkt sets the calendar."""
    cal, tick = mkt.index, sorted(bars)
    F = {x: pd.DataFrame({t: bars[t][x] for t in tick}).reindex(cal) for x in ("Open", "High", "Low", "Close", "Volume", "Traded")}
    O, Hi, L, C, V = (F[x] for x in ("Open", "High", "Low", "Close", "Volume"))
    ends = pd.Series(np.arange(len(cal)), index=cal).groupby(cal.to_period("M")).last()
    snaps = {}
    for nm, (a, b) in spans.items():
        for k in ends:
            if pd.Timestamp(a) <= cal[k] <= pd.Timestamp(b) and k + 1 + MIN_AHEAD <= len(cal) and k >= HIST:
                snaps[int(k)] = nm
    ks = np.array(sorted(snaps))
    Cn, On = C.to_numpy(dtype=float), O.to_numpy(dtype=float)
    with np.errstate(invalid="ignore", divide="ignore"):
        step = pd.DataFrame(Cn).ffill(limit=10)
        jump = (step / step.shift(1)).to_numpy()
    seen = C.notna().cumsum().to_numpy()
    M = pd.DataFrame({t: member[t].reindex(cal).ffill().fillna(False).astype(bool) for t in tick}).to_numpy()
    dollars = (C * V).rolling(63, min_periods=50).median().to_numpy()
    lr = np.log(C / C.shift(1))
    vol = np.sqrt(sum(lr.rolling(n, min_periods=int(n * 0.8)).var() for n in (21, 63, 252)) / 3).to_numpy()
    with np.errstate(invalid="ignore"):
        split = np.logical_or.reduce([np.abs(jump / q - 1) < 0.01 for q in SPLITS])
        bad = (jump > JUMP) | split
    rows, dropped, lost = [], 0, 0
    for k in ks:
        nd, ret, stopped, ok = outcome(On, Cn, k)
        with np.errstate(invalid="ignore"):
            wild = bad[k - 251:k + 1 + H].any(axis=0) | (On[k + 1] / Cn[k] > JUMP)
        base = ok & M[k] & np.isfinite(Cn[k]) & (F["Traded"].to_numpy()[k] >= min_price) & (seen[k] >= HIST) & np.isfinite(vol[k]) & (vol[k] > 0)
        if min_dollars:
            base &= dollars[k] >= min_dollars
        dropped, lost = dropped + int((base & wild).sum()), lost + int((base & wild & nd).sum())
        old = bad[max(k - 1259, 0):k - 251].any(axis=0)
        j = np.nonzero(base & ~wild)[0]
        rows.append(pd.DataFrame({"k": k, "j": j, "needle": nd[j], "ret": ret[j], "stopped": stopped[j], "vol": vol[k][j], "old": old[j]}))
    D = pd.concat(rows, ignore_index=True)
    D["set"], D["date"], D["ticker"], D["year"] = D["k"].map(snaps), cal[D["k"]], np.array(tick, dtype=object)[D["j"]], cal[D["k"]].year
    D["group"] = np.ceil(D.groupby("k")["vol"].rank(pct=True) * GROUPS).astype(int)
    k_, j_ = D["k"].to_numpy(), D["j"].to_numpy()
    X = {}
    for nm, f in measures(O, Hi, L, C, V, mkt, sector, pd.DataFrame(M, index=cal, columns=tick)):
        x = f.to_numpy(dtype=float)[k_, j_]
        X[nm] = np.where(np.isfinite(x) & ~(D["old"].to_numpy() & any(w in nm for w in LONG)), x, np.nan)
    X = pd.DataFrame(X)
    lc = np.log(C.ffill(limit=10).to_numpy(dtype=float))
    path = np.column_stack([lc[k_ - 5 * i, j_] for i in range(SHAPE_PTS - 1, -1, -1)])
    g = D.groupby(["k", "group"])
    D["exp"], D["exp_ret"] = g["needle"].transform("mean"), g["ret"].transform("mean")
    return D, X, path, (dropped, lost)


# ── the search ──────────────────────────────────────────────────────────────

def corners(D: pd.DataFrame, X: pd.DataFrame) -> tuple:
    """Top and bottom fifth of every measure within its month -> (names, boolean matrix)."""
    r = X.groupby(D["k"].to_numpy()).rank(pct=True)
    names, cols = [], []
    for c in X.columns:
        names += [(c, "high"), (c, "low")]
        cols += [(r[c] > 0.8).to_numpy(), (r[c] <= 0.2).to_numpy()]
    return names, np.column_stack(cols)


def score(D: pd.DataFrame, f: np.ndarray, years=None) -> dict:
    """How a pick did against its lookalikes."""
    d = D[f]
    x = (d["needle"] - d["exp"]).groupby(d["year"]).sum()
    yrs = sorted(D["year"].unique()) if years is None else years
    x = x.reindex(yrs, fill_value=0.0).to_numpy(dtype=float)
    y = (d["ret"] - d["exp_ret"]).groupby(d["year"]).sum().reindex(yrs, fill_value=0.0).to_numpy(dtype=float)
    e = float(d["exp"].sum())
    return {"n": int(len(d)), "needles": int(d["needle"].sum()), "stocks": int(d[d["needle"]]["ticker"].nunique()), "rate": float(d["needle"].mean()) if len(d) else float("nan"),
            "lift": float(d["needle"].sum() / e) if e > 0 else float("nan"), "extra": float((d["ret"] - d["exp_ret"]).mean()) if len(d) else float("nan"),
            "ret": float(d["ret"].mean()) if len(d) else float("nan"), "stopped": float(d["stopped"].mean()) if len(d) else float("nan"), "steady": min(steady(x), steady(y)), "yearly": x.tolist(), "yearly_ret": y.tolist(), "share": float(len(d) / len(D))}


def steady(x: np.ndarray) -> float:
    s = x.std(ddof=1) if len(x) > 1 else 0.0
    return float(x.mean() / s * np.sqrt(len(x))) if s > 0 else 0.0


def luck(x: np.ndarray) -> float:
    """Exact one-sided sign-flip test over whole years."""
    x = np.asarray(x, dtype=float)
    n = len(x)
    if n > 20:
        raise ValueError("too many years for the exact test")
    s = np.zeros(1)
    for v in x:
        s = np.concatenate([s + v, s - v])
    return float((s >= x.sum() - 1e-9).mean())


def holm(p: list) -> list:
    o, out, run = np.argsort(p, kind="stable"), [0.0] * len(p), 0.0
    for i, j in enumerate(o):
        run = max(run, min(1.0, p[j] * (len(p) - i)))
        out[j] = run
    return out


def _good(s: dict) -> bool:
    return s["needles"] >= BAR["needles"] and s["lift"] >= BAR["lift"] and s["extra"] > 0


def _pick(cands: list, taken: list, n: int) -> list:
    """The steadiest first, skipping near-copies. cands = [(steady, name, flags, score)]"""
    out = []
    for st, nm, f, s in sorted(cands, key=lambda c: (-c[0], str(c[1]))):
        if len(out) == n:
            break
        if any((f & g).sum() > SAME * (f | g).sum() for g in taken):
            continue
        out.append((nm, f, s))
        taken.append(f)
    return out


def shapes_fit(path: np.ndarray, k: int = SHAPES, seed: int = SEED, rounds: int = 60) -> np.ndarray:
    Z = _norm(path)
    Z = Z[np.isfinite(Z).all(axis=1)]
    rng = np.random.default_rng(seed)
    c = [Z[rng.integers(len(Z))]]
    d = ((Z - c[0]) ** 2).sum(axis=1)
    for _ in range(k - 1):
        c.append(Z[rng.choice(len(Z), p=d / d.sum())])
        d = np.minimum(d, ((Z - c[-1]) ** 2).sum(axis=1))
    c = np.array(c)
    for _ in range(rounds):
        a = _near(Z, c)
        c2 = np.array([Z[a == i].mean(axis=0) if (a == i).any() else c[i] for i in range(k)])
        if np.allclose(c, c2):
            break
        c = c2
    return c


def _norm(p: np.ndarray) -> np.ndarray:
    with np.errstate(invalid="ignore", divide="ignore"):
        return (p - p.mean(axis=1, keepdims=True)) / p.std(axis=1, keepdims=True)


def _near(Z: np.ndarray, c: np.ndarray) -> np.ndarray:
    return np.argmin((Z ** 2).sum(axis=1)[:, None] - 2 * Z @ c.T + (c ** 2).sum(axis=1)[None, :], axis=1)


def shape_of(path: np.ndarray, c: np.ndarray) -> np.ndarray:
    Z = _norm(path)
    ok = np.isfinite(Z).all(axis=1)
    out = np.full(len(Z), -1)
    out[ok] = _near(Z[ok], c)
    return out


def _ranks(D: pd.DataFrame, X: pd.DataFrame) -> np.ndarray:
    r = X.groupby(D["k"].to_numpy()).rank(pct=True).to_numpy() - 0.5
    r = np.where(np.isfinite(r), r, 0.0)
    return np.column_stack([r, r ** 2 - 1 / 12])


def blend_fit(D: pd.DataFrame, X: pd.DataFrame) -> np.ndarray:
    R, y = _ranks(D, X), (D["needle"] - D["exp"]).to_numpy(dtype=float)
    return np.linalg.solve(R.T @ R + RIDGE * len(R) * np.eye(R.shape[1]), R.T @ y)


def blend_flag(D: pd.DataFrame, X: pd.DataFrame, b: np.ndarray) -> np.ndarray:
    return (pd.Series(_ranks(D, X) @ b).groupby(D["k"].to_numpy()).rank(pct=True, method="first") > 1 - BLEND_TOP).to_numpy()


def search(D: pd.DataFrame, X: pd.DataFrame, path: np.ndarray) -> tuple:
    """Everything here sees the discovery set only. -> (candidates, shapes, blend weights, number of ideas looked at)"""
    if set(D["set"]) != {"discovery"}:
        raise ValueError("the search may only see the discovery set")
    names, F = corners(D, X)
    ex, yrs = (D["needle"] - D["exp"]).to_numpy(dtype=np.float64), D["year"].to_numpy()
    Fd = F.astype(np.float64)
    E = np.stack([Fd[yrs == y].T @ (Fd[yrs == y] * ex[yrs == y][:, None]) for y in np.unique(yrs)])          # years x corner x corner
    hits, want = Fd.T @ (Fd * D["needle"].to_numpy(dtype=float)[:, None]), Fd.T @ (Fd * D["exp"].to_numpy()[:, None])
    er = (D["ret"] - D["exp_ret"]).to_numpy(dtype=np.float64)
    R = np.stack([Fd[yrs == y].T @ (Fd[yrs == y] * er[yrs == y][:, None]) for y in np.unique(yrs)])
    extra = Fd.T @ (Fd * (D["ret"] - D["exp_ret"]).to_numpy()[:, None])
    with np.errstate(invalid="ignore", divide="ignore"):
        st = np.minimum(*(q.mean(axis=0) / q.std(axis=0, ddof=1) * np.sqrt(len(q)) for q in (E, R)))
        ok = (hits >= BAR["needles"]) & (hits / want >= BAR["lift"]) & (extra > 0) & np.isfinite(st)
    n = len(names)
    cand, taken = [], []
    for kind, pairs in (("single", [(i, i) for i in range(n)]), ("pair", [(i, j) for i in range(n) for j in range(i + 1, n) if names[i][0] != names[j][0]])):
        pool = sorted([(float(st[i, j]), i, j) for i, j in pairs if ok[i, j]], key=lambda c: (-c[0], c[1], c[2]))[:400]
        pool = [(s, (names[i],) if i == j else (names[i], names[j]), F[:, i] & F[:, j], None) for s, i, j in pool]
        cand += [{"kind": kind, "what": nm, "discovery": score(D, f)} for nm, f, _ in _pick(pool, taken, SEND[kind])]
    c = shapes_fit(path)
    a = shape_of(path, c)
    pool = []
    for i in range(SHAPES):
        s = score(D, a == i)
        if _good(s):
            pool.append((s["steady"], i, a == i, s))
    cand += [{"kind": "shape", "what": nm, "discovery": s} for nm, f, s in _pick(pool, taken, SEND["shape"])]
    b = blend_fit(D, X)
    cand.append({"kind": "blend", "what": "all", "discovery": score(D, blend_flag(D, X, b))})
    return cand, c, b, n + n * (n - 2) // 2 + SHAPES + 1


def flags(c: dict, D: pd.DataFrame, X: pd.DataFrame, path: np.ndarray, shapes: np.ndarray, b: np.ndarray) -> np.ndarray:
    if c["kind"] == "shape":
        return shape_of(path, shapes) == c["what"]
    if c["kind"] == "blend":
        return blend_flag(D, X, b)
    names, F = corners(D, X[list(dict.fromkeys(m for m, _ in c["what"]))])
    return np.logical_and.reduce([F[:, names.index(tuple(w))] for w in c["what"]])


def confirm(cand: list, parts: dict, shapes: np.ndarray, b: np.ndarray) -> list:
    for c in cand:
        for nm in (*CONFIRM, "wide"):
            if nm in parts:
                c[nm] = score(parts[nm][0], flags(c, *parts[nm], shapes, b))
    for c, p in zip(cand, holm([max(luck([y for s in CONFIRM for y in c[s][v]]) for v in ("yearly", "yearly_ret")) for c in cand])):
        c["p"], why = p, []
        for s, w in (("early", "1998-2005"), ("late", "2020-2025")):
            if not c[s]["lift"] >= BAR["lift"]:
                why.append(f"lift {c[s]['lift']:.2f} in {w}")
            if not c[s]["extra"] > 0:
                why.append(f"average return no better than lookalikes in {w}")
            if c[s]["stocks"] < BAR["stocks"]:
                why.append(f"needles from only {c[s]['stocks']} stocks in {w}")
        if not p < BAR["p"]:
            why.append(f"could be luck (p {p:.2f})")
        c["confirmed"], c["why"] = not why, why
    return cand


# ── the report ──────────────────────────────────────────────────────────────

def label(c: dict) -> str:
    if c["kind"] == "shape":
        return f"Shape {c['what']} {c.get('spark', '')}"
    if c["kind"] == "blend":
        return "Blend of all measures, top 5%"
    return " + ".join(f"{m}: {s}" for m, s in c["what"])


def spark(v: np.ndarray) -> str:
    v = np.interp(np.linspace(0, len(v) - 1, 16), np.arange(len(v)), v)
    q = (v - v.min()) / (v.max() - v.min()) if v.max() > v.min() else v * 0
    return "".join("▁▂▃▄▅▆▇█"[int(round(x * 7))] for x in q)


def first_days(D: pd.DataFrame) -> pd.DataFrame:
    """One row per move: the first month-end of each run of needles in one stock (runs are split by a gap of over 2 months)."""
    d = D[D["needle"]].sort_values(["ticker", "date"])
    new = (d["ticker"] != d["ticker"].shift(1)) | ((d["date"] - d["date"].shift(1)).dt.days > 70)
    return d[new]


def render(res: dict, stamp: str, rerun: bool) -> str:
    P, C_ = res["parts"], res["cand"]
    word = {"discovery": "2007-2018 (search)", "early": "1998-2005 (confirm)", "late": "2020-2025 (confirm)", "wide": "Never in the S&P 500, 2012-2025 (shown only)"}
    good = [c for c in C_ if c["confirmed"]]
    L = [f"# Pattern hunt ({stamp}, {VERSION})", ""]
    if rerun:
        L += ["**RE-RUN: the first run's verdicts stand. This page is for information only.**", ""]
    L += [f"## {len(good)} of {len(C_)} candidates CONFIRMED", ""]
    L += [f"- **{label(c)}**: needles {c['early']['lift']:.1f} and {c['late']['lift']:.1f} times as often as in lookalikes; average return {c['early']['extra'] * 100:+.1f} and {c['late']['extra'] * 100:+.1f} points better. Still, {c['early']['stopped']:.0%} and {c['late']['stopped']:.0%} of picks fell 25% first, and only {c['early']['rate']:.0%} and {c['late']['rate']:.0%} were needles." + (" This is a computer blend, not a rule a person can follow." if c["kind"] == "blend" else "") for c in good] or ["- Nothing the search found held up in both untouched periods."]
    L += ["", f"{res['ideas']:,} ideas were looked at in 2007-2018. Needle = doubles within 252 sessions before closing 25% down. Lift 1.0 = no better than stocks of the same month and volatility. Returns are for holding a year or until 25% down, so a stock that doubled and then collapsed counts as a needle with a loss.",
          "", "**CONFIRMED means a clue worth turning into a rule and testing. It does not mean buy.**", "",
          "## The haystack", "", "| Years | Stock-months | Needles | One in | Separate moves | Average return | Members with prices |", "|---|---|---|---|---|---|---|"]
    for k, (D, _, _) in P.items():
        r = D["needle"].mean()
        L.append(f"| {word[k]} | {len(D):,} | {int(D['needle'].sum()):,} | {1 / r if r else float('nan'):.0f} | {len(first_days(D)):,} | {D['ret'].mean() * 100:+.1f}% | {res['cover'].get(k, '—')} |")
    f = lambda s: f"{s['lift']:.2f} | {s['extra'] * 100:+.1f}"
    L += ["", "## The candidates", "", "| Pattern | Kind | Search lift | extra return | 1998-2005 lift | extra return | 2020-2025 lift | extra return | Share of stock-months picked | Fell 25% before doubling | Chance of luck (p, adjusted for all candidates) | Outsiders' lift | Verdict |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for c in C_:
        L.append(f"| {label(c)} | {c['kind']} | {f(c['discovery'])} | {f(c['early'])} | {f(c['late'])} | {c['early']['share']:.1%} / {c['late']['share']:.1%} | {c['early']['stopped']:.0%} / {c['late']['stopped']:.0%} | {c['p']:.3f} | {format(c['wide']['lift'], '.2f') if 'wide' in c and np.isfinite(c['wide']['lift']) else '—'} | {'**CONFIRMED**' if c['confirmed'] else 'no: ' + '; '.join(c['why'])} |")
    L += ["", "The blend was fitted on 2007-2018, so its search column flatters it. Every single measure's lift is in data/pattern_hunt/singles.csv, for information only."]
    L += ["", "## When needles start (information only)", "", "| S&P 500 below its 1-year high by | 2007-2018 | 1998-2005 | 2020-2025 |", "|---|---|---|---|"]
    for i, w in enumerate(("under 5%", "5% to 15%", "over 15%")):
        L.append(f"| {w} | " + " | ".join(res["state"][k][i] for k in ("discovery", "early", "late")) + " |")
    L += ["", "## How wild the stock already was (information only)", "", "| Volatility tenth | 2007-2018 | 1998-2005 | 2020-2025 |", "|---|---|---|---|"]
    for i in range(1, GROUPS + 1):
        L.append(f"| {i}{' (calmest)' if i == 1 else ' (wildest)' if i == GROUPS else ''} | " + " | ".join(f"{P[k][0][P[k][0]['group'] == i]['needle'].mean() * 100:.1f}%" for k in ("discovery", "early", "late")) + " |")
    L += ["", "## The largest moves (check these against real charts)", "", "| Stock | Month-end | Return after a year (capped at 300%) |", "|---|---|---|"]
    allm = pd.concat([first_days(P[k][0]) for k in ("early", "discovery", "late")])
    L += [f"| {r.ticker} | {r.date.date()} | {r.ret * 100:+.0f}% |" for r in allm.sort_values(["ret", "date"], ascending=[False, True]).head(40).itertuples()]
    L += ["", "## Data", "", f"- {res['note']}", "- Failed companies are mostly missing from free prices, so every rate here looks too good. Lift suffers less, because the lookalikes share the flaw. Patterns of beaten-down stocks are flattered most: the ones that went under are not here. 2020-2025 is the fairest set, because most members of those years have prices.",
          "- A confirmed pattern is a clue. It still has to become one written rule and pass a test as a book.", "", "Research, not personalized advice.", ""]
    return "\n".join(L)


def covered(iv: dict, parts: dict) -> dict:
    """Share of all index members at the month-ends of each set that the hunt could look at."""
    out = {}
    for k in SETS:
        D = parts[k][0]
        days = pd.DatetimeIndex(sorted(D["date"].unique()))
        out[k] = f"{len(D) / max(sum(int(sl.member_mask(days, s).sum()) for s in iv.values()), 1):.0%}"
    return out


def hunt(parts: dict, mkt: pd.Series, note: str) -> dict:
    cand, shapes, b, ideas = search(*parts["discovery"])
    for c in cand:
        if c["kind"] == "shape":
            c["spark"] = spark(shapes[c["what"]])
    cand = confirm(cand, parts, shapes, b)
    singles = {}
    for k in ("discovery", "early", "late"):
        names, F = corners(parts[k][0], parts[k][1])
        nd, ex = parts[k][0]["needle"].to_numpy(dtype=float), parts[k][0]["exp"].to_numpy()
        for i, nm in enumerate(names):
            e = ex[F[:, i]].sum()
            singles.setdefault(nm, {"measure": nm[0], "side": nm[1]})[k] = float(nd[F[:, i]].sum() / e) if e > 0 else float("nan")
    dd = mkt / mkt.rolling(252, min_periods=200).max() - 1
    state = {}
    for k in ("discovery", "early", "late"):
        D = parts[k][0]
        x = dd.reindex(D["date"]).to_numpy()
        state[k] = [f"{D['needle'][q].mean() * 100:.1f}% ({D['k'][q].nunique()} months)" if q.any() else "—" for q in (x > -0.05, (x <= -0.05) & (x > -0.15), x <= -0.15)]
    return {"cand": cand, "parts": parts, "ideas": ideas, "singles": list(singles.values()), "state": state, "note": note, "shapes": shapes}


# ── the data ────────────────────────────────────────────────────────────────

def main() -> int:
    import universe_probe as up
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    fail = lambda msg: (print(f"[pattern_hunt] DATA FAILURE: {msg}. Nothing written."), 1)[1]
    _, iv = sl.load_membership()
    a0, b0 = pd.Timestamp(SETS["early"][0]), pd.Timestamp(SETS["late"][1])
    known = l2.identity({t: s for t, s in iv.items() if t not in OWN_FROM})
    for t, d in OWN_FROM.items():
        s = [(max(a, pd.Timestamp(d)), b) for a, b in iv.get(t, []) if b is None or b > pd.Timestamp(d)]
        if s:
            known[t] = s
    live = lambda s: any(a <= b0 and (b is None or b > a0) for a, b in s)
    members, known = [t for t, s in iv.items() if live(s)], {t: s for t, s in known.items() if live(s)}
    ref = pd.read_csv(l2.REF, keep_default_na=False)
    ref = sorted(set(ref[(ref["yahoo"] > 0) | (ref["renames"] > 0)]["ticker"]) & set(known))
    syms = sorted({l2.FORCE.get(t, up.yahoo_symbol(t)) for t in known} | {v for k, v in up.RENAMES.items() if k in known} | {"SPY"})
    print(f"[pattern_hunt] {VERSION}: {len(members)} members, {len(syms)} symbols")
    o, sp = bd.fetch_prices(syms, FETCH)
    if "SPY" not in o:
        return fail("no SPY")
    mkt = o["SPY"]["Close"]
    have = set(o)
    sym = {t: l2.FORCE[t] if t in l2.FORCE and l2.FORCE[t] in have else None if t in l2.FORCE else sl.symbol_for(t, have) for t in known}
    sym = {t: y for t, y in sym.items() if y}
    member = l2.one_each({t: pd.Series(sl.member_mask(mkt.index, known[t]), index=mkt.index) & o[y]["Close"].reindex(mkt.index).notna() for t, y in sym.items()}, sym)
    bars = {t: o[sym[t]] for t in sym if member[t].any()}
    got, n_split = sum(t in sym for t in ref), sum(len(sp[sym[t]]) > 0 for t in bars)
    if mkt.index[0] > pd.Timestamp("1993-03-01") or (mkt.index >= pd.Timestamp("2026-01-01")).sum() < MIN_AHEAD or got < MIN_REF * len(ref) or n_split < MIN_SPLIT * len(bars):
        return fail(f"{got} of {len(ref)} expected stocks, {n_split} with splits, SPY {mkt.index[0].date()} to {mkt.index[-1].date()}")
    sector, sec_note = sl.sector_map(sorted(bars), lookup=sl.yahoo_sector)
    D, X, path, dropped = observations(bars, member, mkt, sector, SETS, 3.0, 0.0)
    parts = {k: _part(D, X, path, (D["set"] == k).to_numpy()) for k in SETS}
    if min(len(p[0]) for p in parts.values()) < MIN_OBS:
        return fail(f"too few stock-months: {[len(p[0]) for p in parts.values()]}")
    note = f"{len(bars)} of {len(members)} members priced; {sec_note}; {dropped[0]:,} stock-months left out for a one-day jump above {JUMP - 1:.0%} or a split-like fall ({dropped[1]:,} of them would have counted as needles); some unrecorded splits may remain; prices to {mkt.index[-1].date()}."
    try:
        wide = [t for t in pd.read_csv(WIDE_LIST, dtype=str, keep_default_na=False)["ticker"] if t not in {up.yahoo_symbol(x) for x in iv} | set(up.RENAMES.values()) | set(syms)]
        w, _ = bd.fetch_prices(wide, FETCH_WIDE, singles=60)
        if len(w) < MIN_WIDE * len(wide):
            raise ValueError(f"prices for only {len(w)} of {len(wide)}")
        m2 = mkt[mkt.index >= pd.Timestamp(FETCH_WIDE)]
        Dw, Xw, pw, dw = observations(w, {t: pd.Series(True, index=m2.index) for t in w}, m2, {}, {"wide": WIDE}, 5.0, 5e6)
        parts["wide"] = (Dw, Xw.reindex(columns=X.columns), pw)
        note += f" Outsiders: {len(w)} of {len(wide)} stocks priced, {dw[0]:,} stock-months left out; no sector peers for them."
    except Exception as e:
        print(f"[pattern_hunt] outsiders left out ({type(e).__name__}: {e})")
        note += " The outsiders could not be read and are left out."
    res = {**hunt(parts, mkt, note), "cover": covered(iv, parts)}
    rerun = (OUT_DATA / "summary.json").exists()
    md = render(res, stamp, rerun)
    OUT_LOGS.mkdir(parents=True, exist_ok=True)
    if rerun:
        (OUT_LOGS / f"rerun_{stamp}.md").write_text(md)
        print(md)
        return 0
    OUT_DATA.mkdir(parents=True, exist_ok=True)
    pd.concat([first_days(parts[k][0]) for k in parts])[["set", "ticker", "date", "ret", "group"]].round(4).to_csv(OUT_DATA / "moves.csv", index=False)
    pd.DataFrame(res["singles"]).round(3).to_csv(OUT_DATA / "singles.csv", index=False)
    pd.DataFrame(res["shapes"]).round(4).to_csv(OUT_DATA / "shapes.csv", index=False)
    (OUT_LOGS / f"{stamp}_report.md").write_text(md)
    (OUT_DATA / "summary.json").write_text(json.dumps({"version": VERSION, "date": stamp, "confirmed": sum(c["confirmed"] for c in res["cand"]), "ideas": res["ideas"], "cover": res["cover"], "candidates": [{**c, "label": label(c)} for c in res["cand"]], "note": note}, indent=1, default=bd._plain))
    print(md)
    return 0


def _part(D, X, path, q) -> tuple:
    return D[q].reset_index(drop=True), X[q].reset_index(drop=True), path[q]


# ── selftest (offline) ──────────────────────────────────────────────────────

def selftest() -> dict:
    import contextlib
    import io
    import tempfile
    global MIN_OBS
    f = []
    ck = lambda ok, m: None if ok else f.append(m)
    # what happened next, by hand
    C = np.full((300, 7), 10.0)
    C[50:, 0] = 20.0                                              # doubles
    C[30:40, 1], C[50:, 1] = 7.5, 30.0                            # falls 25% first
    C[60:, 2] = np.nan                                            # stops trading
    C[100:, 3] = 90.0                                             # up 800%
    C[253:, 4] = 25.0                                             # a day too late
    C[252:, 5] = 20.0                                             # on the last day
    C[1, 6] = np.nan
    nd, ret, st, ok = outcome(np.full((300, 7), 10.0), C, 0)
    C2 = np.full((300, 1), 10.0)
    C2[50:] = 21.0
    C2[120:] = 7.0
    a2 = outcome(np.full((300, 1), 10.0), C2, 0)
    ck(a2[0][0] and not a2[2][0] and abs(a2[1][0] + 0.3) < 1e-12, "a double that later collapses is a needle with a loss")
    ck(list(nd) == [True, False, False, True, False, True, False], f"needles: {list(nd)}")
    ck(np.allclose(ret[:6], [1.0, -0.25, 0.0, CAP, 0.0, 1.0]) and list(st[:6]) == [False, True, False, False, False, False] and list(ok) == [True] * 6 + [False], f"returns: {ret} {st} {ok}")
    x = pd.DataFrame({"a": [5.0, 9, 9, 1, 3, 9, 2]})
    ck(_since(x, 4, True)["a"].tolist()[3:] == [1, 2, 0, 1] and _since(x, 4, False)["a"].tolist()[3:] == [0, 1, 2, 3], f"sessions since: {_since(x, 4, True)['a'].tolist()} {_since(x, 4, False)['a'].tolist()}")
    x = pd.DataFrame({"a": [1.0, 2, 3, 4, 5, 6, np.nan]})
    ck(np.isnan(_since(x, 5, True)["a"].iloc[6]) and _since(x, 5, True)["a"].iloc[5] == 0, "no price today, no measure")
    # luck and Holm
    ck(luck([1, 1, 1]) == 1 / 8 and luck([0, 0]) == 1.0 and abs(luck([3, -1]) - 0.5) < 1e-12, "the sign-flip test")
    ck(np.allclose(holm([0.01, 0.04, 0.03]), [0.03, 0.06, 0.06]), f"Holm: {holm([0.01, 0.04, 0.03])}")
    # the measures: nothing from later days, and a few by hand
    rng = np.random.default_rng(5)
    idx = pd.bdate_range("2010-01-04", periods=1500)
    mk = pd.Series(100 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, 1500))), index=idx)
    c = pd.DataFrame(50 * np.exp(np.cumsum(rng.normal(0.0004, 0.02, (1500, 14)), axis=0)), index=idx, columns=[f"T{i:02d}" for i in range(14)])
    o = c.shift(1).bfill() * (1 + rng.normal(0, 0.004, c.shape))
    hi, lo = np.maximum(o, c) * 1.01, np.minimum(o, c) * 0.99
    v = pd.DataFrame(rng.lognormal(14, 0.4, c.shape), index=idx, columns=c.columns)
    sec = {t: "X" if i < 7 else "Y" for i, t in enumerate(c.columns)}
    A = dict(measures(o, hi, lo, c, v, mk, sec))
    cut = 1400
    z = [q.copy() for q in (o, hi, lo, c, v)]
    for q in z:
        q.iloc[cut:] = q.iloc[cut:] * rng.uniform(0.3, 3.0, q.iloc[cut:].shape)
    mk2 = mk.copy()
    mk2.iloc[cut:] *= rng.uniform(0.3, 3.0, 1500 - cut)
    B = dict(measures(*z, mk2, sec))
    ins = pd.DataFrame(True, index=idx, columns=c.columns)
    ins.iloc[:1450, 3] = False                                    # joins the index later
    J1, c3 = dict(measures(o, hi, lo, c, v, mk, sec, ins)), c.copy()
    c3["T03"] = np.linspace(10, 90, 1500)
    J2 = dict(measures(o, hi, lo, c3, v, mk, sec, ins))
    for n_ in ("sector peers' gain over 3 months", "share of sector peers at a 3-month high", "gain over 3 months against sector peers"):
        ck(np.allclose(J1[n_]["T00"].iloc[:1450], J2[n_]["T00"].iloc[:1450], equal_nan=True) and not np.allclose(J1[n_]["T00"].iloc[1460:], J2[n_]["T00"].iloc[1460:], equal_nan=True), f"a later member is no peer yet: {n_}")
    late = [n for n in A if not np.allclose(A[n].to_numpy(dtype=float)[:cut], B[n].to_numpy(dtype=float)[:cut], equal_nan=True, rtol=1e-7, atol=1e-9)]
    dead = [n for n in A if np.allclose(A[n].to_numpy(dtype=float)[cut:], B[n].to_numpy(dtype=float)[cut:], equal_nan=True) or not np.isfinite(A[n].to_numpy(dtype=float)[1399]).all()]
    ck(not late, f"these look ahead: {late}")
    ck(not dead and len(A) == 45, f"these never change or are empty: {dead} ({len(A)})")
    k = 1399
    ck(abs(A["gain over 1 year, last month left out"].iloc[k, 2] - (c.iloc[k - 21, 2] / c.iloc[k - 252, 2] - 1)) < 1e-12, "a year's gain without the last month")
    ck(abs(A["sector peers' gain over 3 months"].iloc[k, 0] - np.mean([c.iloc[k, i] / c.iloc[k - 63, i] - 1 for i in range(1, 7)])) < 1e-9, "peers leave the stock itself out")
    low = int(np.argmin(mk.iloc[k - 251:k + 1].to_numpy())) + k - 251
    ck(abs(A["gain since the market's 1-year low"].iloc[k, 3] - (c.iloc[k, 3] / c.iloc[low, 3] - 1)) < 1e-9, "the gain since the market's low")
    dn = [i for i in range(k - 62, k + 1) if mk.iloc[i] < mk.iloc[i - 1]]
    ck(abs(A["beats the market on its down days (3 months)"].iloc[k, 4] - sum(np.log(c.iloc[i, 4] / c.iloc[i - 1, 4]) - np.log(mk.iloc[i] / mk.iloc[i - 1]) for i in dn)) < 1e-9, "down days only")
    b_ = k - 62 + int(np.argmax(v.iloc[k - 62:k + 1, 5].to_numpy()))
    ck(abs(A["move on the busiest day in 3 months"].iloc[k, 5] * np.log(c.iloc[:, 5] / c.iloc[:, 5].shift(1)).iloc[k - 251:k + 1].std() - np.log(c.iloc[b_, 5] / c.iloc[b_ - 1, 5])) < 1e-9, "the busiest day's move")
    ud = np.sign(np.log(c.iloc[:, 1] / c.iloc[:, 1].shift(1)))
    ck(abs(A["volume on up days against down days (50 days)"].iloc[k, 1] - v.iloc[k - 49:k + 1, 1][ud.iloc[k - 49:k + 1] > 0].sum() / v.iloc[k - 49:k + 1, 1][ud.iloc[k - 49:k + 1] < 0].sum()) < 1e-9, "up against down volume")
    # the search on made-up stock-months: one real single, one real pair, one that works in the search years only, the rest noise
    def fake(years, tricks, seed, n_st=150):
        g = np.random.default_rng(seed)
        ks = np.repeat(np.arange(len(years) * 12), n_st)
        X = pd.DataFrame(g.normal(size=(len(ks), 8)), columns=[f"m{i}" for i in range(8)])
        X["m7"] = X["m0"] + g.normal(0, 0.05, len(ks))             # nearly the same measure twice
        r = X.groupby(ks).rank(pct=True)
        p = np.full(len(ks), 0.03)
        if "single" in tricks:
            p = np.where(r["m0"] > 0.8, 0.09, p)
        if "pair" in tricks:
            p = np.where((r["m1"] > 0.8) & (r["m2"] <= 0.2), 0.25, p)
        if "fluke" in tricks:
            p = np.where(r["m3"] > 0.8, 0.09, p)
        nd = g.random(len(ks)) < p
        D = pd.DataFrame({"k": ks, "needle": nd, "ret": np.where(nd, 1.2, 0.0) + g.normal(0, 0.05, len(ks)), "stopped": False, "ticker": np.tile([f"S{i}" for i in range(n_st)], len(years) * 12),
                          "year": np.repeat(years, 12 * n_st), "group": np.tile(np.arange(n_st) % 5 + 1, len(years) * 12)})
        h = D.groupby(["k", "group"])
        D["exp"], D["exp_ret"] = h["needle"].transform("mean"), h["ret"].transform("mean")
        return D, X, np.cumsum(g.normal(size=(len(ks), SHAPE_PTS)), axis=1)
    par = {"discovery": fake(list(range(2007, 2019)), {"single", "pair", "fluke"}, 1), "early": fake(list(range(1998, 2006)), {"single", "pair"}, 2), "late": fake(list(range(2020, 2026)), {"single", "pair"}, 3)}
    par["discovery"][0]["set"] = "discovery"
    cand, sh, b, ideas = search(*par["discovery"])
    cand = confirm(cand, par, sh, b)
    yes = [c["what"] for c in cand if c["confirmed"]]
    ck(any(w in ((("m0", "high"),), (("m7", "high"),)) for w in yes), f"a real single is confirmed: {yes}")
    ck(any(set(w) == {("m1", "high"), ("m2", "low")} for w in yes if w != "all"), "a real pair is confirmed")
    fl = [c for c in cand if c["what"] == (("m3", "high"),)]
    ck(fl and not fl[0]["confirmed"] and fl[0]["discovery"]["lift"] > 1.3, "a pattern of the search years only is found and then refused")
    ck(all(_good(c["discovery"]) for c in cand if c["kind"] != "blend") and sum(c["kind"] == "single" and c["what"][0][0] in ("m0", "m7") for c in cand) == 1, f"only candidates that meet the search bars, and no twins: {[c['what'] for c in cand]}")
    ck(not _good({"needles": 40, "lift": 1.29, "extra": 1}) and not _good({"needles": 39, "lift": 2, "extra": 1}) and not _good({"needles": 40, "lift": 2, "extra": 0}) and _good({"needles": 40, "lift": 1.3, "extra": 0.01}), "the search bars")
    ck(abs(blend_flag(*par["early"][:2], b).mean() - 0.05) < 0.005, "the blend picks one in twenty")
    ck(len(cand) <= sum(SEND.values()) + 1 and ideas == 16 + 112 + SHAPES + 1, f"never more than 20 candidates; ideas counted: {len(cand)} {ideas}")
    ff = [flags(c, *par["discovery"], sh, b) for c in cand if c["kind"] != "blend"]
    ck(all((x & y).sum() <= SAME * (x | y).sum() for i, x in enumerate(ff) for y in ff[:i]), "no near-copies")
    s0 = score(par["early"][0], flags({"kind": "single", "what": (("m0", "high"),)}, *par["early"], sh, b))
    D0, q0 = par["early"][0], flags({"kind": "single", "what": (("m0", "high"),)}, *par["early"], sh, b)
    ck(abs(s0["lift"] - D0[q0]["needle"].sum() / D0[q0]["exp"].sum()) < 1e-12 and abs(sum(s0["yearly"]) - (s0["needles"] - D0[q0]["exp"].sum())) < 1e-9 and len(s0["yearly"]) == 8, "lift and yearly surplus")
    D9 = D0.assign(ret=D0["exp_ret"] + np.where(D0["year"] % 2, 1.0, -1.0) * 0.1)
    s9 = score(D9, q0)
    ck(s0["steady"] > 2 and abs(s9["steady"]) < 0.5, f"steadiness is the weaker of needles and returns: {s0['steady']} {s9['steady']}")
    try:
        search(*par["early"]); f.append("the search must refuse other years")
    except (ValueError, KeyError):
        pass
    par["early"][0]["set"] = "early"
    try:
        search(*par["early"]); f.append("the search must refuse the confirm years")
    except ValueError:
        pass
    # the four confirm rules, each alone
    base = {"kind": "single", "what": (("m0", "high"),)}
    ok_ = {"lift": 2.0, "extra": 0.1, "stocks": 50, "yearly": [5.0] * 7, "yearly_ret": [1.0] * 7}
    keep_score, g_ = score, globals()
    try:
        for nm, bad in (("lift", {"lift": 1.29}), ("average return", {"extra": 0.0}), ("from only", {"stocks": 9}), ("luck", {"yearly": [5.0, -5.0, 4.0, -4.0, 1.0, -2.0, 1.0]}), ("luck", {"yearly_ret": [5.0, -5.0, 4.0, -4.0, 1.0, -2.0, 1.0]}), ("", {})):
            seq = iter([dict(ok_, **bad), dict(ok_, **(bad if nm == "luck" else {}))])
            g_["score"] = lambda D, q: next(seq)
            c1 = confirm([dict(base)], {k_: par[k_] for k_ in CONFIRM}, sh, b)[0]
            ck(c1["confirmed"] if not nm else (not c1["confirmed"] and len(c1["why"]) == 1 and nm in c1["why"][0]), f"rule '{nm}' alone: {c1['why']}")
    finally:
        g_["score"] = keep_score
    noise = {k_: fake(y, set(), sd) for k_, y, sd in (("discovery", list(range(2007, 2019)), 11), ("early", list(range(1998, 2006)), 12), ("late", list(range(2020, 2026)), 13))}
    noise["discovery"][0]["set"] = "discovery"
    c0, s_, b_, _ = search(*noise["discovery"])
    ck(not any(c["confirmed"] for c in confirm(c0, noise, s_, b_)), "pure noise confirms nothing")
    # shapes
    up_, dn_ = np.linspace(0, 1, SHAPE_PTS), np.linspace(1, 0, SHAPE_PTS)
    pp = np.vstack([up_ * a for a in range(1, 40)] + [dn_ * a for a in range(1, 40)] + [np.full(SHAPE_PTS, np.nan)])
    ck(np.allclose(_norm(pp[:78]).std(axis=1), 1), "every shape is put on one scale")
    pp[:78] += rng.normal(0, 0.01, (78, SHAPE_PTS))
    a_ = shape_of(pp, shapes_fit(pp, k=2))
    ck(len(set(a_[:39])) == 1 and len(set(a_[39:78])) == 1 and a_[0] != a_[40] and a_[78] == -1, "shapes are told apart by form, not size")
    mv = pd.DataFrame({"needle": [True, True, True, False, True], "ticker": ["A", "A", "A", "A", "B"], "date": pd.to_datetime(["2001-01-31", "2001-02-28", "2002-01-31", "2002-02-28", "2002-02-28"])})
    ck(len(first_days(mv)) == 3, "months of one move count once")
    # everything together, through main()
    cal = pd.bdate_range("1993-01-29", "2026-12-28")
    n = len(cal)
    ms = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.008, n)))
    def stock(i):
        x = rng.normal(0.0001, 0.016, n)
        vol_ = rng.lognormal(14, 0.3, n)
        for a in rng.integers(400, n - 300, 6):                   # a quiet month on heavy volume, then a big move
            x[a - 21:a] *= 0.2
            vol_[a - 21:a] *= 4
            x[a + 1:a + 160] += 0.0065
        c_ = 30 * np.exp(np.cumsum(x) - np.cumsum(x).mean())
        o_ = np.r_[c_[0], c_[:-1]] * np.exp(rng.normal(0, 0.004, n))
        return pd.DataFrame({"Open": o_, "High": np.maximum(o_, c_) * 1.004, "Low": np.minimum(o_, c_) * 0.996, "Close": c_, "Volume": vol_, "Traded": np.maximum(c_, 5.0)}, index=cal)
    raw = {f"S{i:02d}": stock(i) for i in range(48)}
    raw["CB"], raw["KG"], raw["OUTS"] = stock(1), stock(2), stock(3)
    raw["SPLT"] = stock(4)
    raw["SPLT"].loc["2010-06-01":, ["Open", "High", "Low", "Close"]] *= 2.0      # an unrecorded split
    raw["SPLD"] = stock(6)
    raw["SPLD"].loc["2010-06-01", ["Open", "High", "Low", "Close"]] = (raw["SPLD"]["Close"].shift(1) / 2)["2010-06-01"]
    raw["SPLD"].loc["2010-06-02":, ["Open", "High", "Low", "Close"]] *= 0.5
    raw["SPY"] = pd.DataFrame({x_: ms for x_ in ("Open", "High", "Low", "Close", "Traded")} | {"Volume": 1e8}, index=cal)
    keep = (sl.load_membership, bd.fetch_prices, sl.sector_map, l2.REF)
    dirs, T = (g_["OUT_DATA"], g_["OUT_LOGS"], g_["WIDE_LIST"], MIN_OBS), pd.Timestamp
    try:
        with tempfile.TemporaryDirectory() as td:
            g_["OUT_DATA"], g_["OUT_LOGS"], g_["WIDE_LIST"], MIN_OBS = Path(td) / "d", Path(td) / "l", Path(td) / "w.csv", 1000
            l2.REF = Path(td) / "ref.csv"
            pd.DataFrame([{"ticker": f"S{i:02d}", "year": 2006, "yahoo": 250, "renames": 0} for i in range(48)]).to_csv(l2.REF, index=False)
            pd.DataFrame({"ticker": ["OUTS", "S01", "CB"]}).to_csv(g_["WIDE_LIST"], index=False)
            iv = {t: [(T("1996-01-02"), None)] for t in raw if t not in ("SPY", "KG", "OUTS")}
            iv.update(KG=[(T("1996-01-02"), T("2010-12-30"))], S03=[(T("1996-01-02"), None)], S04=[(T("2015-03-02"), None)])
            sl.load_membership = lambda: (None, iv)
            sl.sector_map = lambda t, **q: ({x_: f"X{i_ % 5}" for i_, x_ in enumerate(t)}, "made-up sectors")
            one = pd.Series([2.0], index=[T("1999-01-04")])
            asked = []
            good = lambda s_, st, **q: (asked.append(list(s_)), ({t: raw[t] for t in s_ if t in raw}, {t: one for t in s_ if t in raw}))[1]
            def go():
                with contextlib.redirect_stdout(io.StringIO()) as so:
                    return main(), so.getvalue()
            bd.fetch_prices = lambda s_, st, **q: ({t: raw[t] for t in s_ if t in raw and t not in ("S01", "S02", "S05")}, {t: one for t in s_})
            ck(go()[0] == 1 and not (Path(td) / "d").exists(), "a download that lost expected stocks: nothing written")
            bd.fetch_prices = lambda s_, st, **q: ({t: raw[t] for t in s_ if t in raw}, {t: one.iloc[:0] for t in s_})
            ck(go()[0] == 1 and not (Path(td) / "d").exists(), "no splits: nothing written")
            bd.fetch_prices = good
            seen_ = {}
            keep_hunt = hunt
            g_["hunt"] = lambda p, m_, n_: (seen_.update(p), keep_hunt(p, m_, n_))[1]
            try:
                rc, out = go()
            finally:
                g_["hunt"] = keep_hunt
            sm = json.loads((Path(td) / "d/summary.json").read_text())
            D1 = pd.concat([seen_[k_][0] for k_ in SETS])
            ck(rc == 0 and "Pattern hunt" in out and "KG" not in set(D1["ticker"]) and (D1[D1.ticker == "CB"]["date"] >= "2016-02-01").all() and (D1[D1.ticker == "S04"]["date"] >= "2015-03-02").all(), "members only, under their own prices")
            for x_ in ("SPLT", "SPLD"):
                sp_ = D1[D1.ticker == x_]
                ck(len(sp_) and not ((sp_["date"] > "2009-06-15") & (sp_["date"] < "2011-05-15")).any(), f"stock-months around an unrecorded split are left out: {x_}")
                X_ = seen_["discovery"][1][(seen_["discovery"][0]["ticker"] == x_) & (seen_["discovery"][0]["date"] == T("2012-08-31"))]
                ck(len(X_) == 1 and X_["gain over 3 years"].isna().all() and X_["break above the 2-year base"].isna().all() and X_["gain over 1 year"].notna().all(), f"long measures are blank while the split is in view: {x_}")
            ck(D1["date"].min() == T("1998-07-31") and D1["date"].max() == T("2025-12-31") and all(((D1[D1.set == k_]["date"] >= a) & (D1[D1.set == k_]["date"] <= b2)).all() for k_, (a, b2) in SETS.items()) and not D1["date"].dt.year.isin([2006, 2019]).any(), f"the three sets of years: {D1['date'].min()} {D1['date'].max()}")
            ck(asked[-1] == ["OUTS"] and "wide" in seen_ and set(seen_["wide"][0]["ticker"]) == {"OUTS"}, f"outsiders were never members: {asked[-1]}")
            for r_ in (D1[(D1.ticker == "S07")].iloc[i_] for i_ in range(0, 200, 9)):
                k_ = int(np.searchsorted(cal, r_["date"]))
                w_ = raw["S07"]["Close"].to_numpy()[k_ + 1:k_ + 253] / raw["S07"]["Open"].to_numpy()[k_ + 1]
                u_, d_ = np.nonzero(w_ >= 2)[0], np.nonzero(w_ <= 0.75)[0]
                ck(r_["needle"] == (len(u_) > 0 and (len(d_) == 0 or u_[0] < d_[0])) and abs(r_["ret"] - min((w_[d_[0]] if len(d_) else w_[-1]) - 1, CAP)) < 1e-9, f"one stock-month by hand: {r_['date'].date()}")
            q_ = D1[D1["k"] == r_["k"]]
            ck(abs(r_["exp"] - q_[q_["group"] == r_["group"]]["needle"].mean()) < 1e-12 and q_.groupby("group")["vol"].max().is_monotonic_increasing and q_.groupby("group").size().between(len(q_) // GROUPS, len(q_) // GROUPS + 1).all() and q_["group"].nunique() == GROUPS, "lookalikes: same month, same tenth of volatility")
            nm_ = D1[(D1.set == "late")]
            ck(sm["cover"]["late"] == f"{len(nm_) / (nm_['date'].nunique() * (len(iv) - 1)):.0%}", f"members with prices: {sm['cover']}")
            hit = [c for c in sm["candidates"] if c["confirmed"]]
            ck(any("volume" in c["label"] or "quietness" in c["label"] or "range" in c["label"] for c in hit), f"the planted pattern is found and confirmed: {[c['label'] for c in sm['candidates']]}")
            ck("nan" not in out.split("## Every single")[0] and len(list((Path(td) / "l").glob("*_report.md"))) == 1, f"the report is complete: {[x for x in out.splitlines() if 'nan' in x][:4]}")
            first = (Path(td) / "d/summary.json").read_text()
            ck(go()[0] == 0 and (Path(td) / "d/summary.json").read_text() == first and list((Path(td) / "l").glob("rerun_*.md")), "a second run writes only a re-run page")
    finally:
        sl.load_membership, bd.fetch_prices, sl.sector_map, l2.REF = keep
        g_["OUT_DATA"], g_["OUT_LOGS"], g_["WIDE_LIST"], MIN_OBS = dirs
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r = selftest()
        print(json.dumps(r, indent=1))
        sys.exit(0 if r["ok"] else 1)
    sys.exit(main())
