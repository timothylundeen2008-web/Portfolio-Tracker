"""
income_lab.py  (v1.0.4, 2026-12-26)
─────────────────────────────────
BOOK C (income book, PAPER ONLY, separate from Books A and B). Pre-registered income trials I1-I5
(claude/book_c_income_draft_2026-12-26.md; Matt 2026-12-26: "good with the rules"). Bars fixed BEFORE any run on real
prices; a FAIL is final. Research, not personalized advice.

One engine, in percentages: what to hold and how big the monthly paycheck is. It knows nothing about tax or age.
  Mixes (rebalanced at each quarter's last close, 5 bp on turnover). SAFE = half VFITX, half TIPS (SCHP > TIP > VIPSX > VFITX).
    I0 hurdle  100 SAFE                      I3  40 covered-call index (BXM) / 40 SAFE / 20 T-bills
    I1  40 SPY  / 40 SAFE / 20 T-bills       I4  60 covered-call index (BXM) / 30 SAFE / 10 T-bills
    I2  40 SCHD (> DVY > VIVAX) / 40 / 20    I5  40 O11 (offense_lab's own run, net of its costs) / 40 / 20
  BXM carries no fees: 0.35%/yr is charged.
  Paycheck: starts at 4.0%/yr of the book, paid monthly. Each January: raised by CPI since the last review; no raise if
  the book lost money since the last review AND the paycheck is above 4.0% of the book; cut 10% if it is above 5.5%.
Bars, all required:
  1 worst fall, daily, BEFORE withdrawals, shallower than 20%
  2 no start month sees the paycheck, after inflation, more than 20% below its start within 10 years
  3 after 10 years of paying, value after inflation >= 90% of the start (median) and >= 65% (worst start)
  4 income paid + ending value, after inflation, beats I0's in >= 60% of start months: all, and each half
Covered calls earn a place only if I3 or I4 meets all four AND beats I1 on bar 4's measure in >= 60% of start months.

Choices the rules left open, fixed here before any run:
  * a start month is a month-end; the first payment comes one month later; 120 payments
  * a payment is taken pro rata from every slice (same result as trimming what is over target, slightly more trading); 5 bp
  * raises use CPI (not seasonally adjusted) from November to November, because December's is not out in early January; the
    first raise counts from the start month's own CPI. A December start has its first review 13 months later. A skipped
    raise is not made up later; "lost money" = total return before payments since the last January review (or the start)
  * the 5.5% check is made in the January review, after the raise decision
  * a CPI month never published (October 2025) is filled by interpolation, one month at most
  * (amended before any result existed: the first run stopped because free BXM files start in March 2002) Cboe's put-write
    index PUT, the same trade built from puts and T-bills, lends its DAILY SHAPE for the time before BXM's first date. The
    LEVEL is BXM's own PUBLISHED yearly return (2000 +7.4%, 2001 -10.9%, 2002 -7.6%): the drift is reset inside each year,
    so at year-ends the stand-in cannot flatter covered calls. PUT's file must reproduce its own published returns, fit the S&P 500's
    daily moves and correlate >= 0.90 monthly with BXM; if not, the S&P 500 scaled to BXM's up-day and down-day
    sensitivity lends the shape instead, at the same level (also when PUT's file is unavailable, lacks over 1% of sessions
    or needs a correction over 10 points a year). This backup was added after a second run stopped on PUT's file, still
    before any result. BXM itself must start by 2002-04-30
  * BXM (or that stand-in) must exist from 2000-01; if not, I3/I4 are reported from their first date and cannot PASS (and cost no trial)

Guards (abort, nothing written, no trial spent; reviews 1 and 2): inputs late, holed while in use, starting later than they
should, without their dividends, or moving more in a day than is plausible; SPY missing sessions or not up to date; the
rebuilt SPY and O11 must match offense_lab's saved run; consumer prices jumping more than 3% in a month; a covered-call
history that does not reach back to 2000-01 (unless run with --accept-short-bxm, a deliberate choice).

FUNDS: the 12 income ETFs named in the video Matt linked are possible holdings at 0% until each passes the fund gate:
36+ months of its own history; beats, by 0.5 pt/yr or more, a mix of what it owns and T-bills with the same market
sensitivity, over its whole life and in both halves; worst fall no deeper than what it owns. A pass makes it ELIGIBLE
(5% each, 10% in total, from the growth slice); Matt decides. Report only: the gate never touches the I1-I5 verdicts.

Run:  python income_lab.py            (Actions; yfinance + FRED_API_KEY)
      python income_lab.py --selftest (offline)
"""
from __future__ import annotations

import io
import json
import sys
from datetime import date
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

import hedge_lab as hl
import offense_lab as ol
import oos_lab as oos
import pilot_lab as pl

VERSION = "1.0.4"
OUT_DIR, LOG_DIR = Path("data/income_lab"), Path("logs/income_lab")
START = "2000-01-03"
COST = 5.0 / 1e4
BXM_FEE = 0.0035
MONTHS = 120
RATE, CEILING, CUT = 0.04, 0.055, 0.10
RATES_REPORT = (0.035, 0.045)
BAR = {"max_dd": -0.20, "real_pay_min": 0.80, "end_median": 0.90, "end_worst": 0.65, "win": 0.60}
CPI = "CPIAUCNS"
CBOE_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/BXM_History.csv"
PUT_URL = CBOE_URL.replace("BXM", "PUT")
STANDIN_BY, STANDIN_CORR, STANDIN_SPY = "2002-04-30", 0.90, 0.60      # BXM must start by; monthly, vs BXM; daily, vs SPY
# Cboe's published calendar-year returns (2001-02: Asset Consulting Group for Cboe, Feb 2012; 2000: Cboe research paper and Wilshire 2019)
PUBLISHED = {"BXM": {"2000": 0.074, "2001": -0.109, "2002": -0.076}, "PUT": {"2000": 0.131, "2001": -0.106, "2002": -0.086}}
PUB_TOL = 0.004
END_TOL = 3
REF_NAV = Path("data/offense_lab/nav.csv")
REF_TOL = {"SPY": 0.005, "O11": 0.03}                    # one state decided by a hair may flip when dividends are re-adjusted
MAX_MOVE = {"SPY": 0.16, "SCHD": 0.16, "NOTE": 0.03, "TIPS": 0.06, "BILL": 0.005, "BXM": 0.16}   # any larger day is a bad print
PAYOUT = (0.01, 0.07)                                    # plausible dividends, % a year: adjusted minus unadjusted return
PAYERS = ("SPY", "SCHD", "DVY", "VIVAX", "VFITX", "SCHP", "TIP", "VIPSX")
CC_SLACK = 0.03                                          # covered calls cannot fall (rise) much more than the index in a day
FIRST_BY = {"SPY": "1999-12-31", "QQQ": "1999-12-31", "VFITX": "1999-12-31", "VWEHX": "1999-12-31", "VIVAX": "1999-12-31",
            "^IRX": "1999-12-31", "VIPSX": "2000-07-31", "DVY": "2003-12-31", "TIP": "2004-01-31", "BIL": "2007-06-30",
            "SCHP": "2010-09-30", "SCHD": "2011-11-30", "SGOV": "2020-06-30"}
CHAINS = {"SPY": ["SPY"], "SCHD": ["SCHD", "DVY", "VIVAX"], "NOTE": ["VFITX"], "TIPS": ["SCHP", "TIP", "VIPSX", "VFITX"],
          "BILL": ["SGOV", "BIL", "^IRX"], "BXM": ["CBOE_BXM", "^BXM", "PUT_STANDIN"]}
MIXES = {
    "I0": {"NOTE": 50, "TIPS": 50},
    "I1": {"SPY": 40, "NOTE": 20, "TIPS": 20, "BILL": 20},
    "I2": {"SCHD": 40, "NOTE": 20, "TIPS": 20, "BILL": 20},
    "I3": {"BXM": 40, "NOTE": 20, "TIPS": 20, "BILL": 20},
    "I4": {"BXM": 60, "NOTE": 15, "TIPS": 15, "BILL": 10},
    "I5": {"O11": 40, "NOTE": 20, "TIPS": 20, "BILL": 20},
}
LABEL = {"I0": "Safe bonds only (hurdle)", "I1": "40% S&P 500", "I2": "40% SCHD", "I3": "40% covered calls",
         "I4": "60% covered calls", "I5": "40% O11 engine"}
CANDS = ("I1", "I2", "I3", "I4", "I5")
CC = ("I3", "I4")
C3 = {"VGT": 17, "SCHD": 14, "GLD": 10, "TLT": 7, "KMLM": 7, "XLE": 5, "XLV": 5, "DBMF": 5, "SCHP": 5, "SLV": 4, "RING": 4,
      "SMH": 3, "QQQ": 3, "PDBC": 3, "XLU": 3, "SGOV": 3, "USFR": 2}
STRESS = [(a, s, e) for a, s, e in (("2000-02", "2000-03-24", "2002-10-09"), ("2008", "2007-10-09", "2009-03-09"),
                                     ("2020", "2020-02-19", "2020-03-23"), ("2022", "2022-01-03", "2022-10-12"))]
FUNDS = {"TSPY": "SPY", "GPIX": "SPY", "SPYI": "SPY", "QQQI": "QQQ", "GPIQ": "QQQ", "JEPQ": "QQQ", "QYLD": "QQQ",
         "IWMI": "IWM", "XLEI": "XLE", "WEEI": "XLE", "IGLD": "GLD", "IAUI": "GLD"}
GATE = {"months": 36, "margin": 0.005}


# ── the book before withdrawals ─────────────────────────────────────────────

def unit_nav(rets: pd.DataFrame, mix: dict, days: pd.DatetimeIndex) -> pd.Series:
    """Value of 1.0 invested at days[0]'s close. Slices drift; back to target at each quarter's last session in `days`
    (never on the final day, which may not be a quarter end)."""
    t = np.array([mix[k] / 100.0 for k in mix], dtype=float)
    r = rets.reindex(days)[list(mix)].to_numpy(dtype=float)
    q = days.to_period("Q")
    v, out = t.copy(), np.empty(len(days))
    out[0] = 1.0
    for i in range(1, len(days)):
        v = v * (1.0 + r[i])
        if i + 1 < len(days) and q[i] != q[i + 1]:
            tot = v.sum()
            tot -= np.abs(t * tot - v).sum() / 2.0 * COST
            v = t * tot
        out[i] = v.sum()
    return pd.Series(out, index=days)


def month_ends(nav: pd.Series, last: pd.Period) -> pd.Series:
    """Unit value at each month's last session, months up to `last` (complete months with CPI only)."""
    m = nav.groupby(nav.index.to_period("M")).last()
    return m[m.index <= last]


def max_dd(nav: pd.Series) -> float:
    return float((nav / nav.cummax() - 1.0).min())


# ── the paycheck ────────────────────────────────────────────────────────────

def pay_path(v: np.ndarray, cpi: np.ndarray, start_month: int, rate: float = RATE) -> dict:
    """v, cpi: month-end unit values and CPI for the start month and the next MONTHS months; start_month 1-12.
    A payment lands at each following month-end; the January review happens just before January's payment.
    CPI is looked up two months back at the January payment (November), and one month back at the start."""
    n = len(v) - 1
    w, pay = 1.0, rate / 12.0
    real_pay, paid = np.empty(n), 0.0
    ref_cpi, ref_v = None, v[0]
    cuts = skips = 0
    for i in range(1, n + 1):
        w *= v[i] / v[i - 1]
        if (start_month - 1 + i) % 12 == 0:                       # this month-end is a January
            now = cpi[i - 2] if i >= 2 else None                  # November; None when the start was December
            if now is not None:
                base = ref_cpi if ref_cpi is not None else cpi[0]
                lost = v[i - 1] < ref_v                           # total return since the last review, to December
                if not (lost and 12.0 * pay > rate * w):
                    pay *= max(1.0, now / base)                   # falling prices never cut the paycheck
                else:
                    skips += 1
                if 12.0 * pay > CEILING * w:
                    pay *= 1.0 - CUT
                    cuts += 1
                ref_cpi, ref_v = now, v[i - 1]
        x = min(pay, w / (1.0 + COST))
        w -= x * (1.0 + COST)
        real_pay[i - 1] = x / (cpi[i] / cpi[0])
        paid += real_pay[i - 1]
    end = w / (cpi[n] / cpi[0])
    return {"real_pay_min": float(real_pay.min() / (rate / 12.0)), "paid": paid, "end": float(end), "total": paid + float(end),
            "cuts": cuts, "skips": skips}


def paths(nav: pd.Series, cpi: pd.Series, rate: float = RATE) -> pd.DataFrame:
    """One row per start month with a full 10 years after it."""
    last = cpi.index[-1]
    m = month_ends(nav, last)
    c = cpi.reindex(m.index)
    rows = {}
    for s in range(len(m) - MONTHS):
        rows[m.index[s]] = pay_path(m.to_numpy()[s:s + MONTHS + 1], c.to_numpy()[s:s + MONTHS + 1], m.index[s].month, rate)
    return pd.DataFrame(rows).T


def wins(a: pd.DataFrame, b: pd.DataFrame) -> dict:
    """Share of common start months in which a's income + ending value beats b's: all, first half, second half."""
    ix = a.index.intersection(b.index)
    w = (a.loc[ix, "total"].astype(float) > b.loc[ix, "total"].astype(float)).to_numpy()
    h = len(w) // 2
    return {"all": float(w.mean()), "first": float(w[:h].mean()), "second": float(w[h:].mean())}


def bars(nav: pd.Series, p: pd.DataFrame, p0: pd.DataFrame) -> tuple:
    """(figures, list of failed bars). Every test on unrounded values."""
    f = {"max_dd": max_dd(nav), "real_pay_min": float(p["real_pay_min"].min()), "end_median": float(p["end"].median()),
         "end_worst": float(p["end"].min()), "win": wins(p, p0)}
    bad = []
    if not f["max_dd"] > BAR["max_dd"]:
        bad.append("1 drop")
    if not f["real_pay_min"] >= BAR["real_pay_min"]:
        bad.append("2 paycheck")
    if not (f["end_median"] >= BAR["end_median"] and f["end_worst"] >= BAR["end_worst"]):
        bad.append("3 principal")
    if not min(f["win"].values()) >= BAR["win"]:
        bad.append("4 hurdle")
    return f, bad


def cc_places(passed: list, cc: dict) -> list:
    """Covered-call mixes that earned a place: all four bars AND ahead of I1 in >= 60% of start months."""
    return [k for k in CC if k in passed and cc.get(k, 0.0) >= BAR["win"]]


def choose(passed: list, pth: dict) -> Optional[str]:
    """Simplest passing mix (I1 first); a later one replaces it only by winning >= 60% of start months against it."""
    cur = None
    for k in [c for c in CANDS if c in passed]:
        if cur is None or wins(pth[k], pth[cur])["all"] >= BAR["win"]:
            cur = k
    return cur


# ── run ─────────────────────────────────────────────────────────────────────

def analyse(rets: pd.DataFrame, cpi: pd.Series, bxm_ok: bool) -> dict:
    cal = rets.index
    base = cal[cal < pd.Timestamp(START)][-1]
    days = cal[cal >= base]
    navs, pth, figs, fails = {}, {}, {}, {}
    for k, mix in MIXES.items():
        d = days
        if "BXM" in mix and not bxm_ok:
            first = rets["BXM"].first_valid_index()
            if first is None:
                continue
            d = cal[cal.searchsorted(first) - 1:]
        navs[k] = unit_nav(rets, mix, d)
        pth[k] = paths(navs[k], cpi)
    for k in navs:
        if k != "I0" and len(pth[k]):
            figs[k], fails[k] = bars(navs[k], pth[k], pth["I0"])
    f0 = pth["I0"]
    figs["I0"] = {"max_dd": max_dd(navs["I0"]), "real_pay_min": float(f0["real_pay_min"].min()), "end_median": float(f0["end"].median()),
                  "end_worst": float(f0["end"].min()), "win": None}
    judged = [k for k in CANDS if k in fails and (bxm_ok or k not in CC)]
    passed = [k for k in judged if not fails[k]]
    cc = {k: wins(pth[k], pth["I1"])["all"] for k in CC if k in pth and len(pth[k])}
    cc_place = cc_places(passed, cc)
    rates = {k: {r: bars(navs[k], paths(navs[k], cpi, r), paths(navs["I0"], cpi, r)) for r in RATES_REPORT} for k in fails}
    return {"navs": navs, "paths": pth, "figs": figs, "fails": fails, "judged": judged, "passed": passed, "cc_vs_i1": cc,
            "cc_place": cc_place, "chosen": choose([k for k in passed if k not in CC or k in cc_place], pth), "rates": rates, "bxm_ok": bxm_ok}


def cagr(nav: pd.Series) -> float:
    return float((nav.iloc[-1] / nav.iloc[0]) ** (365.25 / (nav.index[-1] - nav.index[0]).days) - 1)


def window(nav: pd.Series, a, b) -> Optional[float]:
    s = nav[(nav.index >= pd.Timestamp(a)) & (nav.index <= pd.Timestamp(b))]
    if len(s) < 2 or nav.index[0] > pd.Timestamp(a):
        return None
    return float(s.iloc[-1] / s.iloc[0] - 1)


def build_years(nav: pd.Series, cpi: pd.Series) -> dict:
    """The 5-year build phase: real total growth over every 60-month stretch, nothing withdrawn."""
    m = month_ends(nav, cpi.index[-1])
    r = m / cpi.reindex(m.index)
    g = (r.shift(-60) / r - 1).dropna()
    return {"worst": float(g.min()), "median": float(g.median()), "lost_share": float((g < 0).mean())} if len(g) else {}


# ── the video's funds ───────────────────────────────────────────────────────

def fund_gate(f: pd.Series, u: pd.Series, bill: pd.Series) -> dict:
    """f, u, bill: daily total returns of the fund, what it owns, T-bills. Same-sensitivity mix = beta x u + (1-beta) x bills."""
    d = pd.concat([f, u, bill], axis=1, keys=["f", "u", "b"]).dropna()
    if len(d) < 60:
        return {"months": 0, "eligible": False, "why": ["under 60 sessions of data"]}
    ex_f, ex_u = d["f"] - d["b"], d["u"] - d["b"]
    beta = float(ex_f.cov(ex_u) / ex_u.var())
    twin = beta * d["u"] + (1 - beta) * d["b"]
    nav = lambda r: pd.concat([pd.Series([1.0]), (1 + r).cumprod()], ignore_index=True)
    ann = lambda r: float((1 + r).prod() ** (252.0 / len(r)) - 1)
    h = len(d) // 2
    gap = {"all": ann(d["f"]) - ann(twin), "first": ann(d["f"][:h]) - ann(twin[:h]), "second": ann(d["f"][h:]) - ann(twin[h:])}
    months = (d.index[-1] - d.index[0]).days / 30.4375
    dd_f, dd_u = max_dd(nav(d["f"])), max_dd(nav(d["u"]))
    why = []
    if months < GATE["months"]:
        why.append(f"{months:.0f} months of history (needs {GATE['months']})")
    if min(gap.values()) < GATE["margin"]:
        why.append("does not beat its same-risk mix by 0.5 pt/yr throughout")
    if dd_f < dd_u:
        why.append("fell further than what it owns")
    return {"months": round(months, 1), "since": str(d.index[0].date()), "beta": beta, "fund": ann(d["f"]), "owns": ann(d["u"]),
            "twin": ann(twin), "gap": gap, "dd_fund": dd_f, "dd_owns": dd_u, "eligible": not why, "why": why}


def funds_table(closes: dict, cal: pd.DatetimeIndex, bill: pd.Series) -> dict:
    out = {}
    for t, u in FUNDS.items():
        if closes.get(t) is None or not len(closes[t]) or closes.get(u) is None:
            out[t] = {"months": 0, "eligible": False, "why": ["no price data"]}
        else:
            out[t] = fund_gate(hl.ticker_returns(closes, t, cal), hl.ticker_returns(closes, u, cal), bill)
        out[t]["owns_ticker"] = u
    return out


# ── inputs ──────────────────────────────────────────────────────────────────

def pinned(lr: pd.Series, b: pd.Series, first, ys: tuple, caps: tuple) -> tuple:
    """Shift the drift of daily log returns `lr` evenly inside each year so every calendar year equals BXM's PUBLISHED
    return (2002: published year divided by what BXM's own file shows after its first date). -> (level, corrections, why)"""
    y0, y1, y2, y3 = ys
    goal = {"2000": (y0, y1, 1 + PUBLISHED["BXM"]["2000"]), "2001": (y1, y2, 1 + PUBLISHED["BXM"]["2001"]),
            "early 2002": (y2, first, (1 + PUBLISHED["BXM"]["2002"]) / (b[y3] / b[first]))}
    lr, moved = lr.copy(), []
    for k, (a, z, g) in goal.items():
        w = (lr.index > a) & (lr.index <= z)
        d = np.log(g) - lr[w].sum()
        if abs(d) > caps[k == "early 2002"]:
            return None, [], f"{k} would need a {d:.1%} correction"
        lr[w] += d / w.sum()
        moved.append(f"{k} {d:+.1%}")
    return 100 * np.exp(lr.fillna(0.0).cumsum()), moved, ""


def put_problems(p: pd.Series, raw: pd.Series, b: pd.Series, spy: pd.Series, seg: pd.DatetimeIndex, ys: tuple) -> list:
    """Every reason PUT's file is unfit to stand in ([] = fit). p = raw on the session calendar, gaps of up to 3 filled."""
    y0, y1, y2, y3 = ys
    gone = seg[~seg.isin(raw.index)]
    if len(gone) > 0.01 * len(seg) or p[seg].isna().any() or p[y3] != p[y3]:
        return [f"{len(gone)} of {len(seg)} sessions have no row (first: {', '.join(str(d.date()) for d in gone[:5])})"]
    bad = []
    for y, a, z in (("2000", y0, y1), ("2001", y1, y2), ("2002", y2, y3)):
        if abs(p[z] / p[a] - 1 - PUBLISHED["PUT"][y]) > PUB_TOL:
            bad.append(f"it shows {_p(p[z] / p[a] - 1)} for {y}, Cboe published {_p(PUBLISHED['PUT'][y])}")
    both = pd.concat([p, b.reindex(p.index)], axis=1, keys=["p", "b"]).dropna()
    m = both.groupby(both.index.to_period("M")).last().pct_change().dropna()
    corr = float(m["p"].corr(m["b"])) if len(m) >= 120 else 0.0
    if not corr >= STANDIN_CORR:
        bad.append(f"monthly correlation with covered calls {corr:.2f} over {len(m)} months")
    x, y_ = p[seg].pct_change().dropna(), spy.reindex(seg).pct_change().dropna()
    halves = [x[g].corr(y_[g]) for _, g in x.groupby([x.index.year, x.index.month > 6]).groups.items() if len(g) > 40]
    odd = (x < y_.clip(upper=0) - CC_SLACK) | (x > y_.clip(lower=0) + CC_SLACK)
    if not x.corr(y_) >= STANDIN_SPY or not all(h >= 0.3 for h in halves) or (x == 0).mean() > 0.02 or odd.any():
        bad.append(f"daily moves not believable (correlation with the S&P 500 {x.corr(y_):.2f}, {int(odd.sum())} odd days)")
    return bad


def standin(closes: dict, put: Optional[pd.Series], cal: pd.DatetimeIndex, why_none: str = "file unavailable") -> tuple:
    """(series, note): covered calls from the end of 1999 to BXM's first date. The level is always BXM's own published
    yearly returns. The daily shape is PUT's; if that file is unfit, the S&P 500's, scaled to how BXM has moved with it on
    up days and on down days since 2002. (None, why) if BXM itself starts too late."""
    own = [hl._norm(closes[t]) for t in ("CBOE_BXM", "^BXM") if closes.get(t) is not None and len(closes[t])]
    if not own:
        return None, "no covered-call history to extend"
    b = min(own, key=lambda x: x.index[0])
    first, spy = b.index[0], hl._norm(closes["SPY"]).reindex(cal)
    b = b.reindex(cal).ffill(limit=END_TOL)
    ys = tuple(cal[cal <= pd.Timestamp(d)][-1] for d in ("1999-12-31", "2000-12-31", "2001-12-31", "2002-12-31"))
    if not ys[2] < first <= pd.Timestamp(STANDIN_BY) or first not in cal or b[ys[3]] != b[ys[3]]:
        return None, f"covered-call history starts {first.date()} or lacks the last session of 2002"
    seg = cal[(cal >= ys[0]) & (cal <= first)]
    tail = ". Year-ends match Cboe's published returns, days between them are approximate: read a pass or fail by under {} points as marginal"
    head = f"before {first.date()}, reset to the covered-call index's own published yearly returns"
    why = [why_none]
    if put is not None:
        raw = hl._norm(put)
        p = raw.reindex(cal).ffill(limit=END_TOL)
        why = put_problems(p, raw, b, spy, seg, ys)
        if not why:
            lvl, moved, no = pinned(np.log(p[seg]).diff(), b, first, ys, (0.10, 0.05))
            if lvl is not None:
                return lvl, f"daily moves from Cboe's put-write index {head} ({', '.join(moved)}){tail.format(2)}"
            why = [no]
    r = pd.concat([b.pct_change(fill_method=None), spy.pct_change(fill_method=None)], axis=1, keys=["b", "s"])
    r = r[r.index > first].dropna()
    up, dn = (float((r["b"] * r["s"])[g].sum() / (r["s"] ** 2)[g].sum()) for g in (r["s"] > 0, r["s"] < 0))
    if len(r) < 2500 or not 0.3 <= min(up, dn) <= max(up, dn) <= 0.95 or not r["b"].corr(r["s"]) >= STANDIN_SPY:
        return None, f"put-write unfit ({'; '.join(why)}) and covered calls do not track the S&P 500 (up {up:.2f}, down {dn:.2f})"
    s_ = spy[seg].pct_change()
    lvl, moved, no = pinned(np.log1p(s_.clip(lower=0) * up + s_.clip(upper=0) * dn), b, first, ys, (0.40, 0.15))
    if lvl is None:
        return None, f"put-write unfit ({'; '.join(why)}) and {no}: the covered-call file itself may be wrong"
    return lvl, (f"daily moves from the S&P 500 (x{up:.2f} up, x{dn:.2f} down) {head} ({', '.join(moved)}); "
                 f"Cboe's put-write file was not used: {'; '.join(why)}{tail.format(4)}. This shape tends to understate the 2000-02 fall by 1 to 2 points of the covered-call slice")


def parse_cboe(raw: bytes, name: str = "BXM") -> pd.Series:
    d = pd.read_csv(io.BytesIO(raw))
    d.columns = [str(c).strip().upper() for c in d.columns]
    col = next(c for c in ("CLOSE", name) if c in d.columns)
    s = pd.Series(pd.to_numeric(d[col], errors="coerce").to_numpy(), index=pd.to_datetime(d["DATE"])).dropna()
    return s[s > 0].sort_index()


def fill_cpi(s: pd.Series) -> pd.Series:
    """Monthly CPI on a full month index; a single missing month is interpolated, a longer gap is a data failure."""
    s = s.copy()
    s.index = pd.PeriodIndex(s.index, freq="M")
    s = s[~s.index.duplicated(keep="last")].sort_index()
    f = s.reindex(pd.period_range(s.index[0], s.index[-1], freq="M"))
    miss = f.isna().to_numpy()
    if (miss[1:] & miss[:-1]).any():
        raise oos.DataFailure("CPI has two or more missing months in a row")
    f = f.interpolate()
    if f.pct_change().abs().max() > 0.03:
        raise oos.DataFailure(f"CPI moved more than 3% in {f.pct_change().abs().idxmax()}")
    return f


def bxm_problem(closes: dict) -> Optional[str]:
    """Yahoo's and Cboe's histories must agree where both exist."""
    a, b = closes.get("^BXM"), closes.get("CBOE_BXM")
    if a is None or b is None or not len(a) or not len(b):
        return None
    j = pd.concat([hl._norm(a), hl._norm(b)], axis=1, sort=True).dropna()
    if len(j) < 60:
        return None
    off = float((j.iloc[:, 0] / j.iloc[:, 1] - 1).abs().quantile(0.99))
    return f"Yahoo and Cboe BXM histories differ (99th percentile gap {off:.2%})" if off > 0.005 else None


def build_rets(closes: dict, o11: pd.Series) -> pd.DataFrame:
    cal = pd.DatetimeIndex(hl._norm(closes["SPY"]).index)
    rets, srcs = hl.splice(closes, CHAINS, cal)
    rets["BXM"] = rets["BXM"] - BXM_FEE / 252.0
    rets["O11"] = o11.pct_change(fill_method=None).reindex(cal)
    rets.attrs["srcs"] = srcs
    return rets


def source_spans(srcs: pd.DataFrame) -> str:
    """Which fund stood in for each slice, and when."""
    out = []
    for c in CHAINS:
        x = srcs[c][(srcs.index >= pd.Timestamp(START)) & (srcs[c] != "")]
        out.append(c + ": " + ", ".join(f"{t} {x.index[x == t][0]:%Y-%m} to {x.index[x == t][-1]:%Y-%m}" for t in dict.fromkeys(x)))
    return "; ".join(out)


def hole_problems(srcs: pd.DataFrame) -> list:
    """Once a better source has started, falling back to a worse one means it has a hole while in use. (BXM may use either.)"""
    bad = []
    for c, chain in CHAINS.items():
        if c == "BXM":
            continue
        x = srcs[c][srcs.index >= pd.Timestamp(START)]
        rank = x.map({t: i for i, t in enumerate(chain)} | {"": len(chain)}).astype(int)
        w = rank[rank > rank.cummin()]
        if len(w):
            bad.append(f"{c} loses {chain[rank.cummin()[w.index[0]]]} from {w.index[0].date()} ({len(w)} sessions)")
    return bad


def payouts(closes: dict, raw: dict, tickers) -> dict:
    """Dividends as % a year = dividend-adjusted return minus unadjusted return, over the common history."""
    out = {}
    for t in tickers:
        a, b = closes.get(t), raw.get(t)
        if a is None or b is None or not len(a) or not len(b):
            continue
        j = pd.concat([hl._norm(a), hl._norm(b)], axis=1, sort=True).dropna()
        yrs = (j.index[-1] - j.index[0]).days / 365.25 if len(j) else 0
        if yrs >= 0.5:
            g = (j.iloc[-1] / j.iloc[0]) ** (1 / yrs)
            out[t] = float(g.iloc[0] / g.iloc[1] - 1)
    return out


def raw_fetch(tickers, start: str = ol.HISTORY_START) -> dict:
    """Closes adjusted for splits only."""
    import yfinance as yf
    out = {}
    for t in tickers:
        try:
            d = yf.download(t, start=start, auto_adjust=False, progress=False)
            c = d["Close"]
            out[t] = (c.iloc[:, 0] if isinstance(c, pd.DataFrame) else c).dropna()
        except Exception as e:
            print(f"[income_lab] unadjusted {t}: {type(e).__name__}")
    return out


def longest_hole(s: pd.Series, cal: pd.DatetimeIndex) -> int:
    s = hl._norm(s)
    c = cal[(cal >= max(s.index[0], pd.Timestamp("1999-12-01"))) & (cal <= s.index[-1])]
    return pl.max_gap(s, c) if len(c) else 10 ** 6


def ref_problems(o11: pd.Series, spy: pd.Series, ref: Path) -> list:
    """The rebuilt SPY and O11 must match offense_lab's saved run where they overlap."""
    if not Path(ref).exists():
        return [f"{ref} not found: O11 cannot be checked"]
    r = pd.read_csv(ref, index_col=0, parse_dates=True)
    bad = []
    gone = r.index[r.index >= pd.Timestamp(START)].difference(hl._norm(spy).index)
    if len(gone):
        bad.append(f"SPY lacks {len(gone)} sessions of the saved run, first {gone[0].date()}")
    for k, s in (("SPY", spy), ("O11", o11)):
        j = pd.concat([hl._norm(r[k]), hl._norm(s)], axis=1, sort=True).dropna()
        j = j / j.iloc[0]
        if len(j) < 1000:
            bad.append(f"{k}: only {len(j)} sessions overlap the saved run"); continue
        off = float((j.iloc[:, 1] / j.iloc[:, 0] - 1).abs().max())
        if off > REF_TOL[k]:
            bad.append(f"{k} is up to {off:.1%} away from offense_lab's saved run")
    return bad


def input_problems(closes: dict, rets: pd.DataFrame, cpi: pd.Series, bxm_ok: bool) -> list:
    cal, bad = rets.index, []
    for t, by in FIRST_BY.items():
        s = closes.get(t)
        if s is None or not len(s):
            bad.append(f"{t} missing"); continue
        a = hl._norm(s).index[0]
        if a > pd.Timestamp(by):
            bad.append(f"{t} starts {a.date()}, expected by {by}")
    for t in sorted(set(C3) | {"VFITX", "VWEHX", "QQQ"}):
        s = closes.get(t)
        if s is not None and len(s) and longest_hole(s, cal) > END_TOL:
            bad.append(f"{t} has a hole of {longest_hole(s, cal)} sessions")
    bad += hole_problems(rets.attrs["srcs"])
    d = rets[["BXM", "SPY"]][rets.index >= pd.Timestamp(START)].dropna()
    odd = (d["BXM"] < d["SPY"].clip(upper=0) - CC_SLACK) | (d["BXM"] > d["SPY"].clip(lower=0) + CC_SLACK)
    if odd.any():
        bad.append(f"covered-call index moved far more than the S&P 500 on {d.index[odd][0].date()}")
    for c, m in MAX_MOVE.items():
        x = rets[c][rets.index >= pd.Timestamp(START)].abs()
        if len(x.dropna()) and x.max() > m:
            bad.append(f"{c} moved {x.max():.1%} on {x.idxmax().date()} (limit {m:.1%})")
    base = cal[cal < pd.Timestamp(START)]
    if not len(base):
        return ["SPY has no session before 2000"]
    w = rets[rets.index >= pd.Timestamp(START)]
    for c in rets.columns:
        if c == "BXM" and not bxm_ok:
            s = rets["BXM"]
            f = s.first_valid_index()
            n = int(s[f:].isna().sum()) if f is not None else 0
        else:
            n = int(w[c].isna().sum())
        if n:
            bad.append(f"{c}: {n} sessions without a return")
    for t in sorted(set(C3) | {"VFITX", "VWEHX", "SCHP", "SGOV", "QQQ"}):
        s = closes.get(t)
        e = hl._norm(s).index.max() if s is not None and len(s) else None
        late = int((cal > e).sum()) if e is not None else 10 ** 6
        if late > END_TOL:
            bad.append(f"{t} missing or {late} sessions behind SPY")
    need = pd.Period(cal[-1], freq="M") - 3
    if cpi.index[0] > pd.Period("2000-01", freq="M") or cpi.index[-1] < need:
        bad.append(f"CPI covers {cpi.index[0]} to {cpi.index[-1]}")
    return bad


# ── report ──────────────────────────────────────────────────────────────────

def _p(x, nd=1):
    return "n/a" if x is None or x != x else f"{x * 100:.{nd}f}%"


def render(a: dict, funds: dict, cpi: pd.Series, stamp: str, rerun: bool) -> str:
    L = [f"# Income lab (Book C, paper only): {stamp}", "",
         f"*income_lab.py v{VERSION}. Rules: claude/book_c_income_draft_2026-12-26.md. Research, not personalized advice.*", ""]
    if rerun:
        L += ["**RE-RUN: report only. The first run's verdict stands.**", ""]
    ch = a["chosen"]
    f0 = a["figs"]["I0"]
    ok0 = f0["max_dd"] > BAR["max_dd"] and f0["real_pay_min"] >= BAR["real_pay_min"] and f0["end_median"] >= BAR["end_median"] and f0["end_worst"] >= BAR["end_worst"]
    none = (f"{', '.join(a['passed'])} met the four bars but did not earn a place against I1" if a["passed"] else "no mix passed") + "; Book C holds safe bonds only (I0) on paper"
    L += [f"**{'This re-run would have said' if rerun else 'Verdict'}: {('Book C holds ' + ch + ' (' + LABEL[ch] + ') on paper') if ch else none}.**",
          f"Passed: {', '.join(a['passed']) or 'none'}. Covered calls earned a place: {', '.join(a['cc_place']) or 'no'}. "
          f"Safe bonds alone {'meet' if ok0 else 'do NOT meet'} bars 1 to 3.", ""]
    if a.get("standin"):
        L += [f"Covered-call history before 2002 (I3, I4): {a['standin']}.", ""]
    if not a["bxm_ok"]:
        L += ["**The covered-call index has no data from 2000-01: I3 and I4 are not judged and cost no trial.**", ""]
    L += ["| Mix | Return/yr** | Worst fall | Lowest paycheck* | Value after 10 yrs*, median / worst | Beats I0: all / first / second half | Result |",
          "|---|---|---|---|---|---|---|"]
    for k in MIXES:
        if k not in a["figs"]:
            L.append(f"| {k} {LABEL[k]} | no data | | | | | not judged |"); continue
        f, w = a["figs"][k], a["figs"][k]["win"]
        res = "hurdle" if k == "I0" else ("not judged" if k not in a["judged"] else ("PASS" if k in a["passed"] else "FAIL: " + ", ".join(a["fails"][k])))
        L.append(f"| {k} {LABEL[k]} | {_p(cagr(a['navs'][k]), 2)} | {_p(f['max_dd'], 2)} | {_p(f['real_pay_min'])} of start | "
                 f"{_p(f['end_median'])} / {_p(f['end_worst'])} | {'' if w is None else ' / '.join(_p(w[x]) for x in ('all', 'first', 'second'))} | {res} |")
    n = len(a["paths"]["I0"])
    L += ["", f"*After inflation. {n} start months ({a['paths']['I0'].index[0]} to {a['paths']['I0'].index[-1]}); they overlap heavily, so only two to three are independent.",
          "Bars: fall shallower than 20%; paycheck at least 80%; value at least 90% / 65%; beats I0 in at least 60% of start months, in all and each half.",
          "**Before inflation and withdrawals. I5 uses O11, whose rules were chosen on much of this same history: a pass there is weaker evidence.", ""]
    if a["cc_vs_i1"]:
        L += ["Covered calls against I1 (needs 60%): " + ", ".join(f"{k} {_p(v)}" for k, v in a["cc_vs_i1"].items()) + ".", ""]
    L += ["## Bad markets (before withdrawals)", "", "| Mix | " + " | ".join(s[0] for s in STRESS) + " |", "|---" * (len(STRESS) + 1) + "|"]
    L += [f"| {k} | " + " | ".join(_p(window(v, s, e)) for _, s, e in STRESS) + " |" for k, v in a["navs"].items()]
    L += ["", "## The 5-year build phase (after inflation, nothing withdrawn)", "", "| Mix | Worst | Median | Stretches that lost value |", "|---|---|---|---|"]
    for k, v in a["navs"].items():
        b = build_years(v, cpi)
        if b:
            L.append(f"| {k} | {_p(b['worst'])} | {_p(b['median'])} | {_p(b['lost_share'])} |")
    L += ["", "## Other starting paychecks (report only)", "", "| Mix | " + " | ".join(f"{_p(r)}: bars failed" for r in RATES_REPORT) + " |", "|---|---|---|"]
    L += [f"| {k} | " + " | ".join(", ".join(v[r][1]) or "none" for r in RATES_REPORT) + " |" for k, v in a["rates"].items()]
    L += ["", "## Income funds from the video: 0% until eligible (report only)", "",
          "| Fund | Owns | Since | Pays/yr | Total return/yr | What it owns | Same-risk mix | Worst fall, fund / owns | Status |", "|---|---|---|---|---|---|---|---|---|"]
    for t, g in funds.items():
        if "fund" not in g:
            L.append(f"| {t} | {g['owns_ticker']} | | | | | | | {'; '.join(g['why'])} |"); continue
        L.append(f"| {t} | {g['owns_ticker']} | {g['since']} | {_p(g.get('payout'))} | {_p(g['fund'])} | {_p(g['owns'])} | {_p(g['twin'])} | {_p(g['dd_fund'])} / {_p(g['dd_owns'])} | "
                 f"{'ELIGIBLE (Matt decides)' if g['eligible'] else 'not yet: ' + '; '.join(g['why'])} |")
    L += ["", "Sources used: " + a.get("sources", "") + ".", "", "Most of these funds have only lived through a rising market. With 12 funds, one can pass by luck."]
    return "\n".join(L) + "\n"


def write_outputs(a: dict, funds: dict, cpi: pd.Series, stamp: str, out_dir: Path = OUT_DIR, log_dir: Path = LOG_DIR) -> str:
    out_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    tl = out_dir / "trial_log.csv"
    rerun = tl.exists()
    md = render(a, funds, cpi, stamp, rerun)
    if rerun:
        (log_dir / f"rerun_{stamp}.md").write_text(md)
        pd.concat([pd.read_csv(tl), pd.DataFrame([{"date": stamp, "version": VERSION, "trials": 0,
                                                    "verdict": "re-run, report only"}])]).to_csv(tl, index=False)
        return md
    pd.DataFrame(a["navs"]).round(6).to_csv(out_dir / "nav.csv")
    pd.concat({k: v.astype(float).round(6) for k, v in a["paths"].items() if len(v)}, names=["mix", "start"]).to_csv(out_dir / "paths.csv")
    js = {"version": VERSION, "asof": stamp, "chosen": a["chosen"], "passed": a["passed"], "judged": a["judged"], "fails": a["fails"],
          "figs": a["figs"], "cc_vs_i1": a["cc_vs_i1"], "cc_place": a["cc_place"], "bxm_ok": a["bxm_ok"], "standin": a.get("standin", ""), "funds": funds}
    (out_dir / "summary.json").write_text(json.dumps(js, indent=1, default=float))
    (log_dir / f"{stamp}_report.md").write_text(md)
    (log_dir / "latest.md").write_text(md)
    pd.DataFrame([{"date": stamp, "version": VERSION, "trials": len(a["judged"]), "verdict": a["chosen"] or ("NONE CHOSEN (passed: " + " ".join(a["passed"]) + ")" if a["passed"] else "NONE PASSED")}]).to_csv(tl, index=False)
    return md                                                                 # trial log last


def main(fetch: Optional[Callable] = None, get=None, pause: float = 10.0, fred_key: Optional[str] = None,
         balanced: Optional[dict] = None, out_dir: Path = OUT_DIR, log_dir: Path = LOG_DIR, ref: Path = REF_NAV,
         raw: Optional[Callable] = None, today: Optional[date] = None, short_bxm: bool = False) -> int:
    import os
    stamp = date.today().isoformat()
    fail = lambda m: (print(f"[income_lab] DATA FAILURE: {m}; nothing written, no trial spent."), 1)[1]
    yf, g = fetch or hl.yf_fetch, get or oos.http_get
    must = sorted(set(hl.all_tickers()) | set(ol.EXTRA_TICKERS) | {t for k, c in CHAINS.items() if k != "BXM" for t in c})
    closes = yf(sorted(set(must) | {"^BXM"}), start=ol.HISTORY_START)
    missing = [t for t in must if t not in closes]
    print(f"[income_lab] {VERSION}: {len(closes)} tickers; missing: {missing}")
    if missing:
        return fail(f"{missing} did not download")
    try:                                                                      # report only: never blocks the trials
        extra = yf(sorted(set(FUNDS) | set(FUNDS.values())), start=ol.HISTORY_START)
    except Exception as e:
        print(f"[income_lab] fund table unavailable ({type(e).__name__})")
        extra = {}
    try:
        closes["CBOE_BXM"] = parse_cboe(oos.fetch_source(g, "BXM", pause=pause, url=CBOE_URL))
    except Exception as e:
        print(f"[income_lab] Cboe BXM file unavailable ({type(e).__name__}); Yahoo only")
    end = hl._norm(closes["SPY"]).index[-1]
    if ((today or date.today()) - end.date()).days > 5:
        return fail(f"SPY ends {end.date()}")
    prob = bxm_problem(closes)
    if prob:
        cb = hl._norm(closes["CBOE_BXM"]).index
        if cb[0] > pd.Timestamp(START) - pd.Timedelta(days=2) or (end - cb[-1]).days > 5:
            return fail(prob)
        print(f"[income_lab] WARNING: {prob}. Cboe's own file is complete and is used alone.")
        closes.pop("^BXM")
    key = os.environ.get("FRED_API_KEY", "").strip() if fred_key is None else fred_key
    try:
        cpi = fill_cpi(pl.load_fred(CPI, g, key, pause))
    except Exception as e:
        return fail(f"CPI: {type(e).__name__}: {oos._scrub(str(e), key)}")
    if balanced is None:
        import regime_classifier as rc
        balanced = {k: float(v) for k, v in rc.target_weights(hl.REGIME, gate=False).items()}
        if {k: v for k, v in balanced.items() if v} != {k: float(v) for k, v in C3.items()}:
            return fail(f"the Balanced book is not the fixed C3 book: {balanced}")
    note = ""
    if min((hl._norm(closes[t]).index[0] for t in ("CBOE_BXM", "^BXM") if closes.get(t) is not None and len(closes[t])),
           default=end) > pd.Timestamp(START) - pd.Timedelta(days=2):
        put, lost = None, ""
        try:
            put = parse_cboe(oos.fetch_source(g, "PUT", pause=pause, url=PUT_URL), "PUT")
        except Exception as e:
            lost = f"file unavailable ({type(e).__name__})"
        st, note = standin(closes, put, pd.DatetimeIndex(hl._norm(closes["SPY"]).index), lost)
        if st is not None:
            closes["PUT_STANDIN"] = st
    o11 = ol.run_candidate("O11", ol.build_data(closes), balanced)["nav"]
    rets = build_rets(closes, o11)
    f = rets["BXM"].first_valid_index()
    if note:
        print(f"[income_lab] {note}")
    bxm_ok = f is not None and f <= rets.index[rets.index >= pd.Timestamp(START)][0]
    print(f"[income_lab] covered-call index from {f.date() if f is not None else 'nowhere'}; CPI to {cpi.index[-1]}")
    rawc = (raw or raw_fetch)(sorted(set(PAYERS) | set(FUNDS)))
    pay = payouts({**closes, **extra}, rawc, [*PAYERS, *FUNDS])
    bad = [f"{t} dividends look wrong ({_p(pay.get(t))} a year)" for t in PAYERS if not PAYOUT[0] <= pay.get(t, 0.0) <= PAYOUT[1]]
    if not bxm_ok and not short_bxm:
        bad.append("the covered-call history does not reach back to 2000-01, so I3 and I4 could not be judged (tell Claude before using --accept-short-bxm)")
    bad += input_problems(closes, rets, cpi, bxm_ok) + ref_problems(o11, closes["SPY"], ref)
    if bad:
        return fail("; ".join(bad))
    a = analyse(rets, cpi, bxm_ok)
    try:
        funds = funds_table({**closes, **extra}, rets.index, rets["BILL"])
    except Exception as e:
        print(f"[income_lab] fund table failed ({type(e).__name__}: {e}); verdicts unaffected")
        funds = {}
    for t in funds:
        funds[t]["payout"] = pay.get(t)
    a["sources"], a["standin"] = source_spans(rets.attrs["srcs"]), note if "PUT_STANDIN" in closes else (f"NOT USED: {note}" if note else "")
    print(write_outputs(a, funds, cpi, stamp, out_dir, log_dir))
    return 0


# ── selftest (offline) ──────────────────────────────────────────────────────

def selftest() -> dict:
    import contextlib
    import tempfile
    f = []
    near = lambda x, y, e=1e-9: abs(x - y) < e
    # drift, quarter-end rebalance and cost, by hand
    d = pd.DatetimeIndex(["2020-03-30", "2020-03-31", "2020-04-01"])
    r = pd.DataFrame({"A": [0, 0.10, 0.10], "B": [0, 0.0, 0.0]}, index=d)
    n = unit_nav(r, {"A": 50, "B": 50}, d)
    t1 = 1.05 - 0.025 * COST
    if not (near(n.iloc[1], t1) and near(n.iloc[2], t1 * 1.05)):
        f.append(f"unit_nav rebalance: {n.tolist()}")
    d2 = pd.DatetimeIndex(["2020-04-14", "2020-04-15", "2020-04-16"])
    if not near(unit_nav(r.set_axis(d2), {"A": 50, "B": 50}, d2).iloc[2], 0.5 * 1.21 + 0.5):
        f.append("unit_nav must drift inside a quarter")
    # paycheck, flat market and flat prices: 4% stays 4%, no skips or cuts except the 5.5% rule
    one = np.ones(61)                                # 5 years: over 10, a flat market really does reach the 5.5% line
    p = pay_path(one, one, 12)
    w = 1.0
    for i in range(60):
        w -= RATE / 12 * (1 + COST)
    if not (near(p["paid"], RATE * 5) and near(p["end"], w) and near(p["total"], p["paid"] + p["end"]) and p["cuts"] == 0):
        f.append(f"flat path: {p}")
    # inflation 1%/month, asset keeps pace: raised each January by CPI, November to November
    inf = 1.01 ** np.arange(61)
    p = pay_path(inf, inf, 11)                       # starts in November: first January sees no November-to-November rise
    if not (p["cuts"] == 0 and p["skips"] == 0 and near(p["real_pay_min"], 1 / 1.01 ** 13, 1e-9)):
        f.append(f"inflation path: {p}")
    # short path by hand, start end-October, prices +2% in November: January raise 2%, using November not December
    v, c = np.ones(5), np.array([1.0, 1.02, 1.5, 1.5, 1.5])
    p = pay_path(v, c, 10)
    exp = RATE / 12 * (1 / 1.02 + 1 / 1.5 + 1.02 / 1.5 + 1.02 / 1.5)
    if not near(p["paid"], exp):
        f.append(f"January raise must use November CPI: {p['paid']} vs {exp}")
    # a loss with a paycheck above 4% of the book: no raise; a deep loss: 10% cut
    v = np.array([1.0, 0.9, 0.9, 0.9, 0.9])
    p = pay_path(v, c, 10)
    if p["skips"] != 1 or p["cuts"] != 0 or not near(p["paid"], RATE / 12 * (1 / 1.02 + 3 / 1.5)):
        f.append(f"skip rule: {p}")
    v = np.array([1.0, 0.6, 0.6, 0.6, 0.6])
    p = pay_path(v, c, 10)
    if p["cuts"] != 1 or not near(p["paid"], RATE / 12 * (1 / 1.02 + 1 / 1.5 + 1.8 / 1.5)):
        f.append(f"cut rule: {p}")
    v = np.array([1.0, 1.0, 1.0, 0.6, 0.6])                 # the fall comes in January itself: not "lost" yet, so raised, then cut
    p = pay_path(v, c, 10)
    if p["skips"] != 0 or p["cuts"] != 1:
        f.append(f"the loss test runs to December; the 5.5% test uses today's value: {p}")
    v = np.array([1.0, 0.9, 0.9, 2.0, 2.0])                 # lost, but the paycheck is under 4% of the book: raised
    if pay_path(v, c, 10)["skips"] != 0:
        f.append("no skip while the paycheck is under 4% of the book")
    if not near(pay_path(np.array([1.0, 0.001, 0.001]), np.ones(3), 5)["end"], 0.0):
        f.append("an empty book pays nothing")
    if not near(pay_path(np.ones(5), np.array([1.0, .9, .9, .9, .9]), 10)["paid"], RATE / 12 * 4 / .9):
        f.append("falling prices never cut the paycheck")
    # bars at their edges
    ix = pd.period_range("2000-01", periods=10, freq="M")
    P = lambda tot, pay=0.8, end=0.9: pd.DataFrame({"total": tot, "real_pay_min": pay, "end": end}, index=ix)
    z = P([1.0] * 10)
    navd = lambda x: pd.Series([1.0, x, 1.0])
    ok = [2.0, 2, 2, 0, 0, 2, 2, 2, 0, 0]
    cases = [("edge pass", navd(0.8001), P(ok), []), ("20% fall fails", navd(0.80 - 1e-12), P(ok), ["1 drop"]),
             ("paycheck", navd(0.9), P(ok, pay=0.7999), ["2 paycheck"]), ("median", navd(0.9), P(ok, end=0.8999), ["3 principal"]),
             ("worst", navd(0.9), P(ok, end=[1.0] * 9 + [0.6499]), ["3 principal"]),
             ("one half", navd(0.9), P([2.0, 2, 2, 2, 2, 2, 2, 0, 0, 0]), ["4 hurdle"]),
             ("other half", navd(0.9), P([2.0, 2, 0, 0, 0, 2, 2, 2, 2, 2]), ["4 hurdle"]), ("ties lose", navd(0.9), z, ["4 hurdle"])]
    for name, nv, pp, want in cases:
        got = bars(nv, pp, z)[1]
        if got != want:
            f.append(f"bars {name}: {got} != {want}")
    pth = {"I1": P([1.0] * 10), "I2": P([2.0] * 5 + [0.0] * 5), "I5": P([2.0] * 6 + [0.0] * 4)}
    if cc_places(["I1", "I3"], {"I3": 0.6, "I4": 1.0}) != ["I3"] or cc_places(["I3"], {"I3": 0.59}) or cc_places([], {"I3": 1.0}):
        f.append("covered calls need all four bars and 60% against I1")
    if bars(navd(0.9), P(ok, pay=[1.0] * 9 + [0.79]), z)[1] != ["2 paycheck"]:
        f.append("the paycheck bar is on the worst start month")
    if {k: v for k, v in MIXES.items()} != {"I0": {"NOTE": 50, "TIPS": 50}, **{k: {g: 40, "NOTE": 20, "TIPS": 20, "BILL": 20} for k, g in
            (("I1", "SPY"), ("I2", "SCHD"), ("I3", "BXM"), ("I5", "O11"))}, "I4": {"BXM": 60, "NOTE": 15, "TIPS": 15, "BILL": 10}}:
        f.append("the mixes are frozen")
    if CHAINS["TIPS"] != ["SCHP", "TIP", "VIPSX", "VFITX"] or CHAINS["BILL"] != ["SGOV", "BIL", "^IRX"] or CHAINS["SCHD"] != ["SCHD", "DVY", "VIVAX"]:
        f.append("the fund chains are frozen")
    p = pay_path(np.ones(2), np.array([1.0, 2.0]), 5)
    if not near(p["end"], (1 - RATE / 12 * (1 + COST)) / 2) or not near(p["paid"], RATE / 24):
        f.append("value and income are after inflation")
    v = np.concatenate([[1.0], np.full(13, 0.9), np.full(13, 0.95)])        # lost in year 1, gained in year 2 though still under the start
    if pay_path(v, 1.001 ** np.arange(27), 10)["skips"] != 1:
        f.append("each review compares with the last one, not with the start")
    if choose(["I1", "I2"], pth) != "I1" or choose(["I1", "I5"], pth) != "I5" or choose([], pth) is not None or choose(["I2"], pth) != "I2":
        f.append("choose: the simplest passing mix unless beaten in 60% of start months")
    # inputs
    c0 = pd.Series([100.0, 101.0, 103.0], index=pd.to_datetime(["2025-08-01", "2025-09-01", "2025-11-01"]))
    if not near(fill_cpi(c0)[pd.Period("2025-10", "M")], 102.0):
        f.append("a single missing CPI month is interpolated")
    try:
        fill_cpi(c0.set_axis(pd.to_datetime(["2025-08-01", "2025-09-01", "2025-12-01"])))
        f.append("two missing CPI months must fail")
    except oos.DataFailure:
        pass
    try:
        fill_cpi(pd.Series([1.0, 1.04], index=pd.to_datetime(["2025-08-01", "2025-09-01"])))
        f.append("a 4% monthly CPI jump must fail")
    except oos.DataFailure:
        pass
    if parse_cboe(b"DATE,BXM\n01/03/2000,500.5\n01/04/2000,0\n").tolist() != [500.5]:
        f.append("Cboe file parsing")
    # fund gate
    rng = np.random.default_rng(3)
    ix = pd.bdate_range("2022-01-03", periods=900)
    u, b = pd.Series(rng.normal(0.0004, 0.01, 900), index=ix), pd.Series(0.0001, index=ix)
    half = 0.5 * u + 0.5 * b
    g = fund_gate(half + 0.0001, u, b)
    if not g["eligible"] or not near(g["beta"], 0.5, 1e-6):
        f.append(f"a fund ahead of its same-risk mix throughout is eligible: {g}")
    if fund_gate(half, u, b)["eligible"] or fund_gate((half + 0.0002)[:700], u, b)["eligible"]:
        f.append("no edge, or under 36 months, is not eligible")
    late = half + np.where(np.arange(900) < 450, 0.0006, -0.0001)
    if fund_gate(late, u, b)["eligible"]:
        f.append("the fund gate needs both halves")
    if fund_gate(1.6 * u + 0.0004, u, b)["eligible"]:
        f.append("a fund that falls further than what it owns is not eligible")
    # end to end on made-up prices
    cl = _fake()
    cpi_idx = pd.date_range("1999-01-01", cl["SPY"].index[-1], freq="MS")
    cpi_csv = ("observation_date,CPIAUCNS\n" + "\n".join(f"{x.date()},{100 * 1.002 ** i:.4f}" for i, x in enumerate(cpi_idx))).encode()

    def get(url, *a, **k):
        if "cboe" in url:
            raise OSError("offline")
        return cpi_csv
    ft = lambda store: (lambda t, start=None: {x: store[x] for x in t if x in store})
    bal = {k: float(v) for k, v in C3.items()}
    with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()) as buf:
        ref = Path(td) / "ref.csv"
        pd.DataFrame({"SPY": cl["SPY"], "O11": ol.run_candidate("O11", ol.build_data(cl), bal)["nav"]}).to_csv(ref)
        go = lambda store, nm, g_=get, acc=False, raw_=None: (main(ft(store), g_, 0.0, "", bal, Path(td) / nm, Path(td) / (nm + "l"), ref,
                                                   raw_ or (lambda ts: {t: store[t] / 1.03 ** (np.arange(len(store[t])) / 261) for t in ts if t in store}),
                                                   date(2014, 1, 2), acc), Path(td) / nm)
        rc0, o = go(cl, "a")
        if rc0 != 0:
            f.append("end to end run failed: " + buf.getvalue()[-300:])
        else:
            js = json.loads((o / "summary.json").read_text())
            if js["judged"] != list(CANDS) or len(js["funds"]) != 12 or int(pd.read_csv(o / "trial_log.csv")["trials"].iloc[0]) != 5:
                f.append(f"end to end content: {js['judged']} {len(js['funds'])}")
            nv = pd.read_csv(o / "nav.csv", index_col=0, parse_dates=True)
            rets = build_rets(cl, ol.run_candidate("O11", ol.build_data(cl), bal)["nav"])
            chk = unit_nav(rets, MIXES["I3"], nv.index)
            if not near(nv["I3"].iloc[-1], round(chk.iloc[-1], 6), 2e-6) or nv.index[0] != rets.index[rets.index < pd.Timestamp(START)][-1]:
                f.append("nav.csv must hold the mixes, from the last session of 1999")
            raw = hl.ticker_returns(cl, "^BXM", rets.index)
            if not near(float((raw - rets["BXM"]).dropna().mean() * 252), BXM_FEE, 1e-9):
                f.append("the covered-call index must carry its fee")
            pt = pd.read_csv(o / "paths.csv", index_col=[0, 1])
            if not near(js["cc_vs_i1"]["I3"], wins(pt.loc["I3"], pt.loc["I1"])["all"], 0.021) or js["cc_vs_i1"]["I3"] == js["figs"]["I3"]["win"]["all"]:
                f.append("covered calls are compared with I1")
            if pt.loc["I0"].index[-1] != str(pd.Period("2013-12", "M") - MONTHS):
                f.append(f"the last start month has exactly 10 years after it: {pt.loc['I0'].index[-1]}")
            q = hl.ticker_returns(cl, "QQQ", rets.index)[js["funds"]["QQQI"]["since"]:]
            if not near(js["funds"]["QQQI"]["owns"], float((1 + q).prod() ** (252 / len(q)) - 1), 1e-6):
                f.append("each fund is compared with what it owns")
            go(cl, "a")
            if len(pd.read_csv(o / "trial_log.csv")) != 2 or json.loads((o / "summary.json").read_text()) != js:
                f.append("a re-run may not touch the first run's result")
        full = json.loads((Path(td) / "a" / "summary.json").read_text()) if rc0 == 0 else {}
        short = {**cl, "^BXM": cl["^BXM"]["2001-06-01":]}
        cb = ("DATE,BXM\n" + "\n".join(f"{i:%m/%d/%Y},{x:.6f}" for i, x in short["^BXM"].items())).encode()
        rcs, o = go(short, "s")
        if rcs != 1 or o.exists():
            f.append("a short covered-call history spends nothing unless accepted")
        rc1, o = go(short, "b", lambda url, *a, **k: cb if "cboe" in url else cpi_csv, True)
        js = json.loads((o / "summary.json").read_text()) if rc1 == 0 else {}
        if js.get("judged") != ["I1", "I2", "I5"] or js.get("chosen") in CC or js.get("cc_place") or "I3" not in js.get("figs", {}):
            f.append(f"a short covered-call history is reported, never judged: {js.get('judged')}")
        for nm, bad in (("stale", {**cl, "SCHD": cl["SCHD"][:-10]}), ("hole", {**cl, "VFITX": cl["VFITX"].drop(cl["VFITX"].index[2000:2010])}),
                        ("print", {**cl, "VFITX": cl["VFITX"].where(cl["VFITX"].index != cl["VFITX"].index[1500], cl["VFITX"] * 0.9)}),
                        ("lateTIPS", {**cl, "VIPSX": cl["VIPSX"]["2003-01-01":]}), ("credit", {**cl, "VWEHX": cl["VWEHX"].drop(cl["VWEHX"].index[900:1300])}),
                        ("backup hole", {**cl, "SGOV": cl["SGOV"]["2005-01-03":], "BIL": cl["BIL"].drop(cl["BIL"].index[900:910])}),
                        ("old", {**cl, "SPY": cl["SPY"][:-8]}), ("days", {**cl, "SPY": cl["SPY"].drop(cl["SPY"].index[1200:1205])}),
                        ("ccprint", {**cl, "^BXM": cl["^BXM"].where(cl["^BXM"].index != cl["^BXM"].index[1500], cl["^BXM"] * 0.9)}),
                        ("engine late", {**cl, "XLE": cl["XLE"][:-10]}), ("engine hole", {**cl, "XLE": cl["XLE"].drop(cl["XLE"].index[900:910])}),
                        ("signal", {**cl, "QQQ": cl["QQQ"] * np.linspace(1, 3, len(cl["QQQ"]))}),
                        ("gone", {k: v for k, v in cl.items() if k != "VFITX"})):
            rcx, o = go(bad, nm)
            if rcx != 1 or o.exists():
                f.append(f"{nm}: a data failure must write nothing")
        if main(ft(cl), get, 0.0, "", bal, Path(td) / "t", Path(td) / "tl", ref, lambda ts: {t: cl[t] / 1.03 ** (np.arange(len(cl[t])) / 261) for t in ts if t in cl},
                date(2014, 2, 3)) != 1:
            f.append("prices a month old must stop the run")
        bx = cl["^BXM"]
        yr = lambda x, y: float(x[:f"{y}-12-31"].iloc[-1] / x[:f"{int(y) - 1}-12-31"].iloc[-1] - 1)
        n_ = np.arange(len(bx))
        up = bx * np.exp(0.0002 * n_ + 0.01 * np.sin(n_ / 40))                      # the same trade, richer and by a changing amount

        def cboe(put):
            csv = lambda n, x: ("DATE," + n + "\n" + "\n".join(f"{i:%m/%d/%Y},{v:.8f}" for i, v in x.items())).encode()
            return lambda url, *a, **k: csv("PUT", put) if "PUT_" in url else (csv("BXM", bx["2002-03-22":]) if "cboe" in url else cpi_csv)
        late, pub = {**cl, "^BXM": bx["2002-03-25":]}, dict(PUBLISHED)
        try:
            PUBLISHED.update({"BXM": {y: yr(bx, y) for y in ("2000", "2001", "2002")}, "PUT": {y: yr(up, y) for y in ("2000", "2001", "2002")}})
            rcx, o = go(late, "standin", cboe(up))
            if rcx != 0:
                f.append("a sound stand-in must be used")
            else:
                js2, nv2 = json.loads((o / "summary.json").read_text()), pd.read_csv(o / "nav.csv", index_col=0, parse_dates=True)
                nv1 = pd.read_csv(Path(td) / "a" / "nav.csv", index_col=0, parse_dates=True)
                off_ = lambda d: abs(float(nv2["I4"][:d].iloc[-1] / nv1["I4"][:d].iloc[-1] - 1))
                if js2["judged"] != list(CANDS) or max(off_("2000-12-31"), off_("2001-12-31"), off_("2002-03-22"), off_("2013-12-31")) > 2e-3:
                    f.append(f"the stand-in must land on the covered-call index's own yearly returns: {[off_(d) for d in ('2000-12-31', '2001-12-31', '2002-03-22', '2013-12-31')]}")
                if "before 2002" not in (Path(td) / "standinl" / "latest.md").read_text() or not js2["standin"]:
                    f.append("the report must name the stand-in")
            dn = bx * np.exp(-0.0001 * n_)                                           # poorer than covered calls: raised to their level too
            was = dict(PUBLISHED["PUT"])
            PUBLISHED["PUT"] = {y: yr(dn, y) for y in ("2000", "2001", "2002")}
            got, why = standin({"SPY": cl["SPY"], "CBOE_BXM": bx["2002-03-22":]}, dn, pd.DatetimeIndex(cl["SPY"].index))
            PUBLISHED["PUT"] = was
            if got is None or not near(yr(got, "2000"), yr(bx, "2000"), 1e-9) or not near(got.iloc[-1] / got[:"2001-12-31"].iloc[-1],
                                                                                          bx["2002-03-22"] / bx[:"2001-12-31"].iloc[-1], 1e-9):
                f.append(f"each year equals the covered-call index's published return, up or down: {why}")
            flat = up.copy()
            for a_, z_ in (("1999-12-31", "2000-12-29"), ("2000-12-29", "2001-12-31"), ("2001-12-31", "2002-03-22")):     # right totals, no daily life
                w_ = flat[a_:z_].index
                flat[w_] = np.exp(np.linspace(np.log(up[w_[0]]), np.log(up[w_[-1]]), len(w_)))
            early = up.index < pd.Timestamp("2002-03-22")
            keep = ~early | (np.arange(len(up)) % 4 == 0) | up.index.isin(pd.to_datetime(["1999-12-31", "2000-12-29", "2001-12-31"]))
            smooth, w_ = up.copy(), up["2000-12-29":"2001-06-29"].index
            smooth[w_] = np.exp(np.linspace(np.log(up[w_[0]]), np.log(up[w_[-1]]), len(w_)) + 0.0002 * (np.arange(len(w_)) % 2))
            step = up.where(up.index < pd.Timestamp("2001-06-15"), up * 1.025)
            lone = up.where(up.index < pd.Timestamp("2003-01-02"), 100 * np.exp(np.cumsum(np.random.default_rng(5).normal(0, 0.01, len(up)))))
            for nm, pt_, want in (("unlike", lone, "correlation with covered"), ("alsolate", up["2001-01-01":], "no row"), ("sparse", up[keep], "no row"),
                                  ("flat", flat, "believable"), ("step", step, "published"), ("smooth half", smooth, "believable"), ("no 2002", up[:"2002-10-01"], "no row"), ("missing", None, "gone")):
                got, why = standin({"SPY": cl["SPY"], "CBOE_BXM": bx["2002-03-22":]}, pt_, pd.DatetimeIndex(cl["SPY"].index), "gone")
                if got is None or "was not used" not in why or want not in why or "S&P 500 (x" not in why:
                    f.append(f"{nm}: an unfit put-write file gives way to the S&P 500's shape, with the reason: {why}")
                elif not near(yr(got, "2000"), yr(bx, "2000"), 1e-9) or not near(yr(got, "2001"), yr(bx, "2001"), 1e-9) or \
                        not near(got.iloc[-1] / got[:"2001-12-31"].iloc[-1], bx["2002-03-22"] / bx[:"2001-12-31"].iloc[-1], 1e-9):
                    f.append(f"{nm}: the level is the covered-call index's whatever lends the shape")
            for nm, pt_ in (("no join row", up.drop(pd.Timestamp("2002-03-22"))), ("no year-end row", up.drop(pd.Timestamp("2002-12-31")))):
                got, why = standin({"SPY": cl["SPY"], "CBOE_BXM": bx["2002-03-22":]}, pt_, pd.DatetimeIndex(cl["SPY"].index))
                if got is None or "was not used" in why or got.index[-1] != pd.Timestamp("2002-03-22"):
                    f.append(f"{nm}: one missing row does not matter: {why}")
            got, why = standin({"SPY": cl["SPY"], "CBOE_BXM": bx["2002-03-22":]}, None, pd.DatetimeIndex(cl["SPY"].index))
            g_, t_ = got.pct_change().dropna(), bx.pct_change()
            if not 0.55 < g_.std() / cl["SPY"].pct_change()[g_.index].std() < 0.65 or g_.corr(t_[g_.index]) < 0.95:
                f.append("the S&P 500 shape is scaled to how covered calls move")
            if standin({"SPY": cl["SPY"], "CBOE_BXM": bx["2002-03-22":].drop(pd.Timestamp("2002-12-31"))}, up, pd.DatetimeIndex(cl["SPY"].index))[0] is None:
                f.append("one missing covered-call row at the year-end does not matter")
            nz = np.random.default_rng(8).normal(0, 0.02, len(bx))
            noisy = (bx * np.exp(np.cumsum(nz - np.where(bx.index < pd.Timestamp("2003-01-01"), nz, 0))))["2002-03-22":]
            for bad_b in (bx["2002-05-02":], bx["2002-03-22":].drop(bx["2002-12-24":"2003-01-03"].index), bx["2002-03-22":] * 0 + 100, cl["SPY"]["2002-03-22":], noisy,
                          bx["2002-03-22":] * np.exp(0.5 * np.clip(np.arange(len(bx["2002-03-22":])) / 200, 0, 1))):
                if standin({"SPY": cl["SPY"], "CBOE_BXM": bad_b}, None, pd.DatetimeIndex(cl["SPY"].index))[0] is not None:
                    f.append("covered calls that start late, lack a year-end or do not track the S&P 500 cannot be extended")
            rcx, o = go(late, "sparse", cboe(up[keep]))
            if rcx != 0 or "not used" not in json.loads((o / "summary.json").read_text())["standin"]:
                f.append("the report must say which shape was used")
            wide = up.where(~((up.index > pd.Timestamp("2001-12-31")) & (up.index < pd.Timestamp("2002-12-31"))),
                            up * np.where(up.index <= pd.Timestamp("2002-03-22"), np.exp(0.08 * np.clip((up.index - pd.Timestamp("2001-12-31")).days, 0, 81) / 81),
                                          np.exp(0.08 * np.clip((pd.Timestamp("2002-12-31") - up.index).days, 0, 284) / 284)))
            got, why = standin({"SPY": cl["SPY"], "CBOE_BXM": bx["2002-03-22":]}, wide, pd.DatetimeIndex(cl["SPY"].index))
            if got is None or "was not used: early 2002 would need" not in why:
                f.append(f"a large early-2002 correction must be refused: {why}")
        finally:
            PUBLISHED.clear()
            PUBLISHED.update(pub)
        if PUBLISHED != {"BXM": {"2000": 0.074, "2001": -0.109, "2002": -0.076}, "PUT": {"2000": 0.131, "2001": -0.106, "2002": -0.086}}:
            f.append("the published returns are fixed")
        rcx, o = go(cl, "nodiv", raw_=lambda ts: {t: cl[t] * (1.0 if t == "SCHD" else 1.03 ** (-np.arange(len(cl[t])) / 261)) for t in ts if t in cl})
        if rcx != 1 or o.exists():
            f.append("a fund without its dividends must stop the run")
        rcx, o = go({**cl, "VIPSX": cl["VIPSX"].drop(cl["VIPSX"].index[3000:3010])}, "unused")
        if rcx != 0:
            f.append("a hole in a fund no longer in use must not stop the run")
        cb = ("DATE,BXM\n" + "\n".join(f"{i:%m/%d/%Y},{x:.6f}" for i, x in cl["^BXM"].items())).encode()
        two = lambda url, *a, **k: cb if "cboe" in url else cpi_csv
        if go({**cl, "^BXM": cl["^BXM"].shift(1).dropna()}, "shift", two)[0] != 0:
            f.append("a faulty Yahoo history must not veto a complete Cboe file")
        rcx, o = go({k: v for k, v in cl.items() if k not in FUNDS}, "nofund")
        if rcx != 0:
            f.append("missing income funds never block the trials")
    rets = build_rets(cl, ol.run_candidate("O11", ol.build_data(cl), bal)["nav"])
    cp = fill_cpi(pd.Series(100.0, index=cpi_idx))
    real = globals()["bars"]
    try:
        for win_i1, want in ((False, None), (True, "I3")):
            r2 = rets.assign(BXM=rets["SPY"] + (0.0005 if win_i1 else -0.0005))
            only = unit_nav(r2, MIXES["I3"], r2.index[r2.index >= r2.index[r2.index < pd.Timestamp(START)][-1]])
            globals()["bars"] = lambda nav, p, p0: (real(nav, p, p0)[0], [] if nav.equals(only) else ["x"])
            a2 = analyse(r2, cp, True)
            if (want is None) != ("did not earn a place" in render(a2, {}, cp, "x", False)):
                f.append("the report must say why a passing covered-call mix was not chosen")
            if a2["chosen"] != want:
                f.append(f"a covered-call mix may be chosen only if it earned its place (ahead of I1: {win_i1})")
    finally:
        globals()["bars"] = real
    off = {"^BXM": cl["^BXM"], "CBOE_BXM": cl["^BXM"] * np.linspace(1, 1.1, len(cl["^BXM"]))}
    if bxm_problem(off) is None or bxm_problem({**off, "CBOE_BXM": cl["^BXM"] * 1.0001}) is not None:
        f.append("two covered-call histories that disagree must stop the run")
    if any(sum(m.values()) != 100 for m in MIXES.values()) or sum(C3.values()) != 100:
        f.append("every mix sums to 100")
    return {"ok": not f, "failures": f}


def _fake() -> dict:
    """Made-up prices, 1999 to 2013: long enough for 10-year paycheck paths."""
    rng = np.random.default_rng(11)
    cal = pd.bdate_range("1999-01-04", "2013-12-31")
    n = len(cal)
    mk = rng.normal(0.0004, 0.010, n)
    s = lambda b, m, v: pd.Series(100 * np.exp(np.cumsum(b * mk + rng.normal(m, v, n))), index=cal)
    out = {t: s(0.0, 0.0002, 0.003) for t in set(hl.all_tickers()) | set(ol.EXTRA_TICKERS)}
    out |= {"SPY": pd.Series(100 * np.exp(np.cumsum(mk)), index=cal), "QQQ": s(1.2, 0, 0.005), "^BXM": s(0.6, 0.0001, 0.001),
            "SCHD": s(0.9, 0.0001, 0.003), "IWM": s(1.1, 0, 0.005), "^IRX": pd.Series(3.0, index=cal)}
    for t in ("DVY", "VIVAX", "VFITX", "SCHP", "TIP", "VIPSX"):
        out[t] = s(0.0, 0.0001, 0.002)
    for t in ("SGOV", "BIL"):
        out[t] = s(0.0, 0.0001, 0.0002)
    for t, u in FUNDS.items():
        out[t] = s(0.6, 0.0001, 0.003)["2010-06-01":]
    return out


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        res = selftest()
        print(json.dumps(res, indent=2))
        sys.exit(0 if res["ok"] else 1)
    sys.exit(main(short_bxm="--accept-short-bxm" in sys.argv))
