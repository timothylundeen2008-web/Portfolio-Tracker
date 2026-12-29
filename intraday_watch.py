"""
intraday_watch.py  (v1.2 — 2026-12-10: N142 — open swing positions are watched (paper books); the
                    outside clock (cron-job.org) starts it in market hours. v1.1 — 2026-11-20; v1.1: engine-mode drawdown wording (the breaker is retired),
                    moves over 5 and 10 sessions, sharp rallies, sector breadth thrust,
                    SPY/QQQ 200-day closes that drive the O11 engine)
──────────────────────────────────────
Three intraday checks on trading days (about 11:00, 1:30 and 2:45 PM ET;
GitHub may start them late). ALERT-ONLY: the model portfolio still changes
only on closes, so the test record stays clean. What this adds is time —
a fast fall is flagged while there is still a session left to act in, and
the 2:45 run is a pre-close verdict on whether a close-based rule is about
to fire.

WHAT IT CHECKS (against the model portfolio you SHOULD hold)
  1. Circuit breaker  — model book value at live prices vs its peak.
                         ALERT if it would close at/below -8% (breaker trips),
                         WARN at -5%.
  2. Fast fall        — a held sleeve down more than max(3%, 2.5x its daily
                         20-day volatility) today.
  3. Trend break      — a held sleeve that closed above its 200-day yesterday
                         and is below it now.
  4. Market stress    — SPY -3% or worse; VIX >= 30 or +25% today; HYG
                         lagging IEF by 1.25%+ (an intraday credit proxy:
                         HY OAS itself only updates once a day, a day late).
  5. Trigger met      — an add the entry gate is holding back whose release
                         level is now exceeded (INFO only: it executes only
                         if it holds to the close).
  6. Multi-day moves  — SPY, QQQ, IWM down or up 5%+ over 5 sessions or 8%+
                         over 10 (a slide made of small days, or a sharp rally).
  7. Sharp up day     — SPY +2.5% or QQQ/IWM +3.5% today (drops: SPY -3%,
                         QQQ/IWM -3.5%).
  8. Breadth thrust   — 9+ of the 11 sector ETFs above their 50-day today
                         after 3 or fewer 5 sessions ago (often the turn).
  9. Engine closes    — SPY/QQQ crossing their 200-day. The O11 engine acts on
                         2 consecutive closes: WARN on the first cross, ALERT
                         when today's close would be the second.
  10. Swing positions (v1.2, N142) — every open position in the M0-T paper record and the swing
                         engine book: ALERT at or through its disaster stop (a resting stop would have
                         filled), WARN below its closing stop (ALERT on a pre-close run: the exit fires at
                         the next open if it closes there), ALERT when down 7%+ today. A swing source that
                         cannot be read, or an M0-T record older than the last session, is a WARN, never
                         silence. The disaster stop is tested against today's LOW (a resting stop fills on a
                         touch). Positions with an exit already due at today's open are skipped. Positions
                         FILLED at today's open appear only after the evening run (the books update then).
  In engine mode (breaker column "ENGINE") the -5% / -8% breaker lines are
  retired; the drawdown is shown and a WARN fires near -10% (alerts.py sends
  the close-based -10% / -15% notices).

HOW IT EMAILS
  It opens one GitHub issue per day ("Intraday watch — YYYY-MM-DD") that
  @mentions the repo owner, so GitHub emails you. Later runs that day add a
  comment ONLY for alerts not already reported — no repeat emails for the
  same condition. Yesterday's issue is closed automatically. INFO-only runs
  never open an issue. Every run writes its full table to the Actions run page.

v1.3 (2026-12-28):
  N161  A price that did not arrive is said, never skipped in silence. Missing tickers get one retry, one at a
        time. What is still missing is listed as NOT CHECKED, and a held fund with no price makes the drawdown a
        partial figure, labelled so. It is emailed when SPY or every price is missing, and on a pre-close run.
        A last bar from an earlier day counts as missing: it would read yesterday's move as today's.
  N163  The near -10% drawdown warning is emailed once, then again only if it is a full point worse than the last
        report, or if a close has been back above the line since. The 200-day texts say what the cross means.

No commits, no secrets beyond the workflow's own token (issues: write).
"""
from __future__ import annotations

import glob
import json
import math
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

BOOK_FILE = Path("data/model_book.csv")
M0T_FILE = Path("data/m0t_paper/summary.json")          # v1.2 (N142)
SWING_LEDGER = Path("data/swing_engine/ledger.csv")     # v1.2 (N142)
SWING_DAY_PCT = -7.0                                    # v1.2: a swing position down this much today
BRIEF_GLOB = "logs/brief/*_brief.json"
CASH = {"SGOV", "USFR", "BIL", "SHV"}
SECTORS = ["XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU", "XLB", "XLRE", "XLC"]
WATCH_EXTRA = ["SPY", "QQQ", "IWM", "^VIX", "HYG", "IEF"] + SECTORS

BREAKER_DD = -8.0
WARN_DD = -5.0
FAST_FALL_MIN_PCT = 3.0
FAST_FALL_SIGMA = 2.5
SPY_DROP_PCT = -3.0
SPY_RALLY_PCT = 2.5
IDX_DAY_PCT = 3.5                  # QQQ, IWM one-day move, either way
MULTI = ((5, 5.0), (10, 8.0))      # (sessions, % either way) for SPY, QQQ, IWM
THRUST_NOW, THRUST_BEFORE = 9, 3
ENGINE_DD_WARN = -9.0              # engine mode: warn as the book nears the -10% alert
DD_REPEAT_STEP = 1.0               # N163: a repeat drawdown email needs to be this many points worse
VIX_LEVEL = 30.0
VIX_JUMP_PCT = 25.0
CREDIT_PROXY_PCT = -1.25
MIN_WEIGHT = 1.0
PRE_CLOSE_HOUR = 14.5            # runs at/after 2:30 PM ET are "pre-close"
LABEL = "intraday-watch"


# ── inputs ───────────────────────────────────────────────────────────────────

def load_model(book_file: Path = BOOK_FILE, brief_glob: str = BRIEF_GLOB) -> dict:
    """Latest model state: weights, NAV, peak, breaker, as-of date; plus the
    entry-gate states from the newest brief."""
    out = {"available": False, "gates": {}}
    briefs = sorted(glob.glob(brief_glob))
    brief = {}
    if briefs:
        try:
            brief = json.load(open(briefs[-1]))
        except Exception:
            brief = {}
    out["gates"] = ((brief.get("regime") or {}).get("gates_today") or {})
    try:
        if Path(book_file).exists():
            b = pd.read_csv(book_file).sort_values("date")
            t = b.iloc[-1]
            out.update(available=True, source="model book", date=str(t["date"]), regime=t["regime"],
                       weights=json.loads(t["weights"]), nav=float(t["nav"]), peak=float(t["peak"]),
                       breaker=t["breaker"])
            return out
    except Exception as e:
        out["error"] = f"model book unreadable: {e}"
    sm = ((brief.get("model") or {}).get("summary") or {})
    if sm.get("weights"):
        out.update(available=True, source="latest brief", date=sm.get("date"), regime=sm.get("regime"),
                   weights=sm["weights"], nav=sm.get("nav", 100.0), peak=sm.get("peak", 100.0),
                   breaker=sm.get("breaker", "OFF"))
    return out


def load_dd_closes(book_file: Path = BOOK_FILE) -> list:
    """[(date, drawdown %)] at each close in the model book; [] when it cannot be read."""
    try:
        b = pd.read_csv(book_file)
        return [(str(d)[:10], float(x)) for d, x in zip(b["date"], b["drawdown_pct"]) if x == x]
    except Exception:
        return []


def load_swing(m0t_file: Path = M0T_FILE, ledger: Path = SWING_LEDGER) -> dict:
    """v1.2 (N142): open swing positions (both books are paper): the M0-T paper record's open list (with
    its closing and disaster stops) and the swing engine book's last ledger row (no stops; cash skipped)."""
    out = {"positions": [], "errors": [], "asof": None}
    try:
        if Path(m0t_file).exists():
            _js = json.load(open(m0t_file))
            out["asof"] = _js.get("asof")
            for p in (_js.get("open") or []):
                if p.get("exit_next_open"):          # review: already sold at today's open
                    continue
                if p.get("ticker"):
                    out["positions"].append({"book": "M0-T paper", "ticker": str(p["ticker"]),
                                             "stop": p.get("stop"), "disaster_stop": p.get("disaster_stop")})
    except Exception as e:
        out["errors"].append(f"M0-T paper record unreadable ({type(e).__name__})")
    try:
        if Path(ledger).exists():
            b = pd.read_csv(ledger)
            if len(b):
                for t, n in (json.loads(b.iloc[-1]["holdings"] or "{}") or {}).items():
                    if t not in CASH and float(n) > 0:
                        out["positions"].append({"book": "swing engine", "ticker": str(t),
                                                 "stop": None, "disaster_stop": None})
    except Exception as e:
        out["errors"].append(f"swing engine ledger unreadable ({type(e).__name__})")
    return out


def _num(x) -> Optional[float]:
    try:
        v = float(x)
        return v if v == v and v > 0 else None
    except (TypeError, ValueError):
        return None


def missing_today(expected, closes: dict, today) -> list:
    """Expected tickers with no price bar for today (absent, empty, or a last bar from an earlier day)."""
    d = pd.Timestamp(today).normalize()
    return [t for t in expected if closes.get(t) is None or closes[t].empty
            or pd.Timestamp(closes[t].index[-1]).normalize() != d]


def fetch_with_retry(tickers: list, today, lows: Optional[dict] = None, fetch: Optional[Callable] = None,
                     pause: float = 3.0) -> dict:
    """N161: one retry for whatever is missing, one ticker at a time (yfinance's shared cache can lock when
    many threads start at once). Never raises."""
    import time as _t
    fetch = fetch or fetch_daily
    try:
        out = fetch(tickers, lows)
    except Exception as e:
        print(f"price fetch failed: {e}")
        out = {}
    miss = missing_today(tickers, out, today)
    if miss:
        print(f"retrying {len(miss)} ticker(s) with no price for today: {', '.join(miss)}")
        _t.sleep(pause)
        deadline = _t.monotonic() + 120
        for t in miss:
            if _t.monotonic() > deadline:
                print("retry stopped after 2 minutes")
                break
            try:
                lo: dict = {}
                got = fetch([t], lo)
                if not missing_today([t], got, today):
                    out[t] = got[t]
                    if lows is not None and t in lo:
                        lows[t] = lo[t]
            except Exception as e:
                print(f"{t}: retry failed: {e}")
    return out


def fetch_daily(tickers: list, lows: Optional[dict] = None) -> dict:
    """1y of daily closes per ticker, including today's live bar. v1.2: when `lows` is a dict it is filled
    with each ticker's daily Low series too (the disaster-stop test)."""
    import yfinance as yf
    df = yf.download(tickers, period="1y", interval="1d", auto_adjust=True,
                     progress=False, group_by="column", threads=True)
    out = {}
    if df is None or df.empty:
        return out
    close = df["Close"] if "Close" in df.columns.get_level_values(0) else df
    if isinstance(close, pd.Series):
        close = close.to_frame(tickers[0])
    for t in tickers:
        if t in close.columns:
            s = close[t].dropna().astype(float)
            if getattr(s.index, "tz", None) is not None:
                s.index = s.index.tz_localize(None)
            try:                   # N113: today's live bar is kept in regular hours; a next-date bar is not
                import market_time as _mt
                s = _mt.clip_future_bars(s)
            except (ImportError, AttributeError):   # missing or pre-v1.2 market_time
                pass
            out[t] = s
            try:                   # v1.2: Lows are extra; a surprise shape must never blank the watch
                if lows is not None and "Low" in df.columns.get_level_values(0):
                    lo = df["Low"]
                    lo = (lo[t] if isinstance(lo, pd.DataFrame) and t in lo.columns
                          else lo if isinstance(lo, pd.Series) else None)
                    if isinstance(lo, pd.Series):
                        lo = lo.dropna().astype(float)
                        if getattr(lo.index, "tz", None) is not None:
                            lo.index = lo.index.tz_localize(None)
                        lows[t] = lo
            except Exception:
                pass
    return out


# ── checks ───────────────────────────────────────────────────────────────────

def _ret(s: pd.Series, since: Optional[pd.Timestamp] = None) -> Optional[float]:
    if s is None or len(s) < 2:
        return None
    base = s.iloc[-2]
    if since is not None:
        prior = s[s.index <= since]
        if prior.empty or prior.index[-1] == s.index[-1]:
            return None
        base = prior.iloc[-1]
    return float(s.iloc[-1] / base - 1) * 100 if base else None


def _pre_close_hour(today: pd.Timestamp) -> float:
    """Review fix: pre-close = the last 1.5 h before THIS session's close (13:00 on early closes)."""
    try:
        import market_time as _mt
        c = _mt.close_time(pd.Timestamp(today).date())
        return c.hour + c.minute / 60 - 1.5
    except Exception:
        return PRE_CLOSE_HOUR


def _prev_session(today: pd.Timestamp):
    try:
        import market_time as _mt
        return pd.Timestamp(_mt.last_trading_day(pd.Timestamp(today).date() - pd.Timedelta(days=1)))
    except Exception:
        return pd.Timestamp(today) - pd.offsets.BDay(1)


def run_checks(model: dict, closes: dict, today: pd.Timestamp, now_hour: float,
               swing: Optional[dict] = None, lows: Optional[dict] = None,
               market_open: bool = False) -> dict:
    alerts = []
    notes = []

    def add(key, level, text):
        alerts.append({"key": key, "level": level, "text": text})

    held = {k: float(v) for k, v in ((model.get("weights") or {}) if model.get("available") else {}).items()}
    expected = list(dict.fromkeys(WATCH_EXTRA + [t for t, w in held.items() if w >= MIN_WEIGHT and t not in CASH]))
    gone = missing_today(expected, closes, today)
    pre = now_hour >= _pre_close_hour(today)
    if len(gone) == len(expected):
        notes.append("No live bar for today (market closed, holiday, or data delayed) — nothing checked.")
        if market_open:                                   # N161: the market is open, so this is a data failure
            add("data:none", "WARN", "No live prices could be read while the market is open: NOTHING was checked on this "
                                     "run. This is a data failure, not a quiet market.")
        return {"alerts": alerts, "notes": notes, "live": market_open, "rows": [], "not_checked": gone, "pre_close": pre}
    closes = {t: s for t, s in closes.items() if t not in missing_today([t], closes, today)}   # no stale bar is read as today
    if gone:
        txt = f"NOT CHECKED, no price today: {', '.join(gone)}. Checks that use {'it' if len(gone) == 1 else 'them'} did not run."
        notes.append(f"⚠ **{txt}**")
        if pre or "SPY" in gone:
            add("data:partial:pre" if pre else "data:partial", "WARN", txt)
    spy = closes.get("SPY")
    tail = ("If this holds to the 4:00 PM close" if pre else "Intraday; re-checked at the next run")
    rows = []

    # 1) circuit breaker, at live prices
    if model.get("available"):
        w = held
        since = pd.Timestamp(model["date"])
        r_book, blind = 0.0, []
        for t, wt in w.items():
            r = _ret(closes.get(t), since)
            if r is None and t not in CASH and wt > 0 and since < today:
                blind.append(t)
            r_book += wt / 100.0 * (r or 0.0) / 100.0
        partial = (f" PARTIAL: {', '.join(blind)} ({sum(w[t] for t in blind):.0f}% of the book) had no price."
                   if blind else "")
        nav = model["nav"] * (1 + r_book)
        dd = (nav / max(model["peak"], nav) - 1) * 100
        rows.append(("Model book", f"{r_book * 100:+.2f}% since {model['date']}", f"drawdown {dd:+.1f}%{partial}"))
        if model.get("breaker") == "ENGINE":
            if dd <= ENGINE_DD_WARN:
                # a partial figure is never the yardstick for later emails: own key, and worded so it is not read back
                add("dd_engine_partial" if partial else "dd_engine", "WARN",
                    f"{'Incomplete drawdown figure' if partial else 'Model drawdown'} {dd:.1f}% at live prices (engine mode: no breaker; "
                                         f"the engine's own rules decide; alerts at -10% and -15% on the close).{partial}")
                alerts[-1]["value"] = round(dd, 2)
        elif model.get("breaker") != "ON" and dd <= BREAKER_DD:
            add("breaker_trip", "ALERT",
                f"Model drawdown {dd:.1f}% at live prices. {tail}, the circuit breaker TRIPS "
                f"(risk sleeves halved, freed weight to SGOV; weekday-authorized).{partial}")
        elif model.get("breaker") != "ON" and dd <= WARN_DD:
            add("dd_warn", "WARN", f"Model drawdown {dd:.1f}% at live prices — past the {WARN_DD:.0f}% warning; "
                                   f"the breaker trips at {BREAKER_DD:.0f}%.{partial}")
        # 2) fast fall and 3) trend break, held sleeves
        for t, wt in sorted(w.items(), key=lambda kv: -kv[1]):
            s = closes.get(t)
            if wt < MIN_WEIGHT or t in CASH or s is None or len(s) < 30:
                continue
            r = _ret(s)
            vol = float(s.pct_change().iloc[-21:-1].std() * 100) if len(s) > 22 else None
            thr = -max(FAST_FALL_MIN_PCT, FAST_FALL_SIGMA * vol) if vol and not math.isnan(vol) else -FAST_FALL_MIN_PCT
            rows.append((t, f"{r:+.2f}%" if r is not None else "—", f"weight {wt:.1f}%"))
            if r is not None and r <= thr:
                add(f"fastfall:{t}", "ALERT",
                    f"{t} ({wt:.1f}% of the model) is {r:+.1f}% today, beyond its {thr:.1f}% fast-fall line.")
            if len(s) >= 201:
                ma_prev = float(s.iloc[-201:-1].mean())
                ma_now = float(s.iloc[-200:].mean())
                if float(s.iloc[-2]) > ma_prev and float(s.iloc[-1]) < ma_now:
                    add(f"trend200:{t}", "WARN",
                        f"{t} ({wt:.1f}% of the model) has dropped below its 200-day ({ma_now:,.2f}) after "
                        f"closing above it yesterday. {tail}, its hold trend turns down.")
    else:
        notes.append("Model portfolio not built yet (run the Consolidated Daily Brief once) — "
                     "only market-stress checks ran.")

    # 4) market stress
    r_spy = _ret(spy)
    rows.append(("SPY", f"{r_spy:+.2f}%" if r_spy is not None else "NOT CHECKED", ""))
    if r_spy is not None and r_spy <= SPY_DROP_PCT:
        add("spy_drop", "ALERT", f"SPY {r_spy:+.1f}% today.")
    vix = closes.get("^VIX")
    if vix is not None and len(vix) >= 2:
        lvl, jump = float(vix.iloc[-1]), _ret(vix)
        rows.append(("VIX", f"{lvl:.1f}", f"{jump:+.0f}% today" if jump is not None else ""))
        if lvl >= VIX_LEVEL or (jump is not None and jump >= VIX_JUMP_PCT):
            add("vix", "ALERT", f"VIX {lvl:.1f} ({jump:+.0f}% today) — derivatives are pricing acute stress.")
    r_hyg, r_ief = _ret(closes.get("HYG")), _ret(closes.get("IEF"))
    if r_hyg is not None and r_ief is not None:
        rel = r_hyg - r_ief
        rows.append(("HYG vs IEF", f"{rel:+.2f}%", "intraday credit proxy"))
        if rel <= CREDIT_PROXY_PCT:
            add("credit_proxy", "ALERT",
                f"High yield (HYG) is lagging Treasuries (IEF) by {rel:.2f}% today — credit is widening "
                f"intraday. The HY OAS print that drives credit_stress lands tomorrow.")

    else:
        rows.append(("HYG vs IEF", "NOT CHECKED", "intraday credit proxy: a price is missing"))

    # 6-7) one-day and multi-day moves in the main indexes
    for t in ("QQQ", "IWM"):
        r = _ret(closes.get(t))
        if r is not None:
            rows.append((t, f"{r:+.2f}%", ""))
            if abs(r) >= IDX_DAY_PCT:
                add(f"day:{t}", "ALERT", f"{t} {r:+.1f}% today.")
    if r_spy is not None and r_spy >= SPY_RALLY_PCT:
        add("spy_rally", "ALERT", f"SPY {r_spy:+.1f}% today — a sharp rally.")
    for t in ("SPY", "QQQ", "IWM"):
        s = closes.get(t)
        for n, lim in MULTI:
            if s is None or len(s) <= n:
                continue
            m = float(s.iloc[-1] / s.iloc[-1 - n] - 1) * 100
            if abs(m) >= lim:
                way = "down" if m < 0 else "up"
                add(f"multi:{t}:{n}:{way}", "ALERT",
                    f"{t} {m:+.1f}% over {n} sessions{' — a sharp rally' if m > 0 else ''}.")
    # 8) breadth thrust
    above_now = above_then = known = 0
    for t in SECTORS:
        s = closes.get(t)
        if s is None or len(s) < 56:
            continue
        known += 1
        above_now += bool(s.iloc[-1] > s.iloc[-50:].mean())
        above_then += bool(s.iloc[-6] > s.iloc[-55:-5].mean())
    if known:
        rows.append(("Sectors above 50-day", f"{above_now} of {known}", f"{above_then} five sessions ago"))
        if known >= 10 and above_now >= THRUST_NOW and above_then <= THRUST_BEFORE:
            add("thrust", "ALERT", f"Breadth thrust: {above_now} of {known} sectors above their 50-day, up from "
                                   f"{above_then} five sessions ago — historically a common start of a recovery.")
    # 9) the closes that drive the O11 engine
    for t, role in (("SPY", "SPY's 200-day decides Defense"), ("QQQ", "QQQ's 200-day decides Offense vs Balanced")):
        e = engine_cross(closes.get(t))
        if e is None:
            continue
        rows.append((f"{t} vs 200-day", f"{e['pct']:+.2f}%", f"{e['prior_run']} close(s) {e['prior_side']} before today"))
        if e["today_side"] != e["prior_side"]:
            add(f"engine1:{t}:{e['today_side']}", "WARN",
                f"{t} is {e['today_side']} its 200-day ({e['pct']:+.1f}%). {tail}, that is close #1 of the 2 the "
                f"engine needs ({role}).")
        elif e["prior_run"] == 1:
            add(f"engine2:{t}:{e['today_side']}", "ALERT",
                f"{t} is {e['today_side']} its 200-day again ({e['pct']:+.1f}%). {tail}, that is the 2nd close: "
                f"{engine_meaning(t, e['today_side'])}")

    # 10) v1.2 (N142): open swing positions (paper books)
    for e in (swing or {}).get("errors", []):
        add("swing:unreadable", "WARN", f"{e}: swing positions were NOT checked.")
    _asof = (swing or {}).get("asof")
    try:
        _stale = bool(_asof) and pd.Timestamp(_asof).normalize() < _prev_session(today).normalize()
    except Exception:
        _stale = True                                     # an unreadable date is treated as stale
    if _stale:
        add("swing:stale", "WARN", f"M0-T paper record is as of {_asof}, older than the last session: its stops "
                                   f"may be out of date (did the evening M0-T run fail?).")
    for p in (swing or {}).get("positions", []):
        t, book = p["ticker"], p["book"]
        s = closes.get(t)
        if s is None or s.empty or pd.Timestamp(s.index[-1]).normalize() != today:
            add(f"swing:noprice:{t}", "WARN", f"{book}: no live price for {t}; this position was NOT checked.")
            continue
        px, r = float(s.iloc[-1]), _ret(s)
        lo_s = (lows or {}).get(t)
        low = (float(lo_s.iloc[-1]) if lo_s is not None and len(lo_s)
               and pd.Timestamp(lo_s.index[-1]).normalize() == today else px)
        low = min(low, px)
        st, ds = _num(p.get("stop")), _num(p.get("disaster_stop"))
        rows.append((f"{t} ({book})", f"{r:+.2f}%" if r is not None else "—",
                     f"last {px:,.2f}" + (f", closing stop {st:,.2f}" if st else "")
                     + (f", disaster stop {ds:,.2f}" if ds else "")))
        if ds and low <= ds:
            add(f"swing:disaster:{t}", "ALERT",
                f"{book}: {t} traded at {low:,.2f} today (now {px:,.2f}), at or through its disaster stop "
                f"{ds:,.2f}. A resting stop order would have filled; with real money, check the fill.")
        elif st and px <= st:
            add(f"swing:stop:{t}:{'pre' if pre else 'day'}", "ALERT" if pre else "WARN",
                f"{book}: {t} is {px:,.2f}, below its closing stop {st:,.2f}. {tail}, the exit fires and the "
                f"position sells at the next open.")
        if r is not None and r <= SWING_DAY_PCT:
            add(f"swing:fall:{t}", "ALERT", f"{book}: {t} is {r:+.1f}% today (swing line {SWING_DAY_PCT:.0f}%).")

    # 5) entry-gate triggers met intraday
    for t, g in (model.get("gates") or {}).items():
        if g.get("state") not in ("BLOCKED", "PULLBACK"):
            continue
        s = closes.get(t)
        if s is None or s.empty:
            continue
        lvl = g.get("ma200") if g.get("state") == "BLOCKED" and not g.get("crisis_exception") else g.get("ma50")
        if lvl and float(s.iloc[-1]) > float(lvl):
            add(f"trigger:{t}", "INFO",
                f"{t} is above its entry-gate level ({float(lvl):,.2f}) — the held-back add releases only "
                f"if it closes there.")
    return {"alerts": alerts, "notes": notes, "live": True, "rows": rows, "pre_close": pre, "not_checked": gone}


def engine_meaning(ticker: str, side: str) -> str:
    """N163: what a 2nd close on `side` of the 200-day means for the O11 engine. True in every state."""
    if ticker == "SPY":
        return ("From Offense or Balanced, the engine moves to Defense and trades next session." if side == "below" else
                "If the engine is in Defense, it leaves Defense and trades next session. Otherwise it can only help "
                "complete the Offense test, which also needs QQQ above its 200-day and 50-day.")
    return ("If the engine is in Offense, it leaves Offense and trades next session; otherwise nothing changes."
            if side == "below" else "This is one of the tests for Offense; SPY's 200-day and QQQ's 50-day must agree too.")


def engine_cross(s: Optional[pd.Series], n: int = 200) -> Optional[dict]:
    """Side of the 200-day today (live bar) and the run of closes on one side before today."""
    if s is None or len(s) < n + 5:
        return None
    ma = s.rolling(n).mean()
    side = (s > ma).map({True: "above", False: "below"})
    today_side = side.iloc[-1]
    prior = side.iloc[:-1].dropna()
    prior_side = prior.iloc[-1]
    run = 0
    for v in reversed(prior.tolist()):
        if v != prior_side:
            break
        run += 1
    return {"today_side": today_side, "prior_side": prior_side, "prior_run": run,
            "pct": float(s.iloc[-1] / ma.iloc[-1] - 1) * 100}


# ── notification (GitHub issue -> email) ─────────────────────────────────────

class Issues:
    def __init__(self, repo: str, token: str, http=None):
        import requests
        self.repo, self.http = repo, http or requests
        self.h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
        self.base = f"https://api.github.com/repos/{repo}"

    def open_watch_issues(self) -> list:
        r = self.http.get(f"{self.base}/issues", headers=self.h,
                          params={"labels": LABEL, "state": "open", "per_page": 20}, timeout=30)
        return r.json() if r.status_code == 200 else []

    def recent_watch_issues(self) -> list:
        """Open and closed, newest first (N163: when was the drawdown last reported?)."""
        r = self.http.get(f"{self.base}/issues", headers=self.h, timeout=30,
                          params={"labels": LABEL, "state": "all", "sort": "created", "direction": "desc", "per_page": 100})
        return r.json() if r.status_code == 200 else []

    def ensure_label(self):
        self.http.post(f"{self.base}/labels", headers=self.h, timeout=30,
                       json={"name": LABEL, "color": "d73a4a", "description": "Intraday watch alerts"})

    def create(self, title, body):
        return self.http.post(f"{self.base}/issues", headers=self.h, timeout=30,
                              json={"title": title, "body": body, "labels": [LABEL]}).json()

    def comment(self, number, body):
        self.http.post(f"{self.base}/issues/{number}/comments", headers=self.h, timeout=30, json={"body": body})

    def edit(self, number, **fields):
        self.http.patch(f"{self.base}/issues/{number}", headers=self.h, timeout=30, json=fields)


KEYS_RE = re.compile(r"<!-- watch-keys: (.*?) -->")
DD_RE = re.compile(r"<!-- dd-reported: (-?\d+(?:\.\d+)?) -->")
DD_TEXT_RE = re.compile(r"Model drawdown (-?\d+(?:\.\d+)?)%")       # issues from before v1.3


def last_dd_report(items: list) -> Optional[dict]:
    """The newest drawdown figure that was emailed: {"date", "value"}, or None."""
    best = None
    for i in items:
        m = re.match(r"Intraday watch — (\d{4}-\d{2}-\d{2})$", i.get("title") or "")
        v = DD_RE.search(i.get("body") or "") or DD_TEXT_RE.search(i.get("body") or "")
        if m and v and (best is None or m.group(1) > best["date"]):
            best = {"date": m.group(1), "value": float(v.group(1))}
    return best


def dd_needs_email(value: float, last: Optional[dict], closes: list) -> bool:
    """N163: email a drawdown the first time, when it is DD_REPEAT_STEP worse than the last report, or when a
    close since that report was back above the warning line. `closes` = [(date, drawdown_pct), ...]."""
    if last is None or value <= last["value"] - DD_REPEAT_STEP + 1e-9:
        return True
    return any(str(d) >= last["date"] and dd > ENGINE_DD_WARN for d, dd in closes)


def notify(result: dict, today: str, when: str, issues, owner: str, dd_closes: Optional[list] = None) -> dict:
    """Open/extend today's issue for NEW alert/warn keys only."""
    loud = [a for a in result["alerts"] if a["level"] in ("ALERT", "WARN")]
    title = f"Intraday watch — {today}"
    existing = issues.open_watch_issues()
    today_issue = next((i for i in existing if i.get("title") == title), None)
    for i in existing:                                   # close earlier days' issues
        if i is not today_issue and i.get("title", "").startswith("Intraday watch — "):
            issues.edit(i["number"], state="closed")
    quiet, dd = [], next((a for a in loud if a["key"] in ("dd_engine", "dd_engine_partial") and a.get("value") is not None), None)
    if dd is not None:
        try:
            last = last_dd_report(issues.recent_watch_issues())
        except Exception as e:                           # cannot tell = send it
            print(f"last drawdown report not read: {e}")
            last = None
        if not dd_needs_email(dd["value"], last, dd_closes or []):
            loud = [a for a in loud if a is not dd]
            quiet = [f"- Drawdown {dd['value']:.1f}%, already reported on {last['date']} at {last['value']:.1f}%."]
            dd = None
    if not loud:
        return {"action": "none", "reason": "no new ALERT/WARN" if quiet else "no ALERT/WARN"}
    seen = set()
    if today_issue:
        m = KEYS_RE.search(today_issue.get("body") or "")
        seen = set(filter(None, (m.group(1).split(",") if m else [])))
    worse = False
    if dd is not None and dd["key"] == "dd_engine" and "dd_engine" in seen:           # same day: only a full point worse is new
        was = DD_RE.search(today_issue.get("body") or "") or DD_TEXT_RE.search(today_issue.get("body") or "")
        worse = was is not None and dd["value"] <= float(was.group(1)) - DD_REPEAT_STEP + 1e-9
    new = [a for a in loud if a["key"] not in seen or (worse and a is dd)]
    if not new:
        return {"action": "none", "reason": "already reported today"}
    lines = [f"- **{a['level']}** — {a['text']}" for a in new]
    info = [f"- {a['text']}" for a in result["alerts"] if a["level"] == "INFO"] + quiet
    if result.get("not_checked") and not any(a["key"].startswith("data:") for a in new):
        info.append(f"- Not checked on this run (no price): {', '.join(result['not_checked'])}")
    block = (f"**{when}** (alert-only — the model changes only on closes)\n\n" + "\n".join(lines)
             + (("\n\nAlso:\n" + "\n".join(info)) if info else ""))
    keys = sorted(seen | {a["key"] for a in new})
    marker = f"<!-- watch-keys: {','.join(keys)} -->"
    dd_mark = f"<!-- dd-reported: {dd['value']} -->" if dd is not None and dd in new and dd["key"] == "dd_engine" else ""
    if today_issue:
        issues.comment(today_issue["number"], f"@{owner}\n\n{block}")
        body = KEYS_RE.sub(marker, today_issue.get("body") or "") if KEYS_RE.search(today_issue.get("body") or "") \
            else (today_issue.get("body") or "") + "\n" + marker
        if dd_mark:
            body = DD_RE.sub(dd_mark, body) if DD_RE.search(body) else body + "\n" + dd_mark
        issues.edit(today_issue["number"], body=body)
        return {"action": "comment", "new": [a["key"] for a in new]}
    issues.ensure_label()
    issues.create(title, f"@{owner}\n\n{block}\n\nFull table: the Intraday Watch run page in Actions.\n\n{marker}"
                  + (f"\n{dd_mark}" if dd_mark else ""))
    return {"action": "create", "new": [a["key"] for a in new]}


def render(result: dict, model: dict, when: str) -> str:
    L = [f"## Intraday watch — {when}", ""]
    if model.get("available"):
        L.append(f"Model: `{model.get('regime')}` as of {model.get('date')} ({model.get('source')}), "
                 f"breaker {model.get('breaker')}.")
    L += [f"- {n}" for n in result["notes"]]
    if result.get("rows"):
        L += ["", "| Item | Today | Note |", "|---|---|---|", *[f"| {a} | {b} | {c} |" for a, b, c in result["rows"]]]
    L += ["", "**Alerts:**"] + ([f"- **{a['level']}** — {a['text']}" for a in result["alerts"]] or ["- none"])
    return "\n".join(L)


def main() -> int:
    import market_time as mt
    now = mt.now_et()
    today = pd.Timestamp(now.date())
    when = f"{now:%a %b %d, %I:%M %p} ET"
    model = load_model()
    swing = load_swing()
    tickers = sorted({t for t, w in (model.get("weights") or {}).items() if float(w) >= MIN_WEIGHT and t not in CASH}
                     | set(WATCH_EXTRA) | set((model.get("gates") or {}).keys())
                     | {p["ticker"] for p in swing["positions"]})
    lows = {}
    c = mt.close_time(now.date())
    market_open = mt.is_trading_day(now.date()) and 9 * 60 + 45 <= now.hour * 60 + now.minute < c.hour * 60 + c.minute
    closes = fetch_with_retry(tickers, today, lows) if mt.is_trading_day(now.date()) else {}
    result = run_checks(model, closes, today, now.hour + now.minute / 60, swing, lows, market_open)
    md = render(result, model, when)
    print(md)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(md + "\n")
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER") or (repo or "/").split("/")[0]
    if token and repo and result.get("live"):
        try:
            print(notify(result, today.date().isoformat(), when, Issues(repo, token), owner, load_dd_closes()))
        except Exception as e:
            print(f"notify failed (alerts still on the run page): {e}")
    return 0


# ── selftest (offline) ───────────────────────────────────────────────────────

def selftest() -> dict:
    import numpy as np
    f = []
    idx = pd.bdate_range(end="2026-10-05", periods=260)
    today = idx[-1]

    def series(last_move=0.0, base=100.0, drift=0.0004):
        v = base * np.exp(np.cumsum(np.r_[np.full(259, drift), [0.0]]))
        s = pd.Series(v, index=idx)
        s.iloc[-1] = s.iloc[-2] * (1 + last_move)
        return s

    model = {"available": True, "date": str(idx[-2].date()), "regime": "restrictive_tightening",
             "weights": {"VGT": 60.0, "XLV": 20.0, "SGOV": 20.0}, "nav": 100.0, "peak": 104.0,
             "breaker": "OFF", "gates": {"KMLM": {"state": "BLOCKED", "ma200": 99.0, "ma50": 98.0}}}
    calm = {"SPY": series(0.002), "VGT": series(0.003), "XLV": series(-0.001), "SGOV": series(0.0001),
            "^VIX": series(0.01, base=15, drift=0), "HYG": series(0.0), "IEF": series(0.001),
            "KMLM": series(0.0, base=95, drift=0)}
    r = run_checks(model, calm, today, 11.0)
    if [a for a in r["alerts"] if a["level"] in ("ALERT", "WARN")]:
        f.append(f"calm day must raise nothing loud: {r['alerts']}")
    crash = dict(calm, SPY=series(-0.045), VGT=series(-0.08), **{"^VIX": series(0.40, base=15, drift=0)},
                 HYG=series(-0.025), IEF=series(0.006))
    r = run_checks(model, crash, today, 14.75)
    keys = {a["key"] for a in r["alerts"]}
    for k in ("breaker_trip", "fastfall:VGT", "spy_drop", "vix", "credit_proxy"):
        if k not in keys:
            f.append(f"crash day must raise {k}: {keys}")
    _bt = next((a["text"] for a in r["alerts"] if a["key"] == "breaker_trip"), "")
    if not r["pre_close"] or "4:00 PM close" not in _bt:
        f.append("2:45 PM run must read as a pre-close verdict")
    # v1.1: engine mode, multi-day moves, rallies, thrust, engine closes
    eng = dict(model, breaker="ENGINE", nav=100.0, peak=110.0)
    r = run_checks(eng, crash, today, 14.75)
    ks = {a["key"] for a in r["alerts"]}
    if "breaker_trip" in ks or "dd_warn" in ks or "dd_engine" not in ks:
        f.append(f"engine mode: no breaker lines, a drawdown warning instead: {ks}")
    if any("TRIPS" in a["text"] for a in r["alerts"]):
        f.append("engine mode must not say the breaker trips")
    if "dd_engine" in {a["key"] for a in run_checks(dict(eng, peak=101.0), calm, today, 11.0)["alerts"]}:
        f.append("engine mode: a small drawdown raises nothing")
    def slide(days, total, base=100.0):
        v = base * np.exp(np.cumsum(np.full(260, 0.0004)))
        v[-days:] = v[-days - 1] * np.exp(np.linspace(0, np.log(1 + total), days + 1)[1:])
        return pd.Series(v, index=idx)
    slow = dict(calm, SPY=slide(5, -0.07))
    ks = {a["key"] for a in run_checks(model, slow, today, 11.0)["alerts"]}
    if "multi:SPY:5:down" not in ks or "spy_drop" in ks:
        f.append(f"a 7% slide in small days must alert over 5 sessions, not as a one-day drop: {ks}")
    pop = dict(calm, SPY=series(0.03), QQQ=series(0.04), IWM=series(-0.01))
    ks = {a["key"] for a in run_checks(model, pop, today, 11.0)["alerts"]}
    if not {"spy_rally", "day:QQQ"} <= ks or "day:IWM" in ks:
        f.append(f"sharp up days alert; small ones do not: {ks}")
    up5 = dict(calm, QQQ=slide(5, 0.06))
    if "multi:QQQ:5:up" not in {a["key"] for a in run_checks(model, up5, today, 11.0)["alerts"]}:
        f.append("a 6% five-session rally must alert")
    def sector(up_now):
        v = 100 * np.exp(np.cumsum(np.full(260, -0.002)))
        if up_now:
            v[-3:] = v[-4] * 1.15
        return pd.Series(v, index=idx)
    thr = dict(calm, **{t: sector(i < 10) for i, t in enumerate(SECTORS)})
    ks = {a["key"] for a in run_checks(model, thr, today, 11.0)["alerts"]}
    if "thrust" not in ks:
        f.append(f"10 of 11 sectors jumping above their 50-day after a slide is a thrust: {ks}")
    if "thrust" in {a["key"] for a in run_checks(model, dict(calm, **{t: sector(False) for t in SECTORS}), today, 11.0)["alerts"]}:
        f.append("no thrust while sectors stay down")
    if "thrust" in {a["key"] for a in run_checks(model, dict(calm, **{t: series(0.001) for t in SECTORS}), today, 11.0)["alerts"]}:
        f.append("sectors that were already above their 50-day are not a thrust")
    def cross(prior_below):
        v = 100 * np.exp(np.cumsum(np.full(260, 0.0004)))
        s = pd.Series(v, index=idx)
        ma = s.rolling(200).mean()
        for k in range(1, prior_below + 1):
            s.iloc[-1 - k] = ma.iloc[-1 - k] * 0.9
        s.iloc[-1] = ma.iloc[-1] * 0.9
        return s
    e1 = {a["key"] for a in run_checks(model, dict(calm, SPY=cross(0)), today, 14.75)["alerts"]}
    e2 = {a["key"] for a in run_checks(model, dict(calm, SPY=cross(1)), today, 14.75)["alerts"]}
    e3 = {a["key"] for a in run_checks(model, dict(calm, SPY=cross(3)), today, 14.75)["alerts"]}
    if "engine1:SPY:below" not in e1 or "engine2:SPY:below" not in e2 or any(k.startswith("engine") and "SPY" in k for k in e3):
        f.append(f"engine closes: first cross WARN, second ALERT, later quiet: {e1} {e2} {e3}")
    if engine_cross(pd.Series([1.0] * 50)) is not None:
        f.append("short history -> no engine reading")
    # trigger met (INFO only)
    up = dict(calm, KMLM=series(0.0, base=101, drift=0))
    r = run_checks(model, up, today, 11.0)
    if not any(a["key"] == "trigger:KMLM" and a["level"] == "INFO" for a in r["alerts"]):
        f.append("a blocked add trading above its level must raise an INFO trigger")
    # no live bar -> nothing
    stale = {k: v.iloc[:-1] for k, v in calm.items()}
    if run_checks(model, stale, today, 11.0)["live"]:
        f.append("no live bar for today must check nothing")

    # v1.2 (N142): swing positions
    sw = {"positions": [{"book": "M0-T paper", "ticker": "XBI", "stop": 95.0, "disaster_stop": 90.0},
                        {"book": "swing engine", "ticker": "XLE", "stop": None, "disaster_stop": None}],
          "errors": []}
    def at(level, move=0.0):                    # a series whose last bar is `level` after `move` today
        v = series(move, base=100.0, drift=0.0)
        return v * (level / float(v.iloc[-1]))
    base_ = dict(calm, XBI=at(100.0), XLE=series(0.0))
    if {a["key"] for a in run_checks(model, base_, today, 11.0, sw)["alerts"] if a["key"].startswith("swing")}:
        f.append("v1.2: swing positions above their stops on a quiet day raise nothing")
    ks = {a["key"]: a["level"] for a in run_checks(model, dict(base_, XBI=at(94.0)), today, 11.0, sw)["alerts"]}
    if ks.get("swing:stop:XBI:day") != "WARN" or "swing:disaster:XBI" in ks:
        f.append(f"v1.2: below the closing stop at midday is a WARN, not a disaster: {ks}")
    ks = {a["key"]: a["level"] for a in run_checks(model, dict(base_, XBI=at(94.0)), today, 14.75, sw)["alerts"]}
    if ks.get("swing:stop:XBI:pre") != "ALERT":
        f.append(f"v1.2: below the closing stop on the pre-close run is an ALERT: {ks}")
    ks = {a["key"] for a in run_checks(model, dict(base_, XBI=at(90.0)), today, 11.0, sw)["alerts"]}
    if "swing:disaster:XBI" not in ks or any(k.startswith("swing:stop:XBI") for k in ks):
        f.append(f"v1.2: at the disaster stop is one ALERT (the stop line is implied): {ks}")
    ks = {a["key"] for a in run_checks(model, dict(base_, XLE=series(-0.08)), today, 11.0, sw)["alerts"]}
    if "swing:fall:XLE" not in ks:
        f.append(f"v1.2: a swing holding down 8% today must ALERT: {ks}")
    if "swing:fall:XLE" in {a["key"] for a in run_checks(model, dict(base_, XLE=series(-0.06)), today, 11.0, sw)["alerts"]}:
        f.append("v1.2: down 6% is not past the 7% swing line")
    ks = {a["key"] for a in run_checks(model, calm, today, 11.0, sw)["alerts"]}
    if not {"swing:noprice:XBI", "swing:noprice:XLE"} <= ks:
        f.append(f"v1.2: a swing position with no price is a WARN, never silence: {ks}")
    ks = {a["key"] for a in run_checks(model, base_, today, 11.0, {"positions": [], "errors": ["x unreadable"]})["alerts"]}
    if "swing:unreadable" not in ks:
        f.append("v1.2: an unreadable swing source is a WARN")
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        m0 = Path(td) / "m.json"; lg = Path(td) / "l.csv"
        m0.write_text(json.dumps({"open": [{"ticker": "XBI", "stop": 154.68, "disaster_stop": 149.51}]}))
        pd.DataFrame([{"date": "2026-12-09", "equity": 1, "cash": 1, "holdings": json.dumps({"SGOV": 5})},
                      {"date": "2026-12-10", "equity": 1, "cash": 1, "holdings": json.dumps({"SGOV": 9, "XLE": 3})}]
                     ).to_csv(lg, index=False)
        got = load_swing(m0, lg)
        if [(p["book"], p["ticker"]) for p in got["positions"]] != [("M0-T paper", "XBI"), ("swing engine", "XLE")] \
                or got["errors"]:
            f.append(f"v1.2: load_swing reads M0-T open + the LAST ledger row, cash skipped: {got}")
        m0.write_text("{not json")
        if not load_swing(m0, Path(td) / "none.csv")["errors"]:
            f.append("v1.2: a corrupt M0-T file is reported")
        if load_swing(Path(td) / "a", Path(td) / "b") != {"positions": [], "errors": [], "asof": None}:
            f.append("v1.2: no swing files = nothing open, no error")
        m0.write_text(json.dumps({"asof": "2026-10-02", "open": [
            {"ticker": "XBI", "stop": 95.0, "disaster_stop": 90.0, "exit_next_open": "2026-10-05"},
            {"ticker": "XLV", "stop": 95.0, "disaster_stop": 90.0, "exit_next_open": None}]}))
        got = load_swing(m0, Path(td) / "none.csv")
        if [p["ticker"] for p in got["positions"]] != ["XLV"] or got["asof"] != "2026-10-02":
            f.append(f"review: a position already exiting at today's open is not watched: {got}")
    # review: stale M0-T record, the disaster stop on today's LOW, pre-close on early closes
    _st = dict(sw, asof=str((today - pd.offsets.BDay(3)).date()))
    if "swing:stale" not in {a["key"] for a in run_checks(model, base_, today, 11.0, _st)["alerts"]}:
        f.append("review: an M0-T record older than the last session is a WARN")
    if "swing:stale" in {a["key"] for a in run_checks(model, base_, today, 11.0, dict(sw, asof=str(idx[-2].date())))["alerts"]}:
        f.append("review: yesterday's M0-T record is current")
    _lo = {"XBI": pd.Series([99.0] * 259 + [89.5], index=idx)}
    ks = {a["key"] for a in run_checks(model, base_, today, 11.0, sw, _lo)["alerts"]}
    if "swing:disaster:XBI" not in ks:
        f.append(f"review: a touch of the disaster stop that recovers (low 89.5, last 100) still ALERTs: {ks}")
    _ec = pd.Timestamp("2026-11-27")                        # early close 13:00 ET
    if _pre_close_hour(_ec) != 11.5 or _pre_close_hour(pd.Timestamp("2026-12-10")) != 14.5:
        f.append(f"review: pre-close is 1.5 h before the close: {_pre_close_hour(_ec)} {_pre_close_hour(pd.Timestamp('2026-12-10'))}")

    # notification: create, dedupe, extend, close yesterday
    class FakeIssues:
        def __init__(self):
            self.issues, self.calls, self.n = [{"number": 1, "title": "Intraday watch — 2026-10-02", "body": ""}], [], 1
        def open_watch_issues(self):
            return [dict(i) for i in self.issues if i.get("state") != "closed"]
        def ensure_label(self):
            self.calls.append("label")
        def create(self, title, body):
            self.n += 1
            self.issues.append({"number": self.n, "title": title, "body": body}); self.calls.append("create")
        def comment(self, number, body):
            self.calls.append(f"comment:{number}")
        def edit(self, number, **kw):
            for i in self.issues:
                if i["number"] == number:
                    i.update(kw)
            self.calls.append(f"edit:{number}:{','.join(kw)}")
    fi = FakeIssues()
    r1 = run_checks(model, crash, today, 11.0)
    a1 = notify(r1, "2026-10-05", "11:00", fi, "me")
    if a1["action"] != "create" or "edit:1:state" not in fi.calls:
        f.append(f"first loud run must create today's issue and close yesterday's: {a1} {fi.calls}")
    a2 = notify(r1, "2026-10-05", "13:30", fi, "me")
    if a2["action"] != "none":
        f.append(f"same alerts again must not email again: {a2}")
    r3 = dict(r1, alerts=r1["alerts"] + [{"key": "fastfall:XLV", "level": "ALERT", "text": "XLV down"}])
    a3 = notify(r3, "2026-10-05", "14:45", fi, "me")
    if a3["action"] != "comment" or a3["new"] != ["fastfall:XLV"]:
        f.append(f"a NEW alert must comment once: {a3}")
    # v1.3 (N161): missing prices
    full = dict(calm, QQQ=series(0.001), IWM=series(0.001), **{t: series(0.001) for t in SECTORS})
    full["XLV"] = calm["XLV"]
    r = run_checks(model, full, today, 14.75)
    if r["not_checked"] or any("NOT CHECKED" in n for n in r["notes"]) or any(a["key"].startswith("data:") for a in r["alerts"]):
        f.append(f"N161: with every price present nothing is flagged: {r['not_checked']} {r['notes']}")
    noief = {k: v for k, v in full.items() if k != "IEF"}
    r = run_checks(model, noief, today, 13.0)
    if r["not_checked"] != ["IEF"] or "IEF" not in render(r, model, "x") or ("HYG vs IEF", "NOT CHECKED") not in [x[:2] for x in r["rows"]]:
        f.append(f"N161: a missing IEF must be said, and the credit check shown as not run: {r['notes']}")
    if any(a["key"].startswith("data:") for a in r["alerts"]) or "data:partial:pre" not in {a["key"] for a in run_checks(model, noief, today, 14.75)["alerts"]}:
        f.append("N161: one missing price is emailed on the pre-close run, not at midday")
    old_ief = dict(full, IEF=full["IEF"].iloc[:-1] * 1.0)
    r = run_checks(model, old_ief, today, 13.0)
    if r["not_checked"] != ["IEF"] or ("HYG vs IEF", "NOT CHECKED") not in [x[:2] for x in r["rows"]]:
        f.append("N161: a last bar from yesterday is a missing price, not today's move")
    r = run_checks(eng, {k: v for k, v in dict(full, VGT=series(-0.08)).items() if k != "VGT"}, today, 11.0)
    t_ = next((x for x in r["rows"] if x[0] == "Model book"), ("", "", ""))
    d_ = next((a["text"] for a in r["alerts"] if a["key"] == "dd_engine_partial"), "")
    if "PARTIAL: VGT (60% of the book)" not in t_[2] or "PARTIAL" not in d_ or DD_TEXT_RE.search(d_) or "SGOV" in t_[2]:
        f.append(f"N161: a held fund with no price makes the drawdown partial, never a silent 0%: {t_} {d_}")
    r = run_checks(model, {k: v for k, v in crash.items() if k != "SPY"}, today, 11.0)
    if not r["live"] or not {"data:partial", "vix"} <= {a["key"] for a in r["alerts"]}:
        f.append(f"N161: without SPY the other checks still run and the gap is emailed: {[a['key'] for a in r['alerts']]}")
    r = run_checks(model, {}, today, 11.0, market_open=True)
    if [a["key"] for a in r["alerts"]] != ["data:none"] or not r["live"] or run_checks(model, {}, today, 11.0)["live"]:
        f.append("N161: no prices at all in an open market is a warning, not a quiet day")
    calls = []
    def flaky(tk, lo=None):
        calls.append(list(tk))
        if len(calls) == 1:
            return {t: full[t] for t in tk if t not in ("IEF", "HYG")}
        if tk == ["HYG"]:
            raise RuntimeError("database is locked")
        if lo is not None:
            lo[tk[0]] = full[tk[0]]
        return {tk[0]: full[tk[0]]}
    lo_ = {}
    import contextlib as _cl, io as _io
    with _cl.redirect_stdout(_io.StringIO()):
        got = fetch_with_retry(["SPY", "HYG", "IEF"], today, lo_, flaky, pause=0)
    if calls != [["SPY", "HYG", "IEF"], ["HYG"], ["IEF"]] or "IEF" not in got or "HYG" in got or "IEF" not in lo_:
        f.append(f"N161: one retry per missing ticker, one at a time; a second failure stays missing: {calls} {sorted(got)}")
    # v1.3 (N163): the drawdown warning
    class DDIssues(FakeIssues):
        def __init__(self, *past):
            super().__init__()
            self.issues = [{"number": i, "title": f"Intraday watch — {d}", "body": b, "state": "closed"} for i, (d, b) in enumerate(past, 1)]
            self.n = len(self.issues)
        def recent_watch_issues(self):
            return [dict(i) for i in self.issues]
        def create(self, title, body):
            super().create(title, body); self.last = body
    ddr = lambda v, *extra: {"alerts": [{"key": "dd_engine", "level": "WARN", "text": f"Model drawdown {v:.1f}% at live prices", "value": v}, *extra]}
    old_ = ("2026-10-01", "- **WARN** — Model drawdown -10.1% at live prices")       # an issue from before v1.3
    below = [("2026-10-01", -10.0), ("2026-10-02", -9.9)]
    say = lambda v, iss, cl=below, *x: notify(ddr(v, *x), "2026-10-05", "t", iss, "me", cl)["action"]
    if say(-9.4, DDIssues()) != "create" or say(-10.3, DDIssues(old_)) != "none":
        f.append("N163: the first drawdown warning is sent; an unchanged one the next day is not")
    if say(-11.0, DDIssues(old_)) != "none" or say(-11.1, DDIssues(old_)) != "create":
        f.append("N163: a full point worse than the last report is sent again")
    if say(-9.5, DDIssues(old_), [("2026-10-01", -10.0), ("2026-10-02", -8.7)]) != "create":
        f.append("N163: after a close back above the line, the next crossing is sent")
    iss = DDIssues(old_)
    a = say(-10.2, iss, below, {"key": "vix", "level": "ALERT", "text": "VIX 31"})
    if a != "create" or "already reported on 2026-10-01 at -10.1%" not in iss.last or "dd-reported" in iss.last or "dd_engine" in iss.last:
        f.append(f"N163: beside another alert the old drawdown is a note, not a new report: {iss.last}")
    iss = DDIssues(old_, ("2026-10-02", "<!-- dd-reported: -11.2 -->"))
    if last_dd_report(iss.recent_watch_issues()) != {"date": "2026-10-02", "value": -11.2} or say(-11.9, iss) != "none":
        f.append("N163: the newest report is the one compared with")
    iss = DDIssues()
    b1, b2, b3, b4 = say(-9.4, iss), say(-9.9, iss), say(-10.4, iss), say(-10.6, iss)
    if (b1, b2, b3, b4) != ("create", "none", "comment", "none") or "<!-- dd-reported: -10.4 -->" not in iss.issues[-1]["body"]:
        f.append(f"N163: within a day, only a full point worse is new: {b1, b2, b3, b4} {iss.issues[-1]['body']}")
    iss = DDIssues()
    part_ = {"alerts": [{"key": "dd_engine_partial", "level": "WARN", "text": "Incomplete drawdown figure -10.8%", "value": -10.8}]}
    p1 = notify(part_, "2026-10-05", "t", iss, "me", below)["action"]
    if p1 != "create" or last_dd_report(iss.issues) is not None or say(-9.4, iss) != "comment" or last_dd_report(iss.issues)["value"] != -9.4:
        f.append("N163: a partial drawdown is emailed but never becomes the yardstick")
    iss = FakeIssues()
    gap = lambda h: run_checks(model, {k: v for k, v in full.items() if k != "SPY"}, today, h)
    if [notify(gap(h), "2026-10-05", "t", iss, "me")["action"] for h in (10.1, 11.1, 14.9)] != ["create", "none", "comment"]:
        f.append("N161: a gap is emailed once in the day and once on the pre-close run")
    class NoList(DDIssues):
        def recent_watch_issues(self):
            raise TimeoutError
    with _cl.redirect_stdout(_io.StringIO()):
        if say(-10.2, NoList(old_)) != "create":
            f.append("N163: when the last report cannot be read, send")
    if "leaves Defense" not in engine_meaning("SPY", "above") or "moves to Defense" not in engine_meaning("SPY", "below") \
            or "Offense test" not in engine_meaning("SPY", "above") \
            or "leaves Offense" not in engine_meaning("QQQ", "below") or "moves to" in engine_meaning("QQQ", "above"):
        f.append("N163: the meaning of each 200-day cross")
    if notify(run_checks(model, calm, today, 11.0), "2026-10-06", "11:00", FakeIssues(), "me")["action"] != "none":
        f.append("a calm day must never open an issue")
    # N113 (2026-11-29, 23/5 trading): a daily bar for a session that has not opened is never read
    try:
        import market_time as _mt113
        if hasattr(_mt113, "future_bar_probe"):
            _r113 = _mt113.future_bar_probe(lambda: fetch_daily(["SPY", "QQQ"]))
            _v113 = next(iter(_r113.values())) if isinstance(_r113, dict) and _r113 else _r113
            _c113 = _v113["Close"] if hasattr(_v113, "columns") and "Close" in _v113.columns else _v113
            if hasattr(_c113, "columns"):
                _c113 = _c113.iloc[:, 0]
            if _c113 is None or not len(_c113) or str(_c113.dropna().index[-1])[:10] != "2026-12-07":
                f.append("N113: fetch_daily must drop a bar for a session that has not opened")
    except ImportError:
        pass
    return {"ok": not f, "failures": f}


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        print(json.dumps(selftest(), indent=2))
    else:
        raise SystemExit(main())
