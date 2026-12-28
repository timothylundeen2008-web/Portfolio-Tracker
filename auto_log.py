"""
auto_log.py  (v1 — August 2026)
───────────────────────────────
Runs the checklist automatically on a schedule, persists the results, and
writes a plain-language daily/weekly analysis.

WHAT IT DOES
────────────
    daily   Steps 0-9 of Checklist v4 Part 1. Captures the log line the
            checklist has always asked for by hand — HY OAS, VIX, DFII10,
            2s10s, DXY, short real rate, plus regime, score and gate states.
    weekly  Steps 1-10 of Part 2, plus drift vs target weights and the
            institutional-flow layer.

Both append to a CSV history AND write a dated markdown summary, because the
two serve different purposes: the CSV is what makes trends measurable over
months, the markdown is what you actually read.

DESIGN RULES
────────────
1. NEVER FABRICATE. Every field that cannot be fetched is recorded as null
   with the reason. A log full of nulls is honest and fixable; a log of
   silently-defaulted zeros is the failure this whole project exists to
   prevent.
2. NEVER TRADE. This produces observations, not orders. The checklist's
   daily action rule stands: only the HY crisis override, a stop execution,
   and the three mechanical options rules authorize a daily trade.
3. ET-KEYED. Rows are keyed by Eastern trading date via market_time, never
   by UTC date. A 22:30 UTC run is the same ET day in summer and the
   PREVIOUS ET day in winter.
4. IDEMPOTENT. Re-running for the same date overwrites that date's row
   rather than duplicating it, so a retried job is harmless.
5. SKIP NON-TRADING DAYS. Writing a "log" for a holiday manufactures a fake
   session and corrupts every rolling window computed from the history.

SCHEDULING — WHY 6:30 PM ET AND NOT 5:00 PM
───────────────────────────────────────────
One hour after the close is too early for the inputs this log depends on:

    Treasury H.15 (DGS10, DFII10)  released ~4:15pm ET, reaches FRED later
    FRED daily series               generally settled by early evening
    ICE BofA HY OAS via FRED        ~1 day lag regardless of run time
    ETF issuer shares files         typically posted 6-9pm ET

A 5:00pm run would routinely capture the PREVIOUS day's Treasury values while
stamping them with today's date — a silent off-by-one that would be nearly
invisible in the CSV and would corrupt every momentum calculation built on
it. 6:30pm ET (2.5 hours after close) clears all four sources with margin
while still landing the same evening.

Weekly at Sunday 6:00am ET is well chosen and unchanged: it falls after the
COT release (Friday 3:30pm ET) and before the week begins, which is exactly
what Checklist v4 Weekly Step 5 requires.
"""

from __future__ import annotations

import json
import os
import traceback
from datetime import datetime

import market_time as mt

# Macro/valuation flags (fed_bs_expanding, deficit, CAPE, top-20
# concentration) now come from macro_flags.py — ONE shared module, live where
# possible, dated manual fallbacks otherwise, with staleness warnings carried
# into every log. Sept 2026: these used to be hand-typed here, in app.py and
# in checklist_tab.py, and the regime's valuation guard was running on a CAPE
# 46+ days old without any log saying so.
import macro_flags

DAILY_CSV = "logs/daily_log.csv"
WEEKLY_CSV = "logs/weekly_log.csv"
SUMMARY_DIR = "logs/summaries"


# ── Safe accessors ───────────────────────────────────────────────────────────
def _get(obj, name, default=None):
    """Attribute-or-key accessor. full_assessment() returns dataclasses in
    some paths and dicts in others; this tolerates both."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _try(fn, label: str, errors: list):
    """Run fn, capture any failure as a recorded error rather than a crash.

    A logger that dies on one bad feed loses the whole session — including
    the fields that WERE available. Partial data with named gaps beats none.
    """
    try:
        return fn()
    except Exception as e:
        errors.append(f"{label}: {type(e).__name__}: {e}")
        return None


# ── Daily ────────────────────────────────────────────────────────────────────
def log_date():
    """The ET date a daily row is filed under. A late scheduled run that fired after midnight (the gate
    passes the session it belongs to in LOG_SESSION_DATE, 2026-11-25) captures the PREVIOUS session's
    close, so it must carry that session's date, not the next calendar day's."""
    from datetime import date as _date
    v = (os.environ.get("LOG_SESSION_DATE") or "").strip()
    try:
        d = _date.fromisoformat(v)
        if d <= mt.et_date() and (mt.et_date() - d).days <= 4:
            return d
    except ValueError:
        pass
    return mt.et_date()


def _minutes_since_session_close(et_day, status: dict):
    """Minutes since the close of the session the row is filed under (a late run's row belongs to the
    previous session; measuring against today's close would read like a pre-close capture)."""
    from datetime import datetime as _dtm
    if et_day == mt.et_date():
        return status["minutes_since_close"]
    try:
        close_dt = _dtm.combine(et_day, mt.close_time(et_day), tzinfo=mt.ET)
        return round((mt.now_et() - close_dt).total_seconds() / 60.0, 1)
    except Exception:
        return status.get("minutes_since_close")


def run_daily(fred_key: str = "", force: bool = False, write: bool = True) -> dict:
    """Execute Checklist v4 Part 1 and return the captured row."""
    status = mt.market_status()
    et_day = log_date()
    errors: list[str] = []

    if not force and not mt.is_trading_day(et_day):
        return {"skipped": True, "reason": f"{et_day} is not a trading day "
                                           f"({status['status']})",
                "et_date": et_day.isoformat()}

    row: dict = {
        "et_date": et_day.isoformat(),
        "run_utc": mt.now_utc().isoformat(timespec="seconds"),
        "run_et": mt.fmt_et(),
        "minutes_since_close": _minutes_since_session_close(et_day, status),
    }

    # Step 0 — coverage gate. Runs FIRST: every flow reading depends on it.
    def _coverage():
        # flow_integrity.py audits the ETF creations/redemptions store, which
        # only exists in the Money_Flow repo. Running this logger from
        # Portfolio-Tracker or the Repression repo, the module is correctly
        # absent — that used to surface as a raw ModuleNotFoundError in the
        # errors field, which read like a bug rather than an expected,
        # repo-specific gap. Distinguish the two explicitly so a future log
        # review doesn't chase a non-issue.
        try:
            import flow_integrity as fi
        except ImportError:
            return {"flow_status": "N/A",
                    "flow_detail": "flow_integrity not applicable in this "
                                   "repo (ETF flow data lives in Money_Flow "
                                   "only)."}
        rep = fi.full_report()
        return {"flow_status": rep["status"],
                "flow_detail": rep["shares_movement"]["detail"],
                "flow_missing_days": len(rep["continuity"].get("missing", []))}
    row.update(_try(_coverage, "Step 0 coverage", errors) or
               {"flow_status": "UNKNOWN"})

    # Steps 1-6 — the macro log line, plus regime.
    def _regime():
        import regime_classifier as rc
        from fred_client import fetch_fred
        flags = macro_flags.get_flags(fetch_fred=fetch_fred, api_key=fred_key)
        row["_macro_flags"] = flags
        row["macro_flags"] = " | ".join(macro_flags.summary_lines(flags)).replace("**", "")
        row["macro_flag_warnings"] = " || ".join(flags["warnings"])
        out = rc.full_assessment(fred_key, fetch_fred=fetch_fred,
                                 **macro_flags.classifier_kwargs(flags))
        sig, reg = out["signals"], out["regime"]
        sc, km = out["repression"], out["kmlm"]
        return {
            "regime": _get(reg, "key"),
            "regime_label": _get(reg, "label"),
            "short_real_rate": _get(sig, "short_real_rate"),
            "long_real_yield": _get(sig, "long_real_yield"),
            "long_real_mom_3m": _get(sig, "long_real_mom_3m"),
            "spread_2s10s": _get(sig, "spread_2s10s"),
            "hy_oas": _get(sig, "hy_oas"),
            "hy_oas_mom_2w": _get(sig, "hy_oas_mom_2w"),
            "breakeven_10y": _get(sig, "breakeven_10y"),
            "cpi_yoy": _get(sig, "cpi_yoy"),           # NSA, 12mo — feeds short_real_rate
            "cpi_3m_saar": _get(sig, "cpi_3m_saar"),    # SA, 3mo annualized — leading
            "cpi_mom_sa": _get(sig, "cpi_mom_sa"),      # SA, latest month
            "stock_bond_corr_60d": _get(sig, "stock_bond_corr_60d"),
            "repression_score": _get(sc, "score"),
            "repression_band": _get(sc, "band"),
            "top_weight": _get(sc, "top_weight_display"),
            "hollow": _get(sc, "hollow"),
            "kmlm_stance": _get(km, "stance"),
            "missing": ";".join(_get(sc, "missing", []) or []),
            "drivers": " | ".join(_get(reg, "drivers", []) or [])[:600],
        }
    row.update(_try(_regime, "Steps 1-6 regime", errors) or {})

    # Nov 2026 (fix_status N37/N44): 20-session momentum for credit and long
    # real yields, every trading day (it was weekly-only through cross_asset).
    # HY widening +30bp over 20 sessions reads WATCH even below 3.50%.
    def _momentum20():
        from fred_client import fetch_fred
        out = {}
        for col, sid in (("hy_oas_mom_20d", "BAMLH0A0HYM2"), ("long_real_mom_20d", "DFII10")):
            s = fetch_fred(sid, fred_key)
            s = s.dropna() if s is not None else None
            if s is not None and len(s) > 20:
                out[col] = round(float(s.iloc[-1] - s.iloc[-21]), 4)
                out[col + "_asof"] = str(s.index[-1].date())
        return out
    row.update(_try(_momentum20, "20-session momentum", errors) or {})

    # Step 2 — VIX. Separate so a VIX failure doesn't lose the regime block.
    def _vix():
        import yfinance as yf
        h = yf.Ticker("^VIX").history(period="5d")
        h = mt.clip_future_bars(h)        # 2026-11-29: no bar for a session that has not opened
        return {"vix": round(float(h["Close"].iloc[-1]), 2)} if not h.empty else {}
    row.update(_try(_vix, "Step 2 VIX", errors) or {})

    # Cross-asset divergence, daily (was weekly-only).
    row.update(_try(lambda: _xasset_fields(row), "Cross-asset", errors) or {})

    # Step 3 — gold gate (Level 4).
    def _gold():
        import regime_classifier as rc
        ok = rc._gold_trend_ok(rc._inline_fetch_prices)
        return {"gold_gate": "PASS" if ok else "FAIL"}
    row.update(_try(_gold, "Step 3 gold gate", errors) or {})

    # Broad market context — what the framework's own signals are silent
    # about. Kept separate from the regime block so a price-fetch failure
    # cannot lose the macro capture.
    def _context():
        import market_context as mc
        ctx = mc.snapshot()
        # Sept 2026: snapshot() names its own gaps (stale bar, missing
        # tickers) but they never reached the log's errors field, so a
        # Monday row repeating Friday's tape read as clean.
        errors.extend(f"Market context: {e}" for e in ctx.get("errors", []))
        spy = ctx.get("indices", {}).get("SPY", {})
        qqq = ctx.get("indices", {}).get("QQQ", {})
        return {"_ctx": ctx,
                "spy_1d": spy.get("d1"), "spy_1w": spy.get("d5"),
                "qqq_1d": qqq.get("d1"), "qqq_1w": qqq.get("d5"),
                "sector_dispersion_1w": ctx.get("sector_dispersion_1w"),
                "breadth_divergence_1w": ctx.get("breadth_divergence_1w")}
    row.update(_try(_context, "Market context", errors) or {})

    # Exception alerts. An EMPTY list is the normal, expected outcome — the
    # daily job is not meant to produce narrative, only to surface a
    # pre-committed threshold crossing. See market_context.alerts().
    def _alerts():
        import market_context as mc
        fired = mc.alerts(row.get("_ctx") or {}, row)
        return {"alerts_fired": len(fired),
                "alert_max_level": (fired[0]["level"] if fired else "NONE"),
                "alert_rules": ";".join(a["rule"] for a in fired),
                "_alerts": fired}
    row.update(_try(_alerts, "Alerts", errors) or {})

    row["errors"] = " || ".join(errors) if errors else ""
    row["error_count"] = len(errors)

    # Private keys (leading underscore) are for the summary writer only and
    # must not bloat the CSV history.
    _csv_row = {k: v for k, v in row.items() if not k.startswith("_")}
    if write:      # the weekly run reuses this capture but must not file a daily row for a non-session day
        _append_csv(DAILY_CSV, _csv_row, key="et_date")
        _write_summary(row, kind="daily")
    return row


def _xasset_fields(row: dict) -> dict:
    """The four-lane confirmation panel from the day's row (daily and weekly)."""
    import cross_asset as ca
    d = ca.divergence(
        hy_oas=row.get("hy_oas"), hy_mom_2w=row.get("hy_oas_mom_2w"),
        long_real=row.get("long_real_yield"),
        long_real_mom_3m=row.get("long_real_mom_3m"),
        breakeven=row.get("breakeven_10y"), vix=row.get("vix"),
        hy_mom_20d=row.get("hy_oas_mom_20d"),
        long_real_mom_20d=row.get("long_real_mom_20d"))
    lanes = d.get("lanes") or {}
    return {"xasset_majority": d.get("majority"),
            "xasset_agreement_pct": d.get("agreement_pct"),
            "xasset_dissenters": ",".join(d.get("dissenters", [])),
            "xasset_flag": (d.get("flag") or "")[:400],
            "xasset_credit": (lanes.get("credit") or {}).get("state"),
            "xasset_rates": (lanes.get("rates") or {}).get("state")}


# ── Weekly ───────────────────────────────────────────────────────────────────
MODEL_BOOK_CSV = os.path.join("data", "model_book.csv")


def _mix(w: dict) -> dict:
    return {"growth_complex": round(sum(float(w.get(t, 0)) for t in ("VGT", "QQQ", "SMH")), 1),
            "cash_like": round(sum(float(w.get(t, 0)) for t in ("SGOV", "USFR")), 1)}


def weekly_targets(regime: str | None, book_path: str = MODEL_BOOK_CSV, regime_fn=None) -> dict:
    """Step 9 targets (N107). With a model book: the last booked row's weights and engine state are the
    target; the regime book is context. Without one: the regime book, labelled a reference."""
    out = {}
    try:
        fn = regime_fn
        if fn is None:
            import regime_classifier as rc
            fn = lambda r: rc.target_weights(r, fetch_prices=rc._inline_fetch_prices)
        rw = {k: round(float(v), 1) for k, v in fn(regime or "transition_ambiguous").items()}
        m = _mix(rw)
        out.update(regime_targets_json=json.dumps(rw), regime_growth_complex_pct=m["growth_complex"],
                   regime_cash_like_pct=m["cash_like"])
    except Exception as e:                       # the reference is optional; never blocks the held book
        out["regime_targets_error"] = f"{type(e).__name__}: {e}"
    held = None
    if os.path.exists(book_path):
        try:
            import pandas as pd
            bk = pd.read_csv(book_path)
            if not len(bk) or "weights" not in bk:
                raise ValueError("no booked rows" if len(bk) == 0 else "no 'weights' column")
            last = bk.iloc[-1]
            _s = lambda v: "" if pd.isna(v) else str(v).strip()
            held = ({k: round(float(v), 1) for k, v in json.loads(last["weights"]).items() if float(v) > 0.05},
                    _s(last.get("date", ""))[:10] or "n/a", _s(last.get("engine", "")) or "n/a")
        except Exception as e:
            out["targets_error"] = f"model book unreadable: {type(e).__name__}: {str(e)[:160]}"
            out["targets_source"] = "model book UNREADABLE (no target this week; see errors)"
    if held:
        w, d, eng = held
        m = _mix(w)
        out.update(targets_json=json.dumps(w), growth_complex_pct=m["growth_complex"],
                   cash_like_pct=m["cash_like"],
                   targets_source=f"model book (held, engine {eng}, booked {d})")
    elif "regime_targets_json" in out and "targets_error" not in out:
        out.update(targets_json=out["regime_targets_json"],
                   growth_complex_pct=out["regime_growth_complex_pct"],
                   cash_like_pct=out["regime_cash_like_pct"],
                   targets_source="regime book (reference: this repo keeps no model book)")
    return out


def run_weekly(fred_key: str = "") -> dict:
    """Execute Checklist v4 Part 2. Includes everything daily captures, plus
    drift, correlation, and the institutional-flow layer."""
    errors: list[str] = []
    row = run_daily(fred_key, force=True, write=False)   # 2026-11-29: no phantom Sunday daily row
    if row.get("skipped"):
        row = {"et_date": mt.et_date().isoformat()}
    row["run_et"] = mt.fmt_et()
    row["week_of"] = mt.et_date().isoformat()

    # Step 9 — drift vs targets. N107 (2026-11-29): the target is the book the model portfolio HOLDS (the
    # O11 engine's book, last booked row of data/model_book.csv). The regime's own book is kept as
    # context only (trial 51: the classifier no longer sets holdings). A repo without a model book
    # (Markets) reports the regime book, labelled as a reference.
    def _targets():
        t = weekly_targets(row.get("regime"))
        if t.get("targets_error"):
            errors.append(f"Step 9 targets: {t['targets_error']}")
        return t
    row.update(_try(_targets, "Step 9 targets", errors) or {})

    # Cross-asset: computed in run_daily() above (Nov 2026); the weekly row
    # inherits it from that call.

    # Step 5 — institutional flow. Gated on integrity, not just coverage.
    def _flow():
        try:                                   # N85 (2026-11-22): same guard as Step 0 — absent here by design
            import flow_integrity as fi
        except ImportError:
            return {"flow_readable": False,
                    "flow_note": "N/A: flow_integrity lives in Money_Flow only"}
        rep = fi.full_report()
        if rep["status"] != "OK":
            return {"flow_readable": False,
                    "flow_note": f"{rep['status']}: {rep['headline']}"}
        return {"flow_readable": True, "flow_note": "integrity checks passed"}
    row.update(_try(_flow, "Step 5 flow", errors) or {})

    row["errors"] = " || ".join(errors) if errors else row.get("errors", "")
    row["error_count"] = len(errors)

    _append_csv(WEEKLY_CSV, row, key="week_of")
    _write_summary(row, kind="weekly")
    return row


# ── Persistence ──────────────────────────────────────────────────────────────
def _append_csv(path: str, row: dict, key: str):
    """Append idempotently — re-running a date replaces that row."""
    import pandas as pd
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    new = pd.DataFrame([row])
    if os.path.exists(path):
        try:
            hist = pd.read_csv(path)
            if key in hist.columns:
                hist = hist[hist[key] != row.get(key)]
            new = pd.concat([hist, new], ignore_index=True)
        except Exception as e:
            print(f"[auto_log] could not merge {path}: {e}")
    if key in new.columns:
        new = new.sort_values(key)
    new.to_csv(path, index=False)
    print(f"[auto_log] wrote {path} ({len(new)} rows)")


def _fmt(v, suffix="%", dp=2):
    return "n/a" if v is None or v == "" else f"{float(v):+.{dp}f}{suffix}"


def _write_summary(row: dict, kind: str):
    """
    Write the human-readable analysis alongside the CSV row, plus a small
    JSON sidecar recording WHEN this run actually happened.

    Why the sidecar exists: the scheduled workflow's gate step decides
    whether to run again by checking "does today's report already exist" —
    but a bare file-existence check can't tell a proper 6:30pm end-of-day
    capture apart from an ad-hoc manual test run at, say, 12:35pm testing an
    unrelated code fix. On 2026-08-13 exactly that happened: a mid-day
    manual verification run wrote a report, the gate saw it and concluded
    "already done today," and the REAL 6:30pm scheduled run silently stood
    down for the rest of the day -- with no crash, no error, just nothing.
    The sidecar's et_hour lets the gate distinguish "a report exists" from
    "a report exists from within the proper window," so an early manual test
    can no longer suppress the evening capture.
    """
    os.makedirs(SUMMARY_DIR, exist_ok=True)
    d = row.get("et_date", mt.et_date().isoformat())
    path = os.path.join(SUMMARY_DIR, f"{d}_{kind}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(build_summary(row, kind))
    print(f"[auto_log] wrote {path}")

    meta_path = os.path.join(SUMMARY_DIR, f"{d}_{kind}.meta.json")
    now = mt.now_et()
    meta = {"et_date": d, "et_hour": now.hour, "run_et": mt.fmt_et(now),
            "generated_at": mt.now_utc().isoformat(timespec="seconds")}
    # N137 (2026-12-07): a daily row captured on a stale price bar (Yahoo blanks the session's close from
    # about 20:00 ET until early morning; the cleaner drops the blank row) is filed and flagged, and the
    # sidecar says so, so the gate and the watchdog let a later run replace it.
    if kind == "daily" and (row.get("_ctx") or {}).get("stale_bar"):
        meta["stale_prices"] = True
        meta["last_bar"] = (row.get("_ctx") or {}).get("last_bar")
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f)
    print(f"[auto_log] wrote {meta_path}")


def build_summary(row: dict, kind: str = "daily") -> str:
    """
    Compose the analysis. Interpretation is rule-based and states its own
    caveats — it never asserts more confidence than the data supports.
    """
    L = []
    L.append(f"# {kind.title()} market log — {row.get('et_date','?')}")
    L.append("")
    L.append(f"*Generated {row.get('run_et','?')} · automated; observations "
             f"only, not trade instructions.*")
    L.append("")

    if row.get("skipped"):
        L.append(f"**Skipped:** {row.get('reason')}")
        return "\n".join(L)

    # Regime
    L.append("## Regime (Level 1)")
    reg, band = row.get("regime"), row.get("repression_band")
    score, tw = row.get("repression_score"), row.get("top_weight")
    hollow = row.get("hollow")
    L.append(f"- **Regime:** `{reg}` — {row.get('regime_label','')}")
    L.append(f"- **Score:** {score}/10 ({band}) · top-weight {tw}"
             + (" · **HOLLOW**" if hollow else ""))
    if hollow:
        L.append("  - A hollow score means every point comes from second-tier "
                 "components while both primary real-yield gauges are off. "
                 "Treat the band as an upper bound on the repression read.")
    if row.get("missing"):
        L.append(f"- ⚠ **Missing inputs:** {row['missing']} — this is an "
                 f"INCOMPLETE score, not necessarily a low one.")
    # Sept 2026: the hand-set inputs the classifier can't fetch itself, with
    # their source and age, so a stale guard input is visible in the log.
    flags = row.get("_macro_flags")
    if flags:
        L.append("- **Regime inputs (macro_flags):**")
        for line in macro_flags.summary_lines(flags):
            L.append(f"  - {line}")
        for w in flags.get("warnings", []):
            L.append(f"  - ⚠ {w}")
    L.append("")

    # The log line
    L.append("## Daily log line")
    L.append("")
    L.append("| Metric | Value |")
    L.append("|---|---|")
    L.append(f"| Short real policy rate | {_fmt(row.get('short_real_rate'))} |")
    L.append(f"| DFII10 (long real) | {_fmt(row.get('long_real_yield'))} |")
    L.append(f"| DFII10 3m momentum | {_fmt(row.get('long_real_mom_3m'),'',3)} |")
    L.append(f"| 2s10s | {_fmt(row.get('spread_2s10s'))} |")
    L.append(f"| HY OAS | {_fmt(row.get('hy_oas'))} |")
    L.append(f"| VIX | {row.get('vix','n/a')} |")
    L.append(f"| CPI YoY (NSA) | {_fmt(row.get('cpi_yoy'))} |")
    L.append(f"| CPI 3M SAAR | {_fmt(row.get('cpi_3m_saar'))} |")
    L.append(f"| CPI MoM (SA) | {_fmt(row.get('cpi_mom_sa'), dp=2)} |")
    L.append(f"| Stock/bond 60d corr | {_fmt(row.get('stock_bond_corr_60d'),'',2)} |")
    L.append(f"| Gold gate | {row.get('gold_gate','n/a')} |")
    L.append(f"| KMLM stance | {row.get('kmlm_stance','n/a')} |")
    L.append("")

    # Daily = EXCEPTION report. Weekly = full narrative. This split is
    # deliberate: Checklist v4 makes daily observation and weekly decision,
    # and a daily essay manufactures significance on days that contain none.
    if kind == "daily":
        try:
            import market_context as mc
            L.append(mc.alert_block(row.get("_alerts") or []))
        except Exception:
            pass
    else:
        try:
            import market_context as mc
            if row.get("_ctx"):
                L.append(mc.context_block(row["_ctx"]))
        except Exception:
            pass

    # Rule-based interpretation
    L.append("## Interpretation")
    notes = []

    srr = row.get("short_real_rate")
    if srr is not None and srr != "":
        srr = float(srr)
        if abs(srr) < 0.25:
            notes.append(f"Short real rate {srr:+.2f}% is INSIDE the ±0.25% "
                         f"band — the primary gauge is silent, so no "
                         f"sign-dependent regime can be confirmed. Express "
                         f"neither the repression nor the reflation trade.")
        elif srr < 0:
            notes.append(f"Short real rate {srr:+.2f}% is decisively negative "
                         f"— the front-end repression channel is OPEN.")
        else:
            notes.append(f"Short real rate {srr:+.2f}% is decisively positive "
                         f"— savers are paid; the repression gauge is OFF.")

    hy = row.get("hy_oas")
    if hy not in (None, ""):
        hy = float(hy)
        if hy > 5.0:
            notes.append(f"🔴 **HY OAS {hy:.2f}% is beyond the 5.00% crisis "
                         f"line.** This is the one signal authorizing a "
                         f"same-day de-risk under the daily action rule.")
        elif hy > 3.5:
            try:
                from market_context import _credit_words
                _dir = _credit_words(row.get("hy_oas_mom_2w"), row.get("hy_oas_mom_20d"))
            except Exception:
                _dir = "elevated."
            notes.append(f"⚠ HY OAS {hy:.2f}% is above the 3.50% line — {_dir}")
        else:
            notes.append(f"HY OAS {hy:.2f}% is below 3.50%. Read this as "
                         f"late-cycle risk COMPRESSION, not safety — it "
                         f"leaves little room to tighten and much to widen.")
        m20 = row.get("hy_oas_mom_20d")
        if m20 not in (None, "") and float(m20) == float(m20):
            m20 = float(m20)
            notes.append((f"⚠ Credit WATCH: HY widened {m20 * 100:+.0f}bp over 20 sessions "
                          f"(line +30bp) — sustained widening from a tight level."
                          if m20 >= 0.30 else
                          f"HY 20-session change {m20 * 100:+.0f}bp (WATCH at +30bp)."))

    vix = row.get("vix")
    if vix not in (None, ""):
        vix = float(vix)
        if vix >= 35:
            notes.append(f"VIX {vix:.1f} ≥ 35 — trend-whipsaw zone. PAUSE "
                         f"KMLM adds; do not sell the hedge mid-crisis.")
        elif vix >= 30:
            notes.append(f"VIX {vix:.1f} ≥ 30 — de-risk equities.")
        elif vix < 20:
            notes.append(f"VIX {vix:.1f} — derivatives are not pricing stress, "
                         f"which also makes convexity comparatively cheap.")

    lr = row.get("long_real_yield")
    if lr not in (None, ""):
        lr = float(lr)
        if lr > 2.5:
            notes.append(f"DFII10 {lr:.2f}% is above 2.50% — long-duration "
                         f"equity multiples historically cannot ignore this.")

    if row.get("kmlm_stance") == "INCREASE KMLM":
        notes.append("KMLM signal reads INCREASE — the stock/bond hedge is "
                     "impaired. Fund from SGOV first, then growth; never from "
                     "metals or energy.")

    if row.get("flow_status") and row["flow_status"] != "OK":
        notes.append(f"🔴 **Flow layer {row['flow_status']}** — "
                     f"{row.get('flow_detail','')[:200]} Institutional flow "
                     f"panels are NOT readable; lead with COT and breadth.")

    if row.get("error_count"):
        notes.append(f"⚠ {row['error_count']} data error(s) this run — the "
                     f"log is partial. See the errors column.")

    for n in notes:
        L.append(f"- {n}")
    L.append("")

    if row.get("xasset_majority"):
        _ag = row.get("xasset_agreement_pct")
        try:
            _maj = float(_ag) > 50
        except (TypeError, ValueError):
            _maj = False
        L.append(f"- **Cross-asset:** " + (f"majority {row['xasset_majority']}, " if _maj else "no majority, ")
                 + f"agreement {_ag}%"
                 + (f", dissenting: {row['xasset_dissenters']}"
                    if row.get("xasset_dissenters") else "")
                 + (f" · credit {row['xasset_credit']}" if row.get("xasset_credit") else ""))
        if row.get("xasset_flag"):
            L.append(f"  - {row['xasset_flag']}")
        L.append("")

    if kind == "weekly":
        L.append("## Weekly additions")
        _src = row.get("targets_source") or "regime book"
        L.append(f"- **Target — {_src}:** growth complex "
                 f"{row.get('growth_complex_pct','n/a')}% · "
                 f"**cash-like:** {row.get('cash_like_pct','n/a')}%")
        if str(_src).startswith("model book") and row.get("regime_targets_json"):
            L.append(f"- *Regime book (context only, not held; the O11 engine sets holdings):* growth "
                     f"complex {row.get('regime_growth_complex_pct','n/a')}% · cash-like "
                     f"{row.get('regime_cash_like_pct','n/a')}%")
        L.append(f"- **Flow layer readable:** {row.get('flow_readable')} — "
                 f"{row.get('flow_note','')}")
        L.append("")
        L.append("**Manual steps this log cannot perform:** verify stops and "
                 "portfolio heat (Step 8), write each position's invalidation "
                 "sentence, compare live weights against the target above "
                 "(Step 9; the model book's held weights where this repo keeps one), "
                 "and run the stress tab (Step 10).")
        L.append("")

    L.append("---")
    L.append("")
    L.append("**Daily action rule:** the only trades authorized are the HY "
             "crisis override, a stop execution, and the three mechanical "
             "options rules. Everything else waits for the weekly review.")
    return "\n".join(L)


def selftest() -> dict:
    """Offline checks of the filing logic (2026-11-29): the weekly run files no daily row or report; a
    late run files under its session (LOG_SESSION_DATE) with minutes counted from that session's close;
    the VIX read drops a bar for a session not yet opened. Data steps are stubbed (no network)."""
    import tempfile
    from datetime import datetime as _dt
    fails, cwd = [], os.getcwd()
    saved = {k: os.environ.get(k) for k in ("LOG_SESSION_DATE",)}
    g = globals()
    orig_try, orig_now, orig_date = g["_try"], mt.now_et, mt.et_date
    d = tempfile.mkdtemp()
    try:
        os.chdir(d)
        g["_try"] = lambda fn, label, errors: None

        def at(t):
            mt.now_et = lambda *a, **k: t
            mt.et_date = lambda *a, **k: t.date()
        at(_dt(2026, 11, 29, 6, 5, tzinfo=mt.ET))                       # Sunday weekly
        os.environ.pop("LOG_SESSION_DATE", None)
        run_weekly("")
        files = os.listdir("logs") + os.listdir("logs/summaries")
        if os.path.exists(DAILY_CSV) or any(x.endswith("_daily.md") for x in files):
            fails.append(f"the weekly run must not file a daily row or report: {sorted(files)}")
        if not os.path.exists(WEEKLY_CSV):
            fails.append("the weekly row is missing")
        at(_dt(2026, 11, 24, 1, 13, tzinfo=mt.ET))                      # Tue 01:13, for Monday's session
        os.environ["LOG_SESSION_DATE"] = "2026-11-23"
        run_daily("")
        import pandas as _pd
        lg = _pd.read_csv(DAILY_CSV) if os.path.exists(DAILY_CSV) else _pd.DataFrame()
        meta_p = os.path.join(SUMMARY_DIR, "2026-11-23_daily.meta.json")
        meta = json.load(open(meta_p)) if os.path.exists(meta_p) else {}
        if list(lg.get("et_date", [])) != ["2026-11-23"] or not meta.get("generated_at"):
            fails.append(f"a late run must file under its session with generated_at: {list(lg.get('et_date', []))} {meta}")
        elif not (540 <= float(lg["minutes_since_close"].iloc[-1]) <= 560):
            fails.append(f"minutes_since_close must count from the session's close: {lg['minutes_since_close'].iloc[-1]}")
        if meta.get("stale_prices"):
            fails.append("N137: a row with no stale price bar must not be flagged stale_prices")
        # N137: a row captured on a stale bar says so in its sidecar
        _write_summary({"et_date": "2026-11-23", "_ctx": {"stale_bar": True, "last_bar": "2026-11-21"}}, kind="daily")
        meta = json.load(open(meta_p))
        if not meta.get("stale_prices") or meta.get("last_bar") != "2026-11-21" or not meta.get("generated_at"):
            fails.append(f"N137: a row captured on a stale price bar is flagged in its sidecar: {meta}")
        _write_summary({"et_date": "2026-11-23", "_ctx": {"stale_bar": False}}, kind="daily")
        if json.load(open(meta_p)).get("stale_prices"):
            fails.append("N137: a re-run on fresh prices clears the flag")
        os.environ["LOG_SESSION_DATE"] = "2026-10-01"
        if log_date() != mt.et_date():
            fails.append("a stale LOG_SESSION_DATE must be ignored")
        # VIX: a bar for a session not yet opened is dropped (23/5 trading from 2026-12-06)
        got = {}
        g["_try"] = lambda fn, label, errors: got.setdefault(label, fn()) if label == "Step 2 VIX" else None
        mt.now_et, mt.et_date = orig_now, orig_date
        os.environ.pop("LOG_SESSION_DATE", None)
        mt.future_bar_probe(lambda: run_daily("", force=True, write=False))
        if (got.get("Step 2 VIX") or {}).get("vix") != 12.0:
            fails.append(f"VIX must be the last opened session's close (12.0): {got.get('Step 2 VIX')}")
        # N107: the weekly target is the book the model portfolio HOLDS; the regime book is context
        import pandas as _pd7
        _bp = os.path.join(d, "mb.csv")
        _pd7.DataFrame([{"date": "2026-11-27", "engine": "DEF",
                         "weights": json.dumps({"SGOV": 60.0, "GLD": 20.0, "TLT": 20.0})}]).to_csv(_bp, index=False)
        _rf = lambda r: {"VGT": 10.0, "QQQ": 4.0, "SMH": 3.0, "SGOV": 25.0, "USFR": 4.0}
        t1 = weekly_targets("credit_stress", _bp, _rf)
        if (t1.get("growth_complex_pct"), t1.get("cash_like_pct")) != (0.0, 60.0) \
                or not str(t1.get("targets_source", "")).startswith("model book (held, engine DEF") \
                or t1.get("regime_growth_complex_pct") != 17.0:
            fails.append(f"N107: with a model book the target is the held book, the regime book context: {t1}")
        t2 = weekly_targets("credit_stress", os.path.join(d, "missing.csv"), _rf)
        if t2.get("growth_complex_pct") != 17.0 or "reference" not in str(t2.get("targets_source", "")):
            fails.append(f"N107: without a model book the regime book is labelled a reference: {t2}")
        _wk = {"et_date": "2026-11-29", "week_of": "2026-11-29", **t1}
        _write_summary(_wk, kind="weekly")
        _md = open(os.path.join(SUMMARY_DIR, "2026-11-29_weekly.md")).read()
        if "Target — model book (held, engine DEF" not in _md or "context only, not held" not in _md:
            fails.append("N107: the weekly report must show the held book as the target and the regime book as context")
        # N107 review: a model book that exists but will not parse is an error, never 'no model book'
        for _bad in ([{"date": "2026-11-27", "engine": "BAL", "weights": json.dumps({"SGOV": 50.0})},
                      {"date": "2026-11-28", "engine": float("nan"), "weights": float("nan")}], []):
            _pd7.DataFrame(_bad, columns=["date", "engine", "weights"]).to_csv(_bp, index=False)
            t3 = weekly_targets("credit_stress", _bp, _rf)
            if not t3.get("targets_error") or "UNREADABLE" not in str(t3.get("targets_source")) \
                    or "targets_json" in t3 or t3.get("regime_growth_complex_pct") != 17.0:
                fails.append(f"N107: an unreadable model book must be flagged, with no target substituted: {t3}")
        _pd7.DataFrame([{"date": "2026-11-27", "engine": float("nan"),
                         "weights": json.dumps({"SGOV": 60.0})}]).to_csv(_bp, index=False)
        if "engine n/a" not in str(weekly_targets("x", _bp, _rf).get("targets_source")):
            fails.append("N107: a blank engine reads 'n/a', never 'nan'")
    finally:
        g["_try"] = orig_try
        mt.now_et, mt.et_date = orig_now, orig_date
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        os.chdir(cwd)
    return {"ok": not fails, "failures": fails}


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        _r = selftest()
        print(json.dumps(_r, indent=2))
        sys.exit(0 if _r["ok"] else 1)
    key = os.environ.get("FRED_API_KEY", "")
    mode = sys.argv[1] if len(sys.argv) > 1 else "daily"

    # LOG_FORCE lets a manual workflow_dispatch (which the YAML gate already
    # decided SHOULD run regardless of day) reach this script and override the
    # internal trading-day check too. Without it, `python auto_log.py daily` on
    # a weekend returns {"skipped": True} having written NOTHING — which then
    # makes the workflow's commit step fail on a logs/ directory that was never
    # created. run_weekly() already forces internally, so only daily was
    # affected. A scheduled cron never sets this, so weekend/holiday skipping
    # is unchanged in production.
    force = os.environ.get("LOG_FORCE", "").strip().lower() in ("1", "true", "yes")

    result = run_weekly(key) if mode == "weekly" else run_daily(key, force=force)
    print(json.dumps({k: v for k, v in result.items()
                      if k not in ("targets_json", "regime_targets_json", "drivers")},
                     indent=2, default=str))
