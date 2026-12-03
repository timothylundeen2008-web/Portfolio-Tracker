"""
swing_agent.py  (v2.1 — 2026-11-25: late-run brief dating; v2 — 2026-11-12)
─────────────────────────────────
v2 (build #2; evidence in swing_backtest v1.2, risk_policy.md §5):
  * Only LIVE setups (M0 Rotation Reclaim) may be entered; every other
    setup is shown as watch-only with its backtest evidence.
  * Market-trend filter: no new entries while SPY is below its 200-day SMA
    (or when SPY data is missing — a data gap is not a signal).
  * Sizing from the journal: 1% base on 3-of-3, half on 2-of-3, halved after
    3 straight losses; 2% ceiling; no regime multiple; breadth no longer cuts
    size (it was never tested) — it is shown for context only.
  * Max 2 open/entry-permitted positions per sector; heat cap from config (8%).
  * Each permitted card carries an end-of-day ORDER TICKET: buy-stop-limit
    entry, closing-basis stop, resting disaster stop.
  * Non-permitted cards render as one line each (N56).
The Swing Desk Agent's daily run. Runs Part 2 of swing_trading_procedure.md
in order, writes ONE brief, and stops. It never places, sizes into, or
closes anything: every card and every exit recommendation carries
pending_confirmation=True and waits for a journal decision from the tab or
from chat.

    python swing_agent.py            # today's brief -> logs/swing/
    python swing_agent.py --dry      # print, don't write
    python swing_agent.py --selftest

WHAT IT WRITES
    logs/swing/YYYY-MM-DD_brief.json    the contract both surfaces read
    logs/swing/YYYY-MM-DD_brief.md      human-readable render of the same
    logs/swing/cards_history.csv        every card, every day, with the close
                                        that day -- the raw material for the
                                        weekly forward-return review

DETERMINISM BOUNDARY
    Every number here comes from swing_desk / swing_screener / swing_journal /
    swing_exits / swing_trail. Fields that end in _note, teaching_question,
    what_would_make_this_wrong, regime_read and question_of_the_day are
    reserved for swing_annotate.py (Phase 5) and are None until it runs.
    validate() refuses any brief whose numeric fields changed after annotation.

WHAT IT REFUSES TO DO (and says so in the brief instead)
    - size anything when starting_equity is unset
    - assume a confluence leg whose data was not supplied
    - produce a long card in a regime that closes the long book
    - produce more cards than there are slots (extras go to "watch")
    - enter within 48h of FOMC/CPI (EPs exempt) or the ticker's own earnings
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

import swing_desk
import swing_exits
import swing_journal as sj
import swing_screener
import swing_trail

LOG_DIR = Path(os.environ.get("SWING_LOG_DIR", "logs/swing"))
LLM_FIELDS = {"why_note", "what_would_make_this_wrong", "instrument_note", "teaching_question",
              "trigger_note", "decline_consequence", "regime_read", "question_of_the_day"}
BREADTH_HALVE_BELOW = 40.0      # % of proxy universe above 200-day
BREADTH_TAILWIND_ABOVE = 50.0
# If more than this fraction of requested tickers come back missing or with a
# stale last bar, the run is a DATA FAILURE, not a "no setups" day.
DATA_FAIL_FRACTION = 0.20


# ── Inputs ──────────────────────────────────────────────────────────────────

def _clean_ohlcv(df: Optional[pd.DataFrame]) -> Optional[pd.DataFrame]:
    """Drop rows with no Close, de-duplicate and sort the index.

    Sept 2026 fix: yfinance can return a final bar whose OHLC is NaN but whose
    Volume is filled (0). `dropna(how="all")` keeps that row, so Close.iloc[-1]
    is NaN and every comparison against it is False. From 2026-09-14 that made
    every name fail the Trend Template and read breadth as 0.0%, and the brief
    reported it as "no setups" for nine sessions."""
    if df is None or df.empty or "Close" not in df.columns:
        return df
    df = df.dropna(subset=["Close"])
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df


def _clip(obj):
    """N113 (2026-11-29): drop daily bars for a session that has not opened (23/5 trading from
    2026-12-06: trades after 21:00 ET carry the next day's date). No-op without market_time."""
    try:
        import market_time as _mt
        return _mt.clip_future_bars(obj)
    except (ImportError, AttributeError):   # missing or pre-v1.2 market_time
        return obj


def _default_fetch(tickers: list[str], period: str = "2y") -> dict:
    import yfinance as yf
    out = {}
    if not tickers:
        return out
    raw = yf.download(sorted(set(tickers)), period=period, auto_adjust=True, progress=False, group_by="ticker")
    for t in set(tickers):
        try:
            df = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
            df = _clean_ohlcv(df.dropna(how="all"))
            df = _clip(df) if df is not None else df
            if df is not None and not df.empty:
                out[t] = df
        except Exception:
            continue
    # N64: a threaded batch can drop names on yfinance's own cache lock ("database is
    # locked", PLTR 2026-11-12). Retry the gaps once, unthreaded.
    for t in sorted(set(tickers) - set(out)):
        try:
            d1 = yf.download(t, period=period, auto_adjust=True, progress=False, threads=False)
            if isinstance(d1.columns, pd.MultiIndex):          # (Price, Ticker) on newer yfinance
                d1.columns = d1.columns.get_level_values(0)
            df = _clean_ohlcv(d1.dropna(how="all"))
            df = _clip(df) if df is not None else df
            if df is not None and not df.empty:
                out[t] = df
        except Exception:
            continue
    return out


SESSION_SETTLE_MIN = 30     # after this many minutes past the close, the session's bar is expected


def brief_date(expected: Optional[date], now_et: Optional[datetime] = None, scheduled: Optional[bool] = None,
               exists: Optional[bool] = None) -> date:
    """The date a live brief is filed under. Normally today's ET date (the runner's clock is UTC;
    8pm ET is already tomorrow there). A late scheduled run that fires after midnight but before
    9:00 ET belongs to the PREVIOUS session (market_time.evening_session): GitHub started the
    6:45 PM job at 00:01–01:09 ET on 2026-11-23/24, and the brief must carry that session's date,
    not the next calendar day's. Only a SCHEDULED run, or a run when that session has no brief yet,
    files under the previous session: a manual run at 08:00 must not overwrite a good brief (and its
    cards_history rows and journal keys)."""
    try:
        import market_time as mt
        n = now_et or mt.now_et()
        if expected is not None and n.date() > expected and mt.evening_session(n, 18) == expected:
            if scheduled is None:
                scheduled = os.environ.get("GITHUB_EVENT_NAME", "") == "schedule"
            if exists is None:
                exists = (LOG_DIR / f"{expected.isoformat()}_brief.json").exists()
            # v2026-12-02 (watchdog): a dispatch that names THIS session is recovering it (the existing brief
            # failed its done rule); any other named date is ignored
            named = (os.environ.get("SWING_SESSION") or "").strip() == expected.isoformat()
            if scheduled or not exists or named:
                return expected
        return n.date()
    except Exception:
        return date.today()


def expected_session(now_et: Optional[datetime] = None) -> Optional[date]:
    """
    The session whose bar a run at `now_et` must contain: today once the close has
    settled on a trading day, otherwise the trading day before. None if the calendar
    can't be read (then the check is skipped and said so).
    """
    try:
        import market_time as mt
        n = now_et or mt.now_et()
        d = n.date()
        m = mt.minutes_since_close(n)
        if m is not None and m >= SESSION_SETTLE_MIN:
            return d
        return mt.last_trading_day(d - timedelta(days=1))
    except Exception:
        return None


def _data_health(raw: dict, clean: dict, requested: list[str], expected: Optional[date] = None) -> dict:
    """Did the price fetch actually work? Separates 'the market gave no setups'
    from 'the data never arrived' -- two states that demand opposite reads.

    missing    requested but absent/empty after cleaning
    nan_last   names whose RAW last bar had a NaN close (cleaned, but counted)
    stale      names whose last bar is older than the most common last bar"""
    req = sorted(set(requested))
    missing = [t for t in req if clean.get(t) is None or clean[t].empty]
    nan_last = sorted(t for t, d in raw.items()
                      if d is not None and not d.empty and "Close" in d.columns and pd.isna(d["Close"].iloc[-1]))
    last = {t: clean[t].index[-1] for t in req if t not in missing}
    stale, ref = [], None
    if last:
        ref = pd.Series(list(last.values())).mode().iloc[0]
        stale = sorted(t for t, d in last.items() if d < ref)
    bad = len(missing) + len(stale)
    frac = bad / len(req) if req else 0.0
    last_bar = str(ref.date()) if ref is not None and hasattr(ref, "date") else (str(ref) if ref is not None else None)
    # N64: the feed can drop the whole latest session (Yahoo, 2026-11-12 21:00 ET: every name ended
    # 11-11). Mode-vs-mode staleness can't see that, so check the session itself.
    behind = bool(expected and last_bar and last_bar < expected.isoformat())
    return {"requested": len(req), "missing": missing, "stale": stale, "nan_last_cleaned": nan_last,
            "last_bar": last_bar, "expected_session": expected.isoformat() if expected else None,
            "session_missing": behind,
            "bad_fraction": round(frac, 3), "failed": (bool(req) and frac > DATA_FAIL_FRACTION) or behind}


def _read_bridges() -> tuple[dict, dict]:
    import markets_bridge, rotation_bridge
    return markets_bridge.read(), rotation_bridge.read_summary()


def _breadth_proxy(ohlcv: dict, universe: list[str]) -> dict:
    """% of the constituent proxy universe above its 200-day. Labelled as a proxy, not the S&P."""
    above = tot = 0
    for tk in universe:
        df = ohlcv.get(tk)
        if df is None or len(df) < 200:
            continue
        px, ma = df["Close"].iloc[-1], df["Close"].rolling(200).mean().iloc[-1]
        if pd.isna(px) or pd.isna(ma):
            continue                      # unknown is not "below" -- never count it
        tot += 1
        above += int(px > ma)
    pct = round(above / tot * 100, 1) if tot else None
    return {"pct_above_200": pct, "n": tot, "source": f"{tot}-name large-cap proxy (sector-ETF top holdings; not the full index)",
            "size_cut": bool(pct is not None and pct < BREADTH_HALVE_BELOW),
            "read": (None if pct is None else "tailwind" if pct >= BREADTH_TAILWIND_ABOVE
                     else "headwind — most breakouts fail; planned size halved again" if pct < BREADTH_HALVE_BELOW
                     else "mixed")}


# ── The run ─────────────────────────────────────────────────────────────────

def build_brief(fetch_ohlcv: Optional[Callable] = None, bridges: Optional[tuple] = None,
                today: Optional[date] = None, earnings_lookup: Optional[Callable] = None,
                macro_lookup: Optional[Callable] = None,
                history: Optional[list] = None, expected: Optional[date] = None,
                leaders: Optional[dict] = None) -> dict:
    """leaders: the leader screen's latest list (leader_screen.load_latest()). None on a live run
    (today=None) = read data/leaders/latest.json; None when a test injects `today` = no leaders.
    history: [(YYYY-MM-DD, equity_mtm), ...] from prior briefs; None = read logs/swing (tests pass it).
    expected: the session the prices must reach. None = from the market calendar on a live run
    (today=None); skipped when a test injects `today` without it."""
    fetch = fetch_ohlcv or _default_fetch
    _live_run = today is None             # N125: only a live run reads the member-breadth file
    if leaders is None and today is None:
        try:
            import leader_screen
            leaders = leader_screen.load_latest()
        except Exception:
            leaders = None
    if expected is None and today is None:
        expected = expected_session()          # live run: the calendar says which session must be in the data
    if today is None:
        today = brief_date(expected)
    markets, rotation = bridges or _read_bridges()
    cfg = sj.load_config()
    journal = sj.load()

    brief = {"date": today.isoformat(), "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "annotated": False, "refusals": [], "data_gaps": []}

    # ── 1. Regime gate ────────────────────────────────────────────────────
    if not markets.get("available"):
        regime_key = "unknown"
        brief["refusals"].append("Markets bridge unavailable: regime unknown, no new cards. "
                                 "The desk does not scan without Level 1.")
    else:
        regime_key = markets["regime"]["key"]
        if markets.get("very_stale"):
            brief["refusals"].append(f"Markets summary very stale ({markets.get('age_hours')}h): "
                                     "cards suppressed until republished.")
    direction, regime_mult = swing_desk.REGIME_DIRECTION.get(regime_key, ("both", 0.5))
    if swing_desk.LONG_ONLY and direction == "short":
        brief["refusals"].append(f"Regime {regime_key} closes the long book and the desk is long-only: "
                                 "no new swing entries; stand aside.")
    size_mult = regime_mult if swing_desk.SIZING_USES_REGIME else 1.0
    trip = markets.get("tripwires") or []
    brief["regime"] = {"key": regime_key, "label": (markets.get("regime") or {}).get("label"),
                       "direction": direction, "size_mult": size_mult,
                       "long_book": "open" if direction in ("long", "both") else "CLOSED",
                       "short_book": ("closed (long-only desk)" if swing_desk.LONG_ONLY else
                                      "open" if direction in ("short", "both") else "closed"),
                       "sizing_note": "regime sets direction only; it does not scale size (2026-11-12)",
                       "drivers": (markets.get("regime") or {}).get("drivers", []),
                       "fed_posture": markets.get("fed_posture"), "tripwires": trip,
                       "bridge_age_hours": markets.get("age_hours"), "regime_read": None}
    cards_allowed = not brief["refusals"]

    # ── 2b. Own results: PE step, equity, heat ─────────────────────────────
    pe = sj.pe_step(regime_key, journal)
    eq = sj.equity(journal)
    heat = sj.heat_used_pct(journal)
    brief["exposure"] = {**pe, "equity": eq["equity"], "starting_equity": eq["starting_equity"],
                         "realized_pnl": eq["realized_pnl"], "heat_used_pct": heat["heat_pct"],
                         "heat_cap_pct": cfg["heat_cap_pct"], "open_count": heat["open_count"],
                         "slots_open": heat["slots_open"], "max_positions": cfg["max_positions"]}
    if eq["equity"] is None:
        brief["refusals"].append(eq["note"]); cards_allowed = False
    if pe["risk_pct"] <= 0:
        brief["refusals"].append("Risk per trade is 0: " + pe["why"]); cards_allowed = False

    # ── 3. Rotation: hunting grounds ───────────────────────────────────────
    # max_long=5 so LEADING sectors are not crowded out by the Improving-first
    # ranking: Improving feeds M0/M2 (early phase), Leading feeds M1 VCP
    # (confirmed-leader phase). One method per phase -- see 12 Sep review.
    sel = swing_screener.select_sectors(rotation, max_long=5, max_short=3)
    cands = swing_screener.expand_candidates(sel, rotation.get("constituents", {}))
    all_meta = swing_screener.merged_meta(cands)   # confirmed beats watch, long beats short
    for r in sel.get("reasons", []):
        brief["data_gaps"].append("Rotation: " + r)
    if rotation.get("available") and rotation.get("sectors") and all(r.get("quadrant") is None for r in rotation["sectors"]):
        brief["data_gaps"].append("Rotation rows carry no `quadrant` — the publisher is not running rotation_math.run_pipeline(). "
                                  "Rotation leg cannot pass until fixed.")
    constituents = rotation.get("constituents", {}) or {}
    sector_of = {tk: etf for etf, names in constituents.items() for tk in names}
    quad_of_sector = {r["ticker"]: r.get("quadrant") for r in rotation.get("sectors", []) if r.get("ticker")}

    # watchlist: coverage, not confluence — quadrant only if its sector is published
    wl = sj.watchlist()
    for _, w in wl.iterrows():
        tk = w["ticker"]
        if tk in all_meta:
            continue
        sec = sector_of.get(tk, tk if tk in quad_of_sector else None)
        all_meta[tk] = {"sector": sec, "quadrant": quad_of_sector.get(sec), "accumulation_score": None,
                        "stealth": None, "tier_a": False, "is_etf": tk in quad_of_sector,
                        "watchlist_reason": w.get("reason")}
    # leaders (build 2026-11-16): the leader screen's top stocks join the scan as coverage,
    # exactly like the watchlist. They get no special treatment: the same setups, gates,
    # slots and sector cap decide whether any of them becomes a card.
    brief["leaders"] = merge_leaders(leaders, all_meta, sector_of, quad_of_sector,
                                     (expected or today).isoformat())
    if brief["leaders"]["note"]:
        brief["data_gaps"].append("Leaders: " + brief["leaders"]["note"])
    brief["hunting_grounds"] = {"long": [{"ticker": s["ticker"], "quadrant": s.get("quadrant"),
                                          "direction": s.get("rotation_direction"), "stealth": s.get("stealth_label") if swing_screener.is_stealth(s.get("stealth_label")) else None,
                                          "feeds": "M1 VCP (confirmed leaders)" if s.get("quadrant") == "Leading"
                                                   else "M0 rotation reclaim / M2 breakout (early phase)"}
                                         for s in sel["long"]],
                                "short": [{"ticker": s["ticker"], "quadrant": s.get("quadrant"),
                                           "direction": s.get("rotation_direction")} for s in sel["short"]],
                                "long_watch": [{"ticker": s["ticker"], "quadrant": s.get("quadrant"),
                                                "accumulation": s.get("accumulation_score"), "why": s.get("watch_reason")}
                                               for s in sel.get("long_watch", [])],
                                "short_watch": [{"ticker": s["ticker"], "quadrant": s.get("quadrant"),
                                                 "accumulation": s.get("accumulation_score"), "why": s.get("watch_reason")}
                                                for s in sel.get("short_watch", [])],
                                "watchlist": wl["ticker"].tolist(), "candidates": sorted(all_meta)}

    # ── prices: candidates + open positions + breadth proxy, one batch ─────
    opens = sj.open_positions(journal)
    breadth_universe = sorted({t for names in constituents.values() for t in names})
    tickers = sorted(set(all_meta) | set(opens) | set(breadth_universe) | {"SPY"})
    raw_ohlcv = fetch(tickers) if tickers else {}
    ohlcv = {t: _clean_ohlcv(d) for t, d in raw_ohlcv.items()}
    health = _data_health(raw_ohlcv, ohlcv, tickers, expected or None)
    brief["data_health"] = health
    if health["nan_last_cleaned"]:
        brief["data_gaps"].append(f"Price feed returned a NaN last close for {len(health['nan_last_cleaned'])} names "
                                  f"(dropped the empty bar, used the prior close).")
    if health["session_missing"]:
        brief["refusals"].append(
            f"DATA FAILURE: the price feed has no bar for the {health['expected_session']} session (latest "
            f"{health['last_bar']}). Levels would be a day old. No cards; re-run later — Yahoo usually restores it.")
        cards_allowed = False
    elif health["failed"]:
        brief["refusals"].append(
            f"DATA FAILURE: {len(health['missing'])} missing + {len(health['stale'])} stale of "
            f"{health['requested']} tickers ({health['bad_fraction']:.0%}). No cards until the price feed is healthy; "
            f"today's scan is NOT a 'no setups' verdict.")
        cards_allowed = False
    stale_set = set(health["stale"])
    bench = (ohlcv.get("SPY") if ohlcv.get("SPY") is not None else pd.DataFrame()).get("Close")
    brief["breadth"] = _breadth_proxy(ohlcv, breadth_universe)
    if _live_run:                         # live run only; tests inject `today` and get no file
        brief["member_breadth"] = _load_member_breadth(str(brief.get("date")) if brief.get("date") else None)
    breadth_mult = 1.0      # v2: breadth is context only; the tested sizing has no breadth cut
    # Market-trend filter (passed its pre-set bar in swing_backtest v1.2)
    mkt_ok = swing_desk.market_ok(bench)
    spy_c = bench.dropna() if bench is not None else None
    brief["market_filter"] = {
        "ok": mkt_ok, "rule": f"new entries only while SPY closes above its {swing_desk.MARKET_SMA}-day SMA",
        "spy_close": round(float(spy_c.iloc[-1]), 2) if spy_c is not None and len(spy_c) else None,
        "spy_sma": (round(float(spy_c.tail(swing_desk.MARKET_SMA).mean()), 2)
                    if spy_c is not None and len(spy_c) >= swing_desk.MARKET_SMA else None)}
    if mkt_ok is None:
        brief["data_gaps"].append("Market filter unknown: SPY history missing or short — new entries blocked "
                                  "(a data gap is not a signal).")

    # ── 9 (moved ahead of the scan, build #3). Manage opens, then loss limits ─
    sq = {tk: quad_of_sector.get(sector_of.get(tk, tk)) for tk in opens}
    brief["open_positions"] = swing_exits.manage(opens, ohlcv, regime_key, sq)
    rs = risk_state(today, eq["equity"], eq["starting_equity"], brief["open_positions"],
                    _equity_history(today) if history is None else history, sj.last_restart_date(journal))
    brief["risk_state"] = rs
    if rs["missing_prices"]:
        brief["data_gaps"].append("Loss limits: no price for open " + ", ".join(rs["missing_prices"])
                                  + " — marked at entry, so the stand-down check may understate the loss.")
    for k in ("monthly", "high_water"):
        if rs[k]["active"]:
            brief["refusals"].append(rs[k]["refusal"]); cards_allowed = False

    # ── 6. Events ──────────────────────────────────────────────────────────
    import event_calendar as ec
    macro = (macro_lookup or ec.upcoming_macro)(2)
    blackout = [e for e in macro if e.get("blackout")]
    # ETFs have no earnings; asking Yahoo for them only printed 404s into the log
    _stocks = sorted(t for t, m in all_meta.items() if not m.get("is_etf"))
    earn = (earnings_lookup or ec.earnings_dates)(_stocks) if _stocks else {}
    brief["events"] = {"blackout": blackout, "earnings_48h": {t: v for t, v in earn.items() if 0 <= v["days_away"] <= 2},
                       "caveat": "earnings dates are yfinance estimates — confirm on the IR page before entering"}

    # ── 4/5/7/8. Scan, score, size, invalidate ─────────────────────────────
    cards, watch, avoid, errors = [], [], [], []
    for tk in sorted(all_meta):
        df = ohlcv.get(tk)
        if df is None or len(df) < 60:
            errors.append({"ticker": tk, "error": "insufficient history"}); continue
        if tk in stale_set:
            errors.append({"ticker": tk, "error": f"stale last bar {df.index[-1]} (expected {health['last_bar']})"}); continue
        m = all_meta[tk]
        try:
            r = swing_desk.evaluate(tk, df, regime_key, bench=bench, sector_quadrant=m.get("quadrant"),
                                    tier_a_confirmed=bool(m.get("stealth")),
                                    equity=eq["equity"] or 0.0, pe_step=pe["step"],
                                    heat_used_pct=heat["heat_pct"] or 0.0,
                                    earnings_within_48h=tk in brief["events"]["earnings_48h"],
                                    is_etf=bool(m.get("is_etf")), risk_pct=pe["risk_pct"],
                                    market_ok=mkt_ok, heat_cap_pct=float(cfg["heat_cap_pct"]))
        except Exception as e:
            errors.append({"ticker": tk, "error": f"{type(e).__name__}: {e}"}); continue
        base = {"ticker": tk, "sector": m.get("sector"), "sector_quadrant": m.get("quadrant"),
                "from_watchlist": "watchlist_reason" in m, "close": round(float(df["Close"].iloc[-1]), 2),
                "leader_rank": m.get("leader_rank"), "tested_universe": m.get("tested_universe", True)}
        if not r["card"]:
            reason = r["avoid_reason"] or "no setup"
            (watch if "Watchlist only" in reason or "Watchlist it" in reason else avoid).append(
                {**base, "setup": r.get("setup"), "reason": reason})
            continue
        # Fix 8: the hunting ground must agree with the card's side and the
        # flow sign must confirm the ground. Otherwise the setup is real but
        # fights Level 2 -- show it on watch with the reason, never as a card.
        g_ok, g_why = swing_screener.ground_gate(r["card"].get("side"), m)
        if not g_ok:
            watch.append({**base, "setup": r["card"].get("setup"), "side": r["card"].get("side"),
                          "confluence": r["card"].get("confluence"), "ground": m.get("ground"),
                          "reason": f"{r['card'].get('setup')} {r['card'].get('side')} "
                                    f"({r['card'].get('confluence')}) demoted — {g_why}"})
            continue
        c, sz = r["card"], r["card"]["size"]
        adr = (r["detail"].get("universe") or {}).get("adr_pct")
        tg = swing_trail.trail_guidance(c["setup"], df, adr)
        shares = sz["shares"]
        if breadth_mult < 1.0 and shares:
            shares = int(shares * breadth_mult)
        legs = r["confluence"]
        card = {**base, "setup": c["setup"], "side": c["side"], "confluence": c["confluence"],
                "legs": {**legs["legs"], "missing": legs.get("missing", [])},
                "entry": c["entry"], "stop": c["stop"], "stop_pct": c["stop_pct"],
                "risk_per_share": c["risk_per_share"], "risk_pct": round(c["risk_pct"] * c["regime_mult"] * legs["size_mult"] * breadth_mult, 3),
                "shares": shares, "notional": round(shares * c["entry"], 2),
                "notional_pct": round(shares * c["entry"] / eq["equity"] * 100, 1) if eq["equity"] else None,
                "heat_after": sz.get("heat_after_pct"), "blocked_by_heat": sz.get("blocked_by_heat"),
                "targets": c["targets"], "trail": tg["trail"], "trail_why": tg["why"], "trail_stats": tg["stats"],
                "instrument": c["instrument"], "invalidated_when": c["invalidated_when"],
                "why": c["why"], "adr_pct": adr,
                "event_risk": ("EP — catalyst already happened" if c["setup"] == "M2 EP" else
                               "; ".join(f"{e['event']} in {e['days_away']}d" for e in blackout) or "clear"),
                "live": bool(c.get("live")), "evidence": c.get("evidence"),
                "is_etf": bool(m.get("is_etf")),
                "ticket": {**(c.get("ticket") or {}), "shares": shares},
                "disaster_stop": (c.get("ticket") or {}).get("disaster_stop"),
                "entry_permitted": True, "entry_block_reason": None,
                "why_note": None, "what_would_make_this_wrong": None, "instrument_note": None,
                "teaching_question": None, "pending_confirmation": True}
        if not card["live"]:
            card["entry_permitted"] = False
            card["entry_block_reason"] = f"watch only — {card['evidence']}"
        elif not card["is_etf"] and not cfg.get("live_stock_cards", True):
            card["entry_permitted"] = False
            card["entry_block_reason"] = ("stock card — paper only: the M0 pass is proven on ETFs; stock results "
                                          "carry survivorship bias (config live_stock_cards=false)")
        elif mkt_ok is not True:
            card["entry_permitted"] = False
            mf = brief["market_filter"]
            card["entry_block_reason"] = (f"market filter: SPY {mf['spy_close']} below its {swing_desk.MARKET_SMA}-day "
                                          f"{mf['spy_sma']} — no new swing entries" if mkt_ok is False else
                                          "market filter unknown (SPY data missing) — no new entries")
        if card["entry_permitted"] and blackout and c["setup"] != "M2 EP":
            card["entry_permitted"] = False
            card["entry_block_reason"] = "binary macro event within 48h: " + card["event_risk"]
        if not cards_allowed:
            card["entry_permitted"] = False
            card["entry_block_reason"] = "; ".join(brief["refusals"])
        if shares == 0 and card["entry_permitted"]:
            card["entry_permitted"] = False
            budget = (eq["equity"] or 0) * card["risk_pct"] / 100
            card["entry_block_reason"] = (sz.get("reason") if sz.get("blocked_by_heat") else
                f"risk budget ${budget:,.2f} is below one share's risk (${c['risk_per_share']:,.2f}) "
                f"— skip (no options or fractional workarounds in the swing book)")
        cards.append(card)

    cards.sort(key=lambda c: (not c["entry_permitted"], -int(c["confluence"][0]),
                              swing_screener.QUAD_PRIORITY.get(c["sector_quadrant"], 9), c["stop_pct"]))
    # slots: the desk shows what fits, and names what doesn't (position cap, then sector cap)
    open_sectors = [sector_of.get(tk, tk) for tk in opens]
    allocate_slots(cards, heat["slots_open"], open_sectors, int(cfg.get("max_per_sector", 2)),
                   int(cfg["max_positions"]))
    brief["cards"], brief["watch"], brief["avoid"], brief["errors"] = cards, watch, avoid, errors

    # ── carry-over: what you never answered ────────────────────────────────
    brief["unconfirmed_from_prior"] = _pending_from_prior(journal, today)
    brief["question_of_the_day"] = None
    brief["review"] = None
    return brief


LEADERS_MAX_AGE_NOTE = "the list is used only when it is for the same session as the brief"


def merge_leaders(leaders: Optional[dict], all_meta: dict, sector_of: dict, quad_of_sector: dict,
                  session: str) -> dict:
    """Add the leader screen's stocks to the scan universe (in place) and return the section the
    brief and the tab show. A list for another session is shown as stale and NOT scanned."""
    out = {"available": False, "used": False, "session": None, "rows": [], "added": [], "note": None}
    if not leaders or not leaders.get("leaders"):
        out["note"] = None if leaders is None else "the leader list is empty"
        if leaders:
            out.update(available=True, session=leaders.get("session"), used=leaders.get("session") == session)
        return out
    out.update(available=True, session=leaders.get("session"), funnel={
        k: leaders.get(k) for k in ("universe_n", "priced_n", "trend_n", "leaders_n", "ndx_extra_n")})
    out["used"] = leaders.get("session") == session
    if not out["used"]:
        out["note"] = (f"leader list is for {leaders.get('session')}, the brief is for {session} — shown for "
                       f"reference, not scanned ({LEADERS_MAX_AGE_NOTE})")
    for x in leaders["leaders"]:
        tk = x.get("ticker")
        if not tk:
            continue
        etf = x.get("sector_etf")
        row = {k: x.get(k) for k in ("rank", "ticker", "sector", "quadrant", "close", "rs", "from_high_pct",
                                     "tightness", "tight", "setup", "trigger", "earnings", "earnings_48h", "note")}
        row["tested_universe"] = x.get("tested_universe", True)
        row["scanned"] = out["used"]
        out["rows"].append(row)
        if not out["used"]:
            continue
        if tk in all_meta:
            all_meta[tk]["leader_rank"] = x.get("rank")
            all_meta[tk].setdefault("tested_universe", x.get("tested_universe", True))
            continue
        all_meta[tk] = {"sector": etf, "quadrant": quad_of_sector.get(etf) if etf else None,
                        "accumulation_score": None, "stealth": None, "tier_a": False, "is_etf": False,
                        "leader_rank": x.get("rank"), "tested_universe": x.get("tested_universe", True)}
        if etf:
            sector_of.setdefault(tk, etf)
        out["added"].append(tk)
    return out


def allocate_slots(cards: list, slots_open: int, open_sectors: list, max_per_sector: int,
                   max_positions: int) -> None:
    """Walk the ranked cards; permit at most `slots_open` entries and at most
    `max_per_sector` positions per sector (open ones included). In place."""
    used = 0
    per_sec: dict = {}
    for s_ in open_sectors:
        per_sec[s_] = per_sec.get(s_, 0) + 1
    for c in cards:
        if not c["entry_permitted"]:
            continue
        sec = c.get("sector") or c["ticker"]
        if used >= slots_open:
            c["entry_permitted"] = False
            c["entry_block_reason"] = (f"over slot cap: all {slots_open} open slot(s) went to higher-ranked "
                                       f"cards (max {max_positions} positions) — watch, or close something first")
        elif per_sec.get(sec, 0) >= max_per_sector:
            c["entry_permitted"] = False
            c["entry_block_reason"] = f"sector cap: already {per_sec[sec]} in {sec} (max {max_per_sector})"
        else:
            used += 1
            per_sec[sec] = per_sec.get(sec, 0) + 1


# ── Loss limits (build #3, risk_policy §5) ─────────────────────────────────
MONTHLY_STANDDOWN_PCT = -10.0   # worst mark-to-market equity this month vs month start: no new entries rest of month
HWM_STANDDOWN_PCT = -20.0       # vs running high-water since start/RESTART: latched until Matt journals a RESTART


def _equity_history(today: date, log_dir: Optional[Path] = None) -> list:
    """[(date, equity)] from prior swing briefs: risk_state.equity_mtm, else realized exposure.equity."""
    d = log_dir or LOG_DIR
    if not d.exists():
        return []
    out = []
    for p in sorted(d.glob("*_brief.json")):
        if p.name[:10] >= today.isoformat():
            continue
        try:
            b = json.loads(p.read_text())
        except Exception:
            continue
        v = (b.get("risk_state") or {}).get("equity_mtm")
        if v is None:
            v = (b.get("exposure") or {}).get("equity")
        if v is not None:
            out.append((p.name[:10], float(v)))
    return out


def risk_state(today: date, equity_realized: Optional[float], starting_equity: Optional[float],
               managed: list, history: list, restart_date: Optional[str] = None) -> dict:
    """
    Mark-to-market swing equity and the two stand-downs. Equity_mtm = realized
    equity + open P&L at tonight's close. History is the nightly series from
    prior briefs; the high-water mark restarts after a journaled RESTART.
    A missing price marks that position at entry and is named, never guessed.
    """
    t = today.isoformat()
    unreal, missing = 0.0, []
    for p in managed or []:
        if p.get("recommendation") == "NO DATA" or p.get("current") is None:
            missing.append(p.get("ticker")); continue
        sign = 1 if p.get("side", "long") == "long" else -1
        unreal += sign * (float(p["current"]) - float(p["entry"])) * float(p["shares"])
    off = {"active": False, "refusal": None}
    if equity_realized is None:
        return {"equity_mtm": None, "unrealized": round(unreal, 2), "missing_prices": missing,
                "monthly": {**off, "note": "equity unset"}, "high_water": {**off, "note": "equity unset"},
                "restart_date": restart_date}
    mtm = round(float(equity_realized) + unreal, 2)
    hist = sorted((d, float(v)) for d, v in (history or []) if d < t and v is not None)
    if restart_date:
        hist = [(d, v) for d, v in hist if d > restart_date]
        base = []                                     # the restart re-bases: first point after it is the start
    else:
        base = [("start", float(starting_equity))] if starting_equity is not None else []
    series = base + hist + [(t, mtm)]

    # high-water: latched once any point since start/RESTART was <= -20% from the running peak
    peak, worst_dd, trip_on, peak_at_trip = None, 0.0, None, None
    for d, v in series:
        peak = v if peak is None else max(peak, v)
        dd = (v / peak - 1) * 100 if peak else 0.0
        if dd < worst_dd:
            worst_dd = dd
        if trip_on is None and dd <= HWM_STANDDOWN_PCT:
            trip_on, peak_at_trip = d, peak
    hw_now = round((mtm / peak - 1) * 100, 2) if peak else 0.0
    hw = {"active": trip_on is not None, "peak": round(peak, 2) if peak else None, "dd_pct": hw_now,
          "worst_dd_pct": round(worst_dd, 2), "tripped_on": trip_on, "limit_pct": HWM_STANDDOWN_PCT,
          "refusal": None}
    if hw["active"]:
        hw["refusal"] = (f"HIGH-WATER STAND-DOWN: swing equity fell {HWM_STANDDOWN_PCT:g}% from its peak "
                         f"${peak_at_trip:,.0f} on {trip_on}. No new entries; close remaining risk in an orderly "
                         f"way; write the incident review; restart only with Matt's approval (journal a RESTART).")

    # monthly: worst point this month vs the last equity before the 1st
    m0 = t[:7]
    before = [v for d, v in series if d[:7] < m0 or d == "start"]
    month_pts = [(d, v) for d, v in series if d[:7] == m0]
    month_start = before[-1] if before else month_pts[0][1]
    wd, wv = min(month_pts, key=lambda x: x[1])
    m_dd = round((wv / month_start - 1) * 100, 2) if month_start else 0.0
    mo = {"active": m_dd <= MONTHLY_STANDDOWN_PCT, "month": m0, "month_start_equity": round(month_start, 2),
          "worst_equity": round(wv, 2), "worst_on": wd, "dd_pct": m_dd,
          "now_pct": round((mtm / month_start - 1) * 100, 2) if month_start else 0.0,
          "limit_pct": MONTHLY_STANDDOWN_PCT, "refusal": None}
    if mo["active"]:
        mo["refusal"] = (f"MONTHLY STAND-DOWN: swing equity reached {m_dd:+.1f}% vs the {m0} start "
                         f"(${month_start:,.0f}) on {wd}. No new entries for the rest of {m0}; open positions "
                         f"are managed as normal.")
    return {"equity_mtm": mtm, "unrealized": round(unreal, 2), "missing_prices": missing,
            "monthly": mo, "high_water": hw, "restart_date": restart_date, "points": len(series)}


def _pending_from_prior(journal: pd.DataFrame, today: date) -> list[dict]:
    if not LOG_DIR.exists():
        return []
    prior = sorted(p for p in LOG_DIR.glob("*_brief.json") if p.name[:10] < today.isoformat())
    if not prior:
        return []
    try:
        b = json.loads(prior[-1].read_text())
    except Exception:
        return []
    return sj.pending_from_brief(b, journal)


# ── Output ──────────────────────────────────────────────────────────────────

def _rs_line(rs: Optional[dict]) -> str:
    if not rs or rs.get("equity_mtm") is None:
        return "**Loss limits:** not computed (equity unset)"
    m, h = rs["monthly"], rs["high_water"]
    state = ("STAND-DOWN (high-water)" if h["active"] else "STAND-DOWN (monthly)" if m["active"] else "clear")
    return (f"**Loss limits:** {state} · equity ${rs['equity_mtm']:,.0f} marked to market "
            f"(open P&L {rs['unrealized']:+,.0f}) · month {m['now_pct']:+.1f}% (worst {m['dd_pct']:+.1f}%, "
            f"limit {m['limit_pct']:g}%) · from peak {h['dd_pct']:+.1f}% (limit {h['limit_pct']:g}%, latched)")


def _member_line(mb: Optional[dict]) -> str:
    """N125: the full-membership S&P 500 reading (member_breadth.py) when it is for this brief's session."""
    if not mb or not mb.get("available"):
        return f"**Breadth (S&P 500 members):** unavailable — {(mb or {}).get('reason', 'not loaded')}"
    v = mb["spx"]
    return (f"**Breadth (S&P 500 members, {mb['session']}):** {v['summary']} (context only; does not size)")


def _load_member_breadth(session: Optional[str]) -> dict:
    try:
        j = json.loads(Path("data/member_breadth/latest.json").read_text())
    except Exception:
        return {"available": False, "reason": "member_breadth.py has not published"}
    import member_breadth as _mbm
    ok, why = _mbm.usable(j, session)
    if not ok:
        return {"available": False, "reason": why}
    v = (j.get("indexes") or {}).get("spx") or {}
    if not v.get("summary"):
        return {"available": False, "reason": "no S&P 500 reading in the file"}
    return {"available": True, "session": j.get("session"), "spx": v}


def render_md(b: dict) -> str:
    r, x = b["regime"], b["exposure"]
    L = [f"# Swing Desk brief — {b['date']}", "",
         f"**Regime:** `{r['key']}` — long book {r['long_book']}, short book {r['short_book']}, size ×{r['size_mult']}.",
         f"**You:** PE step {x['step']} ({x['risk_pct']}% risk) — {x['why']}",
         f"**Equity:** ${x['equity']:,.0f} (start ${x['starting_equity']:,.0f}, realized {x['realized_pnl']:+,.0f}) · "
         f"heat {x['heat_used_pct']}% of {x['heat_cap_pct']}% · {x['open_count']} open, {x['slots_open']} slots"
         if x["equity"] is not None else "**Equity:** not set — desk cannot size",
         (f"**Breadth (large-cap proxy):** {b['breadth']['pct_above_200']}% above 200-day — {b['breadth']['read']} "
          f"(mega-caps only; context only; does not size)"
          if b["breadth"]["pct_above_200"] is not None else "**Breadth (large-cap proxy):** no price data this run"),
         _member_line(b.get("member_breadth")),
         _mf_line(b.get("market_filter")), _rs_line(b.get("risk_state")), ""]
    if r.get("regime_read"):
        L += [r["regime_read"], ""]
    if b["refusals"]:
        L += ["## Refused", *[f"- {s}" for s in b["refusals"]], ""]
    if b["unconfirmed_from_prior"]:
        L += ["## UNCONFIRMED from the last brief — the desk assumed nothing",
              *[f"- {p['ticker']}: {p['kind']} {p.get('recommendation') or p.get('setup') or ''} ({p['date']})"
                for p in b["unconfirmed_from_prior"]], ""]
    if b["open_positions"]:
        L += ["## Open positions"]
        for p in b["open_positions"]:
            if p["recommendation"] == "NO DATA":
                L += [f"- **{p['ticker']}** — NO DATA: {p['why']}"]; continue
            L += [f"### {p['ticker']} — {p['recommendation']}" + (" (pending your confirmation)" if p["pending_confirmation"] else ""),
                  f"{p['setup']} {p['side']} · entry {p['entry']} · stop {p['stop']} · now {p['current']} · **{p['R']}R** · day {p['days_held']}",
                  *[f"- {k}: {v}" for k, v in p["triggers"].items()],
                  f"- → {p['why']}"]
            if p.get("trigger_note"):
                L += [f"- {p['trigger_note']}"]
            if p.get("decline_consequence"):
                L += [f"- If you decline: {p['decline_consequence']}"]
            L += [""]
    hg = b["hunting_grounds"]
    L += ["## Hunting grounds",
          "Long: " + (", ".join(f"{s['ticker']} ({s['quadrant']}, {s['direction']} → {s['feeds']})" for s in hg["long"]) or "none"),
          ("Short grounds (not traded — long-only desk): " if swing_desk.LONG_ONLY else "Short: ")
          + (", ".join(f"{s['ticker']} ({s['quadrant']})" for s in hg["short"]) or "none"),
          *(["Watch grounds (price and money disagree — no cards): " + ", ".join(
              f"{s['ticker']} ({s['quadrant']}, acc {s['accumulation'] if s['accumulation'] is not None else 'missing'})"
              for s in hg.get("long_watch", []) + hg.get("short_watch", []))]
            if hg.get("long_watch") or hg.get("short_watch") else []),
          "Watchlist: " + (", ".join(hg["watchlist"]) or "empty"), ""]
    if b["events"]["blackout"]:
        L += ["**Event block:** " + "; ".join(f"{e['event']} in {e['days_away']}d" for e in b["events"]["blackout"]), ""]
    L += _leaders_md(b.get("leaders"))
    L += [f"## Trade cards ({len(b['cards'])})"]
    dh = b.get("data_health") or {}
    if not b["cards"] and dh.get("failed"):
        L += [f"**No cards because the price data failed** ({dh.get('bad_fraction', 0):.0%} of tickers missing or stale). "
              "This is a data gap, not a market verdict.", ""]
    elif not b["cards"]:
        L += ["No card today. That is a valid answer, not a gap.", ""]
    held = [c for c in b["cards"] if not c["entry_permitted"]]
    for c in b["cards"]:
        if not c["entry_permitted"]:
            continue
        tk_ = c.get("ticket") or {}
        L += [f"### {c['ticker']} — {c['setup']} ({c['side']}) · {c['confluence']} · ENTRY PERMITTED",
              f"- **Order ticket (place after the close, valid next session):** {tk_.get('entry_order', 'BUY STOP LIMIT')} "
              f"**{tk_.get('shares', c['shares'])} sh**, trigger **{tk_.get('trigger', c['entry'])}**, limit **{tk_.get('limit', '—')}**",
              f"- **After the fill:** resting SELL STOP (market) at **{tk_.get('disaster_stop', '—')}** (disaster, 1×ATR below). "
              f"Closing-basis stop **{tk_.get('closing_stop', c['stop'])}**: {tk_.get('closing_stop_rule', '')}",
              f"- Evidence: {c.get('evidence')}"]
        L += [
              f"- Sector {c['sector']} [{c['sector_quadrant']}] · close {c['close']} · ADR {c['adr_pct']}%" + (" · from watchlist" if c["from_watchlist"] else "")
              + (f" · leader #{c['leader_rank']}" if c.get("leader_rank") else "")
              + ("" if c.get("tested_universe", True) else " · † outside the tested universe"),
              f"- Entry trigger **{c['entry']}** · stop **{c['stop']}** ({c['stop_pct']}%) — never moved down",
              f"- Risk {c['risk_pct']}% → **{c['shares']} sh**, ${c['notional']:,.0f} ({c['notional_pct']}% of equity) · heat after {c['heat_after']}%",
              f"- Targets 2R {c['targets']['2R']} · 4R {c['targets']['4R']} · 8R {c['targets']['8R']} · trail {c['trail']}",
              f"- Trail read: {c['trail_why']}",
              f"- Instrument: {c['instrument']}" + (f" — {c['instrument_note']}" if c.get("instrument_note") else ""),
              f"- Legs: rotation={c['legs']['rotation']} structure={c['legs']['structure']} volume={c['legs']['volume']}"
              + (f" · missing: {', '.join(c['legs']['missing'])}" if c["legs"]["missing"] else ""),
              f"- Invalidated when: {c['invalidated_when']}",
              f"- Event risk: {c['event_risk']}",
              f"- Why: {c['why']}"]
        for k, lab in (("why_note", "Read"), ("what_would_make_this_wrong", "What would make this wrong"),
                       ("teaching_question", "Question for you")):
            if c.get(k):
                L += [f"- **{lab}:** {c[k]}"]
        L += [""]
    if held:
        L += [f"## Cards not permitted today ({len(held)}) — one line each",
              *[f"- {c['ticker']}{' (leader #%s)' % c['leader_rank'] if c.get('leader_rank') else ''} "
                f"{c['setup']} {c['confluence']}: {c['entry_block_reason']}" for c in held], ""]
    if b["watch"]:
        L += ["## Watch (1-of-3, regime-refused, or flow-unconfirmed ground)", *[f"- {w['ticker']} [{w['sector_quadrant']}]: {w['reason']}" for w in b["watch"]], ""]
    if b["avoid"]:
        L += ["## Not a setup", *[f"- {a['ticker']}: {a['reason']}" for a in b["avoid"][:25]],
              *([f"- … {len(b['avoid'])-25} more"] if len(b["avoid"]) > 25 else []), ""]
    if b["data_gaps"]:
        L += ["## Data gaps (named, not filled)", *[f"- {g}" for g in b["data_gaps"]], ""]
    if b["errors"]:
        L += [f"_{len(b['errors'])} tickers errored: " + ", ".join(e["ticker"] for e in b["errors"][:10]) + "_", ""]
    if b.get("question_of_the_day"):
        L += ["## Question of the day", b["question_of_the_day"], ""]
    L += ["---", "_Desk research, not personalized advice. Nothing here executes; confirm or decline from the tab or chat._"]
    return "\n".join(L)


def _leaders_md(ld: Optional[dict]) -> list:
    if not ld or not ld.get("available"):
        return []
    L = [f"## Leaders — strongest stocks in an uptrend (session {ld.get('session')})"]
    if ld.get("note"):
        L += [f"**{ld['note']}**"]
    if not ld.get("rows"):
        return L + ["No stock passed the leader rules. With complete prices that is a real reading.", ""]
    if ld.get("used"):
        L += [f"All {len(ld['rows'])} were scanned with the desk's own rules tonight "
              f"({len(ld.get('added') or [])} were not already on the scan list). Any that qualify appear as cards below; "
              "the rest are a watchlist."]
    L += ["", "| # | Stock | Sector (rotation) | Close | Strength | From high | Nearest setup | Trigger |",
          "|---|---|---|---|---|---|---|---|"]
    for x in ld["rows"]:
        sec = (x.get("sector") or "—") + (f" ({x['quadrant']})" if x.get("quadrant") else "")
        trig = "—" if x.get("trigger") is None else f"{x['trigger']}"
        dag = "" if x.get("tested_universe", True) else " †"
        L.append(f"| {x.get('rank')} | **{x['ticker']}**{dag} | {sec} | {x.get('close')} | {x.get('rs')} | "
                 f"{x.get('from_high_pct')}% | {x.get('setup') or '—'} | {trig} |")
    if any(not x.get("tested_universe", True) for x in ld["rows"]):
        L += ["", "† Nasdaq-100 stock outside the S&P 500: outside the universe the historical stock test can cover."]
    L += ["", "_The leader filter is not backtested. Nearest setups other than M0 are watch-only._", ""]
    return L


def _mf_line(mf: Optional[dict]) -> str:
    if not mf:
        return "**Market filter:** not computed"
    state = {True: "OPEN — new entries allowed", False: "CLOSED — no new entries", None: "UNKNOWN — no new entries"}[mf.get("ok")]
    return f"**Market filter:** SPY {mf.get('spy_close')} vs {swing_desk.MARKET_SMA}-day {mf.get('spy_sma')} → {state}"


def _numeric_fingerprint(b: dict) -> str:
    def strip(o):
        if isinstance(o, dict):
            return {k: strip(v) for k, v in o.items() if k not in LLM_FIELDS}
        if isinstance(o, list):
            return [strip(v) for v in o]
        return o
    return json.dumps(strip(b), sort_keys=True, default=str)


def validate(original: dict, annotated: dict) -> bool:
    """True iff annotation touched ONLY the LLM fields. Used by swing_annotate before it writes."""
    return _numeric_fingerprint(original) == _numeric_fingerprint(annotated)


def write_brief(b: dict, log_dir: Optional[Path] = None) -> dict:
    log_dir = log_dir or LOG_DIR      # resolved at call time, not import time
    log_dir.mkdir(parents=True, exist_ok=True)
    jp, mp = log_dir / f"{b['date']}_brief.json", log_dir / f"{b['date']}_brief.md"
    # N64: a re-run on a broken feed must not overwrite a healthy brief for the same date.
    if (b.get("data_health") or {}).get("failed") and jp.exists():
        try:
            prev = json.loads(jp.read_text())
        except Exception:
            prev = {}
        ph, exp = prev.get("data_health") or {}, (b.get("data_health") or {}).get("expected_session")
        # healthy = not failed AND (if we know the session) its prices actually reach it; a pre-N64
        # brief built on the prior day's bars is not protected
        if prev and not ph.get("failed") and not (exp and str(ph.get("last_bar") or "") < exp):
            rj = log_dir / f"{b['date']}_brief.rejected.json"
            rj.write_text(json.dumps(b, indent=2, default=str))
            return {"json": str(jp), "kept_existing": True, "rejected": str(rj),
                    "why": "this run's price feed failed; the earlier healthy brief for the date stands",
                    "cards": len(prev.get("cards") or [])}
    jp.write_text(json.dumps(b, indent=2, default=str))
    mp.write_text(render_md(b))
    # sidecar the workflow gate reads: proves a proper post-close capture,
    # so a midday manual test never blocks the real evening run (auto_log lesson)
    try:
        import market_time as mt
        et_hour = mt.now_et().hour
    except Exception:
        et_hour = datetime.now(timezone.utc).hour - 4
    (log_dir / f"{b['date']}_brief.meta.json").write_text(json.dumps({"et_hour": et_hour, "generated_at": b["generated_at"]}))
    hist = log_dir / "cards_history.csv"
    rows = [{"date": b["date"], "ticker": c["ticker"], "setup": c["setup"], "side": c["side"],
             "confluence": c["confluence"], "entry": c["entry"], "stop": c["stop"], "close": c["close"],
             "regime": b["regime"]["key"], "entry_permitted": c["entry_permitted"],
             "block_reason": c["entry_block_reason"]} for c in b["cards"]]
    if rows:
        df = pd.DataFrame(rows)
        if hist.exists():
            old = pd.read_csv(hist)
            df = pd.concat([old[~((old["date"] == b["date"]))], df], ignore_index=True)
        df.to_csv(hist, index=False)
    return {"json": str(jp), "md": str(mp), "cards": len(rows)}


# ── Selftest: synthetic prices, synthetic bridges, temp storage ────────────

def selftest() -> dict:
    import tempfile
    f = []
    tmp = tempfile.mkdtemp()
    os.environ["DATA_DIR"] = tmp
    global LOG_DIR
    LOG_DIR = Path(tmp) / "swing"
    import importlib, storage_backend; importlib.reload(storage_backend); importlib.reload(sj)
    sj.save_config(starting_equity=10_000.0)

    synth = {"XLE": swing_desk._synth("breakout", seed=2), "XOM": swing_desk._synth("breakout"),
             "CVX": swing_desk._synth("chop"), "NVDA": swing_desk._synth("parabolic"),
             "XLK": swing_desk._synth("chop", seed=4), "SPY": swing_desk._synth("chop", seed=5),
             "XLF": swing_desk._synth("reclaim"), "WFC": swing_desk._synth("reclaim", seed=3)}
    fetch = lambda tks, period="2y": {t: synth[t] for t in tks if t in synth}
    markets = {"available": True, "age_hours": 2.0, "regime": {"key": "goldilocks", "label": "Goldilocks", "drivers": ["test"]}}
    rotation = {"available": True, "sectors": [
        {"ticker": "XLE", "sector": "Energy", "quadrant": "Improving", "rotation_direction": "Strengthening", "accumulation_score": 60, "stealth_label": "Stealth"},
        {"ticker": "XLK", "sector": "Technology", "quadrant": "Lagging", "rotation_direction": "Weakening", "accumulation_score": -20},
        {"ticker": "XLF", "sector": "Financials", "quadrant": "Improving", "rotation_direction": "Strengthening", "accumulation_score": 40}],
        "constituents": {"XLE": ["XOM", "CVX"], "XLK": ["NVDA"], "XLF": ["WFC"]}}
    no_earn = lambda tks: {}
    no_macro = lambda d: []

    b = build_brief(fetch, (markets, rotation), date(2026, 9, 14), no_earn, no_macro)
    tick = {c["ticker"]: c for c in b["cards"]}
    if b["exposure"]["risk_pct"] != 1.0 or b["exposure"]["equity"] != 10_000:
        f.append(f"fresh journal: base risk 1.0%, equity 10k: {b['exposure']}")
    if "XOM" not in tick or tick["XOM"]["confluence"] != "3-of-3":
        f.append(f"XOM in an Improving+stealth sector on a volume breakout should be 3-of-3: {tick.get('XOM')}")
    if any(c["side"] == "short" for c in b["cards"]):
        f.append("long-only desk produced a short card")
    # v2: the live M0 card is permitted with a full ticket; the breakout is watch-only
    xlf = tick.get("XLF")
    if not xlf or not xlf["entry_permitted"] or not xlf["live"]:
        f.append(f"XLF M0 reclaim (Improving, SPY above 200d) must be a permitted live card: {xlf and xlf['entry_block_reason']}")
    else:
        t_ = xlf["ticket"]
        if not (t_["limit"] > t_["trigger"] and t_["disaster_stop"] < t_["closing_stop"] < t_["trigger"]):
            f.append(f"ticket levels out of order: {t_}")
        if t_["shares"] != xlf["shares"] or xlf["shares"] <= 0:
            f.append("ticket shares must equal the card's shares (> 0)")
        want = 1.0 * (1.0 if xlf["confluence"] == "3-of-3" else 0.5)
        if abs(xlf["risk_pct"] - want) > 1e-9:
            f.append(f"risk % must be base x confluence ({want}), got {xlf['risk_pct']}")
    if "XOM" in tick and (tick["XOM"]["entry_permitted"] or "watch only" not in (tick["XOM"]["entry_block_reason"] or "")):
        f.append("M2 Breakout failed the backtest: it must be shown watch-only, not permitted")
    md0 = render_md(b)
    if "Order ticket" not in md0 or "Market filter:" not in md0 or "Cards not permitted today" not in md0:
        f.append("render must show the order ticket, the market filter and the one-line held list")
    # market filter CLOSED: SPY below its 200-day
    synth_dn = dict(synth, SPY=swing_desk._synth("chop", seed=1))
    fetch_dn = lambda tks, period="2y": {t: synth_dn[t] for t in tks if t in synth_dn}
    bd = build_brief(fetch_dn, (markets, rotation), date(2026, 9, 14), no_earn, no_macro)
    if bd["market_filter"]["ok"] is not False or any(c["entry_permitted"] for c in bd["cards"]):
        f.append("SPY below its 200-day must block every new entry")
    if not any("market filter" in (c["entry_block_reason"] or "") for c in bd["cards"] if c["ticker"] == "XLF"):
        f.append("the XLF block reason must name the market filter")
    # v2.1 switch: live_stock_cards=False keeps ETF cards live, makes stock cards paper-only
    sj.save_config(live_stock_cards=False)
    bs = build_brief(fetch, (markets, rotation), date(2026, 9, 14), no_earn, no_macro)
    sj.save_config(live_stock_cards=True)
    tks = {c["ticker"]: c for c in bs["cards"]}
    if "XLF" in tks and not tks["XLF"]["entry_permitted"]:
        f.append(f"live_stock_cards=False must not block an ETF card: {tks['XLF']['entry_block_reason']}")
    stock_live = [c for c in bs["cards"] if not c["is_etf"] and c["live"]]
    if not stock_live:
        f.append("selftest needs a live stock M0 card (WFC reclaim) to test the switch")
    elif any(c["entry_permitted"] for c in stock_live) or "paper only" not in (stock_live[0]["entry_block_reason"] or ""):
        f.append("live_stock_cards=False must make stock cards paper-only")
    # sector cap (unit): two permitted cards in one sector with one already open -> only one more
    cs = [{"ticker": "A", "sector": "XLE", "entry_permitted": True, "entry_block_reason": None},
          {"ticker": "B", "sector": "XLE", "entry_permitted": True, "entry_block_reason": None},
          {"ticker": "C", "sector": "XLF", "entry_permitted": True, "entry_block_reason": None}]
    allocate_slots(cs, 4, ["XLE"], 2, 4)
    if [c["entry_permitted"] for c in cs] != [True, False, True] or "sector cap" not in (cs[1]["entry_block_reason"] or ""):
        f.append(f"sector cap of 2 not enforced: {[(c['ticker'], c['entry_permitted'], c['entry_block_reason']) for c in cs]}")
    if not any(a["ticker"] == "CVX" for a in b["avoid"]):
        f.append("CVX chop must be in avoid with a named reason")
    if any(c["shares"] > 0 and c["notional_pct"] and c["notional_pct"] > 30.5 for c in b["cards"]):
        f.append("concentration cap breached")
    # Sept 2026 regression: a trailing bar with NaN OHLC and Volume=0 (the
    # yfinance shape that blinded the desk from 09-14) must be cleaned away
    # and produce the same cards as clean data.
    def _nan_tail(d):
        extra = pd.DataFrame({c: [float("nan")] for c in d.columns}, index=[d.index[-1] + pd.Timedelta(days=1)])
        if "Volume" in extra.columns:
            extra["Volume"] = 0
        return pd.concat([d, extra])
    fetch_nan = lambda tks, period="2y": {t: _nan_tail(synth[t]) for t in tks if t in synth}
    bn = build_brief(fetch_nan, (markets, rotation), date(2026, 9, 14), no_earn, no_macro)
    if sorted((c["ticker"], c["setup"]) for c in bn["cards"]) != sorted((c["ticker"], c["setup"]) for c in b["cards"]):
        f.append(f"NaN-tail bar changed the cards: {[c['ticker'] for c in bn['cards']]} vs {[c['ticker'] for c in b['cards']]}")
    if not bn["data_health"]["nan_last_cleaned"] or bn["data_health"]["failed"]:
        f.append(f"NaN tail must be reported as cleaned, not failed: {bn['data_health']}")
    # half the tickers missing -> DATA FAILURE, never 'valid answer'
    half = {"XOM", "SPY"}
    fetch_half = lambda tks, period="2y": {t: synth[t] for t in tks if t in synth and t in half}
    bh = build_brief(fetch_half, (markets, rotation), date(2026, 9, 14), no_earn, no_macro)
    mdh = render_md(bh)
    if not bh["data_health"]["failed"] or not any("DATA FAILURE" in r for r in bh["refusals"]):
        f.append(f"missing prices must trigger DATA FAILURE: {bh['data_health']}")
    if any(c["entry_permitted"] for c in bh["cards"]) or "valid answer" in mdh:
        f.append("a data failure must block entries and must not render as 'valid answer'")
    # a name whose last bar is a day behind the rest is skipped, not scanned
    fetch_stale = lambda tks, period="2y": {t: (synth[t].iloc[:-1] if t == "CVX" else synth[t]) for t in tks if t in synth}
    bs = build_brief(fetch_stale, (markets, rotation), date(2026, 9, 14), no_earn, no_macro)
    if "CVX" not in bs["data_health"]["stale"] or not any(e["ticker"] == "CVX" and "stale" in e["error"] for e in bs["errors"]):
        f.append("stale-last-bar ticker must be named and skipped")
    # regime gate: growth_scare closes the long book
    b2 = build_brief(fetch, (dict(markets, regime={"key": "growth_scare", "label": "", "drivers": []}), rotation),
                     date(2026, 9, 14), no_earn, no_macro)
    if any(c["entry_permitted"] for c in b2["cards"]) or any(c["side"] == "short" for c in b2["cards"]):
        f.append("growth_scare: long-only desk must stand aside (no permitted entries, no shorts)")
    if not any("long-only" in r for r in b2["refusals"]):
        f.append("growth_scare refusal must say the long-only desk stands aside")
    if not any("long" in (w["reason"] or "").lower() and "closed" in (w["reason"] or "").lower() for w in b2["watch"]):
        f.append("refused long must be reported on the watch list with the regime named")
    # Fix 8: XLE Improving but accumulation negative -> watch ground; XOM's
    # breakout must be demoted to watch with the flow reason, not carded.
    rot_neg = dict(rotation, sectors=[dict(rotation["sectors"][0], accumulation_score=-35, stealth_label=None),
                                      rotation["sectors"][1]])
    bg = build_brief(fetch, (markets, rot_neg), date(2026, 9, 14), no_earn, no_macro)
    if any(c["ticker"] == "XOM" for c in bg["cards"]):
        f.append("XOM from an Improving sector with negative accumulation must not be a card")
    if not any(w["ticker"] == "XOM" and "flow does not confirm" in w["reason"] for w in bg["watch"]):
        f.append(f"XOM must be on watch with the flow reason: {[(w['ticker'], w['reason']) for w in bg['watch']]}")
    if not bg["hunting_grounds"]["long_watch"] or "Watch grounds" not in render_md(bg):
        f.append("watch grounds must be published and rendered")
    # XLE as a SHORT ground (Weakening, distribution): a long breakout in XOM is blocked
    rot_short = dict(rotation, sectors=[dict(rotation["sectors"][0], quadrant="Weakening", accumulation_score=-35,
                                             stealth_label=None), rotation["sectors"][1]])
    bsg = build_brief(fetch, (markets, rot_short), date(2026, 9, 14), no_earn, no_macro)
    if any(c["ticker"] == "XOM" and c["side"] == "long" for c in bsg["cards"]):
        f.append("long card from a short hunting ground must be demoted")
    pass
    # macro blackout blocks non-EP entries but keeps the card
    b3 = build_brief(fetch, (markets, rotation), date(2026, 9, 14), no_earn,
                     lambda d: [{"event": "FOMC", "days_away": 1, "blackout": True}])
    if any(c["entry_permitted"] for c in b3["cards"]):
        f.append("FOMC in 1d must block every non-EP entry")
    # slot cap: 4 max, and the 5th card is named as over-cap
    sj.save_config(max_positions=1)
    b4 = build_brief(fetch, (markets, rotation), date(2026, 9, 14), no_earn, no_macro)
    if sum(c["entry_permitted"] for c in b4["cards"]) > 1:
        f.append("slot cap not enforced")
    over = [c for c in b4["cards"] if "slot cap" in (c["entry_block_reason"] or "")]
    if not over or "higher-ranked" not in over[0]["entry_block_reason"]:
        f.append("over-cap cards must say the slots went to higher-ranked cards (N20 wording)")
    sj.save_config(max_positions=4)
    # N64: the feed drops the whole latest session -> no cards, and a healthy brief is never overwritten
    last_d = fetch(["SPY"])["SPY"].index[-1].date()
    bx = build_brief(fetch, (markets, rotation), date(2026, 9, 14), no_earn, no_macro,
                     expected=last_d + timedelta(days=1))
    if not bx["data_health"]["session_missing"] or not bx["data_health"]["failed"] \
            or any(c["entry_permitted"] for c in bx["cards"]) or not any("no bar for the" in r for r in bx["refusals"]):
        f.append(f"a feed one session behind must fail the scan and block every card: {bx['data_health']}")
    bok = build_brief(fetch, (markets, rotation), date(2026, 9, 14), no_earn, no_macro, expected=last_d)
    if bok["data_health"]["session_missing"] or bok["data_health"]["failed"]:
        f.append("a feed that reaches the expected session must pass")
    import tempfile as _tf
    _ld = Path(_tf.mkdtemp())
    _healthy_prev = dict(bok, data_health=dict(bok["data_health"], last_bar=str(last_d + timedelta(days=1))))
    write_brief(_healthy_prev, _ld)          # an earlier run tonight that did get the session's bar
    wr = write_brief(bx, _ld)
    kept = json.loads((_ld / f"{bok['date']}_brief.json").read_text())
    if not wr.get("kept_existing") or kept["data_health"]["failed"] or not (_ld / f"{bok['date']}_brief.rejected.json").exists():
        f.append("a failed re-run must not overwrite the healthy brief for the same date (kept + .rejected.json)")
    _ld2 = Path(_tf.mkdtemp())
    _stale_prev = bok                        # prices end at last_d, one session short of what bx expects
    write_brief(_stale_prev, _ld2)
    if write_brief(bx, _ld2).get("kept_existing"):
        f.append("a same-date brief whose prices stop before the expected session is not 'healthy' and may be replaced")
    wr2 = write_brief(bx, Path(_tf.mkdtemp()))
    if wr2.get("kept_existing"):
        f.append("with no healthy brief on disk, a failed brief is still written (it carries the refusal)")
    try:
        import market_time as _mt
        _n = datetime(2026, 11, 12, 21, 0, tzinfo=_mt.ET)
        if expected_session(_n) != date(2026, 11, 12):
            f.append("21:00 ET on a trading day must expect that day's bar")
        if expected_session(datetime(2026, 11, 12, 16, 10, tzinfo=_mt.ET)) != date(2026, 11, 11):
            f.append("10 minutes after the close, the previous session is what's expected")
        _late = datetime(2026, 11, 25, 0, 40, tzinfo=_mt.ET)
        if brief_date(expected_session(_late), _late, scheduled=True, exists=True) != date(2026, 11, 24):
            f.append("a scheduled run at 00:40 ET must file the brief under the 11-24 session")
        if brief_date(expected_session(_late), _late, scheduled=False, exists=False) != date(2026, 11, 24):
            f.append("a manual run at 00:40 ET with no 11-24 brief must fill that session")
        _m8 = datetime(2026, 11, 30, 8, 0, tzinfo=_mt.ET)
        if brief_date(expected_session(_m8), _m8, scheduled=False, exists=True) != date(2026, 11, 30):
            f.append("a manual run at 08:00 ET must not overwrite the previous session's brief")
        _eve = datetime(2026, 11, 24, 18, 45, tzinfo=_mt.ET)
        _sw = os.environ.get("SWING_SESSION")
        try:
            os.environ["SWING_SESSION"] = "2026-11-24"          # _late = Wed 11-25 00:40 ET, session 11-24
            if brief_date(expected_session(_late), _late, scheduled=False, exists=True) != date(2026, 11, 24):
                f.append("watchdog: a dispatch naming the evening's session files under it even if a brief exists")
            os.environ["SWING_SESSION"] = "2026-11-20"
            if brief_date(expected_session(_late), _late, scheduled=False, exists=True) != date(2026, 11, 25):
                f.append("watchdog: a dispatch naming another session is ignored")
        finally:
            if _sw is None:
                os.environ.pop("SWING_SESSION", None)
            else:
                os.environ["SWING_SESSION"] = _sw
        if brief_date(expected_session(_eve), _eve) != date(2026, 11, 24):
            f.append("a run at 18:45 ET must file the brief under today")
        _day = datetime(2026, 11, 25, 11, 0, tzinfo=_mt.ET)
        if brief_date(expected_session(_day), _day) != date(2026, 11, 25):
            f.append("a daytime (manual) run keeps today's date, so it never overwrites yesterday's brief")
        if expected_session(datetime(2026, 11, 14, 10, 0, tzinfo=_mt.ET)) != date(2026, 11, 13):
            f.append("a Saturday run expects Friday's bar")
    except ImportError:
        pass
    # build #3: loss-limit stand-downs (risk_policy §5) — unit
    D = date(2026, 11, 12)
    r0 = risk_state(D, 10_000.0, 10_000.0, [], [])
    if r0["monthly"]["active"] or r0["high_water"]["active"] or r0["equity_mtm"] != 10_000.0:
        f.append(f"fresh book: no stand-down, mtm 10k: {r0}")
    pos = [{"ticker": "AAA", "recommendation": "HOLD", "side": "long", "entry": 100.0, "current": 90.0, "shares": 100}]
    if risk_state(D, 10_000.0, 10_000.0, pos, [])["equity_mtm"] != 9_000.0:
        f.append("mtm must include open P&L (100 sh x -10 = -1000)")
    rm = risk_state(D, 10_000.0, 10_000.0, [{"ticker": "BBB", "recommendation": "NO DATA"}], [])
    if rm["missing_prices"] != ["BBB"]:
        f.append("a position with no price must be named, not guessed")
    h_m = [("2026-10-31", 10_000.0), ("2026-11-05", 8_950.0)]       # -10.5% intra-month, since recovered
    r1 = risk_state(D, 9_500.0, 10_000.0, [], h_m)
    if not r1["monthly"]["active"] or "MONTHLY STAND-DOWN" not in (r1["monthly"]["refusal"] or ""):
        f.append(f"-10.5% this month must stand down for the rest of the month even after recovering: {r1['monthly']}")
    if risk_state(date(2026, 12, 1), 9_500.0, 10_000.0, [], h_m + [("2026-11-12", 9_500.0)])["monthly"]["active"]:
        f.append("the monthly stand-down must lift on the 1st (new month, new base)")
    if not risk_state(D, 9_000.0, 10_000.0, [], [("2026-10-31", 10_000.0)])["monthly"]["active"]:
        f.append("exactly -10.0% is the limit and must stand down")
    if risk_state(D, 9_001.0, 10_000.0, [], [("2026-10-31", 10_000.0)])["monthly"]["active"]:
        f.append("-9.99% must not stand down")
    h_h = [("2026-09-01", 12_000.0), ("2026-10-15", 9_500.0), ("2026-10-31", 11_000.0)]   # -20.8% from 12k
    r2 = risk_state(D, 11_000.0, 10_000.0, [], h_h)
    if not r2["high_water"]["active"] or r2["high_water"]["tripped_on"] != "2026-10-15":
        f.append(f"-20.8% from the high-water mark must latch even after a recovery: {r2['high_water']}")
    if risk_state(D, 11_000.0, 10_000.0, [], h_h, restart_date="2026-10-20")["high_water"]["active"]:
        f.append("a journaled RESTART must re-base the high-water mark and lift the latch")
    if risk_state(D, 9_700.0, 10_000.0, [], [("2026-09-01", 12_000.0)])["high_water"]["active"]:
        f.append("-19.2% from peak must not latch")
    # integration: an active stand-down blocks every card and says why
    bm = build_brief(fetch, (markets, rotation), D, no_earn, no_macro, history=h_m)
    if any(c["entry_permitted"] for c in bm["cards"]) or not any("MONTHLY STAND-DOWN" in r for r in bm["refusals"]):
        f.append("monthly stand-down must block every new entry with a refusal")
    if not any("MONTHLY STAND-DOWN" in (c["entry_block_reason"] or "") for c in bm["cards"]):
        f.append("blocked cards must name the stand-down")
    if "STAND-DOWN (monthly)" not in render_md(bm) or "Loss limits:" not in render_md(b):
        f.append("render must show the loss-limit line")
    if not b.get("risk_state") or b["risk_state"]["monthly"]["active"]:
        f.append("the plain brief must carry a clear risk_state")
    # open position management + pending carry-over
    sj.record_take("chat", "XOM", 80.0, 30, 77.0, setup="M2 Breakout", side="long", planned_entry=80,
                   regime="goldilocks", confluence="3-of-3", trail="10 EMA", card_date="2026-09-14")
    out = write_brief(b)
    b5 = build_brief(fetch, (markets, rotation), date(2026, 9, 15), no_earn, no_macro)
    if not b5["open_positions"] or b5["open_positions"][0]["ticker"] != "XOM":
        f.append("open XOM must be managed")
    if b5["exposure"]["open_count"] != 1 or b5["exposure"]["slots_open"] != 3:
        f.append(f"slots must reflect the journal: {b5['exposure']}")
    xp = b5["open_positions"][0] if b5["open_positions"] else {}
    if xp.get("current") is not None and abs(b5["risk_state"]["unrealized"] - (xp["current"] - 80.0) * 30) > 0.05:
        f.append(f"risk_state must mark the open XOM to market: {b5['risk_state']['unrealized']}")
    if not any(p["ticker"] == "XLF" for p in b5["unconfirmed_from_prior"]):
        f.append("undecided XLF card from 09-14 must carry over as UNCONFIRMED")
    # validator: annotation may touch only LLM fields
    ann = json.loads(json.dumps(b5)); ann["question_of_the_day"] = "x"; ann["cards"][0]["why_note"] = "y"
    if not validate(b5, ann):
        f.append("validator rejected a legal annotation")
    ann["cards"][0]["stop"] = 1.0
    if validate(b5, ann):
        f.append("validator accepted a changed stop")
    md = render_md(b5)
    if "Regime:" not in md or "XOM" not in md:
        f.append("render missing regime line or open position")
    if not Path(out["json"]).exists() or not (LOG_DIR / "cards_history.csv").exists():
        f.append("brief files not written")
    # ── leaders wiring (2026-11-16) ─────────────────────────────────────────
    synth["LEAD1"] = swing_desk._synth("reclaim", seed=11)
    synth["QA"] = swing_desk._synth("reclaim", seed=12)
    def _lead(session):
        mk = lambda rank, tk, etf, tested=True: {
            "rank": rank, "ticker": tk, "sector": "Financials" if etf else "", "sector_etf": etf,
            "quadrant": "Improving" if etf else None, "close": 50.0, "rs": 99.0 - rank, "from_high_pct": -1.0,
            "tightness": 0.3, "tight": True, "setup": "Near pivot", "trigger": 51.0, "earnings": None,
            "earnings_48h": False, "note": "n", "tested_universe": tested}
        return {"ok": True, "session": session, "universe_n": 519, "priced_n": 519, "trend_n": 100, "leaders_n": 60,
                "ndx_extra_n": 16, "leaders": [mk(1, "LEAD1", "XLF"), mk(2, "WFC", "XLF"), mk(3, "QA", None, False)]}
    bl = build_brief(fetch, (markets, rotation), date(2026, 9, 15), no_earn, no_macro, leaders=_lead("2026-09-15"))
    ld = bl["leaders"]
    everything = {x["ticker"]: x for x in bl["cards"] + bl["watch"] + bl["avoid"]}
    if not ld["used"] or ld["added"] != ["LEAD1", "QA"] or len(ld["rows"]) != 3 or not all(r["scanned"] for r in ld["rows"]):
        f.append(f"leaders for the brief's session must be merged: {ld['used']} {ld['added']}")
    if "LEAD1" not in everything or "QA" not in everything or "LEAD1" not in bl["hunting_grounds"]["candidates"]:
        f.append("every leader must be scanned and accounted for (card, watch or not-a-setup)")
    lc = {c["ticker"]: c for c in bl["cards"]}
    if "LEAD1" in lc and (lc["LEAD1"]["leader_rank"] != 1 or lc["LEAD1"]["sector"] != "XLF" or lc["LEAD1"]["sector_quadrant"] != "Improving"):
        f.append(f"a leader card carries its rank and its sector ETF (for the sector cap): {lc['LEAD1']}")
    if "LEAD1" in lc and lc["LEAD1"]["is_etf"]:
        f.append("a leader is a stock, never an ETF (earnings checks and the stock split depend on it)")
    if "LEAD1" not in lc:
        f.append("fixture: LEAD1 (a reclaim in an Improving sector) should produce a card")
    if "WFC" in lc and lc["WFC"]["leader_rank"] != 2:
        f.append("a stock already on the scan list keeps its meta and gains its leader rank")
    if "QA" in lc and lc["QA"].get("tested_universe") is not False:
        f.append("a Nasdaq-only leader's card is marked outside the tested universe")
    in_xlf = [c for c in bl["cards"] if c["entry_permitted"] and c.get("sector") == "XLF"]
    if len(in_xlf) > 2:
        f.append(f"the sector cap must count leaders: {[c['ticker'] for c in in_xlf]} permitted in XLF")
    mdl = render_md(bl)
    if "## Leaders" not in mdl or "| 1 | **LEAD1** |" not in mdl or "**QA** †" not in mdl or "leader #" not in mdl:
        f.append("the brief must show the leaders table and tag leader cards")
    if not validate(bl, json.loads(json.dumps(bl))):
        f.append("a brief with leaders must round-trip the validator")
    bst = build_brief(fetch, (markets, rotation), date(2026, 9, 15), no_earn, no_macro, leaders=_lead("2026-09-14"))
    if bst["leaders"]["used"] or bst["leaders"]["added"] or "LEAD1" in bst["hunting_grounds"]["candidates"] or \
            not any(g.startswith("Leaders:") for g in bst["data_gaps"]) or any(r["scanned"] for r in bst["leaders"]["rows"]):
        f.append("a leader list from another session is shown but never scanned")
    if "not scanned" not in render_md(bst):
        f.append("the brief must say a stale leader list was not scanned")
    bno = build_brief(fetch, (markets, rotation), date(2026, 9, 15), no_earn, no_macro)
    if bno["leaders"]["available"] or "## Leaders" in render_md(bno) or "LEAD1" in bno["hunting_grounds"]["candidates"]:
        f.append("no leader list: nothing merged, no section")
    if [c["ticker"] for c in bno["cards"]] != [c["ticker"] for c in b5["cards"]]:
        f.append("without leaders the brief is unchanged")
    bem = build_brief(fetch, (markets, rotation), date(2026, 9, 15), no_earn, no_macro,
                      leaders={"ok": True, "session": "2026-09-15", "leaders": []})
    if not bem["leaders"]["available"] or bem["leaders"]["rows"] or "No stock passed" not in render_md(bem):
        f.append("an empty leader list is shown as a real reading")
    # N113 (2026-11-29, 23/5 trading): a daily bar for a session that has not opened is never read
    try:
        import market_time as _mt113
        if hasattr(_mt113, "future_bar_probe"):
            _r113 = _mt113.future_bar_probe(lambda: _default_fetch(["SPY", "QQQ"]))
            _v113 = next(iter(_r113.values())) if isinstance(_r113, dict) and _r113 else _r113
            _c113 = _v113["Close"] if hasattr(_v113, "columns") and "Close" in _v113.columns else _v113
            if hasattr(_c113, "columns"):
                _c113 = _c113.iloc[:, 0]
            if _c113 is None or not len(_c113) or str(_c113.dropna().index[-1])[:10] != "2026-12-07":
                f.append("N113: swing_agent._default_fetch must drop a bar for a session that has not opened")
    except ImportError:
        pass
    return {"ok": not f, "failures": f, "cards_day1": [(c["ticker"], c["setup"], c["confluence"], c["shares"]) for c in b["cards"]]}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true"); ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        print(json.dumps(selftest(), indent=2, default=str)); sys.exit(0)
    b = build_brief()
    if a.dry:
        print(render_md(b))
    else:
        print(json.dumps(write_brief(b), indent=2))
        print(render_md(b))
