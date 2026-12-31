"""shakeout_lab.py  (v1.0 — 2026-12-31)
───────────────────────────────────────
A fast stock in a hot group dips below support and closes back above it within days. Does buying that pay, on daily prices?
Rules and bars are pre-registered in claude/shakeout_lab_2026-12-31.md. Prompted by a video on Martin Luk; not his system.

  SH  the shakeout (judged) · CT  the same stocks bought without a dip (control) · 7 neighbours of SH

Decisions on closes, bought at the next open. A second run writes only a re-run page.

Run:  python shakeout_lab.py             (Actions, "Shakeout Lab", manual)
      python shakeout_lab.py --selftest
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

import book_d as bd
import book_d_lab2 as l2
import lm1_lab as lm
import pattern_hunt as ph
import stock_lab as sl

VERSION = "v1.0"
FETCH = "1997-01-02"
BLOCKS = {"1998-2011": ("1998-07-01", "2011-12-31"), "2012-2026": ("2012-01-01", "2026-11-30")}
WIDE = "Never in the S&P 500, 2012 on"
BASE = {"adr": 0.04, "dip": 3, "exit": 21, "group": True, "leader": True}
NEIGHBOURS = {"range 3%": {"adr": 0.03}, "range 5%": {"adr": 0.05}, "dip within 2 sessions": {"dip": 2}, "dip within 5 sessions": {"dip": 5}, "exit on the 9-day average": {"exit": 9}, "no group rule": {"group": False}, "no leader rule": {"leader": False}}
RISK, CAP, SLOTS, COST, SLIP, START = 0.01, 0.25, 6, 0.0010, 0.0005, 10000.0
MIN_PRICE, WIDEST, NARROWEST, GONE = 10.0, 1.5, 0.5, 5               # stops between half and one and a half daily ranges; sold after 5 sessions without a price
BAR = {"trades": 60, "pf": 1.3, "dd": -40.0, "drop": 5, "stable": 5}
TRIALS = 1 + len(NEIGHBOURS)
OUT_DATA, OUT_LOGS = Path("data/shakeout_lab"), Path("logs/shakeout_lab")


# ── what is known at each close ─────────────────────────────────────────────

def panel(bars: dict, member: dict, cal: pd.DatetimeIndex, sector: dict) -> dict:
    tick = sorted(bars)
    F = {x: pd.DataFrame({t: bars[t][x] for t in tick}).reindex(cal) for x in ("Open", "High", "Low", "Close", "Traded")}
    O, H, L, C = (F[x] for x in ("Open", "High", "Low", "Close"))
    M = pd.DataFrame({t: member[t].reindex(cal).ffill().fillna(False).astype(bool) for t in tick}) & C.notna()
    ema = lambda n: C.ewm(span=n, adjust=False, min_periods=n).mean().where(C.notna())
    step = C.ffill(limit=5)
    step = step / step.shift(1)
    bad = (step > ph.JUMP) | np.logical_or.reduce([(step / q - 1).abs() < 0.01 for q in ph.SPLITS])
    g = C / C.shift(21) - 1
    top = g.where(M).rank(axis=1, pct=True) > 0.8
    sec = pd.Series({t: sector.get(t) for t in tick}, dtype=object)
    hot = pd.DataFrame(False, index=cal, columns=tick)
    known = sec.dropna()
    for _, ix in known.groupby(known).groups.items():
        a, m = top[list(ix)].astype(int), (M & g.notna())[list(ix)].astype(int)
        others, of = a.sum(axis=1).to_numpy()[:, None] - a, m.sum(axis=1).to_numpy()[:, None] - m
        hot[list(ix)] = (others >= 5) & (others >= 0.3 * of)
    e50 = ema(50)
    P = {"cal": cal, "tick": tick, "O": O, "H": H, "L": L, "C": C, "M": M & (F["Traded"] >= MIN_PRICE) & (C.notna().cumsum() >= 60) & ~(bad.rolling(60, min_periods=1).max() > 0), "bad": bad, "e9": ema(9), "e21": ema(21),
         "adr": (H / L - 1).rolling(20, min_periods=16).mean(), "strong": (top.astype(float).rolling(10, min_periods=1).max() > 0) & (e50 > e50.shift(10)), "hot": hot}
    return P


def signals(P: dict, cfg: dict) -> tuple:
    """-> (shakeout today, qualifies without looking for a dip, the stop price of the shakeout), as sessions x stocks."""
    C, L, n = P["C"], P["L"], cfg["dip"]
    ok = P["M"] & (P["adr"] >= cfg["adr"])
    if cfg["leader"]:
        ok &= P["strong"]
    if cfg["group"]:
        ok &= P["hot"]
    under = (L < P["e21"]).astype(float).shift(1).rolling(n, min_periods=1).max() > 0
    before = L.shift(1).rolling(n, min_periods=n).min() < L.shift(1 + n).rolling(10, min_periods=10).min()
    back = (C > P["e9"]) & (C > P["e21"]) & (C.shift(1) < P["e9"].shift(1))
    return ok & back & (under | before), ok, L.rolling(n + 1, min_periods=n + 1).min()


# ── one trade ───────────────────────────────────────────────────────────────

def trade(o, h, l, c, line, bad, k: int, stop: float):
    """Bought at the open of session k. -> (exit session, exit price, reason). `line` = the average whose loss ends the trade.
    The stop works in the session, also on the first day; a gap below it is sold at the open."""
    n = len(c)
    leave, last, dark = False, c[k - 1], 0
    for i in range(k, n):
        if not np.isfinite(c[i]):
            dark += 1
            if dark >= GONE:
                return i, last, "no longer traded"
            continue
        dark = 0
        if bad[i]:
            return i, last, "bad price"
        if leave:
            return i, o[i], "trend"
        if l[i] <= stop:
            return i, min(o[i], stop) if i > k else stop, "stop"
        leave, last = c[i] < line[i], c[i]
    return n - 1, last, "end"


def every(P: dict, sig: pd.DataFrame, stops, cfg: dict, a, b) -> pd.DataFrame:
    """Every signal, one trade at a time in each stock. `stops` = frame of prices, or None for one average daily range below the open."""
    cal, rows = P["cal"], []
    line = P["e21"] if cfg["exit"] == 21 else P["e9"]
    for t in P["tick"]:
        s = np.flatnonzero(sig[t].to_numpy())
        if not len(s):
            continue
        o, h, l, c = (P[x][t].to_numpy() for x in ("O", "H", "L", "C"))
        ln, bd_ = line[t].to_numpy(), P["bad"][t].to_numpy()
        adr, sp, free = P["adr"][t].to_numpy(), None if stops is None else stops[t].to_numpy(), 0
        for k in s:
            if k < free or k + 1 >= len(c) or not (a <= cal[k] <= b) or not np.isfinite(o[k + 1]) or bd_[k + 1]:
                continue
            px = o[k + 1]
            if sp is not None and px <= sp[k] * 0.9999:             # opens at or under the shakeout low: the idea is already wrong
                continue
            stop = px * (1 - adr[k]) if sp is None else min(sp[k] * 0.9999, px * (1 - NARROWEST * adr[k]))
            if not 0 < px - stop <= WIDEST * adr[k] * px:
                continue
            i, out, why = trade(o, h, l, c, ln, bd_, k + 1, stop)
            net = out * (1 - COST - (SLIP if why == "stop" else 0.0)) - px * (1 + COST)
            rows.append({"ticker": t, "signal": cal[k], "k": k, "entry_k": k + 1, "exit_k": i, "entry": px, "stop": stop, "exit": out, "reason": why, "adr": adr[k], "r": net / (px - stop), "pct": net / px, "sector": P["sector"].get(t)})
            free = i + 1 if why != "trend" else i
    d = pd.DataFrame(rows, columns=["ticker", "signal", "k", "entry_k", "exit_k", "entry", "stop", "exit", "reason", "adr", "r", "pct", "sector"])
    return d.sort_values(["k", "adr", "ticker"], ascending=[True, False, True]).reset_index(drop=True)


def book(P: dict, T: pd.DataFrame, k0: int, k1: int) -> dict:
    """One account: 1% at risk, 25% cap, six stocks, no borrowing, fastest first. Valued at every close from k0 on."""
    C = P["C"].ffill().to_numpy()
    j = {t: i for i, t in enumerate(P["tick"])}
    cash, pos, eq, taken, by = START, {}, [START], [], {k: g for k, g in T.groupby("entry_k")}
    for k in range(k0 + 1, k1 + 1):
        for t in [t for t, p in pos.items() if p["exit_k"] == k and p["reason"] in ("trend", "bad price")]:      # sold at the open
            p = pos.pop(t)
            cash += p["n"] * p["exit"] * (1 - COST)
        for r in (by[k].itertuples() if k in by else ()):
            if len(pos) >= SLOTS or r.ticker in pos:
                continue
            n = min(eq[-1] * RISK / (r.entry - r.stop), eq[-1] * CAP / r.entry, cash / (r.entry * (1 + COST)))
            if n * r.entry < 0.01 * eq[-1]:
                continue
            cash -= n * r.entry * (1 + COST)
            pos[r.ticker] = {"n": n, "exit_k": r.exit_k, "exit": r.exit, "reason": r.reason, "paid": r.entry * (1 + COST)}
            taken.append({"ticker": r.ticker, "date": P["cal"][k], "exit_date": P["cal"][r.exit_k], "r": r.r, "pnl": n * (r.exit * (1 - COST - (SLIP if r.reason == "stop" else 0.0)) - r.entry * (1 + COST)), "size": n * r.entry / eq[-1]})
        for t in [t for t, p in pos.items() if p["exit_k"] == k]:                                              # stopped, or the end of its prices
            p = pos.pop(t)
            cash += p["n"] * p["exit"] * (1 - COST - (SLIP if p["reason"] == "stop" else 0.0))
        eq.append(cash + sum(p["n"] * C[k, j[t]] for t, p in pos.items()))
    for q in taken:                                               # a trade still open on the last day counts at that day's close
        if q["exit_date"] > P["cal"][k1] and q["ticker"] in pos:
            p = pos[q["ticker"]]
            q["pnl"] = p["n"] * C[k1, j[q["ticker"]]] - p["n"] * p["paid"]
    return {"equity": pd.Series(eq, index=P["cal"][k0:k1 + 1]), "trades": pd.DataFrame(taken, columns=["ticker", "date", "exit_date", "r", "pnl", "size"])}


# ── the verdict ─────────────────────────────────────────────────────────────

def per(T: pd.DataFrame) -> dict:
    out = {}
    for b, (x, y) in BLOCKS.items():
        q = T[(T["signal"] >= x) & (T["signal"] <= y) & (T["reason"] != "bad price")]
        r = q["r"]
        up, dn = r[r > 0].sum(), -r[r <= 0].sum()
        out[b] = {"n": int(len(r)), "avg": float(r.mean()) if len(r) else np.nan, "win": float((r > 0).mean()) if len(r) else np.nan, "pf": float(up / dn) if dn > 0 else np.nan, "pct": float(q["pct"].mean() * 100) if len(r) else np.nan, "best": float(r.max()) if len(r) else np.nan}
    return out


def yearly(eq: pd.Series) -> dict:
    """Return a year in each block, from the last close before it."""
    out = {}
    for b, (x, y) in BLOCKS.items():
        i, z = max(int(eq.index.searchsorted(pd.Timestamp(x))) - 1, 0), int(eq.index.searchsorted(pd.Timestamp(y), side="right")) - 1
        out[b] = float(((eq.iloc[z] / eq.iloc[i]) ** (365.25 / (eq.index[z] - eq.index[i]).days) - 1) * 100)
    out["fall"] = float((eq / eq.cummax() - 1).min() * 100)
    return out


def judge(sh: dict, ct: dict, bk: dict, spy: dict, tr: pd.DataFrame) -> dict:
    why = []
    def bad(test, say):
        x = [b for b in BLOCKS if not test(b)]
        if x:
            why.append(say + " in " + " and ".join(x))
    bad(lambda b: sh[b]["n"] >= BAR["trades"], "too few trades (" + ", ".join(str(sh[b]["n"]) for b in BLOCKS) + ")")
    bad(lambda b: sh[b]["avg"] > 0 and sh[b]["pf"] >= BAR["pf"], "the average trade is not good enough")
    bad(lambda b: sh[b]["pct"] > ct[b]["pct"], "no better than the same stocks without a shakeout")
    bad(lambda b: bk[b] > spy[b], "the book does not beat the S&P 500")
    if not bk["fall"] > BAR["dd"]:
        why.append(f"worst fall {bk['fall']:.0f}%")
    rest = tr["pnl"].sum() - tr["pnl"].nlargest(BAR["drop"]).sum()
    if not rest > 0:
        why.append(f"no profit without its {BAR['drop']} best trades")
    return {"pass": not why, "why": why, "rest": float(rest)}


def run(P: dict, spy: pd.Series, uncovered: dict) -> dict:
    a, b = pd.Timestamp(min(x for x, _ in BLOCKS.values())), pd.Timestamp(max(y for _, y in BLOCKS.values()))
    k0, k1 = int(P["cal"].searchsorted(a)) - 1, int(P["cal"].searchsorted(b, side="right")) - 1
    S, ok, st = signals(P, BASE)
    T = {"SH": every(P, S, st, BASE, a, b), "CT": every(P, ok & ~ok.shift(1, fill_value=False) & ~S, None, BASE, a, b)}
    B = {n: book(P, t, k0, k1) for n, t in T.items()}
    nb = {}
    for n, c in NEIGHBOURS.items():
        g = {**BASE, **c}
        s, _, x = signals(P, g)
        nb[n] = per(every(P, s, x, g, a, b))
    Y = {n: yearly(x["equity"]) for n, x in B.items()} | {"SPY": yearly(spy.iloc[k0:k1 + 1])}
    R = {n: per(t) for n, t in T.items()}
    r_ = T["SH"][T["SH"]["reason"] != "bad price"]
    return {"per": R, "year": Y, "nb": nb, "J": judge(R["SH"], R["CT"], Y["SH"], Y["SPY"], B["SH"]["trades"]), "steady": sum(all(x[q]["avg"] > 0 for q in BLOCKS) for x in nb.values()), "books": B, "all": T, "end": {n: float(x["equity"].iloc[-1]) for n, x in B.items()},
            "stress": sl.stress({int(y): list(g["r"]) for y, g in r_.groupby(r_["signal"].dt.year)}, uncovered), "why_out": r_["reason"].value_counts().to_dict(), "days": float((r_["exit_k"] - r_["entry_k"]).median()) if len(r_) else np.nan}


def render(R: dict, wide, note: str, stamp: str, rerun: bool) -> str:
    J, x2 = R["J"], lambda v, s="{:+.2f}R": s.format(v) if np.isfinite(v) else "—"
    L = [f"# Shakeout test ({stamp}, {VERSION})", ""]
    if rerun:
        L += ["**RE-RUN: the first run's verdict stands. This page is for information only.**", ""]
    L += [f"## {'PASSES' if J['pass'] else 'FAILS'}", "", "- " + ("Meets every bar." if J["pass"] else "; ".join(J["why"]) + "."), f"- {R['steady']} of {len(NEIGHBOURS)} nearby settings made money per trade in both blocks ({'STABLE' if R['steady'] >= BAR['stable'] else 'NOT STABLE'}).",
          f"- Harsh missing-stock stress: {R['stress'].get('harsh_exp_R')}R a trade (not a bar).", "", "R = the amount at risk when the trade was opened. Per trade = gain or loss on the money put in. All figures after costs.", "",
          "## Every signal, one at a time in each stock", "", "| | " + " | ".join(f"{b}: trades | won | average | per trade | profit factor | best" for b in BLOCKS) + " |", "|---|" + "---|" * 12]
    row = lambda n, p: f"| {n} | " + " | ".join(f"{p[b]['n']} | {x2(p[b]['win'], '{:.0%}')} | {x2(p[b]['avg'])} | {x2(p[b]['pct'], '{:+.1f}%')} | {x2(p[b]['pf'], '{:.2f}')} | {x2(p[b]['best'], '{:+.1f}R')}" for b in BLOCKS) + " |"
    L += [row("**Shakeout (judged)**", R["per"]["SH"]), row("Same stocks, no shakeout", R["per"]["CT"])] + [row(n, p) for n, p in R["nb"].items()]
    L += ["", "## As one $10,000 account (six stocks at most, no borrowing)", "", "| | Return a year " + " | Return a year ".join(BLOCKS) + " | Worst fall | $10,000 became |", "|---|---|---|---|---|"]
    for n, w in (("SH", "**Shakeout**"), ("CT", "Same stocks, no shakeout"), ("SPY", "S&P 500")):
        L.append(f"| {w} | " + " | ".join(f"{R['year'][n][b]:.1f}%" for b in BLOCKS) + f" | {R['year'][n]['fall']:.0f}% | " + (f"${R['end'][n]:,.0f}" if n in R["end"] else "") + " |")
    t = R["books"]["SH"]["trades"]
    L += ["", f"- The account took {len(t)} trades. Without its {BAR['drop']} best: ${J['rest']:,.0f}. Middle time held: {R['days']:.0f} sessions. Exits: " + ", ".join(f"{k} {v}" for k, v in R["why_out"].items()) + ".", f"- Cash earns nothing here. {int((R['all']['SH']['reason'] == 'bad price').sum())} shakeout signals met a price jump that looks like an unrecorded split; the averages leave them out, the account sells them at the last price before the jump."]
    if wide:
        w = wide["2012-2026"]
        L.append(f"- Stocks trading today that were never in the S&P 500, without the group rule (failures are missing, so too good): {w['n']} trades, {x2(w['avg'])} each, profit factor {x2(w['pf'], '{:.2f}')}.")
    L += ["", "## The account's biggest winners (check these against real charts)", "", "| Stock | Bought | Sold | Result | Dollars |", "|---|---|---|---|---|"]
    L += [f"| {q.ticker} | {q.date.date()} | {q.exit_date.date()} | {q.r:+.1f}R | ${q.pnl:,.0f} |" for q in t.nlargest(12, "pnl").itertuples()]
    L += ["", "## Data and limits", "", f"- {note}", "- Most failed companies are missing before 2012. Sectors are 11 broad ones, today's.", "- Daily prices only. The method this came from enters on minute charts, borrows and goes short; this says nothing about how that does.", "",
          f"Trials: {TRIALS} in this run. Research, not personalized advice.", ""]
    return "\n".join(L)


# ── the data ────────────────────────────────────────────────────────────────

def main() -> int:
    import universe_probe as up
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    fail = lambda msg: (print(f"[shakeout_lab] DATA FAILURE: {msg}. Nothing written, no trial spent."), 1)[1]
    a0, b0 = pd.Timestamp("1998-07-01"), pd.Timestamp("2026-11-30")
    _, iv = sl.load_membership()
    known = l2.identity({t: s for t, s in iv.items() if t not in ph.OWN_FROM})
    for t, d in ph.OWN_FROM.items():
        s = [(max(a, pd.Timestamp(d)), b) for a, b in iv.get(t, []) if b is None or b > pd.Timestamp(d)]
        if s:
            known[t] = s
    live = lambda s: any(a <= b0 and (b is None or b > a0) for a, b in s)
    members, known = [t for t, s in iv.items() if live(s)], {t: s for t, s in known.items() if live(s)}
    ref = pd.read_csv(l2.REF, keep_default_na=False)
    ref = sorted(set(ref[(ref["yahoo"] > 0) | (ref["renames"] > 0)]["ticker"]) & set(known))
    syms = sorted({l2.FORCE.get(t, up.yahoo_symbol(t)) for t in known} | {v for k, v in up.RENAMES.items() if k in known} | {"SPY"})
    print(f"[shakeout_lab] {VERSION}: {len(members)} members, {len(syms)} symbols")
    o, sp = bd.fetch_prices(syms, FETCH)
    if "SPY" not in o:
        return fail("no SPY")
    spy = o["SPY"]["Close"]
    spy = spy[spy.index <= b0 + pd.Timedelta(days=60)]
    have = set(o)
    sym = {t: l2.FORCE[t] if t in l2.FORCE and l2.FORCE[t] in have else None if t in l2.FORCE else sl.symbol_for(t, have) for t in known}
    sym = {t: y for t, y in sym.items() if y}
    member = l2.one_each({t: pd.Series(sl.member_mask(spy.index, known[t]), index=spy.index) & o[y]["Close"].reindex(spy.index).notna() for t, y in sym.items()}, sym)
    bars = {t: o[sym[t]] for t in sym if member[t].any()}
    got, n_split = sum(t in sym for t in ref), sum(len(sp[sym[t]]) > 0 for t in bars)
    if spy.index[0] > pd.Timestamp("1997-01-10") or spy.index[-1] < b0 or got < ph.MIN_REF * len(ref) or n_split < ph.MIN_SPLIT * len(bars):
        return fail(f"{got} of {len(ref)} expected stocks, {n_split} with splits, SPY {spy.index[0].date()} to {spy.index[-1].date()}")
    sector, sec_note = sl.sector_map(sorted(bars), lookup=sl.yahoo_sector)
    if sum(t in sector for t in bars) < 0.95 * len(bars):
        return fail(f"sectors for only {sum(t in sector for t in bars)} of {len(bars)} stocks")
    P = {**panel(bars, member, spy.index, sector), "sector": sector}
    cov = lm.coverage(iv, {t: bars[t][member[t].reindex(bars[t].index).fillna(False).astype(bool)] for t in bars}, spy.index, a0, b0)
    R = run(P, spy, {int(r.year): 1 - r.covered_pct / 100 for r in cov.itertuples()})
    note = f"{len(bars)} of {len(members)} members priced; {sec_note}; members with prices: {cov['covered_pct'].iloc[0]:.0f}% in {cov['year'].iloc[0]}, {cov['covered_pct'].iloc[-1]:.0f}% in {cov['year'].iloc[-1]}."
    wide = None
    try:
        w_ = [t for t in pd.read_csv(ph.WIDE_LIST, dtype=str, keep_default_na=False)["ticker"] if t not in {up.yahoo_symbol(x) for x in iv} | set(up.RENAMES.values()) | set(syms)]
        w, _ = bd.fetch_prices(w_, "2011-06-01", singles=60)
        if len(w) < ph.MIN_WIDE * len(w_):
            raise ValueError(f"prices for only {len(w)} of {len(w_)}")
        s2 = spy[spy.index >= "2011-06-01"]
        big = {t: pd.Series((w[t]["Close"] * w[t]["Volume"]).rolling(63, min_periods=50).median() >= 2.5e7, index=w[t].index) for t in w}
        Pw, g = {**panel(w, big, s2.index, {}), "sector": {}}, {**BASE, "group": False}
        s, _, x = signals(Pw, g)
        wide = per(every(Pw, s, x, g, pd.Timestamp("2012-01-01"), b0))
        note += f" {len(w)} of {len(w_)} other stocks priced."
    except Exception as e:
        print(f"[shakeout_lab] other stocks left out ({type(e).__name__}: {e})")
        note += " The stocks outside the index could not be read and are left out."
    rerun = (OUT_DATA / "summary.json").exists()
    md = render(R, wide, note, stamp, rerun)
    OUT_LOGS.mkdir(parents=True, exist_ok=True)
    if rerun:
        (OUT_LOGS / f"rerun_{stamp}.md").write_text(md)
        print(md)
        return 0
    OUT_DATA.mkdir(parents=True, exist_ok=True)
    pd.concat([t.assign(line=n) for n, t in R["all"].items()]).to_csv(OUT_DATA / "signals.csv", index=False, float_format="%.4f")
    pd.concat([x["trades"].assign(line=n) for n, x in R["books"].items()]).to_csv(OUT_DATA / "trades.csv", index=False, float_format="%.4f")
    pd.DataFrame({n: x["equity"] for n, x in R["books"].items()}).round(2).to_csv(OUT_DATA / "equity.csv", index_label="date")
    (OUT_LOGS / f"{stamp}_report.md").write_text(md)
    (OUT_DATA / "summary.json").write_text(json.dumps({"version": VERSION, "date": stamp, "trials": TRIALS, "pass": R["J"]["pass"], "judge": R["J"], "per": R["per"], "year": R["year"], "neighbours": R["nb"], "steady": R["steady"], "stress": R["stress"], "end": R["end"], "wide": wide, "note": note}, indent=1, default=bd._plain))
    print(md)
    return 0


# ── selftest (offline) ──────────────────────────────────────────────────────

def selftest() -> dict:
    import contextlib
    import io
    import tempfile
    f = []
    ck = lambda ok, m: None if ok else f.append(m)
    # one trade, by hand
    o, l, c, e = np.array([10., 10, 11, 12, 13, 9]), np.array([9.9, 9.9, 10.5, 11.5, 11, 8]), np.array([10., 11, 12, 13, 11, 9]), np.array([9., 9, 10, 11, 12, 12])
    no = np.zeros(6, bool)
    ck(trade(o, o, l, c, e, no, 1, 9.0) == (5, 9.0, "trend"), "a close below the average is sold at the next open")
    ck(trade(o, o, l, c, e, no, 1, 9.95) == (1, 9.95, "stop") and trade(o, o, l, c, e, no, 1, 11.2) [2] == "stop", "the stop works on the first day")
    ck(trade(o, o, np.array([9, 9.8, 7, 7, 7, 7.]), c, e, no, 1, 9.5) == (2, 9.5, "stop") and trade(np.array([10, 10, 8., 9, 9, 9]), o, np.array([9, 9.8, 7, 7, 7, 7.]), c, e, no, 1, 9.5) == (2, 8.0, "stop"), "a gap below the stop is sold at the open")
    b_ = no.copy(); b_[3] = True
    ck(trade(o, o, l, c, e, b_, 1, 9.0) == (3, 12.0, "bad price") and trade(o[:4], o, l[:4], c[:4], e, no, 1, 9.0) == (3, 13.0, "end"), "bad price and the end of the data")
    ck(trade(o, o, l, np.array([10., 8.9, 12, 13, 11, 9]), e, no, 1, 1.0) == (2, 11, "trend"), "a weak first close is sold the next morning")
    g_ = np.r_[o, np.full(12, np.nan)]
    ck(trade(g_, g_, np.r_[l, np.full(12, np.nan)], np.r_[c[:5], [13.], np.full(12, np.nan)], np.zeros(18), np.zeros(18, bool), 1, 1.0) == (5 + GONE, 13.0, "no longer traded"), "a stock that stops trading is sold after five sessions")
    # the shakeout rule on hand-made rows: 30 quiet sessions, a dip d sessions ago, back today
    def dip(low_at, low, back=True, n_=40):
        z = {q: pd.DataFrame({"T": np.full(n_, v)}) for q, v in (("C", 105.0), ("L", 104.0), ("e9", 103.0), ("e21", 100.0), ("adr", 0.05))} | {q: pd.DataFrame({"T": np.ones(n_, bool)}) for q in ("M", "strong", "hot")}
        z["L"].iloc[low_at, 0] = low
        z["C"].iloc[n_ - 2, 0] = 102.0 if back else 104.0
        a_, _, s_ = signals(z, BASE)
        return bool(a_["T"].iloc[-1]), float(s_["T"].iloc[-1])
    ck(dip(-2, 99) == (True, 99.0) and dip(-4, 99) == (True, 99.0) and not dip(-5, 99)[0] and not dip(-1, 99)[0], f"below the 21-day average within the last 3 sessions, not today: {dip(-2, 99)} {dip(-4, 99)} {dip(-5, 99)} {dip(-1, 99)}")
    ck(dip(-3, 101)[0] and not dip(-2, 99, back=False)[0], "or below the low of the 10 sessions before; and yesterday's close under the 9-day average")
    z2 = lambda at: signals({q: pd.DataFrame({"T": np.full(40, v)}) for q, v in (("C", 105.0), ("e9", 103.0), ("e21", 100.0), ("adr", 0.05))} | {"C": pd.DataFrame({"T": np.r_[np.full(38, 105.0), 102.0, 105.0]}), "L": pd.DataFrame({"T": np.where(np.arange(40) == 37, 101.0, np.where(np.arange(40) == at, 100.5, 104.0))})} | {q: pd.DataFrame({"T": np.ones(40, bool)}) for q in ("M", "strong", "hot")}, BASE)[0]["T"].iloc[-1]
    ck(not z2(26) and not z2(35) and z2(25), "the 10 sessions before the dip window")
    # the hot group on 50 made-up stocks: ten in the top fifth, five in each sector
    d_ = pd.bdate_range("2020-01-01", periods=80)
    up_ = {f"G{i:02d}": pd.DataFrame({q: 100 * (1 + 0.0001 * (i + 1) * (5 if i >= 40 else 1)) ** np.arange(80) for q in ("Open", "High", "Low", "Close", "Traded")}, index=d_) for i in range(50)}
    in_a = [f"G{i:02d}" for i in (0, 1, 2, 3, 4, 45, 46, 47, 48, 49)]
    hg = panel(up_, {q: pd.Series(True, index=d_) for q in up_}, d_, {q: "A" if q in in_a else "B" for q in up_})["hot"].iloc[-1]
    ck(bool(hg["G00"]) and not hg["G49"] and not hg["G10"] and not hg["G40"], f"five OTHERS in the group, and 30% of it: {hg['G00']} {hg['G49']} {hg['G10']} {hg['G40']}")
    # stops at the edges, on one hand-made stock: signal on day 2, bought at 100 on day 3, average range 4%
    def edge(low, bad_at=None):
        flat = lambda v: pd.DataFrame({"T": np.full(10, float(v))}, index=d_[:10])
        z = {"cal": d_[:10], "tick": ["T"], "sector": {}, "O": flat(100), "H": flat(101), "L": flat(99.5), "C": flat(100), "e21": flat(90), "e9": flat(90), "adr": flat(0.04), "bad": flat(0) > 1}
        if bad_at:
            z["bad"].iloc[bad_at, 0] = True
        g_s = flat(0) > 1
        g_s.iloc[2, 0] = True
        return every(z, g_s, flat(low), BASE, d_[0], d_[9])
    ck(edge(97)["stop"].tolist() == [97 * 0.9999] and abs(edge(99.9)["stop"].iloc[0] - 98) < 1e-9, "the shakeout low, but at least half a daily range away")
    ck(not len(edge(93)) and not len(edge(100.5)) and not len(edge(104)), "no trade with a wide stop, or when it opens under the shakeout low")
    ck(edge(97, 5)["reason"].tolist() == ["bad price"] and not len(edge(97, 3)), "a jump that looks like a split ends the trade; none is opened on one")
    # a made-up market with a planted pattern
    rng = np.random.default_rng(6)
    cal = pd.bdate_range("1997-01-02", "2026-12-28")
    n = len(cal)
    mk = rng.normal(0.0003, 0.008, n)
    when = [np.sort(rng.integers(120, n - 60, 190)) for _ in range(2)]            # each group has its own hot spells
    def stock(i, edge):
        x = mk + rng.normal(0.0002, 0.022, n)
        for a in when[i % 2][rng.random(190) < 0.55] + rng.integers(-2, 3):      # a strong month, three weak days, then up (or not)
            x[a - 12:a - 9] += 0.06
            x[a - 3:a] = -0.028
            x[a] = 0.085
            x[a + 1:a + 26] += edge
        q = np.exp(np.cumsum(x) - np.arange(n) * x.mean() * 0.97) * 60
        o_ = np.r_[q[0], q[:-1]] * np.exp(rng.normal(0, 0.003, n))
        hi, lo = np.maximum(o_, q) * np.exp(np.abs(rng.normal(0, .022, n))), np.minimum(o_, q) * np.exp(-np.abs(rng.normal(0, .022, n)))
        return pd.DataFrame({"Open": o_, "High": hi, "Low": lo, "Close": q, "Volume": 5e6, "Traded": np.maximum(q, 12.0)}, index=cal)
    raw = {f"S{i:02d}": stock(i, 0.012) for i in range(40)}
    yes = {t: pd.Series(True, index=cal) for t in raw}
    sec = {t: f"X{int(t[1:]) % 2}" for t in raw}
    P = {**panel(raw, yes, cal, sec), "sector": sec}
    S, ok, st = signals(P, BASE)
    ck(S.to_numpy().sum() > 100, f"signals: {int(S.to_numpy().sum())}")
    k, j = [int(z[len(z) // 2]) for z in np.nonzero(S.to_numpy())]
    t = P["tick"][j]
    C, L_, H_ = raw[t]["Close"], raw[t]["Low"], raw[t]["High"]
    e9, e21, e50 = (C.ewm(span=z, adjust=False).mean() for z in (9, 21, 50))
    g21 = pd.DataFrame({q: raw[q]["Close"].iloc[k] / raw[q]["Close"].iloc[k - 21] - 1 for q in raw}, index=[0]).iloc[0]
    tp = g21.rank(pct=True) > 0.8
    pe = [q for q in raw if sec[q] == sec[t] and q != t]
    ck(C.iloc[k] > e9.iloc[k] and C.iloc[k] > e21.iloc[k] and C.iloc[k - 1] < e9.iloc[k - 1] and ((L_.iloc[k - 3:k] < e21.iloc[k - 3:k]).any() or L_.iloc[k - 3:k].min() < L_.iloc[k - 13:k - 3].min()), "dip and reclaim by hand")
    ck((H_ / L_ - 1).iloc[k - 19:k + 1].mean() >= 0.04 and e50.iloc[k] > e50.iloc[k - 10] and tp[pe].sum() >= 5 and tp[pe].mean() >= 0.3 and abs(st[t].iloc[k] - L_.iloc[k - 3:k + 1].min()) < 1e-12, "fast, leader, hot group and stop by hand")
    cc, hh, ll_ = (pd.DataFrame({q: raw[q][z] for q in raw}) for z in ("Close", "High", "Low"))
    out4 = {q: pd.Series(np.arange(n) % 700 < 500, index=cal) if int(q[1:]) >= 30 else yes[q] for q in raw}       # some stocks come and go as members
    P4 = panel(raw, out4, cal, sec)
    for q in range(300, n, 431):
        mm = pd.Series({z: bool(out4[z].iloc[q]) for z in raw})
        def top_(d):
            m_ = pd.Series({z: bool(out4[z].iloc[d]) for z in raw})
            return (cc.iloc[d] / cc.iloc[d - 21] - 1).where(m_).rank(pct=True) > 0.8
        tq, ten = top_(q), pd.concat([top_(d) for d in range(q - 9, q + 1)], axis=1).any(axis=1)
        for t2 in ("S04", "S09", "S33"):
            pe2 = [z for z in raw if sec[z] == sec[t2] and z != t2 and mm[z]]
            e5 = cc[t2].ewm(span=50, adjust=False).mean()
            ck(bool(P4["hot"][t2].iloc[q]) == bool(tq[pe2].sum() >= 5 and tq[pe2].sum() >= 0.3 * len(pe2)) and bool(P4["strong"][t2].iloc[q]) == bool(ten[t2] and e5.iloc[q] > e5.iloc[q - 10]) and abs(P4["adr"][t2].iloc[q] - (hh[t2] / ll_[t2] - 1).iloc[q - 19:q + 1].mean()) < 1e-12, f"group, leader and range by hand: {t2} {q}")
    cheap = {q: raw[q].assign(Traded=9.0) if q == "S00" else raw[q] for q in raw}
    ck(not panel(cheap, yes, cal, sec)["M"]["S00"].any(), "no stock under $10")
    for q in range(200, n, 997):
        for t2 in ("S03", "S20"):
            c2 = raw[t2]["Close"]
            want = c2.iloc[q] > c2.ewm(span=9, adjust=False).mean().iloc[q] and c2.iloc[q - 1] < c2.ewm(span=9, adjust=False).mean().iloc[q - 1] and c2.iloc[q] > c2.ewm(span=21, adjust=False).mean().iloc[q] and bool(ok[t2].iloc[q]) and \
                ((raw[t2]["Low"].iloc[q - 3:q] < c2.ewm(span=21, adjust=False).mean().iloc[q - 3:q]).any() or raw[t2]["Low"].iloc[q - 3:q].min() < raw[t2]["Low"].iloc[q - 13:q - 3].min())
            ck(bool(S[t2].iloc[q]) == bool(want), f"signal {t2} {q}")
    cut = k + 1
    r2 = {q: raw[q].copy() for q in raw}
    for q in r2:
        r2[q].iloc[cut:, :4] *= rng.uniform(0.5, 1.6, (n - cut, 1))
    S2, ok2, st2 = signals(panel(r2, yes, cal, sec), BASE)
    ck((S2.iloc[:cut] == S.iloc[:cut]).all().all() and (ok2.iloc[:cut] == ok.iloc[:cut]).all().all() and np.allclose(st2.iloc[:cut], st.iloc[:cut], equal_nan=True), "nothing from later days")
    half = {q: pd.Series(cal < "2009-01-01", index=cal) if q == t else yes[q] for q in raw}
    Sm = signals(panel(raw, half, cal, sec), BASE)[0]
    ck(not Sm[t].loc["2009-01-05":].any() and Sm[t].any() == S[t].loc[:"2008-12-31"].any(), "members only while members")
    A, Z = pd.Timestamp("1998-07-01"), pd.Timestamp("2026-11-30")
    T = every(P, S, st, BASE, A, Z)
    r = T.iloc[len(T) // 3]
    ek = cal.get_loc(r["signal"]) + 1
    ck(abs(r["entry"] - raw[r["ticker"]]["Open"].iloc[ek]) < 1e-12 and abs(r["r"] - ((r["exit"] * (1 - .001 - (.0005 if r["reason"] == "stop" else 0)) - r["entry"] * 1.001) / (r["entry"] - r["stop"]))) < 1e-12 and ((T["entry"] - T["stop"]) / T["entry"] <= 1.5 * T["adr"] + 1e-12).all(), "a signal by hand, after costs")
    ck(all((g["entry_k"].to_numpy()[1:] >= g["exit_k"].to_numpy()[:-1]).all() for _, g in T.groupby("ticker")), "one trade at a time in a stock")
    k0, k1 = cal.searchsorted(A) - 1, cal.searchsorted(Z, side="right") - 1
    B = book(P, T, k0, k1)
    tr = B["trades"]
    open_ = np.array([((tr["date"] <= d) & (tr["exit_date"] > d)).sum() for d in cal[k0:k1:7]])
    ck(len(tr) > 50 and open_.max() <= SLOTS and tr["size"].max() <= CAP + 1e-9, f"six stocks, a quarter at most: {open_.max()} {tr['size'].max():.3f}")
    ck(abs(B["equity"].iloc[-1] - START - tr["pnl"].sum()) < 1e-6 * B["equity"].iloc[-1], f"profits add up: {B['equity'].iloc[-1] - START:.2f} {tr['pnl'].sum():.2f}")
    pc = {"cal": pd.bdate_range("2020-01-01", periods=8), "tick": list("ABCDEFGH"), "C": pd.DataFrame(np.full((8, 8), 10.0), columns=list("ABCDEFGH"))}
    tb = lambda rows: pd.DataFrame(rows, columns=["ticker", "entry_k", "exit_k", "entry", "stop", "exit", "reason", "r"])
    b1 = book(pc, tb([(q, 1, 6, 10.0, 9.9, 10.0, "trend", 0.0) for q in "ABCDEFGH"]), 0, 7)
    ck(len(b1["trades"]) == 4 and abs(b1["trades"]["size"].sum() - 1 / 1.001) < 1e-9 and list(b1["trades"]["ticker"]) == list("ABCD"), f"never more than its cash, in the order given: {b1['trades']['size'].tolist()}")
    b2_ = book(pc, tb([(q, 1, 3, 10.0, 9.9, 10.0, "trend", 0.0) for q in "ABCD"] + [("E", 3, 6, 10.0, 9.9, 10.0, "trend", 0.0)]), 0, 7)
    b3_ = book(pc, tb([(q, 1, 3, 10.0, 9.9, 9.9, "stop", 0.0) for q in "ABCD"] + [("E", 3, 6, 10.0, 9.9, 10.0, "trend", 0.0)]), 0, 7)
    ck("E" in set(b2_["trades"]["ticker"]) and "E" not in set(b3_["trades"]["ticker"]), "a sale at the open frees money for that open; a stop later in the day does not")
    ck((T.groupby("k")["adr"].apply(lambda x: x.is_monotonic_decreasing)).all() and T.groupby("k").size().max() > 1, "fastest first")
    first = tr.iloc[0]
    q1 = T[(T["ticker"] == first["ticker"]) & (T["entry_k"] == cal.get_loc(first["date"]))].iloc[0]
    ck(abs(first["size"] - min(RISK / (q1["entry"] - q1["stop"]) * q1["entry"], CAP, 1 / (1 + COST))) < 1e-9, "1% at risk")
    sx = raw["S05"].copy(); q_ = cal.get_loc("2010-03-01"); sx.iloc[q_:, :4] *= 0.5 * sx["Close"].iloc[q_ - 1] / sx["Close"].iloc[q_]
    Px = {**panel({**raw, "S05": sx}, yes, cal, sec), "sector": sec}
    Tx = every(Px, *[signals(Px, BASE)[z] for z in (0, 2)], BASE, A, Z)
    ck(not Px["M"]["S05"].loc["2010-03-02":"2010-05-10"].any() and (Tx[Tx["ticker"] == "S05"]["r"] > -4).all(), "an unrecorded split never counts as a loss")
    # the verdict, each bar alone
    good = {b: {"n": 100, "avg": 0.5, "pct": 2.0, "pf": 1.5} for b in BLOCKS}
    ct = {b: {"n": 100, "avg": 0.1, "pct": 0.5, "pf": 1.1} for b in BLOCKS}
    bk, sy, tt = {**{b: 20.0 for b in BLOCKS}, "fall": -30.0}, {**{b: 10.0 for b in BLOCKS}, "fall": -50.0}, pd.DataFrame({"pnl": [100.0] * 20})
    two = list(BLOCKS)[1]
    ck(judge(good, ct, bk, sy, tt)["pass"], "a line that meets every bar passes")
    for w, a_ in (("too few", ({**good, two: {**good[two], "n": 59}}, ct, bk, sy, tt)), ("not good enough", ({**good, two: {**good[two], "pf": 1.29}}, ct, bk, sy, tt)), ("without a shakeout", (good, {**ct, two: {"pct": 2.0}}, bk, sy, tt)),
                  ("beat the S&P", (good, ct, {**bk, two: 10.0}, sy, tt)), ("worst fall", (good, ct, {**bk, "fall": -40.0}, sy, tt)), ("best trades", (good, ct, bk, sy, pd.DataFrame({"pnl": [100.0] * 5 + [-1.0] * 9})))):
        z = judge(*a_)
        ck(not z["pass"] and len(z["why"]) == 1 and w in z["why"][0], f"bar '{w}' alone: {z['why']}")
    y_ = yearly(pd.Series(np.where(cal < "2012-01-01", 1.0, 2.0) * 100 * 1.1 ** (np.array([(d - cal[0]).days for d in cal]) / 365.25), index=cal))
    ck(abs(y_["1998-2011"] - 10) < 1e-9 and y_["2012-2026"] > 14, "return a year; the first move of 2012 belongs to the second block")
    # everything through main()
    keep, gg = (sl.load_membership, bd.fetch_prices, sl.sector_map, l2.REF, ph.WIDE_LIST), globals()
    dirs = (gg["OUT_DATA"], gg["OUT_LOGS"])
    flat = {f"S{i:02d}": stock(i, -0.001) for i in range(40)}
    spy_ = pd.DataFrame({q: 100 * np.exp(np.cumsum(mk)) for q in ("Open", "High", "Low", "Close", "Traded")} | {"Volume": 1e8}, index=cal)
    try:
        with tempfile.TemporaryDirectory() as td:
            gg["OUT_DATA"], gg["OUT_LOGS"], l2.REF, ph.WIDE_LIST = Path(td) / "d", Path(td) / "l", Path(td) / "r.csv", Path(td) / "w.csv"
            pd.DataFrame([{"ticker": q, "year": 2006, "yahoo": 250, "renames": 0} for q in raw]).to_csv(l2.REF, index=False)
            pd.DataFrame({"ticker": ["OUT1", "OUT2", "S01"]}).to_csv(ph.WIDE_LIST, index=False)
            sl.load_membership = lambda: (None, {q: [(pd.Timestamp("1996-01-02"), None)] for q in raw})
            sl.sector_map = lambda q, **_: (sec, "made-up sectors")
            one = pd.Series([2.0], index=[pd.Timestamp("1999-01-04")])
            src = {"d": {**raw, "SPY": spy_, "OUT1": raw["S11"], "OUT2": raw["S12"]}}
            def go():
                with contextlib.redirect_stdout(io.StringIO()) as so:
                    return main(), so.getvalue()
            bd.fetch_prices = lambda s_, a_, **_: ({q: src["d"][q] for q in s_ if q in src["d"] and q not in ("S01", "S02", "S03")}, {q: one for q in s_})
            ck(go()[0] == 1 and not (Path(td) / "d").exists(), "a download that lost expected stocks: nothing written")
            bd.fetch_prices = lambda s_, a_, **_: ({q: src["d"][q].loc[a_:] for q in s_ if q in src["d"]}, {q: one for q in s_ if q in src["d"]})
            sl.sector_map = lambda q, **_: ({}, "none")
            ck(go()[0] == 1 and not (Path(td) / "d").exists(), "no sectors: nothing written")
            sl.sector_map = lambda q, **_: (sec, "made-up sectors")
            rc, out = go()
            sm = json.loads((Path(td) / "d/summary.json").read_text())
            ck(rc == 0 and sm["pass"] and "## PASSES" in out and "nan" not in out and sm["wide"]["2012-2026"]["n"] > 0, f"a planted edge passes: {sm['judge']} {[z for z in out.splitlines() if 'nan' in z][:2]}")
            src["d"] = {**flat, "SPY": spy_}
            rc2, out2 = go()
            ck(rc2 == 0 and "RE-RUN" in out2 and "## FAILS" in out2 and json.loads((Path(td) / "d/summary.json").read_text()) == sm, "no edge fails; a second run writes only a re-run page")
            gg["_demo"] = out
    finally:
        sl.load_membership, bd.fetch_prices, sl.sector_map, l2.REF, ph.WIDE_LIST = keep
        gg["OUT_DATA"], gg["OUT_LOGS"] = dirs
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r = selftest()
        print(json.dumps(r, indent=1))
        sys.exit(0 if r["ok"] else 1)
    sys.exit(main())
