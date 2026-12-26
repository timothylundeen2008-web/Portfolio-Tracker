"""mix_book.py  (v1.0.1 — 2026-12-26: the O11 part uses its credit rule (N147, fixed in engine_shadow); a late
re-run whose credit prices went backwards never replaces a booked session)
───────────────────────────────────
BOOK B — YOUR MIX: a separate $100,000 model book that only Matt changes (mix_panel.py, with a PIN).
BOOK A — MODEL BOOK (O11) is a different book. Nothing here writes to it, the brief, alerts or orders.
Spec, frozen before the record starts: claude/book_b_spec_2026-12-22.md. No real money.

Parts: O11 (engine_shadow / offense_lab, as live) · ROT = rotation (xm_lab "XM3 alone") · STK = SPY · TB = SGOV.
None of CORE / GROW / STEADY has passed a test (trials 69, 70, 72): this is a record, not a recommendation.

Rules
  * A setting confirmed on New York date D is traded at the close of the first session dated AFTER D.
  * Parts drift, and return to target at each month's last session. 5 bp per unit of one-way turnover, on the
    funds actually held (look-through), for both month-end resets and mix changes.
  * Countdown: the stock slice moves to T-bills by whole years left to the end date (STEPS).
  * Rotation is ranked at each month's LAST session and used one session later, primary funds only: a missing
    fund stops the run (no stand-ins).
  * The whole record is recomputed from prices and the settings log on every run; nav.csv is never an input.
  * Data failure is not a signal: nothing is booked and the last good record stays.

Run:  python mix_book.py             (Actions: step of the Engine Shadow workflow)
      python mix_book.py --selftest
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

VERSION = "v1.0.1"
RECORD_START = "2026-12-23"          # every mix is tracked watch-only from this close
FETCH_START = "2024-06-01"           # fixed: 200-day average, 252-session momentum and slack before the start
START_USD = 100_000.0
END_DATE = "2050-12-31"
COST_BPS = 5.0
SETTINGS = Path("data/mix_settings.json")
OUT_DIR = Path("data/mix_book")
LOG_DIR = Path("logs/mix_book")
SHADOW_STATUS = Path("data/engine_shadow/status.json")
MODEL_BOOK = Path("data/model_book.csv")
PARTS = ("O11", "ROT", "STK", "TB")
PART_WORDS = {"O11": "O11 engine", "ROT": "Rotation", "STK": "Stocks (SPY)", "TB": "T-bills (SGOV)"}
MIXES = {"O11": (100.0, 0.0, 0.0, 0.0), "CORE": (30.0, 30.0, 20.0, 20.0), "GROW": (40.0, 40.0, 20.0, 0.0),
         "STEADY": (40.0, 40.0, 0.0, 20.0), "OFF": (0.0, 0.0, 0.0, 100.0)}
MIX_WORDS = {"O11": "O11 only", "CORE": "Core", "GROW": "Grow", "STEADY": "Steady", "OFF": "Off (all T-bills)"}
FULL_SLICE = 20.0                    # the slice the countdown schedule was written for
STEPS = ((15, 15.0), (10, 10.0), (5, 8.0), (4, 6.0), (3, 4.0), (2, 2.0), (1, 0.0))   # years left -> stock slice
FUND = {"TIPS": "SCHP", "CMDTY": "PDBC", "USD": "UUP", "MF": "DBMF", "CASH": "SGOV"}  # rotation sleeve -> fund


# ── settings log and countdown (pure; shared with the panel) ───────────────

def parse_settings(text: Optional[str]) -> tuple:
    """(events, error). Only an ABSENT file (None) is 'never engaged'; blank or malformed is an error, not a reset."""
    if text is None:
        return [], None
    try:
        ev = json.loads(text)["events"]
        assert isinstance(ev, list)
        last = None
        for e in ev:
            at = datetime.fromisoformat(e["at"])
            assert at.tzinfo is not None, "time without zone"
            assert e["mix"] in MIXES, f"unknown mix {e['mix']!r}"
            assert isinstance(e["countdown"], bool), "countdown must be true/false"
            date.fromisoformat(e["end"])
            assert last is None or at >= last, "events out of order"
            last = at
        return ev, None
    except Exception as x:
        return [], f"settings log unreadable ({type(x).__name__}: {x})"


def rewritten(events: list, traded: list) -> Optional[str]:
    """The log is append-only: every change already traded must still be there, first and unchanged."""
    if events[:len(traded)] != traded:
        return ("settings log no longer matches the changes Book B already traded (deleted, edited or back-dated); "
                "restore data/mix_settings.json from its history")
    return None


def event_day(e: dict) -> date:
    import market_time as mt
    return mt.et_date(datetime.fromisoformat(e["at"]))


def active_event(events: list, d: date) -> Optional[dict]:
    """The setting in force at d's close: the last one confirmed on an EARLIER New York date."""
    hit = [e for e in events if event_day(e) < d]
    return hit[-1] if hit else None


def _years_before(end: date, k: int) -> date:
    try:
        return end.replace(year=end.year - k)
    except ValueError:                                  # 29 February
        return end.replace(year=end.year - k, day=28)


def countdown_steps(end: str = END_DATE) -> list:
    """[(first date, stock slice %)] in time order."""
    e = date.fromisoformat(end)
    return [(_years_before(e, k), s) for k, s in STEPS]


def weights_for(mix: str, countdown: bool, end: str, d: date) -> dict:
    """Part weights (sum 100) for a setting on date d."""
    w = dict(zip(PARTS, MIXES[mix]))
    if countdown and w["STK"] > 0:
        sl = FULL_SLICE
        for day, s in countdown_steps(end):
            if d >= day:
                sl = s
        keep = min(w["STK"], w["STK"] * sl / FULL_SLICE)
        w["TB"] += w["STK"] - keep
        w["STK"] = keep
    return w


def look_through(w: dict, books: dict) -> dict:
    """{fund: %} for part weights w (any scale summing to 100) given each part's own fund book (sums to 100)."""
    out: dict = {}
    for p, x in w.items():
        if x > 0:
            for f, y in books[p].items():
                if y > 0:
                    out[f] = out.get(f, 0.0) + x * y / 100.0
    return dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))


def turnover(a: dict, b: dict) -> float:
    """One-way turnover in % of the book."""
    return sum(abs(a.get(k, 0.0) - b.get(k, 0.0)) for k in set(a) | set(b)) / 2.0


# ── record ─────────────────────────────────────────────────────────────────

def is_month_end(d: date) -> bool:
    import market_time as mt
    n = d + timedelta(days=1)
    while not mt.is_trading_day(n):
        n += timedelta(days=1)
    return n.month != d.month


def simulate_mix(days, part_rets: pd.DataFrame, books_on: Callable, target_on: Callable, resets: set) -> tuple:
    """(nav from 1.0 on days[0], last part weights held). books_on(d) -> {part: fund book held INTO the next day};
    target_on(d) -> (key, part weights) decided for d's close. Day 0 buys from T-bills and pays for it."""
    v = {"O11": 0.0, "ROT": 0.0, "STK": 0.0, "TB": 1.0}
    key, navs = None, []
    for i, d in enumerate(days):
        if i:
            v = {p: v[p] * (1 + float(part_rets.at[d, p])) for p in PARTS}
        nav = sum(v.values())
        k, tgt = target_on(d)
        if k != key or d in resets:
            now = {p: v[p] / nav * 100 for p in PARTS}
            bk = books_on(d)
            nav *= 1 - turnover(look_through(now, bk), look_through(tgt, bk)) / 100.0 * COST_BPS / 1e4
            v = {p: nav * tgt[p] / 100.0 for p in PARTS}
            key = k
        navs.append(nav)
    return pd.Series(navs, index=days), {p: v[p] / navs[-1] * 100 for p in PARTS} if navs else {}


def _fund_book(b: dict) -> dict:
    out: dict = {}
    for k, w in b.items():
        s = k[2:] if k.startswith("X:") else k
        f = FUND.get(s, s) if k.startswith("X:") else s
        out[f] = out.get(f, 0.0) + float(w)
    return {f: w for f, w in out.items() if w > 0}


def tickers() -> list:
    import hedge_lab as hl
    import offense_lab as ol
    import xm_lab as xl
    return sorted(set(ol.EXTRA_TICKERS) | set(hl.all_tickers()) | {c[0] for c in xl.XM_CHAINS.values()})


def build(closes: dict, events: list, expected: Optional[date], model: Optional[pd.DataFrame] = None,
          start: str = RECORD_START, shadow: Optional[dict] = None, month_end: Callable = is_month_end,
          is_session: Optional[Callable] = None) -> dict:
    """{'status', 'nav'}; status['error'] set (and nav empty) when anything needed is missing."""
    import engine_shadow as es
    import hedge_lab as hl
    import market_time as mt
    import offense_lab as ol
    import xm_lab as xl
    is_session = is_session or mt.is_trading_day
    S = {"version": VERSION, "error": None, "warnings": [], "last_bar": None, "record_start": start,
         "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}

    def fail(msg):
        S["error"] = msg
        return {"status": S, "nav": pd.DataFrame()}

    if expected is None:
        return fail("the session calendar is unavailable")
    cut = pd.Timestamp(expected)
    closes = {t: (lambda x: x[x.index <= cut])(hl._norm(v)) for t, v in closes.items() if v is not None and len(v)}
    chains = {s: [c[0]] for s, c in xl.XM_CHAINS.items()}
    need = sorted(set(es.NEEDED) | set(ol.CREDIT_PAIR) | {"AGG", "SGOV"} | {c[0] for c in chains.values()})
    gone = [t for t in need if t not in closes or not len(closes[t])]
    if gone:
        return fail(f"no prices for {', '.join(gone)}")
    data = ol.build_data(closes)
    cal = data["cal"]
    last = cal[-1].date()
    S["last_bar"] = last.isoformat()
    if last < expected:
        return fail(f"prices end {last}, the {expected} session is missing")
    late = [t for t in need if t not in ol.CREDIT_PAIR and closes[t].index[-1] < cal[-1]]
    if late:
        return fail(f"no {last} close for {', '.join(late)}")
    credit = min(closes[t].index[-1] for t in ol.CREDIT_PAIR)
    S["credit_asof"] = credit.date().isoformat()
    if credit < cal[-1]:
        S["warnings"].append(f"credit fund prices end {credit.date()}: tonight's O11 read can still change")

    # O11: the shadow's own states, books and lag
    st = es.engine_states(data)["O11"]
    cand = ol.CANDIDATES["O11"]
    bal_on = es.balanced_fn(es.regime_by_date(model), hl.REGIME)
    w_o11 = es.weights_on_fn(st, cand, bal_on)
    if shadow and not shadow.get("error") and shadow.get("last_bar") == S["last_bar"]:
        r = next((x for x in shadow.get("reads") or [] if x.get("engine") == "O11"), None)
        if r and r.get("state") != st.iloc[-1]:
            S["warnings"].append(f"O11 reads {st.iloc[-1]} here but {r.get('state')} in the engine shadow")

    # rotation: xm_lab's own ranking, primary funds only
    xr, _ = hl.splice(closes, chains, cal)
    full, dfn, sc = xl.build_books(xr, xl.N_DECISION)
    w_rot = xl.make_weights(st, full, dfn, {}, "alone")
    d0 = pd.Timestamp(start)
    mes = sorted(full)
    first = [m for m in mes if m < min(d0, cal[-1])]
    used = [m for m in mes if first and m >= first[-1]]
    if not first:
        return fail("no month-end ranking before the record starts")
    for m in used:
        lack = [s for s in chains if s not in sc[m]]
        if lack:
            return fail(f"rotation cannot rank {', '.join(FUND.get(s, s) for s in lack)} at {m.date()}")
    # SPY's dates are the calendar: a session it lacks would silently move a month-end or the start (review m9)
    have, x = {c.date() for c in cal}, used[0].date()
    while x <= last:
        if is_session(x) and x not in have:
            if any(pd.Timestamp(x) in closes[t].index for t in need):
                return fail(f"SPY has no {x} close")
            S["warnings"].append(f"no fund has a {x} close: treated as an unscheduled market closure")
        x += timedelta(days=1)
    # every fund O11 has held since the start must exist (no stand-ins), and the ones it holds or trades next must
    # have tonight's close: the loader would otherwise carry the old price and book 0% (review M1)
    since = [c for c in cal if c >= d0]
    now_funds = {t for bkx in [ol.book_for(st.iloc[-1], cand, bal_on(cal[-1])), w_o11(cal[-1]), w_o11(cal[-2])] for t, v in bkx.items() if v > 0}
    all_funds = now_funds | {t for c in since for t, v in w_o11(c).items() if v > 0}
    gone = sorted(t for t in all_funds if t not in closes or not len(closes[t]))
    late = sorted(t for t in now_funds if t in closes and len(closes[t]) and closes[t].index[-1] < cal[-1])
    if gone or late:
        return fail(f"O11's book: no {'prices' if gone else str(last) + ' close'} for {', '.join(gone or late)}")
    # the ranking in force from the next session: this month's only when the last bar IS the month's last session
    me = mes[-1] if month_end(last) else mes[-2]
    S["parts"] = {
        "O11": {"state": st.iloc[-1], "word": es.STATE_WORDS.get(st.iloc[-1], st.iloc[-1]),
                "book_next": _fund_book(ol.book_for(st.iloc[-1], cand, bal_on(cal[-1])))},
        "ROT": {"ranked": me.date().isoformat(), "book_next": _fund_book(full[me]),
                "scores": {FUND.get(k, k): round(v * 100, 2) for k, v in sorted(sc[me].items(), key=lambda x: -x[1])}},
        "STK": {"book_next": {"SPY": 100.0}}, "TB": {"book_next": {"SGOV": 100.0}}}

    days = cal[cal >= d0]
    S["book_b"] = {"engaged": False}
    if not len(days):
        return {"status": S, "nav": pd.DataFrame()}
    rets = data["rets"].copy()
    for t in all_funds | {"SPY", "AGG"}:                          # the fund itself, never its stand-in, even inside a gap
        rets[t] = hl.ticker_returns(closes, t, cal)
    for s in xr.columns:
        rets[xl.PFX + s] = xr[s]
    pr = {}
    for p, wf in (("O11", w_o11), ("ROT", w_rot), ("STK", lambda d: {"SPY": 100.0}), ("TB", lambda d: {"X:CASH": 100.0})):
        sim = hl.simulate(days, rets, wf, None, breaker=False, cost_bps=COST_BPS)
        bad = sim.index[sim["coverage"] < 1 - 1e-9]
        if len(bad):
            return fail(f"{PART_WORDS[p]}: a held fund has no return on {bad[0].date()}")
        pr[p] = sim["nav"].pct_change().fillna(0.0)
    part_rets = pd.DataFrame(pr)
    books_on = lambda d: {"O11": _fund_book(w_o11(d)), "ROT": _fund_book(w_rot(d)), "STK": {"SPY": 100.0},
                          "TB": {"SGOV": 100.0}}
    resets = {d for i, d in enumerate(days) if (days[i + 1].month != d.month if i + 1 < len(days) else month_end(d.date()))}

    nav = {}
    for m in MIXES:
        nav[m], _w = simulate_mix(days, part_rets, books_on, lambda d, m=m: (m, dict(zip(PARTS, MIXES[m]))), resets)
    agg = hl.simulate(days, rets, lambda d: {"SPY": 60.0, "AGG": 40.0}, None, breaker=False, cost_bps=0.0)
    if (agg["coverage"] < 1 - 1e-9).any():
        return fail("60/40: a fund has no return on a session")
    nav["SPY"], nav["60/40"] = (1 + part_rets["STK"]).cumprod(), agg["nav"]
    out = pd.DataFrame({k: v / v.iloc[0] * 100 for k, v in nav.items()})
    if model is not None and len(model) and "nav" in model:
        a = model.set_index(pd.to_datetime(model["date"]))["nav"].astype(float)
        a = a[~a.index.duplicated(keep="last")].reindex(days)
        if a.notna().any():
            out["BOOK_A"] = a / a.dropna().iloc[0] * 100

    bdays = pd.DatetimeIndex([d for d in days if active_event(events, d.date())])
    if len(bdays):
        def tgt(d):
            e = active_event(events, d.date())
            w = weights_for(e["mix"], e["countdown"], e["end"], d.date())
            return tuple(w.items()), w
        nb, held = simulate_mix(bdays, part_rets, books_on, tgt, resets)
        out["BOOK_B"] = (nb * START_USD).reindex(days)
        e = active_event(events, last)
        fund = look_through(held, books_on(bdays[-1]))
        mixes = [active_event(events, d.date())["mix"] for d in bdays]        # as traded, session by session
        i = max(j for j in range(len(mixes)) if j == 0 or mixes[j] != mixes[j - 1])
        since, old = bdays[i], mixes[i - 1] if i else "OFF"
        ret = lambda s: round(float(s.loc[days[-1]] / s.loc[since] - 1) * 100, 2)
        S["book_b"] = {"engaged": True, "since": bdays[0].date().isoformat(), "value": round(float(nb.iloc[-1] * START_USD), 2),
                       "dd_pct": round(float(nb.iloc[-1] / max(1.0, nb.max()) - 1) * 100, 2),
                       "mix": e["mix"], "countdown": e["countdown"], "end": e["end"], "event_at": e["at"],
                       "traded_events": [x for x in events if event_day(x) < last],
                       "parts_held": {p: round(x, 2) for p, x in held.items()},
                       "held": {f: round(x, 2) for f, x in fund.items()},
                       "last_change": {"traded": since.date().isoformat(), "from": old, "to": e["mix"],
                                       "book_b_pct": ret(out["BOOK_B"]), "old_mix_pct": ret(out[old])}}
    S["since_start"] = {k: round(float(out[k].dropna().iloc[-1] / out[k].dropna().iloc[0] - 1) * 100, 2) for k in out}
    return {"status": S, "nav": out.round(4)}


def render_md(S: dict) -> str:
    b = S.get("book_b") or {}
    L = [f"# Book B — YOUR MIX {VERSION}", "",
         "Separate $100,000 model that only Matt changes. **Not the model book (Book A, O11).** No real money.", ""]
    if S.get("error"):
        L += [f"**DATA FAILURE — nothing booked:** {S['error']}", ""]
    L += [f"- Note: {w}" for w in S.get("warnings") or []]
    if b.get("engaged"):
        L += [f"- Setting: **{MIX_WORDS[b['mix']]}**, countdown {'ON to ' + b['end'] if b['countdown'] else 'off'}",
              f"- Value **${b['value']:,.0f}** ({b['dd_pct']:+.2f}% from its high), started {b['since']}",
              "- Holds: " + ", ".join(f"{k} {v:g}%" for k, v in b["held"].items())]
    else:
        L += ["- Not started: no mix has been engaged and traded yet."]
    if S.get("since_start"):
        L += ["", f"Watch-only returns since the {S['record_start']} close (Book B from its own start): "
              + ", ".join(f"{k} {v:+.2f}%" for k, v in S["since_start"].items())]
    return "\n".join(L) + "\n\n*Research, not personalized advice.*\n"


def _read_json(p: Path) -> Optional[dict]:
    try:
        return json.loads(p.read_text())
    except Exception:
        return None


def save(res: dict, expected: Optional[date], out_dir: Path = OUT_DIR, log_dir: Path = LOG_DIR) -> str:
    """'saved', 'kept' (a failed re-run of a session already booked: nothing touched) or 'failed' (last good record
    kept, the error written beside it)."""
    S, prev = res["status"], _read_json(out_dir / "status.json")
    good = prev and not prev.get("error")
    if S["error"] and not S.get("settings_error") and good and expected and prev.get("last_bar") == expected.isoformat():
        return "kept"
    if (good and not S["error"] and expected and prev.get("last_bar") == expected.isoformat()
            and (S.get("credit_asof") or "") < (prev.get("credit_asof") or "")
            and (prev.get("book_b") or {}).get("event_at") == (S.get("book_b") or {}).get("event_at")):
        return "kept"
    out_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    if S["error"]:
        keep = dict(prev or {})
        keep.update({"error": S["error"], "error_at": S["generated_at"], "version": VERSION})
        (out_dir / "status.json").write_text(json.dumps(keep, indent=2, allow_nan=False))
        (log_dir / "latest.md").write_text(render_md({**keep, "warnings": []}))
        return "failed"
    (out_dir / "status.json").write_text(json.dumps(S, indent=2, allow_nan=False))
    if len(res["nav"]):
        res["nav"].to_csv(out_dir / "nav.csv", index_label="date")
    (log_dir / "latest.md").write_text(render_md(S))
    return "saved"


def main() -> int:
    import engine_shadow as es
    import hedge_lab as hl
    expected = es.expected_session()
    events, err = parse_settings(SETTINGS.read_text() if SETTINGS.exists() else None)
    prev = _read_json(OUT_DIR / "status.json") or {}
    err = err or rewritten(events, (prev.get("book_b") or {}).get("traded_events") or [])
    if err:
        res = {"status": {"error": err, "settings_error": True, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
               "nav": pd.DataFrame()}
    else:
        closes = hl.yf_fetch(tickers(), start=FETCH_START)
        model = pd.read_csv(MODEL_BOOK) if MODEL_BOOK.exists() else None
        res = build(closes, events, expected, model, shadow=_read_json(SHADOW_STATUS))
    how = save(res, expected, OUT_DIR, LOG_DIR)
    print(f"[mix_book] {VERSION} {how}: {json.dumps(res['status'], default=str)[:1500]}")
    return 1 if how == "failed" else 0


# ── selftest ────────────────────────────────────────────────────────────────

def selftest() -> dict:
    import tempfile
    import numpy as np
    import engine_shadow as es
    import hedge_lab as hl
    import offense_lab as ol
    import xm_lab as xl
    f: list = []

    def ck(ok, msg):
        if not ok:
            f.append(msg)

    # weights and countdown: literal expectations
    ck(all(abs(sum(m) - 100) < 1e-9 for m in MIXES.values()), "every mix sums to 100")
    W = lambda m, c, y, mo=6, dd=1: tuple(weights_for(m, c, END_DATE, date(y, mo, dd)).values())
    ck(W("CORE", True, 2027) == (30, 30, 20, 20) and W("CORE", True, 2035, 12, 30) == (30, 30, 20, 20),
       "countdown: nothing moves before 15 years are left")
    want = {(2035, 12, 31): 15, (2040, 12, 30): 15, (2040, 12, 31): 10, (2045, 12, 31): 8, (2046, 12, 31): 6,
            (2047, 12, 31): 4, (2048, 12, 31): 2, (2049, 12, 30): 2, (2049, 12, 31): 0, (2055, 1, 1): 0}
    for k, s in want.items():
        ck(W("CORE", True, *k) == (30, 30, s, 40 - s), f"countdown Core at {k}: {W('CORE', True, *k)}")
        ck(W("GROW", True, *k) == (40, 40, s, 20 - s), f"countdown Grow at {k}")
        ck(W("CORE", False, *k) == (30, 30, 20, 20), "countdown off never moves the mix")
        for m in ("O11", "STEADY", "OFF"):
            ck(W(m, True, *k) == MIXES[m], f"countdown does not touch {m}")
    ck(look_through({"O11": 50, "ROT": 0, "STK": 25, "TB": 25}, {"O11": {"SPY": 50, "QQQ": 50}, "ROT": {}, "STK": {"SPY": 100},
                    "TB": {"SGOV": 100}}) == {"SPY": 50, "QQQ": 25, "SGOV": 25}, "look-through adds the same fund across parts")
    ck(turnover({"A": 100}, {"A": 40, "B": 60}) == 60, "one-way turnover")

    # settings log
    E = lambda at, mix="CORE", cd=False: {"at": at, "mix": mix, "countdown": cd, "end": END_DATE, "reason": ""}
    ck(parse_settings(None) == ([], None), "no file = never engaged")
    ck(MIXES == {"O11": (100, 0, 0, 0), "CORE": (30, 30, 20, 20), "GROW": (40, 40, 20, 0), "STEADY": (40, 40, 0, 20), "OFF": (0, 0, 0, 100)}
       and RECORD_START == "2026-12-23" and END_DATE == "2050-12-31", "the frozen spec")
    ck(_fund_book({"X:SPY": 10, "X:QQQ": 10, "X:IWM": 10, "X:EFA": 10, "X:EEM": 10, "X:TLT": 10, "X:IEF": 10, "X:TIPS": 1, "X:GLD": 10,
                   "X:CMDTY": 2, "X:USD": 3, "X:MF": 4, "X:CASH": 5}) == {"SPY": 10, "QQQ": 10, "IWM": 10, "EFA": 10, "EEM": 10, "TLT": 10,
                   "IEF": 10, "SCHP": 1, "GLD": 10, "PDBC": 2, "UUP": 3, "DBMF": 4, "SGOV": 5}, "rotation sleeve -> fund")
    ck(all(FUND.get(s, s) == c[0] for s, c in xl.XM_CHAINS.items()), "the fund shown is the fund priced")
    e1, e2 = E("2026-12-23T10:00:00+00:00"), E("2026-12-24T10:00:00+00:00", "OFF")
    ck(not rewritten([e1, e2], [e1]) and not rewritten([], []) and rewritten([], [e1]) and rewritten([e2], [e1])
       and rewritten([{**e1, "mix": "GROW"}, e2], [e1]), "a traded change can never leave the log")
    for bad in ("", "  ", "{", "[]", json.dumps({"events": [E("2026-12-23T10:00:00")]}), json.dumps({"events": [E("2026-12-23T10:00:00+00:00", "X")]}),
                json.dumps({"events": [E("2026-12-24T10:00:00+00:00"), E("2026-12-23T10:00:00+00:00")]}),
                json.dumps({"events": [{**E("2026-12-23T10:00:00+00:00"), "countdown": "yes"}]})):
        ck(parse_settings(bad)[1], f"malformed settings must be an error: {bad[:60]}")
    # 9:30 PM ET on 12-22 is 02:30 UTC on 12-23: it belongs to 12-22 and trades 12-23
    ev = [E("2026-12-23T02:30:00+00:00")]
    ck(active_event(ev, date(2026, 12, 22)) is None and active_event(ev, date(2026, 12, 23)) is ev[0],
       "a change trades on the first session after its New York date")
    ck(active_event([E("2026-12-23T15:00:00+00:00")], date(2026, 12, 23)) is None, "a change is never booked the day it is made")
    ck(is_month_end(date(2026, 12, 31)) and not is_month_end(date(2026, 12, 30)) and is_month_end(date(2026, 10, 30))
       and is_month_end(date(2027, 5, 28)), "month's last session (31 May 2027 is a holiday)")

    # accounting on hand-made returns
    dd = pd.DatetimeIndex(["2027-01-28", "2027-01-29", "2027-02-01"])
    pr = pd.DataFrame({"O11": [0, .10, 0], "ROT": [0, 0, 0], "STK": [0, 0, .10], "TB": [0, 0, 0]}, index=dd, dtype=float)
    bk = lambda d: {"O11": {"QQQ": 100.0}, "ROT": {"GLD": 100.0}, "STK": {"SPY": 100.0}, "TB": {"SGOV": 100.0}}
    n, h = simulate_mix(dd, pr, bk, lambda d: ("x", {"O11": 50.0, "ROT": 0.0, "STK": 50.0, "TB": 0.0}), {dd[1]})
    a = 1 - 5e-4
    b = a * 1.05 * (1 - (.55 / 1.05 - .5) * 5e-4)
    ck(np.allclose(n, [a, b, b * 1.05]), f"hand-computed NAV: {list(n)} vs {[a, b, b * 1.05]}")
    ck(abs(h["STK"] - 100 * .55 / 1.05) < 1e-9, "parts drift between resets")

    # full build on synthetic prices
    closes = xl._fixture()
    cal = hl._norm(closes["SPY"]).index
    rng = np.random.default_rng(5)
    for t in tickers():
        if t not in closes and not t.startswith("^"):
            closes[t] = pd.Series(100 * np.exp(np.cumsum(rng.normal(2e-4, .008, len(cal)))), index=cal)
    start, last = cal[-160].date().isoformat(), cal[-1].date()
    me = lambda d: (pd.Timestamp(d) + pd.offsets.BDay(1)).month != d.month
    at = lambda i: f"{cal[i].date()}T15:00:00+00:00"
    evs = [E(at(-120), "CORE", True), E(at(-60), "STEADY")]
    wk = lambda d: d.weekday() < 5
    B = lambda c=closes, e=evs, x=last, **k: build(c, e, x, None, **{"start": start, "month_end": me, "is_session": wk, **k})
    r = B()
    S, nav = r["status"], r["nav"]
    ck(not S["error"], f"clean build: {S['error']}")
    if not S["error"]:
        ck(nav.index[0] == pd.Timestamp(start) and np.allclose(nav.iloc[0][list(MIXES)], 100), "mixes start at 100")
        ck(nav["BOOK_B"].first_valid_index() == cal[-119], "Book B starts the session after it is engaged")
        ck(99_900 < nav["BOOK_B"].dropna().iloc[0] < 100_000, "Book B pays for its first purchase from $100,000")
        ck(S["book_b"]["mix"] == "STEADY" and S["book_b"]["last_change"]["traded"] == cal[-59].date().isoformat(), "last change")
        # O11-only equals the engine shadow's own O11 line
        sh = es.build({**closes}, None, last, "T", start=start)["nav"]["O11"]
        ck(np.allclose(nav["O11"], sh, atol=2e-4), "the O11 mix must equal the engine shadow's O11 line")
        # while on CORE, Book B moves exactly with the CORE line; after, with STEADY (after its own purchase)
        g = lambda s, i, j: s.loc[cal[j]] / s.loc[cal[i]]
        me_after = [d for d in cal[-119:-60] if me(d.date())]
        i0 = cal.get_loc(me_after[0])
        ck(abs(g(nav["BOOK_B"], i0, -60) / g(nav["CORE"], i0, -60) - 1) < 2e-6, "Book B must follow the engaged mix")
        me2 = [d for d in cal[-58:-1] if me(d.date())]
        ck(abs(g(nav["BOOK_B"], cal.get_loc(me2[0]), -1) / g(nav["STEADY"], cal.get_loc(me2[0]), -1) - 1) < 2e-6, "and the new mix after a change")
        # rotation: independently ranked at the last completed month-end
        mes = [d for d in cal if me(d.date())]
        m = mes[-1]
        tot = {}
        for s, c in xl.XM_CHAINS.items():
            px = hl._norm(closes[c[0]]).loc[:m]
            tot[FUND.get(s, s)] = float(np.mean([px.iloc[-1] / px.iloc[-1 - L] - 1 for L in (21, 63, 126, 252)]))
        top = [k for k, v in sorted(tot.items(), key=lambda x: -x[1]) if k != "SGOV" and v > tot["SGOV"]][:3]
        exp = {k: 100 / 3 for k in top}
        if len(top) < 3:
            exp["SGOV"] = 100 / 3 * (3 - len(top))
        got = S["parts"]["ROT"]
        ck(got["ranked"] == m.date().isoformat() and set(got["book_next"]) == set(exp)
           and all(abs(got["book_next"][k] - exp[k]) < 1e-6 for k in exp), f"rotation {got['ranked']} {got['book_next']} vs {m.date()} {exp}")
        ck(not me(last), "fixture must end mid-month (or the partial-month check is vacuous)")
        # rotation NAV rebuilt from scratch: rank at each month end, hold from the NEXT close, 5 bp per unit
        px = {s: hl._norm(closes[c[0]]).reindex(cal) for s, c in xl.XM_CHAINS.items()}

        def rk(d):
            i = cal.get_loc(d)
            sc_ = {s: float(np.mean([p.iloc[i] / p.iloc[i - L] - 1 for L in (21, 63, 126, 252)])) for s, p in px.items()}
            t3 = [s for s in sorted(sc_, key=sc_.get, reverse=True) if s != "CASH" and sc_[s] > sc_["CASH"]][:3]
            w_ = {s: 1 / 3 for s in t3}
            w_["CASH"] = 1 - len(t3) / 3
            return w_
        rn, hw, rows = 1.0, None, []
        for d in nav.index:
            i = cal.get_loc(d)
            if hw is not None:
                rn *= 1 + sum(w_ * (px[s].iloc[i] / px[s].iloc[i - 1] - 1) for s, w_ in hw.items())
            nw = rk([m_ for m_ in mes if m_ < d][-1])
            if hw is not None:
                rn *= 1 - sum(abs(nw.get(s, 0) - hw.get(s, 0)) for s in set(nw) | set(hw)) / 2 * 5e-4
            hw = nw
            rows.append(rn)
        rot = pd.Series(rows, index=nav.index)
        was = MIXES["OFF"]
        try:
            MIXES["OFF"] = (0.0, 100.0, 0.0, 0.0)
            got_ = B()["nav"]["OFF"] / 100
        finally:
            MIXES["OFF"] = was
        ck(np.allclose(got_ / got_.iloc[0], rot, atol=2e-5), f"rotation NAV: {got_.iloc[-1]:.5f} vs {rot.iloc[-1]:.5f}")
        ck(len({tuple(sorted(rk(m_))) for m_ in mes[-8:]}) > 1, "fixture: the rotation must change funds")
        # a last bar that IS a month end uses that night's ranking
        em = B(month_end=lambda d: d == last or me(d))["status"]["parts"]["ROT"]
        ck(em["ranked"] == last.isoformat(), "after a month's last close the new ranking is next")
        # drawdown and last change, by hand
        bb_ = nav["BOOK_B"].dropna()
        ck(abs(S["book_b"]["dd_pct"] - (bb_.iloc[-1] / max(100_000, bb_.max()) - 1) * 100) < .02, "drawdown from the high")
        lc = S["book_b"]["last_change"]
        ck(lc["from"] == "CORE" and abs(lc["old_mix_pct"] - (g(nav["CORE"], -59, -1) - 1) * 100) < .01, "the mix you left")
        one = lambda *m_: B(e=[{**E(at(-60), x_), "at": f"{cal[-60].date()}T{15 + j}:00:00+00:00"} for j, x_ in enumerate(m_)])["status"]["book_b"]["last_change"]
        ck(one("GROW", "STEADY")["from"] == "OFF", "a mix that never traded is not what you left")
        ck(B(e=evs[:1] + [E(at(-60), "CORE", False)])["status"]["book_b"]["last_change"]["from"] == "OFF", "a countdown-only change is not a mix change")
        ck(S["book_b"]["traded_events"] == evs, "traded changes are recorded")
        # look-ahead: changing the last 20 sessions leaves every earlier row identical
        c2 = {t: v.copy() for t, v in closes.items()}
        k = np.linspace(1.05, 1.4, 20)
        for t in c2:
            v = c2[t]
            v.iloc[-20:] = v.iloc[-20:].to_numpy() * k
        ck(B(c2)["nav"].iloc[:-20].equals(nav.iloc[:-20]) and not B(c2)["nav"].equals(nav), "no earlier row may depend on later prices")
        # a later change never rewrites the past
        r3 = B(e=evs + [E(at(-10), "GROW")])["nav"]["BOOK_B"]
        ck(r3.iloc[:-9].equals(nav["BOOK_B"].iloc[:-9]) and not r3.equals(nav["BOOK_B"]), "a new change must not rewrite earlier rows")
        ck(B(e=[E(at(-1))])["status"]["book_b"] == {"engaged": False}, "engaged today = not traded yet")
        # failures
        for t in ("UUP", "SCHP", "SPY", "VWEHX", "AGG"):
            ck(t in (B({k: v for k, v in closes.items() if k != t})["status"]["error"] or ""), f"missing {t} must stop the run")
        c4 = dict(closes); c4["PDBC"] = closes["PDBC"].iloc[:-1]
        ck("PDBC" in (B(c4)["status"]["error"] or ""), "a fund without the session's close must stop the run")
        c5 = dict(closes); v = closes["GLD"].copy(); v.iloc[-205:-200] = np.nan; c5["GLD"] = v
        ck("GLD" in (B(c5)["status"]["error"] or ""), "a gap longer than 3 sessions in the ranking window must stop the run")
        ck("missing" in (B(x=last + timedelta(days=3))["status"]["error"] or ""), "a short feed must stop the run")
        c7 = {t: (v.drop(cal[-30]) if t == "SPY" else v) for t, v in closes.items()}
        ck("SPY has no" in (B(c7)["status"]["error"] or ""), "a session missing from SPY must stop the run")
        shut = B({t: v.drop(cal[-30]) for t, v in closes.items()})["status"]
        ck(not shut["error"] and any("closure" in w for w in shut["warnings"]), "an unscheduled closure is noted, not a failure")
        c8 = {t: (v.drop(cal[-34:-28]) if t == "AGG" else v) for t, v in closes.items()}
        ck("no return" in (B(c8)["status"]["error"] or ""), "a hole in a held fund must stop the run")
        c9 = {t: (v.iloc[:-1] if t in ol.CREDIT_PAIR else v) for t, v in closes.items()}
        ck(any("credit" in w for w in B(c9)["status"]["warnings"]), "late credit prices are flagged")
        # O11 in Balanced: its other funds must be present and current (review M1)
        os_ = es.engine_states
        try:
            es.engine_states = lambda d: {**os_(d), "O11": pd.Series("BAL", index=d["cal"])}
            ck(not B()["status"]["error"], f"Balanced builds: {B()['status']['error']}")
            hole = {t: (v.drop(cal[-34:-28]) if t == "VGT" else v) for t, v in closes.items()}
            ck("O11 engine: a held fund has no return" in (B(hole)["status"]["error"] or ""), "a hole in a fund O11 holds must stop the run")
            for t in ("VGT", "KMLM", "USFR"):
                ck(t in (B({k: (v.iloc[:-1] if k == t else v) for k, v in closes.items()})["status"]["error"] or ""), f"late {t} in Balanced stops the run")
                ck(t in (B({k: v for k, v in closes.items() if k != t})["status"]["error"] or ""), f"missing {t} in Balanced stops the run")
        finally:
            es.engine_states = os_
        c6 = {t: pd.concat([v, pd.Series([v.iloc[-1] * .5], index=[v.index[-1] + pd.offsets.BDay(1)])]) for t, v in closes.items()}
        ck(B(c6)["nav"].equals(nav), "a bar after the expected session is ignored")
        wrong = "OFF" if S["parts"]["O11"]["state"] != "OFF" else "DEF"
        ck(any("engine shadow" in w for w in B(shadow={"last_bar": last.isoformat(), "reads": [{"engine": "O11", "state": wrong}]})
               ["status"]["warnings"]), "a different O11 read is flagged")
        pre = build(closes, [], last, None, start=(last + timedelta(days=9)).isoformat(), month_end=me, is_session=wk)
        ck(not pre["status"]["error"] and not len(pre["nav"]) and pre["status"]["parts"]["ROT"]["book_next"], "before the start: reads only")
        # saving
        with tempfile.TemporaryDirectory() as td:
            o, l = Path(td) / "o", Path(td) / "l"
            badr = {"status": {**B(x=last + timedelta(days=3))["status"]}, "nav": pd.DataFrame()}
            ck(save(r, last, o, l) == "saved" and _read_json(o / "status.json")["book_b"]["engaged"], "saved")
            n0 = (o / "nav.csv").read_text()
            s0 = (o / "status.json").read_text()
            ck(save(badr, last, o, l) == "kept" and (o / "status.json").read_text() == s0, "a failed re-run keeps the booked session")
            ck(save(badr, last + timedelta(days=3), o, l) == "failed", "a failed new session is reported")
            j = _read_json(o / "status.json")
            ck(j["error"] and j["book_b"]["engaged"] and j["last_bar"] == last.isoformat() and (o / "nav.csv").read_text() == n0,
               "the last good record stays under the error")
            old = {**r, "status": {**r["status"], "credit_asof": "2000-01-01"}}
            ck(r["status"]["credit_asof"] == last.isoformat(), "the credit date is recorded")
            save(r, last, o, l)
            ck(save(old, last, o, l) == "kept" and save(r, last, o, l) == "saved", "credit prices going backwards keep the booked session")
            sb_ = {"status": {"error": "log", "settings_error": True, "generated_at": "x"}, "nav": pd.DataFrame()}
            save(r, last, o, l)
            ck(save(sb_, last, o, l) == "failed", "a damaged settings log is reported even when the session is booked")
            # main(): exit codes and the settings guard, with every path redirected
            G = globals()
            keep_ = {k: G[k] for k in ("SETTINGS", "OUT_DIR", "LOG_DIR", "MODEL_BOOK", "SHADOW_STATUS", "RECORD_START", "build")}
            of, ox = hl.yf_fetch, es.expected_session
            try:
                G.update(SETTINGS=Path(td) / "s.json", OUT_DIR=Path(td) / "m", LOG_DIR=Path(td) / "ml", MODEL_BOOK=Path(td) / "no",
                         SHADOW_STATUS=Path(td) / "no")
                b0 = keep_["build"]
                G["build"] = lambda *a_, **k_: b0(*a_, **{**k_, "start": start, "month_end": me, "is_session": wk})
                hl.yf_fetch, es.expected_session = (lambda *a_, **k_: closes), (lambda: last)
                (Path(td) / "s.json").write_text(json.dumps({"events": evs}))
                import contextlib
                import io
                with contextlib.redirect_stdout(io.StringIO()):
                    rc0 = main()
                    good0 = _read_json(Path(td) / "m/status.json")
                    (Path(td) / "s.json").unlink()
                    rc1 = main()
                    gone_ = _read_json(Path(td) / "m/status.json")
                    (Path(td) / "s.json").write_text("{")
                    rc2 = main()
                    (Path(td) / "s.json").write_text(json.dumps({"events": evs}))
                    es.expected_session = lambda: last + timedelta(days=3)
                    rc3 = main()
                ck((rc0, rc1, rc2, rc3) == (0, 1, 1, 1) and good0["book_b"]["engaged"] and gone_["error"] and gone_["book_b"]["engaged"],
                   f"exit codes {(rc0, rc1, rc2, rc3)}")
            finally:
                G.update(keep_)
                hl.yf_fetch, es.expected_session = of, ox
            ck(save(r, last, o, l) == "saved" and not _read_json(o / "status.json")["error"], "the next good run clears the error")
    ck("Not the model book" in render_md(S), "the report says which book it is")
    return {"ok": not f, "failures": f}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r_ = selftest()
        print(json.dumps(r_, indent=1))
        sys.exit(0 if r_["ok"] else 1)
    sys.exit(main())
