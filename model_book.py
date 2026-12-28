"""
model_book.py  (v1 — October 2026; N140 re-mark report 2026-12-10; N149 trading costs 2026-12-27)
──────────────────────────────────
The MODEL PORTFOLIO: what you SHOULD hold, tracked as if it were real, so
the framework can be battle-tested before any real money follows it.

WHY
───
The old portfolio section read a position ledger. Nobody has real positions
yet, so the ledger aged and every stop / drift / "authorized today" line
described positions that do not exist. The model book replaces that with
the framework's own answer, every session:

  should_hold   = the current regime's targets, after the entry gate
                  (blocked adds parked in SGOV), after the circuit breaker
  NAV           = the value of holding yesterday's should_hold through
                  today's closes (daily rebalanced to target — a model,
                  not a broker statement; trading costs from 2026-12-28, no taxes)
  drawdown      = NAV vs its running peak

PORTFOLIO-LEVEL CIRCUIT BREAKER
  The regime engine reacts to credit and rates; in a fast crash those can
  lag equities by days or weeks (March 2020: HY crossed 5% only after the
  S&P was already down ~15-20%). The breaker reacts to the BOOK itself:

    WARN     drawdown <= -5%          flagged, no change
    ON       drawdown <= -8% on a close
             -> every risk sleeve is HALVED and the freed weight parked
                in SGOV. Exempt: cash (SGOV, USFR), trend (KMLM), and TLT
                when the regime is liquidity_crisis (the crash hedge).
                Weekday-authorized, like a stop.
    RELEASE  drawdown back above -5% AND SPY closes above its 50-day,
             on 2 consecutive closes -> breaker OFF; re-risking happens
             through the normal entry gate, never all at once.

  Drawdown is measured on the book as actually held (breaker included),
  so a breaker that did its job lets drawdown recover naturally.

PRICE INTEGRITY  (v1.1 — Oct 2026)
  A session is booked only when its closing bars exist. Before v1.1 the
  brief (which runs ~8:45-9:15 PM ET, often before Yahoo posts the day's
  daily bar) booked the session anyway with a 0% return, and because the
  next run measured from that row, every such day's return was lost for
  good: NAV sat at 100.5459 for 10/15-10/20 and 100.9614 for 10/21-10/23.
  Now:
    * a session with no SPY bar yet is NOT booked; the next run books it
    * a day where under COVERAGE_MIN of the held weight has a valid return
      stops the walk there (deferred, never booked as zero)
    * the last REMARK_WINDOW rows are re-marked every run from their own
      stored weights, so any row booked on incomplete prices heals itself
      once the closes arrive. Weights, regime and breaker state are the
      record of what was decided and are never rewritten; only NAV, peak,
      drawdown and warn are recomputed.

ENGINE LAYER  (v1.2 — 2026-11-13, Matt: "option 2")
  When the caller passes `engine`, the book's weights come from the adopted
  Offense / Balanced / Defense engine (engine_layer.py, O11): OFFENSE 50/50
  QQQ/SPY, DEFENSE SGOV/GLD/TLT, and in BALANCED and after a fast exit whatever
  book the caller's weights_fn gives: since 2026-11-29 (trial 51) the fixed C3
  book (engine_layer.BALANCED_FIXED); before that the live gated regime book. In engine mode the circuit
  breaker is RETIRED for the book (breaker column = "ENGINE"): the engine is
  the drawdown control, as tested — the breaker on top of a switching engine
  latched 58% of the time and cost ~3 pts/yr (offense lab O6). The −10% / −15%
  drawdown alarms are unchanged. If the engine has no state for a day (data
  gap), the previous row's engine state is held, never guessed. Rows booked
  before the engine went live keep their record (decisions are never rewritten).

TRADING COSTS  (N149 — 2026-12-27, Matt: yes)
  From the 2026-12-28 session, a change in the weights costs 5 bp per unit of
  one-way turnover, taken from that session's NAV: the same charge as the engine
  shadow and every lab (hedge_lab.simulate). Rows before that date are never
  charged, so the record already published does not move. Daily rebalancing back
  to unchanged targets stays free, as in the labs.

PERSISTENCE
  data/model_book.csv, one row per session (idempotent per session). On the
  first run it is RECONSTRUCTED from logs/daily_log.csv (the regime each
  day) and the price history the brief already fetched — gated with only
  the prices available on each day, breaker simulated — so the drawdown has
  a real peak to measure against from day one. Reconstructed rows are
  labelled as such.
"""
from __future__ import annotations

import json
import math
from datetime import date
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

BOOK_FILE = Path("data/model_book.csv")
START_NAV = 100.0
WARN_DD = -5.0
TRIGGER_DD = -8.0
RELEASE_DD = -5.0
RELEASE_CLOSES = 2
BREAKER_SCALE = 0.5
RISK_EXEMPT = {"SGOV", "USFR", "BIL", "SHV", "KMLM"}
PARK = "SGOV"
COVERAGE_MIN = 0.95     # share of held weight that must have a valid return to book a day
REMARK_WINDOW = 30      # trailing rows re-marked from stored weights every run
RESTATE_PTS = 0.25      # N140: a re-mark that moves a past row's drawdown this much is reported
SLEEVE_PTS = 0.05       # N140: a sleeve whose re-marked day moved the book this much is named
SUSPECT_DAY = 0.15      # N140: a held sleeve's one-day move this large is flagged (missing payout or bad print)

COST_BPS = 5.0          # N149: per unit of one-way turnover, as in the shadow and the labs
COST_FROM = "2026-12-28"                    # first session charged; earlier rows are the published record

COLS = ["date", "regime", "nav", "peak", "drawdown_pct", "breaker", "release_count",
        "warn", "source", "weights", "engine"]
ENGINE_STATES = {"OFF", "BAL", "DEF", "OUT"}


# ── pure pieces ─────────────────────────────────────────────────────────────

def apply_breaker(weights: dict, regime_key: Optional[str]) -> dict:
    """Halve every risk sleeve, park the freed weight in SGOV."""
    out, freed = {}, 0.0
    for t, w in weights.items():
        exempt = t in RISK_EXEMPT or (t == "TLT" and regime_key == "liquidity_crisis")
        nw = w if exempt else round(w * BREAKER_SCALE, 2)
        freed += w - nw
        out[t] = nw
    out[PARK] = round(out.get(PARK, 0.0) + freed, 2)
    return out


def next_breaker(state: str, release_count: int, dd: float, spy_above_50: Optional[bool]) -> tuple:
    """(state, release_count) after today's close."""
    if state != "ON":
        return ("ON", 0) if dd <= TRIGGER_DD else ("OFF", 0)
    ok = dd > RELEASE_DD and bool(spy_above_50)
    rc = release_count + 1 if ok else 0
    return ("OFF", 0) if rc >= RELEASE_CLOSES else ("ON", rc)


def _close(prices: dict, t: str) -> pd.Series:
    df = prices.get(t)
    if df is None or getattr(df, "empty", True):
        return pd.Series(dtype=float)
    s = df["Close"] if "Close" in getattr(df, "columns", []) else df
    s = pd.Series(s).astype(float).dropna()
    if getattr(s.index, "tz", None) is not None:
        s.index = s.index.tz_localize(None)
    s.index = pd.to_datetime(s.index).normalize()
    return s[~s.index.duplicated(keep="last")]


def _day_return(closes: dict, t: str, d0, d1) -> Optional[float]:
    s = closes.get(t)
    if s is None or s.empty or d0 not in s.index or d1 not in s.index:
        return None
    a, b = float(s.loc[d0]), float(s.loc[d1])
    return b / a - 1 if a else None


def _spy_above_50(closes: dict, d) -> Optional[bool]:
    s = closes.get("SPY")
    if s is None or s.empty:
        return None
    s = s[s.index <= d]
    if len(s) < 50:
        return None
    return bool(s.iloc[-1] > s.tail(50).mean())


def _book_return(closes: dict, weights: dict, d0, d1) -> tuple:
    """(portfolio return, covered weight share) from d0 to d1 for `weights`.
    Tickers with no bar on either date contribute nothing and lower coverage;
    the caller decides whether the day is bookable."""
    r, have, tot = 0.0, 0.0, 0.0
    for t, w in weights.items():
        w = float(w)
        if w <= 0:
            continue
        tot += w
        dr = _day_return(closes, t, d0, d1)
        if dr is not None:
            r += (w / 100.0) * dr
            have += w
    return r, (have / tot if tot else 1.0)


def switch_cost(prev_w: dict, w: dict, d) -> float:
    """N149: share of NAV paid at d's close to move from prev_w to w (0 before COST_FROM)."""
    if pd.Timestamp(d) < pd.Timestamp(COST_FROM):
        return 0.0
    turn = sum(abs(float(w.get(k, 0.0)) - float(prev_w.get(k, 0.0))) for k in set(w) | set(prev_w)) / 2.0
    return turn / 100.0 * COST_BPS / 1e4


def remark(book: pd.DataFrame, closes: dict, window: int = REMARK_WINDOW) -> pd.DataFrame:
    """Recompute NAV / peak / drawdown / warn for the trailing `window` rows
    from each row's STORED weights and the closes now available. Rows whose
    returns still cannot be measured keep their recorded values. Idempotent."""
    if book is None or len(book) < 2:
        return book
    b = book.copy().reset_index(drop=True)
    start = max(1, len(b) - window)
    for i in range(start, len(b)):
        prev, cur = b.loc[i - 1], b.loc[i]
        w_prev = json.loads(prev["weights"]) if isinstance(prev["weights"], str) else prev["weights"]
        r, cov = _book_return(closes, w_prev, pd.Timestamp(prev["date"]), pd.Timestamp(cur["date"]))
        if cov < COVERAGE_MIN:
            # cannot measure this step: carry the recorded step return forward
            # so later rows stay consistent with the anchor.
            old_prev = float(book.loc[i - 1, "nav"]) if i - 1 < len(book) else float(prev["nav"])
            step = (float(book.loc[i, "nav"]) / old_prev - 1) if old_prev else 0.0
            nav = float(prev["nav"]) * (1 + step)
        else:
            w_cur = json.loads(cur["weights"]) if isinstance(cur["weights"], str) else cur["weights"]
            nav = float(prev["nav"]) * (1 + r) * (1 - switch_cost(w_prev, w_cur, cur["date"]))
        peak = max(float(prev["peak"]), nav)
        dd = (nav / peak - 1) * 100
        b.loc[i, "nav"] = round(nav, 4)
        b.loc[i, "peak"] = round(peak, 4)
        b.loc[i, "drawdown_pct"] = round(dd, 2)
        b.loc[i, "warn"] = dd <= WARN_DD
    return b


def step_marks(book: pd.DataFrame, prices: dict, window: int = REMARK_WINDOW) -> dict:
    """N140 (2026-12-10): for the trailing `window` steps, each held sleeve's day return and weight,
    {"YYYY-MM-DD": {ticker: [weight_pct, return]}} (the prior row's stored weights earn the day; None when
    the sleeve has no return). Saved after each brief so the next run can say WHICH sleeve a re-mark moved."""
    out = {}
    if book is None or len(book) < 2:
        return out
    closes = {t: _close(prices, t) for t in prices}
    b = book.copy().reset_index(drop=True)
    b["date"] = pd.to_datetime(b["date"]).dt.normalize()
    for i in range(max(1, len(b) - window), len(b)):
        prev, cur = b.loc[i - 1], b.loc[i]
        w = json.loads(prev["weights"]) if isinstance(prev["weights"], str) else (prev["weights"] or {})
        day = {}
        for t, wt in w.items():
            if float(wt) <= 0:
                continue
            dr = _day_return(closes, t, prev["date"], cur["date"])
            day[t] = [round(float(wt), 4), None if dr is None else round(dr, 8)]
        out[cur["date"].date().isoformat()] = day
    return out


def restatements(old_book: Optional[pd.DataFrame], new_book: pd.DataFrame, old_marks: Optional[dict],
                 new_marks: dict, pts: float = RESTATE_PTS, before=None) -> dict:
    """N140: rows booked BEFORE this run whose drawdown the re-mark moved by `pts` or more, and the sleeves
    whose re-marked day return moved the book by SLEEVE_PTS or more (needs last run's marks).
    Review fix: NAV is compared as well as drawdown (at a new high drawdown stays 0 either way), and
    rows on or after `before` (this run's session) are not "past" rows."""
    cut = pd.Timestamp(before).normalize() if before is not None else None
    rows, sleeves = [], []
    if old_book is not None and len(old_book) and new_book is not None and len(new_book):
        o = old_book.assign(date=pd.to_datetime(old_book["date"]).dt.normalize()).set_index("date")
        n = new_book.assign(date=pd.to_datetime(new_book["date"]).dt.normalize()).set_index("date")
        for d in o.index.intersection(n.index):
            if cut is not None and d >= cut:
                continue
            a, b = float(o.at[d, "drawdown_pct"]), float(n.at[d, "drawdown_pct"])
            on, nn = float(o.at[d, "nav"]), float(n.at[d, "nav"])
            nav_pts = (nn / on - 1) * 100 if on else 0.0
            if max(abs(b - a), abs(nav_pts)) >= pts - 1e-9:
                rows.append({"date": d.date().isoformat(), "old_dd": a, "new_dd": b,
                             "pts": round(nav_pts if abs(nav_pts) >= abs(b - a) else b - a, 2)})
    for d, day in (new_marks or {}).items():
        if cut is not None and pd.Timestamp(d) >= cut:
            continue
        was = (old_marks or {}).get(d) or {}
        for t, (wt, r) in day.items():
            r0 = (was.get(t) or [None, None])[1]
            if r is None or r0 is None:
                continue
            bp = float(wt) / 100.0 * (r - r0) * 100
            if abs(bp) >= SLEEVE_PTS:
                sleeves.append({"date": d, "ticker": t, "old_ret_pct": round(r0 * 100, 2),
                                "new_ret_pct": round(r * 100, 2), "book_pts": round(bp, 2)})
    sleeves.sort(key=lambda x: -abs(x["book_pts"]))
    return {"rows": rows, "sleeves": sleeves,
            "max_pts": max((abs(r["pts"]) for r in rows), default=0.0),
            "first": min((r["date"] for r in rows), default=None)}


def suspect_days(marks: dict, limit: float = SUSPECT_DAY) -> list:
    """N140: held sleeves whose one-day return is beyond ±limit — a payout Yahoo has not yet adjusted for,
    or a bad print. Flagged, never blocked: the next run's re-mark heals a real payout."""
    out = []
    for d, day in sorted((marks or {}).items()):
        for t, (wt, r) in day.items():
            if r is not None and abs(r) >= limit - 1e-12:
                out.append({"date": d, "ticker": t, "ret_pct": round(r * 100, 2), "weight": wt,
                            "book_pts": round(float(wt) / 100.0 * r * 100, 2)})
    return out


def pending_session(book: pd.DataFrame, session) -> bool:
    """True when the book has not yet booked `session` (its closes were not
    published when the run happened). The brief reports this and the
    fallback run re-tries."""
    if book is None or book.empty:
        return True
    return str(pd.to_datetime(book["date"]).max().date()) < str(pd.Timestamp(session).date())


# ── the engine ──────────────────────────────────────────────────────────────

def advance(book: pd.DataFrame, session: date, regime_by_date: dict, prices: dict,
            weights_fn: Callable, today_regime: str, today_weights: Optional[dict] = None,
            engine: Optional[dict] = None) -> pd.DataFrame:
    """Roll the book forward to `session`.

    regime_by_date: {date: regime_key} (any calendar dates; the latest on or
    before each trading day applies). weights_fn(regime_key, asof_date) ->
    gated should-hold weights using only data up to asof_date.
    today_weights overrides weights_fn for `session` (the live, fully-signalled
    targets).
    engine (v1.2): {"state_for": f(day) -> state or None (already one session
    late), "overlay": f(state, regime_weights) -> weights}. None = breaker mode."""
    closes = {t: _close(prices, t) for t in prices}
    spy = closes.get("SPY")
    cal = sorted(set(spy.index)) if spy is not None and not spy.empty else []
    sess = pd.Timestamp(session).normalize()
    book = book.copy() if book is not None and not book.empty else pd.DataFrame(columns=COLS)
    if not book.empty:
        book["date"] = pd.to_datetime(book["date"]).dt.normalize()
        book = book[book["date"] < sess].sort_values("date").reset_index(drop=True)
        book = remark(book, closes)
    rkeys = sorted((pd.Timestamp(k).normalize(), v) for k, v in regime_by_date.items())

    def regime_on(d):
        r = None
        for k, v in rkeys:
            if k <= d:
                r = v
            else:
                break
        return r

    # v1.1: only sessions that HAVE a closing bar are bookable. If today's bar
    # is not out yet, today is simply not booked; the next run books it.
    if book.empty:
        first = rkeys[0][0] if rkeys else sess
        days = [d for d in cal if first <= d <= sess]
        source = "reconstructed"
    else:
        last = book["date"].iloc[-1]
        days = [d for d in cal if last < d <= sess]
        source = "live"
    rows = book.to_dict("records")
    for d in days:
        is_today = d == sess
        reg = today_regime if is_today else (regime_on(d) or today_regime)
        if rows:
            prev = rows[-1]
            w_prev = json.loads(prev["weights"]) if isinstance(prev["weights"], str) else prev["weights"]
            r, cov = _book_return(closes, w_prev, pd.Timestamp(prev["date"]), d)
            if cov < COVERAGE_MIN:
                break           # deferred: never book an unmeasured day as a 0% return
            nav = float(prev["nav"]) * (1 + r)
            peak = max(float(prev["peak"]), nav)
            if engine is None:
                state, rc = next_breaker(prev["breaker"] if prev["breaker"] in ("ON", "OFF") else "OFF",
                                         int(prev["release_count"]), (nav / peak - 1) * 100,
                                         _spy_above_50(closes, d))
            else:
                state, rc = "ENGINE", 0
        else:
            nav, peak, state, rc = START_NAV, START_NAV, ("ENGINE" if engine is not None else "OFF"), 0
        dd = (nav / peak - 1) * 100
        base_w = today_weights if (is_today and today_weights) else weights_fn(reg, d)
        est = None
        if engine is not None:
            est = engine["state_for"](d)
            if est not in ENGINE_STATES:                      # data gap: hold yesterday's state, never guess
                pe = rows[-1].get("engine") if rows else None
                est = pe if pe in ENGINE_STATES else "BAL"
            w = engine["overlay"](est, base_w)
        else:
            w = apply_breaker(base_w, reg) if state == "ON" else dict(base_w)
        w = {k: round(float(v), 2) for k, v in w.items()}
        if rows:                                                  # N149: paid at the close that trades
            nav *= 1 - switch_cost(w_prev, w, d)
            peak = max(float(prev["peak"]), nav)
            dd = (nav / peak - 1) * 100
        rows.append({"date": d, "regime": reg, "nav": round(nav, 4), "peak": round(peak, 4),
                     "drawdown_pct": round(dd, 2), "breaker": state, "release_count": rc,
                     "warn": dd <= WARN_DD, "source": "live" if is_today else source,
                     "weights": json.dumps(w),
                     "engine": est})
    out = pd.DataFrame(rows, columns=COLS)
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
    return out


def load(path: Path = BOOK_FILE) -> pd.DataFrame:
    try:
        return pd.read_csv(path) if Path(path).exists() else pd.DataFrame(columns=COLS)
    except Exception:
        return pd.DataFrame(columns=COLS)


def save(book: pd.DataFrame, path: Path = BOOK_FILE) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    book.to_csv(path, index=False)


def summary(book: pd.DataFrame) -> dict:
    """Today's model state + what changed vs the prior session."""
    if book is None or book.empty:
        return {"available": False}
    b = book.sort_values("date")
    t = b.iloc[-1]
    w = json.loads(t["weights"])
    prev = json.loads(b.iloc[-2]["weights"]) if len(b) > 1 else {}
    changes = []
    for k in sorted(set(w) | set(prev)):
        d = round(float(w.get(k, 0)) - float(prev.get(k, 0)), 1)
        if abs(d) >= 0.1 and prev:
            changes.append({"ticker": k, "from": float(prev.get(k, 0)), "to": float(w.get(k, 0)), "change": d})
    nav = b["nav"].astype(float)
    def ret(n):
        return round((nav.iloc[-1] / nav.iloc[-1 - n] - 1) * 100, 2) if len(nav) > n else None
    prev_state = b.iloc[-2]["breaker"] if len(b) > 1 else "OFF"
    eng = t.get("engine") if "engine" in b else None
    eng = eng if isinstance(eng, str) and eng in ENGINE_STATES else None
    peng = b.iloc[-2].get("engine") if ("engine" in b and len(b) > 1) else None
    peng = peng if isinstance(peng, str) and peng in ENGINE_STATES else None
    return {"available": True, "date": t["date"], "regime": t["regime"], "weights": w,
            "nav": float(t["nav"]), "peak": float(t["peak"]), "drawdown_pct": float(t["drawdown_pct"]),
            "breaker": t["breaker"], "breaker_changed": t["breaker"] != prev_state,
            "release_count": int(t["release_count"]), "warn": bool(t["warn"]),
            "ret_5d": ret(5), "ret_20d": ret(20), "sessions": len(b),
            # The book only exists since `since` (a calendar-year figure would
            # be false precision), so the honest long-run number is inception.
            "since_inception_pct": round((float(nav.iloc[-1]) / float(nav.iloc[0]) - 1) * 100, 2) if len(nav) > 1 else None,
            "since": b.iloc[0]["date"], "reconstructed_sessions": int((b["source"] == "reconstructed").sum()),
            "changes": changes, "engine": eng, "engine_previous": peng,
            "engine_changed": bool(eng and peng and eng != peng)}


# ── selftest ────────────────────────────────────────────────────────────────

def selftest() -> dict:
    import numpy as np
    f = []
    w = {"VGT": 20, "SGOV": 10, "KMLM": 8, "TLT": 10, "GLD": 52}
    b = apply_breaker(w, "credit_stress")
    if b["VGT"] != 10 or b["KMLM"] != 8 or b["TLT"] != 5 or abs(sum(b.values()) - 100) > 0.01:
        f.append(f"breaker halving wrong: {b}")
    if apply_breaker(w, "liquidity_crisis")["TLT"] != 10:
        f.append("TLT is exempt from the breaker in liquidity_crisis")
    if next_breaker("OFF", 0, -8.1, False) != ("ON", 0) or next_breaker("OFF", 0, -7.9, False) != ("OFF", 0):
        f.append("trigger at -8%")
    if next_breaker("ON", 0, -4.0, True) != ("ON", 1) or next_breaker("ON", 1, -4.0, True) != ("OFF", 0):
        f.append("release needs 2 qualifying closes")
    if next_breaker("ON", 1, -4.0, False) != ("ON", 0) or next_breaker("ON", 1, -6.0, True) != ("ON", 0):
        f.append("release counter resets unless BOTH conditions hold")

    # crash path: risk asset falls 25% over 30 sessions, then recovers
    idx = pd.bdate_range("2026-01-01", periods=140)
    risk = np.r_[np.full(60, 100.0), np.linspace(100, 75, 30), np.linspace(75, 110, 50)]
    prices = {"SPY": pd.DataFrame({"Close": risk}, index=idx),
              "VGT": pd.DataFrame({"Close": risk}, index=idx),
              "SGOV": pd.DataFrame({"Close": np.linspace(100, 101, 140)}, index=idx),
              "KMLM": pd.DataFrame({"Close": np.full(140, 30.0)}, index=idx)}
    wf = lambda reg, d: {"VGT": 80.0, "SGOV": 10.0, "KMLM": 10.0}
    book = advance(pd.DataFrame(), idx[-1].date(), {idx[0]: "restrictive_tightening"}, prices, wf,
                   "restrictive_tightening")
    if len(book) != 140 or (book["source"] == "reconstructed").sum() != 139:
        f.append(f"reconstruction length/source wrong: {len(book)}")
    on = book[book["breaker"] == "ON"]
    if on.empty:
        f.append("an 80%-risk book in a -25% crash must trip the breaker")
    else:
        first = on.index[0]
        if book.loc[first, "drawdown_pct"] > TRIGGER_DD:
            f.append("breaker turned on before -8%")
        wts = json.loads(book.loc[first, "weights"])
        if wts["VGT"] != 40 or wts["SGOV"] != 50:
            f.append(f"breaker weights wrong on trigger day: {wts}")
        unbroken = 80 * 0.25
        if book["drawdown_pct"].min() <= -unbroken * 0.98:
            f.append(f"breaker did not reduce the drawdown: {book['drawdown_pct'].min()}")
    if book["breaker"].iloc[-1] != "OFF":
        f.append("breaker must release after the recovery")
    # idempotent per session: re-running the same session changes nothing
    again = advance(book, idx[-1].date(), {idx[0]: "restrictive_tightening"}, prices, wf, "restrictive_tightening")
    if len(again) != len(book) or abs(float(again["nav"].iloc[-1]) - float(book["nav"].iloc[-1])) > 1e-9:
        f.append("re-running a session must be idempotent")
    # live day uses today's weights override
    nxt = idx[-1] + pd.offsets.BDay(1)
    p2 = {k: pd.concat([v, pd.DataFrame({"Close": [v["Close"].iloc[-1]]}, index=[nxt])]) for k, v in prices.items()}
    live = advance(book, nxt.date(), {}, p2, wf, "credit_stress", today_weights={"SGOV": 60.0, "VGT": 40.0})
    if live["source"].iloc[-1] != "live" or json.loads(live["weights"].iloc[-1]).get("SGOV") != 60.0:
        f.append("today's row must be live and use today's weights")
    s = summary(live)
    if not s["available"] or not s["changes"] or s["regime"] != "credit_stress":
        f.append(f"summary wrong: {s}")

    # ── v1.1 price integrity ─────────────────────────────────────────────
    # (a) today's bar not published yet -> today is NOT booked, and is pending
    late = nxt + pd.offsets.BDay(1)
    stale = advance(live, late.date(), {}, p2, wf, "credit_stress")
    if len(stale) != len(live) or not pending_session(stale, late.date()):
        f.append("a session with no closing bar must not be booked (and must read pending)")
    # (b) once the bar arrives, the day is booked with its REAL return
    p3 = {k: pd.concat([v, pd.DataFrame({"Close": [v["Close"].iloc[-1] * 1.10]}, index=[late])])
          for k, v in p2.items()}
    w_last = json.loads(live["weights"].iloc[-1])
    booked = advance(stale, late.date(), {}, p3, wf, "credit_stress")
    want = float(live["nav"].iloc[-1]) * (1 + sum(w / 100 * 0.10 for w in w_last.values()))
    if len(booked) != len(live) + 1 or abs(float(booked["nav"].iloc[-1]) - want) > 1e-3:
        f.append(f"late bar must book the real return: {booked['nav'].iloc[-1]} vs {want:.4f}")
    # (c) self-heal: a row booked at 0% while its closes were missing is re-marked
    frozen = booked.copy()
    frozen.loc[frozen.index[-1], "nav"] = frozen["nav"].iloc[-2]          # simulate the old bug
    healed = remark(frozen.assign(date=pd.to_datetime(frozen["date"])),
                    {t: _close(p3, t) for t in p3})
    if abs(float(healed["nav"].iloc[-1]) - want) > 1e-3:
        f.append(f"remark must heal a zero-return row: {healed['nav'].iloc[-1]} vs {want:.4f}")
    # (d) coverage: if most of the held weight has no bar for a day, defer it
    p4 = {k: v for k, v in p3.items() if k in ("SPY", "SGOV")}            # VGT + KMLM missing
    deferred = advance(stale, late.date(), {}, p4, wf, "credit_stress")
    if len(deferred) != len(stale):
        f.append("a day with < COVERAGE_MIN of held weight measurable must be deferred, not booked")
    # ── v1.2 engine mode ─────────────────────────────────────────────────
    st_map = {d: ("OFF" if i < 70 else "OUT") for i, d in enumerate(idx)}
    st_map[idx[100]] = None                                              # a data gap
    eng = {"state_for": lambda d: st_map.get(pd.Timestamp(d)),
           "overlay": lambda s_, bw: {"QQQ": 50.0, "SPY": 50.0} if s_ == "OFF" else dict(bw)}
    prices_e = {**prices, "QQQ": prices["VGT"]}
    eb = advance(pd.DataFrame(), idx[-1].date(), {idx[0]: "restrictive_tightening"}, prices_e, wf,
                 "restrictive_tightening", engine=eng)
    if set(eb["breaker"]) != {"ENGINE"}:
        f.append(f"engine mode retires the breaker: {set(eb['breaker'])}")
    if json.loads(eb["weights"].iloc[10]) != {"QQQ": 50.0, "SPY": 50.0} or eb["engine"].iloc[10] != "OFF":
        f.append("OFFENSE rows must hold the engine's offense book")
    if json.loads(eb["weights"].iloc[90]) != {"VGT": 80.0, "SGOV": 10.0, "KMLM": 10.0}:
        f.append("FAST-EXIT rows hold the regime book (no breaker halving)")
    if eb["engine"].iloc[100] != eb["engine"].iloc[99]:
        f.append("a data gap must hold the previous engine state")
    if eb["drawdown_pct"].min() > -20:
        f.append("engine mode must not apply the breaker even in a crash (the engine is the control)")
    se = summary(eb)
    if se["engine"] != "OUT" or se["breaker"] != "ENGINE":
        f.append(f"summary must carry the engine state: {se.get('engine')}")
    # switching from breaker mode to engine mode keeps the old record
    mixed = advance(book, nxt.date(), {}, p2, wf, "credit_stress", today_weights={"SGOV": 60.0, "VGT": 40.0},
                    engine={"state_for": lambda d: "DEF", "overlay": lambda s_, bw: {"SGOV": 100.0}})
    if not mixed.iloc[:-1][["nav", "breaker", "weights"]].astype(str).equals(
            book[["nav", "breaker", "weights"]].astype(str).reset_index(drop=True)):
        f.append("turning the engine on must not rewrite earlier rows")
    if mixed["breaker"].iloc[-1] != "ENGINE" or json.loads(mixed["weights"].iloc[-1]) != {"SGOV": 100.0}:
        f.append("the first engine row must use the engine's book")
    # N149: trading costs — charged once, on the session that trades, from COST_FROM; equal to the shadow's formula
    dc = pd.bdate_range("2026-12-22", periods=8)                 # 12-22 .. 12-31
    pc = {t: pd.DataFrame({"Close": 100 * np.cumprod(1 + np.random.default_rng(i).normal(0, .01, 8))}, index=dc)
          for i, t in enumerate(("SPY", "SGOV", "GLD", "TLT", "VGT"))}
    A, B = {"SGOV": 60.0, "GLD": 20.0, "TLT": 20.0}, {"VGT": 80.0, "SGOV": 10.0, "GLD": 10.0}
    plan = dict(zip(dc, (A, B, B, B, A, A, B, B)))               # trades 12-23 (free), 12-28, 12-30
    go = lambda bk0, d_: advance(bk0, d_.date(), {dc[0]: "x"}, pc, lambda r_, d2: plan[pd.Timestamp(d2)], "x",
                                 engine={"state_for": lambda d2: "BAL", "overlay": lambda s_, w_: dict(w_)})
    cb = go(pd.DataFrame(), dc[-1])
    cl_, exp_n = {t: _close(pc, t) for t in pc}, 100.0
    for i in range(1, 8):
        r_ = sum(plan[dc[i - 1]][t] / 100 * (cl_[t].iloc[i] / cl_[t].iloc[i - 1] - 1) for t in plan[dc[i - 1]])
        exp_n *= (1 + r_) * (1 - (0.0004 if str(dc[i].date()) in ("2026-12-28", "2026-12-30") else 0.0))
        if abs(float(cb["nav"].iloc[i]) - exp_n) > 2e-3:
            f.append(f"N149: {dc[i].date()} NAV {cb['nav'].iloc[i]} vs {exp_n:.4f} (80% turnover costs 0.04% from 12-28 only)")
            break
    rm = remark(cb.assign(date=pd.to_datetime(cb["date"])), cl_)
    if (rm["nav"].astype(float) - cb["nav"].astype(float)).abs().max() > 2e-3:
        f.append("N149: a re-mark keeps the cost, once")
    day = pd.DataFrame()
    for d_ in dc:
        day = go(go(day, d_), d_)                                 # booked nightly, each night twice
    if (day["nav"].astype(float) - cb["nav"].astype(float)).abs().max() > 2e-3:
        f.append("N149: nightly re-runs never charge twice")
    pu = {t: pd.DataFrame({"Close": 100 * 1.005 ** np.arange(8.0)}, index=dc) for t in pc}
    hi = advance(pd.DataFrame(), dc[-1].date(), {dc[0]: "x"}, pu, lambda r_, d2: plan[pd.Timestamp(d2)], "x")
    if not np.allclose(hi["peak"].astype(float), hi["nav"].astype(float)) or (hi["drawdown_pct"].astype(float) != 0).any():
        f.append("N149: at a new high the peak is the NAV after costs")
    if (COST_FROM, COST_BPS) != ("2026-12-28", 5.0) or switch_cost(A, B, "2026-12-24") or abs(switch_cost(A, B, "2026-12-28") - 4e-4) > 1e-12:
        f.append("N149: Defense to Balanced-size turnover of 80% costs 4 bp, from 2026-12-28")
    if (cb["peak"].astype(float) < cb["nav"].astype(float) - 1e-9).any() or (cb["drawdown_pct"].astype(float) > 0).any():
        f.append("N149: peak and drawdown follow the NAV after costs")
    # N140: re-mark report — a payout Yahoo adds late (the 12-03 PDBC case) is named, a quiet re-run is not
    d5 = pd.bdate_range("2026-12-01", periods=5)
    bk = pd.DataFrame({"date": d5, "regime": "x", "nav": 100.0, "peak": 100.0, "drawdown_pct": 0.0,
                       "breaker": "ENGINE", "release_count": 0, "warn": False, "source": "live",
                       "weights": json.dumps({"VGT": 97.0, "PDBC": 3.0}), "engine": "BAL"})
    px0 = {"VGT": pd.DataFrame({"Close": [100.0, 101, 100, 102, 101]}, index=d5),
           "PDBC": pd.DataFrame({"Close": [14.0, 14, 10.5, 10.6, 10.5]}, index=d5)}      # -25% on day 3 (unadjusted)
    m0 = step_marks(bk, px0)
    sus = suspect_days(m0)
    if [(x["date"], x["ticker"]) for x in sus] != [(d5[2].date().isoformat(), "PDBC")]:
        f.append(f"N140: a -25% day in a held sleeve is flagged, the others are not: {sus}")
    old = remark(bk, {t: _close(px0, t) for t in px0})
    px1 = dict(px0, PDBC=pd.DataFrame({"Close": [10.5, 10.5, 10.5, 10.6, 10.5]}, index=d5))  # adjusted later
    new = remark(old, {t: _close(px1, t) for t in px1})
    m1 = step_marks(new, px1)
    rs = restatements(old, new, m0, m1)
    if not rs["rows"] or rs["first"] != d5[2].date().isoformat() or abs(rs["max_pts"] - 0.75) > 0.05:
        f.append(f"N140: the restated rows start on the payout day, about +0.75 pt: {rs}")
    if [(x["date"], x["ticker"]) for x in rs["sleeves"]] != [(d5[2].date().isoformat(), "PDBC")]:
        f.append(f"N140: the sleeve that moved is named, and only it: {rs['sleeves']}")
    elif abs(rs["sleeves"][0]["book_pts"] - 0.75) > 0.01:
        f.append(f"N140: PDBC 3% x +25 pts = +0.75 pt of the book: {rs['sleeves']}")
    # review fix: at a new high drawdown is 0 before and after; NAV still shows the restatement
    up = bk.copy(); up["weights"] = json.dumps({"VGT": 97.0, "PDBC": 3.0})
    pxu0 = dict(px0, VGT=pd.DataFrame({"Close": [100.0, 103, 107, 111, 115]}, index=d5))
    pxu1 = dict(pxu0, PDBC=px1["PDBC"])
    ou = remark(up, {t: _close(pxu0, t) for t in pxu0}); nu = remark(ou, {t: _close(pxu1, t) for t in pxu1})
    ru = restatements(ou, nu, step_marks(ou, pxu0), step_marks(nu, pxu1))
    if not ru["rows"] or float(nu["drawdown_pct"].abs().max()) > 0:
        f.append(f"N140 (review): a re-mark in a rising book (drawdown 0) is still reported via NAV: {ru}")
    if restatements(old, new, m0, m1, before=d5[2])["rows"] or restatements(old, new, m0, m1, before=d5[2])["sleeves"]:
        f.append("N140 (review): rows on/after this run's session are not past rows")
    if restatements(old, new, m0, m1, pts=0.55)["rows"] == [] or restatements(old, new, m0, m1, pts=0.80)["rows"]:
        f.append("N140: the line sits between 0.55 (reported) and 0.80 (not) for a 0.75 pt move")
    if suspect_days(m1):
        f.append("N140: once adjusted there is nothing suspect")
    same = restatements(new, remark(new, {t: _close(px1, t) for t in px1}), m1, step_marks(new, px1))
    if same["rows"] or same["sleeves"]:
        f.append(f"N140: an unchanged re-run reports nothing: {same}")
    if restatements(None, new, None, m1)["rows"] or restatements(old, new, None, m1)["sleeves"]:
        f.append("N140: no earlier book / marks -> nothing to compare")
    small = old.copy(); small.loc[4, "drawdown_pct"] = float(small.loc[4, "drawdown_pct"]) + 0.2
    if restatements(old, small, None, {})["rows"]:
        f.append("N140: a 0.2 pt move is below the line")
    return {"ok": not f, "failures": f}


if __name__ == "__main__":
    print(json.dumps(selftest(), indent=2))
