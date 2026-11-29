"""
engine_layer.py  (v1.2 — 2026-11-29)
────────────────────────────────────
The model book's switching layer: engine O11, adopted by Matt on 2026-11-13
("option 2") as an explicit, recorded exception to the offense-lab bar. O11
missed only 2005–15 (5.29% vs SPY 7.06%/yr); it beat SPY over 2000–2026
(9.51% vs 8.20%) with a −19.3% max drawdown, robust in 7 of 8 nearby settings.
See claude/offense_engine.md. It is still judged on its forward record.

WHAT IT DECIDES
  OFFENSE   50% QQQ / 50% SPY            while SPY and QQQ are above their 200-day
  BALANCED  the fixed C3 book (transition_ambiguous, ungated) when mixed, and after a fast exit
  DEFENSE   60% SGOV / 20% GLD / 20% TLT  while SPY is below its 200-day
  Fast out: QQQ below its 50-day for 2 closes AND credit (VWEHX/VFITX below its
  50-day for 2 closes) confirms, OR the Offense book −8% from its high since
  entry. Slow back in: SPY and QQQ above their 200-day and QQQ above its 50-day
  (2 closes each), and 20 sessions after a fast exit.

  The state machine is offense_lab.states_fast itself (no copy to drift).
  Timing as tested: the state seen at a session's close is traded the next
  session, so the weights booked on day d use the state of the session BEFORE d.

v1.2 (2026-11-29): states() is the lab's rule exactly (a 1-3 day credit gap carries the last ratio).
  read() reports the credit funds' as-of date and, when a NAV has not posted, recomputes with credit
  unknown: if the state differs, today's read is PROVISIONAL and the brief must not order a switch on it.
v1.1 (2026-11-29, trial 51 FAIL, Matt approved): BALANCED is the FIXED C3 book O11 was validated
  with (`transition_ambiguous`, ungated). Letting the regime classifier rotate it added nothing in the
  2005–26 replay (claude/rc_replay_plan_2026-11-28.md). The regime read stays on the dashboards as
  context. BALANCED_FIXED = False restores the rotation (rollback switch).
v1.0.1 (2026-11-21, N77): "since" is the first close of the current state (it
  showed the last close of the previous state, one session early).
DATA
  Needs ~3 years of SPY, QQQ, VWEHX, VFITX closes (the state is path-dependent:
  the Offense high and the cooldown carry). Missing credit falls back to the
  plain 50-day exit (never holds Offense on a gap). Missing SPY or QQQ = no
  state: the caller keeps yesterday's state and says so (a gap is not a signal).
"""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

import offense_lab as ol

VERSION = "v1.2"
BALANCED_FIXED = True                    # trial 51 FAIL (2026-11-29): Balanced = the validated fixed book
BALANCED_KEY = "transition_ambiguous"    # hedge_lab.REGIME, the C3 book every O11 lab held
ENGINE = "O11"
TICKERS = ("SPY", "QQQ", *ol.CREDIT_PAIR)
HISTORY = "5y"
WORDS = {"OFF": "OFFENSE", "BAL": "BALANCED", "DEF": "DEFENSE", "OUT": "FAST-EXIT (Balanced)"}


def _close(x) -> pd.Series:
    if x is None:
        return pd.Series(dtype=float)
    if isinstance(x, pd.DataFrame):
        x = x["Close"] if "Close" in x else x.iloc[:, 0]
    s = pd.Series(x).dropna().astype(float)
    idx = pd.to_datetime(s.index)
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_localize(None)
    s.index = idx.normalize()
    return s[~s.index.duplicated(keep="last")].sort_index()


def states(prices: dict, credit_tail: str = "carry") -> Optional[pd.Series]:
    """O11 state per session (value at d uses closes <= d). None if SPY/QQQ are missing.
    credit_tail="carry" is the lab's rule exactly (a 1-3 day credit gap carries the last ratio).
    "unknown" blanks the credit after the funds' last common NAV; read() uses it only to tell
    whether today's state depends on a NAV that has not posted (PROVISIONAL)."""
    spy, qqq = _close(prices.get("SPY")), _close(prices.get("QQQ"))
    if len(spy) < ol.MA + 5 or len(qqq) < ol.MA + 5:
        return None
    cal = spy.index
    lv = pd.DataFrame({"SPY": spy, "QQQ": qqq.reindex(cal).ffill(limit=3)}, index=cal)
    a, b = (_close(prices.get(t)) for t in ol.CREDIT_PAIR)
    lv["CREDIT"] = (a / b).reindex(cal).ffill(limit=3) if len(a) and len(b) else np.nan
    if credit_tail == "unknown":
        last_c = credit_asof(prices)
        if last_c is not None:
            lv.loc[lv.index > last_c, "CREDIT"] = np.nan
    rets = lv[["SPY", "QQQ"]].pct_change()
    cand = ol.CANDIDATES[ENGINE]
    return ol.states_fast(lv, rets, ol.MA, credit=bool(cand.get("credit")))


def credit_asof(prices: dict) -> Optional[pd.Timestamp]:
    """Last session on which BOTH credit funds have a close (None if either is missing)."""
    a, b = (_close(prices.get(t)) for t in ol.CREDIT_PAIR)
    if not len(a) or not len(b):
        return None
    common = a.index.intersection(b.index)
    return common[-1] if len(common) else None


def credit_ok(prices: dict) -> bool:
    return all(len(_close(prices.get(t))) > ol.CREDIT_SMA for t in ol.CREDIT_PAIR)


def state_for(st: Optional[pd.Series], d) -> Optional[str]:
    """The state that sets the weights booked on session d: the last state strictly before d."""
    if st is None or st.empty:
        return None
    prior = st[st.index < pd.Timestamp(d).normalize()]
    return str(prior.iloc[-1]) if len(prior) else None


def balanced_book(regime_key: Optional[str] = None, gated: Optional[dict] = None) -> dict:
    """The BALANCED book. Fixed C3 (ungated, as validated) while BALANCED_FIXED; otherwise the regime's
    book: `gated` (the caller's gated targets) when given, else the ungated targets of `regime_key`."""
    import regime_classifier as rc
    if BALANCED_FIXED:
        return {k: float(v) for k, v in rc.target_weights(BALANCED_KEY, gate=False).items()}
    if gated:
        return {k: float(v) for k, v in gated.items()}
    key = regime_key if regime_key in rc.REGIMES else "neutral"
    return {k: float(v) for k, v in rc.target_weights(key, gate=False).items()}


def overlay(state: Optional[str], balanced: dict) -> dict:
    """The book for a state. BALANCED / FAST-EXIT / unknown -> the Balanced book passed in."""
    if state == "OFF":
        return dict(ol.OFFENSE_1X)
    if state == "DEF":
        return dict(ol.DEFENSE)
    return dict(balanced)


def run_start(st: Optional[pd.Series]) -> Optional[str]:
    """First close of the current state's run (N77). None when the whole history is one state."""
    if st is None or st.empty:
        return None
    other = st.index[st != st.iloc[-1]]
    if not len(other):
        return None
    return pd.Timestamp(st.index[st.index > other[-1]][0]).date().isoformat()


def read(st: Optional[pd.Series], prices: Optional[dict] = None) -> dict:
    """Today's read for the brief and alerts: state at the last close, since when, switch today."""
    if st is None or st.empty:
        return {"available": False, "engine": ENGINE,
                "conclusion": f"Engine {ENGINE} unavailable: SPY/QQQ history missing — yesterday's state is held."}
    now, prev = str(st.iloc[-1]), str(st.iloc[-2]) if len(st) > 1 else str(st.iloc[-1])
    out = {"available": True, "engine": ENGINE, "version": VERSION, "state": now, "word": WORDS.get(now, now),
           "asof": st.index[-1].date().isoformat(), "previous": prev, "switched": now != prev,
           "since": run_start(st),
           "credit_data": credit_ok(prices or {}) if prices is not None else None}
    ca = credit_asof(prices) if prices is not None else None
    out["credit_asof"] = ca.date().isoformat() if ca is not None else None
    out["credit_stale"] = bool(ca is not None and ca < st.index[-1])
    if out["switched"]:
        out["conclusion"] = (f"Engine {ENGINE} SWITCHED {WORDS.get(prev, prev)} → {WORDS.get(now, now)} at the "
                             f"{out['asof']} close: the model book moves at the next session.")
    else:
        out["conclusion"] = f"Engine {ENGINE}: {WORDS.get(now, now)}" + (f" since {out['since']}" if out["since"] else "") + "."
    # v1.2: does today's state depend on a credit NAV that has not posted? Compare the lab's carried
    # ratio with credit treated as unknown; if they differ, today's state is PROVISIONAL.
    out["credit_provisional"] = False
    out["credit_sessions_behind"] = int((st.index > ca).sum()) if ca is not None else None
    alt_now, alt_prev = None, None
    if out["credit_stale"]:
        try:
            alt = states(prices, credit_tail="unknown")
            if alt is not None and len(alt) > 1 and alt.index[-1] == st.index[-1]:
                alt_now, alt_prev = str(alt.iloc[-1]), str(alt.iloc[-2])
        except Exception:
            alt_now = None
        # provisional when today's state (traded next session) depends on the late NAV, or when the
        # recompute failed (fail safe). Also flag a booked row: today's row uses yesterday's state.
        out["credit_provisional"] = alt_now is None or alt_now != now
        out["credit_booked_provisional"] = alt_prev is None or alt_prev != prev
    note = None
    if out["credit_data"] is False:
        note = "Credit funds missing: the 50-day exit runs without credit confirmation today."
    elif out["credit_provisional"] and alt_now is None:
        note = (f"PROVISIONAL (to be safe): the credit funds' last NAV is {out['credit_asof']}, behind the "
                f"{out['asof']} close, and the check of whether today's state depends on it failed. Do not act on "
                "it: the next run, with the NAVs posted, settles it.")
    elif out["credit_provisional"]:
        note = (f"PROVISIONAL: the credit funds' last NAV is {out['credit_asof']}, behind the {out['asof']} close, "
                f"and today's state depends on it ({WORDS.get(now, now)} with the last ratio carried, the lab's rule; "
                f"{WORDS.get(alt_now, alt_now or 'unknown')} without it). Do not act on it: the next run, with the "
                "NAVs posted, settles it.")
    elif out["credit_stale"] and (out["credit_sessions_behind"] or 0) > 3:
        note = (f"Credit funds' last NAV is {out['credit_asof']}, {out['credit_sessions_behind']} sessions behind the "
                f"{out['asof']} close: past the lab's 3-day fill credit is unknown, so the 50-day exit runs without "
                "credit confirmation (today's state does not depend on it).")
    elif out["credit_stale"]:
        note = (f"Credit funds' last NAV is {out['credit_asof']}, behind the {out['asof']} close: the last ratio is "
                "carried (the lab's rule); today's state does not depend on it.")
    if note and out.get("credit_booked_provisional") and not out["credit_provisional"]:
        note += (" Today's booked row uses yesterday's state, which did rest on the late NAV: it is booked on the "
                 "lab's carried value and is not restated later.")
    out["credit_note"] = note
    if note:
        out["conclusion"] += " " + note
    return out


# ── selftest ────────────────────────────────────────────────────────────────

def selftest() -> dict:
    f = []
    closes = ol._synthetic(n=1500)
    data = ol.build_data(closes)
    lab = ol.states("fast", data["levels"], ol.MA, rets=data["rets"], credit=True)
    st = states(closes)
    if st is None:
        f.append("states() returned None on complete data")
    else:
        common = st.index.intersection(lab.index)
        if not st.reindex(common).equals(lab.reindex(common)):
            f.append("engine_layer states must equal offense_lab O11 states")
        chg = [i for i in range(1, len(st)) if st.iloc[i] != st.iloc[i - 1]]
        if not chg:
            f.append("synthetic history produced no switch")
        else:
            i = chg[0]
            if state_for(st, st.index[i]) != st.iloc[i - 1] or state_for(st, st.index[i + 1]) != st.iloc[i]:
                f.append("weights on day d must use the state of the session before d (one-session lag)")
        r = read(st, closes)
        if not r["available"] or r["state"] != st.iloc[-1]:
            f.append("read(): today's state")
    bal = {"VGT": 50.0, "SGOV": 50.0}
    if overlay("OFF", bal) != ol.OFFENSE_1X or overlay("DEF", bal) != ol.DEFENSE or overlay("OUT", bal) != bal \
            or overlay("BAL", bal) != bal or overlay(None, bal) != bal:
        f.append("overlay mapping")
    if states({k: v for k, v in closes.items() if k != "QQQ"}) is not None:
        f.append("missing QQQ must give no state")
    no_credit = {k: v for k, v in closes.items() if k not in ol.CREDIT_PAIR}
    s2 = states(no_credit)
    lab_plain = ol.states("fast", data["levels"].drop(columns=["CREDIT"]), ol.MA, rets=data["rets"], credit=True)
    if s2 is None or not s2.equals(lab_plain.reindex(s2.index)):
        f.append("missing credit must fall back to the plain 50-day exit")
    if read(s2, no_credit)["credit_data"] is not False or "Credit funds missing" not in read(s2, no_credit)["conclusion"]:
        f.append("missing credit must be said")
    if read(None)["available"]:
        f.append("no state: read() must say unavailable")
    # N77: "since" = first close of the current run
    ix = pd.bdate_range("2026-11-16", periods=5)
    run = pd.Series(["OUT", "OUT", "OUT", "OUT", "DEF"], index=ix)
    if run_start(run) != "2026-11-20" or read(run)["since"] != "2026-11-20" or not read(run)["switched"]:
        f.append("N77: since must be the switch close (2026-11-20), not the day before")
    if run_start(pd.Series(["DEF"] * 3, index=ix[:3])) is not None:
        f.append("N77: a single-state history has no run start")
    if run_start(pd.Series(["DEF", "OUT", "OUT"], index=ix[:3])) != "2026-11-17":
        f.append("N77: run start after an earlier switch")
    # trial 51 (2026-11-29): the Balanced book is the fixed, ungated C3 book; the switch restores rotation
    import regime_classifier as rc
    c3 = {k: float(v) for k, v in rc.target_weights("transition_ambiguous", gate=False).items()}
    gk = {k: float(v) for k, v in rc.target_weights("goldilocks", gate=False).items()}
    global BALANCED_FIXED
    _was = BALANCED_FIXED
    try:
        BALANCED_FIXED = True
        if balanced_book("goldilocks") != c3 or balanced_book("goldilocks", {"SPY": 100.0}) != c3:
            f.append("with BALANCED_FIXED on, Balanced must be the fixed C3 book whatever the regime")
        BALANCED_FIXED = False
        if balanced_book("goldilocks") != gk or balanced_book("goldilocks", {"SPY": 100.0}) != {"SPY": 100.0}:
            f.append("with BALANCED_FIXED off, Balanced is the regime's book")
    finally:
        BALANCED_FIXED = _was
    if c3 == gk:
        f.append("fixture: C3 and goldilocks books must differ")
    # v1.2: the live states are the lab's rule exactly, also with credit gaps (one fund late, both late,
    # an interior gap longer than the lab's 3-day fill)
    a_, b_ = ol.CREDIT_PAIR
    cases = {"one fund 1 day late": {a_: closes[a_].iloc[:-1]},
             "both 2 days late": {a_: closes[a_].iloc[:-2], b_: closes[b_].iloc[:-2]},
             "interior 5-day gap": {b_: closes[b_].drop(closes[b_].index[900:905])}}
    for nm, ch in cases.items():
        cc = {**closes, **ch}
        dl = ol.build_data(cc)
        lab_c = ol.states("fast", dl["levels"], ol.MA, rets=dl["rets"], credit=True)
        live_c = states(cc)
        com = live_c.index.intersection(lab_c.index)
        if not live_c.reindex(com).equals(lab_c.reindex(com)):
            f.append(f"v1.2: live states must equal the lab with credit gaps ({nm})")
        _cap = {}
        _o = ol.states_fast
        ol.states_fast = lambda lv, *a, **k: (_cap.setdefault("lv", lv), _o(lv, *a, **k))[1]
        try:
            states(cc)
        finally:
            ol.states_fast = _o
        lc, bc = _cap["lv"]["CREDIT"], dl["levels"]["CREDIT"].reindex(_cap["lv"].index)
        if not np.allclose(lc.to_numpy(dtype=float), bc.to_numpy(dtype=float), equal_nan=True):
            f.append(f"v1.2: the live credit level must equal the lab's, gaps included ({nm})")
    one = {**closes, a_: closes[a_].iloc[:-1]}
    if credit_asof(one) != _close(closes[a_]).index[-2] or not read(states(one), one).get("credit_stale"):
        f.append("v1.2: credit as-of is the last session BOTH funds have (one fund late = stale)")
    if read(st, closes).get("credit_stale") or read(st, closes).get("credit_provisional"):
        f.append("v1.2: complete data must not be reported stale or provisional")
    # "unknown" mode blanks only the tail
    _lvl = {}
    _orig_sf = ol.states_fast
    ol.states_fast = lambda lv, *a, **k: (_lvl.setdefault("lv", lv), _orig_sf(lv, *a, **k))[1]
    try:
        states({**closes, a_: closes[a_].iloc[:-2], b_: closes[b_].iloc[:-2]}, credit_tail="unknown")
    finally:
        ol.states_fast = _orig_sf
    tail = _lvl["lv"]["CREDIT"]
    if not tail.iloc[-2:].isna().all() or tail.iloc[:-2].dropna().empty or pd.isna(tail.iloc[-3]):
        f.append("v1.2: credit_tail='unknown' blanks only the sessions after the funds' last NAV")
    # a session where the late NAV decides the state must read PROVISIONAL; one where it does not, must not
    found_dep, found_indep = None, None
    for k in range(700, len(st)):
        cut = {t: v.iloc[:k + 1] for t, v in closes.items()}
        cut[a_], cut[b_] = cut[a_].iloc[:-1], cut[b_].iloc[:-1]
        sc, su = states(cut), states(cut, credit_tail="unknown")
        if sc.iloc[-1] != su.iloc[-1] and found_dep is None:
            found_dep = cut
        elif sc.iloc[-1] == su.iloc[-1] and found_indep is None:
            found_indep = cut
        if found_dep is not None and found_indep is not None:
            break
    if found_dep is None:
        f.append("fixture: no session where the late credit NAV decides the state")
    else:
        rd = read(states(found_dep), found_dep)
        if not rd.get("credit_provisional") or "PROVISIONAL" not in rd.get("credit_note", "") \
                or "PROVISIONAL" not in rd.get("conclusion", ""):
            f.append(f"v1.2: a state that depends on a late NAV must read PROVISIONAL: {rd.get('conclusion')}")
    # fail safe: if the "unknown" recompute fails, the read is provisional (never "does not depend")
    if found_indep is not None:
        _o_states = globals()["states"]
        def _boom(p, credit_tail="carry"):
            if credit_tail == "unknown":
                raise RuntimeError("recompute failed")
            return _o_states(p, credit_tail)
        globals()["states"] = _boom
        try:
            rdf = read(_o_states(found_indep), found_indep)
        finally:
            globals()["states"] = _o_states
        if not rdf.get("credit_provisional") or "does not depend" in (rdf.get("credit_note") or ""):
            f.append("v1.2: a failed recompute must read PROVISIONAL (fail safe)")
    # credit_booked_provisional: the bar before (today's booked row) is checked directly
    if found_dep is not None:
        nxt = None
        for k in range(700, len(st) - 1):
            cut = {t: v.iloc[:k + 2] for t, v in closes.items()}
            cut[a_], cut[b_] = cut[a_].iloc[:-2], cut[b_].iloc[:-2]          # NAVs 2 sessions late
            sc, su = states(cut), states(cut, credit_tail="unknown")
            if sc.iloc[-2] != su.iloc[-2] and sc.iloc[-1] == su.iloc[-1]:
                nxt = cut; break
        if nxt is None:
            f.append("fixture: no session where only the booked row rests on a late NAV")
        else:
            rb = read(states(nxt), nxt)
            if not rb.get("credit_booked_provisional") or rb.get("credit_provisional") \
                    or "did rest on the late NAV" not in (rb.get("credit_note") or ""):
                f.append(f"v1.2: a booked row resting on a late NAV must be flagged: {rb.get('credit_note')}")
        rn = read(st, closes)
        if rn.get("credit_booked_provisional"):
            f.append("v1.2: complete data: no booked-row flag")
    # more than 3 sessions behind: past the lab's fill, credit is unknown, not carried
    far = {**closes, a_: closes[a_].iloc[:-5], b_: closes[b_].iloc[:-5]}
    rdx = read(states(far), far)
    if rdx.get("credit_sessions_behind") != 5 or ("carried" in (rdx.get("credit_note") or "")
                                                  and not rdx.get("credit_provisional")):
        f.append(f"v1.2: a NAV 5 sessions behind is unknown, not carried: {rdx.get('credit_note')}")
    if found_indep is not None:
        rd = read(states(found_indep), found_indep)
        if rd.get("credit_provisional") or not rd.get("credit_stale") or "does not depend" not in rd.get("credit_note", ""):
            f.append(f"v1.2: a late NAV that does not decide the state is stale, not provisional: {rd.get('credit_note')}")
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    import json
    import sys
    r = selftest()
    print(json.dumps(r, indent=2))
    sys.exit(0 if r["ok"] else 1)
