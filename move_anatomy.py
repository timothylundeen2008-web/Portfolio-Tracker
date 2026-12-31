"""move_anatomy.py  (v1.0 — 2026-12-30)
────────────────────────────────────────
How long do big moves last, and what was the stock doing BEFORE it took off? Daily prices, none of the books' rules.
Definitions fixed in claude/move_anatomy_2026-12-30.md before any run. A description, not a trading test.

  Bounce    a close 25% above the lowest close of the last 63 sessions, for the first time. Seen the same day, no hindsight.
  Low       that lowest close.   Take-off: the last close within 10% of the low before the bounce.
  Winner    closes at double the low within 252 sessions of the take-off, before closing below the low.   Fizzle: every other bounce.
  Before    the 126 sessions up to the take-off: fell and turned at once / fell, then went sideways / quiet sideways /
            choppy sideways / already rising, each judged against that stock's own usual swings.

A second run writes only logs/move_anatomy/rerun_<date>.md. When the data check fails nothing is written.

Run:  python move_anatomy.py             (Actions, "Move Anatomy", manual)
      python move_anatomy.py --selftest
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
import book_d_lab2 as l2
import pattern_hunt as ph
import stock_lab as sl

VERSION = "v1.0"
PERIODS = {"1998-2006": ("1998-07-01", "2006-12-31"), "2007-2018": ("2007-01-01", "2018-12-31"), "2019-2025": ("2019-01-01", "2025-12-31")}
WIDE = "Never in the S&P 500, 2012-2025"
LOW, LOOK, UP, NEAR, DOUBLE, H, YEAR = 63, 126, 1.25, 1.10, 2.0, 252, 252
PEAK_DROP, PEAK_MAX = 0.75, 756                                   # the peak is the highest close before a 25% fall from it, within 3 years
MOVE, QUIET, BASE = 0.75, 1.25, 21
GROUPS, GAP = 5, 5
NOISE = {0: (0.95, 1.12), 1: (0.80, 1.19), 2: (0.94, 1.09), 3: (0.89, 1.05), 4: (0.86, 1.08)}     # 5th to 95th percentile of single-period lifts, 30 invented markets
PHASES = ("Fell, turned at once", "Fell, then went sideways a month or more", "Quiet sideways (consolidation)", "Choppy sideways", "Already rising")
OUT_DATA, OUT_LOGS = Path("data/move_anatomy"), Path("logs/move_anatomy")
FACTS = {"before_1m": ("Change over the month before take-off", "%"), "before_3m": ("Change over the 3 months before", "%"), "before_6m": ("Change over the 6 months before", "%"),
         "before_12m": ("Change over the 12 months before", "%"), "off_high": ("Low, against the 1-year high", "%"), "decline_days": ("Sessions from that high down to the low", "d"),
         "base_days": ("Sessions from the low to the take-off", "d"), "range_6m": ("High-to-low range over the 6 months before", "%"), "quiet": ("Last month's swings against its own year", "x"),
         "vol_base": ("Volume in the month before take-off against its year", "x"), "vol_thrust": ("Volume from take-off to the bounce against its year", "x"),
         "thrust_days": ("Sessions from take-off to up 25%", "d"), "vs_200": ("Take-off price against its 200-day average", "%"), "vol": ("Usual yearly swing (volatility)", "%"),
         "mkt_off_high": ("S&P 500 against its 1-year high at take-off", "%"), "mkt_since_low": ("Sessions since the S&P 500's 6-month low", "d")}


# ── one stock ───────────────────────────────────────────────────────────────

def phase(c: np.ndarray, T: int, Lk: int, sd: float) -> Optional[int]:
    """What the stock did over the 126 sessions up to the take-off, in units of its own usual 6-month swing."""
    w = np.log(c[T - LOOK:T + 1])
    if T < LOOK or not np.isfinite(w).all() or not sd > 0:
        return None
    unit = sd * np.sqrt(LOOK)
    ch, rg = (w[-1] - w[0]) / unit, (w.max() - w.min()) / unit
    if ch >= MOVE:
        return 4
    if ch <= -MOVE:
        return 1 if T - Lk >= BASE else 0
    return 2 if rg <= QUIET else 3


def bounces(c: np.ndarray) -> list:
    """[(low, take-off, bounce, end, winner, overlap)] by position. `end` is None while the outcome is unknown. A stock can launch again
    from a new, later low while an earlier bounce is still open: that one is kept too and marked as overlapping."""
    n, out = len(c), []
    lo = pd.Series(c).rolling(LOW, min_periods=LOW).min().to_numpy()
    with np.errstate(invalid="ignore"):
        up = c >= UP * lo
    seen_T, busy = -1, -1
    for k in np.flatnonzero(up[1:] & ~up[:-1]) + 1:
        if not np.isfinite(lo[k - 1]):
            continue
        w = c[k - LOW + 1:k + 1]
        L = k - LOW + 1 + int(np.flatnonzero(w == w.min())[-1])
        if L <= seen_T:
            continue                                              # the same launch again
        T = L + int(np.flatnonzero(c[L:k] <= NEAR * c[L])[-1])
        f = c[k:min(T + H, n - 1) + 1]
        hit, bad = np.flatnonzero(f >= DOUBLE * c[L]), np.flatnonzero(f < c[L])
        h, b = (hit[0] if len(hit) else None), (bad[0] if len(bad) else None)
        if h is not None and (b is None or h < b):
            end, win = k + int(h), True
        elif b is not None:
            end, win = k + int(b), False
        else:
            end, win = (T + H if T + H <= n - 1 else None), False
        out.append((L, T, int(k), end, win, bool(k <= busy)))
        seen_T, busy = T, max(busy, n if end is None else end)
    return out


def lengths(c: np.ndarray, L: int, D: int, stop: Optional[int] = None) -> dict:
    """A winner's life: sessions from the low to +25%, +50%, +100% and the peak, the deepest dip before doubling, the size.
    `stop` = the first session not to be trusted (a bad price)."""
    f = c[L:min(L + PEAK_MAX, len(c) - 1 if stop is None else stop - 1) + 1] / c[L]
    top = np.maximum.accumulate(f)
    d = D - L
    out = np.flatnonzero(f[d:] <= PEAK_DROP * top[d:])
    p = int(np.argmax(f[:(d + int(out[0]) if len(out) else len(f) - 1) + 1]))
    first = lambda x: int(np.flatnonzero(f >= x)[0])
    return {"to_25": first(1.25), "to_50": first(1.5), "to_100": d, "to_peak": p, "gain": float(f[p] - 1), "dip": float((f[:d + 1] / top[:d + 1] - 1).min()), "peak_known": bool(len(out))}


def caught(c: np.ndarray, o: np.ndarray, ends: np.ndarray, L: int, D: int) -> tuple:
    """(share of the low-to-double move already gone at the first month-end on or after the low, would a month-end snapshot have counted as a needle?)"""
    j = int(np.searchsorted(ends, L))
    if j >= len(ends):
        return np.nan, False
    m = ends[j]
    gone = float(np.clip(np.log(c[m] / c[L]) / np.log(DOUBLE), 0, None)) if m < D else 1.0
    seen = False
    for k in ends[(ends >= L - 21) & (ends < D)]:
        w = c[k + 1:k + 1 + ph.H] / o[k + 1]
        u, d = np.flatnonzero(w >= ph.UP), np.flatnonzero(w <= ph.DOWN)
        seen |= len(u) > 0 and (len(d) == 0 or u[0] < d[0])
    return gone, bool(seen)


def after(c: np.ndarray, o: np.ndarray, k: int) -> float:
    """Bought at the open after the bounce, held 252 sessions or to the first close 25% down (capped at +300%)."""
    if k + 1 >= len(c) or not o[k + 1] > 0:
        return np.nan
    w = c[k + 1:k + 1 + ph.H] / o[k + 1]
    d = np.flatnonzero(w <= ph.DOWN)
    return float(min((w[d[0]] if len(d) else w[-1]) - 1, ph.CAP))


def study(bars: dict, member: dict, mkt: pd.Series, periods: dict, min_dollars: float = 0.0) -> pd.DataFrame:
    """One row per bounce."""
    rows = []
    mh, ml = mkt / mkt.rolling(YEAR, min_periods=200).max() - 1, ph._since(mkt.to_frame("m"), LOOK, False)["m"]
    for t in sorted(bars):
        b = bars[t].reindex(mkt.index)
        first, last = b["Close"].first_valid_index(), b["Close"].last_valid_index()
        if first is None:
            continue
        b = b.loc[first:last]
        b["Close"] = b["Close"].ffill(limit=GAP)
        hole = b["Close"].isna()
        for _, b in b[~hole].groupby((hole != hole.shift()).cumsum()[~hole]):     # a long gap cuts the history in two; each part is studied
            rows += _stock(t, b, member[t], mh, ml, periods, min_dollars, mkt.index[-1], b.index[-1] == last)
    return pd.DataFrame(rows)


def _stock(t: str, b: pd.DataFrame, member: pd.Series, mh: pd.Series, ml: pd.Series, periods: dict, min_dollars: float, today: pd.Timestamp, final: bool) -> list:
    rows = []
    if len(b) < YEAR + LOOK:
        return rows
    c, o, v = b["Close"].to_numpy(dtype=float), b["Open"].fillna(b["Close"]).to_numpy(dtype=float), b["Volume"].fillna(0.0).to_numpy(dtype=float)
    cal, n = b.index, len(b)
    mem = member.reindex(cal).ffill().fillna(False).astype(bool).to_numpy()
    lr = np.r_[np.nan, np.log(c[1:] / c[:-1])]
    s = pd.Series(lr)
    now = np.sqrt(sum(s.rolling(z, min_periods=int(z * 0.8)).var() for z in (21, 63, YEAR)) / 3).to_numpy()
    sd, sd21 = s.rolling(YEAR, min_periods=200).std().to_numpy(), s.rolling(21).std().to_numpy()
    ma = pd.Series(c).rolling(200).mean().to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        step = np.r_[1.0, c[1:] / c[:-1]]
        bad = (step > ph.JUMP) | np.logical_or.reduce([np.abs(step / q - 1) < 0.01 for q in ph.SPLITS])
    ends = pd.Series(np.arange(n), index=cal).groupby(cal.to_period("M")).last().to_numpy()
    dead = final and cal[-1] < today - pd.Timedelta(days=15)
    for L, T, k, end, win, over in bounces(c):
        name = next((p for p, (x, y) in periods.items() if pd.Timestamp(x) <= cal[T] <= pd.Timestamp(y)), None)
        if end is None and dead:
            end = n - 1                                       # it stopped trading: the outcome is what happened until then
        if name is None or T < YEAR or end is None or (T + H > n - 1 and not dead) or not mem[k] or not b["Traded"].iloc[k] >= 3.0:
            continue                                          # the last year is left out whole: only quick winners would be known there
        if min_dollars and not np.median(c[k - 62:k + 1] * v[k - 62:k + 1]) >= min_dollars:
            continue
        if bad[T - YEAR + 1:min(max(end, k + H) + 1, n)].any():     # to the end of the year in which the return is measured
            continue
        q = phase(c, T, L, sd[T])
        if q is None:
            continue
        hi = int(np.argmax(c[max(L - YEAR + 1, 0):L + 1])) + max(L - YEAR + 1, 0)
        vy = v[T - YEAR + 1:T + 1].mean()
        r = {"period": name, "ticker": t, "low": cal[L], "takeoff": cal[T], "bounce": cal[k], "year": cal[T].year, "quarter": str(cal[T].to_period("Q")), "winner": win, "phase": q, "overlap": over, "height": c[k] / c[L], "sd_now": now[k], "ret": after(c, o, k),
             **{f"before_{x}": c[T] / c[T - z] - 1 for x, z in (("1m", 21), ("3m", 63), ("6m", 126), ("12m", 252))}, "off_high": c[L] / c[hi] - 1, "decline_days": L - hi, "base_days": T - L,
             "range_6m": c[T - LOOK:T + 1].max() / c[T - LOOK:T + 1].min() - 1, "quiet": sd21[T] / sd[T], "vol_base": v[T - 20:T + 1].mean() / vy if vy else np.nan, "vol_thrust": v[T + 1:k + 1].mean() / vy if vy else np.nan,
             "thrust_days": k - T, "vs_200": c[T] / ma[T] - 1, "vol": sd[T] * np.sqrt(252), "mkt_off_high": mh.get(cal[T], np.nan), "mkt_since_low": ml.get(cal[T], np.nan)}
        if win:
            w = np.flatnonzero(bad[end + 1:])
            r.update(lengths(c, L, end, end + 1 + int(w[0]) if len(w) else None))
            r["peak"] = cal[L + r["to_peak"]]
            r["gone"], r["seen"] = caught(c, o, ends, L, end)
        rows.append(r)
    return rows


def odds(x0: np.ndarray, sd: np.ndarray, days: np.ndarray) -> np.ndarray:
    """Chance of doubling from the low before undercutting it, for a price that wanders with no trend at all: x0 = height above the
    low at the bounce, sd = daily swing, days = sessions left. Only used to find lookalikes: wilder stocks, higher bounces and
    faster bounces double more often for no other reason."""
    a, x, v = np.log(DOUBLE), np.clip(np.log(np.asarray(x0, dtype=float)), 0, np.log(DOUBLE)), np.asarray(sd, dtype=float) ** 2 * np.maximum(days, 1)
    p = x / a
    for n in range(1, 60):
        p = p + 2 / (n * np.pi) * (-1) ** n * np.sin(n * np.pi * x / a) * np.exp(-(n * np.pi / a) ** 2 * v / 2)
    return np.clip(p, 0, 1)


# ── the tables ──────────────────────────────────────────────────────────────

def lookalikes(E: pd.DataFrame) -> pd.DataFrame:
    """Adds what the most similar bounces of the same quarter did on average: same fifth of odds()."""
    E = E.copy()
    E["odds"] = odds(E["height"], E["sd_now"], H - E["thrust_days"])
    E["group"] = np.ceil(E.groupby("quarter")["odds"].rank(pct=True, method="first") * GROUPS).astype(int)
    g = E.groupby(["quarter", "group"])
    others = g["winner"].transform("size") - 1                    # the others in the group, never the bounce itself
    for a, z in (("exp", E["winner"].astype(float)), ("exp_ret", E["ret"].fillna(0.0))):
        E[a] = ((z.groupby([E["quarter"], E["group"]]).transform("sum") - z) / others.where(others > 0))
    return E


def luck(x: np.ndarray, seed: int = 11, n: int = 20000) -> float:
    """Two-sided chance that whole years, with their signs shuffled, give a surplus this large."""
    x = np.asarray(x, dtype=float)
    s = np.random.default_rng(seed).choice((-1.0, 1.0), size=(n, len(x))) @ x
    return float((1 + (np.abs(s) >= abs(x.sum()) - 1e-9).sum()) / (n + 1))


def by_phase(E: pd.DataFrame) -> list:
    out = []
    for i, nm in enumerate(PHASES):
        d = E[E["phase"] == i]
        out.append({"phase": nm, "n": int(len(d)), "of_winners": float((E[E["winner"]]["phase"] == i).mean()), "of_fizzles": float((E[~E["winner"]]["phase"] == i).mean()), "chance": float(d["winner"].mean()) if len(d) else np.nan,
                    "lift": float(d["winner"][d["exp"].notna()].sum() / d["exp"].sum()) if d["exp"].sum() > 0 else np.nan, "ret": float(d["ret"].mean()) if len(d) else np.nan, "extra": float((d["ret"] - d["exp_ret"]).mean()) if len(d) else np.nan})
    return out


def verdicts(S: dict) -> list:
    """Per phase, over the three S&P 500 periods together: same direction everywhere, and the chance of luck (Holm over the five)."""
    A = pd.concat([S[p] for p in PERIODS])
    p = ph.holm([luck((d["winner"] - d["exp"]).groupby(d["year"]).sum().to_numpy()) if len(d := A[A["phase"] == i]) else 1.0 for i in range(len(PHASES))])
    out = []
    for i, nm in enumerate(PHASES):
        li = [by_phase(S[q])[i]["lift"] for q in PERIODS]
        same = all(np.isfinite(li)) and (min(li) > 1.0 or max(li) < 1.0)
        out.append({"phase": nm, "p": p[i], "same_side": bool(same), "say": ("more often" if li[0] > 1 else "less often") + " in all three periods" + (", unlikely to be luck" if p[i] < 0.05 else ", but it could be luck") if same else "no steady direction"})
    return out


def _fmt(v: float, u: str) -> str:
    return "—" if not np.isfinite(v) else f"{v * 100:+.0f}%" if u == "%" else f"{v:.0f}" if u == "d" else f"{v:.2f}x"


def _in_hunt(W: pd.DataFrame) -> pd.DataFrame:
    return W[np.logical_or.reduce([(W["takeoff"] >= pd.Timestamp(a)) & (W["takeoff"] <= pd.Timestamp(b)) for a, b in ph.SETS.values()])]


def render(S: dict, note: str, stamp: str, rerun: bool) -> str:
    A = pd.concat([S[p] for p in PERIODS])
    W, one = A[A["winner"]], A[~A["overlap"]]
    W1 = one[one["winner"]]
    L = [f"# Move anatomy ({stamp}, {VERSION})", ""]
    if rerun:
        L += ["**RE-RUN: for information only.**", ""]
    L += [f"{len(one):,} separate bounces of 25% off a 3-month low in S&P 500 stocks; {len(W1):,} ({len(W1) / len(one):.0%}) went on to double from the low within a year of taking off, without undercutting it. Another {len(A) - len(one):,} bounces began while an earlier one in the same stock was still open; they count in sections 3 and 4 only. This describes the past. It is not a trading test.", "",
          "## 1. How long the big moves lasted (S&P 500, 1998-2025)", "", "| Sessions from the low (21 = a month) | Fastest tenth | Quarter | Middle | Three quarters | Slowest tenth |", "|---|---|---|---|---|---|"]
    q = lambda c, D=W1: " | ".join(f"{x:.0f}" for x in D[c].quantile([.1, .25, .5, .75, .9]))
    for c, w in (("to_25", "To up 25%"), ("to_50", "To up 50%"), ("to_100", "To doubling")):
        L.append(f"| {w} | {q(c)} |")
    K = W1[W1["peak_known"].astype(bool)]
    L += [f"| To the peak ({len(K):,} moves whose end is known) | {q('to_peak', K)} |", "",
          f"- A move only counts here when it doubled within a year of taking off, so slower ones are missing. The peak is the last high before a 25% fall; {len(W1) - len(K):,} moves had no such fall within 3 years, or before the data ended, and many of the longest are among them.",
          f"- Doubled within 21 sessions of the low: {(W1['to_100'] <= 21).mean():.0%}. Within 63: {(W1['to_100'] <= 63).mean():.0%}. Within 126: {(W1['to_100'] <= 126).mean():.0%}.",
          f"- Middle gain from low to peak: {K['gain'].median():+.0%}. Middle deepest dip on the way to doubling: {W1['dip'].median():.0%}.", "", "## 2. Was a monthly check too coarse?", "",
          f"- At the first month-end after the low, the middle winner had already made {W1['gone'].median():.0%} of the way to doubling (a quarter of them more than {W1['gone'].quantile(.75):.0%}).",
          f"- For {_in_hunt(W1)['seen'].astype(bool).mean():.0%} of the moves that took off in the hunt's years, at least one month-end snapshot along the way would have counted as a needle. The rest it could not have seen.", "", "## 3. What was it doing before it took off?", "",
          "The 6 months up to the take-off, judged against each stock's own usual swings. For a stock already rising, the low may only be the lowest close of the last 3 months, not a real bottom. Lift = winners against the most similar bounces of the same quarter (as wild, as high above the low, as fast); 1.0 = no difference.", "",
          "| Before the take-off | Share of winners | Share of fizzles | Lift " + " | Lift ".join(PERIODS) + " | Steady? | Chance of luck |", "|---|---|---|" + "---|" * (len(PERIODS) + 2)]
    B, V = {p: by_phase(S[p]) for p in S}, verdicts(S)
    allp = by_phase(A)
    for i, nm in enumerate(PHASES):
        L.append(f"| {nm} | {allp[i]['of_winners']:.0%} | {allp[i]['of_fizzles']:.0%} | " + " | ".join(f"{B[p][i]['lift']:.2f}" if np.isfinite(B[p][i]["lift"]) else "—" for p in PERIODS) + f" | {V[i]['say']} | {V[i]['p']:.2f} |")
    L += ["", "Lifts seen by luck alone, on invented markets with nothing to find (nine in ten single periods): " + "; ".join(f"{PHASES[i].lower()} {a:.2f} to {b:.2f}" for i, (a, b) in NOISE.items()) + ". Read nothing into a figure inside its range.", "",
          "Without launches that began while an earlier one was still open: " + "; ".join(f"{PHASES[i].lower()} " + " / ".join(f"{by_phase(lookalikes(S[p][~S[p]['overlap']]))[i]['lift']:.2f}" for p in PERIODS) for i in range(len(PHASES))) + "."]
    L += ["", "Chance of doubling, and the average return when bought the day after the bounce (held a year, or to a close 25% down):", "", "| Before the take-off | " + " | ".join(f"{p}: chance, return" for p in S) + " |", "|---|" + "---|" * len(S)]
    for i, nm in enumerate(PHASES):
        L.append(f"| {nm} | " + " | ".join(f"{B[p][i]['chance']:.0%}, {B[p][i]['ret'] * 100:+.0f}% ({B[p][i]['n']:,})" if B[p][i]["n"] else "—" for p in S) + " |")
    L.append("| **All bounces** | " + " | ".join(f"{S[p]['winner'].mean():.0%}, {S[p]['ret'].mean() * 100:+.0f}% ({len(S[p]):,})" for p in S) + " |")
    if WIDE in S:
        L += ["", "Lift among stocks trading today that were never in the S&P 500: " + "; ".join(f"{PHASES[i].lower()} {B[WIDE][i]['lift']:.2f}" for i in range(len(PHASES)) if np.isfinite(B[WIDE][i]["lift"])) + ". Companies that failed are missing there."]
    L += ["", "## 4. Winners and fizzles side by side (middle values)", "", "| Measure | " + " | ".join(f"{p}: winners / fizzles" for p in PERIODS) + " |", "|---|" + "---|" * len(PERIODS)]
    for c, (w, u) in FACTS.items():
        L.append(f"| {w} | " + " | ".join(f"{_fmt(S[p][S[p]['winner']][c].median(), u)} / {_fmt(S[p][~S[p]['winner']][c].median(), u)}" for p in PERIODS) + " |")
    L += ["", "Winners are more volatile stocks and cluster after selloffs, so some of these gaps only reflect that. The lift figures in section 3 allow for it; this table does not.", "", "## 5. The largest moves (check these against real charts)", "",
          "| Stock | Low | Take-off | Before | Sessions to double | Sessions to peak | Low to peak |", "|---|---|---|---|---|---|---|"]
    L += [f"| {r.ticker} | {r.low.date()} | {r.takeoff.date()} | {PHASES[r.phase]} | {r.to_100:.0f} | {r.to_peak:.0f} | {r.gain * 100:+.0f}% |" for r in W.sort_values(["ticker", "peak", "low"]).drop_duplicates(["ticker", "peak"]).sort_values(["gain", "low"], ascending=[False, True]).head(40).itertuples()]
    L += ["", "## Data and limits", "", f"- {note}", "- Low, take-off and bounce can all be named on the day of the bounce. Peak, length and winner are only known later.",
          "- Most failed companies are missing from free prices, mainly before 2012, so every chance and return here looks too good.", "- These years have been searched before. Anything that stands out is a clue that needs a test on new data.", "", "Research, not personalized advice.", ""]
    return "\n".join(L)


# ── the data (the same members and price checks as pattern_hunt) ────────────

def main() -> int:
    import universe_probe as up
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    fail = lambda msg: (print(f"[move_anatomy] DATA FAILURE: {msg}. Nothing written."), 1)[1]
    _, iv = sl.load_membership()
    a0, b0 = pd.Timestamp("1998-07-01"), pd.Timestamp("2025-12-31")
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
    print(f"[move_anatomy] {VERSION}: {len(members)} members, {len(syms)} symbols")
    o, sp = bd.fetch_prices(syms, ph.FETCH)
    if "SPY" not in o:
        return fail("no SPY")
    mkt, have = o["SPY"]["Close"], set(o)
    sym = {t: l2.FORCE[t] if t in l2.FORCE and l2.FORCE[t] in have else None if t in l2.FORCE else sl.symbol_for(t, have) for t in known}
    sym = {t: y for t, y in sym.items() if y}
    member = l2.one_each({t: pd.Series(sl.member_mask(mkt.index, known[t]), index=mkt.index) & o[y]["Close"].reindex(mkt.index).notna() for t, y in sym.items()}, sym)
    bars = {t: o[sym[t]] for t in sym if member[t].any()}
    got, n_split = sum(t in sym for t in ref), sum(len(sp[sym[t]]) > 0 for t in bars)
    if mkt.index[0] > pd.Timestamp("1993-03-01") or mkt.index[-1] < pd.Timestamp("2026-12-01") or got < ph.MIN_REF * len(ref) or n_split < ph.MIN_SPLIT * len(bars):
        return fail(f"{got} of {len(ref)} expected stocks, {n_split} with splits, SPY {mkt.index[0].date()} to {mkt.index[-1].date()}")
    E = study(bars, member, mkt, PERIODS)
    S = {p: lookalikes(E[E["period"] == p]) for p in PERIODS}
    if min(len(x) for x in S.values()) < MIN_EVENTS or min(x["winner"].sum() for x in S.values()) < 30:
        return fail(f"too few bounces: {[len(x) for x in S.values()]}")
    note = f"{len(bars)} of {len(members)} members priced; prices to {mkt.index[-1].date()}."
    try:
        wide = [t for t in pd.read_csv(ph.WIDE_LIST, dtype=str, keep_default_na=False)["ticker"] if t not in {up.yahoo_symbol(x) for x in iv} | set(up.RENAMES.values()) | set(syms)]
        w, _ = bd.fetch_prices(wide, "2009-06-01", singles=60)
        if len(w) < ph.MIN_WIDE * len(wide):
            raise ValueError(f"prices for only {len(w)} of {len(wide)}")
        m2 = mkt[mkt.index >= pd.Timestamp("2009-06-01")]
        S[WIDE] = lookalikes(study(w, {t: pd.Series(True, index=m2.index) for t in w}, m2, {WIDE: ("2012-01-01", "2025-12-31")}, 5e6))
        note += f" {len(w)} of {len(wide)} other stocks priced."
    except Exception as e:
        S.pop(WIDE, None)
        print(f"[move_anatomy] other stocks left out ({type(e).__name__}: {e})")
        note += " The stocks outside the index could not be read and are left out."
    rerun = (OUT_DATA / "summary.json").exists()
    md = render(S, note, stamp, rerun)
    OUT_LOGS.mkdir(parents=True, exist_ok=True)
    if rerun:
        (OUT_LOGS / f"rerun_{stamp}.md").write_text(md)
        print(md)
        return 0
    OUT_DATA.mkdir(parents=True, exist_ok=True)
    pd.concat(S.values()).to_csv(OUT_DATA / "bounces.csv", index=False, float_format="%.4f")
    (OUT_LOGS / f"{stamp}_report.md").write_text(md)
    (OUT_DATA / "summary.json").write_text(json.dumps({"version": VERSION, "date": stamp, "phases": {p: by_phase(x) for p, x in S.items()}, "verdicts": verdicts(S), "note": note}, indent=1, default=bd._plain))
    print(md)
    return 0


MIN_EVENTS = 500


# ── selftest (offline) ──────────────────────────────────────────────────────

def _path(*legs) -> np.ndarray:
    """Straight log lines: (sessions, end price)."""
    c = [100.0]
    for n, p in legs:
        c += list(np.exp(np.linspace(np.log(c[-1]), np.log(p), n + 1))[1:])
    return np.array(c)


def selftest() -> dict:
    import contextlib
    import io
    import tempfile
    global MIN_EVENTS
    f = []
    ck = lambda ok, m: None if ok else f.append(m)
    # a fall to 50, 40 sessions sideways, a double, a peak at 120, a collapse
    c = _path((300, 100), (60, 50), (40, 52), (80, 120), (60, 80), (300, 80))
    b = bounces(c)
    L, T, k, end, win, _ = b[0]
    ck(len(b) >= 1 and L == 360 and c[T] <= 55 < c[T + 1] and T >= 400 and c[k] >= 62.5 > c[k - 1] and win and c[end] >= 100 > c[end - 1], f"low, take-off, bounce, double: {b[0]}")
    x = lengths(c, L, end)
    ck(x["to_peak"] == 480 - 360 and abs(x["gain"] - 1.4) < 1e-9 and x["to_100"] == end - 360 and x["to_25"] == k - 360 and x["to_25"] < x["to_50"] < x["to_100"] and x["peak_known"], f"lengths: {x}")
    c2 = c.copy(); c2[430] = c2[429] * 0.9
    ck(abs(lengths(c2, L, end)["dip"] + 0.1) < 1e-9, "the deepest dip")
    c3 = _path((300, 100), (60, 50), (30, 65), (30, 49), (300, 49))
    ck([(z[3], z[4]) for z in bounces(c3)][:1] == [(int(np.flatnonzero(c3[390:] < 50)[0]) + 390, False)], f"an undercut low is a fizzle: {bounces(c3)[:1]}")
    c4 = _path((300, 100), (60, 50), (30, 65), (330, 110))
    z = bounces(c4)[0]
    ck(z[3] == z[1] + H and not z[4], "too slow is a fizzle, on the last day")
    ck(bounces(c4[:500])[-1][3] is None, "an unfinished bounce stays open")
    c5 = np.r_[_path((300, 100), (60, 50), (30, 65)), [48.0], np.full(5, 101.0), np.full(300, 101.0)]
    ck(not bounces(c5)[0][4], "below the low first, then double: a fizzle")
    tie = _path((300, 100), (60, 50)); tie = np.r_[tie, np.full(10, 60.0), [50.0], np.linspace(51, 120, 80), np.full(300, 118.0)]
    tie[371] = tie[360]
    ck(bounces(tie)[0][0] == 371, f"two equal lows: the later one {bounces(tie)[0]}")
    slow = np.r_[_path((300, 100), (60, 50)), [54.0], np.linspace(56, 62, 45), [63.0], np.full(230, 90.0), np.full(300, 101.0)]
    z = bounces(slow)[0]
    ck(z[1] + H < int(np.flatnonzero(slow[361:] >= 100)[0]) + 361 < z[2] + H and not z[4], f"the year runs from the take-off: {z}")
    two = _path((300, 100), (60, 50), (60, 80), (30, 64), (40, 85), (30, 130), (300, 130))
    z = bounces(two)
    ck([(q_[0], q_[4], q_[5]) for q_ in z][:2] == [(360, True, False), (450, True, True)], f"a second launch from a higher low is kept and marked: {z}")
    again = _path((300, 100), (60, 50), (20, 64), (10, 61), (10, 66), (10, 61), (10, 70), (300, 71))
    ck(len([q_ for q_ in bounces(again) if q_[0] == 360]) == 1, "crossing the line twice is one bounce")
    # the names of the phases
    r = np.random.default_rng(2)
    wob = lambda c_, s: c_ * np.exp(r.normal(0, s, len(c_)))
    sd = 0.02
    for nm, c_, T_, L_, want in (("straight down", _path((200, 100), (126, 60)), 326, 326, 0), ("down, then sideways", _path((200, 100), (80, 60), (46, 62)), 326, 280, 1), ("quiet", _path((200, 100), (126, 103)), 326, 200, 2),
                                 ("choppy", _path((200, 100), (42, 130), (42, 90), (42, 102)), 326, 284, 3), ("rising", _path((200, 100), (126, 130)), 326, 200, 4)):
        ck(phase(c_, T_, L_, sd) == want, f"phase '{nm}': {phase(c_, T_, L_, sd)}")
    ck(phase(_path((200, 100), (106, 60), (20, 60)), 326, 306, sd) == 0 and phase(_path((200, 100), (105, 60), (21, 60)), 326, 305, sd) == 1, "a month sideways is 21 sessions")
    u_ = 0.02 * np.sqrt(126)
    for q_, want in ((0.70, 2), (0.80, 4), (-0.70, 2), (-0.80, 0)):
        ck(phase(_path((200, 100), (126, 100 * np.exp(q_ * u_))), 326, 326 if q_ < 0 else 200, sd) == want, f"the line at 0.75 of a usual swing: {q_}")
    ck(phase(c, 50, 40, sd) is None, "too little history")
    # what was gone at month-end, by hand
    ends = np.array([350, 371, 392, 413, 434, 455, 476])
    g, s_ = caught(c, c, ends, 360, end)
    ck(abs(g - np.log(c[371] / c[360]) / np.log(2)) < 1e-12 and s_, "share gone at the first month-end after the low")
    ck(caught(c, c, np.array([350, end]), 360, end)[0] == 1.0, "nothing left when the double came first")
    ck(abs(after(c, c, 420) - (c[np.flatnonzero(c[421:673] <= 0.75 * c[421])[0] + 421] / c[421] - 1 if (c[421:673] <= 0.75 * c[421]).any() else c[672] / c[421] - 1)) < 1e-12, "the return after the bounce")
    ck(after(np.r_[np.full(10, 10.0), np.full(5, 7.0), np.full(300, 50.0)], np.full(315, 10.0), 5) == -0.30000000000000004 or abs(after(np.r_[np.full(10, 10.0), np.full(5, 7.0), np.full(300, 50.0)], np.full(315, 10.0), 5) + 0.3) < 1e-12, "stopped 25% down stays stopped")
    ck(luck(np.ones(12)) < 0.002 and luck(np.array([1.0, -1, 1, -1])) > 0.9 and abs(luck(np.array([1.0, 1, 1])) - 0.25) < 0.02, "the shuffle test is two-sided")
    fl = np.r_[c[:end + 5], np.full(30, c[end + 4]) * 10]
    ck(lengths(fl, L, end)["gain"] > 9 and lengths(fl, L, end, end + 5)["gain"] < 1.5 and not lengths(fl, L, end, end + 5)["peak_known"], "a bad price after the double ends the search for the peak")
    mk_ = lambda a, b: pd.DataFrame({"phase": [1] * 4, "winner": a, "exp": b, "ret": 0.0, "exp_ret": 0.0, "year": [2000, 2001, 2002, 2003]})
    lo_, hi_ = mk_([True, True, True, False], [0.5] * 4), mk_([True, False, False, False], [0.5] * 4)
    v1, v2 = verdicts(dict(zip(PERIODS, (hi_, lo_, lo_))))[1], verdicts(dict(zip(PERIODS, (lo_, lo_, lo_))))[1]
    ck(not v1["same_side"] and "no steady" in v1["say"] and v2["same_side"] and "more often" in v2["say"], f"steady means the same side in all three: {v1} {v2}")
    # nothing from after the bounce
    cal = pd.bdate_range("1993-01-29", "2026-12-28")
    n = len(cal)
    ms = pd.Series(100 * np.exp(np.cumsum(r.normal(0.0003, 0.009, n))), index=cal)
    def stock(i, plant):
        x = r.normal(0.0002, 0.012 + 0.012 * r.random(), n)
        if plant:
            for a in r.integers(500, n - 400, 9):                 # a long fall, a sideways stretch, then a strong year
                x[a - 170:a - 60] -= 0.006
                x[a - 60:a] *= 0.35
                x[a:a + 110] += 0.009
        q = np.exp(np.cumsum(x) - np.cumsum(x).mean()) * 40
        return pd.DataFrame({"Open": np.r_[q[0], q[:-1]] * np.exp(r.normal(0, 0.003, n)), "High": q, "Low": q, "Close": q, "Volume": r.lognormal(14, 0.3, n), "Traded": np.maximum(q, 5.0)}, index=cal)
    raw = {f"S{i:02d}": stock(i, True) for i in range(30)}
    yes = {t: pd.Series(True, index=cal) for t in raw}
    E = study(raw, yes, ms, PERIODS)
    early = [q_ for q_ in E.columns if q_ in FACTS or q_ in ("phase", "low", "takeoff")]
    row = E[(E["ticker"] == "S03")].iloc[len(E[E["ticker"] == "S03"]) // 2]
    k0 = cal.get_loc(row["bounce"])
    d2 = raw["S03"].copy()
    d2.iloc[k0 + 1:] = d2.iloc[k0 + 1:] * np.exp(np.cumsum(r.normal(0, 0.03, n - k0 - 1)))[:, None]
    m2 = ms.copy(); m2.iloc[k0 + 1:] *= 3
    E2 = study({"S03": d2}, {"S03": yes["S03"]}, m2, PERIODS)
    r2 = E2[E2["bounce"] == row["bounce"]]
    ck(len(r2) == 1 and all(r2.iloc[0][q_] == row[q_] or abs(r2.iloc[0][q_] - row[q_]) < 1e-12 for q_ in early), "what is said about 'before' does not change with what came after")
    ck(E["takeoff"].max() <= cal[n - 1 - H] and (E["low"] <= E["takeoff"]).all() and (E["takeoff"] < E["bounce"]).all() and set(E["period"]) == set(PERIODS), "dates in order; the last year left out")
    t_, i_ = row["ticker"], cal.get_loc(row["takeoff"])
    cc = raw[t_]["Close"].to_numpy()
    vv = raw[t_]["Volume"].to_numpy()
    ck(abs(row["before_3m"] - (cc[i_] / cc[i_ - 63] - 1)) < 1e-12 and abs(row["vol_base"] - vv[i_ - 20:i_ + 1].mean() / vv[i_ - 251:i_ + 1].mean()) < 1e-12 and abs(row["vol_thrust"] - vv[i_ + 1:k0 + 1].mean() / vv[i_ - 251:i_ + 1].mean()) < 1e-12, "facts by hand")
    l_ = pd.Series(np.log(cc / np.r_[np.nan, cc[:-1]]))
    ck(abs(row["sd_now"] ** 2 - np.mean([l_.iloc[k0 - z_ + 1:k0 + 1].var() for z_ in (21, 63, 252)])) < 1e-12 and abs(row["height"] - cc[k0] / cc[cal.get_loc(row["low"])]) < 1e-12, "volatility and height on the bounce day")
    ck(abs(row["mkt_off_high"] - (ms.iloc[i_] / ms.iloc[i_ - 251:i_ + 1].max() - 1)) < 1e-12 and row["mkt_since_low"] == 125 - int(np.argmin(ms.iloc[i_ - 125:i_ + 1])), "where the market stood at the take-off")
    lk = cal.get_loc(row["low"])
    ck(abs(row["off_high"] - (cc[lk] / cc[lk - 251:lk + 1].max() - 1)) < 1e-12 and row["decline_days"] == 251 - int(np.argmax(cc[lk - 251:lk + 1])), "the fall from the high")
    X = lookalikes(E[E["period"] == "2007-2018"])
    Y = X[X["exp"].notna()]
    ck(abs(Y["winner"].sum() - Y["exp"].sum()) < 1e-6 and np.allclose(X["odds"], odds(X["height"], X["sd_now"], H - X["thrust_days"])), "lookalikes add up")
    y_ = Y.iloc[7]
    o_ = X[(X["quarter"] == y_["quarter"]) & (X["group"] == y_["group"])].drop(y_.name)
    ck(abs(y_["exp"] - o_["winner"].mean()) < 1e-12 and abs(y_["exp_ret"] - o_["ret"].mean()) < 1e-12, "a bounce is compared with the others, not with itself")
    g_ = X.groupby("quarter")
    ck((g_["group"].max() <= GROUPS).all() and all(d_[d_["group"] == GROUPS]["odds"].min() >= d_[d_["group"] == 1]["odds"].max() for _, d_ in g_ if d_["group"].nunique() == GROUPS), "groups of like odds within the quarter")
    w_ = np.log(1.25) + np.cumsum(r.normal(0, 0.03, (20000, 200)), axis=1)
    u_, l_ = (w_ >= np.log(2)), (w_ < 0)
    first_ = lambda z_: np.where(z_.any(axis=1), z_.argmax(axis=1), 999)
    ck(abs((first_(u_) < first_(l_)).mean() - odds([1.25], [0.03], np.array([200]))[0]) < 0.03 and odds([1.25], [0.03], np.array([10 ** 6]))[0] - np.log(1.25) / np.log(2) < 1e-6, "the no-trend odds agree with a simulation")
    # a stock that died, a member only for a while, an unrecorded split
    die = raw["S05"].loc[:"2012-06-29"]
    Ed = study({"D": die, "M": raw["S06"], "X": raw["S07"]}, {"D": yes["S05"], "M": pd.Series(cal < "2009-01-01", index=cal), "X": yes["S07"]}, ms, PERIODS)
    ck(Ed[Ed.ticker == "D"]["takeoff"].max() > pd.Timestamp("2010-06-01") and (Ed[Ed.ticker == "M"]["bounce"] < "2009-01-01").all(), "dead stocks count until the end; members only while members")
    gp = raw["S09"].copy(); gp.loc["2012-03-01":"2012-03-08"] = np.nan; g5 = raw["S09"].copy(); g5.loc["2012-03-01":"2012-03-07"] = np.nan
    E0, E6, E5 = (study({"X": z_}, {"X": yes["S09"]}, ms, PERIODS) for z_ in (raw["S09"], gp, g5))
    ck((E6["takeoff"] < "2011-01-01").sum() == (E0["takeoff"] < "2011-01-01").sum() > 0 and (E6["takeoff"] > "2014-01-01").sum() == (E0["takeoff"] > "2014-01-01").sum() > 0, "a long gap costs only what surrounds it")
    ck(len(E5) >= len(E0) - 1 and len(E6) <= len(E5), "five missing days are bridged")
    qk = raw["S10"].copy()
    qk.iloc[-200:, :4] = np.r_[np.linspace(1, 0.4, 100), np.linspace(0.4, 1.4, 100)][:, None] * float(qk["Close"].iloc[-201])
    ck(not (study({"X": qk}, {"X": yes["S10"]}, ms, PERIODS | {"2019-2025": ("2019-01-01", "2026-12-31")})["takeoff"] > cal[n - 1 - H]).any(), "a quick winner of the last year is left out too")
    dq = raw["S10"].loc[:"2020-12-31"].copy()
    dq.iloc[-200:, :4] = np.r_[np.linspace(1, 0.4, 100), np.linspace(0.4, 1.4, 100)][:, None] * float(dq["Close"].iloc[-201])
    ck((study({"X": dq}, {"X": yes["S10"]}, ms, PERIODS)["takeoff"] > "2020-06-01").any(), "a stock that stopped trading keeps its last year")
    sx = raw["S08"].copy(); sx.loc["2010-03-01":, ["Open", "High", "Low", "Close"]] *= 2
    Es = study({"X": sx}, {"X": yes["S08"]}, ms, PERIODS)
    ck(not ((Es["takeoff"] > "2009-05-01") & (Es["takeoff"] < "2011-02-01") & (Es["bounce"] >= "2010-03-01")).any(), "nothing around an unrecorded split")
    ck(not ((Es["bounce"] > "2009-03-20") & (Es["bounce"] < "2010-03-01")).any(), "nor when the split falls in the year after the bounce")
    def made(*tail, start="2008-01-01", to=None):                 # flat, a fall to 50, then what is given
        q_ = _path((500, 100), (60, 50), *tail) * np.exp(np.random.default_rng(1).normal(0, 0.004, 561 + sum(z_[0] for z_ in tail)))
        ix = cal[cal >= start][:len(q_)]
        return pd.DataFrame({z_: q_ for z_ in ("Open", "High", "Low", "Close", "Traded")} | {"Volume": 1e6}, index=ix)
    on = lambda d_: study({"X": d_}, {"X": yes["S00"]}, ms, PERIODS)
    m1 = made((25, 110), (900, 112))
    m2_, m3 = m1.copy(), m1.copy()
    m2_.iloc[700:, :4] *= 10                                      # a bad price after the double, inside the year of the return
    m3.iloc[900:, :4] *= 10                                       # and one after it
    e1, e2, e3 = on(m1), on(m2_), on(m3)
    ck(len(e1) == 1 and e1["winner"].all() and len(e2) == 0 and len(e3) == 1 and e3["gain"].iloc[0] < 1.6 and not e3["peak_known"].iloc[0], f"bad prices after the double: {len(e1)} {len(e2)} {len(e3)}")
    e4 = on(made((30, 70)))                                       # up 40%, then it stops trading for good
    ck(len(e4) == 1 and not e4["winner"].iloc[0], "a stock that stops trading while a bounce is open counts as a fizzle")
    e5 = on(pd.concat([made((30, 70)), made((900, 100), start="2011-06-01")]))
    ck(not len(e5) or (e5["takeoff"] > "2011-06-01").all(), "a bounce cut off by a gap in the data is not counted")
    # everything through main()
    keep, g = (sl.load_membership, bd.fetch_prices, l2.REF, ph.WIDE_LIST), globals()
    dirs = (g["OUT_DATA"], g["OUT_LOGS"], MIN_EVENTS)
    spy = pd.DataFrame({q_: ms for q_ in ("Open", "High", "Low", "Close", "Traded")} | {"Volume": 1e8}, index=cal)
    allr = {**raw, "SPY": spy, **{f"OUT{i}": stock(i, True) for i in range(6)}}
    try:
        with tempfile.TemporaryDirectory() as td:
            g["OUT_DATA"], g["OUT_LOGS"], MIN_EVENTS = Path(td) / "d", Path(td) / "l", 50
            l2.REF, ph.WIDE_LIST = Path(td) / "ref.csv", Path(td) / "w.csv"
            pd.DataFrame([{"ticker": t, "year": 2006, "yahoo": 250, "renames": 0} for t in raw]).to_csv(l2.REF, index=False)
            pd.DataFrame({"ticker": [f"OUT{i}" for i in range(6)] + ["S01"]}).to_csv(ph.WIDE_LIST, index=False)
            sl.load_membership = lambda: (None, {t: [(pd.Timestamp("1996-01-02"), None)] for t in raw})
            one = pd.Series([2.0], index=[pd.Timestamp("1999-01-04")])
            def go():
                with contextlib.redirect_stdout(io.StringIO()) as so:
                    return main(), so.getvalue()
            bd.fetch_prices = lambda s_, st, **q_: ({t: allr[t] for t in s_ if t in allr and t not in ("S01", "S02")}, {t: one for t in s_})
            ck(go()[0] == 1 and not (Path(td) / "d").exists(), "a download that lost expected stocks: nothing written")
            bd.fetch_prices = lambda s_, st, **q_: ({t: allr[t] for t in s_ if t in allr}, {t: one.iloc[:0] for t in s_})
            ck(go()[0] == 1 and not (Path(td) / "d").exists(), "no splits: nothing written")
            bd.fetch_prices = lambda s_, st, **q_: ({t: allr[t].loc[st:] for t in s_ if t in allr}, {t: one for t in s_ if t in allr})
            rc, out = go()
            sm = json.loads((Path(td) / "d/summary.json").read_text())
            bo = pd.read_csv(Path(td) / "d/bounces.csv")
            ck(rc == 0 and set(sm["phases"]) == {*PERIODS, WIDE} and "nan" not in out and set(bo[bo["period"] == WIDE]["ticker"]) <= {f"OUT{i}" for i in range(6)}, f"a full run: {rc} {[x_ for x_ in out.splitlines() if 'nan' in x_][:3]}")
            v_ = sm["verdicts"][1]
            ck(v_["same_side"] and v_["p"] < 0.05 and "more often" in v_["say"], f"the planted 'fell, then went sideways' is found: {sm['verdicts']}")
            one_ = (Path(td) / "d/summary.json").read_text()
            ck(go()[0] == 0 and (Path(td) / "d/summary.json").read_text() == one_ and list((Path(td) / "l").glob("rerun_*.md")), "a second run writes only a re-run page")
            g["_demo"] = out
    finally:
        sl.load_membership, bd.fetch_prices, l2.REF, ph.WIDE_LIST = keep
        g["OUT_DATA"], g["OUT_LOGS"], MIN_EVENTS = dirs
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r = selftest()
        print(json.dumps(r, indent=1))
        sys.exit(0 if r["ok"] else 1)
    sys.exit(main())
