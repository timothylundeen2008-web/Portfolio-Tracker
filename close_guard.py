"""close_guard.py  (v1.0 — 2026-12-08)

Is the daily close we trade on still the official 4 PM close?

Every engine rule (200-day averages, "2 closes", the credit gate's ETF side) and every model-book return is
built from Yahoo's DAILY bar Close. With 23/5 trading (Nasdaq and NYSE Arca from 2026-12-06), a vendor could
start reporting an after-hours or night-session price as the day's close; every signal would then shift
silently. This guard compares, for the engine's tickers, the session's daily Close with the last REGULAR-
session 1-minute price before the close (15:59 bar, 12:59 on early-close days).

- Within TOL (0.25%): OK. The closing auction can differ from the 15:59 print by a few hundredths.
- Beyond TOL: MISMATCH. The report names the post-close price the daily close is nearest to (when one is),
  because that is what vendor contamination looks like.
- Daily row missing or blank (Yahoo blanks the close ~20:00 ET until early morning), or no intraday bars:
  NOT CHECKED. A gap is never read as OK or as a mismatch.

Runs as a step of the Watchdog workflow (each pass inside the 19:30-08:45 ET window); writes nothing to the
repo; opens one issue per session on a mismatch ("[CLOSE_GUARD] ..."; labels watchdog + alert). Display and
alert only: it never changes the engine or the book.

v1.0.1 (independent review, 2026-12-08): the 16:00 closing-auction bar is also an accepted reference (a
quad-witching cross can sit >0.25% from the 15:59 print); a post-close match is searched only from 16:01 on
day s to 04:00 the next day (never the next day's regular session); naive intraday timestamps are NOT
CHECKED rather than guessed; a daily row dated after the latest opened session is reported (market_time's
N113 clip already removes it from every engine read); on the escalation pass (>= 07:30 ET) a session still
NOT CHECKED opens an issue; main() can never fail the job; a daytime run checks today only from 16:15.

v1.0.2 (second review): the "could not verify" escalation fires only on the MORNING passes (07:30 to the
window's 08:45 end), never on evening passes, when Yahoo's blank close is normal; an empty intraday fetch is
named as such; a failure of the guard itself is written to the step summary as an error.

v1.0.3 (2026-12-26): when Yahoo's 1-minute bars stop before the final five minutes (SPY and GLD on the 12-24 early
close, issue #49), the 5-minute bars are tried; still missing = NOT CHECKED, as before.

v1.1 (N162, 2026-12-28): its issues @mention the owner (chain_watchdog.GitHub), and older ones are re-checked on
every pass. "Could not verify" closes when that session checks out, or when it is too old to re-check and the
latest session is OK. A MISMATCH closes only when that session's own close checks out; a good later session
never clears it.

Run:  python close_guard.py              (Actions)
      python close_guard.py --selftest
Research tooling, not personalized advice.
"""
from __future__ import annotations

import json
import math
import os
import sys
from datetime import date, datetime, time, timedelta, timezone
from typing import Callable, Optional

import market_time as mt

VERSION = "1.1"
TICKERS = ("SPY", "QQQ", "GLD", "TLT")          # the engine's signals and the Defense sleeves
TOL = 0.0025                                     # 0.25%


def _fetch_daily(t: str):
    import yfinance as yf
    return yf.Ticker(t).history(period="10d", interval="1d", auto_adjust=False)


def _fetch_1m(t: str):
    import yfinance as yf
    return yf.Ticker(t).history(period="5d", interval="1m", prepost=True, auto_adjust=False)


def _fetch_5m(t: str):
    import yfinance as yf
    return yf.Ticker(t).history(period="5d", interval="5m", prepost=True, auto_adjust=False)


def _num(x) -> Optional[float]:
    try:
        v = float(x)
    except Exception:
        return None
    return v if math.isfinite(v) and v > 0 else None


def _to_et(ix):
    """tz-aware -> ET. Naive timestamps are ambiguous (UTC or exchange-local by yfinance version): None."""
    if len(ix) == 0 or getattr(ix, "tz", None) is None:
        return None
    return ix.tz_convert(mt.ET)


ESCALATE_FROM = time(7, 30)


def check_one(t: str, s: date, daily, bars, now: Optional[datetime] = None, bar_minutes: int = 1) -> dict:
    """One ticker. status: OK | MISMATCH | NOT CHECKED."""
    row = {"ticker": t, "status": "NOT CHECKED", "daily": None, "close_4pm": None, "diff_pct": None, "note": ""}
    try:
        d = daily[[str(ix)[:10] == s.isoformat() for ix in daily.index]]
        dc = _num(d["Close"].iloc[-1]) if len(d) else None
    except Exception:
        dc = None
    if dc is None:
        row["note"] = "daily close for the session not posted (or blank)"
        return row
    row["daily"] = round(dc, 4)
    try:                                              # a row for a session that has not opened (23/5 night)
        lo = mt.latest_opened_session(now) if now else None
        fut = [str(ix)[:10] for ix in daily.index if lo and str(ix)[:10] > lo.isoformat()]
        if fut:
            row["future_rows"] = fut
    except Exception:
        pass
    try:
        ct = mt.close_time(s)
        if bars is None or len(bars) == 0:
            row["note"] = "no intraday bars returned"
            return row
        ix = _to_et(bars.index)
        if ix is None:
            row["note"] = "intraday timestamps carry no time zone: not judged"
            return row
        open_t = datetime.combine(s, time(9, 30), tzinfo=mt.ET)
        close_t = datetime.combine(s, ct, tzinfo=mt.ET)
        night_end = datetime.combine(s + timedelta(days=1), time(4, 0), tzinfo=mt.ET)
        pairs = [(i, _num(c)) for i, c in zip(ix, bars["Close"])]
        reg = [(i, c) for i, c in pairs if c is not None and open_t <= i < close_t]
        auction = [c for i, c in pairs if c is not None and i == close_t]          # the 16:00 bar (the cross)
        post = [(i, c) for i, c in pairs if c is not None and close_t < i < night_end]
    except Exception as e:
        row["note"] = f"intraday bars unreadable: {type(e).__name__}"
        return row
    if not reg:
        row["note"] = "no regular-session intraday bars for the session"
        return row
    last_i, last_c = reg[-1]
    if last_i < close_t - timedelta(minutes=5):
        row["note"] = f"last regular bar is {last_i:%H:%M}, not the minute before the close"
        row["cut_short"] = True
        return row
    row["close_4pm"] = round(last_c, 4)
    diff = abs(dc / last_c - 1)
    row["diff_pct"] = round(diff * 100, 3)
    if diff <= TOL:
        row["status"] = "OK"
        return row
    if auction and bar_minutes > 1 and abs(dc / auction[-1] - 1) <= TOL:
        # a 16:00 five-minute bar runs to 16:05: its price may be the closing cross or an after-hours trade
        row["note"] = f"matches only the {ct:%H:%M} {bar_minutes}-minute bar, which also holds after-hours trades"
        return row
    if auction and abs(dc / auction[-1] - 1) <= TOL:
        row["status"] = "OK"
        row["note"] = f"matches the {ct:%H:%M} closing-auction bar ({auction[-1]:.2f})"
        return row
    row["status"] = "MISMATCH"
    if post:
        bi, bc = min(post, key=lambda p: abs(p[1] - dc))
        if abs(bc / dc - 1) <= TOL:                  # a real match, not merely nearer than the 4 PM print
            row["note"] = f"daily close matches a post-close price ({bi:%a %H:%M} ET, {bc:.2f}), not the 4 PM price"
            return row
    row["note"] = "daily close differs from the 4 PM price and matches no later print"
    return row


def check(s: date, fetch_daily: Callable = _fetch_daily, fetch_1m: Callable = _fetch_1m,
          tickers=TICKERS, now: Optional[datetime] = None, fetch_5m: Optional[Callable] = None) -> dict:
    rows = []
    for t in tickers:
        try:
            daily, bars = fetch_daily(t), fetch_1m(t)
        except Exception as e:
            rows.append({"ticker": t, "status": "NOT CHECKED", "daily": None, "close_4pm": None, "diff_pct": None,
                         "note": f"Yahoo could not be read: {type(e).__name__}"})
            continue
        row = check_one(t, s, daily, bars, now)
        if row.pop("cut_short", None):
            try:
                again = check_one(t, s, daily, (fetch_5m or _fetch_5m)(t), now, bar_minutes=5)
                if again["status"] != "NOT CHECKED":
                    again["note"] = (again["note"] + "; " if again["note"] else "") + "from 5-minute bars"
                    row = again
                elif not again.get("cut_short"):
                    row["note"] += f"; 5-minute bars: {again['note']}"
            except Exception as e:
                row["note"] += f"; 5-minute bars could not be read: {type(e).__name__}"
            row.pop("cut_short", None)
        rows.append(row)
    st = [r["status"] for r in rows]
    ok = False if "MISMATCH" in st else (True if st and all(x == "OK" for x in st) else None)
    return {"version": VERSION, "session": s.isoformat(), "ok": ok, "rows": rows,
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def render(r: dict) -> str:
    word = {True: "OK — the daily close is the official 4 PM close", False: "MISMATCH",
            None: "not fully checked (no daily close or intraday bars yet)"}[r["ok"]]
    L = [f"## Close guard — session {r['session']}: {word}", "",
         "| Ticker | Status | Daily close | Last 4 PM print | Diff % | Note |", "|---|---|---|---|---|---|"]
    for x in r["rows"]:
        L.append(f"| {x['ticker']} | {x['status']} | {x['daily']} | {x['close_4pm']} | {x['diff_pct']} | {x['note']} |")
    fut = sorted({d for x in r["rows"] for d in x.get("future_rows", [])})
    if fut:
        L += ["", f"Note: Yahoo also holds daily row(s) dated {', '.join(fut)} for a session that has not opened "
                  "(23/5 night trading). market_time's future-bar clip (N113) removes them from every engine read."]
    if r["ok"] is False:
        L += ["", "**What this blocks:** the engine's 200-day and 2-close reads, and the model book's return, are "
                  "built from the daily close. Until this is explained, treat any engine switch at this session's "
                  "close as unverified and check the official close (e.g. the exchange's closing price) by hand."]
    return "\n".join(L) + "\n"


def session_to_check(now: datetime) -> date:
    """The watchdog's night session inside its window; otherwise the latest session that has closed
    (so a daytime manual run still tests the last close)."""
    import chain_watchdog as cw
    now = mt.to_et(now)
    s = cw.night_session(now)
    if s is not None:
        return s
    d = now.date()
    settled = (datetime.combine(d, mt.close_time(d), tzinfo=mt.ET) + timedelta(minutes=15)).time()
    if mt.is_trading_day(d) and now.time() >= settled:
        return d
    return mt.last_trading_day(d - timedelta(days=1))


MISMATCH_TITLE = "[CLOSE_GUARD] Daily close for "
UNVERIFIED_TITLE = "[CLOSE_GUARD] Could not verify the 4 PM close for "
RECHECK_DAYS = 5            # Yahoo's 1-minute bars reach back about this many calendar days
MAX_RECHECKS = 3            # per pass


def recheck(latest: dict, gh, now: datetime, fetch_daily: Callable, fetch_1m: Callable) -> list:
    """Re-test the sessions of open close-guard issues and close what has cleared. Returns lines for the summary."""
    import chain_watchdog as cw
    out, n = [], 0
    def once(fn):                                      # each ticker is read once per pass, however many sessions
        got: dict = {}
        def g(t):
            if t not in got:
                got[t] = fn(t)
            return got[t]
        return g
    fd, f1, f5 = once(fetch_daily), once(fetch_1m), once(_fetch_5m)
    s0 = date.fromisoformat(latest["session"])
    for i in gh.list_issues() or []:
        if i["state"] != "open":
            continue
        t = i["title"]
        un = cw.title_session(t, UNVERIFIED_TITLE)
        mis = cw.title_session(t.replace(" is not the 4 PM close", ""), MISMATCH_TITLE)
        d = un or mis
        if not d or date.fromisoformat(d) > s0:
            continue
        if d == latest["session"]:
            ok = latest["ok"]
        elif (s0 - date.fromisoformat(d)).days <= RECHECK_DAYS and n < MAX_RECHECKS:
            n += 1
            ok = check(date.fromisoformat(d), fd, f1, now=now, fetch_5m=f5)["ok"]
        else:
            ok = None
        old = (s0 - date.fromisoformat(d)).days > RECHECK_DAYS
        if ok is False and un and not gh.open_issue(
                f"{MISMATCH_TITLE}{d} is not the 4 PM close",
                f"Session {d} could not be checked at first. Re-checked: its daily close does not match the 4 PM price.")[0]:
            continue                                   # the mismatch was not reported: keep this one open, try again
        if ok is True or (un and ok is False) or (un and old and latest["ok"] is True):
            if gh.close_issue(i):
                why = ("its close now checks out" if ok is True else "replaced by a mismatch issue" if ok is False else
                       "too old to re-check; the latest session is OK")
                out.append(f"Closed #{i['number']} ({d}): {why}")
    return out


def main(now: Optional[datetime] = None, gh=None, fetch_daily: Callable = _fetch_daily,
         fetch_1m: Callable = _fetch_1m) -> int:
    """Never fails the job: any error is printed and the step still exits 0 (review M1)."""
    try:
        import chain_watchdog as cw
        now = mt.to_et(now) if now else mt.now_et()
        s = session_to_check(now)
        r = check(s, fetch_daily, fetch_1m, now=now)
        md = render(r)
        print(md)
        print(json.dumps(r, default=str))
        summ = os.environ.get("GITHUB_STEP_SUMMARY")
        if summ:
            with open(summ, "a") as fh:
                fh.write(md)
        gh = gh or cw.GitHub()
        if r["ok"] is False:
            ok, msg = gh.open_issue(f"{MISMATCH_TITLE}{s} is not the 4 PM close", md)
            print(f"issue: {ok} {msg}")
        elif (r["ok"] is None and cw.night_session(now) is not None
              and ESCALATE_FROM <= now.time() < cw.STOP):              # morning passes only (second review)
            ok, msg = gh.open_issue(f"{UNVERIFIED_TITLE}{s}", md)   # review M4
            print(f"issue: {ok} {msg}")
        try:                                                    # v1.1: housekeeping, never the guard's own error
            lines = recheck(r, gh, now, fetch_daily, fetch_1m)
        except Exception as e:
            lines = [f"Older close-guard issues were not re-checked ({type(e).__name__})"]
        for x in lines:
            print(x)
        if summ and lines:
            with open(summ, "a") as fh:
                fh.write("\n" + "\n".join(lines) + "\n")
    except Exception as e:
        msg = f"close guard error (the guard did NOT run; this is not an OK): {type(e).__name__}: {e}"
        print(f"::error::{msg}")
        try:
            summ = os.environ.get("GITHUB_STEP_SUMMARY")
            if summ:
                with open(summ, "a") as fh:
                    fh.write(f"\n**{msg}**\n")
        except Exception:
            pass
    return 0


# ── selftest ────────────────────────────────────────────────────────────────

def selftest() -> dict:
    import pandas as pd
    f = []
    ET = mt.ET
    s = date(2026, 12, 7)                             # Monday, normal close 16:00
    def daily_df(close, day=s):
        return pd.DataFrame({"Close": [400.0, close]}, index=pd.to_datetime([day - timedelta(days=3), day]))
    def bars_df(day=s, last_reg=500.0, post=None, close_h=16):
        idx, cl = [], []
        t0 = datetime.combine(day, time(9, 30), tzinfo=ET)
        tc = datetime.combine(day, time(close_h, 0), tzinfo=ET)
        t = t0
        while t < tc:
            idx.append(t); cl.append(499.0); t += timedelta(minutes=1)
        cl[-1] = last_reg
        for (hh, mm, px) in (post or []):
            idx.append(datetime.combine(day, time(hh, mm), tzinfo=ET)); cl.append(px)
        return pd.DataFrame({"Close": cl}, index=pd.DatetimeIndex(idx))
    # OK: auction within 0.08% of the 15:59 print
    r = check_one("SPY", s, daily_df(500.4), bars_df(last_reg=500.0, post=[(19, 59, 503.0)]))
    if r["status"] != "OK":
        f.append(f"a daily close within 0.25% of the 15:59 print is OK: {r}")
    # contaminated: the daily close is the 19:59 after-hours price
    r = check_one("SPY", s, daily_df(503.0), bars_df(last_reg=500.0, post=[(17, 0, 501.0), (19, 59, 503.0)]))
    if r["status"] != "MISMATCH" or "19:59" not in r["note"]:
        f.append(f"a daily close equal to the 19:59 price is a MISMATCH naming 19:59: {r}")
    # mismatch with no later print to match
    r = check_one("SPY", s, daily_df(520.0), bars_df(last_reg=500.0, post=[(17, 0, 501.0)]))
    if r["status"] != "MISMATCH" or "no later print" not in r["note"]:
        f.append(f"a far-off daily close with no matching later print is a MISMATCH: {r}")
    # the blanked close (N129): not checked, never OK
    r = check_one("SPY", s, daily_df(float("nan")), bars_df())
    if r["status"] != "NOT CHECKED":
        f.append(f"a blank daily close is NOT CHECKED: {r}")
    r = check_one("SPY", s, daily_df(500.0, day=s - timedelta(days=1)), bars_df())
    if r["status"] != "NOT CHECKED":
        f.append(f"a missing session row is NOT CHECKED: {r}")
    # no intraday bars (1-minute history is only kept a few days)
    r = check_one("SPY", s, daily_df(500.0), pd.DataFrame({"Close": []}, index=pd.DatetimeIndex([], tz=ET)))
    if r["status"] != "NOT CHECKED":
        f.append(f"no intraday bars is NOT CHECKED: {r}")
    # intraday stops early (data gap at 15:20): not checked, not judged against a stale print
    b = bars_df(last_reg=500.0)
    b = b[b.index < datetime.combine(s, time(15, 20), tzinfo=ET)]
    r = check_one("SPY", s, daily_df(500.0), b)
    if r["status"] != "NOT CHECKED":
        f.append(f"intraday bars ending well before the close are NOT CHECKED: {r}")
    # early close: 13:00 session; the 12:59 print is the reference
    ec = date(2026, 11, 27)
    if mt.close_time(ec) != time(13, 0):
        f.append("fixture: 2026-11-27 must be an early close")
    r = check_one("SPY", ec, daily_df(510.2, day=ec), bars_df(day=ec, last_reg=510.0, close_h=13,
                                                             post=[(15, 59, 515.0)]))
    if r["status"] != "OK" or r["close_4pm"] != 510.0:
        f.append(f"early close: the 12:59 print is the reference: {r}")
    # v1.0.3: 1-minute bars cut short (issue #49) fall back to 5-minute bars, whose last bar starts 5 minutes before the close
    xm = date(2026, 12, 24)
    short = bars_df(day=xm, last_reg=740.0, close_h=13)
    short = short[short.index <= datetime.combine(xm, time(12, 45), tzinfo=ET)]
    five = lambda px, last=(12, 55): (lambda t: pd.DataFrame({"Close": [739.0, px]}, index=pd.DatetimeIndex(
        [datetime.combine(xm, time(12, 40), tzinfo=ET), datetime.combine(xm, time(*last), tzinfo=ET)])))
    c5 = lambda daily, f5: check(xm, lambda t: daily_df(daily, day=xm), lambda t: short, tickers=("SPY",), fetch_5m=f5)["rows"][0]
    if c5(740.2, five(740.1))["status"] != "OK" or "5-minute" not in c5(740.2, five(740.1))["note"]:
        f.append(f"5-minute fallback: a matching close is OK: {c5(740.2, five(740.1))}")
    if c5(748.0, five(740.1))["status"] != "MISMATCH":
        f.append("5-minute fallback: a wrong close is still a MISMATCH")
    if c5(740.2, five(740.1, (12, 50)))["status"] != "NOT CHECKED" or c5(740.2, lambda t: 1 / 0)["status"] != "NOT CHECKED":
        f.append("5-minute fallback: still short, or unreadable, stays NOT CHECKED")
    b16 = lambda t: pd.DataFrame({"Close": [740.1, 748.0]}, index=pd.DatetimeIndex(
        [datetime.combine(xm, time(12, 55), tzinfo=ET), datetime.combine(xm, time(13, 0), tzinfo=ET)]))
    if c5(748.0, b16)["status"] != "NOT CHECKED" or "after-hours" not in c5(748.0, b16)["note"]:
        f.append(f"5-minute fallback: a close matching only the bar after the bell is never OK: {c5(748.0, b16)}")
    import types
    got_, was_yf = [], sys.modules.get("yfinance")
    try:
        sys.modules["yfinance"] = types.SimpleNamespace(Ticker=lambda t: types.SimpleNamespace(
            history=lambda **k: (got_.append((k["interval"], k.get("prepost"))), short if k["interval"] == "1m" else five(740.1)(t))[1]))
        r = check(xm, lambda t: daily_df(740.2, day=xm), tickers=("SPY",))["rows"][0]
    finally:
        sys.modules.pop("yfinance", None)
        if was_yf is not None:
            sys.modules["yfinance"] = was_yf
    if got_ != [("1m", True), ("5m", True)] or r["status"] != "OK":
        f.append(f"the default fetch falls back from 1m to 5m, with after-hours bars: {got_} {r}")
    if "cut_short" in c5(740.2, five(740.1, (12, 50))):
        f.append("the internal flag must not reach the report")
    # UTC-indexed bars are converted to ET
    bu = bars_df(last_reg=500.0)
    bu.index = bu.index.tz_convert("UTC")
    r = check_one("SPY", s, daily_df(500.1), bu)
    if r["status"] != "OK":
        f.append(f"UTC-indexed intraday bars are read in ET: {r}")
    bu2 = bars_df(last_reg=500.0, post=[(19, 59, 503.0)])
    bu2.index = bu2.index.tz_convert("UTC")
    r = check_one("SPY", s, daily_df(503.0), bu2)
    if "19:59 ET" not in r["note"]:
        f.append(f"times in the report are ET even when Yahoo returns UTC bars: {r['note']}")
    # the roll-up: any mismatch -> False; all OK -> True; otherwise None
    good = lambda t: daily_df(500.1)
    def m1(t, bad=None):
        return bars_df(last_reg=500.0, post=[(19, 59, 503.0)])
    res = check(s, fetch_daily=good, fetch_1m=m1)
    if res["ok"] is not True:
        f.append(f"all tickers OK -> ok True: {res['ok']}")
    res = check(s, fetch_daily=lambda t: daily_df(503.0 if t == "QQQ" else 500.1), fetch_1m=m1)
    if res["ok"] is not False or [x["ticker"] for x in res["rows"] if x["status"] == "MISMATCH"] != ["QQQ"]:
        f.append(f"one bad ticker -> ok False naming it: {res}")
    res = check(s, fetch_daily=lambda t: daily_df(float("nan") if t == "TLT" else 500.1), fetch_1m=m1)
    if res["ok"] is not None:
        f.append(f"one unchecked ticker and no mismatch -> ok None: {res['ok']}")
    def boom(t):
        raise ConnectionError("x")
    res = check(s, fetch_daily=boom, fetch_1m=m1)
    if res["ok"] is not None or any(x["status"] != "NOT CHECKED" for x in res["rows"]):
        f.append("Yahoo unreadable -> NOT CHECKED, never OK")
    if "What this blocks" not in render(check(s, fetch_daily=lambda t: daily_df(503.0), fetch_1m=m1)):
        f.append("a mismatch report says what it blocks")
    # review M2: a closing cross >0.25% from the 15:59 print, carried on the 16:00 bar, is the official close
    r = check_one("SPY", s, daily_df(501.6), bars_df(last_reg=500.0, post=[(16, 0, 501.6), (19, 59, 504.0)]))
    if r["status"] != "OK" or "auction" not in r["note"]:
        f.append(f"review M2: a daily close equal to the 16:00 auction bar is OK: {r}")
    # review M3: a match during the NEXT day's regular session is not attributed as contamination
    nxt = bars_df(last_reg=500.0)
    extra = pd.DataFrame({"Close": [503.0]}, index=pd.DatetimeIndex([datetime(2026, 12, 8, 10, 12, tzinfo=ET)]))
    r = check_one("SPY", s, daily_df(503.0), pd.concat([nxt, extra]))
    if r["status"] != "MISMATCH" or "10:12" in r["note"]:
        f.append(f"review M3: next-day regular-session prints are outside the contamination search: {r}")
    extra2 = pd.DataFrame({"Close": [503.0]}, index=pd.DatetimeIndex([datetime(2026, 12, 8, 9, 35, tzinfo=ET)]))
    r = check_one("SPY", s, daily_df(503.0), pd.concat([bars_df(last_reg=500.0), extra2]))
    if "09:35" in r["note"]:
        f.append(f"second review P1: a 09:35 next-morning print is outside the search (it ends 04:00): {r}")
    r = check_one("SPY", s, daily_df(503.0), pd.DataFrame())
    if r["status"] != "NOT CHECKED" or "no intraday bars" not in r["note"]:
        f.append(f"second review m-b: an empty intraday fetch is named as such: {r}")
    r = check_one("SPY", s, daily_df(503.0), bars_df(last_reg=500.0, post=[(21, 30, 503.0)]))
    if "21:30" not in r["note"]:
        f.append(f"review M3: a night-session print (21:30) is inside the search: {r}")
    # review m1: naive intraday timestamps are not judged
    bn = bars_df(last_reg=500.0)
    bn.index = bn.index.tz_localize(None)
    r = check_one("SPY", s, daily_df(500.1), bn)
    if r["status"] != "NOT CHECKED":
        f.append(f"review m1: naive intraday timestamps are NOT CHECKED: {r}")
    # review m2: intraday ending 10 min before the close is stale; 2 min before is fine
    for cut, want in ((10, "NOT CHECKED"), (2, "OK")):
        b = bars_df(last_reg=500.0)
        b = b[b.index < datetime.combine(s, time(16, 0), tzinfo=ET) - timedelta(minutes=cut - 1)]
        b.iloc[-1, 0] = 500.0
        r = check_one("SPY", s, daily_df(500.1), b)
        if r["status"] != want:
            f.append(f"review m2: intraday ending {cut} min before the close -> {want}: {r}")
    # review B1: a future-dated daily row (23/5 night) is reported, the session itself still judged
    dfu = pd.DataFrame({"Close": [400.0, 500.1, 507.0]},
                       index=pd.to_datetime([s - timedelta(days=3), s, s + timedelta(days=1)]))
    r = check_one("SPY", s, dfu, bars_df(last_reg=500.0), now=datetime(2026, 12, 7, 22, 0, tzinfo=ET))
    if r["status"] != "OK" or r.get("future_rows") != ["2026-12-08"]:
        f.append(f"review B1: a future-dated row is reported and the session judged: {r}")
    if "N113" not in render({"session": "2026-12-07", "ok": True, "rows": [r]}):
        f.append("review B1: the report explains the future-dated row is clipped from engine reads")
    r = check_one("SPY", s, dfu, bars_df(last_reg=500.0), now=datetime(2026, 12, 8, 11, 0, tzinfo=ET))
    if r.get("future_rows"):
        f.append(f"review B1: a row for a session that has opened is not 'future': {r}")
    # review M1 / M4 / main(): issue rules, and main never raises
    class FakeGH:
        def __init__(self, boom=False):
            self.issues, self.boom = [], boom
        def open_issue(self, title, body):
            if self.boom:
                raise TimeoutError("gh timed out")
            self.issues.append(title)
            return True, "created"
        board = ()
        def list_issues(self):
            return [dict(i) for i in self.board]
        def close_issue(self, issue):
            next(i for i in self.board if i["number"] == issue["number"])["state"] = "closed"
            return True
    okd, badd = (lambda t: daily_df(500.1)), (lambda t: daily_df(503.0))
    blank = lambda t: daily_df(float("nan"))
    m1b = lambda t: bars_df(last_reg=500.0, post=[(19, 59, 503.0)])
    _env = os.environ.pop("GITHUB_STEP_SUMMARY", None)
    import contextlib, io
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            g = FakeGH(); main(datetime(2026, 12, 7, 19, 40, tzinfo=ET), g, okd, m1b)
            if g.issues:
                f.append("main: no issue when every close checks out")
            g = FakeGH(); main(datetime(2026, 12, 7, 19, 40, tzinfo=ET), g, badd, m1b)
            if len(g.issues) != 1 or "not the 4 PM close" not in g.issues[0]:
                f.append(f"main: one issue on a mismatch: {g.issues}")
            for hh, mm in ((19, 35), (20, 35), (22, 35)):
                g = FakeGH(); main(datetime(2026, 12, 7, hh, mm, tzinfo=ET), g, blank, m1b)
                if g.issues:
                    f.append(f"second review: a blank close on the {hh}:{mm:02d} evening pass opens no issue")
            g = FakeGH(); main(datetime(2026, 12, 8, 2, 35, tzinfo=ET), g, blank, m1b)
            if g.issues:
                f.append("review M4: a blank close at 02:35 (Yahoo's normal night blank) opens no issue")
            g = FakeGH(); main(datetime(2026, 12, 8, 7, 35, tzinfo=ET), g, blank, m1b)
            if len(g.issues) != 1 or "Could not verify" not in g.issues[0]:
                f.append(f"review M4: still unverifiable on the 07:35 pass opens an issue: {g.issues}")
            g = FakeGH(); main(datetime(2026, 12, 8, 11, 0, tzinfo=ET), g, blank, m1b)
            if g.issues:
                f.append("review M4: a daytime run outside the window does not escalate an unchecked session")
            # v1.1 (N162): older issues are re-checked
            def two(bad_day=None, blank_day=None):              # 12-04 and 12-07, one possibly wrong or blank
                import pandas as pd
                def dl(t):
                    a_ = 503.0 if bad_day == "a" else float("nan") if blank_day == "a" else 500.1
                    return pd.DataFrame({"Close": [a_, 500.1]}, index=pd.to_datetime(["2026-12-04", "2026-12-07"]))
                return dl, lambda t: pd.concat([bars_df(date(2026, 12, 4)), bars_df()])
            def left(titles, dl, m1):
                g_ = FakeGH(); g_.board = [{"number": k, "title": t, "state": "open", "body": ""} for k, t in enumerate(titles, 1)]
                main(datetime(2026, 12, 7, 19, 40, tzinfo=ET), g_, dl, m1)
                return [i["number"] for i in g_.board if i["state"] == "open"], g_.issues
            U_, M_ = UNVERIFIED_TITLE, lambda d_: f"{MISMATCH_TITLE}{d_} is not the 4 PM close"
            if left([U_ + "2026-12-04", M_("2026-12-04"), "WATCHDOG: other 2026-12-04"], *two()) != ([3], []):
                f.append("v1.1: a session that now checks out closes its own issues, and nothing else")
            o_, n_ = left([U_ + "2026-12-04", M_("2026-12-04")], *two(bad_day="a"))
            if o_ != [2] or n_ != [M_("2026-12-04")]:
                f.append(f"v1.1: a re-check that finds a mismatch must say so and keep it open: {o_} {n_}")
            g_ = FakeGH(); g_.board = [{"number": 1, "title": U_ + "2026-12-04", "state": "open", "body": ""}]
            g_.open_issue = lambda t, b: (False, "502")
            main(datetime(2026, 12, 7, 19, 40, tzinfo=ET), g_, *two(bad_day="a"))
            if g_.board[0]["state"] != "open":
                f.append("v1.1: when the mismatch issue cannot be opened, the old one stays open")
            if left([U_ + "2026-12-04"], *two(blank_day="a"))[0] != [1]:
                f.append("v1.1: still unverifiable and recent stays open")
            if left([U_ + "2026-11-24", M_("2026-11-24")], *two())[0] != [2]:
                f.append("v1.1: too old to re-check: 'could not verify' closes, a mismatch never does")
            if left([U_ + "2026-11-24"], blank, m1b)[0] != [1]:
                f.append("v1.1: an old issue stays open while the latest session is itself unchecked")
            rc = main(datetime(2026, 12, 7, 19, 40, tzinfo=ET), FakeGH(boom=True), badd, m1b)
            if rc != 0:
                f.append("review M1: main returns 0 even when opening the issue fails")
            rc = main(datetime(2026, 12, 7, 19, 40, tzinfo=ET), FakeGH(), lambda t: 1 / 0, m1b)
            if rc != 0:
                f.append("review M1: main returns 0 when a fetch raises")
    finally:
        if _env is not None:
            os.environ["GITHUB_STEP_SUMMARY"] = _env
    # which session a run checks
    for when, want in ((datetime(2026, 12, 7, 19, 40, tzinfo=ET), date(2026, 12, 7)),     # evening pass
                       (datetime(2026, 12, 8, 2, 35, tzinfo=ET), date(2026, 12, 7)),      # night pass
                       (datetime(2026, 12, 8, 11, 0, tzinfo=ET), date(2026, 12, 7)),      # daytime manual run
                       (datetime(2026, 12, 8, 16, 30, tzinfo=ET), date(2026, 12, 8)),     # after the close
                       (datetime(2026, 12, 8, 16, 5, tzinfo=ET), date(2026, 12, 7)),      # review m3: not yet settled
                       (datetime(2026, 12, 7, 9, 0, tzinfo=ET), date(2026, 12, 4)),       # Monday morning -> Friday
                       (datetime(2026, 11, 27, 14, 0, tzinfo=ET), date(2026, 11, 27))):   # after an early close
        if session_to_check(when) != want:
            f.append(f"session_to_check({when:%a %m-%d %H:%M}) must be {want}, got {session_to_check(when)}")
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r = selftest()
        print(json.dumps(r, indent=2))
        sys.exit(0 if r["ok"] else 1)
    sys.exit(main())
