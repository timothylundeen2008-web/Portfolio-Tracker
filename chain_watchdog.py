"""
chain_watchdog.py  (v1.4 — 2026-12-10: N142 intraday-watch coverage report. v1.3 — 2026-12-07; named so it never shadows the pip package "watchdog" that Streamlit imports)
───────────────────────────────
Self-healing check of the nightly chain. GitHub's scheduler has fired our crons 12–19 hours late
(11-30, 12-01): late enough that the session gates correctly skip them after 09:00 ET, so a whole
session's daily log, swing brief, Markets bridge and brief were lost on 12-01.

Each pass (scheduled several times a night, and dispatchable by an outside clock):
  1. Works out the session the night belongs to (from 19:30 ET on a trading day until 08:45 ET the
     next morning; outside that window it does nothing).
  2. Checks what each nightly job published for that session — the same "done" rules the jobs'
     own gates use.
  3. Re-launches (workflow_dispatch) any job that is missing, in dependency order: the inputs first
     (daily log, swing brief, member breadth, Markets bridge, Markets log, Money Flow poll); the brief
     once its three inputs are in (it also re-runs itself when they land); the engine shadow and the
     M0-T paper record once the brief is complete. A job is never re-launched while one of its runs is
     queued or running, and at most MAX_DISPATCH times per session.
  4. Opens ONE GitHub issue per session (labels: watchdog, alert — it pushes to the phone) when a job
     is still missing after MAX_DISPATCH re-launches, or on a pass from 07:30 ET with anything missing.

Re-launching is safe: every job checks its own session and refuses to duplicate a finished one.
Markets and Money Flow jobs need a token that can start workflows in those repos (WATCHDOG_TOKEN,
fine-grained, Actions: read and write). Without it they are checked and reported, not re-launched.

v1.0.1 (independent review, before deploy): window opens 19:30 ET, after every job's own cron plus 45 min;
tiers follow the real dependencies (the swing brief waits for the bridge, member breadth and the leader
list; it is now watched too); "done" for the swing brief and the engine shadow uses the jobs' own rules
(healthy data, the session's leader list; the shadow's last bar); the daily logs are re-launched with an
explicit session (scheduled_logs.yml input) so a 02:00 re-launch files the right day; a failed run
listing blocks a launch instead of allowing one; "no token" is reported on the morning pass only.

v1.1 (2026-12-03): (a) before re-launching anything it checks that Yahoo has POSTED the session's close
(SPY and QQQ daily rows for the session with a real Close). On 12-02 Yahoo blanked the day's close from
~20:00 ET until the early morning; every job launched in that gap correctly refused to publish, and each
launch would have burned one of the two re-launches. While the close is missing the pass waits (and the
07:30 pass escalates). (b) The Markets bridge counts as done when the session's brief is complete: opening
the Markets dashboard in a browser re-publishes the bridge with a different note, which read as "missing".

v1.2 (2026-12-03, independent review of v1.1): (a) the morning half of the window belongs only to the
session that closed the evening before (calendar day + 1): the Friday after Thanksgiving no longer
re-watches Wednesday, and a Saturday-after-Good-Friday pass no longer re-watches Thursday; (b) re-launches
are counted from a dedicated workflow_dispatch listing, so a burst of workflow_run firings cannot push
them out of the 20-run window; (c) tests now cover queued runs, scheduled/workflow_run runs not counting
as re-launches, a dispatch before the close not counting, the exact session inputs of all three jobs that
take one, no escalation before 07:30, a blank QQQ with a good SPY, and a pending brief.
The chain links itself after the swing brief (daily_brief runs on workflow_run of the swing brief and the
bridge; the engine shadow and the M0-T record on workflow_run of the brief), so a launched swing brief
completes the chain without further passes. A pass started by hand on a Monday morning says "outside
the watch window" for Friday's session (Friday's night ended Saturday 08:45); the jobs' own gates still
accept a manual re-launch of Friday until 09:00 Monday.

v1.3 (2026-12-07, N135): GitHub never starts a workflow_run chain from a run that GITHUB_TOKEN dispatched,
so after the watchdog launched the inputs on 12-04 and 12-07 nothing followed (swing brief, brief, engine
shadow, M0-T, alerts, swing engine book), and Yahoo blanked the close at ~20:00 before a manual run could
start them. A pass now FOLLOWS THROUGH: it waits for the runs it launched to finish, refreshes the checkout,
and plans again, launching the next tier, until nothing is launched, the window closes, or FOLLOW_BUDGET_S
runs out. Escalation (the issue) is decided once, on the final plan. Three jobs that only ever ran on
workflow_run or a late cron join the list: Alerts and the Swing Engine Book (after the brief) and the
Opportunity Radar (an input, N136).
Review of v1.3 (2026-12-07): the issue is decided from the pass's START time (a pass that runs past 08:45 still
escalates); a tier is released as soon as ITS inputs finish, not the slowest run launched with it; a failed
listing during the wait is polled again, never read as finished or missing; the brief is not done if it was
built before the daily log's last (re-)filing or on a log flagged stale (N137); the radar is done only when its
latest.json was generated after the close; Alerts needs no Yahoo close; alerts that errored are not done.

v1.5 (N162, 2026-12-28): the issues opened here and by close_guard @mention the owner, because GitHub only
emails a mention (issues #24-#49 never reached the inbox). An issue closes itself once the problem has cleared;
the same title is never opened twice. If the problem comes back after it cleared, the same issue is reopened.
An issue closed by hand stays closed.

Run:  python chain_watchdog.py              (Actions)
      python chain_watchdog.py --dry-run    (prints the plan, launches nothing)
      python chain_watchdog.py --selftest   (offline)
"""
from __future__ import annotations

import glob
import json
import os
import subprocess
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import market_time as mt

VERSION = "1.5"
INTRADAY_WF = "intraday_watch.yml"          # v1.4 (N142): report-only coverage check
_RUN_BAD = {"failure", "cancelled", "timed_out", "startup_failure"}
OWNER = "timothylundeen2008-web"
REPOS = {"PT": f"{OWNER}/portfolio-tracker", "MA": f"{OWNER}/Mechanically-Architected", "MF": f"{OWNER}/Money_Flow"}
START = time(19, 30)            # on the session's own day: every job's own cron + 45 min (swing brief 18:45)
STOP = time(8, 45)              # the next morning; the jobs' gates stop accepting the session at 09:00
ESCALATE_FROM = time(7, 30)     # morning passes escalate anything still missing
MAX_DISPATCH = 2
CLEARED = "<!-- cleared-by-watchdog -->"
CHAIN_TITLE = "WATCHDOG: nightly chain incomplete for session "
INTRADAY_TITLE = "WATCHDOG: intraday watch did not run in market hours on "
FOLLOW_BUDGET_S = 40 * 60       # v1.3: one pass may follow the chain this long (workflow timeout 55 min)
FOLLOW_ROUNDS = 25              # review M4: a round ends as soon as ANY launched run finishes
POLL_S = 30
APPEAR_S = 180                  # a launched run not listed within 3 min is not waited for
NO_CLOSE_CHECK = {"alerts"}
MA_META = "Dashboard/Repression_Dashboard_Claude/logs/summaries/{d}_daily.meta.json"


# ── which session, if any ───────────────────────────────────────────────────

def night_session(now: datetime) -> Optional[date]:
    """The session this pass looks after, or None outside the watch window."""
    now = mt.to_et(now)
    d, t = now.date(), now.time()
    if mt.is_trading_day(d) and t >= START:
        return d
    if t < STOP:
        prev = mt.last_trading_day(d - timedelta(days=1))
        if (d - prev).days == 1:          # v1.2: only the morning straight after the session's evening
            return prev
    return None


# ── "done" rules (the same ones the jobs' own gates use) ─────────────────────

def _after_close(stamp, s: date) -> bool:
    try:
        return bool(stamp) and mt.generated_after_close(stamp, s)
    except Exception:
        return False


def _meta_ok(m: dict, s: date) -> bool:
    if (m or {}).get("stale_prices"):          # v1.3 / N137: a log filed on a stale price bar is not done
        return False
    g = (m or {}).get("generated_at") or (m or {}).get("run_utc")
    return _after_close(g, s) if g else int((m or {}).get("et_hour", -1)) >= 18


def _load(path: str) -> dict:
    try:
        return json.loads(Path(path).read_text())
    except Exception:
        return {}


def done_daily_log(s, root="."):
    return _meta_ok(_load(f"{root}/logs/summaries/{s.isoformat()}_daily.meta.json"), s)


def done_swing_brief(s, root="."):
    """swing_brief.yml's done(): written after the close, on healthy data, with that session's leader list."""
    d = s.isoformat()
    m, b = _load(f"{root}/logs/swing/{d}_brief.meta.json"), _load(f"{root}/logs/swing/{d}_brief.json")
    return (_after_close(m.get("generated_at"), s) and bool(b)
            and not (b.get("data_health") or {}).get("failed")
            and (b.get("leaders") or {}).get("session") == d)


def done_leaders(s, root="."):
    """leader_screen.yml's done()."""
    j = _load(f"{root}/data/leaders/latest.json")
    return j.get("session") == s.isoformat() and j.get("version") != "v1.0"


def done_member_breadth(s, root="."):
    j = _load(f"{root}/data/member_breadth/latest.json")
    ix = j.get("indexes")
    return (j.get("session") == s.isoformat() and not j.get("warning") and isinstance(ix, dict) and bool(ix)
            and all(isinstance(v, dict) and v.get("name") for v in ix.values())
            and _after_close(j.get("generated_at"), s))


def done_markets_bridge(s, root="."):
    j = _load(f"{root}/data/markets_summary.json")
    nightly = str(j.get("notes", "")).startswith("auto-published by the nightly") and _after_close(j.get("published_at"), s)
    # a browser render of the Markets dashboard re-publishes with another note; once the brief that needed
    # the bridge is complete, the bridge has done its job for this session
    return nightly or done_brief(s, root)


def done_mf_poll(s, root="."):
    return _after_close(_load(f"{root}/data/rotation_summary.json").get("published_at"), s)


def done_brief(s, root="."):
    """daily_brief.yml's complete(): this session's inputs are in and the model book is booked."""
    d = s.isoformat()
    b = _load(f"{root}/logs/brief/{d}_brief.json")
    if not b:
        return False
    dh = {x.get("input"): x for x in b.get("data_health", [])}
    m = b.get("model", {}) or {}
    # review M2 / N137: the log the brief was built on must be the session's fresh capture, and the brief
    # must postdate the log's last filing (a log re-filed on fresh prices invalidates the earlier brief)
    lm = _load(f"{root}/logs/summaries/{d}_daily.meta.json")
    if lm.get("stale_prices"):
        return False
    bt = _brief_time(s, root)
    try:
        lg = datetime.fromisoformat(str(lm.get("generated_at")).replace("Z", "+00:00"))
        if bt is not None and bt < lg:
            return False
    except Exception:
        pass
    return (((dh.get("Swing brief") or {}).get("asof") or "") >= d
            and ((dh.get("Daily log row") or {}).get("asof") or "") == d
            and bool(m.get("available")) and not m.get("pending")
            and (dh.get("Markets bridge") or {}).get("status") == "OK")


def done_engine_shadow(s, root="."):
    j = _load(f"{root}/data/engine_shadow/status.json")
    return j.get("last_bar") == s.isoformat() and not j.get("error")


def done_m0t_paper(s, root="."):
    return _load(f"{root}/data/m0t_paper/summary.json").get("asof") == s.isoformat()


def done_radar(s, root="."):
    """market_radar.py dates its output by the last SPY bar; the session's run carries that session."""
    j = _load(f"{root}/data/radar/latest.json")
    return j.get("asof") == s.isoformat() and _after_close(j.get("generated_at"), s)      # review M3


def _brief_time(s, root="."):
    g = _load(f"{root}/logs/brief/{s.isoformat()}_brief.json").get("generated_et")
    try:
        return datetime.strptime(str(g).rsplit(" ", 1)[0], "%b %d, %Y %I:%M %p").replace(tzinfo=mt.ET)
    except Exception:
        return None


def done_alerts(s, root="."):
    """alerts.py ran after this session's complete brief (it reads the brief's risk lines)."""
    bt = _brief_time(s, root)
    a = _load(f"{root}/logs/alerts/latest.json")
    if a.get("error") or a.get("selftest_ok") is False:
        return False
    g = a.get("generated_at")
    try:
        return bt is not None and datetime.fromisoformat(str(g).replace("Z", "+00:00")) >= bt
    except Exception:
        return False


def done_swing_engine(s, root="."):
    j = _load(f"{root}/data/swing_engine/latest.json")
    return j.get("latest_brief") == s.isoformat() and j.get("price_date") == s.isoformat()


def done_ma_daily(s, root=".", read_remote: Optional[Callable] = None):
    raw = (read_remote or _gh_read)("MA", MA_META.format(d=s.isoformat()))
    try:
        return _meta_ok(json.loads(raw), s) if raw else False
    except Exception:
        return False


# (key, repo, workflow file, inputs, done, tier, label)
# (key, repo, workflow file, inputs ("{s}" = the session), done, needs, label)
JOBS = [
    ("daily_log", "PT", "scheduled_logs.yml", {"mode": "daily", "session": "{s}"}, done_daily_log, (), "Checklist daily log"),
    ("leaders", "PT", "leader_screen.yml", {}, done_leaders, (), "Swing leader list"),
    ("member_breadth", "PT", "member_breadth.yml", {}, done_member_breadth, (), "Member breadth"),
    ("markets_bridge", "PT", "markets_bridge.yml", {}, done_markets_bridge, (), "Markets bridge"),
    ("ma_daily", "MA", "scheduled_logs.yml", {"mode": "daily", "session": "{s}"}, done_ma_daily, (), "Markets daily log"),
    ("mf_poll", "MF", "daily_poll_and_publish.yml", {}, done_mf_poll, (), "Money Flow poll"),
    ("radar", "PT", "market_radar.yml", {"scan": "false"}, done_radar, (), "Opportunity Radar"),
    ("swing_brief", "PT", "swing_brief.yml", {"session": "{s}"}, done_swing_brief, ("markets_bridge", "member_breadth", "leaders"),
     "Swing Desk brief"),
    ("brief", "PT", "daily_brief.yml", {}, done_brief, ("daily_log", "swing_brief", "markets_bridge"), "Consolidated brief"),
    ("engine_shadow", "PT", "engine_shadow.yml", {}, done_engine_shadow, ("brief",), "Engine shadow"),
    ("m0t_paper", "PT", "m0t_paper.yml", {}, done_m0t_paper, ("brief",), "M0-T paper record"),
    ("alerts", "PT", "alerts.yml", {}, done_alerts, ("brief",), "Alerts"),
    ("swing_engine", "PT", "swing_engine.yml", {}, done_swing_engine, ("brief",), "Swing engine book"),
]


# ── GitHub (gh CLI) ─────────────────────────────────────────────────────────

def _gh(args: list, token: Optional[str] = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if token:
        env["GH_TOKEN"] = token
    return subprocess.run(["gh", *args], capture_output=True, text=True, env=env, timeout=60)


def _token_for(repo_key: str) -> Optional[str]:
    if repo_key == "PT":
        return os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    return os.environ.get("WATCHDOG_TOKEN") or None


def _gh_read(repo_key: str, path: str) -> Optional[str]:
    r = _gh(["api", f"repos/{REPOS[repo_key]}/contents/{path}", "-H", "Accept: application/vnd.github.raw"],
            os.environ.get("WATCHDOG_TOKEN") or os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"))
    return r.stdout if r.returncode == 0 else None


class GitHub:
    """Thin wrapper so the selftest can swap in a fake."""

    def runs(self, repo_key: str, wf: str) -> list:
        tok = _token_for(repo_key) or os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        out = {}
        # v1.2: the newest runs (for queued / running) AND the dispatches on their own listing (for the cap),
        # so a burst of workflow_run firings can never push this session's re-launches out of view
        for extra in ([], ["--event", "workflow_dispatch"]):
            r = _gh(["run", "list", "-R", REPOS[repo_key], "--workflow", wf, "--limit", "30", *extra,
                     "--json", "databaseId,status,event,createdAt,conclusion"], tok)
            try:
                if r.returncode != 0:
                    return None                                  # None = could not list: do not launch
                for x in json.loads(r.stdout):
                    out[x.get("databaseId") or id(x)] = x
            except Exception:
                return None
        return list(out.values())

    def can_dispatch(self, repo_key: str) -> bool:
        return bool(_token_for(repo_key))

    def dispatch(self, repo_key: str, wf: str, inputs: dict) -> tuple:
        args = ["workflow", "run", wf, "-R", REPOS[repo_key], "--ref", "main"]
        for k, v in inputs.items():
            args += ["-f", f"{k}={v}"]
        r = _gh(args, _token_for(repo_key))
        return r.returncode == 0, (r.stderr or r.stdout).strip()[:200]

    def list_issues(self) -> Optional[list]:
        """Every watchdog / close-guard issue, open and closed, newest first. None = could not list."""
        try:
            r = _gh(["api", f"repos/{REPOS['PT']}/issues?labels=watchdog&state=all&per_page=100"], _token_for("PT"))
            if r.returncode != 0:
                return None
            return [{"number": i["number"], "title": i.get("title") or "", "state": i.get("state"),
                     "body": i.get("body") or ""} for i in json.loads(r.stdout) if "pull_request" not in i]
        except Exception:
            return None

    def _patch(self, number: int, **fields) -> bool:
        args = ["api", "-X", "PATCH", f"repos/{REPOS['PT']}/issues/{number}"]
        for k, v in fields.items():
            args += ["-f", f"{k}={v}"]
        return _gh(args, _token_for("PT")).returncode == 0

    def close_issue(self, issue: dict) -> bool:
        """Close as cleared. The marker tells a later pass that the watchdog closed it, not Matt."""
        body = issue["body"] if CLEARED in issue["body"] else issue["body"] + f"\n{CLEARED}"
        return self._patch(issue["number"], state="closed", body=body)

    def open_issue(self, title: str, body: str) -> tuple:
        """One issue per title, ever. Cannot list = open it anyway: a repeat is better than silence."""
        same = [i for i in (self.list_issues() or []) if i["title"] == title]
        if any(i["state"] == "open" for i in same):
            return True, "already open"
        body = f"@{OWNER}\n\n{body}\n\n_This issue closes itself when the problem clears._"
        if same:
            if CLEARED not in same[0]["body"]:
                return True, "already reported; closed by hand, so not reopened"
            try:                                   # comment first: it is what emails, so a failure is retried next pass
                ok = _gh(["api", "-X", "POST", f"repos/{REPOS['PT']}/issues/{same[0]['number']}/comments",
                          "-f", f"body=@{OWNER} this problem is back. Details are at the top of this issue."],
                         _token_for("PT")).returncode == 0 and self._patch(same[0]["number"], state="open", body=body)
            except Exception:
                ok = False
            return ok, "came back: reopened" if ok else "reopen FAILED"
        for lab in ("watchdog", "alert"):          # create if missing; never recolour an existing label
            _gh(["label", "create", lab, "-R", REPOS["PT"], "--color", "B60205"], _token_for("PT"))
        r = _gh(["issue", "create", "-R", REPOS["PT"], "--title", title, "--body", body,
                 "--label", "watchdog", "--label", "alert"], _token_for("PT"))
        return r.returncode == 0, (r.stderr or r.stdout).strip()[:200]


def title_session(title: str, prefix: str) -> Optional[str]:
    """The session date at the end of an issue title that starts with `prefix`, else None."""
    d = title[len(prefix):].strip() if title.startswith(prefix) else ""
    try:
        return date.fromisoformat(d).isoformat()
    except ValueError:
        return None


def clear_issues(gh, prefix: str, through: str, dry: bool = False) -> list:
    """Close the open `prefix` issues for sessions up to `through`. Never raises; returns the numbers closed."""
    done = []
    try:
        for i in gh.list_issues() or []:
            d = title_session(i["title"], prefix)
            if i["state"] == "open" and d and d <= through and (dry or gh.close_issue(i)):
                done.append(i["number"])
    except Exception as e:
        print(f"could not close cleared issues ({type(e).__name__}); the next pass tries again")
    return done


# ── the pass ────────────────────────────────────────────────────────────────

def _close_utc(s: date) -> datetime:
    return datetime.combine(s, mt.close_time(s), tzinfo=mt.ET)


def yahoo_close_posted(s: date, fetch: Optional[Callable] = None) -> Optional[bool]:
    """True when Yahoo's SPY and QQQ daily rows for session s carry a real Close; False when the row is
    missing or blank; None when Yahoo could not be read at all."""
    try:
        if fetch is None:
            import yfinance as yf
            import pandas as pd
            def fetch(t):
                d = yf.download(t, period="7d", interval="1d", auto_adjust=True, progress=False, threads=False)
                if isinstance(d.columns, pd.MultiIndex):
                    d.columns = d.columns.get_level_values(0)
                return d
        for t in ("SPY", "QQQ"):
            d = fetch(t)
            if d is None or len(d) == 0:
                return None
            rows = [c for ts, c in zip(d.index, d["Close"]) if str(ts)[:10] == s.isoformat()]
            if not rows or rows[-1] != rows[-1] or rows[-1] is None:      # missing or NaN
                return False
        return True
    except Exception:
        return None


def plan(now: datetime, gh, root: str = ".", read_remote: Optional[Callable] = None,
         close_check: Optional[Callable] = None, in_flight: Optional[set] = None) -> dict:
    s = night_session(now)
    if s is None:
        return {"session": None, "note": f"outside the watch window ({mt.to_et(now):%a %H:%M} ET)", "jobs": []}
    posted = None
    since = _close_utc(s)
    status, rows = {}, []
    for key, repo, wf, inputs, done_fn, needs, label in JOBS:
        try:
            ok = done_fn(s, root, read_remote) if key == "ma_daily" else done_fn(s, root)
        except Exception:
            ok = False
        status[key] = ok
    for key, repo, wf, inputs, done_fn, needs, label in JOBS:
        row = {"key": key, "label": label, "repo": repo, "workflow": wf, "done": status[key], "action": "none"}
        if status[key]:
            rows.append(row); continue
        if in_flight and key in in_flight:     # second review: launched this pass, output not landed yet
            row["action"] = "wait (launched this pass, not yet finished)"; rows.append(row); continue
        waiting = [k for k in needs if not status[k]]
        if waiting:
            row["action"] = f"wait (needs {', '.join(waiting)})"; rows.append(row); continue
        if key in NO_CLOSE_CHECK:                # review m3: alerts read the brief, not prices
            pass
        elif posted is None:                     # checked once per pass, only when something needs launching
            posted = (close_check or yahoo_close_posted)(s)
            posted = "unknown" if posted is None else posted
        if key not in NO_CLOSE_CHECK and posted is not True:
            row["action"] = ("wait (Yahoo has not posted the session close yet)" if posted is False
                             else "wait (Yahoo could not be read)")
            rows.append(row); continue
        runs = gh.runs(repo, wf)
        if runs is None:
            row["action"] = "wait (could not list its runs)"; rows.append(row); continue
        def _t(r):
            try:
                return datetime.fromisoformat(str(r.get("createdAt")).replace("Z", "+00:00"))
            except Exception:
                return None
        active = [r for r in runs if r.get("status") in ("queued", "in_progress", "waiting", "pending", "requested")]
        tries = [r for r in runs if r.get("event") == "workflow_dispatch" and (_t(r) or since) >= since]
        row["dispatched"] = len(tries)
        if active:
            row["action"] = "wait (a run is queued or running)"
        elif len(tries) >= MAX_DISPATCH:
            row["action"] = f"give up ({len(tries)} re-launches)"
        elif not gh.can_dispatch(repo):
            row["action"] = "report (no token for this repo)"
        else:
            row["action"] = "dispatch"
        rows.append(row)
    return {"session": s.isoformat(), "now_et": f"{mt.to_et(now):%Y-%m-%d %H:%M}", "jobs": rows,
            "close_posted": posted}


def run(now: datetime, gh, root: str = ".", dry: bool = False, read_remote: Optional[Callable] = None,
        close_check: Optional[Callable] = None, escalate_now: bool = True, in_flight: Optional[set] = None) -> dict:
    p = plan(now, gh, root, read_remote, close_check, in_flight)
    if p["session"] is None:
        return p
    for row in p["jobs"]:
        if row["action"] == "dispatch":
            if dry:
                row["result"] = "dry run"
                continue
            inputs = {k: v.format(s=p["session"]) for k, v in next(j[3] for j in JOBS if j[0] == row["key"]).items()}
            row["launched_at"] = datetime.now(timezone.utc)
            ok, msg = gh.dispatch(row["repo"], row["workflow"], inputs)
            row["result"] = "launched" if ok else f"launch FAILED: {msg}"
    if escalate_now:
        escalate(p, now, gh, dry)
    return p


def escalate(p: dict, now: datetime, gh, dry: bool = False) -> dict:
    """Open (once per session) the watchdog issue when something is stuck, or on a morning pass with gaps."""
    if p.get("session") is None:
        return p
    missing = [r for r in p["jobs"] if not r["done"]]
    late = mt.to_et(now).time() >= ESCALATE_FROM and mt.to_et(now).time() < STOP
    stuck = [r for r in missing if r["action"].startswith("give up") or "FAILED" in r.get("result", "")]
    if missing and (stuck or late):
        title = f"{CHAIN_TITLE}{p['session']}"
        body = "\n".join([f"Session **{p['session']}**, pass at {p['now_et']} ET.", "",
                          "| Job | Repo | Action |", "|---|---|---|"]
                         + [f"| {r['label']} | {r['repo']} | {r['action']} {r.get('result', '')} |" for r in missing]
                         + ["", "Re-launch any job by hand from its Actions page before 08:45 ET, naming the session "
                                "where the job offers a 'session' box (checklist logs, swing brief). After that the "
                                "session cannot be captured cleanly: the next session's prices are trading."])
        p["issue"] = "dry run" if dry else gh.open_issue(title, body)
    elif not missing:                        # v1.5: this session is complete, so older gaps are history too
        n = clear_issues(gh, CHAIN_TITLE, p["session"], dry)
        if n:
            p["cleared"] = n
    return p


def _wait_for(gh, pending: dict, deadline: float, clock: Callable, sleep: Callable) -> tuple:
    """Wait until ANY pending launched run finishes (review M4: a tier is released by its own inputs, not the
    slowest run launched with it). pending: key -> (repo, workflow, launch time).
    Returns (status, finished keys): 'progress' | 'timeout' | 'unseen' (a launched run never appeared in the
    listing, so a later round could not count it as a re-launch: the pass must stop)."""
    first_missing = {}
    while True:
        finished, unseen = [], []
        for key, (repo, wf, t0) in pending.items():
            if clock() > deadline:
                return "timeout", finished
            rs = gh.runs(repo, wf)
            if rs is None:                 # review m1: a failed listing says nothing; look again next poll
                continue
            mine = []
            for r in rs:
                try:
                    c = datetime.fromisoformat(str(r.get("createdAt")).replace("Z", "+00:00"))
                except Exception:
                    continue
                if r.get("event") == "workflow_dispatch" and c >= t0 - timedelta(seconds=15):
                    mine.append(r)
            if not mine:
                first_missing.setdefault(key, clock())
                if clock() - first_missing[key] >= APPEAR_S:
                    unseen.append(key)
                continue
            first_missing.pop(key, None)
            if all(r.get("status") == "completed" for r in mine):
                finished.append(key)
        if unseen:
            return "unseen", finished
        if finished:
            return "progress", finished
        if clock() + POLL_S > deadline:
            return "timeout", []
        sleep(POLL_S)


def refresh_checkout(root: str = ".") -> bool:
    """Bring the read-only checkout up to origin/main (the jobs just committed their outputs)."""
    a = subprocess.run(["git", "-C", root, "fetch", "--quiet", "--depth=1", "origin", "main"], capture_output=True, text=True)
    b = subprocess.run(["git", "-C", root, "reset", "--quiet", "--hard", "FETCH_HEAD"], capture_output=True, text=True)
    return a.returncode == 0 and b.returncode == 0


def follow(now_fn: Callable, gh, root: str = ".", dry: bool = False, read_remote: Optional[Callable] = None,
           close_check: Optional[Callable] = None, refresh: Optional[Callable] = None,
           clock: Optional[Callable] = None, sleep: Optional[Callable] = None) -> list:
    """v1.3: one pass, followed through. Returns every round's plan; the last one carries the escalation."""
    import time as _time
    clock = clock or _time.monotonic
    sleep = sleep or _time.sleep
    refresh = refresh or (lambda: refresh_checkout(root))
    deadline = clock() + FOLLOW_BUDGET_S
    start = now_fn()                                       # review M1: escalation is judged at the pass's start
    p = run(start, gh, root, dry, read_remote, close_check, escalate_now=False)
    rounds = [p]
    def _add(plan_):
        for r in plan_["jobs"]:
            if r.get("result") == "launched":
                pending[r["key"]] = (r["repo"], r["workflow"], r["launched_at"])
    pending = {}
    _add(p)
    while pending and p.get("session") is not None and not dry and len(rounds) < FOLLOW_ROUNDS:
        st, fin = _wait_for(gh, pending, deadline, clock, sleep)
        p["follow"] = st
        if st != "progress":
            break
        for k in fin:
            pending.pop(k, None)
        if not refresh():
            p["follow"] = "refresh FAILED"
            break
        nxt = run(now_fn(), gh, root, dry, read_remote, close_check, escalate_now=False, in_flight=set(pending))
        if nxt.get("session") != p.get("session"):
            break                                          # the window closed while waiting
        p = nxt
        rounds.append(p)
        _add(p)
    escalate(rounds[-1], start, gh, dry)
    return rounds


def intraday_coverage(s: date, gh) -> dict:
    """v1.4 (N142): did the intraday watch run while session `s` was open (09:30 to the close, ET)?
    GitHub fired its crons 10-17 h late from 12-04, so it ran only at night and could never warn in time.
    A run that failed or was cancelled does not count; one still running does. Report-only: a missed
    session cannot be re-run."""
    runs = gh.runs("PT", INTRADAY_WF)
    if runs is None:
        return {"state": "unknown", "n": None}
    lo = datetime.combine(s, time(9, 30), tzinfo=mt.ET)
    hi = _close_utc(s)
    n = 0
    for r in runs:
        try:
            t = datetime.fromisoformat(str(r.get("createdAt")).replace("Z", "+00:00"))
        except Exception:
            continue
        if lo <= t < hi and r.get("conclusion") not in _RUN_BAD:
            n += 1
    return {"state": "ok" if n else "missed", "n": n}


def intraday_report(session: Optional[str], gh, dry: bool = False) -> dict:
    """v1.4: one line for the summary, and ONE issue per missed session (open_issue de-duplicates by title)."""
    if not session:
        return {"state": "none", "md": ""}
    try:
        cov = intraday_coverage(date.fromisoformat(session), gh)
    except Exception as e:
        cov = {"state": "unknown", "n": None, "error": type(e).__name__}
    if cov["state"] == "ok":
        cov["md"] = f"Intraday watch: {cov['n']} run(s) in market hours on {session} ✓"
        n = clear_issues(gh, INTRADAY_TITLE, session, dry)      # v1.5: it is running again
        if n:
            cov["md"] += f" (closed: {', '.join('#%s' % x for x in n)})"
    elif cov["state"] == "missed":
        title = f"{INTRADAY_TITLE}{session}"
        body = (f"No Intraday Watch run started between 9:30 AM and the close on **{session}**, so no fast-fall, "
                f"stop or market-stress alert could arrive while it was actionable.\n\nCheck the cron-job.org "
                f"job that starts it (\"Github Intraday Watch\", 5 10-15 * * 1-5, America/New_York) and its "
                f"execution history; a 204 there with no run here means GitHub dropped the dispatch.")
        try:                                              # review: never turn the watchdog red after follow()
            cov["issue"] = "dry run" if dry else gh.open_issue(title, body)
        except Exception as e:
            cov["issue"] = f"issue not opened ({type(e).__name__})"
        cov["md"] = f"Intraday watch: **no run in market hours on {session}** ✗ (issue: {cov['issue']})"
    else:
        cov["md"] = f"Intraday watch: could not list its runs for {session} (not checked)"
    return cov


def render(p: dict) -> str:
    if p.get("session") is None:
        return f"## Watchdog\n\n{p.get('note')}\n"
    L = [f"## Watchdog — session {p['session']} (pass {p['now_et']} ET)", "",
         f"Yahoo session close posted: {p.get('close_posted') if p.get('close_posted') is not None else 'not checked (nothing to launch)'}", "",
         "| Job | Repo | Published | Action |", "|---|---|---|---|"]
    for r in p["jobs"]:
        L.append(f"| {r['label']} | {r['repo']} | {'✓' if r['done'] else '✗'} | {r['action']} {r.get('result', '')} |")
    if p.get("issue"):
        L += ["", f"Issue: {p['issue']}"]
    if p.get("cleared"):
        L += ["", f"Closed as cleared: {', '.join('#%s' % x for x in p['cleared'])}"]
    if p.get("follow"):
        L += ["", f"Follow-through: {p['follow']}"]
    return "\n".join(L) + "\n"


def render_rounds(rounds: list) -> str:
    if len(rounds) == 1:
        return render(rounds[0])
    out = []
    for i, p in enumerate(rounds, 1):
        out.append(render(p).replace("## Watchdog", f"## Watchdog round {i} of {len(rounds)}", 1))
    return "\n".join(out)


# ── selftest ────────────────────────────────────────────────────────────────

class FakeGH:
    def __init__(self, runs=None, tokens=("PT",)):
        self._runs, self.tokens, self.launched, self.issues = runs or {}, set(tokens), [], []
        self.board = []                                # v1.5: issues on file

    def list_issues(self):
        return [dict(i) for i in self.board]

    def close_issue(self, issue):
        for i in self.board:
            if i["number"] == issue["number"]:
                i["state"] = "closed"
        return True

    def runs(self, repo, wf):
        return self._runs.get((repo, wf), [])          # a key mapped to None = the listing failed

    def can_dispatch(self, repo):
        return repo in self.tokens

    def dispatch(self, repo, wf, inputs):
        self.launched.append((repo, wf, dict(inputs)))
        return True, ""

    def open_issue(self, title, body):
        self.issues.append(title)
        return True, "created"


class FollowGH(FakeGH):
    """FakeGH whose dispatched runs appear in the listing and finish after `polls` looks."""
    def __init__(self, tokens=("PT",), polls=1, appear=True, clock=None):
        super().__init__(tokens=tokens)
        self.polls, self.appear, self.clock, self._seen = polls, appear, clock, {}

    def dispatch(self, repo, wf, inputs):
        self.launched.append((repo, wf, dict(inputs)))
        if self.appear:
            t = datetime.now(timezone.utc).isoformat()
            left = self.polls.get(wf, 1) if isinstance(self.polls, dict) else self.polls
            self._runs.setdefault((repo, wf), []).append({"event": "workflow_dispatch", "createdAt": t,
                                                          "status": "in_progress", "_left": left})
        return True, ""

    def runs(self, repo, wf):
        out = []
        for r in self._runs.get((repo, wf), []):
            if r.get("status") == "in_progress":
                r["_left"] -= 1
                if r["_left"] < 0:
                    r["status"] = "completed"
            out.append(dict(r))
        return out


def _follow_selftest(f: list) -> None:
    """v1.3 (N135): one pass follows the chain from nothing to complete, and stops safely otherwise."""
    import tempfile
    ET = mt.ET
    s, after = date(2026, 12, 2), "2026-12-03T00:40:00+00:00"
    now = datetime(2026, 12, 2, 19, 35, tzinfo=ET)
    def fresh():
        r = Path(tempfile.mkdtemp())
        for d in ("logs/summaries", "logs/swing", "logs/brief", "data/member_breadth", "data/engine_shadow",
                  "data/m0t_paper", "data/leaders", "data/radar", "data/swing_engine", "logs/alerts"):
            (r / d).mkdir(parents=True)
        return r
    outputs = {
        "scheduled_logs.yml": [("logs/summaries/2026-12-02_daily.meta.json", {"generated_at": after})],
        "leader_screen.yml": [("data/leaders/latest.json", {"session": "2026-12-02"})],
        "member_breadth.yml": [("data/member_breadth/latest.json", {"session": "2026-12-02", "generated_at": after,
                                                                     "indexes": {"spx": {"name": "S&P"}}})],
        "markets_bridge.yml": [("data/markets_summary.json", {"notes": "auto-published by the nightly job",
                                                              "published_at": after})],
        "market_radar.yml": [("data/radar/latest.json", {"asof": "2026-12-02", "generated_at": after})],
        "daily_poll_and_publish.yml": [("data/rotation_summary.json", {"published_at": after})],
        "swing_brief.yml": [("logs/swing/2026-12-02_brief.meta.json", {"generated_at": after}),
                            ("logs/swing/2026-12-02_brief.json", {"data_health": {}, "leaders": {"session": "2026-12-02"}})],
        "daily_brief.yml": [("logs/brief/2026-12-02_brief.json", {"generated_et": "Dec 02, 2026 07:50 PM EST",
            "model": {"available": True}, "data_health": [{"input": "Swing brief", "asof": "2026-12-02"},
            {"input": "Daily log row", "asof": "2026-12-02"}, {"input": "Markets bridge", "status": "OK"}]})],
        "engine_shadow.yml": [("data/engine_shadow/status.json", {"last_bar": "2026-12-02", "error": None})],
        "m0t_paper.yml": [("data/m0t_paper/summary.json", {"asof": "2026-12-02"})],
        "alerts.yml": [("logs/alerts/latest.json", {"generated_at": "2026-12-03T00:55:00+00:00"})],
        "swing_engine.yml": [("data/swing_engine/latest.json", {"latest_brief": "2026-12-02", "price_date": "2026-12-02"})],
    }
    remote = lambda repo, path: json.dumps({"generated_at": after})
    yes = lambda d: True
    class Clock:
        t = 0.0
        def __call__(self): return self.t
        def sleep(self, n): self.t += n
    def refresher(root, gh, written):
        def _r():
            for _, wf, _ in gh.launched:
                if wf in written:
                    continue
                for pth, j in outputs.get(wf, []):
                    (root / pth).write_text(json.dumps(j))
                written.add(wf)
            return True
        return _r
    # the full chain in one pass
    root, ck = fresh(), Clock()
    gh = FollowGH(tokens=("PT", "MA", "MF"), polls=2)
    rounds = follow(lambda: now, gh, str(root), read_remote=remote, close_check=yes,
                    refresh=refresher(root, gh, set()), clock=ck, sleep=ck.sleep)
    wfs = [w for _, w, _ in gh.launched]
    last = rounds[-1]
    if not all(r["done"] for r in last["jobs"]):
        f.append(f"v1.3: one pass follows the chain to complete: {[(r['key'], r['action']) for r in last['jobs'] if not r['done']]}")
    if sorted(wfs) != sorted(set(wfs)) or len(wfs) != 12:
        f.append(f"v1.3: each job is launched exactly once in a followed pass: {wfs}")
    if any(r.get("result") == "launched" for r in rounds[-1]["jobs"]) and len(rounds) >= FOLLOW_ROUNDS:
        f.append(f"v1.3: the pass ends on its own, not at the round cap: {len(rounds)}")
    if gh.issues:
        f.append("v1.3: a chain completed in the evening opens no issue")
    order = {w: i for i, w in enumerate(wfs)}
    if not (order.get("swing_brief.yml", 99) > order.get("markets_bridge.yml", 99)
            and order.get("daily_brief.yml", 0) > order.get("swing_brief.yml", 99)
            and order.get("alerts.yml", 0) > order.get("daily_brief.yml", 99)):
        f.append(f"v1.3: tiers are launched in dependency order: {wfs}")
    if f"round 1 of {len(rounds)}" not in render_rounds(rounds) or len(rounds) < 4:
        f.append("v1.3: the summary shows every round")
    # runs that never finish: wait to the budget, launch nothing more
    root, ck = fresh(), Clock()
    gh = FollowGH(tokens=("PT",), polls=10 ** 6)
    rounds = follow(lambda: now, gh, str(root), read_remote=remote, close_check=yes,
                    refresh=refresher(root, gh, set()), clock=ck, sleep=ck.sleep)
    if len(rounds) != 1 or rounds[0].get("follow") != "timeout" or len(gh.launched) != 5:
        f.append(f"v1.3: unfinished runs time out after the budget with no further launches: {len(rounds)} "
                 f"{rounds[0].get('follow')} {len(gh.launched)}")
    if ck.t > FOLLOW_BUDGET_S:
        f.append(f"v1.3: the wait never runs past the budget ({ck.t} s)")
    # a launched run that never shows up: stop waiting after APPEAR_S, do not launch the next tier blind
    root, ck = fresh(), Clock()
    gh = FollowGH(tokens=("PT",), appear=False)
    rounds = follow(lambda: now, gh, str(root), read_remote=remote, close_check=yes,
                    refresh=lambda: True, clock=ck, sleep=ck.sleep)
    if ck.t > APPEAR_S + 2 * POLL_S:
        f.append(f"v1.3: a run that never appears is given up on after ~{APPEAR_S} s, not the whole budget ({ck.t})")
    if len(rounds) != 1 or rounds[0].get("follow") != "unseen" or len(gh.launched) != 5:
        f.append(f"v1.3: a launched run that never appears stops the pass (no blind re-launch past the cap): "
                 f"{len(rounds)} rounds, {rounds[0].get('follow')}, {len(gh.launched)} launches")
    # a failed refresh stops the follow-through
    root, ck = fresh(), Clock()
    gh = FollowGH(tokens=("PT",))
    rounds = follow(lambda: now, gh, str(root), read_remote=remote, close_check=yes,
                    refresh=lambda: False, clock=ck, sleep=ck.sleep)
    if len(rounds) != 1 or rounds[0].get("follow") != "refresh FAILED":
        f.append(f"v1.3: a failed refresh stops the follow-through: {[r.get('follow') for r in rounds]}")
    # the window closes while waiting: no launch for a session that has ended
    root, ck = fresh(), Clock()
    gh = FollowGH(tokens=("PT",))
    times = iter([datetime(2026, 12, 3, 8, 40, tzinfo=ET)] + [datetime(2026, 12, 3, 8, 50, tzinfo=ET)] * 20)
    rounds = follow(lambda: next(times), gh, str(root), read_remote=remote, close_check=yes,
                    refresh=refresher(root, gh, set()), clock=ck, sleep=ck.sleep)
    if len(gh.launched) != 5 or len(rounds) != 1:
        f.append(f"v1.3: nothing is launched once the window has closed: {len(gh.launched)} launches, {len(rounds)} rounds")
    # a dry run never waits or launches
    root, ck = fresh(), Clock()
    gh = FollowGH(tokens=("PT",))
    rounds = follow(lambda: now, gh, str(root), dry=True, read_remote=remote, close_check=yes,
                    refresh=lambda: True, clock=ck, sleep=ck.sleep)
    if gh.launched or len(rounds) != 1 or ck.t:
        f.append("v1.3: a dry run launches nothing and does not wait")
    # morning: one issue, from the final round only
    root, ck = fresh(), Clock()
    gh = FollowGH(tokens=("PT",), polls=10 ** 6)
    follow(lambda: datetime(2026, 12, 3, 7, 35, tzinfo=ET), gh, str(root), read_remote=remote, close_check=yes,
           refresh=refresher(root, gh, set()), clock=ck, sleep=ck.sleep)
    if len(gh.issues) != 1:
        f.append(f"v1.3: a morning pass with gaps opens exactly one issue: {gh.issues}")
    # review M1: a pass that starts at 08:35 and runs past 08:45 still escalates (judged at its start)
    root, ck = fresh(), Clock()
    gh = FollowGH(tokens=("PT",), polls=10 ** 6)
    times = iter([datetime(2026, 12, 3, 8, 35, tzinfo=ET)] + [datetime(2026, 12, 3, 8, 55, tzinfo=ET)] * 50)
    follow(lambda: next(times), gh, str(root), read_remote=remote, close_check=yes,
           refresh=refresher(root, gh, set()), clock=ck, sleep=ck.sleep)
    if len(gh.issues) != 1:
        f.append(f"review M1: an 08:35 pass that ends after 08:45 with gaps opens the issue: {gh.issues}")
    # review M4: a tier is released by its own inputs; a slow unrelated run does not hold it back
    root, ck = fresh(), Clock()
    gh = FollowGH(tokens=("PT", "MA", "MF"), polls={"daily_poll_and_publish.yml": 10 ** 6, "market_radar.yml": 10 ** 6})
    rounds = follow(lambda: now, gh, str(root), read_remote=remote, close_check=yes,
                    refresh=refresher(root, gh, set()), clock=ck, sleep=ck.sleep)
    wf_t = [w for _, w, _ in gh.launched]
    if "swing_brief.yml" not in wf_t or "daily_brief.yml" not in wf_t or "engine_shadow.yml" not in wf_t:
        f.append(f"review M4: slow Money Flow / radar runs must not hold back the swing brief and brief: {wf_t}")
    # second review M-new: a run launched this pass that finishes during the re-plan is never launched again
    root, ck = fresh(), Clock()
    gh = FollowGH(tokens=("PT", "MA", "MF"), polls={"daily_poll_and_publish.yml": 3, "market_radar.yml": 6,
                                                   "member_breadth.yml": 2})
    def refresh_then_finish():
        """The race: outputs of runs finished BEFORE the refresh land; right after it, every still-running run
        finishes (its output lands only at the next refresh), so plan() sees 'completed' with no output."""
        for (repo_, wf_), rs_ in gh._runs.items():
            if rs_ and all(r_.get("status") == "completed" for r_ in rs_):
                for pth, j in outputs.get(wf_, []):
                    (root / pth).write_text(json.dumps(j))
        for (repo_, wf_), rs_ in gh._runs.items():
            for r_ in rs_:
                r_["status"], r_["_left"] = "completed", -1
        return True
    follow(lambda: now, gh, str(root), read_remote=remote, close_check=yes,
           refresh=refresh_then_finish, clock=ck, sleep=ck.sleep)
    wfs_r = [w for _, w, _ in gh.launched]
    dup = sorted({w for w in wfs_r if wfs_r.count(w) > 1})
    if dup:
        f.append(f"second review M-new: no job is launched twice in one pass: {dup}")
    gh = FakeGH(tokens=("PT",))
    pp = plan(now, gh, str(fresh()), remote, yes, in_flight={"daily_log"})
    if next(r for r in pp["jobs"] if r["key"] == "daily_log")["action"] != "wait (launched this pass, not yet finished)":
        f.append("second review M-new: a job launched this pass waits for its own run, whatever the listing says")
    # review P1: an older dispatch of the same workflow (Matt's, an hour earlier) is not this pass's run
    gh = FollowGH(tokens=("PT",), appear=False)            # ours is not listed yet; only Matt's older one is
    t0 = datetime.now(timezone.utc)
    gh._runs[("PT", "daily_brief.yml")] = [{"event": "workflow_dispatch", "status": "completed",
                                            "createdAt": (t0 - timedelta(hours=1)).isoformat()}]
    gh.dispatch("PT", "daily_brief.yml", {})
    ck = Clock()
    st, fin = _wait_for(gh, {"brief": ("PT", "daily_brief.yml", t0)}, 300.0, ck, ck.sleep)
    if fin or st != "unseen":
        f.append(f"review P1: an earlier completed dispatch must not stand in for this pass's run ({st}, {fin})")
    # review P2: two runs of ours, one still running: not finished
    gh = FollowGH(tokens=("PT",), polls=0)
    gh.dispatch("PT", "daily_brief.yml", {})
    gh.polls = 10 ** 6
    gh.dispatch("PT", "daily_brief.yml", {})
    ck = Clock()
    st, fin = _wait_for(gh, {"brief": ("PT", "daily_brief.yml", datetime.now(timezone.utc) - timedelta(seconds=5))},
                        200.0, ck, ck.sleep)
    if fin:
        f.append(f"review P2: a launch with any run still in progress is not finished ({st}, {fin})")
    # review P8 / m1: a failed listing is polled again, never read as finished, and never as missing
    class Flaky(FollowGH):
        n = 0
        def runs(self, repo, wf):
            self.n += 1
            return None if self.n % 2 else super().runs(repo, wf)
    gh = Flaky(tokens=("PT",), polls=10 ** 6)
    gh.dispatch("PT", "daily_brief.yml", {})
    ck = Clock()
    st, fin = _wait_for(gh, {"brief": ("PT", "daily_brief.yml", datetime.now(timezone.utc) - timedelta(seconds=5))},
                        1200.0, ck, ck.sleep)
    if fin or st != "timeout":
        f.append(f"review P8/m1: a flaky listing neither finishes nor 'unseens' a running job: {st} {fin}")
    gh = FollowGH(tokens=("PT",), appear=False)
    class Dead(FollowGH):
        def runs(self, repo, wf):
            return None
    gh = Dead(tokens=("PT",))
    ck = Clock()
    st, fin = _wait_for(gh, {"brief": ("PT", "daily_brief.yml", datetime.now(timezone.utc))}, 600.0, ck, ck.sleep)
    if st != "timeout" or fin:
        f.append(f"review P8: a listing that always fails waits to the budget, nothing finished: {st} {fin}")
    # review M2: a brief built before the log was re-filed, or on a stale log, is not done
    root = fresh()
    for pth, j in [x for v in outputs.values() for x in v]:
        (root / pth).write_text(json.dumps(j))
    if not done_brief(s, str(root)):
        f.append("review M2: the fixture brief (19:50) after the log (19:40) is done")
    (root / "logs/summaries/2026-12-02_daily.meta.json").write_text(json.dumps(
        {"generated_at": "2026-12-03T07:35:00+00:00"}))                       # re-filed 02:35 ET
    if done_brief(s, str(root)):
        f.append("review M2: a brief built before the log's re-filing is not done")
    (root / "logs/summaries/2026-12-02_daily.meta.json").write_text(json.dumps(
        {"generated_at": "2026-12-03T00:30:00+00:00", "stale_prices": True}))
    if done_brief(s, str(root)):
        f.append("review M2: a brief on a stale-flagged log is not done")
    # review m3: alerts need the brief, not the Yahoo close; m4: an errored alerts run is not done
    root = fresh()
    for wf_, items in outputs.items():
        if wf_ in ("alerts.yml",):
            continue
        for pth, j in items:
            (root / pth).write_text(json.dumps(j))
    gh = FakeGH(tokens=("PT", "MA", "MF"))
    run(now, gh, str(root), read_remote=remote, close_check=lambda d: False)
    if [w for _, w, _ in gh.launched] != ["alerts.yml"]:
        f.append(f"review m3: with the brief done, alerts launch even while Yahoo shows no close: {gh.launched}")
    (root / "logs/alerts/latest.json").write_text(json.dumps({"generated_at": "2026-12-03T00:55:00+00:00",
                                                               "error": "boom"}))
    if done_alerts(s, str(root)):
        f.append("review m4: an alerts run that errored is not done")
    # N137: a daily log filed on a stale price bar is not done
    if _meta_ok({"generated_at": after, "stale_prices": True}, s) or not _meta_ok({"generated_at": after}, s):
        f.append("N137: a log whose meta says stale_prices is not done; a fresh one is")


def selftest() -> dict:
    import tempfile
    f = []
    _follow_selftest(f)
    ET = mt.ET
    # window: 19:30 on the session's day to 08:45 next morning
    for when, want in ((datetime(2026, 12, 2, 19, 35, tzinfo=ET), "2026-12-02"),
                       (datetime(2026, 12, 2, 18, 20, tzinfo=ET), None),               # before every job's own cron + 45 min
                       (datetime(2026, 12, 3, 2, 0, tzinfo=ET), "2026-12-02"),
                       (datetime(2026, 12, 3, 8, 44, tzinfo=ET), "2026-12-02"),
                       (datetime(2026, 12, 3, 8, 46, tzinfo=ET), None),
                       (datetime(2026, 12, 5, 20, 0, tzinfo=ET), None),                # Saturday evening
                       (datetime(2026, 12, 5, 6, 0, tzinfo=ET), "2026-12-04"),         # Saturday morning -> Friday
                       (datetime(2026, 12, 7, 6, 0, tzinfo=ET), None),                 # Monday morning: Friday's night ended Sat
                       (datetime(2026, 11, 26, 2, 0, tzinfo=ET), "2026-11-25"),        # Thanksgiving morning -> Wednesday
                       (datetime(2026, 11, 27, 2, 30, tzinfo=ET), None),               # v1.2 review m2: not Wednesday again
                       (datetime(2026, 11, 26, 20, 0, tzinfo=ET), None),               # Thanksgiving
                       (datetime(2026, 11, 27, 19, 45, tzinfo=ET), "2026-11-27")):     # early-close day
        got = night_session(when)
        if (got.isoformat() if got else None) != want:
            f.append(f"window: {when:%a %m-%d %H:%M} must be {want}, got {got}")
    s = date(2026, 12, 2)
    root = Path(tempfile.mkdtemp())
    for p in ("logs/summaries", "logs/swing", "logs/brief", "data/member_breadth", "data/engine_shadow",
              "data/m0t_paper", "data/leaders", "data/radar", "data/swing_engine", "logs/alerts"):
        (root / p).mkdir(parents=True)
    after, before = "2026-12-02T23:40:00+00:00", "2026-12-02T18:00:00+00:00"
    def write(p, j):
        (root / p).write_text(json.dumps(j))
    now = datetime(2026, 12, 2, 21, 0, tzinfo=ET)
    none_remote = lambda repo, path: None
    _yes = lambda d: True
    ok_remote = lambda repo, path: json.dumps({"generated_at": after})
    # 1. nothing published: the independent inputs launch; the swing brief, brief and downstream wait
    gh = FakeGH()
    p = run(now, gh, str(root), read_remote=none_remote, close_check=_yes)
    acts = {r["key"]: r["action"] for r in p["jobs"]}
    if [w for _, w, _ in gh.launched] != ["scheduled_logs.yml", "leader_screen.yml", "member_breadth.yml", "markets_bridge.yml",
                                            "market_radar.yml"]:
        f.append(f"empty night: the five independent PT inputs launch first: {gh.launched}")
    if ("PT", "market_radar.yml", {"scan": "false"}) not in gh.launched:
        f.append("v1.3: the radar is launched with scan=false (it picks its own scan days)")
    if gh.launched and gh.launched[0][2] != {"mode": "daily", "session": "2026-12-02"}:
        f.append(f"review B1: the daily log is launched with its session: {gh.launched[:1]}")
    if not acts["swing_brief"].startswith("wait (needs") or not acts["brief"].startswith("wait") \
            or not acts["engine_shadow"].startswith("wait"):
        f.append(f"review M2: the swing brief waits for its inputs; the brief and downstream wait: {acts}")
    if not acts["ma_daily"].startswith("report") or not acts["mf_poll"].startswith("report"):
        f.append(f"Markets / Money Flow are reported without a token: {acts}")
    if gh.issues:
        f.append("review M4: an evening pass does not open an issue just because a repo has no token")
    # 2. bridge, breadth and leaders in -> the swing brief launches
    write(f"logs/summaries/{s}_daily.meta.json", {"generated_at": after})
    write("data/member_breadth/latest.json", {"session": "2026-12-02", "generated_at": after, "indexes": {"spx": {"name": "S&P"}}})
    write("data/markets_summary.json", {"notes": "auto-published by the nightly job", "published_at": after})
    write("data/leaders/latest.json", {"session": "2026-12-02", "version": "v1.1"})
    write("data/rotation_summary.json", {"published_at": after})
    write("data/radar/latest.json", {"asof": "2026-12-01"})
    if done_radar(s, str(root)):
        f.append("v1.3: a radar dated by the previous bar is not done")
    write("data/radar/latest.json", {"asof": "2026-12-02", "generated_at": "2026-12-02T15:00:00+00:00"})
    if done_radar(s, str(root)):
        f.append("review M3: a radar run during the session (before the close) is not the session's radar")
    write("data/radar/latest.json", {"asof": "2026-12-02", "generated_at": after})
    gh2 = FakeGH(tokens=("PT", "MA", "MF"))
    run(now, gh2, str(root), read_remote=ok_remote, close_check=_yes)
    if [w for _, w, _ in gh2.launched] != ["swing_brief.yml"]:
        f.append(f"inputs in: the swing brief launches (and nothing else): {gh2.launched}")
    # 3. the swing brief's own done rule: healthy data and the session's leader list
    write(f"logs/swing/{s}_brief.meta.json", {"generated_at": after})
    write(f"logs/swing/{s}_brief.json", {"data_health": {"failed": True}, "leaders": {"session": "2026-12-02"}})
    if done_swing_brief(s, str(root)):
        f.append("review M3: a swing brief built on failed data is not done")
    write(f"logs/swing/{s}_brief.json", {"data_health": {}, "leaders": {"session": "2026-12-01"}})
    if done_swing_brief(s, str(root)):
        f.append("review M3: a swing brief on yesterday's leader list is not done")
    write(f"logs/swing/{s}_brief.json", {"data_health": {}, "leaders": {"session": "2026-12-02"}})
    if not done_swing_brief(s, str(root)):
        f.append("a healthy swing brief for the session is done")
    # 4. brief inputs in -> only the brief
    gh3 = FakeGH(tokens=("PT", "MA", "MF"))
    run(now, gh3, str(root), read_remote=ok_remote, close_check=_yes)
    if [w for _, w, _ in gh3.launched] != ["daily_brief.yml"]:
        f.append(f"swing brief in: only the brief is launched: {gh3.launched}")
    # bridge rules
    write("data/markets_summary.json", {"notes": "auto-published on Markets Dashboard render", "published_at": after})
    if done_markets_bridge(s, str(root)):
        f.append("a browser publish of the Markets bridge is not the nightly publish")
    write("data/markets_summary.json", {"notes": "auto-published by the nightly job", "published_at": before})
    if done_markets_bridge(s, str(root)):
        f.append("a bridge published before the close does not count")
    write("data/markets_summary.json", {"notes": "auto-published by the nightly job", "published_at": after})
    write("data/member_breadth/latest.json", {"session": "2026-12-02", "generated_at": after, "warning": "SPY stale",
                                              "indexes": {"spx": {"name": "S&P"}}})
    if done_member_breadth(s, str(root)):
        f.append("a member breadth file with a warning is not done")
    write("data/member_breadth/latest.json", {"session": "2026-12-02", "generated_at": after, "indexes": {"spx": {"name": "S&P"}}})
    # 5. complete brief -> downstream; the shadow's own rule is its last bar
    write(f"logs/brief/{s}_brief.json", {"generated_et": "Dec 02, 2026 08:10 PM EST", "model": {"available": True}, "data_health": [
        {"input": "Swing brief", "asof": "2026-12-02"}, {"input": "Daily log row", "asof": "2026-12-02"},
        {"input": "Markets bridge", "status": "OK"}]})
    write("data/engine_shadow/status.json", {"asof": "2026-12-02", "last_bar": "2026-12-01", "error": None})
    gh4 = FakeGH(tokens=("PT", "MA", "MF"))
    run(now, gh4, str(root), read_remote=ok_remote, close_check=_yes)
    if sorted(w for _, w, _ in gh4.launched) != ["alerts.yml", "engine_shadow.yml", "m0t_paper.yml", "swing_engine.yml"]:
        f.append(f"review M3 / v1.3: after a complete brief the shadow, M0-T, alerts and swing engine launch: {gh4.launched}")
    write("data/engine_shadow/status.json", {"asof": "2026-12-02", "last_bar": "2026-12-02", "error": None})
    write("data/m0t_paper/summary.json", {"asof": "2026-12-02"})
    write("logs/alerts/latest.json", {"generated_at": "2026-12-03T01:05:00+00:00"})       # 20:05 ET: before the brief
    if done_alerts(s, str(root)):
        f.append("v1.3: alerts that ran before the session's brief are not done")
    write("logs/alerts/latest.json", {"generated_at": "2026-12-03T01:12:00+00:00"})
    write("data/swing_engine/latest.json", {"latest_brief": "2026-12-02", "price_date": "2026-12-01"})
    if done_swing_engine(s, str(root)):
        f.append("v1.3: a swing engine book on the previous price bar is not done")
    write("data/swing_engine/latest.json", {"latest_brief": "2026-12-02", "price_date": "2026-12-02"})
    if not (done_alerts(s, str(root)) and done_swing_engine(s, str(root))):
        f.append("v1.3: alerts after the brief and a swing engine book on the session's bar are done")
    # 6. queued run, the cap, a failed listing, an earlier session's launches
    write(f"logs/brief/{s}_brief.json", {"model": {"available": True, "pending": True}, "data_health": []})
    busy = FakeGH(runs={("PT", "daily_brief.yml"): [{"status": "in_progress", "event": "workflow_run", "createdAt": after}]},
                  tokens=("PT", "MA", "MF"))
    run(now, busy, str(root), read_remote=ok_remote, close_check=_yes)
    if busy.launched:
        f.append("a job with a run in progress is not launched again")
    capped = FakeGH(runs={("PT", "daily_brief.yml"): [{"status": "completed", "event": "workflow_dispatch", "createdAt": after}] * 2},
                    tokens=("PT", "MA", "MF"))
    pc = run(now, capped, str(root), read_remote=ok_remote, close_check=_yes)
    if capped.launched or not capped.issues:
        f.append(f"after {MAX_DISPATCH} re-launches: no more launches, one issue ({capped.launched}, {capped.issues})")
    blind = FakeGH(runs={("PT", "daily_brief.yml"): None}, tokens=("PT", "MA", "MF"))
    run(now, blind, str(root), read_remote=ok_remote, close_check=_yes)
    if blind.launched:
        f.append("review M5: when its runs cannot be listed, a job is not launched")
    old = FakeGH(runs={("PT", "daily_brief.yml"): [{"status": "completed", "event": "workflow_dispatch",
                                                     "createdAt": "2026-12-01T23:00:00+00:00"}] * 2}, tokens=("PT", "MA", "MF"))
    run(now, old, str(root), read_remote=ok_remote, close_check=_yes)
    if old.launched != [("PT", "daily_brief.yml", {})]:
        f.append("re-launches from an earlier session do not count against this one")
    # 7. morning: re-launch and escalate; no-token repos are escalated then
    morning = FakeGH(tokens=("PT",))
    run(datetime(2026, 12, 3, 7, 45, tzinfo=ET), morning, str(root), read_remote=none_remote, close_check=_yes)
    if not morning.launched or not morning.issues:
        f.append("a 07:45 pass both re-launches and escalates")
    quiet = FakeGH(tokens=("PT", "MA", "MF"))
    po = run(datetime(2026, 12, 3, 11, 0, tzinfo=ET), quiet, str(root), read_remote=ok_remote, close_check=_yes)
    if quiet.launched or quiet.issues or po["session"] is not None:
        f.append("outside the window the watchdog does nothing")
    dry = FakeGH(tokens=("PT", "MA", "MF"))
    run(now, dry, str(root), dry=True, read_remote=ok_remote, close_check=_yes)
    if dry.launched or dry.issues:
        f.append("a dry run launches nothing and opens nothing")
    # v1.1: no launches while Yahoo's session close is blank or unreadable; a 07:45 pass still escalates
    for chk, want in ((lambda d: False, "Yahoo has not posted"), (lambda d: None, "could not be read")):
        g = FakeGH(tokens=("PT", "MA", "MF"))
        pp = run(now, g, str(root), read_remote=ok_remote, close_check=chk)
        if g.launched or not any(want in r["action"] for r in pp["jobs"]) or g.issues:
            f.append(f"v1.1: with the close {want!r}, nothing launches and no evening issue: {g.launched}, {g.issues}")
    gm = FakeGH(tokens=("PT", "MA", "MF"))
    run(datetime(2026, 12, 3, 7, 45, tzinfo=ET), gm, str(root), read_remote=ok_remote, close_check=lambda d: False)
    if gm.launched or not gm.issues:
        f.append("v1.1: a 07:45 pass with the close still missing escalates without launching")
    import pandas as _pd
    ix = _pd.to_datetime(["2026-12-01", "2026-12-02"])
    good = lambda t: _pd.DataFrame({"Close": [739.05, 738.86]}, index=ix)
    blank = lambda t: _pd.DataFrame({"Close": [739.05, float("nan")]}, index=ix)
    old = lambda t: _pd.DataFrame({"Close": [739.05]}, index=ix[:1])
    if (yahoo_close_posted(s, good), yahoo_close_posted(s, blank), yahoo_close_posted(s, old),
            yahoo_close_posted(s, lambda t: (_ for _ in ()).throw(ConnectionError()))) != (True, False, False, None):
        f.append("v1.1: yahoo_close_posted reads posted / blank / missing / unreadable")
    # v1.1: a browser re-publish of the bridge after the brief completed is not "missing"
    write(f"logs/brief/{s}_brief.json", {"generated_et": "Dec 02, 2026 08:10 PM EST", "model": {"available": True}, "data_health": [
        {"input": "Swing brief", "asof": "2026-12-02"}, {"input": "Daily log row", "asof": "2026-12-02"},
        {"input": "Markets bridge", "status": "OK"}]})
    write("data/markets_summary.json", {"notes": "auto-published on Markets Dashboard render", "published_at": after})
    if not done_markets_bridge(s, str(root)):
        f.append("v1.1: once the brief is complete, a browser re-publish of the bridge is not 'missing'")
    # ── v1.2 (review M3): the safety rules themselves ──
    write("data/markets_summary.json", {"notes": "auto-published by the nightly job", "published_at": after})
    write(f"logs/brief/{s}_brief.json", {"model": {"available": True, "pending": True}, "data_health": [
        {"input": "Swing brief", "asof": "2026-12-02"}, {"input": "Daily log row", "asof": "2026-12-02"},
        {"input": "Markets bridge", "status": "OK"}]})
    if done_brief(s, str(root)):
        f.append("v1.2: a brief whose model book is still pending is not done")
    q = FakeGH(runs={("PT", "daily_brief.yml"): [{"status": "queued", "event": "workflow_run", "createdAt": after}]},
               tokens=("PT", "MA", "MF"))
    run(now, q, str(root), read_remote=ok_remote, close_check=_yes)
    if q.launched:
        f.append("v1.2: a job with a QUEUED run is not launched again")
    twins = FakeGH(runs={("PT", "daily_brief.yml"): [{"status": "completed", "event": e, "createdAt": after}
                                                    for e in ("schedule", "workflow_run", "schedule", "workflow_run")]},
                   tokens=("PT", "MA", "MF"))
    pt_ = run(now, twins, str(root), read_remote=ok_remote, close_check=_yes)
    if twins.launched != [("PT", "daily_brief.yml", {})] or twins.issues:
        f.append(f"v1.2: scheduled / workflow_run runs are not re-launches: {twins.launched}, {twins.issues}")
    pre = FakeGH(runs={("PT", "daily_brief.yml"): [{"status": "completed", "event": "workflow_dispatch",
                                                     "createdAt": "2026-12-02T15:00:00+00:00"}] * 2}, tokens=("PT", "MA", "MF"))
    run(now, pre, str(root), read_remote=ok_remote, close_check=_yes)
    if pre.launched != [("PT", "daily_brief.yml", {})]:
        f.append("v1.2: dispatches earlier on the session's day, before the close, are not re-launches")
    write(f"logs/brief/{s}_brief.json", {"generated_et": "Dec 02, 2026 08:10 PM EST", "model": {"available": True}, "data_health": [
        {"input": "Swing brief", "asof": "2026-12-02"}, {"input": "Daily log row", "asof": "2026-12-02"},
        {"input": "Markets bridge", "status": "OK"}]})
    # exact session inputs for every job that takes one
    root2 = Path(tempfile.mkdtemp())
    for p_ in ("logs/summaries", "logs/swing", "logs/brief", "data/member_breadth", "data/leaders"):
        (root2 / p_).mkdir(parents=True)
    for p_, j_ in (("data/member_breadth/latest.json", {"session": "2026-12-02", "generated_at": after, "indexes": {"spx": {"name": "S&P"}}}),
                   ("data/markets_summary.json", {"notes": "auto-published by the nightly job", "published_at": after}),
                   ("data/leaders/latest.json", {"session": "2026-12-02", "version": "v1.1"})):
        (root2 / p_).write_text(json.dumps(j_))
    allk = FakeGH(tokens=("PT", "MA", "MF"))
    run(now, allk, str(root2), read_remote=none_remote, close_check=_yes)
    got = {(r_, w_): i_ for r_, w_, i_ in allk.launched}
    for k_, want_ in ((("PT", "scheduled_logs.yml"), {"mode": "daily", "session": "2026-12-02"}),
                      (("MA", "scheduled_logs.yml"), {"mode": "daily", "session": "2026-12-02"}),
                      (("PT", "swing_brief.yml"), {"session": "2026-12-02"})):
        if got.get(k_) != want_:
            f.append(f"v1.2: {k_} must be launched with {want_}, got {got.get(k_)}")
    early = FakeGH(tokens=("PT",))
    run(datetime(2026, 12, 3, 7, 0, tzinfo=ET), early, str(root2), read_remote=none_remote, close_check=_yes)
    if early.issues:
        f.append("v1.2: a 07:00 pass does not escalate (from 07:30 only)")
    ix2 = _pd.to_datetime(["2026-12-02"])
    per = lambda t: _pd.DataFrame({"Close": [738.86 if t == "SPY" else float("nan")]}, index=ix2)
    if yahoo_close_posted(s, per) is not False:
        f.append("v1.2: a blank QQQ close with a good SPY is not 'posted'")
    two = lambda t: _pd.DataFrame({"Close": [738.86, float("nan")]}, index=_pd.to_datetime(["2026-12-02", "2026-12-02"]))
    if yahoo_close_posted(s, two) is not False:
        f.append("v1.2: the newest row for the session decides (a later blank row is not posted)")
    if "not checked" not in render({"session": "2026-12-02", "now_et": "x", "jobs": [], "close_posted": None}):
        f.append("v1.2: render says 'not checked' when nothing needed the close")
    # v1.2 (second review m1): the real GitHub.runs() keeps this session's dispatches visible behind a burst
    global _gh
    _real_gh = _gh
    class _R:
        def __init__(self, rc, out): self.returncode, self.stdout, self.stderr = rc, out, ""
    burst = [{"databaseId": 100 + i, "status": "completed", "event": "workflow_run", "createdAt": after} for i in range(30)]
    disp = [{"databaseId": 7, "status": "completed", "event": "workflow_dispatch", "createdAt": after},
            {"databaseId": 8, "status": "completed", "event": "workflow_dispatch", "createdAt": after}]
    try:
        _gh = lambda args, token=None: _R(0, json.dumps(disp if "--event" in args else burst))
        rr = GitHub().runs("PT", "daily_brief.yml")
        if sum(1 for x in (rr or []) if x.get("event") == "workflow_dispatch") != 2:
            f.append("v1.2: GitHub.runs() must see the session's dispatches behind 30 workflow_run firings")
        _gh = lambda args, token=None: _R(1 if "--event" in args else 0, json.dumps(burst))
        if GitHub().runs("PT", "daily_brief.yml") is not None:
            f.append("v1.2: a failed dispatch listing means 'could not list' (None)")
    finally:
        _gh = _real_gh
    if "Watchdog — session 2026-12-02" not in render(pc):
        f.append("render")
    # v1.4 (N142): intraday-watch coverage
    class _IW:
        def __init__(self, runs):
            self._r, self.issues = runs, []
        def runs(self, repo, wf):
            return self._r if (repo, wf) == ("PT", INTRADAY_WF) else []
        def open_issue(self, title, body):
            self.issues.append(title); return True, "opened"
        def list_issues(self):
            return []
    _s = date(2026, 12, 10)                                 # EST: 9:30 = 14:30Z, close 16:00 = 21:00Z
    _run = lambda ts, c="success": {"createdAt": ts, "conclusion": c, "status": "completed"}
    if intraday_coverage(_s, _IW([_run("2026-12-10T15:05:00Z")]))["state"] != "ok":
        f.append("v1.4: a run at 10:05 ET counts")
    for ts, why in (("2026-12-10T14:29:00Z", "09:29 ET is before the open"), ("2026-12-10T21:00:00Z", "16:00 ET is the close"),
                    ("2026-12-11T03:00:00Z", "a late night run"), ("2026-12-09T15:05:00Z", "the previous session")):
        if intraday_coverage(_s, _IW([_run(ts)]))["state"] != "missed":
            f.append(f"v1.4: {why} does not count")
    for _c in ("failure", "cancelled", "timed_out", "startup_failure"):
        if intraday_coverage(_s, _IW([_run("2026-12-10T15:05:00Z", _c)]))["state"] != "missed":
            f.append(f"v1.4: a {_c} run does not count")
    class _Boom(_IW):
        def open_issue(self, title, body):
            raise TimeoutError("gh hung")
    if "issue not opened" not in str(intraday_report("2026-12-10", _Boom([])).get("issue")):
        f.append("v1.4: a failing issue call is recorded, never raised")
    if intraday_coverage(_s, _IW([dict(_run("2026-12-10T20:59:00Z"), conclusion=None, status="in_progress")]))["state"] != "ok":
        f.append("v1.4: a run still in progress at 15:59 ET counts")
    if intraday_coverage(_s, type("N", (), {"runs": lambda self, r, w: None})())["state"] != "unknown":
        f.append("v1.4: a failed listing is 'unknown', never 'missed'")
    if intraday_coverage(date(2026, 11, 27), _IW([_run("2026-11-27T18:05:00Z")]))["state"] != "missed":
        f.append("v1.4: early close (11-27, 13:00 ET): a 13:05 ET run is after the close")
    _g = _IW([])
    r1, r2 = intraday_report("2026-12-10", _g), intraday_report("2026-12-10", _g, dry=True)
    if r1["state"] != "missed" or len(_g.issues) != 1 or r2.get("issue") != "dry run" or "no run in market hours" not in r1["md"]:
        f.append(f"v1.4: a missed session opens one issue (none on a dry run): {r1} {_g.issues}")
    _g = _IW([_run("2026-12-10T17:05:00Z")])
    if intraday_report("2026-12-10", _g)["state"] != "ok" or _g.issues:
        f.append("v1.4: a covered session opens no issue")
    if intraday_report(None, _IW([]))["state"] != "none":
        f.append("v1.4: outside the window there is nothing to report")
    # v1.5 (N162): mention, one issue per title, close when cleared, reopen only what the watchdog closed
    class _Api:
        """A small GitHub: enough of `gh` for list / create / patch."""
        def __init__(self, items=(), can_list=True):
            self.items, self.can_list, self.mail = [dict(i) for i in items], can_list, 0
        def __call__(self, args, token=None):
            if args[0] == "api" and "-X" not in args:
                if self.can_list == "timeout":
                    raise subprocess.TimeoutExpired("gh", 60)
                return _R(0 if self.can_list else 1, json.dumps(self.items))
            if args[0] == "api" and args[2] == "POST":
                self.mail += f"@{OWNER}" in args[-1]
            elif args[0] == "api":
                it = next(i for i in self.items if i["number"] == int(args[3].rsplit("/", 1)[1]))
                it.update(x.split("=", 1) for x in args[5::2])
            if args[:2] == ["issue", "create"]:
                g_ = lambda k: args[args.index(k) + 1]
                self.items.insert(0, {"number": len(self.items) + 1, "title": g_("--title"), "body": g_("--body"), "state": "open"})
                self.mail += 1
            return _R(0, "ok")
    try:
        T_ = CHAIN_TITLE + "2026-12-22"
        _gh = api = _Api()
        if not GitHub().open_issue(T_, "b")[0] or not api.items[0]["body"].startswith(f"@{OWNER}\n"):
            f.append("v1.5: an issue must @mention the owner, or GitHub sends no email")
        if GitHub().open_issue(T_, "b") != (True, "already open") or api.mail != 1:
            f.append("v1.5: the same problem must not open a second issue")
        if clear_issues(GitHub(), CHAIN_TITLE, "2026-12-21") or clear_issues(GitHub(), CHAIN_TITLE, "2026-12-23") != [1] \
                or api.items[0]["state"] != "closed" or f"@{OWNER}" not in api.items[0]["body"]:
            f.append(f"v1.5: a cleared session closes its issue, an earlier one does not: {api.items}")
        if "reopened" not in GitHub().open_issue(T_, "again")[1] or api.items[0]["state"] != "open" or CLEARED in api.items[0]["body"]:
            f.append("v1.5: a problem that comes back reopens its issue")
        if api.mail != 2:
            f.append("v1.5: a reopened issue is emailed too")
        api.items[0].update(state="closed", body=CLEARED)
        for slow_ in (True, False):
            def _down(args, token=None):
                if "POST" in args and slow_:
                    raise subprocess.TimeoutExpired("gh", 60)
                return _R(1, "") if "POST" in args else api(args, token)
            _gh = _down
            if GitHub().open_issue(T_, "b")[0] or api.items[0]["state"] != "closed":
                f.append("v1.5: if the 'it is back' comment fails, the issue stays closed so the next pass tries again")
        _gh = api
        api.items[0].update(body="x")
        api.items[0]["state"] = "closed"
        if "closed by hand" not in GitHub().open_issue(T_, "b")[1] or api.mail != 2 or api.items[0]["state"] != "closed":
            f.append("v1.5: an issue Matt closed stays closed")
        for bad_ in (False, "timeout"):
            _gh = api = _Api(can_list=bad_)
            if not GitHub().open_issue(T_, "b")[0] or api.mail != 1 or clear_issues(GitHub(), CHAIN_TITLE, "2026-12-30"):
                f.append("v1.5: when issues cannot be listed, open anyway and close nothing")
    finally:
        _gh = _real_gh
    if title_session("[CLOSE_GUARD] x 2026-12-22", CHAIN_TITLE) or title_session(CHAIN_TITLE + "soon", CHAIN_TITLE):
        f.append("v1.5: only this kind of issue, with a date, is matched")
    _bd = lambda: [{"number": 42, "title": CHAIN_TITLE + "2026-12-22", "state": "open", "body": ""},
                   {"number": 24, "title": INTRADAY_TITLE + "2026-12-10", "state": "open", "body": ""}]
    _jobs = lambda d: [{"key": "a", "label": "A", "repo": "PT", "done": d, "action": "wait"}]
    for d_, want_ in ((True, "closed"), (False, "open")):
        g5 = FakeGH(); g5.board = _bd()
        p5 = escalate({"session": "2026-12-28", "now_et": "x", "jobs": _jobs(d_)}, datetime(2026, 12, 29, 0, 40, tzinfo=timezone.utc), g5)
        if g5.board[0]["state"] != want_ or g5.board[1]["state"] != "open" or bool(p5.get("cleared")) != d_:
            f.append(f"v1.5: a complete chain ({d_}) closes chain issues only: {g5.board}")
    g5 = FakeGH({("PT", INTRADAY_WF): [_run("2026-12-28T15:05:00Z")]}); g5.board = _bd()
    if "#24" not in intraday_report("2026-12-28", g5)["md"] or g5.board[0]["state"] != "open":
        f.append("v1.5: the watch running again closes the missed-watch issue only")
    g5.board = _bd()
    intraday_report("2026-12-28", g5, dry=True)
    if g5.board[1]["state"] != "open":
        f.append("v1.5: a dry run closes nothing")
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r = selftest()
        print(json.dumps(r, indent=2, default=str))
        sys.exit(0 if r["ok"] else 1)
    rounds = follow(mt.now_et, GitHub(), dry="--dry-run" in sys.argv)
    md = render_rounds(rounds)
    _iw = intraday_report((rounds[-1] if rounds else {}).get("session"), GitHub(), dry="--dry-run" in sys.argv)
    if _iw.get("md"):
        md += "\n" + _iw["md"] + "\n"
    print(md)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write(md)
    sys.exit(0)
