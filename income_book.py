"""income_book.py  (v1.0 — 2026-12-27)
──────────────────────────────────────
BOOK C — INCOME, PAPER ONLY. Separate from Book A (model book, O11) and Book B (Matt's mix); nothing here writes to
them, the brief, alerts or orders. Rules: claude/book_c_income_draft_2026-12-26.md; result that decided the holding:
claude/book_c_income_results_2026-12-26.md (all five mixes FAILED, so by the rule set before the run Book C holds I0,
safe bonds). Everything is a percentage of a $100,000 book, so it scales to any amount.

  Held:        I0  50 Treasuries / 50 TIPS
  Watch-only:  I1  40 S&P 500 / 20 / 20 / 20 T-bills     I5  40 O11 / 20 / 20 / 20 T-bills
  Each is kept twice from the same prices: BUILD (nothing withdrawn) and PAY (income_lab's paycheck rule).

Paper funds: VGIT, SCHP, SGOV, SPY. The test used VFITX for Treasuries; its price posts a day late, so the paper book uses
VGIT, the ETF of the same kind. O11's return is Book B's own "O11 only" line (data/mix_book/nav.csv, same workflow).

Rules
  * The record starts at the 2026-12-31 close. First paycheck: the last session of January 2027. First review: January 2028,
    counting inflation from December 2026 to November 2027; then every January, November to November.
  * Quarter-end rebalancing and 5 bp costs: income_lab.unit_nav itself. Paycheck rule: income_lab.pay_path's, month by
    month (the selftest proves they agree).
  * A review is recorded from the session AFTER it is made (one night's bad price cannot fix it); once recorded, later
    dividend adjustments never rewrite a paycheck.
  * A held fund moving more in a day than income_lab.MAX_MOVE allows stops the run. A session counts as a market closure only
    when no fund at all has a price for it and it was never booked before.
  * The record is recomputed from prices on every run. Data failure is not a signal: nothing is booked and the last good
    record stays. Watch-only lines, yields and the fund watch list never block the held book: it is saved before they are fetched.

Run:  python income_book.py             (step of the Engine Shadow workflow, after Book B)
      python income_book.py --selftest
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

import income_lab as il

VERSION = "v1.0"
RECORD_START = "2026-12-31"
START_USD = 100_000.0
HELD = "I0"
LINES = ("I0", "I1", "I5")
WORDS = {"I0": "Safe bonds (held)", "I1": "40% S&P 500 (watch-only)", "I5": "40% O11 (watch-only)"}
FUND = {"NOTE": "VGIT", "TIPS": "SCHP", "BILL": "SGOV", "SPY": "SPY"}
FETCH_START = "2026-11-01"
DROP_LIMIT, DROP_WARN = -20.0, -15.0
OUT_DIR, LOG_DIR = Path("data/income_book"), Path("logs/income_book")
MIX_DIR = Path("data/mix_book")
YIELDS = {"DGS5": "5-year Treasury", "DFII5": "5-year TIPS, above inflation"}


class Missing(Exception):
    pass


def _http(url: str, timeout: float = 15.0) -> bytes:
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (research; portfolio-tracker income_book)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


class Quick:
    """FRED reads for this job: 15 seconds each and about 75 in all, so a hanging server cannot use up the night."""

    def __init__(self, get: Callable, budget: float = 75.0):
        self.get, self.end = get, time.monotonic() + budget

    def __call__(self, url, *a, **k):
        if time.monotonic() > self.end:
            raise TimeoutError("time for FRED used up")
        return self.get(url, timeout=15)


# ── paycheck, month by month (the rule of income_lab.pay_path) ──────────────

def pay_ledger(v: pd.Series, cpi: pd.Series, decided: Optional[dict] = None) -> tuple:
    """v: unit value at the start month's end and at each completed month-end after it (Period index).
    cpi: monthly CPI (Period index); only the start month's and each November's figures are ever used.
    decided: {"2028-01": yearly rate of the START value paid from then on} from earlier runs, used as recorded.
    -> (rows, value now, monthly paycheck now), all as shares of the start value."""
    decided = decided or {}
    m = v.index
    w, pay, ref_cpi, ref_v, rows = 1.0, il.RATE / 12.0, None, float(v.iloc[0]), []
    for i in range(1, len(m)):
        w *= float(v.iloc[i] / v.iloc[i - 1])
        note = ""
        if m[i].month == 1 and i >= 2:
            nov = m[i] - 2
            base = ref_cpi if ref_cpi is not None else cpi.get(m[0])
            now, key = cpi.get(nov), str(m[i])
            if now is None or base is None or now != now or base != base:
                raise Missing(f"the {key} review needs consumer prices for {nov if base is not None else m[0]}")
            lost, was = float(v.iloc[i - 1]) < ref_v, pay
            if lost and 12.0 * pay > il.RATE * w:
                note = "raise skipped: the book lost money and the paycheck is above 4% of it"
            else:
                pay *= max(1.0, float(now) / float(base))
                note = f"raised {pay / was - 1:.1%} for inflation"
            if 12.0 * pay > il.CEILING * w:
                pay *= 1.0 - il.CUT
                note += "; cut 10%: it was above 5.5% of the book"
            if key in decided:
                pay = float(decided[key])
                note = f"review as recorded at the time ({pay / was - 1:+.1%})"
            ref_cpi, ref_v = float(now), float(v.iloc[i - 1])
        x = min(pay, w / (1.0 + il.COST))
        w -= x * (1.0 + il.COST)
        rows.append({"month": str(m[i]), "paid": x, "value_after": w, "note": note, "rate": pay})
    return rows, w, pay


def deflator(cpi: pd.Series, a: pd.Period, b: pd.Period) -> Optional[tuple]:
    """(price level at b / at a, last CPI month used); figures not yet published use the latest one."""
    s = cpi.dropna()
    x, y = s[s.index <= a], s[s.index <= b]
    if not len(x) or not len(y):
        return None
    return float(y.iloc[-1] / x.iloc[-1]), str(y.index[-1])


def drifted(rets: pd.DataFrame, mix: dict, days: pd.DatetimeIndex) -> dict:
    """Weights now, given drift since the last quarter-end reset."""
    q = days.to_period("Q")
    i0 = max((i for i in range(len(days) - 1) if q[i] != q[i + 1]), default=0)
    v = {k: mix[k] * float((1 + rets.loc[days[i0 + 1:], k]).prod()) for k in mix}
    t = sum(v.values())
    return {k: x / t * 100 for k, x in v.items()}


def next_month_end(d: date, month_end: Callable) -> date:
    import market_time as mt
    x = d + timedelta(days=1)
    while not (mt.is_trading_day(x) and month_end(x)):
        x += timedelta(days=1)
    return x


# ── record ──────────────────────────────────────────────────────────────────

def build(closes: dict, cpi: pd.Series, mix_nav: Optional[pd.DataFrame], expected: Optional[date], decided: Optional[dict] = None,
          start: str = RECORD_START, booked: tuple = (), month_end: Optional[Callable] = None, is_session: Optional[Callable] = None) -> dict:
    """{'status', 'nav', 'pay'}; status['error'] set (and nothing else usable) when the held book cannot be booked."""
    import hedge_lab as hl
    import market_time as mt
    import mix_book as mb
    month_end, is_session = month_end or mb.is_month_end, is_session or mt.is_trading_day
    S = {"version": VERSION, "error": None, "warnings": [], "start": start, "held_line": HELD, "started": False, "last_bar": None,
         "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
         "target": {FUND[k]: w for k, w in il.MIXES[HELD].items()}, "decided": dict(decided or {})}
    empty = {"status": S, "nav": pd.DataFrame(), "pay": pd.DataFrame()}

    def fail(msg):
        S["error"] = msg
        return empty

    if expected is None:
        return fail("the session calendar is unavailable")
    cut, d0 = pd.Timestamp(expected), pd.Timestamp(start)
    px = {t: (lambda x: x[x.index <= cut])(hl._norm(s)) for t, s in closes.items() if s is not None and len(s)}
    held = [FUND[k] for k in il.MIXES[HELD]]
    late = [t for t in held if t not in px or not len(px[t]) or px[t].index[-1] < cut]
    if late:
        return fail(f"no {expected} close for {', '.join(late)}")
    S["last_bar"] = expected.isoformat()
    if expected < d0.date():
        S["next_payment"] = next_month_end(d0.date(), month_end).isoformat()
        return empty
    S["started"] = True
    # the calendar is every session since the start; a held fund missing one stops the run
    cal, shut, x = [], [], d0.date()
    while x <= expected:
        if is_session(x):
            have = [t for t in held if pd.Timestamp(x) in px[t].index]
            other = any(pd.Timestamp(x) in s.index for s in px.values()) or x.isoformat() in booked \
                or (mix_nav is not None and pd.Timestamp(x) in mix_nav.index)
            if len(have) == len(held):
                cal.append(pd.Timestamp(x))
            elif have or other or x in (d0.date(), expected):
                return fail(f"no {x} close for {', '.join(t for t in held if t not in have)}")
            else:
                S["warnings"].append(f"no fund has a {x} close: treated as an unscheduled market closure")
                shut.append(x)
        x += timedelta(days=1)
    days = pd.DatetimeIndex(cal)
    rets = pd.DataFrame(index=days)
    for k, t in FUND.items():
        if t in px:
            rets[k] = px[t].reindex(days).pct_change(fill_method=None).fillna(0.0) if px[t].reindex(days).notna().all() else np.nan
    if mix_nav is not None and "O11" in mix_nav:
        o = mix_nav["O11"].reindex(days)
        rets["O11"] = o.pct_change(fill_method=None).fillna(0.0) if o.notna().all() else np.nan
    limit = {k: il.MAX_MOVE[k] for k in FUND}
    wild = {k: rets[k].abs().idxmax() for k in limit if k in rets and rets[k].notna().all() and rets[k].abs().max() > limit[k]}
    for k, d in wild.items():
        if k in il.MIXES[HELD]:
            return fail(f"{FUND[k]} moved {rets.at[d, k]:+.1%} on {d.date()}: more than is believable, so a bad price is likely")
        S["warnings"].append(f"{FUND[k]} moved {rets.at[d, k]:+.1%} on {d.date()}: a bad price is likely, so the lines that use it are left out")
        rets[k] = np.nan
    # a finished month pays at the last session it really had; the current one only at its scheduled last session
    ms = days.to_period("M")
    done = [d for i, d in enumerate(days) if i == 0 or (ms[i] != ms[i + 1] if i + 1 < len(days) else month_end(d.date()))]
    nav, pay_rows = pd.DataFrame(index=days), []
    S["lines"] = {}
    for ln in LINES:
        mix = il.MIXES[ln]
        lack = [k for k in mix if k not in rets or rets[k].isna().any()]
        if lack:
            S["warnings"].append(f"{WORDS[ln]} is not shown: no complete data for {', '.join(FUND.get(k, k) for k in lack)}")
            continue
        u = il.unit_nav(rets, mix, days)
        me = pd.Series([u[d] for d in done], index=pd.PeriodIndex(done, freq="M"))
        dec = S["decided"].setdefault(ln, {})
        try:
            rows, w, pay = pay_ledger(me, cpi, dec)
        except Missing as e:
            if ln == HELD:
                return fail(str(e))
            S["warnings"].append(f"{WORDS[ln]} is not shown: {e}")
            continue
        for r in rows:
            after_it = days[-1] > next(d for d in done if str(d.to_period("M")) == r["month"])
            near = any(0 <= (pd.Timestamp(z).to_period("M") - pd.Period(r["month"], "M")).n + 1 <= 1 for z in shut)     # its month or the one before
            if r["note"] and after_it and not near:
                dec.setdefault(r["month"], r["rate"])
        # PAY day by day: between paydays the balance moves with the mix
        after = pd.Series([1.0] + [r["value_after"] for r in rows], index=done)
        base = after.reindex(days).ffill() / pd.Series([u[d] for d in done], index=done).reindex(days).ffill()
        nav[ln + "_BUILD"], nav[ln + "_PAY"] = u * START_USD, u * base * START_USD
        pay_rows += [{"line": ln, "month": r["month"], "paid": round(r["paid"] * START_USD, 2),
                      "value_after": round(r["value_after"] * START_USD, 2), "note": r["note"]} for r in rows]
        now, val = days[-1].to_period("M"), float(nav[ln + "_PAY"].iloc[-1])
        dfl = deflator(cpi, done[0].to_period("M"), now)
        S["lines"][ln] = {
            "word": WORDS[ln], "build": round(float(nav[ln + "_BUILD"].iloc[-1]), 2), "pay_value": round(val, 2),
            "paid_total": round(sum(r["paid"] for r in rows) * START_USD, 2), "paychecks": len(rows),
            "check": round(pay * START_USD, 2), "check_pct_of_book": round(12 * pay * START_USD / val * 100, 2) if val else None,
            "drop_now": round(float(u.iloc[-1] / u.max() - 1) * 100, 2), "worst_drop": round(il.max_dd(u) * 100, 2),
            "check_real_pct": round(pay / (il.RATE / 12) / dfl[0] * 100, 1) if dfl else None,
            "value_real_pct": round(val / START_USD / dfl[0] * 100, 1) if dfl else None}
        if ln == HELD:
            S["holds"] = {FUND[k]: round(x_, 2) for k, x_ in drifted(rets, mix, days).items()}
            S["cpi_asof"] = dfl[1] if dfl else None
    h = S["lines"][HELD]
    if h["worst_drop"] <= DROP_LIMIT:
        S["warnings"].append(f"Book C has fallen {h['worst_drop']:.1f}%: past your 20% limit")
    elif h["drop_now"] <= DROP_WARN:
        S["warnings"].append(f"Book C is {abs(h['drop_now']):.1f}% below its high (your limit is 20%)")
    S["next_payment"] = next_month_end(expected, month_end).isoformat()
    S["next_review"] = f"January {max(done[0].year + 2 if done[0].month == 12 else done[0].year + 1, expected.year + (0 if expected.month == 1 and not month_end(expected) else 1))}"
    return {"status": S, "nav": nav.round(2), "pay": pd.DataFrame(pay_rows, columns=["line", "month", "paid", "value_after", "note"])}


def render_md(S: dict) -> str:
    L = [f"# Book C — INCOME (paper only) {VERSION}", "", "Separate from Book A and Book B. $100,000 on paper, no real money.", ""]
    if S.get("error"):
        L += [f"**DATA FAILURE — nothing booked:** {S['error']}", ""]
    L += [f"- Note: {w}" for w in S.get("warnings") or []]
    if S.get("lines"):
        L += ["- Holds: " + ", ".join(f"{k} {v:g}%" for k, v in S["holds"].items()), "",
              "| Line | Growing (nothing withdrawn) | Paying: value | Paid so far | Monthly check | Check as % of book | Worst fall |",
              "|---|---|---|---|---|---|---|"]
        L += [f"| {x['word']} | ${x['build']:,.0f} | ${x['pay_value']:,.0f} | ${x['paid_total']:,.0f} | ${x['check']:,.2f} | {x['check_pct_of_book']}% | {x['worst_drop']}% |"
              for x in S["lines"].values()]
    elif not S.get("error"):
        L += [f"- The record starts at the {S['start']} close. It will hold " + ", ".join(f"{k} {v:g}%" for k, v in S["target"].items()) + "."]
    ok = [t for t, g in (S.get("funds") or {}).items() if g.get("eligible") and not g.get("stale")]
    if S.get("funds"):
        L += ["", f"Income funds eligible (as of {S.get('funds_asof')}): {', '.join(ok) or 'none of ' + str(len(S['funds']))}."]
    return "\n".join(L) + "\n\n*Research, not personalized advice.*\n"


# ── inputs and saving ───────────────────────────────────────────────────────

def _json(p: Path) -> Optional[dict]:
    try:
        return json.loads(p.read_text())
    except Exception:
        return None


def _put(p: Path, obj: dict) -> None:
    """Written whole or not at all: this file holds the recorded reviews."""
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=2, default=float))
    os.replace(tmp, p)


def get_cpi(get, key: str, path: Path, pause: float = 5.0) -> tuple:
    """(monthly CPI, warning). FRED first; the saved copy if FRED fails. Raises only when neither exists."""
    import pilot_lab as pl
    try:
        return il.fill_cpi(pl.load_fred(il.CPI, get, key, pause)), None
    except Exception as e:
        s = pd.read_csv(path, index_col=0)["cpi"]
        s.index = pd.PeriodIndex(s.index, freq="M")
        return s, f"consumer prices could not be updated ({type(e).__name__}); using those saved to {s.index[-1]}"


def get_yields(get, key: str, pause: float = 5.0) -> dict:
    import pilot_lab as pl
    out = {}
    for k in YIELDS:
        try:
            s = pl.load_fred(k, get, key, pause)
            out[k] = {"pct": float(s.iloc[-1]), "date": s.index[-1].date().isoformat()}
        except Exception as e:
            print(f"[income_book] {k} unavailable ({type(e).__name__})")
    return out


def get_funds(fetch: Callable, raw: Callable, expected: date, budget: float = 120.0) -> dict:
    """The fund gate of income_lab for the 12 income funds, on their whole lives."""
    import hedge_lab as hl
    names = sorted(set(il.FUNDS) | set(il.FUNDS.values()) | {"SGOV", "BIL", "^IRX"})
    c = {t: (lambda x: x[x.index <= pd.Timestamp(expected)])(hl._norm(s)) for t, s in fetch(names, start="2013-12-01").items()}
    cal = c["SPY"].index
    r, _ = hl.splice(c, {"BILL": il.CHAINS["BILL"]}, cal)
    f = il.funds_table(c, cal, r["BILL"])
    if not any("fund" in g for g in f.values()):
        raise ValueError("no fund has data")
    un, end = {}, time.monotonic() + budget                        # payouts are a column, not a rule: they give way to the clock
    for t in sorted(il.FUNDS):
        if time.monotonic() < end:
            un.update(raw([t], start="2013-12-01"))
    pays = il.payouts(c, un, il.FUNDS)
    for t in f:
        f[t]["payout"] = pays.get(t)
    return f


def save(res: dict, cpi: Optional[pd.Series], expected: Optional[date], out_dir: Path = OUT_DIR, log_dir: Path = LOG_DIR) -> str:
    """'saved', 'kept' (a failed or poorer re-run of a session already booked) or 'failed' (last good record kept)."""
    S, prev = res["status"], _json(out_dir / "status.json") or {}
    same = bool(prev) and not prev.get("error") and expected and prev.get("last_bar") == expected.isoformat()
    if same and S["error"]:
        return "kept"
    if same and res["nav"].shape[0]:                               # a watch-only line lost by a re-run keeps its booked figures
        gone = [k for k in prev.get("lines") or {} if k not in S["lines"]]
        try:
            old = pd.read_csv(out_dir / "nav.csv", index_col=0, parse_dates=True)
            op = pd.read_csv(out_dir / "paychecks.csv", keep_default_na=False)
            cols = lambda k: [k + "_BUILD", k + "_PAY"]
            if gone and old.index.equals(pd.DatetimeIndex(res["nav"].index)):
                for k in [k for k in gone if set(cols(k)) <= set(old)]:
                    S["lines"][k] = prev["lines"][k]
                    res["nav"][cols(k)] = old[cols(k)]
                    res["pay"] = pd.concat([res["pay"], op[op["line"] == k]], ignore_index=True)
                    S["warnings"] = [w for w in S["warnings"] if not w.startswith(WORDS[k])] + [f"{WORDS[k]} is kept from an earlier run of this session"]
                S["lines"] = {k: S["lines"][k] for k in LINES if k in S["lines"]}
                res["nav"] = res["nav"][[c for k in LINES if k in S["lines"] for c in cols(k)]]
        except Exception as e:
            print(f"[income_book] watch-only lines {gone} not carried over ({type(e).__name__})")
    out_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    if S["error"]:
        keep = {**prev, "error": S["error"], "error_at": S["generated_at"], "version": VERSION}
        _put(out_dir / "status.json", keep)
        (log_dir / "latest.md").write_text(render_md({**S, "lines": None, "warnings": []}))
        return "failed"
    if len(res["nav"]):
        res["nav"].to_csv(out_dir / "nav.csv", index_label="date")
        res["pay"].to_csv(out_dir / "paychecks.csv", index=False)
    if cpi is not None:
        cpi[cpi.index >= pd.Period("2026-11", "M")].rename("cpi").rename_axis("month").to_csv(out_dir / "cpi.csv")
    (log_dir / "latest.md").write_text(render_md(S))
    _put(out_dir / "status.json", S)
    return "saved"


def main(fetch: Optional[Callable] = None, get=None, raw: Optional[Callable] = None, expected: Optional[date] = None, key: Optional[str] = None,
         out_dir: Path = OUT_DIR, log_dir: Path = LOG_DIR, mix_dir: Path = MIX_DIR, pause: float = 1.0, **kw) -> int:
    import engine_shadow as es
    import hedge_lab as hl
    expected = expected or es.expected_session()
    fetch, get, raw = fetch or hl.yf_fetch, Quick(get or _http), raw or il.raw_fetch
    key = os.environ.get("FRED_API_KEY", "").strip() if key is None else key
    prev = _json(out_dir / "status.json")
    if not isinstance(prev, dict) and (out_dir / "status.json").exists():
        print("[income_book] status.json is unreadable: restore it from its GitHub history (it holds the recorded reviews). Nothing written.")
        return 1
    prev = prev or {}
    cpi, warn = None, None
    try:
        cpi, warn = get_cpi(get, key, out_dir / "cpi.csv", pause)
    except Exception as e:
        warn = f"consumer prices unavailable ({type(e).__name__}); inflation-adjusted figures are not shown"
    ms, mix_nav = _json(mix_dir / "status.json") or {}, None
    if expected and not ms.get("error") and ms.get("last_bar") == expected.isoformat():
        try:
            mix_nav = pd.read_csv(mix_dir / "nav.csv", index_col=0, parse_dates=True)
        except Exception as e:
            print(f"[income_book] Book B's record unreadable ({type(e).__name__})")
    try:
        booked = tuple(pd.read_csv(out_dir / "nav.csv", usecols=[0]).iloc[:, 0].astype(str).str[:10])
    except Exception:
        booked = ()
    closes = fetch(sorted(FUND.values()), start=FETCH_START)
    res = build(closes, cpi if cpi is not None else pd.Series(dtype=float, index=pd.PeriodIndex([], freq="M")), mix_nav, expected,
                prev.get("decided"), booked=booked, **kw)
    S = res["status"]
    if warn and not S["error"]:
        S["warnings"].append(warn)
    for k in ("yields", "funds", "funds_asof"):
        S[k] = prev.get(k) or {} if k != "funds_asof" else prev.get(k)
    how = save(res, cpi, expected, out_dir, log_dir)               # the held book is safe before anything optional is fetched
    if how == "saved":
        y = get_yields(get, key, pause)
        S["yields"] = {**S["yields"], **y}
        save(res, cpi, expected, out_dir, log_dir)
        if S["funds_asof"] != S["last_bar"]:                       # once a session; a failure keeps the last list and its date
            try:
                new = get_funds(fetch, raw, expected)
                lost = [t for t, g in new.items() if "fund" not in g and "fund" in (S["funds"].get(t) or {})]
                S["funds"] = {**new, **{t: {**S["funds"][t], "stale": S["funds"][t].get("stale") or S["funds_asof"]} for t in lost}}
                S["funds_asof"] = S["last_bar"]                     # a fund that failed keeps its last figures, with their own date
                if lost:
                    S["warnings"].append(f"the fund watch list could not update {', '.join(lost)}")
            except Exception as e:
                S["warnings"].append(f"the fund watch list was not updated ({type(e).__name__}); it is as of {S['funds_asof'] or 'never'}")
        how = save(res, cpi, expected, out_dir, log_dir)
    print(f"[income_book] {VERSION} {how}: " + json.dumps({k: v for k, v in S.items() if k != "funds"}, default=str)[:1500])
    return 1 if how == "failed" else 0


# ── selftest (offline) ──────────────────────────────────────────────────────

def selftest() -> dict:
    import contextlib
    import io
    import tempfile
    f: list = []

    def ck(ok, msg):
        if not ok:
            f.append(msg)

    ck(il.MIXES["I0"] == {"NOTE": 50, "TIPS": 50} and HELD == "I0" and RECORD_START == "2026-12-31" and START_USD == 1e5
       and FUND == {"NOTE": "VGIT", "TIPS": "SCHP", "BILL": "SGOV", "SPY": "SPY"}, "the holding decided by the test")
    # the paycheck equals income_lab's on random paths, from every start month
    rng = np.random.default_rng(4)
    for k in range(60):
        s0 = pd.Period("2000-01", "M") + k
        ix = pd.period_range(s0, periods=121, freq="M")
        v = np.exp(np.cumsum(np.r_[0, rng.normal(.002, .03, 120)]))
        c = np.exp(np.cumsum(np.r_[0, rng.normal(.002, .003, 120)]))
        a = il.pay_path(v, c, s0.month)
        rows, w, _ = pay_ledger(pd.Series(v, ix), pd.Series(c, ix))
        real = sum(r["paid"] / (c[i + 1] / c[0]) for i, r in enumerate(rows))
        if abs(real - a["paid"]) > 1e-9 or abs(w / (c[-1] / c[0]) - a["end"]) > 1e-9 \
                or sum("cut" in r["note"] for r in rows) != a["cuts"] or sum("skipped" in r["note"] for r in rows) != a["skips"]:
            f.append(f"the paycheck must equal income_lab.pay_path (start {s0})")
            break
    # a real calendar from the real start date, two years of made-up prices
    import market_time as mt
    ses = [d for d in pd.bdate_range("2026-11-02", "2028-06-30") if mt.is_trading_day(d.date())]
    ix = pd.DatetimeIndex(ses)
    mk = lambda m, s, seed: pd.Series(50 * np.exp(np.cumsum(np.random.default_rng(seed).normal(m, s, len(ix)))), index=ix)
    cl = {"VGIT": mk(1e-4, .003, 1), "SCHP": mk(1e-4, .003, 2), "SGOV": mk(1.8e-4, 1e-5, 3), "SPY": mk(4e-4, .01, 4)}
    o11 = pd.DataFrame({"O11": mk(3e-4, .006, 5)})["2026-12-23":]
    cpi = pd.Series(300 * 1.0025 ** np.arange(60), index=pd.period_range("2024-01", periods=60, freq="M"))
    B = lambda x, c=cl, p=cpi, o=o11, **k: build(c, p, o, date.fromisoformat(x), **k)
    r = B("2026-12-30")
    ck(not r["status"]["error"] and not r["status"]["started"] and r["status"]["target"] == {"VGIT": 50, "SCHP": 50} and not len(r["nav"])
       and r["status"]["next_payment"] == "2027-01-29", f"before the start: {r['status']}")
    r = B("2026-12-31")
    ck(r["status"]["started"] and r["status"]["lines"]["I0"]["build"] == 1e5 and r["status"]["lines"]["I0"]["pay_value"] == 1e5
       and not len(r["pay"]) and r["status"]["holds"] == {"VGIT": 50.0, "SCHP": 50.0}, "day one: $100,000, nothing paid")
    r = B("2027-01-28")
    ck(not len(r["pay"]) and np.allclose(r["nav"]["I0_BUILD"], r["nav"]["I0_PAY"]), "no paycheck before the month's last session")
    r = B("2027-01-29")
    x = cl["VGIT"]["2027-01-29"] / cl["VGIT"]["2026-12-31"] * .5 + cl["SCHP"]["2027-01-29"] / cl["SCHP"]["2026-12-31"] * .5
    ck(len(r["pay"]) == 3 and r["pay"]["paid"].tolist() == [333.33] * 3 and abs(r["nav"]["I0_BUILD"].iloc[-1] - x * 1e5) < .01
       and abs(r["nav"]["I0_PAY"].iloc[-1] - (x * 1e5 - 1e5 * .04 / 12 * 1.0005)) < .01, f"first paycheck: {r['pay'].to_dict('records')}")
    ck(r["status"]["lines"]["I0"]["check_pct_of_book"] == round(4000 / r["status"]["lines"]["I0"]["pay_value"] * 100, 2)
       and r["status"]["next_payment"] == "2027-02-26" and r["status"]["next_review"] == "January 2028", f"{r['status']['next_payment']} {r['status']['next_review']}")
    r = B("2027-02-01")
    g = r["nav"].iloc[-1] / r["nav"].iloc[-2]
    ck(abs(g["I0_PAY"] / g["I0_BUILD"] - 1) < 1e-6 and len(r["pay"]) == 3, "between paydays both versions move together")
    r = B("2028-02-15")
    p0 = r["pay"][r["pay"]["line"] == "I0"].reset_index(drop=True)
    ck(len(p0) == 13 and (p0["note"][:12] == "").all() and p0["month"].iloc[12] == "2028-01" and p0["note"][12] != "", "one review, in January 2028")
    u = r["nav"]["I0_BUILD"] / 1e5
    me = u.groupby(u.index.to_period("M")).last()[:"2028-01"]
    c_ = cpi.reindex(me.index)
    ck(abs(p0["paid"].iloc[-1] - round(pay_ledger(me, c_)[0][-1]["paid"] * 1e5, 2)) < .011, "saved figures match the rule")
    dec = r["status"]["decided"]["I0"]
    ck(list(dec) == ["2028-01"], f"the review is recorded: {dec}")
    r2 = B("2028-02-15", decided={"I0": {"2028-01": .05 / 12}})
    q0 = r2["pay"][r2["pay"]["line"] == "I0"]
    ck(q0["paid"].iloc[-1] == round(1e5 * .05 / 12, 2) and "as recorded" in q0["note"].iloc[-1] and r2["status"]["decided"]["I0"] == {"2028-01": .05 / 12},
       "a review already made is never rewritten")
    ck(r["status"]["cpi_asof"] == "2028-02" and B("2027-03-15", p=cpi[:"2027-01"])["status"]["cpi_asof"] == "2027-01", "real figures say which month they use")
    slow = Quick(lambda url, timeout: b"x", budget=-1)
    try:
        slow("u")
        f.append("FRED has a time budget")
    except TimeoutError:
        pass
    try:
        Quick(_http)("http://127.0.0.1:9/")                         # the real reader takes the call Quick makes
    except OSError:
        pass
    jan = {k_: v_.drop(pd.Timestamp("2028-01-31")) for k_, v_ in cl.items()}
    ck(B("2028-02-15", jan, o=o11.drop(pd.Timestamp("2028-01-31")))["status"]["decided"]["I0"] == {}, "no review is recorded beside a day treated as closed")
    # rebalance at quarter ends, drift between
    hh = B("2027-03-31")["status"]["holds"]
    ck(hh != {"VGIT": 50.0, "SCHP": 50.0} and abs(sum(hh.values()) - 100) < .02, "weights drift inside a quarter")
    rr = pd.DataFrame({"NOTE": [0, .1, 0, .1], "TIPS": [0, 0, 0, 0.0]}, index=pd.DatetimeIndex(["2027-03-30", "2027-03-31", "2027-04-01", "2027-04-02"]))
    ck(abs(drifted(rr, il.MIXES["I0"], rr.index)["NOTE"] - 55 / 105 * 100) < 1e-9, "drift counts from the last quarter end")
    # data failures
    no = lambda t, d: {**cl, t: cl[t].drop(pd.Timestamp(d))}
    ck("SCHP" in (B("2027-02-10", no("SCHP", "2027-02-10"))["status"]["error"] or ""), "tonight's close missing: stop")
    ck("VGIT" in (B("2027-02-10", no("VGIT", "2027-01-20"))["status"]["error"] or ""), "a session missing from one held fund: stop")
    ck((B("2028-02-15", p=cpi[:"2027-10"])["status"]["error"] or "").startswith("the 2028-01 review"), "no November figure, no review, nothing booked")
    ck(not B("2027-12-15", p=cpi[:0])["status"]["error"] and B("2027-12-15", p=cpi[:0])["status"]["lines"]["I0"]["check_real_pct"] is None,
       "without consumer prices the book still runs outside the review")
    r = B("2027-02-10", no("SPY", "2027-01-20"), o=None)
    ck(not r["status"]["error"] and set(r["status"]["lines"]) == {"I0"} and len(r["status"]["warnings"]) == 2, "watch-only lines never block the held book")
    shut = {k: v.drop(pd.Timestamp("2027-01-20")) for k, v in cl.items()}
    ck(not B("2027-02-10", shut, o=None)["status"]["error"], "a day no fund traded is a closure")
    slide = lambda n: {**cl, **{t: cl[t] * .98 ** np.clip(ix.searchsorted(ix) - ix.get_loc(pd.Timestamp("2027-02-05")), 0, n) for t in ("VGIT", "SCHP")}}
    ck("past your 20% limit" in " ".join(B("2027-04-15", slide(14))["status"]["warnings"]), "the 20% limit is flagged")
    ck("below its high" in " ".join(B("2027-04-15", slide(9))["status"]["warnings"]), "a 15% fall is flagged")
    # review findings
    dent = lambda t, d, x_: {**cl, t: cl[t].where(cl[t].index != pd.Timestamp(d), cl[t] * x_)}
    ck("SCHP moved" in (B("2028-01-31", dent("SCHP", "2028-01-31", .4))["status"]["error"] or ""), "an unbelievable move in a held fund stops the run")
    ck(set(B("2027-03-10", dent("SPY", "2027-02-03", .7))["status"]["lines"]) == {"I0", "I5"}, "and drops a watch-only line")
    ck(any("SGOV moved" in w for w in B("2027-03-10", dent("SGOV", "2027-02-03", .98))["status"]["warnings"]), "a rejected price is named")
    ck(B("2028-01-31")["status"]["decided"]["I0"] == {} and list(B("2028-02-01")["status"]["decided"]["I0"]) == ["2028-01"], "a review is recorded the session after it is made")
    two = {**cl, **{t: cl[t].drop(pd.Timestamp("2027-01-29")) for t in ("VGIT", "SCHP")}}
    ck("2027-01-29" in (B("2027-02-01", two)["status"]["error"] or ""), "both held funds missing on a day others traded is a data failure")
    allgone = {k_: v_.drop(pd.Timestamp("2027-01-29")) for k_, v_ in cl.items()}
    ck("2027-01-29" in (B("2027-02-01", allgone, o=None, booked=("2027-01-29",))["status"]["error"] or ""), "a session booked before is never a closure")
    ck("2027-01-29" in (B("2027-02-01", allgone, booked=())["status"]["error"] or ""), "nor is one that Book B booked")
    r = B("2027-02-01", allgone, o=o11.drop(pd.Timestamp("2027-01-29")))
    ck(not r["status"]["error"] and r["pay"]["month"].tolist() == ["2027-01"] * len(r["status"]["lines"]) and len(r["pay"]) >= 1, "a month whose last day turns out closed still pays")
    # end to end: files, keep rules, saved CPI, funds
    csv = ("observation_date,CPIAUCNS\n" + "\n".join(f"{p.start_time.date()},{x:.4f}" for p, x in cpi[:"2026-11"].items())).encode()
    yl = b"observation_date,%s\n2026-12-23,2.71\n2026-12-24,.\n"

    def get(url, *a, **k):
        for s in YIELDS:
            if s in url:
                return yl % s.encode()
        return csv
    lng = pd.bdate_range("2013-12-02", "2027-02-26")
    big = {t: pd.Series(100 * np.exp(np.cumsum(np.random.default_rng(i).normal(3e-4, .01, len(lng)))), index=lng)
           for i, t in enumerate(sorted(set(il.FUNDS) | set(il.FUNDS.values()) | {"BIL"}))}
    calls = []

    def fetch(ts, start=None):
        calls.append(len(ts))
        return {t: (cl[t] if start == FETCH_START else {**big, "SGOV": big["BIL"]}.get(t)) for t in ts if t in {**big, "SGOV": 0, **cl}}
    raw = lambda ts, start=None: {t: big[t] / 1.05 ** (np.arange(len(lng)) / 261) for t in ts}
    with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
        T = Path(td)
        (T / "mix").mkdir()
        o11.to_csv(T / "mix/nav.csv")
        mixok = lambda d: (T / "mix/status.json").write_text(json.dumps({"error": None, "last_bar": d}))
        go = lambda d, ft=fetch, g=get: main(ft, g, raw, date.fromisoformat(d), "", T / "o", T / "l", T / "mix", 0.0)
        J = lambda: json.loads((T / "o/status.json").read_text())
        mixok("2027-02-10")
        ck(go("2027-02-10") == 0 and set(J()["lines"]) == set(LINES), "a clean night books all three lines")
        s = J()
        ck(s["yields"]["DFII5"] == {"pct": 2.71, "date": "2026-12-23"} and len(s["funds"]) == 12 and s["funds_asof"] == "2027-02-10"
           and abs(s["funds"]["QYLD"]["payout"] - .05) < .002, f"yields and funds: {s['yields']} {s['funds_asof']}")
        before, n = {p.name: p.read_text() for p in (T / "o").glob("*")}, len(calls)
        mixok("2027-02-09")
        ck(go("2027-02-10") == 0 and set(J()["lines"]) == set(LINES) and len(calls) == n + 1 and not any("not shown" in w for w in J()["warnings"]) and any("kept from an earlier run" in w for w in J()["warnings"])
           and all((T / "o" / x).read_text() == before[x] for x in ("nav.csv", "paychecks.csv")), "a re-run without Book B keeps the line it booked; funds are read once a session")
        fix = lambda ts, start=None: {k: (v * np.where(v.index == pd.Timestamp("2027-02-10"), 1.01, 1) if k == "SCHP" and start == FETCH_START else v) for k, v in fetch(ts, start).items()}
        ck(go("2027-02-10", fix) == 0 and J()["lines"]["I0"]["build"] > json.loads(before["status.json"])["lines"]["I0"]["build"] + 300 and "I5" in J()["lines"], "and a corrected price still gets in")
        go("2027-02-10")
        before = {p.name: p.read_text() for p in (T / "o").glob("*")}
        gone = lambda ts, start=None: {k: v for k, v in fetch(ts, start).items() if k != "SCHP"}
        ck(go("2027-02-10", gone) == 0 and {p.name: p.read_text() for p in (T / "o").glob("*")} == before, "a failed re-run changes nothing")
        ck(go("2027-02-11", gone) == 1 and "SCHP" in J()["error"] and J()["last_bar"] == "2027-02-10" and (T / "o/nav.csv").read_text() == before["nav.csv"],
           "a failed night keeps the last good record and says so")
        boom = lambda url, *a, **k: (_ for _ in ()).throw(OSError("net"))
        ck(go("2027-02-11", g=boom) == 0 and J()["error"] is None and any("could not be updated" in w for w in J()["warnings"])
           and J()["yields"] == s["yields"] and J()["cpi_asof"] == "2026-11", "without FRED: saved prices and yields, with a note")
        bad = lambda ts, start=None: fetch(ts, start) if start == FETCH_START else {}
        ck(go("2027-02-12", bad) == 0 and J()["funds_asof"] == "2027-02-11" and any("watch list" in w for w in J()["warnings"]), "the fund list keeps its date when it fails")
        few = lambda ts, start=None: {k: v for k, v in fetch(ts, start).items() if start == FETCH_START or k != "SPYI"}
        ck(go("2027-02-12", few) == 0 and "fund" in J()["funds"]["SPYI"] and J()["funds_asof"] == "2027-02-12" and J()["funds"]["SPYI"]["stale"] == "2027-02-11"
           and "stale" not in J()["funds"]["QQQI"] and any("SPYI" in w for w in J()["warnings"]), "a fund that fails keeps its last figures and their date")
        go("2027-02-16")
        ck("stale" not in J()["funds"]["SPYI"] and J()["funds_asof"] == "2027-02-16", "and is read again the next session")

        def dies(ts, start=None):
            if start != FETCH_START:
                raise SystemExit("killed")
            return fetch(ts, start)
        try:
            go("2027-02-17", dies)
        except SystemExit:
            pass
        ck(J()["last_bar"] == "2027-02-17" and "I0" in J()["lines"], "the held book is saved before the optional fetches")
        ck(pd.read_csv(T / "o/cpi.csv")["month"].iloc[0] == "2026-11", "consumer prices are kept from the start")
        keep_ = (T / "o/status.json").read_text()
        for junk in ("{broken", "[]"):
            (T / "o/status.json").write_text(junk)
            ck(go("2027-02-18") == 1 and (T / "o/status.json").read_text() == junk, "an unreadable record is never overwritten")
        (T / "o/status.json").write_text(keep_)
        mixok("2027-02-17")
        ck(go("2027-02-19") == 0 and "I5" not in J()["lines"] and "I0" in J()["lines"], "Book B's record from another night is not used")
        md = (T / "l/latest.md").read_text()
        ck("Safe bonds (held)" in md and "paper only" in md, "report")
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        res = selftest()
        print(json.dumps(res, indent=2))
        sys.exit(0 if res["ok"] else 1)
    sys.exit(main())
