"""income_panel.py  (v1.0 — 2026-12-27)
───────────────────────────────────────
The Book C tab: the paper income book, read-only. Shows what it holds and why, what any amount of money would mean, what
is left after tax before and after 59 1/2, how it is doing, and what to watch. Nothing typed here is saved or sent.

Run:  python income_panel.py --selftest
"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path
from typing import Optional

import pandas as pd

import income_book as ib

VERSION = "v1.0"
ACCOUNTS = ("Employer plan (401(k), 403(b), 401(a))", "Government 457(b)", "Traditional IRA", "Roth IRA", "Regular taxable account")
PLAN, G457, IRA, ROTH, TAXABLE = ACCOUNTS
# income_lab, run of 2026-12-26 (claude/book_c_income_results_2026-12-26.md)
RESULTS = [
    ("Safe bonds only (held)", "4.0%", "-13.8%", "77%", "The comparison: Book C holds it because nothing passed"),
    ("40% S&P 500", "5.6%", "-23.5%", "93%", "Failed: fell more than 20%"),
    ("40% SCHD", "5.6%", "-26.4%", "89%", "Failed: three of four marks"),
    ("40% covered calls", "4.3%", "-17.4%", "78%", "Failed: two of four marks"),
    ("60% covered calls", "4.7%", "-25.6%", "80%", "Failed: three of four marks"),
    ("40% O11", "5.9%", "-10.4%", "90%", "Failed: missed one mark by one start month"),
]


def take_home(gross: float, account: str, over_59: bool, left_55: bool, working: bool, tax_pct: float) -> dict:
    """Monthly cash after federal income tax and the 10% early-withdrawal tax. General US rules, estimates only."""
    tax = pen = 0.0
    note, blocked = "", False
    if account in (PLAN, G457, IRA):
        tax = gross * tax_pct / 100.0
    if account == PLAN:
        if not over_59:
            if working:
                blocked, note = True, "Most plans do not let you take regular withdrawals before 59½ while you still work there."
            elif not left_55:
                pen = gross * 0.10
                note = "The extra 10% applies because you left before the year you turned 55. It stops at 59½."
            else:
                note = "No extra 10%: you left in or after the year you turned 55. Moving the money to an IRA would lose this."
        elif working:
            note = "Many plans allow withdrawals at 59½ while you still work there, but not all. Ask the plan."
    elif account == G457:
        note = "No extra 10% at any age, except on money rolled in from another kind of plan."
        if working and not over_59:
            blocked, note = True, "A 457(b) usually pays out only after you leave the employer (or from 59½, if the plan allows it)."
        elif working:
            note += " While you still work there, some plans allow withdrawals from 59½ and some do not. Ask the plan."
    elif account == IRA:
        if not over_59:
            pen = gross * 0.10
            note = "The extra 10% applies until 59½. The age-55 rule does not cover IRAs."
    elif account == ROTH:
        note = ("No tax once you are 59½ and have had a Roth IRA for five years." if over_59 else
                "What you put in comes out first, free of tax and penalty. After that, earnings can be taxed and charged 10%. Shown as if only contributions come out.")
    else:
        note = "No withdrawal tax, but the interest these funds pay is taxed every year, even if you leave it in, and sales can create gains. Not estimated here."
    return {"tax": round(tax, 2), "penalty": round(pen, 2), "net": round(gross - tax - pen, 2), "note": note, "blocked": blocked}


def plan_for(amount: float, weights: dict) -> tuple:
    """([{Fund, %, $}], first monthly check)."""
    return ([{"Fund": k, "Share": f"{v:g}%", "Dollars": round(amount * v / 100)} for k, v in weights.items()], round(amount * ib.il.RATE / 12, 2))


FUND_WORDS = {"VGIT": "VGIT (Treasuries)", "SCHP": "SCHP (inflation-protected Treasuries)"}


def stale(status: Optional[dict], expected: Optional[date]) -> Optional[str]:
    if not status or not isinstance(status, dict):
        return "The nightly job has not run for Book C yet. It runs with the Engine Shadow workflow."
    if status.get("error"):
        return f"The last nightly run failed ({status['error']}). Figures are from the {status.get('last_bar') or 'last good'} close."
    if expected and status.get("last_bar") and status["last_bar"] < expected.isoformat():
        return f"Figures are from the {status['last_bar']} close; the {expected} session is not booked yet."
    return None


def fund_rows(funds: dict) -> list:
    p = lambda x: "—" if x is None or x != x else f"{x * 100:.1f}%"
    return [{"Fund": t, "Owns": g.get("owns_ticker", ""), "Months old": g.get("months") or 0, "Pays a year": p(g.get("payout")),
             "Total return a year": p(g.get("fund")), "What it owns": p(g.get("owns")), "Same-risk mix": p(g.get("twin")),
             "Status": f"not updated since {g['stale']}" if g.get("stale") else "ELIGIBLE: your decision" if g.get("eligible") else "0%: " + "; ".join(g.get("why") or ["no data"])}
            for t, g in sorted(funds.items(), key=lambda kv: (not kv[1].get("eligible"), kv[0]))]


def render(st, root: Path = Path("."), expected: Optional[date] = None) -> None:
    S = ib._json(root / "data/income_book/status.json")
    if expected is None:
        try:
            import engine_shadow as es
            expected = es.expected_session()
        except Exception:
            expected = None
    st.subheader("💵 Book C — INCOME (paper only)")
    st.caption("Separate from Book A (model book) and Book B (yours). No real money. Research, not personalized advice.")
    warn = stale(S, expected)
    if warn:
        st.warning(warn)
    S = S if isinstance(S, dict) else {}
    for w in S.get("warnings") or []:
        st.warning(w)
    target = S.get("target") or {ib.FUND[k]: w for k, w in ib.il.MIXES[ib.HELD].items()}
    h = (S.get("lines") or {}).get(ib.HELD)

    with st.container(border=True):
        st.markdown("**What it holds:** " + ", ".join(f"{FUND_WORDS.get(k, k)} **{v:g}%**" for k, v in (S.get("holds") or target).items()))
        st.markdown("**Why:** none of the five income mixes passed the test on December 26, so by the rule set beforehand it holds safe bonds.")
        if h:
            a, b, c, d = st.columns(4)
            a.metric("Growing (nothing taken out)", f"${h['build']:,.0f}")
            b.metric("Paying a monthly check", f"${h['pay_value']:,.0f}", help="Value left after the checks paid so far")
            c.metric("Checks paid so far", f"${h['paid_total']:,.0f}")
            d.metric("Monthly check now", f"${h['check']:,.2f}")
            st.caption(f"Started with \\$100,000 at the {S.get('start')} close. Next paycheck: {S.get('next_payment')}. Next yearly review: {S.get('next_review')}.")
        else:
            st.info(f"⏳ The record starts at the {S.get('start') or ib.RECORD_START} close with \\$100,000 on paper.")

    st.markdown("### What would my amount look like?")
    st.caption("Nothing you enter here is saved.")
    x, y = st.columns(2)
    amount = x.number_input("Amount in the book ($)", min_value=0, max_value=100_000_000, value=100_000, step=5_000, key="bc_amt")
    rows, gross = plan_for(float(amount), target)
    acct = y.selectbox("Account it comes from", ACCOUNTS, key="bc_acct")
    x, y, z = st.columns(3)
    over = x.radio("Your age when income starts", ("Under 59½", "59½ or older"), key="bc_age") == "59½ or older"
    working = y.checkbox("Still working for that employer", key="bc_work") if acct in (PLAN, G457) else False
    left55 = y.checkbox("Left in or after the year I turned 55", key="bc_55") if acct == PLAN and not over and not working else False
    tax = z.number_input("Your federal tax rate (%)", min_value=0.0, max_value=50.0, value=15.0, step=1.0, key="bc_tax",
                         help="Your own estimate of the rate on this income")
    t = take_home(gross, acct, over, left55, working, float(tax))
    a, b = st.columns(2)
    a.dataframe(pd.DataFrame([{**r, "Fund": FUND_WORDS.get(r["Fund"], r["Fund"])} for r in rows]), hide_index=True)
    with b:
        st.markdown(f"First monthly check: **\\${gross:,.2f}** (4% a year)")
        if t["blocked"]:
            st.warning("Probably not available yet. " + t["note"])
        else:
            st.markdown(f"**\\${t['net']:,.2f}** before tax on the interest and any gains" if acct == TAXABLE else f"− tax \\${t['tax']:,.2f} − early-withdrawal tax \\${t['penalty']:,.2f} = **\\${t['net']:,.2f} to keep**")
            if t["note"]:
                st.caption(t["note"])
    st.caption("Estimates from general federal rules, before state tax. Confirm with your plan and a tax professional. The check rises with inflation each "
               "January, skips a raise after a losing year if it is above 4% of the book, and is cut 10% if it passes 5.5%.")

    y_ = S.get("yields") or {}
    if y_:
        st.markdown("**What safe money pays today:** " + " · ".join(f"{ib.YIELDS[k]} {v['pct']:.2f}% ({v['date']})" for k, v in y_.items() if k in ib.YIELDS and v.get("pct") is not None))

    st.markdown("### How it is doing")
    L = S.get("lines") or {}
    if L:
        st.dataframe(pd.DataFrame([{"Mix": v["word"], "Growing": f"${v['build']:,.0f}", "Paying: value left": f"${v['pay_value']:,.0f}",
                                    "Checks paid": f"${v['paid_total']:,.0f}", "Check, % of book": f"{v['check_pct_of_book']}%",
                                    "Check's buying power": "—" if v.get("check_real_pct") is None else f"{v['check_real_pct']:g}%",
                                    "Worst fall": f"{v['worst_drop']:.1f}%"} for v in L.values()]), hide_index=True)
        st.caption("The watch-only mixes failed the test. They are here to see how they do from now on, not as recommendations."
                   + (f" Buying power uses prices to {S['cpi_asof']}." if S.get("cpi_asof") else ""))
        try:
            nav = pd.read_csv(root / "data/income_book/nav.csv", index_col=0, parse_dates=True)
            if len(nav) > 1:
                st.line_chart(nav[[c for c in nav if c.endswith("_BUILD")]].rename(columns={k + "_BUILD": w for k, w in ib.WORDS.items()}))
        except Exception as e:
            st.caption(f"The chart could not be read ({type(e).__name__}).")
        try:
            pay = pd.read_csv(root / "data/income_book/paychecks.csv")
            pay = pay[pay["line"] == ib.HELD]
            if len(pay):
                with st.expander(f"Paychecks so far ({len(pay)})"):
                    st.dataframe(pay[["month", "paid", "value_after", "note"]].iloc[::-1].fillna(""), hide_index=True)
        except Exception as e:
            st.caption(f"The paycheck list could not be read ({type(e).__name__}).")
    else:
        st.caption("Nothing to show until the record starts.")

    st.markdown("### Income funds from the video")
    F = S.get("funds") or {}
    if F:
        ok = [k for k, g in F.items() if g.get("eligible") and not g.get("stale")]
        st.markdown(f"**{len(ok)} of {len(F)} eligible** as of {S.get('funds_asof')}. All are at 0%. An eligible fund could take up to 5% of the book, "
                    "10% for all of them together, and only if you decide so.")
        st.dataframe(pd.DataFrame(fund_rows(F)), hide_index=True)
        st.caption("To qualify, a fund needs 36 months of history, must beat a same-risk mix of what it owns and T-bills by 0.5 points a year overall and in "
                   "both halves of its life, and must not have fallen further than what it owns. With 12 funds, one can pass by luck.")
    else:
        st.caption("The list appears after the first nightly run.")

    with st.expander("What to watch"):
        st.markdown("- **The check as a share of the book.** Above 5.5% it is cut 10%.\n"
                    "- **Worst fall.** Your limit is 20%.\n"
                    "- **Buying power.** Whether the check and the book keep up with prices.\n"
                    "- **Safe yields.** If 5-year Treasuries and TIPS pay less, safe income gets smaller.\n"
                    "- **Fund payouts.** A high payout with a low total return is your own money coming back.")
    with st.expander("Test results behind this book (December 26, 2026)"):
        st.dataframe(pd.DataFrame(RESULTS, columns=["Mix", "Return a year", "Worst fall", "Typical value left after 10 years", "Result"]), hide_index=True)
        st.caption("2000 to 2026, checks starting at 4% a year. Value left is after inflation and 10 years of checks. Past results do not predict future ones.")


# ── selftest ────────────────────────────────────────────────────────────────

def _app():                                             # run by streamlit's own test harness
    import os
    from datetime import date as D
    from pathlib import Path as P
    import streamlit as st
    import income_panel as m
    m.render(st, root=P(os.environ["BC_ROOT"]), expected=D.fromisoformat(os.environ["BC_DAY"]))


def selftest() -> dict:
    import os
    import tempfile
    f: list = []

    def ck(ok, msg):
        if not ok:
            f.append(msg)

    T = lambda a, o=False, l=False, w=False, r=20.0: take_home(1000.0, a, o, l, w, r)
    n = lambda *a, **k: (T(*a, **k)["net"], T(*a, **k)["penalty"], T(*a, **k)["blocked"])
    ck(n(PLAN) == (700.0, 100.0, False) and n(PLAN, l=True) == (800.0, 0.0, False) and n(PLAN, o=True) == (800.0, 0.0, False), "employer plan: 10% unless left at 55+ or 59½")
    ck(n(PLAN, w=True)[2] and not n(PLAN, o=True, w=True)[2], "employer plan while still working")
    ck(n(G457) == (800.0, 0.0, False) and n(G457, w=True)[2] and n(G457, o=True) == (800.0, 0.0, False), "457(b): never the 10%")
    ck(n(IRA) == (700.0, 100.0, False) and n(IRA, l=True) == (700.0, 100.0, False) and n(IRA, o=True) == (800.0, 0.0, False), "IRA: the age-55 rule does not apply")
    ck(n(ROTH) == (1000.0, 0.0, False) and n(ROTH, o=True) == (1000.0, 0.0, False) and n(TAXABLE) == (1000.0, 0.0, False), "Roth and taxable")
    ck(plan_for(10_000, {"VGIT": 50, "SCHP": 50}) == ([{"Fund": "VGIT", "Share": "50%", "Dollars": 5000}, {"Fund": "SCHP", "Share": "50%", "Dollars": 5000}], 33.33), "any amount")
    ck(stale(None, None) and "failed" in stale({"error": "x"}, None) and "not booked yet" in stale({"last_bar": "2027-02-09"}, date(2027, 2, 10))
       and stale({"last_bar": "2027-02-10"}, date(2027, 2, 10)) is None, "stale and failed states are said")
    fr = fund_rows({"B": {"eligible": False, "why": ["too new"], "months": 5}, "A": {"eligible": True, "fund": .1, "payout": .12, "why": []}})
    ck(fr[0]["Fund"] == "A" and fr[0]["Pays a year"] == "12.0%" and fr[1]["Status"] == "0%: too new" and fr[1]["Total return a year"] == "—", f"fund table {fr}")
    ck(fund_rows({"A": {"eligible": True, "stale": "2027-02-11", "why": []}})[0]["Status"] == "not updated since 2027-02-11", "an old figure is never shown as eligible")
    try:
        from streamlit.testing.v1 import AppTest
    except Exception:
        return {"ok": not f, "failures": f, "version": VERSION, "page": "skipped (no streamlit)"}
    line = {"word": "Safe bonds (held)", "build": 101_000.0, "pay_value": 100_100.0, "paid_total": 666.66, "check": 333.33, "check_pct_of_book": 4.0,
            "worst_drop": -1.0, "drop_now": -.5, "check_real_pct": 99.0, "value_real_pct": 99.0}
    good = {"error": None, "warnings": ["a note"], "last_bar": "2027-02-26", "start": "2026-12-31", "target": {"VGIT": 50, "SCHP": 50}, "holds": {"VGIT": 50.2, "SCHP": 49.8},
            "lines": {"I0": line, "I5": {**line, "word": "40% O11 (watch-only)", "check_real_pct": None}}, "next_payment": "2027-03-31", "next_review": "January 2028",
            "cpi_asof": "2027-01", "yields": {"DGS5": {"pct": 4.87, "date": "2026-12-24"}}, "funds_asof": "2027-02-26",
            "funds": {"SPYI": {"eligible": False, "why": ["behind"], "months": 53, "owns_ticker": "SPY"}}}
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "data/income_book"
        d.mkdir(parents=True)
        os.environ["BC_ROOT"], os.environ["BC_DAY"] = td, "2027-02-26"
        def run(**setv):
            at = AppTest.from_function(_app, default_timeout=30).run()
            for k, v in setv.items():
                w = next(x for x in [*at.number_input, *at.selectbox, *at.radio, *at.checkbox] if x.key == k)
                at = w.set_value(v).run()
            txt = " ".join(str(x.value) for x in [*at.markdown, *at.caption, *at.warning, *at.info, *at.metric, *at.subheader])
            two = [x.value for x in [*at.markdown, *at.caption, *at.info, *at.warning] if str(x.value).replace("\\$", "").count("$") > 1]
            ck(not two, f"two bare dollar signs in one text are read as a formula: {two[:1]}")
            return at, txt.replace("\\$", "$")
        at, txt = run()
        ck(not at.exception and "has not run for Book C yet" in txt and "$333.33" in txt, f"page before the first run: {at.exception}")
        (d / "status.json").write_text(json.dumps({"error": None, "warnings": [], "last_bar": "2026-12-28", "start": "2026-12-31", "target": {"VGIT": 50, "SCHP": 50}}))
        at, txt = run()
        ck(not at.exception and "The record starts at the 2026-12-31 close" in txt, f"page before the start: {at.exception}")
        (d / "status.json").write_text(json.dumps(good))
        pd.DataFrame({"I0_BUILD": [1e5, 101e3], "I0_PAY": [1e5, 100100]}, index=["2026-12-31", "2027-02-26"]).to_csv(d / "nav.csv")
        pd.DataFrame([{"line": "I0", "month": "2027-01", "paid": 333.33, "value_after": 1e5, "note": ""}]).to_csv(d / "paychecks.csv", index=False)
        at, txt = run()
        ck(not at.exception and all(x in txt for x in ("$101,000", "a note", "0 of 1 eligible", "4.87%", "2027-03-31", "prices to 2027-01")), f"full page: {at.exception} {txt[:300]}")
        ck("early-withdrawal tax $33.33" in txt and "$250.00 to keep" in txt, "the default is the employer plan, under 59½, at 15%")
        at, txt = run(bc_amt=10_000, bc_acct=G457)
        ck(not at.exception and "$33.33" in txt and "$28.33 to keep" in txt, f"$10,000 from a 457(b): {txt[600:1100]}")
        at, txt = run(bc_age="59½ or older")
        ck("$283.33 to keep" in txt, "after 59½ the penalty is gone")
        at, txt = run(bc_work=True)
        ck("Probably not available yet" in txt, "still working under 59½")
        (d / "status.json").write_text(json.dumps({**good, "error": "no SCHP close"}))
        (d / "status.json").write_text("[]")
        ck(not run()[0].exception, "an odd status file never breaks the page")
        (d / "status.json").write_text(json.dumps({**good, "error": "no SCHP close"}))
        ck("before tax on the interest" in run(bc_acct=TAXABLE)[1], "taxable: no 'to keep'")
        at, txt = run()
        ck(not at.exception and "The last nightly run failed (no SCHP close)" in txt, "a failed night is said on the page")
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    res = selftest()
    print(json.dumps(res, indent=2))
    sys.exit(0 if res["ok"] else 1)
