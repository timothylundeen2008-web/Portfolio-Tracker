"""
log_viewer.py  (v1 — August 2026)
─────────────────────────────────
The REVIEW surface for auto_log.py's output.

WHY THIS EXISTS
───────────────
auto_log.py captures and writes; it had no reader. The reports landed in
three places, none of which is where you actually look:

    logs/summaries/YYYY-MM-DD_daily.md   in the repo
    logs/daily_log.csv                    machine-readable history
    the Actions run page                  buried, and only for that one run

Archival is not review. This module renders the same reports inside the
dashboard, so the daily/weekly read happens where every other signal already
lives.

THE STALENESS PROBLEM, AND WHY IT READS FROM GITHUB FIRST
─────────────────────────────────────────────────────────
Streamlit Community Cloud serves a checkout of the repo taken at deploy time.
GitHub Actions commits new logs AFTER that checkout, so a running app can be
hours or days behind — and would silently render an old report as though it
were today's. That is the same class of failure as a stale timestamp or a
frozen catalyst: plausible, wrong, and invisible.

So the read order is deliberately GITHUB FIRST, local second:

    1. GitHub Contents API  — always current, needs GITHUB_TOKEN/GITHUB_REPO
    2. local filesystem     — the deploy-time checkout, possibly stale
    3. nothing              — say so loudly

Whichever source answers, the UI states WHICH one and how old the report is.
A report with no provenance is a report you cannot trust.
"""

from __future__ import annotations

import os
import re
from datetime import datetime

LOG_DIR = "logs"
SUMMARY_DIR = "logs/summaries"
DAILY_CSV = "logs/daily_log.csv"
WEEKLY_CSV = "logs/weekly_log.csv"

SRC_GITHUB = "GitHub (current)"
SRC_LOCAL = "local checkout (may be stale)"
SRC_NONE = "unavailable"


# ── Sourcing ─────────────────────────────────────────────────────────────────
def _gh_list(path: str) -> list[str] | None:
    """Filenames in a repo directory via the Contents API. None if unavailable."""
    try:
        import requests
        import storage_backend as sb
        token, repo = sb._cfg("GITHUB_TOKEN"), sb._cfg("GITHUB_REPO")
        branch = sb._cfg("GITHUB_BRANCH", "main")
        if not token or not repo:
            return None
        r = requests.get(
            f"https://api.github.com/repos/{repo}/contents/{path}",
            headers=sb._gh_headers(token), params={"ref": branch}, timeout=20)
        if r.status_code == 404:
            return []
        r.raise_for_status()
        return [i["name"] for i in r.json() if i.get("type") == "file"]
    except Exception as e:
        print(f"[log_viewer] github list failed: {e}")
        return None


def _gh_read(path: str) -> str | None:
    try:
        import storage_backend as sb
        content, _ = sb._gh_get(path)
        return content
    except Exception as e:
        print(f"[log_viewer] github read failed: {e}")
        return None


def list_reports() -> tuple[list[str], str]:
    """(filenames, source). GitHub first so a stale checkout can't masquerade."""
    names = _gh_list(SUMMARY_DIR)
    if names is not None and names:
        return sorted(names, reverse=True), SRC_GITHUB
    if os.path.isdir(SUMMARY_DIR):
        local = sorted(os.listdir(SUMMARY_DIR), reverse=True)
        if local:
            return [n for n in local if n.endswith(".md")], SRC_LOCAL
    return [], SRC_NONE


def read_report(filename: str) -> tuple[str | None, str]:
    path = f"{SUMMARY_DIR}/{filename}"
    txt = _gh_read(path)
    if txt:
        return txt, SRC_GITHUB
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return f.read(), SRC_LOCAL
    except Exception as e:
        print(f"[log_viewer] local read failed: {e}")
    return None, SRC_NONE


def _sessions_only(df, kind: str):
    """Daily history without non-session rows (old weekly runs filed Sunday "daily" rows)."""
    if kind != "daily":
        return df
    try:
        import market_time as mt
        return mt.drop_non_sessions(df)
    except ImportError:
        return df


def _session_report(name: str) -> bool:
    """A *_daily.md report dated a non-session day (an old weekly run's) is never listed."""
    if not name.endswith("_daily.md"):
        return True
    try:
        import market_time as mt
        return mt.is_session_date(name)
    except ImportError:
        return True


def visible_reports(reports: list) -> list:
    """The report list as shown: *_daily.md reports dated non-session days are left out."""
    return [r for r in reports if _session_report(r)]


def read_history(kind: str = "daily"):
    """The CSV history as a DataFrame. None when unavailable."""
    import io
    import pandas as pd
    path = DAILY_CSV if kind == "daily" else WEEKLY_CSV
    txt = _gh_read(path)
    if txt:
        try:
            return _sessions_only(pd.read_csv(io.StringIO(txt)), kind), SRC_GITHUB
        except Exception:
            pass
    try:
        if os.path.exists(path):
            return _sessions_only(pd.read_csv(path), kind), SRC_LOCAL
    except Exception as e:
        print(f"[log_viewer] history read failed: {e}")
    return None, SRC_NONE


def _age_days(filename: str) -> int | None:
    m = re.match(r"(\d{4}-\d{2}-\d{2})", filename)
    if not m:
        return None
    try:
        import market_time as mt
        today = mt.et_date()
    except Exception:
        today = datetime.now().date()
    return (today - datetime.strptime(m.group(1), "%Y-%m-%d").date()).days


def _sessions_missing(filename: str, now=None) -> int | None:
    """Trading sessions completed after the report's date with no report (2026-11-29). Counts
    sessions, not calendar days: a holiday Monday or Christmas no longer reads as a stopped job,
    now that the weekly run no longer files a Sunday daily. A session counts as due from 19:00 ET."""
    m = re.match(r"(\d{4}-\d{2}-\d{2})", filename)
    if not m:
        return None
    try:
        import market_time as mt
        from datetime import timedelta
        now = now or mt.now_et()
        rep = datetime.strptime(m.group(1), "%Y-%m-%d").date()
        last_due = mt.last_trading_day(now.date() if now.hour >= 19 else now.date() - timedelta(days=1))
        n, d = 0, rep + timedelta(days=1)
        while d <= last_due:
            n += mt.is_trading_day(d)
            d += timedelta(days=1)
        return n
    except Exception:
        return None


# ── Render ───────────────────────────────────────────────────────────────────
def render(st):
    """Render the Logs & Analysis tab."""
    st.markdown("## 📋 Daily & Weekly Analysis")
    st.caption(
        "Reports generated automatically by the scheduled checklist run — "
        "weekdays 6:30 PM ET (daily) and Sundays 6:00 AM ET (weekly). "
        "Daily is an EXCEPTION report: no alerts is the expected outcome."
    )

    reports, source = list_reports()

    if source == SRC_NONE:
        st.error(
            "**No reports found.** The scheduled log has not committed to "
            "`logs/summaries/` yet.\n\n"
            "Check: Actions → *Scheduled Checklist Logs* → has it run "
            "successfully? A run can succeed while writing nothing if it "
            "landed on a non-trading day without `LOG_FORCE`."
        )
        return

    if source == SRC_LOCAL:
        st.warning(
            "⚠ Reading from the **deploy-time checkout**, not live GitHub. "
            "Reports committed since this app last redeployed will NOT appear. "
            "Set `GITHUB_TOKEN` and `GITHUB_REPO` in Streamlit secrets to read "
            "current logs."
        )

    reports = visible_reports(reports)                             # no Sunday "daily" reports on screen
    daily = [r for r in reports if r.endswith("_daily.md")]
    weekly = [r for r in reports if r.endswith("_weekly.md")]
    briefs = [r for r in reports if r.endswith("_brief.md")]
    reports = [r for r in reports if r.endswith(".md")]

    view = st.radio("View", ["Consolidated brief", "Latest daily", "Latest weekly",
                             "Browse history", "Trends"],
                    horizontal=True, label_visibility="collapsed")

    if view == "Consolidated brief":
        st.caption("One brief across every layer — regime, cross-asset, rotation, flow, breadth, "
                   "portfolio, swing, next 48h — each section ending in a conclusion. Built after the "
                   "daily log and the Swing Desk brief finish (workflow: Consolidated Daily Brief).")
        _render_one(st, briefs, source, "brief")
    elif view == "Latest daily":
        _render_one(st, daily, source, "daily")
    elif view == "Latest weekly":
        _render_one(st, weekly, source, "weekly")
    elif view == "Browse history":
        pick = st.selectbox("Select a report", reports)
        if pick:
            txt, src = read_report(pick)
            age = _age_days(pick)
            st.caption(f"Source: {src}"
                       + (f" · {age} day(s) old" if age is not None else ""))
            st.markdown(txt or "*Could not read this report.*")
    else:
        _render_trends(st)


def _render_one(st, files: list[str], source: str, kind: str):
    if not files:
        st.info(f"No {kind} report yet. The first one will appear after the "
                f"next scheduled {kind} run.")
        return
    latest = files[0]
    txt, src = read_report(latest)
    age = _age_days(latest)

    # Staleness is stated, never implied. A report rendered without its age
    # reads as current regardless of when it was written.
    if age is not None:
        _miss = _sessions_missing(latest)
        if kind in ("daily", "brief") and ((_miss >= 2) if _miss is not None else (age > 3)):
            st.warning(f"⚠ Latest daily report is **{age} days old** "
                       f"({latest}; {_miss if _miss is not None else '?'} session(s) without a report). "
                       f"The scheduled run may have stopped — check the Actions history.")
        elif kind == "weekly" and age > 9:
            st.warning(f"⚠ Latest weekly report is **{age} days old** "
                       f"({latest}).")
        else:
            st.caption(f"Source: {src} · {latest} · "
                       + ("today" if age == 0 else f"{age} day(s) ago"))

    st.markdown(txt or "*Could not read this report.*")

    if txt:
        st.download_button("⬇ Download this report", txt, file_name=latest,
                           mime="text/markdown")


def _render_trends(st):
    """Chart the captured history — the reason the CSV exists at all."""
    df, src = read_history("daily")
    if df is None or df.empty:
        st.info("No daily history yet. Trends appear once the scheduled run "
                "has captured a few sessions.")
        return

    st.caption(f"Source: {src} · {len(df)} session(s) captured")

    if len(df) < 3:
        st.info(f"Only {len(df)} session(s) captured. Trend charts need a few "
                f"more before they mean anything — a two-point line is not a "
                f"trend.")
        st.dataframe(df, use_container_width=True, hide_index=True)
        return

    plot_cols = [c for c in ["hy_oas", "vix", "long_real_yield",
                             "short_real_rate", "repression_score",
                             "spread_2s10s"] if c in df.columns]
    if not plot_cols:
        st.warning("No plottable columns found in the history.")
        st.dataframe(df, use_container_width=True, hide_index=True)
        return

    pick = st.multiselect("Series", plot_cols,
                          default=[c for c in ("hy_oas", "vix") if c in plot_cols])
    if pick and "et_date" in df.columns:
        import pandas as pd
        d = df.copy()
        d["et_date"] = pd.to_datetime(d["et_date"], errors="coerce")
        d = d.dropna(subset=["et_date"]).set_index("et_date")
        st.line_chart(d[pick])

    # Alert history is the highest-signal column: it shows which tripwires
    # actually fired over time. A rule that has NEVER fired is mis-specified,
    # not selective — the same diagnostic used for the volume tiers.
    if "alerts_fired" in df.columns:
        total = int(df["alerts_fired"].fillna(0).sum())
        st.markdown(f"**Alerts fired across {len(df)} sessions: {total}**")
        if "alert_rules" in df.columns:
            rules = [r for s in df["alert_rules"].dropna()
                     for r in str(s).split(";") if r]
            if rules:
                import collections
                counts = collections.Counter(rules)
                st.markdown("Most frequent: " + " · ".join(
                    f"`{k}` ×{v}" for k, v in counts.most_common(5)))
            elif len(df) >= 20:
                st.caption(
                    "No alert has fired in 20+ sessions. That is plausible in "
                    "a calm tape, but worth re-reading the thresholds in "
                    "`market_context.ALERT_RULES` — a rule that never fires is "
                    "mis-specified, not selective."
                )

    with st.expander("Raw history"):
        st.dataframe(df, use_container_width=True, hide_index=True)


def selftest() -> dict:
    reports, source = list_reports()
    f = []
    try:                                   # 2026-11-29: missing SESSIONS, not calendar days
        import market_time as mt
        E = lambda *a: datetime(*a, tzinfo=mt.ET)
        for fn, now, want in (("2026-12-24_daily.md", E(2026, 12, 28, 10, 0), 0),
                              ("2026-12-24_daily.md", E(2026, 12, 28, 19, 30), 1),
                              ("2027-01-15_daily.md", E(2027, 1, 19, 10, 0), 0),
                              ("2026-11-20_daily.md", E(2026, 11, 25, 10, 0), 2),
                              ("2026-11-27_daily.md", E(2026, 11, 29, 8, 0), 0)):
            got = _sessions_missing(fn, now)
            if got != want:
                f.append(f"{fn} at {now:%a %m-%d %H:%M}: {got} sessions missing, want {want}")
        import pandas as _pd
        if _session_report("2026-11-22_daily.md") or not _session_report("2026-11-22_weekly.md") \
                or not _session_report("2026-11-27_daily.md"):
            f.append("Sunday daily reports are hidden; weekly and session reports are listed")
        if list(_sessions_only(_pd.DataFrame({"et_date": ["2026-11-20", "2026-11-22"]}), "daily")["et_date"]) != ["2026-11-20"] \
                or len(_sessions_only(_pd.DataFrame({"et_date": ["2026-11-22"]}), "weekly")) != 1:
            f.append("daily history drops Sunday rows; weekly history is untouched")
        if visible_reports(["2026-11-27_daily.md", "2026-11-22_daily.md", "2026-11-22_weekly.md",
                            "2026-11-27_brief.md"]) != ["2026-11-27_daily.md", "2026-11-22_weekly.md", "2026-11-27_brief.md"]:
            f.append("the report list hides Sunday daily reports only")
        import inspect as _ins
        if "visible_reports(reports)" not in _ins.getsource(render):
            f.append("render() must list reports through visible_reports()")
    except ImportError:
        pass
    return {"ok": not f, "failures": f, "reports_found": len(reports), "source": source,
            "latest": reports[0] if reports else None}


if __name__ == "__main__":
    import json
    print(json.dumps(selftest(), indent=2, default=str))
