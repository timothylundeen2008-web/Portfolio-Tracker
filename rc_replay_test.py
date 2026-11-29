"""
rc_replay_test.py — offline selftest for rc_replay.py (run: python rc_replay.py --selftest).

Synthetic FRED replies (daily, first-release with realtime dates, pre-ALFRED rows), a synthetic Shiller
workbook and synthetic prices. The replay window is shortened by patching rc_replay's dates so the
test runs in a couple of minutes; the code path is the production one.
"""
from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

import hedge_lab as hl
import offense_lab as ol
import regime_classifier as rc
import rc_replay as R

KEY = "SECRETKEY123"


def _walk(rng, n, lo, hi, start, vol):
    x = [start]
    for _ in range(n - 1):
        x.append(min(hi, max(lo, x[-1] + rng.normal(0, vol))))
    return np.array(x)


def fake_fred(seed=3, bump_after=None):
    """A get(url) that serves synthetic FRED replies. bump_after: values dated after it are changed."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("1990-01-02", "2026-11-26")
    n = len(days)
    baa = _walk(rng, n, 1.2, 6.5, 2.0, 0.03)
    series = {
        "DFF": (days, _walk(rng, n, 0.05, 6.0, 3.0, 0.02)),
        "DGS10": (days, _walk(rng, n, 0.6, 7.0, 5.0, 0.03)),
        "DGS2": (days, _walk(rng, n, 0.1, 7.0, 4.5, 0.03)),
        "BAA10Y": (days, baa),
        "DTWEXB": (days[(days >= "1995-01-04") & (days <= "2019-12-31")], None),
        "DTWEXBGS": (days[days >= "2006-01-02"], None),
        "DFII10": (days[days >= "2003-01-02"], None),
        "T10YIE": (days[days >= "2003-01-02"], None),
    }
    out = {}
    for sid, (d, v) in series.items():
        if v is None:
            v = _walk(rng, len(d), -1.0, 4.0, 1.0, 0.03) if sid in ("DFII10", "T10YIE") else \
                100 * np.exp(np.cumsum(rng.normal(0, 0.003, len(d))))
        out[sid] = pd.Series(v, index=d)
    hy_days = days[days >= "2023-11-28"]
    b = out["BAA10Y"].reindex(hy_days)
    hy = pd.Series(1.6 * b.to_numpy() + 0.3 + rng.normal(0, 0.05, len(b)), index=hy_days)
    later = pd.bdate_range("2026-11-30", "2027-03-31")     # data after the frozen overlap end must be ignored
    later_b = pd.Series(_walk(rng, len(later), 3.5, 6.5, 5.0, 0.05), index=later)
    out["BAA10Y"] = pd.concat([out["BAA10Y"], later_b])
    out["BAMLH0A0HYM2"] = pd.concat([hy, pd.Series(0.2 * later_b.to_numpy() + 9.0, index=later)])
    months = pd.date_range("1990-01-01", "2026-10-01", freq="MS")
    rel = {}
    for sid, first_vintage, f in (("CPIAUCNS", "1990-01-01", "M"), ("CPIAUCSL", "1990-01-01", "M"),
                                  ("PAYEMS", "1990-01-01", "M"), ("RSAFS", "2001-06-13", "M"),
                                  ("UMCSENT", "1998-07-31", "M"), ("ICSA", "2009-05-28", "W")):
        obs = months if f == "M" else pd.date_range("1990-01-06", "2026-11-21", freq="W-SAT")
        val = 100 * np.exp(np.cumsum(rng.normal(0.002, 0.004, len(obs)))) if sid != "UMCSENT" \
            else _walk(rng, len(obs), 50, 110, 85, 2.0)
        if sid == "ICSA":
            val = _walk(rng, len(obs), 180000, 700000, 300000, 8000)
        lag = pd.Timedelta(days=40 if f == "M" else 5)
        rt = [max(o + (pd.offsets.MonthEnd(0) if f == "M" else pd.Timedelta(0)) + lag, pd.Timestamp(first_vintage))
              for o in obs]
        rel[sid] = (obs, val, rt)
    if bump_after is not None:
        ba = pd.Timestamp(bump_after)
        for sid, s in out.items():
            s = s.copy(); s[s.index >= ba] = s[s.index >= ba] * 1.3 + 0.7; out[sid] = s
        for sid, (o, v, rt) in rel.items():
            v = v.copy()
            v[np.array([x >= ba for x in rt])] *= 0.8
            rel[sid] = (o, v, rt)

    def get(url):
        if KEY not in url:
            raise AssertionError("FRED request without the key")
        sid = url.split("series_id=")[1].split("&")[0]
        if "output_type=4" in url:
            o, v, rt = rel[sid]
            fv = min(rt)
            keep = [(a, b, c) for a, b, c in zip(o, v, rt) if not (c == fv and (c - a).days > (70 if sid != "ICSA" else 12))]
            return json.dumps({"observations": [{"date": str(a.date()), "value": f"{b:.4f}", "realtime_start": str(c.date())}
                                                for a, b, c in keep]}).encode()
        if sid in rel:
            o, v, rt = rel[sid]
            if "realtime_start=" in url:      # a vintage snapshot: values as published then
                day = pd.Timestamp(url.split("realtime_start=")[1].split("&")[0])
                return json.dumps({"observations": [{"date": str(a.date()), "value": f"{b:.4f}"}
                                                    for a, b, c in zip(o, v, rt) if c <= day or a < day - pd.Timedelta(days=90)]}).encode()
            k = 1.0 if sid == "CPIAUCNS" else 1.05       # current values carry later revisions
            return json.dumps({"observations": [{"date": str(a.date()), "value": f"{b * k:.4f}"} for a, b in zip(o, v)]}).encode()
        s = out[sid]
        return json.dumps({"observations": [{"date": str(a.date()), "value": f"{b:.4f}"} for a, b in s.items()]}).encode()
    return get, out, rel


def fake_cape(end="2026-10-01"):
    months = pd.date_range("1990-01-01", end, freq="MS")
    rows = [["Shiller data"] + [None] * 4, [None] * 5,
            ["Date", "P", "D", "E", "CAPE"]]
    rows += [[float(f"{m.year}.{m.month:02d}"), 100.0, 2.0, 5.0, 20 + 10 * np.sin(i / 30)] for i, m in enumerate(months)]
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        pd.DataFrame(rows).to_excel(w, sheet_name="Data", header=False, index=False)
    return buf.getvalue()


def fake_closes(seed=5, bump_after=None):
    rng = np.random.default_rng(seed)
    cal = pd.bdate_range("2002-01-02", "2026-11-27")
    n = len(cal)
    reg = np.where((np.arange(n) // 400) % 2 == 0, 0.0006, -0.0005)
    mk = rng.normal(reg, 0.011)
    tick = set(hl.all_tickers()) | set(ol.EXTRA_TICKERS)
    closes = {}
    for t in sorted(tick):
        if t == "^IRX":
            closes[t] = pd.Series(3.0, index=cal)
            continue
        beta = 1.3 if t == "QQQ" else (0.0 if t in ("VUSTX", "GC=F", "AQMIX", "BIL", "VBMFX") else 0.9)
        closes[t] = pd.Series(100 * np.exp(np.cumsum(beta * mk + rng.normal(0.0001, 0.006, n))), index=cal)
    if bump_after is not None:
        ba = pd.Timestamp(bump_after)
        for t, s in closes.items():
            s = s.copy(); s[s.index > ba] *= np.linspace(0.97, 0.5, int((s.index > ba).sum())); closes[t] = s
    return closes


@contextlib.contextmanager
def short_window():
    old = (R.CLASSIFY_START, R.BOOK_START, R.SPLIT)
    R.CLASSIFY_START, R.BOOK_START, R.SPLIT = pd.Timestamp("2022-09-01"), pd.Timestamp("2022-12-01"), pd.Timestamp("2024-06-03")
    try:
        yield
    finally:
        R.CLASSIFY_START, R.BOOK_START, R.SPLIT = old


def growth_fn_real():
    here = Path(__file__).resolve().parent
    cand = [os.environ.get("MARKETS_DIR", ""), str(here / "markets/Dashboard/Repression_Dashboard_Claude"),
            str(here.parent / "mechanically-architected/Dashboard/Repression_Dashboard_Claude")]
    for c in cand:
        if c and (Path(c) / "growth_signals.py").exists():
            sys.path.insert(0, c)
            import growth_signals as gs
            return lambda pf: gs.assess(pf, "")
    return None


def selftest() -> dict:
    f = []
    # 1. credit map: monotone, frozen at OVERLAP_END, tails extend with positive slopes
    get, out, rel = fake_fred()
    hy, baa = out["BAMLH0A0HYM2"], out["BAA10Y"]
    m = R.build_map(hy, baa)
    xs = np.linspace(0.5, 8, 200)
    ys = R.apply_map(m, xs)
    if np.any(np.diff(ys) < -1e-12) or m["slope_hi"] <= 0 or m["slope_lo"] <= 0:
        f.append("map must be monotone with positive tails")
    hy2 = hy.copy(); hy2[hy2.index > R.OVERLAP_END] = 99.0
    if R.build_map(hy2, baa)["xh"] != m["xh"]:
        f.append("map must use only the overlap through 2026-11-27")
    ov = pd.concat([hy.rename("h"), baa.rename("b")], axis=1).dropna()
    ov = ov[ov.index <= R.OVERLAP_END]
    if abs(float(R.apply_map(m, [float(ov["b"].median())])[0]) - float(ov["h"].median())) > 0.02:
        f.append("quantile map: the BAA median must map to the HY median")
    # 2. first-release availability, pre-ALFRED fallback
    av = R.release_series(get, "RSAFS", KEY, "M")
    _fr = R.fred_first_release(get, "ICSA", KEY)
    if not len(_fr) or _fr["obs"].min() < pd.Timestamp("2009-01-01"):
        f.append("fixture: output_type=4 must return rows and omit pre-archive observations, as the real FRED does")
    # seam: pre-archive values come from the first vintage (unrevised), never the revised current series
    _rs = R.release_series(get, "RSAFS", KEY, "M").set_index("obs")
    _, _, _rel = rel["RSAFS"]
    _v0 = dict(zip(rel["RSAFS"][0], rel["RSAFS"][1]))
    _o = pd.Timestamp("1999-06-01")
    if abs(_rs.loc[_o, "value"] - _v0[_o]) > 1e-3:
        f.append(f"pre-archive rows must come from the first vintage, not revised current values "
                 f"({_rs.loc[_o, 'value']} vs {_v0[_o]:.4f})")
    if not _rs["avail"].is_monotonic_increasing:
        f.append("usable-from dates must never go backwards in observation order")
    # a payroll-like series (released ~8 days after month end) whose archive starts 2005-06: the pre-archive
    # May row (month end + 45) must not become usable after the archived June row (released 8 July)
    _m = pd.date_range("2003-01-01", "2006-12-01", freq="MS")

    def pay_get(url):
        if "output_type=4" in url:
            rows = [(o, o + pd.offsets.MonthEnd(0) + pd.Timedelta(days=8)) for o in _m if o >= pd.Timestamp("2005-06-01")]
            return json.dumps({"observations": [{"date": str(o.date()), "value": "100", "realtime_start": str(r.date())}
                                                for o, r in rows]}).encode()
        return json.dumps({"observations": [{"date": str(o.date()), "value": "99"} for o in _m]}).encode()
    _p = R.release_series(pay_get, "TST", KEY, "M").set_index("obs")
    if not _p["avail"].is_monotonic_increasing or _p.loc[pd.Timestamp("2005-06-01"), "avail"] < _p.loc[pd.Timestamp("2005-05-01"), "avail"]:
        f.append("seam: a later observation must never be usable before an earlier one (payroll-like case)")
    r0 = av[av["obs"] == pd.Timestamp("1995-03-01")].iloc[0]
    r1 = av[av["obs"] == pd.Timestamp("2010-03-01")].iloc[0]
    if not r0["pre_alfred"] or r0["avail"] != pd.Timestamp("1995-03-31") + pd.Timedelta(days=R.MONTHLY_LAG):
        f.append(f"pre-ALFRED rows usable after month end + lag ({r0['avail']})")
    if r1["pre_alfred"] or r1["avail"] != r1["rt"]:
        f.append("archived rows usable from their first-release date")
    wk = R.release_series(get, "ICSA", KEY, "W")
    if wk["obs"].min() > pd.Timestamp("1990-02-01") or wk["obs"].duplicated().any():
        f.append("claims must reach back before the archive (from the current series), without duplicates")
    w0 = wk[wk["obs"] == pd.Timestamp("2005-01-08")].iloc[0]
    if w0["avail"] != pd.Timestamp("2005-01-13"):
        f.append(f"pre-2009 claims usable 5 days after the week ends ({w0['avail']})")
    wb = wk.set_index("obs")
    if wb.loc[pd.Timestamp("2009-04-25"), "avail"] != pd.Timestamp("2009-04-30") or \
            wb.loc[pd.Timestamp("2009-05-23"), "avail"] != pd.Timestamp("2009-05-28") or wb.loc[pd.Timestamp("2009-05-23"), "pre_alfred"]:
        f.append("archive boundary: rows released on the first vintage within a normal lag keep their real date; "
                 "older ones use the fixed lag")
    try:
        R.build_map(hy[hy.index >= "2024-02-01"], baa)
        f.append("the map must start at the frozen 2023-11-28 overlap start")
    except RuntimeError:
        pass
    # 3. point-in-time view
    closes = fake_closes()
    inp = R.load_inputs(get, KEY, closes, fake_cape())
    pit = inp["pit"]
    t = pd.Timestamp("2015-06-10")
    pf = pit.view(t)
    s = pf("DFF", "", "2015-01-01")
    if s.index[-1] >= t or s.index[-1] != pd.Timestamp("2015-06-09"):
        f.append("daily series must end the session before t")
    h = pf("BAMLH0A0HYM2", "", None)
    bd, bv = inp["pit"].daily["BAA10Y"]
    want = R.apply_map(inp["hymap"], [pd.Series(bv, index=pd.DatetimeIndex(bd)).asof(pd.Timestamp("2015-06-09"))])[0]
    if abs(float(h.iloc[-1]) - want) > 1e-9:
        f.append("hy_oas must be the HY-equivalent of the previous session's BAA10Y")
    c = pf("CPIAUCNS", "", None)
    if (c.index + pd.offsets.MonthEnd(0) + pd.Timedelta(days=40) > t).any():
        f.append("monthly releases must be usable only from their release date")
    try:
        pf("XYZ123", "", None)
        f.append("an unknown series must raise")
    except KeyError:
        pass
    if len(pf("BAMLC0A0CM", "", None)):
        f.append("IG OAS stays empty (unused)")
    d = pf("DTWEXBGS", "", None)
    if d.index[0] > pd.Timestamp("2014-01-01") or not len(d):
        f.append("dollar must be the spliced series")
    if R.cape_known(inp["cape"], pd.Timestamp("2015-06-10")) != float(inp["cape"].loc["2015-04-01"]):
        f.append("CAPE for month m usable from the end of month m+1")
    # Shiller's file stops in 2023 (the Yale file ends 2023-09): accepted, last value carried, reported
    inp23 = R.load_inputs(get, KEY, closes, fake_cape("2023-09-01"))
    if R.cape_known(inp23["cape"], pd.Timestamp("2026-06-01")) != float(inp23["cape"].iloc[-1]) or \
            not any("CAPE (Shiller) ends 2023-09-01" in g for g in inp23["gaps"]):
        f.append("a CAPE file ending 2023-09 must load, carry its last value forward and be reported")
    try:
        R.load_inputs(get, KEY, closes, fake_cape("2022-12-01"))
        f.append("a CAPE file ending before 2023-06 must stop the run")
    except RuntimeError:
        pass
    # 4. sealed: no live fetch
    with R.sealed():
        try:
            rc._inline_fetch_prices("SPY", "1y")
            f.append("sealed() must block live price fetches")
        except RuntimeError:
            pass
        if rc.prior_regime_from_disk() is not None:
            f.append("sealed() must stop the disk read of a prior regime")
    if rc.compute_signals.__defaults__[1] is not rc._inline_fetch_fred:
        f.append("sealed() must restore the defaults")
    # 5. replay through the LIVE functions, on a short window
    gfn = growth_fn_real()
    data = ol.build_data(closes)
    prices = R.Prices(data)
    calls = {"classify": 0, "full": 0}
    orig_c, orig_f = rc.classify_regime, rc.full_assessment

    def spy_c(*a, **k):
        calls["classify"] += 1
        return orig_c(*a, **k)

    def spy_f(*a, **k):
        calls["full"] += 1
        return orig_f(*a, **k)
    with short_window():
        days = data["cal"][(data["cal"] >= R.CLASSIFY_START)]
        rc.classify_regime, rc.full_assessment = spy_c, spy_f
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rep = R.replay(pit, prices, inp["cape"], gfn, days, progress=False)
        finally:
            rc.classify_regime, rc.full_assessment = orig_c, orig_f
        n = len(days)
        if calls["full"] != n or calls["classify"] < n:
            f.append(f"the live full_assessment / classify_regime must run every session ({calls}, {n} days)")
        rows = rep["rows"]
        keys = {r["raw"] for r in rows}
        if len(keys) < 2:
            f.append(f"fixture must produce more than one regime ({keys})")
        # confirmation: conf changes only on the 2nd consecutive print
        for i in range(2, len(rows)):
            a, b = rows[i - 1], rows[i]
            if b["conf"] != a["conf"] and not (b["raw"] == a["raw"] == b["conf"]):
                f.append(f"confirmation broken on {b['date'].date()}"); break
        if not any(rows[i]["raw"] != rows[i]["conf"] for i in range(len(rows))):
            f.append("fixture: the confirmation rule never bit")
        # gates: the confirmed book is the gated target_weights; gating changes something
        k = 300
        pp = prices.view(list(prices.cal).index(rows[k]["date"]))
        with R.sealed():
            A = rc.full_assessment("", fetch_fred=pit.view(rows[k]["date"]), fetch_prices=pp, cape=rows[k]["cape"],
                                   top20_concentration_pct=None, growth=None, prior_regime=rows[k - 1]["raw"])
            wc = R._norm_w(rc.target_weights(rows[k]["conf"], fetch_prices=pp, signals=A["signals"], gate=True))
        if wc != rows[k]["wc"]:
            f.append("RO's Balanced book must be the gated target_weights of the confirmed regime")
        ungated = R._norm_w(rc.target_weights(R.FIXED_KEY, gate=False))
        if all(r["wfg"] == ungated for r in rows):
            f.append("fixture: the gates never changed the fixed book")
        # look-ahead: change every input after X; rows up to X must not move
        X = rows[len(rows) // 2]["date"]
        get2, _, _ = fake_fred(bump_after=X)
        closes2 = fake_closes(bump_after=X)
        inp2 = R.load_inputs(get2, KEY, closes2, fake_cape())
        inp2["hymap"] = inp["hymap"]
        data2 = ol.build_data(closes2)
        with contextlib.redirect_stdout(io.StringIO()):
            rep2 = R.replay(R.PIT({**{k_: pd.Series(v[1], index=v[0]) for k_, v in inp2["pit"].daily.items()},
                                   "HYEQ": pd.Series(R.apply_map(inp["hymap"], get_baa(inp2)), index=get_baa_idx(inp2))},
                                  {k_: (pd.DataFrame({"obs": v[0], "value": v[1], "avail": v[2]}), v[3])
                                   for k_, v in inp2["pit"].rel.items()}),
                            R.Prices(data2), inp2["cape"], gfn, days, progress=False)
        moved = [a["date"].date() for a, b in zip(rows, rep2["rows"]) if a["date"] <= X and
                 any(a.get(z) != b.get(z) for z in ("raw", "conf", "w1", "wc", "wfg", "rawG", "confG", "wg1"))]
        if moved:
            f.append(f"look-ahead: rows before the change moved ({moved[:3]})")
        if not any(a.get("wc") != b.get("wc") or a.get("raw") != b.get("raw") for a, b in zip(rows, rep2["rows"]) if a["date"] > X + pd.Timedelta(days=5)):
            f.append("fixture: changing the inputs must change later rows (else the test proves nothing)")
        # books, guard, lag, verdict
        c3 = {k_: float(v) for k_, v in rc.target_weights(hl.REGIME, gate=False).items()}
        r, navs = R.analyse(data, rep, c3, inp["hymap"], inp["hyeq"], gfn is not None)
        if r["guard_gap"] > 1e-9:
            f.append(f"guard: the replay's O11 path must reproduce offense_lab ({r['guard_gap']})")
        old_wf = ol.weights_fn
        try:
            ol.weights_fn = lambda st, cand, bal, lag=ol.LAG: old_wf(st, cand, bal, lag + 1)
            if R.run_books(data, rep, c3, False)["guard"] <= 1e-9:
                f.append("the guard must detect an O11 path that differs from offense_lab")
        finally:
            ol.weights_fn = old_wf
        if r["verdict"] not in ("PASS", "FAIL"):
            f.append(f"verdict on a clean fixture ({r['verdict']})")
        if gfn is not None and ("RG" not in r["stats"] or "RL" not in r["stats"] or "RO" not in r["stats"]):
            f.append("RG (with growth) must be reported")
        if gfn is None:
            f.append("growth_signals.py not found: RG untested (set MARKETS_DIR)")
    script = [("neutral", False), ("goldilocks", False), ("goldilocks", True), ("goldilocks", False),
              ("neutral", False), ("goldilocks", False), ("goldilocks", False)]
    it = iter(script)

    def fake_full(*a, **k):
        key, bad = next(it)
        return {"signals": rc.SignalSet(), "regime": {"key": key, "data_failure": bad},
                "data_health": {"failed": bad, "missing_core": ["hy_oas"] if bad else []}, "targets": {"SGOV": 100.0}}
    sdays = data["cal"][data["cal"] >= pd.Timestamp("2024-03-01")][:len(script)]
    orig_f = rc.full_assessment
    rc.full_assessment = fake_full
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            srows = R.replay(pit, prices, inp["cape"], None, sdays, progress=False)["rows"]
    finally:
        rc.full_assessment = orig_f
    if [r["conf"] for r in srows] != ["neutral", "neutral", "neutral", "neutral", "neutral", "neutral", "goldilocks"]:
        f.append(f"a data-failure day must not count toward confirmation ({[r['conf'] for r in srows]})")
    # an independent computation of the lagged rotating Balanced book (no engine, no costs)
    st_ = ol.states(R.CAND["kind"], data["levels"], ol.MA, rets=data["rets"], credit=True)
    cal_ = data["cal"]
    rng_ = np.random.default_rng(9)
    names = ["VGT", "GLD", "TLT", "SGOV"]
    bal_ = {d: {n: float(x) for n, x in zip(names, rng_.dirichlet(np.ones(4)) * 100)} for d in cal_}
    dd_ = cal_[(cal_ >= pd.Timestamp("2024-01-02")) & (cal_ <= pd.Timestamp("2024-12-31"))]
    nav_ = hl.simulate(dd_, data["rets"], R.make_weights(st_, bal_, False), None, breaker=False, cost_bps=0.0)["nav"]
    pos_ = {d: i for i, d in enumerate(cal_)}
    ref, v = [], float(nav_.iloc[0])
    for j, d in enumerate(dd_):
        if j:
            w = bal_[dd_[j - 1]]          # row d-1's book, held from d-1 to d (live: no extra lag)
            v *= 1 + sum(w[n] / 100 * float(data["rets"].at[d, n]) for n in names if data["rets"].at[d, n] == data["rets"].at[d, n])
        ref.append(v)
    if float(np.max(np.abs(np.array(ref) - nav_.to_numpy()))) > 1e-6:
        f.append("a rotating Balanced book must be held from its own row, like the live book (independent check)")
    st = pd.Series(["BAL", "BAL", "OFF", "BAL", "DEF"], index=pd.bdate_range("2024-01-01", periods=5))
    bal = {d: {"MARK": float(i)} for i, d in enumerate(st.index)}
    w = R.make_weights(st, bal, engine=False)
    if w(st.index[3]) != {"MARK": 3.0}:
        f.append("the Balanced book is that session's row (live: no extra lag)")
    we = R.make_weights(st, bal, engine=True)
    if we(st.index[3]) != ol.book_for("OFF", R.CAND, {"MARK": 3.0}) or we(st.index[4]) != {"MARK": 4.0}:
        f.append("engine weights: state lagged one session, Balanced book from the same session")
    # prices: retry dropped tickers; refuse when one is still missing
    calls_ = []

    def flaky(tks, start=None):
        calls_.append(list(tks))
        return {t: closes[t] for t in tks if not (t == "AGG" and len(calls_) < 3)}
    got_ = R.fetch_all(flaky, ["SPY", "AGG"], pause=0)
    if "AGG" not in got_ or len(calls_) != 3:
        f.append(f"fetch_all must retry a dropped ticker ({len(calls_)} calls)")
    try:
        R.fetch_all(lambda tks, start=None: {t: closes[t] for t in tks if t != "AGG"}, ["SPY", "AGG"], pause=0)
        f.append("fetch_all must refuse when a ticker is still missing")
    except RuntimeError:
        pass
    # bar logic
    def H(c1, c2, d1, d2, y1, y2):
        return {"2005-15": {"cagr_pct": c1, "max_dd_pct": d1, "worst_year": y1},
                "2016-26": {"cagr_pct": c2, "max_dd_pct": d2, "worst_year": y2}}
    fo = H(8, 9, -20, -15, -10, -8)
    if not R.bar(H(None, 9.5, -22, -16, -11, -9), fo) or R.bar(H(8.6, 9.5, -22, -16, -11, -9), fo) or not R.bar(H(8.4, 9.5, -22, -16, -11, -9), fo) or \
            R.bar(H(8.0, 9.0, -18, -14, -10, -8), fo) or not R.bar(H(8.6, 9.5, -22, -16, -13, -9), fo) or \
            not R.bar(H(7.9, 9.6, -18, -16, -10, -8), fo):
        f.append("bar logic")
    # INVALID when core inputs are missing
    with short_window():
        rows_bad = copy.deepcopy(rep["rows"])
        for z in rows_bad[: int(len(rows_bad) * 0.5)]:
            z["failed"] = True
        rb, _ = R.analyse(data, {"rows": rows_bad}, c3, inp["hymap"], inp["hyeq"], gfn is not None)
        if not rb["verdict"].startswith("INVALID"):
            f.append("more than 5% of days with missing core inputs must be INVALID")
    # Shiller parser, main failure paths
    cp = R.parse_shiller(fake_cape())
    if cp.index[0] != pd.Timestamp("1990-01-01") or cp.index[9] != pd.Timestamp("1990-10-01"):
        f.append("Shiller dates (1990.10 is October)")
    cwd, tmp = os.getcwd(), tempfile.mkdtemp()
    try:
        os.chdir(tmp)
        os.environ.pop("FRED_API_KEY", None)
        with contextlib.redirect_stdout(io.StringIO()):
            rc0 = R.main()
        if rc0 != 1 or Path("data/rc_replay").exists():
            f.append("no FRED key: exit 1, nothing written")
        try:
            R.run(get, KEY, {k_: v for k_, v in closes.items() if k_ != "VWEHX"}, fake_cape(), None, progress=False)
            f.append("a missing signal ticker must stop the run")
        except RuntimeError:
            pass
        md = R.render(r, "2026-11-28")
        R.write_outputs(r, navs, "2026-11-28", KEY)
        if KEY in md or KEY in Path("data/rc_replay/summary.json").read_text():
            f.append("the key must never be written")
        json.loads(Path("data/rc_replay/summary.json").read_text())
    except Exception as e:
        import traceback
        f.append(f"pipeline crashed: {type(e).__name__}: {e} {traceback.format_exc()[-400:]}")
    finally:
        os.chdir(cwd)
    return {"ok": not f, "failures": f, "version": R.VERSION}


def get_baa(inp):
    d, v = inp["pit"].daily["BAA10Y"]
    return v


def get_baa_idx(inp):
    d, v = inp["pit"].daily["BAA10Y"]
    return pd.DatetimeIndex(d)


if __name__ == "__main__":
    out = selftest()
    print(json.dumps(out, indent=2, default=str))
    sys.exit(0 if out["ok"] else 1)
