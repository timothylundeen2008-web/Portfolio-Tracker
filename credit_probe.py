"""
credit_probe.py  (v1.0 — 2026-11-29)
────────────────────────────────────
Measures how well the O11 engine's credit gate tracks the REAL high-yield spread. Changes nothing.

The engine's 50-day fast exit needs credit to confirm: VWEHX/VFITX (total return) below its own
50-day on 2 closes (offense_lab.CREDIT_PAIR). That is a fund-price ratio, not a spread. The real
spread, ICE BofA HY OAS (FRED BAMLH0A0HYM2), exists on FRED only for the last ~3 years (N100), so
this is the window measured.

  F  fund gate weak      VWEHX/VFITX below its 50-day, 2nd consecutive close  (the live rule)
  H  spread gate weak    HY OAS ABOVE its 50-day, 2nd consecutive close       (widening)
  A  alternative pair    HYG/IEF below its 50-day, 2nd consecutive close      (information only)

Reports (aggregate statistics only; no ICE series is written, N100):
  M1 daily agreement F vs H (and A vs H)
  M2 agreement on LIVE-GATE days: the engine in Offense the session before (the only state in which the
     gate can act; Defense/bear days excluded). The verdict measure; needs ≥ 20 days. Reported with the
     critical subset: those days with QQQ below its 50-day on 2 closes (one or two per episode).
  M3 lead/lag: for each H turn to weak, sessions until F turns (−20..+20)
  M4 freshness at run time: last bar of SPY, VWEHX, VFITX and of HY OAS

Interpretation (fixed before any run, claude/credit_probe_2026-11-29.md):
  Agreement alone can be inflated by chance (a gate that never fires agrees on every calm day), so the
  verdict also needs Cohen's kappa, and at least 5 live-gate days with the spread weak:
  M2 agreement ≥ 80% AND kappa ≥ 0.4  → the fund gate tracks the spread where it matters; keep it.
  agreement ≥ 60% AND kappa ≥ 0.2     → partial; recorded, no change.
  otherwise           → a poor spread proxy. A replacement needs its own pre-registered trial
                        (O11 was validated with this pair; swapping it is not a data fix).
The FRED key is read from FRED_API_KEY and never printed.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

VERSION = "v1.0"
SMA = 50
FUND = ("VWEHX", "VFITX")
ALT = ("HYG", "IEF")
HY = "BAMLH0A0HYM2"
FRED = "https://api.stlouisfed.org/fred"
OUT = Path("logs/credit_probe")


def two(x: pd.Series) -> pd.Series:
    """True on the 2nd consecutive known-True value (NaN is not True)."""
    k = (x == True) & x.notna()            # noqa: E712
    return (k & k.shift(1, fill_value=False)).where(x.notna())


def below_ma(s: pd.Series, n: int = SMA) -> pd.Series:
    ma = s.rolling(n, min_periods=n).mean()
    return (s < ma).where(ma.notna())


def fred_series(get: Callable, key: str, sid: str) -> pd.Series:
    import rc_probe as rp
    url = f"{FRED}/series/observations?series_id={sid}&observation_start=1990-01-01&file_type=json&api_key={key}"
    j = json.loads(rp.get_retry(get, url, key))
    obs = [(o["date"], o["value"]) for o in j.get("observations", []) if o.get("value") not in (".", "", None)]
    if not obs:
        raise RuntimeError(f"{sid}: no observations")
    return pd.Series([float(v) for _, v in obs], index=pd.to_datetime([d for d, _ in obs]), name=sid)


def yf_closes(tickers) -> dict:
    import yfinance as yf
    out = {}
    for t in tickers:
        df = yf.download(t, period="5y", auto_adjust=True, progress=False, threads=False)
        if df is None or df.empty:
            raise RuntimeError(f"{t}: no prices")
        c = df["Close"]
        c = c.iloc[:, 0] if isinstance(c, pd.DataFrame) else c
        c.index = pd.to_datetime(c.index).tz_localize(None).normalize()
        out[t] = c.dropna().astype(float)
    return out


def _gate_pair(px: dict, pair, cal) -> pd.Series:
    a, b = (px[t] for t in pair)
    return two(below_ma((a / b).reindex(cal).ffill(limit=3)))


def _agree_table(frame: pd.DataFrame, x: str, y: str) -> dict:
    """Agreement of two weak/not-weak gates on the rows where both are known (with Cohen's kappa)."""
    k = frame[[x, y]].notna().all(axis=1)
    fr = frame[k]
    if not len(fr):
        return {"n": 0}
    a, b = fr[x].astype(bool), fr[y].astype(bool)
    po = float((a == b).mean())
    pe = float(a.mean() * b.mean() + (1 - a.mean()) * (1 - b.mean()))
    kappa = None if pe >= 1.0 else round((po - pe) / (1 - pe), 3)
    return {"n": int(len(fr)), "agree_pct": round(100 * po, 1), "kappa": kappa,
            "hit_pct": round(100 * float((a & b).sum() / b.sum()), 1) if b.sum() else None,
            "both_weak": int((a & b).sum()), "only_" + x: int((a & ~b).sum()),
            "only_" + y: int((~a & b).sum()), "neither": int((~a & ~b).sum())}


def spread_weak_days(m: dict) -> int:
    """Days the SPREAD (H) was weak: both weak + spread only."""
    return int(m.get("both_weak", 0)) + int(m.get("only_H", 0))


def lead_lag(h: pd.Series, f: pd.Series, win: int = 20) -> list:
    """For each H turn to weak, sessions until F's nearest turn to weak within ±win (None if none)."""
    def turns(x):      # known not-weak → known weak; a gap is never a turn
        cur, prv = x.to_numpy(dtype=object), x.shift(1).to_numpy(dtype=object)
        return np.flatnonzero([c is True or c == 1.0 if (p is not None and not pd.isna(p) and not bool(p)
                                                          and c is not None and not pd.isna(c)) else False
                               for c, p in zip(cur, prv)])
    h_on, f_on = turns(h), turns(f)
    out = []
    for i in h_on:
        d = f_on - i
        d = d[np.abs(d) <= win]
        out.append(int(d[np.argmin(np.abs(d))]) if len(d) else None)
    return out


MIN_DECISION_DAYS = 20


def spread_gate(hy: pd.Series, cal) -> pd.Series:
    """H: HY OAS strictly above its 50-day (widening) on the 2nd consecutive close; value at d uses data <= d."""
    hyc = hy.reindex(pd.DatetimeIndex(cal)).ffill(limit=3)
    ma = hyc.rolling(SMA, min_periods=SMA).mean()
    return two((hyc > ma).where(ma.notna()))


MIN_SPREAD_WEAK = 5


def verdict_for(pct: Optional[float], n: int, kappa: Optional[float] = None, h_weak: int = 0) -> str:
    if pct is None or n < MIN_DECISION_DAYS:
        return f"INSUFFICIENT ({n} live-gate days; {MIN_DECISION_DAYS} needed): no verdict, no change"
    if h_weak < MIN_SPREAD_WEAK:
        return (f"INSUFFICIENT ({h_weak} live-gate days with the spread weak; {MIN_SPREAD_WEAK} needed): "
                "no verdict, no change")
    if kappa is None:
        return "INSUFFICIENT (kappa undefined: both gates constant on live-gate days): no verdict, no change"
    if pct >= 80 and kappa >= 0.4:
        return "TRACKS (≥ 80%, kappa ≥ 0.4): keep the fund gate"
    if pct >= 60 and kappa >= 0.2:
        return "PARTIAL (≥ 60%, kappa ≥ 0.2): recorded, no change"
    return "POOR (below the partial bar): a replacement needs its own pre-registered trial"


def measure(px: dict, hy: pd.Series, now_utc: Optional[str] = None) -> dict:
    cal = pd.DatetimeIndex(px["SPY"].index)
    hy = hy.copy(); hy.index = pd.to_datetime(hy.index).normalize()
    start = max(hy.index[0], max(px[t].index[0] for t in FUND))
    end = min(hy.index[-1], *(px[t].index[-1] for t in FUND))
    F = _gate_pair(px, FUND, cal)
    A = _gate_pair(px, ALT, cal) if all(t in px for t in ALT) else pd.Series(np.nan, index=cal)
    H = spread_gate(hy, cal)
    Q = two(below_ma(px["QQQ"].reindex(cal).ffill(limit=3)))
    import engine_layer as el
    est = el.states({t: px[t] for t in ("SPY", "QQQ", *FUND)})          # the live O11 rule
    in_off = (est.shift(1) == "OFF").reindex(cal).fillna(False) if est is not None else pd.Series(False, index=cal)
    w = (cal >= start) & (cal <= end)
    df = pd.DataFrame({"F": F, "H": H, "A": A, "Q": Q, "OFF": in_off}, index=cal)[w].iloc[SMA + 2:]
    known = df[["F", "H"]].notna().all(axis=1)
    d = df[known].astype(object)

    agree = lambda x, y, frame: _agree_table(frame, x, y)

    live = df[df["OFF"].astype(bool)]                                    # the gate can act only in Offense
    dec = live[live["Q"].fillna(False).astype(bool)]                      # ... and decides on these days
    ll = lead_lag(df["H"], df["F"])
    got = [x for x in ll if x is not None]
    m2 = agree("F", "H", live)
    verdict = verdict_for(m2.get("agree_pct"), m2.get("n", 0), m2.get("kappa"), spread_weak_days(m2))
    m2_any = agree("F", "H", df[df["Q"].fillna(False).astype(bool)])     # information: any state
    return {
        "version": VERSION, "window": [str(df.index[0].date()), str(df.index[-1].date())] if len(df) else None,
        "M1_daily": {"F_vs_H": agree("F", "H", df), "A_vs_H": agree("A", "H", df)},
        "M2_decision_days": {"F_vs_H": m2, "A_vs_H": agree("A", "H", live), "F_vs_H_qqq_down": agree("F", "H", dec),
                             "F_vs_H_any_state": m2_any},
        "M3_lead_lag": {"h_turns": len(ll), "matched": len(got),
                        "median_sessions_F_after_H": (float(np.median(got)) if got else None),
                        "F_first": sum(1 for x in got if x < 0), "same_day": sum(1 for x in got if x == 0),
                        "H_first": sum(1 for x in got if x > 0)},
        "M4_freshness": {"run_utc": now_utc or datetime.now(timezone.utc).isoformat(timespec="minutes"),
                         **{t: str(px[t].index[-1].date()) for t in ("SPY", *FUND) if t in px},
                         "HY_OAS": str(hy.index[-1].date())},
        "share_weak_pct": {"F": round(100 * float(d["F"].astype(bool).mean()), 1) if len(d) else None,
                           "H": round(100 * float(d["H"].astype(bool).mean()), 1) if len(d) else None},
        "verdict": verdict,
    }


def report(r: dict) -> str:
    L = [f"# Credit probe — {r['M4_freshness']['run_utc'][:10]} ({r['version']})", "",
         "Engine credit gate (VWEHX/VFITX below its 50-day, 2 closes) vs the real HY OAS (above its 50-day, "
         "2 closes). Aggregate statistics only (N100). Measures; changes nothing.", "",
         f"**Window:** {r['window'][0]} → {r['window'][1]}" if r.get("window") else "**Window:** none", "",
         f"**Verdict (M2, set before the run): {r['verdict']}**", "",
         "| Measure | n | agree | kappa | gate hit rate | both weak | only gate | only spread | neither |",
         "|---|---|---|---|---|---|---|---|---|"]
    for lab, m in (("M1 all days, VWEHX/VFITX", r["M1_daily"]["F_vs_H"]), ("M1 all days, HYG/IEF", r["M1_daily"]["A_vs_H"]),
                   ("**M2 live-gate days (Offense), VWEHX/VFITX — verdict**", r["M2_decision_days"]["F_vs_H"]),
                   ("M2 live-gate days, HYG/IEF", r["M2_decision_days"]["A_vs_H"]),
                   ("M2 critical: Offense + QQQ 2 closes below 50-day", r["M2_decision_days"]["F_vs_H_qqq_down"]),
                   ("M2 QQQ-down days in any state (info)", r["M2_decision_days"]["F_vs_H_any_state"])):
        if not m.get("n"):
            L.append(f"| {lab} | 0 | — | — | — | — | — | — | — |"); continue
        o = [v for k, v in m.items() if k.startswith("only_")]
        hr = "—" if m.get("hit_pct") is None else f"{m['hit_pct']}%"
        L.append(f"| {lab} | {m['n']} | {m['agree_pct']}% | {m.get('kappa')} | {hr} | {m['both_weak']} | {o[0]} | "
                 f"{o[1]} | {m['neither']} |")
    ll, fr = r["M3_lead_lag"], r["M4_freshness"]
    L += ["", f"**M3 lead/lag:** {ll['h_turns']} spread turns to weak; {ll['matched']} matched within ±20 sessions; "
              f"median {ll['median_sessions_F_after_H']} sessions (gate after spread > 0); gate first {ll['F_first']}, "
              f"same day {ll['same_day']}, spread first {ll['H_first']}.",
          f"**Share of days weak:** gate {r['share_weak_pct']['F']}%, spread {r['share_weak_pct']['H']}%.",
          f"**M4 freshness at {fr['run_utc']}:** SPY {fr.get('SPY')}, VWEHX {fr.get('VWEHX')}, VFITX {fr.get('VFITX')}, "
          f"HY OAS {fr['HY_OAS']}."]
    return "\n".join(L) + "\n"


def main(get: Optional[Callable] = None, closes_fn: Optional[Callable] = None, out_dir: Path = OUT) -> int:
    import rc_probe as rp
    key = os.environ.get("FRED_API_KEY", "").strip()
    if not key:
        print("FRED_API_KEY is not set"); return 1
    try:                                   # every path is scrubbed: the key never reaches the log
        try:
            hy = fred_series(get or rp.http_get, key, HY)
            px = (closes_fn or yf_closes)(("SPY", "QQQ", *FUND, *ALT))
        except Exception as e:
            print("DATA FAILURE (no report): " + rp.scrub(f"{type(e).__name__}: {e}", key)); return 1
        r = measure(px, hy)
        out_dir.mkdir(parents=True, exist_ok=True)
        md = report(r)
        (out_dir / f"{r['M4_freshness']['run_utc'][:10]}.md").write_text(md)
        (out_dir / "latest.md").write_text(md)
        print(md)
        return 0
    except Exception as e:
        print("FAILED (no report): " + rp.scrub(f"{type(e).__name__}: {e}", key)); return 1


# ── selftest (offline) ──────────────────────────────────────────────────────

def selftest() -> dict:
    f = []
    rng = np.random.default_rng(7)
    cal = pd.bdate_range("2021-01-04", periods=1300)
    n = len(cal)
    stress = np.zeros(n)                                                     # short credit scares in an uptrend
    for s0 in range(420, n - 40, 110):
        stress[s0:s0 + 30] = 1
    hy = pd.Series(3.5 + np.cumsum(np.where(stress > 0, 0.04, -0.012) + rng.normal(0, 0.005, n)), index=cal)
    hy = hy.iloc[300:]                                                       # FRED's ~3-year window
    hy = hy.drop(hy.index[::23])                                             # FRED gaps (bond holidays)
    mk = lambda drift, sd=0.002: pd.Series(100 * np.exp(np.cumsum(drift + rng.normal(0, sd, n))), index=cal)
    px = {"SPY": mk(0.0012, 0.001), "QQQ": mk(np.where(stress > 0, -0.004, 0.0035), 0.001),
          "VWEHX": mk(np.where(stress > 0, -0.003, 0.001), 0.0005), "VFITX": mk(0.0001, 0.0005),
          "HYG": mk(np.where(stress > 0, -0.003, 0.001), 0.0005), "IEF": mk(0.0001, 0.0005)}
    r = measure(px, hy, now_utc="2026-11-29T23:00+00:00")
    m2 = r["M2_decision_days"]["F_vs_H"]
    if not m2.get("n") or m2["agree_pct"] < 80 or not r["verdict"].startswith("TRACKS"):
        f.append(f"a gate built on the same stress must TRACK the spread on decision days: {m2} {r['verdict']}")
    if r["window"][0] < str(hy.index[0].date()):
        f.append("the window must start no earlier than the first HY OAS observation")
    # an unrelated gate must not be reported as tracking
    px2 = dict(px, VWEHX=mk(0.0003 + 0.004 * np.sin(np.arange(n) / 9.0), 0.0005))
    r2 = measure(px2, hy, now_utc="x")
    if r2["verdict"].startswith("TRACKS"):
        f.append(f"an unrelated fund ratio must not TRACK: {r2['M2_decision_days']['F_vs_H']}")
    # helpers
    x = pd.Series([True, True, np.nan, True, False, True, True])
    if two(x).fillna(-1).tolist() != [False, True, -1, False, False, False, True]:
        f.append(f"two(): 2nd consecutive known True only: {two(x).tolist()}")
    h = pd.Series([False, True, True, False, False, False]); g = pd.Series([False, False, False, True, True, False])
    if lead_lag(h, g, 5) != [2]:
        f.append(f"lead_lag: gate 2 sessions after spread: {lead_lag(h, g, 5)}")
    # verdict thresholds (docstring) and the minimum sample
    V = verdict_for
    if not (V(80.0, 20, 0.4, 5).startswith("TRACKS") and V(79.9, 20, 0.9, 5).startswith("PARTIAL")
            and V(95.0, 20, 0.39, 5).startswith("PARTIAL") and V(60.0, 20, 0.2, 5).startswith("PARTIAL")
            and V(59.9, 20, 0.9, 5).startswith("POOR") and V(90.0, 20, 0.19, 5).startswith("POOR")
            and V(95.0, 19, 0.9, 5).startswith("INSUFFICIENT") and V(None, 0).startswith("INSUFFICIENT")
            and V(95.0, 40, 0.9, 4).startswith("INSUFFICIENT") and V(95.0, 40, None, 9).startswith("INSUFFICIENT")):
        f.append("verdict bars: 80% & kappa 0.4 / 60% & kappa 0.2, ≥ 20 live-gate days, ≥ 5 with the spread weak")
    # kappa and the spread-weak count, by hand (review 4): 2x2 of both 30, only F 10, only H 10, neither 50
    _tf = pd.DataFrame({"F": [True] * 40 + [False] * 60, "H": [True] * 30 + [False] * 10 + [True] * 10 + [False] * 50})
    _po, _pe = 0.8, 0.4 * 0.4 + 0.6 * 0.6
    if spread_weak_days({"both_weak": 3, "only_F": 7, "only_H": 4}) != 7:
        f.append("the spread-weak count must be both_weak + only_H (days the SPREAD was weak)")
    _a = _agree_table(_tf, "F", "H")
    if abs(_a["kappa"] - round((_po - _pe) / (1 - _pe), 3)) > 1e-9 or _a["only_H"] != 10 or _a["only_F"] != 10:
        f.append(f"kappa must be Cohen's (0.583 here): {_a}")
    # a gate that almost never fires must not pass on chance agreement (review 3)
    r3 = measure(dict(px, VWEHX=mk(0.003, 0.0002)), hy, now_utc="x")
    if r3["verdict"].startswith(("TRACKS", "PARTIAL")):
        f.append(f"a gate that never fires must not TRACK or be PARTIAL: {r3['M2_decision_days']['F_vs_H']} {r3['verdict']}")
    # decision days only while the engine was in Offense the session before
    import engine_layer as el
    est = el.states({t: px[t] for t in ("SPY", "QQQ", *FUND)})
    n_off = int((est.shift(1) == "OFF").reindex(pd.date_range(r["window"][0], r["window"][1], freq="B"))
                .fillna(False).sum())
    m2s = r["M2_decision_days"]
    if not (0 < m2s["F_vs_H"]["n"] <= n_off) or m2s["F_vs_H_qqq_down"]["n"] > m2s["F_vs_H"]["n"] or \
            m2s["F_vs_H_qqq_down"]["n"] > m2s["F_vs_H_any_state"]["n"] or not m2s["F_vs_H_qqq_down"].get("n"):
        f.append(f"live-gate days must be the engine in Offense the session before: {m2s['F_vs_H']['n']} vs {n_off}")
    # no look-ahead: H at a date is unchanged when later data is removed
    d0 = hy.index[400]
    r_cut = measure({t: v[v.index <= d0] for t, v in px.items()}, hy[hy.index <= d0], now_utc="x")
    if r_cut["window"][1] != str(d0.date()):
        f.append("look-ahead check: the cut window must end at the cut date")
    calx = pd.DatetimeIndex(px["SPY"].index)
    hfull = spread_gate(hy, calx)
    _lk = []
    for dc in calx[(calx > hy.index[200]) & (calx < hy.index[-5])][::3]:   # calendar cuts, gap days included
        hp = spread_gate(hy[hy.index <= dc], calx[calx <= dc])
        _lk.append(hp.iloc[-1] is hfull.loc[dc] or (pd.isna(hp.iloc[-1]) and pd.isna(hfull.loc[dc]))
                   or hp.iloc[-1] == hfull.loc[dc])
    if not all(_lk) or len(_lk) < 50:
        f.append("look-ahead: the spread gate at a date must use data up to that date only")
    # turns: a gap is never a turn
    hg = pd.Series([False, np.nan, True, True, False, True], dtype=object)
    if lead_lag(hg, pd.Series([False, False, False, False, False, True], dtype=object), 5) != [0]:
        f.append(f"lead_lag: NaN → weak is not a turn; known False → True is: {lead_lag(hg, hg, 5)}")
    # the key never reaches the output, on any path
    import io, contextlib, tempfile
    os.environ["FRED_API_KEY"] = " SECRETKEY123 "
    try:
        def bad_get(url):
            raise RuntimeError(f"HTTP 500 for {url}")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc1 = main(get=bad_get, closes_fn=lambda t: px, out_dir=Path(tempfile.mkdtemp()))
        def boom(t):
            raise ValueError("SECRETKEY123 leaked by yfinance")
        with contextlib.redirect_stdout(buf):
            rc2 = main(get=lambda u: json.dumps({"observations": [{"date": str(d.date()), "value": str(v)}
                                                                  for d, v in hy.items()]}).encode(),
                       closes_fn=boom, out_dir=Path(tempfile.mkdtemp()))
        if rc1 != 1 or rc2 != 1 or "SECRETKEY123" in buf.getvalue():
            f.append(f"the FRED key must be scrubbed on every failure path (rc {rc1}/{rc2})")
    finally:
        os.environ.pop("FRED_API_KEY", None)
    md = report(r)
    if "Verdict" not in md or "N100" not in md or "M4 freshness" not in md:
        f.append("report must carry the verdict, the N100 note and freshness")
    if any(str(round(v, 2)) in md for v in hy.iloc[-5:]):
        f.append("N100: the report must not contain spread values")
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        res = selftest(); print(json.dumps(res, indent=2)); sys.exit(0 if res["ok"] else 1)
    sys.exit(main())
