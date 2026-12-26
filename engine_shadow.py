"""
engine_shadow.py  (v1.0 — 2026-11-13)
─────────────────────────────────────
Forward (out-of-sample) shadow of the Offense / Balanced / Defense engines.

WHY
  The offense lab tested 10 candidates on 2000–2026. O9 came closest to the
  bar (−19.3% max DD, Sharpe 0.79, beat SPY over the full window, missed
  2005–15). Rules chosen after seeing history can fit the past; the only
  evidence that cannot is a record kept from the day the rules were frozen.
  risk_policy §3's "compelling" bar already requires that record.

WHAT
  From SHADOW_START (2026-12-01) it books, every trading day, a hypothetical
  NAV for:
    O9   fast out / slow back in (offense_lab v1.2 rules, frozen)
    O7   three-state trend (offense_lab v1.1 rules, frozen)
    SPY  buy and hold
    MODEL_BOOK  the live model book NAV (data/model_book.csv), re-based
  The engines use offense_lab's own state machines and accounting, so the
  shadow is the lab's rule by construction. BALANCED inside an engine is
  engine_layer.balanced_book(): the fixed C3 book every O11 lab held (since
  2026-11-29, trial 51; before that the live regime's ungated book on each date). Trades: one session late, 5bp per unit of turnover.

  v1.3 (Matt 2026-12-14, "add the shadow and lets monitor"): CM, the crash-mode rule of trial 57
  (crash_lab.py; PASS (fragile), NOT adopted), is booked beside them as a REFERENCE line only. It never
  drives the model book or the Decision page: its read sits in status["reference"], not in "reads". It needs
  VIX; without it the line is skipped with a warning and the engines are booked as usual.

  Before SHADOW_START it only reports what each engine says today.
  The whole series is recomputed from prices on every run (no stored state to
  corrupt); nav.csv is the result, never an input.

GUARDS
  * Data failure is not a signal: if a signal input is missing, or the price
    feed does not reach the session that should be in it (N64), nothing is
    booked and the status says why.
  * No real money: this is a record, not an instruction.

Run:  python engine_shadow.py            (Actions: after the Consolidated Daily Brief)
      python engine_shadow.py --selftest
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

import hedge_lab as hl
import offense_lab as ol

VERSION = "v1.3.2"   # v1.3.2 (2026-12-26): N147 O11 uses its credit rule; N145 a late re-run on blanked prices never replaces a booked session; v1.3 (2026-12-14): CM crash-mode reference line (trial 57, fragile pass, NOT adopted); v1.3.1 review fixes (stale-VIX guard, CM label); v1.2.1 (2026-11-29): N106 unavailable-regime guard; v1.2 (2026-11-29): Balanced = fixed C3 (trial 51); v1.0.1 (N66): drop bars after the expected session; v1.1: O11 added
SHADOW_START = "2026-12-01"
ENGINES = ("O11", "O9", "O7")     # O11 = best of the lab (v1.4); O9 and O7 for comparison
FETCH_DAYS = 700                      # >= 200-day average + warm-up + slack
OUT_DIR = Path("data/engine_shadow")
LOG_DIR = Path("logs/engine_shadow")
BOOK_FILE = Path("data/model_book.csv")
NEEDED = ("SPY", "QQQ", *ol.SECTORS9)
STATE_WORDS = {"OFF": "OFFENSE", "BAL": "BALANCED", "DEF": "DEFENSE", "OUT": "FAST-EXIT"}


# ── inputs ─────────────────────────────────────────────────────────────────

def regime_by_date(book: Optional[pd.DataFrame]) -> pd.Series:
    if book is None or book.empty or "regime" not in book:
        return pd.Series(dtype=object)
    s = book.set_index(pd.to_datetime(book["date"]))["regime"].astype(str)
    return s[~s.index.duplicated(keep="last")].sort_index()


def balanced_fn(regimes: pd.Series, fallback: str):
    import regime_classifier as rc
    import engine_layer as el
    cache = {}
    if el.BALANCED_FIXED:                     # trial 51: the validated fixed book on every date
        fixed = el.balanced_book()
        return lambda d: fixed

    def on(d) -> dict:
        r = regimes[regimes.index <= d]
        key = r.iloc[-1] if len(r) else fallback
        if key not in rc.REGIMES:          # N106: a book row booked while the regime was unavailable
            key = fallback if fallback in rc.REGIMES else "neutral"
        if key not in cache:
            cache[key] = {k: float(v) for k, v in rc.target_weights(key, gate=False).items()}
        return cache[key]
    return on


def expected_session(now_et: Optional[datetime] = None) -> Optional[date]:
    """The session whose bar must be in the data (same rule as the swing desk, N64)."""
    try:
        import market_time as mt
        n = now_et or mt.now_et()
        m = mt.minutes_since_close(n)
        if m is not None and m >= 30:
            return n.date()
        return mt.last_trading_day(n.date() - timedelta(days=1))
    except Exception:
        return None


# ── engine ─────────────────────────────────────────────────────────────────

def engine_states(data: dict) -> dict:
    """N147 (2026-12-26): O11's credit confirmation was never passed here, so the shadow's O11 was O9 by another name
    (no booked day had differed yet). Same call as offense_lab's lab run and engine_layer's live engine."""
    out = {}
    for k in ENGINES:
        c = ol.CANDIDATES[k]
        extra = {"credit": True} if c.get("credit") else {}
        out[k] = ol.states(c["kind"], data["levels"], ol.MA, rets=data["rets"], **extra)
    return out


def _asof(closes: dict, t: str, cut: Optional[date] = None) -> Optional[date]:
    """Last date on or before `cut` with a close for t (a later 23/5 night row never hides a blanked close)."""
    v = closes.get(t)
    x = hl._norm(v).dropna() if v is not None and len(v) else None
    if x is not None and cut:
        x = x[x.index <= pd.Timestamp(cut)]
    return x.index[-1].date() if x is not None and len(x) else None


def _credit_asof(closes: dict, cut: Optional[date] = None) -> Optional[str]:
    d = [_asof(closes, t, cut) for t in ol.CREDIT_PAIR]
    return min(d).isoformat() if all(d) else None


def _day_funds(st: pd.Series, bal_on, asof) -> set:
    """Funds the session's record rests on: held into it (state two closes back), traded at it, and held next."""
    return {t for s in st.iloc[-3:] for t, w in ol.book_for(s, ol.CANDIDATES["O11"], bal_on(asof)).items() if w > 0}


def weights_on_fn(st: pd.Series, cand: dict, bal_on):
    lagged = st.shift(ol.LAG)
    lagged.iloc[:ol.LAG] = st.iloc[0]
    m = lagged.to_dict()
    return lambda d: dict(ol.book_for(m[d], cand, bal_on(d)))


def run_shadow(data: dict, states: dict, bal_on, start: str = SHADOW_START,
               book: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """NAV per engine from `start` (100 on the first session). Empty before start."""
    days = data["cal"][data["cal"] >= pd.Timestamp(start)]
    if len(days) == 0:
        return pd.DataFrame()
    out = {}
    for k in ENGINES:
        sim = hl.simulate(days, data["rets"], weights_on_fn(states[k], ol.CANDIDATES[k], bal_on), None,
                          breaker=False, cost_bps=ol.COST_BPS)
        out[k] = sim["nav"] / sim["nav"].iloc[0] * 100
    spy = hl.simulate(days, data["rets"], lambda d: {"SPY": 100.0}, None, breaker=False, cost_bps=0.0)["nav"]
    out["SPY"] = spy / spy.iloc[0] * 100
    if book is not None and not book.empty and "nav" in book:
        b = book.set_index(pd.to_datetime(book["date"]))["nav"].astype(float)
        b = b[~b.index.duplicated(keep="last")].reindex(days).ffill()
        if b.notna().any():
            first = b.dropna().iloc[0]
            out["MODEL_BOOK"] = b / first * 100
    return pd.DataFrame(out).round(4)


def summarise(nav: pd.DataFrame) -> dict:
    res = {}
    for k in nav.columns:
        s = nav[k].dropna()
        if len(s) < 2:
            res[k] = {"since_start_pct": 0.0, "max_dd_pct": 0.0}
            continue
        res[k] = {"since_start_pct": round((s.iloc[-1] / s.iloc[0] - 1) * 100, 2),
                  "max_dd_pct": round(float((s / s.cummax() - 1).min()) * 100, 2),
                  "dd_now_pct": round(float(s.iloc[-1] / s.cummax().iloc[-1] - 1) * 100, 2)}
    return res


def today_read(states: dict, bal_on, asof: pd.Timestamp) -> list:
    rows = []
    for k in ENGINES:
        st = states[k]
        now = st.iloc[-1]
        prev = st.iloc[-2] if len(st) > 1 else now
        other = st.index[st != now]
        since = st.index[st.index > other[-1]] if len(other) else st.index[:0]   # N77: first close of this run
        cand = ol.CANDIDATES[k]
        book = ol.book_for(now, cand, bal_on(asof))
        rows.append({"engine": k, "state": now, "word": STATE_WORDS.get(now, now),
                     "since": since[0].date().isoformat() if len(since) else "start",
                     "switched_today": now != prev, "previous": prev,
                     "book_next": {t: w for t, w in sorted(book.items(), key=lambda x: -x[1]) if w > 0}})
    return rows


# ── v1.3: CM crash-mode reference line (not adopted) ───────────────────────

def crash_reference(data: dict, closes: dict, bal_on, start: str) -> dict:
    """CM states and NAV with crash_lab's own state machine and the O11 books. Raises on bad input."""
    import crash_lab as cl
    if cl.VIX not in closes or closes[cl.VIX] is None or not len(closes[cl.VIX]):
        raise ValueError("VIX missing")
    d = dict(data)
    cl.add_vix(d, closes)
    vraw = hl._norm(closes[cl.VIX]).dropna()                     # v1.3.1: stale VIX would silently turn CM into R2
    if not len(vraw) or vraw.index.max() < d["cal"][-1]:
        raise ValueError(f"VIX has no bar for the {d['cal'][-1].date()} session")
    if d["vix"].iloc[-(cl.VIX_AVG + cl.SPEED_WIN + 1):].isna().any():
        raise ValueError("VIX has a gap of more than 3 sessions inside its last 84 sessions")
    st, md, _bl, fire, _cx = cl.states_cm(d)
    days = d["cal"][d["cal"] >= pd.Timestamp(start)]
    nav = None
    if len(days):
        sim = hl.simulate(days, d["rets"], weights_on_fn(st, ol.CANDIDATES["O11"], bal_on), None,
                          breaker=False, cost_bps=ol.COST_BPS)
        nav = (sim["nav"] / sim["nav"].iloc[0] * 100).round(4)
    now, prev = st.iloc[-1], (st.iloc[-2] if len(st) > 1 else st.iloc[-1])
    other = st.index[st != now]
    since = st.index[st.index > other[-1]] if len(other) else st.index[:0]
    fired = fire[fire].index
    last_fire = fired[-1].date().isoformat() if len(fired) else None
    pos = len(st) - 1
    armed = bool(len(fired)) and (pos - st.index.get_loc(fired[-1]) < cl.ARM)
    mode = md.iloc[-1]
    read = {"engine": "CM", "state": now, "word": STATE_WORDS.get(now, now),
            "mode": {"CRASH": "crash mode", "ORD": "ordinary (falling 200-day)"}.get(mode, ""),
            "since": since[0].date().isoformat() if len(since) else "start", "switched_today": now != prev,
            "previous": prev, "flag_last_fired": last_fire, "flag_armed_window": armed,
            "book_next": {t: w for t, w in sorted(ol.book_for(now, ol.CANDIDATES["O11"], bal_on(d["cal"][-1])).items(),
                                                  key=lambda x: -x[1]) if w > 0},
            "note": "trial 57 PASS (fragile): reference only, not adopted; the model book follows O11"}
    return {"states": st, "nav": nav, "read": read}


# ── output ─────────────────────────────────────────────────────────────────

def _bal_fixed() -> bool:
    try:
        import engine_layer as el
        return bool(el.BALANCED_FIXED)
    except Exception:
        return True          # as the brief and the Decision tab: the fixed book is held on an import failure


def render(status: dict, reads: list, summ: dict, regime: str, asof: str, ref: Optional[dict] = None) -> str:
    L = [f"# Engine shadow {VERSION} — {asof}", "",
         f"Forward record of the frozen engines from **{status.get('start', SHADOW_START)}** (offense_lab rules; no real money). "
         + (f"Balanced is the fixed C3 book (trial 51); live regime (context): `{regime}`." if _bal_fixed()
          else f"Live regime inside Balanced: `{regime}`."), ""]
    if status.get("error"):
        L += [f"**DATA FAILURE — nothing booked today:** {status['error']}", ""]
    if status.get("warning"):
        L += [f"**Data gap:** {status['warning']}", ""]
    L += ["## What each engine says", "", "| Engine | State | Since | Switch today | Holds from the next session |",
          "|---|---|---|---|---|"]
    for r in reads:
        bk = ", ".join(f"{t} {w:g}%" for t, w in list(r["book_next"].items())[:6])
        if len(r["book_next"]) > 6:
            bk += f" (+{len(r['book_next']) - 6} more)"
        sw = f"**yes** ({STATE_WORDS.get(r['previous'], r['previous'])} → {r['word']})" if r["switched_today"] else "no"
        L.append(f"| {r['engine']} {ol.CANDIDATES[r['engine']]['label']} | **{r['word']}** | {r['since']} | {sw} | {bk} |")
    L += [""]
    if ref:                                                       # v1.3
        o11 = next((r for r in reads if r["engine"] == "O11"), None)
        differs = o11 is not None and o11["state"] != ref["state"]
        L += ["## Reference line — CM crash mode (trial 57, fragile pass, NOT adopted)", "",
              f"- Says **{ref['word']}**" + (f" ({ref['mode']})" if ref["mode"] else "") + f" since {ref['since']}"
              + (f"; switched today from {STATE_WORDS.get(ref['previous'], ref['previous'])}" if ref["switched_today"] else "")
              + (f". **Differs from O11** ({o11['word']})." if differs else ". Same state as O11."),
              f"- Crash flag last fired: {ref['flag_last_fired'] or 'never in the fetched window'}"
              + (" — inside its 10-session window" if ref["flag_armed_window"] else "") + ".",
              "- Monitored only: it never changes the model book or the Decision page.", ""]
    elif status.get("reference_warning"):
        L += [f"*Reference line CM not booked today: {status['reference_warning']}.*", ""]
    if not summ:
        L += [f"The forward record starts on {status.get('start', SHADOW_START)}; until then this page only reports the engines' reads."]
    else:
        L += ["## Since the start", "", "| Book | Return % | Max drawdown % | Drawdown now % |", "|---|---|---|---|"]
        for k, v in summ.items():
            L.append(f"| {'CM (reference, not adopted)' if k == 'CM' else k} | {v['since_start_pct']:+.2f} | {v['max_dd_pct']:.2f} | {v.get('dd_now_pct', 0):.2f} |")
        L += ["", "Judged at the monthly review against the offense-lab bar; a short record proves little either way."]
    L += ["", f"*engine_shadow.py {VERSION}. Research, not personalized advice.*"]
    return "\n".join(L) + "\n"


def write(nav: pd.DataFrame, reads: list, status: dict, md: str, asof: str) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if len(nav):
        nav.to_csv(OUT_DIR / "nav.csv", index_label="date")
    (OUT_DIR / "status.json").write_text(json.dumps({**status, "reads": reads}, indent=2, default=str))
    (LOG_DIR / "latest.md").write_text(md)
    (LOG_DIR / f"{asof}.md").write_text(md)


def build(closes: dict, book: Optional[pd.DataFrame], expected: Optional[date], asof: str,
          start: str = SHADOW_START) -> dict:
    status = {"version": VERSION, "asof": asof, "start": start, "error": None,
              "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if expected:      # N66: a run before the close settles must not read today's partial bar
        cut = pd.Timestamp(expected)
        closes = {t: (lambda x: x[x.index <= cut])(hl._norm(v)) for t, v in closes.items()
                  if v is not None and len(v)}
    missing = [t for t in NEEDED if t not in closes or closes[t] is None or not len(closes[t])]
    if missing:
        status["error"] = f"signal inputs missing: {', '.join(missing)}"
    data = ol.build_data(closes) if not missing else None
    if data is not None and data["levels"]["CREDIT"].dropna().empty:
        status["warning"] = ("credit pair (VWEHX/VFITX) missing: O11 used the plain 50-day exit today, "
                             "so its record matches O9's for this session")
    if data is not None:
        last = data["levels"][["SPY", "QQQ"]].dropna().index[-1].date()
        status["last_bar"] = last.isoformat()
        if expected and last < expected:
            status["error"] = f"prices end {last}, the {expected} session is missing (N64): nothing booked"
    regimes = regime_by_date(book)
    regime = regimes.iloc[-1] if len(regimes) else hl.REGIME
    bal_on = balanced_fn(regimes, hl.REGIME)
    if status["error"]:
        return {"status": status, "nav": pd.DataFrame(), "reads": [], "summary": {},
                "md": render(status, [], {}, regime, asof)}
    st = engine_states(data)
    reads = today_read(st, bal_on, data["cal"][-1])
    nav = run_shadow(data, st, bal_on, start, book)
    ref = None
    try:                                                          # v1.3: reference only; never blocks the engines
        cm = crash_reference(data, closes, bal_on, start)
        if cm["nav"] is not None and len(nav):
            nav.insert(1, "CM", cm["nav"].reindex(nav.index))
        ref = cm["read"]
        status["reference"] = ref
    except Exception as e:
        status["reference_warning"] = f"{type(e).__name__}: {e}"
    asof_d = data["cal"][-1]
    funds = {"SPY", "QQQ"}.union(*(_day_funds(s, bal_on, asof_d) for s in st.values()))
    if ref:
        funds |= _day_funds(cm["states"], bal_on, asof_d)
    status["funds"] = sorted(funds)
    status["late_funds"] = sorted(t for t in funds if expected and (_asof(closes, t) or date.min) < expected)
    status["credit_asof"] = _credit_asof(closes)
    if status["late_funds"]:
        status["warning"] = "; ".join(x for x in (status.get("warning"), f"no {expected} close for {', '.join(status['late_funds'])}: "
                                                  "this session's figures are incomplete until a full run") if x)
    if status["credit_asof"] and status["credit_asof"] < status["last_bar"]:
        lv = data["levels"].copy()                             # as engine_layer: does tonight's O11 rest on the carried ratio?
        lv.loc[lv.index > pd.Timestamp(status["credit_asof"]), "CREDIT"] = np.nan
        if ol.states("fast", lv, ol.MA, rets=data["rets"], credit=True).iloc[-1] != st["O11"].iloc[-1]:
            status["provisional"] = True
            status["warning"] = "; ".join(x for x in (status.get("warning"), f"O11 is PROVISIONAL: credit prices end "
                                                      f"{status['credit_asof']} and today's state depends on them") if x)
    summ = summarise(nav) if len(nav) else {}
    return {"status": status, "nav": nav, "reads": reads, "summary": summ,
            "md": render(status, reads, summ, regime, asof, ref)}


def keep_booked(prev: Optional[dict], res: dict, closes: dict, expected: Optional[date]) -> Optional[str]:
    """N145: why this re-run must not replace the session already booked, or None to write.
    Yahoo blanks some or all of the day's closes from about 8 PM ET until early morning. A re-run then either
    fails (and wiped the good read) or carries a blanked fund's old price as a 0% day."""
    if not prev or prev.get("error") or not expected or prev.get("last_bar") != expected.isoformat():
        return None                                            # nothing good is booked for this session yet
    if res["status"].get("error"):
        return str(res["status"]["error"])
    new = res["status"]
    if prev.get("funds"):
        funds = set(prev["funds"]) | set(new.get("funds") or [])
    else:                                                      # a file written before v1.3.2
        funds = {"SPY", "QQQ"} | {t for r in [*(prev.get("reads") or []), *res["reads"]] for t in (r.get("book_next") or {})}
    late = {t for t in funds if (_asof(closes, t, expected) or date.min) < expected}
    if late and not late < set(prev.get("late_funds") or []):  # fewer gaps than the booked run is an improvement
        return f"no {expected} close now for {', '.join(sorted(late))}"
    was, now = prev.get("credit_asof"), _credit_asof(closes, expected)
    if was and (now or "") < was:                              # fund NAVs may post late, but never go backwards
        return f"the credit funds' prices now end {now}, before {was}"
    if prev.get("reference") and not res["status"].get("reference"):
        return f"the CM reference line cannot be read now ({res['status'].get('reference_warning')})"
    return None


def credit_update(prev: Optional[dict], res: dict, closes: dict, expected: Optional[date]) -> bool:
    """A re-run that would be skipped only because some HELD fund is blank, but whose credit prices are newer than the
    booked run's: O11's read may have been wrong and is corrected, while the booked NAV stays (review 2)."""
    if not prev or prev.get("error") or res["status"].get("error") or not expected or not prev.get("credit_asof"):
        return False
    return (prev.get("last_bar") == expected.isoformat() and (res["status"].get("credit_asof") or "") > prev["credit_asof"]
            and all(_asof(closes, t, expected) == expected for t in ("SPY", "QQQ")))


def _prev_status() -> Optional[dict]:
    try:
        return json.loads((OUT_DIR / "status.json").read_text())
    except Exception:
        return None


def main() -> int:
    tickers = sorted(set(ol.EXTRA_TICKERS) | set(hl.all_tickers()))
    start = (date.today() - timedelta(days=FETCH_DAYS)).isoformat()
    closes = hl.yf_fetch(tickers, start=start)
    book = pd.read_csv(BOOK_FILE) if BOOK_FILE.exists() else None
    exp = expected_session()
    asof = (exp or date.today()).isoformat()
    res = build(closes, book, exp, asof)
    prev = _prev_status()
    kept = keep_booked(prev, res, closes, exp)
    if kept and credit_update(prev, res, closes, exp):
        s = res["status"]
        s["late_funds"], s["funds"] = prev.get("late_funds") or [], sorted(set(prev.get("funds") or []) | set(s["funds"]))
        s["warning"] = f"the engines' reads use credit prices to {s['credit_asof']} (posted late); the NAVs stay as first booked"
        if prev.get("reference") and not s.get("reference"):
            s["reference"] = prev["reference"]
        try:
            old = pd.read_csv(OUT_DIR / "nav.csv", index_col=0, parse_dates=True)
        except Exception:
            old = pd.DataFrame()
        regimes = regime_by_date(book)
        md = render(s, res["reads"], summarise(old) if len(old) else {}, regimes.iloc[-1] if len(regimes) else hl.REGIME, asof,
                    s.get("reference"))
        write(pd.DataFrame(), res["reads"], s, md, asof)
        print(f"[engine_shadow] {VERSION} reads corrected with late credit prices; NAVs unchanged ({kept})")
        return 0
    if kept:
        print(f"[engine_shadow] {VERSION} SKIP: the {exp} session is already booked and this re-run is worse: {kept}. "
              "Nothing written.")
        return 0
    write(res["nav"], res["reads"], res["status"], res["md"], asof)
    print(json.dumps({"status": res["status"], "reads": [{k: r[k] for k in ("engine", "word", "since",
                                                                              "switched_today")}
                                                         for r in res["reads"]], "summary": res["summary"]},
                     indent=2, default=str))
    return 0


# ── selftest ────────────────────────────────────────────────────────────────

def selftest() -> dict:
    import os
    import tempfile
    f = []
    closes = ol._synthetic(n=3200)
    cal = hl._norm(closes["SPY"]).index
    start = cal[3000].date().isoformat()
    book = pd.DataFrame({"date": [cal[0].date().isoformat(), cal[3100].date().isoformat()],
                         "regime": ["neutral", "goldilocks"], "nav": [100.0, 103.0]})
    exp = cal[-1].date()
    r = build(closes, book, exp, "T", start=start)
    nav = r["nav"]
    if r["status"]["error"]:
        f.append(f"clean build failed: {r['status']['error']}")
    if nav.empty or nav.index[0] != pd.Timestamp(start) or not np.allclose(nav.iloc[0][["O9", "O7", "SPY"]], 100):
        f.append("every NAV starts at 100 on the shadow start")
    if (nav.index < pd.Timestamp(start)).any():
        f.append("nothing may be booked before the start")
    # the engine NAV equals the lab's own simulation over the same days (same rules, same accounting)
    data = ol.build_data(closes)
    st = engine_states(data)
    bal = balanced_fn(regime_by_date(book), hl.REGIME)
    days = data["cal"][data["cal"] >= pd.Timestamp(start)]
    lab = hl.simulate(days, data["rets"], weights_on_fn(st["O9"], ol.CANDIDATES["O9"], bal), None,
                      breaker=False, cost_bps=ol.COST_BPS)["nav"]
    if not np.allclose((lab / lab.iloc[0] * 100).to_numpy(), nav["O9"].to_numpy()):
        f.append("shadow O9 must equal the lab's simulation")
    if not st["O9"].equals(ol.states("fast", data["levels"], ol.MA, rets=data["rets"])):
        f.append("shadow states must be the lab's state machine")
    # trial 51: Balanced is the fixed C3 book on every date; with the rollback switch off it follows the regime
    import regime_classifier as rc
    import engine_layer as _el
    c3 = {k: float(v) for k, v in rc.target_weights("transition_ambiguous", gate=False).items()}
    if _el.BALANCED_FIXED and (bal(cal[3050]) != c3 or bal(cal[3150]) != c3):
        f.append("Balanced must be the fixed C3 book on every date (trial 51)")
    _was = _el.BALANCED_FIXED
    try:
        _el.BALANCED_FIXED = True
        fb = balanced_fn(regime_by_date(book), hl.REGIME)
        if fb(cal[3050]) != c3 or fb(cal[3150]) != c3:
            f.append("with BALANCED_FIXED on, Balanced must be the fixed C3 book on every date")
        _el.BALANCED_FIXED = False
        rb = balanced_fn(regime_by_date(book), hl.REGIME)
        if rb(cal[3050]) != {k: float(v) for k, v in rc.target_weights("neutral", gate=False).items()} or \
                rb(cal[3150]) != {k: float(v) for k, v in rc.target_weights("goldilocks", gate=False).items()}:
            f.append("with BALANCED_FIXED off, Balanced must follow the regime in force on each date")
    finally:
        _el.BALANCED_FIXED = _was
    # one-session lag
    w = weights_on_fn(st["O7"], ol.CANDIDATES["O7"], bal)
    chg = [i for i in range(3001, len(cal)) if st["O7"].iloc[i] != st["O7"].iloc[i - 1]]
    if not chg:
        f.append("fixture produced no O7 switch after the start (lag test would be vacuous)")
    else:
        i = chg[0]
        if w(cal[i]) != ol.book_for(st["O7"].iloc[i - 1], ol.CANDIDATES["O7"], bal(cal[i])):
            f.append("weights must follow the state one session late")
    # N66: a bar after the expected session (intraday) is ignored, not read
    c3 = {t: pd.concat([v, pd.Series([v.iloc[-1] * 0.7], index=[v.index[-1] + pd.offsets.BDay(1)])])
          for t, v in closes.items()}
    r3 = build(c3, book, exp, "T", start=start)
    if r3["status"].get("last_bar") != exp.isoformat() or r3["status"]["error"] or \
            not r3["nav"].equals(nav) or [x["state"] for x in r3["reads"]] != [x["state"] for x in r["reads"]]:
        f.append(f"a partial bar after the expected session must be dropped: {r3['status'].get('last_bar')}")
    # N77: "since" is the first close of the current state, never the last close of the previous one
    for x in r["reads"]:
        sx = st[x["engine"]] if x["engine"] in st else None
        if sx is not None and x["since"] != "start":
            if sx.loc[pd.Timestamp(x["since"])] != x["state"] or \
                    sx[sx.index < pd.Timestamp(x["since"])].iloc[-1] == x["state"]:
                f.append(f"N77: {x['engine']} since {x['since']} must be the first close of the {x['state']} run")
    # v1.1: O11 is tracked; a missing credit pair is flagged, not hidden
    if "O11" not in nav or "O11" not in [x["engine"] for x in r["reads"]]:
        f.append("O11 must be in the shadow")
    c4 = {t: v for t, v in closes.items() if t not in ol.CREDIT_PAIR}
    r4 = build(c4, book, exp, "T", start=start)
    if r4["status"]["error"] or not r4["status"].get("warning") or "Data gap" not in r4["md"]:
        f.append("a missing credit pair must warn (O11 falls back to O9's exit), not fail the run")
    # pre-start: reads, no NAV
    r0 = build(closes, book, exp, "T", start=(cal[-1] + pd.Timedelta(days=30)).date().isoformat())
    if len(r0["nav"]) or not r0["reads"] or "starts on" not in r0["md"]:
        f.append("before the start: report the reads, book nothing")
    # N64: the feed short of the expected session books nothing
    r1 = build(closes, book, exp + timedelta(days=1), "T", start=start)
    if not r1["status"]["error"] or len(r1["nav"]) or "DATA FAILURE" not in r1["md"]:
        f.append("a feed one session short must book nothing and say so")
    # missing signal input
    c2 = dict(closes); c2.pop("XLK")
    r2 = build(c2, book, exp, "T", start=start)
    if not r2["status"]["error"] or "XLK" not in r2["status"]["error"]:
        f.append("a missing sector must block the run (breadth-free engines still need the full input set)")
    # v1.3: CM reference line (crash_lab's machine + O11 books), kept out of reads, skipped without VIX
    import crash_lab as _cl
    cv = dict(closes)
    spy_ = hl._norm(closes["SPY"])
    dd20 = (spy_ / spy_.rolling(20, min_periods=1).max() - 1).clip(upper=0)
    cv[_cl.VIX] = 15 * (1 - 8 * dd20)
    rv = build(cv, book, exp, "T", start=start)
    if "CM" not in rv["nav"] or rv["status"].get("reference", {}).get("engine") != "CM" or \
            any(x["engine"] == "CM" for x in rv["reads"]) or "Reference line" not in rv["md"]:
        f.append("v1.3: CM must be booked as a reference column, with its read outside 'reads'")
    else:
        dv = _cl.add_vix(ol.build_data(cv), cv)
        stc = _cl.states_cm(dv)[0]
        balx = balanced_fn(regime_by_date(book), hl.REGIME)
        dys = dv["cal"][dv["cal"] >= pd.Timestamp(start)]
        labc = hl.simulate(dys, dv["rets"], weights_on_fn(stc, ol.CANDIDATES["O11"], balx), None,
                           breaker=False, cost_bps=ol.COST_BPS)["nav"]
        if not np.allclose((labc / labc.iloc[0] * 100).round(4).to_numpy(), rv["nav"]["CM"].to_numpy()):
            f.append("v1.3: the CM line must equal crash_lab's machine with the O11 books")
        if rv["status"]["reference"]["state"] != stc.iloc[-1]:
            f.append("v1.3: the CM read is the machine's last state")
        if not rv["nav"][["O11", "O9", "O7", "SPY"]].equals(nav[["O11", "O9", "O7", "SPY"]]):
            f.append("v1.3: adding CM must not change any engine's record")
    if "CM" in nav or r["status"].get("reference") or not r["status"].get("reference_warning") or r["status"]["error"]:
        f.append("v1.3: without VIX the CM line is skipped with a warning, never an error")
    # v1.3.1: a VIX series that stops short of the session must skip CM with a warning
    if "CM" not in rv["nav"]:
        pass
    else:
        cs = dict(cv); cs[_cl.VIX] = cv[_cl.VIX].iloc[:-4]
        rs = build(cs, book, exp, "T", start=start)
        if "CM" in rs["nav"] or not rs["status"].get("reference_warning") or rs["status"]["error"] or \
                not rs["nav"][["O11", "O9", "O7", "SPY"]].equals(nav[["O11", "O9", "O7", "SPY"]]):
            f.append("v1.3.1: stale VIX must skip CM with a warning and leave the engines unchanged")
        c2 = dict(cv); c2[_cl.VIX] = cv[_cl.VIX].iloc[:-2]          # inside the 3-session fill: only the as-of check sees it
        if "CM" in build(c2, book, exp, "T", start=start)["nav"]:
            f.append("v1.3.1: VIX with no bar for the session must skip CM")
        cg = dict(cv); vg = cv[_cl.VIX].copy(); vg.iloc[-30:-25] = np.nan; cg[_cl.VIX] = vg
        if "CM" in build(cg, book, exp, "T", start=start)["nav"]:
            f.append("v1.3.1: a >3-session VIX gap inside the last 84 sessions must skip CM")
        if "CM (reference, not adopted)" not in rv["md"]:
            f.append("v1.3.1: the CM row is labelled as a reference")
    # model book is re-based to 100 at its first value inside the window
    if "MODEL_BOOK" not in nav or abs(nav["MODEL_BOOK"].dropna().iloc[0] - 100) > 1e-9:
        f.append("model book must be re-based to 100")
    # write
    tmp = tempfile.mkdtemp(); cwd = os.getcwd()
    try:
        os.chdir(tmp)
        write(r["nav"], r["reads"], r["status"], r["md"], "T")
        if not (Path(tmp) / "data/engine_shadow/nav.csv").exists() or "What each engine says" not in \
                (Path(tmp) / "logs/engine_shadow/latest.md").read_text():
            f.append("outputs not written")
    finally:
        os.chdir(cwd)
    # N147: the shadow's O11 is the live engine's O11 (engine_layer), and on this fixture that differs from O9
    import engine_layer as _el7
    _live = _el7.states({t: closes[t] for t in ("SPY", "QQQ", *ol.CREDIT_PAIR)})
    if not st["O11"].equals(_live.reindex(st["O11"].index)) and list(st["O11"]) != list(_live):
        f.append("N147: the shadow's O11 must equal engine_layer's live O11")
    if st["O11"].equals(st["O9"]):
        f.append("N147 fixture: credit must matter somewhere, or the check is vacuous")
    # N145: re-runs of a booked session, through main() itself
    import contextlib
    import io
    _G = globals()
    _keep = {k: _G[k] for k in ("OUT_DIR", "LOG_DIR", "BOOK_FILE", "expected_session", "SHADOW_START", "build")}
    _yf, _b0 = hl.yf_fetch, _keep["build"]
    with tempfile.TemporaryDirectory() as tmp:
        try:
            _G.update(OUT_DIR=Path(tmp) / "o", LOG_DIR=Path(tmp) / "l", BOOK_FILE=Path(tmp) / "none", expected_session=lambda: exp)
            _G["build"] = lambda c, b, x, a: _b0(c, b, x, a, start=start)

            def _run(c):
                hl.yf_fetch = lambda *a, **k: c
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = main()
                return rc, (Path(tmp) / "o/status.json").read_text(), (Path(tmp) / "o/nav.csv").read_text(), \
                    (Path(tmp) / "l/latest.md").read_text()
            _full = {**closes}                                  # every Balanced fund present, as in production
            for _t in hl.all_tickers():
                if _t not in _full:
                    _full[_t] = pd.Series(np.linspace(50, 60, len(cal)), index=cal)
            _cut = lambda ts: {t: (v[v.index < pd.Timestamp(exp)] if t in ts else v) for t, v in _full.items()}
            _good = _run(_full)
            if json.loads(_good[1])["error"] or json.loads(_good[1])["last_bar"] != exp.isoformat():
                f.append("N145 fixture: the first run must book the session")
            for _t in ("VGT", "KMLM", "GLD"):
                if _run(_cut({_t})) != _good:
                    f.append(f"N145: a blanked {_t} must leave the booked session untouched")
            if _run(_cut(set(_full))) != _good:
                f.append("N145: a re-run on blanked closes must leave the booked session untouched")
            if _run(_cut({"QQQ"})) != _good:
                f.append("N145: one blanked signal fund must leave the booked session untouched")
            _p = json.loads(_good[1])
            if not _p.get("funds") or not {"SPY", "QQQ"} <= set(_p["funds"]) or _p["late_funds"] or _p["credit_asof"] != exp.isoformat():
                f.append(f"N145: the saved status must name its funds and credit date: {_p.get('funds')} {_p.get('credit_asof')}")
            for _c in ol.CREDIT_PAIR:
                if _run(_cut({_c})) != _good or _run({t: v for t, v in _full.items() if t != _c}) != _good:
                    f.append(f"N145: credit prices going backwards ({_c}) must leave the booked session untouched")
            # late credit: the read is corrected although a held fund is blank by then; the NAV file stays
            def _fresh(c):
                for _q in (Path(tmp) / "o").glob("*"):
                    _q.unlink()
                return _run(c)
            _es0 = _G["engine_states"]
            try:
                _G["engine_states"] = lambda d: {**_es0(d), "O11": pd.Series(
                    "OFF" if _asof(d["closes"], "VWEHX") == exp else "OUT", index=d["cal"])}
                _a1 = _fresh(_cut({"VWEHX"}))
                _a2 = _run(_cut({"KMLM"}))
                _o11 = lambda x: next(q["state"] for q in json.loads(x[1])["reads"] if q["engine"] == "O11")
                if _o11(_a1) != "OUT" or _o11(_a2) != "OFF" or _a2[2] != _a1[2] or "NAVs stay" not in _a2[3]:
                    f.append(f"review 2: late credit prices must correct the read and leave the NAVs: {_o11(_a1)} {_o11(_a2)}")
                if _o11(_run(_cut({"QQQ", "KMLM"}))) != "OFF" or _o11(_run(_cut({"VWEHX", "KMLM"}))) != "OFF":
                    f.append("review 2: a blanked signal fund, or credit going back, never touches the corrected read")
                if _run(_full)[2] == _a1[2] and _a1[2] != _good[2]:
                    f.append("review 2: a complete run must still rewrite the NAVs")
            finally:
                _G["engine_states"] = _es0
            _again = _fresh(_full)                              # leave a clean booking behind (only the time stamp may differ)
            if _again[2:] != _good[2:]:
                f.append("review 2: the clean booking must be reproducible")
            _good = _again
            _c1 = {**_full, "VWEHX": _full["VWEHX"].iloc[:-1]}
            _st1 = _b0(_c1, None, exp, "T", start=start)["status"]
            _real = ol.states
            try:                                               # force dependence on the carried ratio
                ol.states = lambda kind, lv, *a, **k: (pd.Series("OUT" if pd.isna(lv["CREDIT"].iloc[-1]) else "OFF", index=lv.index)
                                                       if k.get("credit") else _real(kind, lv, *a, **k))
                _st2 = _b0(_c1, None, exp, "T", start=start)["status"]
            finally:
                ol.states = _real
            if not _st2.get("provisional") or "PROVISIONAL" not in (_st2.get("warning") or "") or _st1.get("credit_asof") == exp.isoformat():
                f.append("review 2: a state resting on carried credit must be marked provisional")
            _pn = {**_p, "funds": ["GLD", "QQQ", "SPY"], "late_funds": []}
            _night = pd.concat([pd.Series([1.0], index=[cal[-2]]), pd.Series([3.0], index=[cal[-1] + pd.offsets.BDay(1)])])
            _rn = {"status": {**_p, "funds": ["SPY"]}, "reads": []}
            _cn = {**closes, "GLD": _night}
            if "GLD" not in (keep_booked(_pn, _rn, _cn, exp) or ""):
                f.append("N145: a night-session row must not hide a blanked close, nor a fund only the booked run held")
            if "GLD" not in (keep_booked(_pn, _rn, {t: v for t, v in closes.items() if t != "GLD"}, exp) or ""):
                f.append("N145: a fund missing from the fetch counts as blanked")
            if keep_booked({**_pn, "late_funds": ["GLD", "TLT"]}, _rn, _cn, exp) is not None \
                    or keep_booked({**_pn, "late_funds": ["GLD"]}, _rn, _cn, exp) is None:
                f.append("N145: a re-run with fewer gaps than the booked one is written; an equal one is not")
            _sw = pd.Series(["BAL", "BAL", "DEF"], index=cal[-3:])
            if not {"VGT", "KMLM", "GLD"} <= _day_funds(_sw, bal, cal[-1]) or "QQQ" not in _day_funds(pd.Series(["OFF", "DEF", "DEF"], index=cal[-3:]), bal, cal[-1]):
                f.append("N145: the outgoing book's funds count on a switch day and the day after")
            _p = {k: v for k, v in _p.items() if k not in ("funds", "late_funds", "credit_asof")}      # an older file
            _p2 = {**_p, "reads": [{**_p["reads"][0], "book_next": {"GLD": 100.0}}]}
            _gl = pd.Series([1.0, 2.0], index=pd.DatetimeIndex([cal[-2], cal[-1]]))
            _c3 = {"SPY": closes["SPY"], "QQQ": closes["QQQ"], "GLD": _gl}
            _r3 = {"status": {"error": None, "reference": _p.get("reference")}, "reads": _p2["reads"]}
            if keep_booked(_p2, _r3, _c3, exp) is not None:
                f.append("N145: a complete re-run must be written")
            if "GLD" not in (keep_booked(_p2, _r3, {**_c3, "GLD": _gl.iloc[:-1]}, exp) or ""):
                f.append("N145: one blanked held fund must keep the booked session")
            if "CM" not in (keep_booked({**_p2, "reference": {"state": "BAL"}}, {**_r3, "status": {"error": None}}, _c3, exp) or ""):
                f.append("N145: a lost reference line must keep the booked session")
            if keep_booked({**_p2, "reference": None}, {"status": {"error": "credit inputs unreadable"}, "reads": []}, _c3, exp) is None:
                f.append("N145: any failed re-run of a booked session must be skipped, complete prices or not")
            _spy = [{**_p["reads"][0], "book_next": {"SPY": 100.0}}]
            if keep_booked(_p2, {**_r3, "reads": _spy}, {**_c3, "GLD": _gl.iloc[:-1]}, exp) is None:
                f.append("N145: a fund the booked session holds counts even when the re-run no longer holds it")
            _nx = exp + timedelta(days=1)
            if keep_booked(_p, {"status": {"error": "x"}, "reads": []}, closes, _nx) is not None \
                    or keep_booked({**_p, "error": "x"}, {"status": {"error": "x"}, "reads": []}, closes, exp) is not None \
                    or keep_booked(None, {"status": {"error": "x"}, "reads": []}, closes, exp) is not None:
                f.append("N145: a failure on a NEW session, or over a failed one, must still be written")
            _G["expected_session"] = lambda: _nx
            _bad = _run(_full)
            if not json.loads(_bad[1])["error"] or _bad[2] != _good[2]:
                f.append("N145: a new session with no prices is reported, and nav.csv stays")
        finally:
            _G.update(_keep)
            hl.yf_fetch = _yf
    import builtins as _bi
    _ri = _bi.__import__
    _bi.__import__ = lambda n, *a, **k: (_ for _ in ()).throw(ImportError("t")) if n == "engine_layer" else _ri(n, *a, **k)
    try:
        if not _bal_fixed():
            f.append("_bal_fixed must fall back to True, as the brief and the Decision tab (review 3, P8)")
    finally:
        _bi.__import__ = _ri
    # N106 review: an 'unavailable' regime row in the book must not crash the rotation rollback
    import engine_layer as _el6
    _was6 = _el6.BALANCED_FIXED
    try:
        _el6.BALANCED_FIXED = False
        _rs = pd.Series(["credit_stress", "unavailable"], index=pd.to_datetime(["2026-11-25", "2026-11-27"]))
        _w6 = balanced_fn(_rs, "transition_ambiguous")(pd.Timestamp("2026-11-27"))
        import regime_classifier as _rc6
        if _w6 != {k: float(v) for k, v in _rc6.target_weights("transition_ambiguous", gate=False).items()}:
            f.append("N106: an 'unavailable' book row must fall back to the fallback regime's book")
    except Exception as e:
        f.append(f"N106: an 'unavailable' book row crashed the rollback: {type(e).__name__}: {e}")
    finally:
        _el6.BALANCED_FIXED = _was6
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        res = selftest()
        print(json.dumps(res, indent=2))
        sys.exit(0 if res["ok"] else 1)
    sys.exit(main())
