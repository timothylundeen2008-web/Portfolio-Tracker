"""book_d_panel.py  (v1.1 — 2026-12-29)
────────────────────────────────────────
The Book D tab ("Small Stake, Big Upside"), read-only: what it holds, what it waits for, how the three versions compare,
and the history test's verdict. Nothing here trades or saves.

Run:  python book_d_panel.py --selftest
"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path
from typing import Optional

import pandas as pd

import book_d as bd
import book_d_wide as bw

VERSION = "v1.1"


BOXES = {"sp": ("S&P 500 stocks", "book_d", bd.WORDS, ("E1", "DP", "D2", "D1", "D0")), "us": ("All US stocks", "book_d_wide", bw.WORDS, ("WE", "WP", "W0"))}


def _read(p: Path) -> dict:
    try:
        d = json.loads(p.read_text())
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def usd(v, nd: int = 0) -> str:
    return "—" if v is None else f"\\${v:,.{nd}f}" if v >= 0 else f"-\\${-v:,.{nd}f}"


def holding_rows(h: list) -> list:
    out = []
    for x in h:
        c = x.get("call")
        out.append({"Stock": x["ticker"], "Bought": x["entry_date"], "Paid": round(x["entry"], 2) if x.get("entry") else None, "Now": round(x["close"], 2),
                    "Value": round(x["value"], 2), "Result (R)": round(x["r"], 2), "Shares": x.get("shares") or 0,
                    "Sell if it closes at or below": round(x["stop"], 2) if x.get("stop") else None,
                    "Stage": {"shares": "Pressed with shares", "calls": "Pressed with a call", "none": "Proof came, but nothing could be added"}.get(x.get("pressed"), "Starter: waiting for proof"),
                    "Call": f"{c['contracts']:g} × {c['strike_traded']:g} strike, {c['expiry']}, about ${c['model_value']:,.0f}" if c else "", "Proof": x.get("proof") or ""})
    return out


def plan_text(t: dict) -> list:
    L = []
    if t.get("exit"):
        L.append("Sell: " + ", ".join(f"{k} ({v})" for k, v in t["exit"].items()))
    if t.get("call_exit"):
        L.append("Sell the call: " + ", ".join(f"{k} ({v})" for k, v in t["call_exit"].items()))
    if t.get("press"):
        L.append("Press: " + "; ".join(f"{k}, {v}" for k, v in t["press"].items()))
    if t.get("orders"):
        L.append("Buy a starter only if it passes its 20-day high: " + ", ".join(t["orders"]))
    return L


def stale(S: dict, expected: Optional[date]) -> Optional[str]:
    if not S:
        return "Book D has not run yet. It appears after the first nightly run."
    if S.get("error"):
        return f"The last run did not book a session ({S['error']}). The figures below are from {S.get('last_good') or 'before'}; nothing was changed."
    if expected and S.get("asof") and S["asof"] < expected.isoformat():
        return f"These figures are as of {S['asof']}; the {expected} session is not booked yet."
    return None


def render(st, root: Path = Path("."), expected: Optional[date] = None) -> None:
    lab, lab2 = _read(root / "data/book_d_lab/summary.json"), _read(root / "data/book_d_lab2/summary.json")
    if expected is None:
        try:
            import engine_shadow as es
            expected = es.expected_session()
        except Exception:
            expected = None
    st.subheader("🚀 Book D — SMALL STAKE, BIG UPSIDE (paper only)")
    st.caption("Separate from Books A, B and C. No real money. High risk by design. Research, not personalized advice.")
    bits = []
    if lab:
        bits.append(f"Adding after a quarterly report (2011 to 2026): **{'passed' if lab.get('use') else 'failed'}**.")
    if lab2:
        bits.append(f"Adding early, with calls (1998 to 2011): **{'passed' if lab2.get('pass') else 'failed'}**.")
    if not bits:
        st.info("No history test has been run yet. These rules are unproven.")
    else:
        (st.success if lab2.get("pass") or lab.get("use") else st.error)("History tests. " + " ".join(bits) + (" A pass on old data is not proof; the paper record decides." if lab2.get("pass") or lab.get("use") else
                                                                         " The paper record goes on as a watch-only check. It is not a plan for real money."))
    st.markdown("**The idea:** buy small when a leading stock breaks out in a strong market. Add only when it is already working, using profits. "
                "Two ways to add are compared: **early**, as soon as the price is well above the entry, or **on proof**, after a strong quarterly report. Each is tried with shares and with calls.")
    box = st.radio("Where it hunts", list(BOXES), format_func=lambda x: BOXES[x][0], horizontal=True, key="bd_box")
    _, folder, words, order = BOXES[box]
    S = _read(root / "data" / folder / "status.json")
    w = stale(S, expected)
    if w:
        st.warning(w)
    L = S.get("lines") or {}
    if not L:
        st.info(f"⏳ The record starts at the {S.get('start') or bd.RECORD_START} close with {usd(bd.START)} on paper in each version.")
    else:
        shown = [ln for ln in order if ln in L]
        for col, ln in zip(st.columns(len(shown) + 1), shown + ["SPY"]):
            if ln == "SPY":
                col.metric("S&P 500, same start", usd(bd.START * (1 + S["spy_return_pct"] / 100)), f"{S['spy_return_pct']:+.1f}%")
            else:
                col.metric(L[ln]["word"], usd(L[ln]["equity"]), f"{L[ln]['return_pct']:+.1f}%")
        st.caption(f"Each started with {usd(bd.START)} at the {S.get('start')} close. As of {S.get('asof')}. "
                   + ("The market switch is ON: new starters allowed." if S.get("market_open") else "The market switch is OFF: no new starters until the S&P 500 is above its 50- and 200-day averages."))
        for x in S.get("warnings") or []:
            st.warning(x)
        st.dataframe(pd.DataFrame([{"Version": v["word"], "Worst fall": f"{v['worst_fall_pct']:.1f}%", "Invested": f"{v['invested_pct']:.0f}%", "Closed trades": v["closed"], "Won": v["wins"],
                                    "Average result": "—" if v["avg_r"] is None else f"{v['avg_r']:+.2f}R", "Presses": v["presses"], "Lives left": bd.LIVES - v["lives_lost"], "Stops everything at": f"${v['floor']:,.0f}"}
                                   for v in (L[ln] for ln in shown)]), hide_index=True)
        pick = st.radio("Show", shown, format_func=lambda x: L[x]["word"], horizontal=True, key=f"bd_line_{box}")
        v = L[pick]
        if v["closed_book"]:
            st.error("All four lives are gone. This version is closed.")
        elif v["resting"]:
            st.warning("This version hit its floor. It has sold everything and is waiting before it starts again.")
        st.markdown("**Next session**")
        plan = plan_text(v.get("tomorrow") or {})
        st.markdown("\n".join("- " + p.replace("$", "\\$") for p in plan) if plan else "Nothing to do.")
        st.markdown("**Holdings**")
        if v["holdings"]:
            st.dataframe(pd.DataFrame(holding_rows(v["holdings"])), hide_index=True)
            q = [(h["ticker"], h["call"]) for h in v["holdings"] if (h.get("call") or {}).get("quote")]
            if q:
                st.caption("Call check, model against Yahoo's nearest listed call (a check only, not used in the book): "
                           + "; ".join(f"{t} model {usd(c['model_mid'], 2)}, bid {usd(c['quote']['bid'], 2)}, ask {usd(c['quote']['ask'], 2)}" for t, c in q))
        else:
            st.caption("No positions. Idle cash earns nothing in this record.")
        try:
            nav = pd.read_csv(root / "data" / folder / "nav.csv", index_col=0, parse_dates=True)
            if len(nav) > 1:
                st.line_chart(nav.rename(columns={**words, "SPY": "S&P 500"}))
        except Exception as e:
            st.caption(f"The chart could not be read ({type(e).__name__}).")
        try:
            tr = pd.read_csv(root / "data" / folder / "trades.csv")
            tr = tr[(tr["line"] == pick) & (~tr["open"].astype(bool))]
            if len(tr):
                with st.expander(f"Closed trades ({len(tr)})"):
                    st.dataframe(tr[["ticker", "entry_date", "exit_date", "reason", "r", "pnl", "pressed"]].iloc[::-1].round(2).fillna(""), hide_index=True)
        except Exception:
            pass
    if lab:
        with st.expander("History test 1: adding after a quarterly report, 2011 to 2026"):
            W, E = lab.get("windows") or {}, lab.get("end") or {}
            names = {"D0": "Starter only", "DP": "Press on price alone", "D1": "Press with shares", "D2": "Press with calls", "D2F": "Calls, part-contracts (shown only)", "SPY": "S&P 500"}
            st.dataframe(pd.DataFrame([{"Version": n, "Return a year": f"{W[k]['full']:.1f}%", "2011-18": f"{W[k]['2011-18']:.1f}%", "2019-26": f"{W[k]['2019-26']:.1f}%", "Worst fall": f"{W[k]['dd']:.0f}%",
                                        "$10,000 became": f"${E[k]:,.0f}" if k in E else ""} for k, n in names.items() if k in W]), hide_index=True)
            for k in ("D1", "D2"):
                j = (lab.get("judge") or {}).get(k) or {}
                st.markdown(f"- **{names[k]}:** " + ("passed every bar." if j.get("pass") else "failed: " + "; ".join(j.get("why") or ["no result"]) + "."))
    if lab2:
        with st.expander("History test 2: adding early with calls, 1998 to 2011"):
            W, E, (h1, h2) = lab2.get("windows") or {}, lab2.get("end") or {}, lab2.get("halves") or ("1998-04", "2005-11")
            names = {"D0": "Starter only", "DP": "Press early, shares", "E1": "Press early, calls (judged)", "E1F": "Calls, part-contracts (shown only)", "SPY": "S&P 500", "EW": "The same stocks, equal weight"}
            st.dataframe(pd.DataFrame([{"Version": n, "Return a year": f"{W[k]['full']:.1f}%", h1: f"{W[k][h1]:.1f}%", h2: f"{W[k][h2]:.1f}%", "Worst fall": f"{W[k]['dd']:.0f}%", "$10,000 became": f"${E[k]:,.0f}" if k in E else ""}
                                       for k, n in names.items() if k in W]), hide_index=True)
            j = lab2.get("judge") or {}
            st.markdown("**Result:** " + ("passed every bar." if j.get("pass") else "failed: " + "; ".join(j.get("why") or ["no result"]) + "."))
    with st.expander("The rules"):
        st.markdown(f"- **Starter:** {bd.STARTER_PCT:g}% of the account or {bd.RISK_PCT:g}% at risk, whichever is smaller. At most {bd.SLOTS} stocks, {bd.SECTOR_MAX} per sector.\n"
                    f"- **Proof:** a report filed after buying, with sales up {bd.SALES_MIN:.0%} or more and at least {bd.SALES_STEP * 100:g} points faster than the quarter before, or earnings per share up {bd.EPS_MIN:.0%} or more and speeding up. The price must be at least {bd.PROOF_R:g}R above the entry and above its 50-day average.\n"
                    f"- **Press early:** the first close {bd.PRICE_R:g}R above the entry. No report is needed.\n"
                    f"- **Press with shares:** the stop moves up first. Shares are added only so far that a sale at the stop loses no more than the starter first risked. At most {bd.POS_CAP_PCT:g}% in one stock.\n"
                    f"- **Press with a call:** about a year to expiry, up to {CALLS_TXT}. If one contract does not fit, shares are used.\n"
                    f"- **Lives:** a loss of \\$2,500 (or 25% of the account, if that is more) ends a life. The book sells everything and rests {bd.REST} sessions. Four lost lives close it.\n"
                    f"- **After a double:** it protects the starting stake or {bd.FLOOR_KEEP:.0%} of the high, whichever is more.\n"
                    "- **Never:** borrowing, selling options, or adding to a loser.\n"
                    f"- **All US stocks:** the same rules on every US-listed stock above \\${bd.MIN_PRICE:g} that trades \\$25 million a day, at most {bd.SECTOR_MAX} per industry, with higher trading costs ({bw.DEAR['cost']:.2%} a side; {bw.DEAR['call_spread']:.0%} for calls).\n"
                    "- **R** is the amount first put at risk. A 3R win made three times that.")


CALLS_TXT = f"{bd.CALL_PCT:g}% of the account in one trade and {bd.CALL_TOTAL_PCT:g}% in all"


def _app():
    import os
    from datetime import date as D
    from pathlib import Path as P
    import streamlit as st
    import book_d_panel as m
    m.render(st, root=P(os.environ["BD_ROOT"]), expected=D.fromisoformat(os.environ["BD_DAY"]))


def selftest() -> dict:
    import os
    import tempfile
    from streamlit.testing.v1 import AppTest
    f = []
    ck = lambda ok, m: None if ok else f.append(m)

    def show(root, day="2027-01-15"):
        os.environ.update(BD_ROOT=str(root), BD_DAY=day)
        a = AppTest.from_function(_app, default_timeout=60).run()
        txt = " ".join(str(getattr(x, "value", "")) for k in ("markdown", "caption", "info", "warning", "error", "success", "subheader") for x in getattr(a, k))
        return a, txt
    line = lambda w, eq, **k: {"word": w, "equity": eq, "return_pct": eq / 100 - 100, "worst_fall_pct": -3.0, "invested_pct": 40.0, "cash": 1.0, "closed": 1, "wins": 0, "avg_r": -0.8, "presses": 1, "lives_lost": 1,
                               "floor": 7500.0, "resting": False, "closed_book": False, "events": [], "holdings": [], "tomorrow": {}, **k}
    call = {"strike": 50.0, "strike_traded": 50.0, "expiry": "2028-01-10", "contracts": 1.0, "model_value": 410.0, "model_mid": 4.27, "cost": 400.0, "quote": {"bid": 4.0, "ask": 4.6, "last": 4.2, "expiry": "x", "strike": 50}}
    hold = [{"ticker": "AAA", "entry_date": "2027-01-04", "entry": 40.0, "close": 47.0, "value": 1500.0, "r": 3.2, "pressed": "calls", "proof": "sales +40% after +10%", "shares": 20, "stop": 41.0, "disaster_stop": 40.0, "call": call},
            {"ticker": "BBB", "entry_date": "2027-01-04", "entry": 40.0, "close": 41.0, "value": 900.0, "r": 0.2, "pressed": "", "proof": "", "shares": 20, "stop": 38.0, "disaster_stop": 37.0}]
    S = {"version": "v1.0", "error": None, "asof": "2027-01-15", "start": "2026-12-31", "started": True, "warnings": ["SEC filings could not be read for BBB: a press may be late"], "market_open": False, "spy_return_pct": 1.5,
         "lines": {"D0": line("Starter only", 9900.0), "D1": line("Press on proof, shares", 10100.0, resting=True), "DP": line("Press early, shares", 9950.0), "D2": line("Press on proof, calls", 10250.0), "E1": line("Press early, calls", 10250.0, holdings=hold, tomorrow={"exit": {"BBB": "stop"}, "press": {"AAA": "sales"}, "orders": ["CCC"], "call_exit": {"AAA": "floor"}})}}
    with tempfile.TemporaryDirectory() as td:
        r = Path(td)
        a, t = show(r)
        ck(not a.exception and "has not run yet" in t and "unproven" in t and "No history test" in t, f"no files at all: {a.exception}")
        (r / "data/book_d").mkdir(parents=True); (r / "data/book_d_lab").mkdir(parents=True)
        p = r / "data/book_d/status.json"
        p.write_text(json.dumps({"version": "v1.0", "error": None, "asof": "2026-12-30", "start": "2026-12-31", "started": False}))
        a, t = show(r, "2026-12-30")
        ck(not a.exception and "starts at the 2026-12-31 close" in t and not a.warning, f"waiting: {a.exception}")
        p.write_text(json.dumps(S))
        a, t = show(r)
        ck(not a.exception and "SEC filings could not be read" in t and "OFF" in t and "Sell: BBB (stop)" in t and "20-day high: CCC" in t and "Call check" in t and len(a.metric) == 6 and a.metric[0].label == "Press early, calls", f"a full night: {a.exception} {t[:300]}")
        d = [x.value for x in a.dataframe]
        ck(any("Stage" in x and list(x["Stage"]) == ["Pressed with a call", "Starter: waiting for proof"] for x in d) and any("Lives left" in x and set(x["Lives left"]) == {3} for x in d), "holdings and lives")
        a.radio[1].set_value("D1").run()
        ck(not a.exception and any("hit its floor" in x.value for x in a.warning), "a resting version says so")
        a.radio[0].set_value("us").run()
        ck(not a.exception and any("has not run yet" in x.value for x in a.warning), "all US stocks before its first run")
        (r / "data/book_d_wide").mkdir()
        (r / "data/book_d_wide/status.json").write_text(json.dumps({**S, "warnings": [], "lines": {"W0": line("Starter only", 9800.0), "WP": line("Press early, shares", 9700.0), "WE": line("Press early, calls", 12345.0, holdings=hold)}}))
        a, t = show(r)
        a.radio[0].set_value("us").run()
        ck(not a.exception and len(a.metric) == 4 and "12,345" in a.metric[0].value and any("Stage" in x.value for x in a.dataframe), f"all US stocks: {a.exception} {[m.value for m in a.metric]}")
        p.write_text(json.dumps({**S, "error": "SPY has no close", "last_good": "2027-01-14"}))
        a, t = show(r)
        ck(not a.exception and "did not book" in t and "2027-01-14" in t, "a failed night is said")
        p.write_text(json.dumps(S))
        a, t = show(r, "2027-01-19")
        ck("not booked yet" in t, "old figures are flagged")
        W = {k: {"full": 9.0, "2011-18": 8.0, "2019-26": 10.0, "dd": -20.0} for k in ("D0", "DP", "D1", "D2", "D2F", "SPY")}
        L = {"date": "2026-12-30", "use": None, "windows": W, "end": {"D1": 20000.0}, "judge": {"D1": {"pass": False, "why": ["does not beat the S&P 500 in full"]}, "D2": {"pass": False, "why": ["x"]}}}
        (r / "data/book_d_lab/summary.json").write_text(json.dumps(L))
        a, t = show(r)
        ck(not a.exception and "**failed**" in t and "not a plan for real money" in t and "does not beat the S&P 500" in t, "a failed history test is plain")
        (r / "data/book_d_lab/summary.json").write_text(json.dumps({**L, "use": "D1"}))
        ck("**passed**" in show(r)[1] and "not a plan" not in show(r)[1], "a pass is shown")
        (r / "data/book_d_lab/summary.json").write_text(json.dumps(L))
        (r / "data/book_d_lab2").mkdir()
        L2 = {"date": "2026-12-30", "pass": False, "halves": ["1998-04", "2005-11"], "windows": {k: {"full": 3.0, "1998-04": 2.0, "2005-11": 4.0, "dd": -30.0} for k in ("D0", "DP", "E1", "E1F", "SPY", "EW")}, "end": {"E1": 15000.0},
              "judge": {"pass": False, "why": ["does not beat the same stocks at equal weight in full"]}}
        (r / "data/book_d_lab2/summary.json").write_text(json.dumps(L2))
        a, t = show(r)
        ck(not a.exception and "1998 to 2011): **failed**" in t and "equal weight in full" in t, f"the second test: {a.exception}")
        (r / "data/book_d_lab2/summary.json").write_text(json.dumps({**L2, "pass": True, "judge": {"pass": True}}))
        ck("1998 to 2011): **passed**" in show(r)[1] and "not proof" in show(r)[1], "the second test passing")
        p.write_text("{broken")
        a, t = show(r)
        ck(not a.exception and "has not run yet" in t, "an unreadable file does not break the tab")
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        x = selftest()
        print(json.dumps(x, indent=1))
        sys.exit(0 if x["ok"] else 1)
