"""
chain_watchdog.py  (v1.2 — 2026-12-03; named so it never shadows the pip package "watchdog" that Streamlit imports)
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
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Callable, Optional

import market_time as mt

VERSION = "1.2"
OWNER = "timothylundeen2008-web"
REPOS = {"PT": f"{OWNER}/portfolio-tracker", "MA": f"{OWNER}/Mechanically-Architected", "MF": f"{OWNER}/Money_Flow"}
START = time(19, 30)            # on the session's own day: every job's own cron + 45 min (swing brief 18:45)
STOP = time(8, 45)              # the next morning; the jobs' gates stop accepting the session at 09:00
ESCALATE_FROM = time(7, 30)     # morning passes escalate anything still missing
MAX_DISPATCH = 2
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
    return (((dh.get("Swing brief") or {}).get("asof") or "") >= d
            and ((dh.get("Daily log row") or {}).get("asof") or "") == d
            and bool(m.get("available")) and not m.get("pending")
            and (dh.get("Markets bridge") or {}).get("status") == "OK")


def done_engine_shadow(s, root="."):
    j = _load(f"{root}/data/engine_shadow/status.json")
    return j.get("last_bar") == s.isoformat() and not j.get("error")


def done_m0t_paper(s, root="."):
    return _load(f"{root}/data/m0t_paper/summary.json").get("asof") == s.isoformat()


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
    ("swing_brief", "PT", "swing_brief.yml", {"session": "{s}"}, done_swing_brief, ("markets_bridge", "member_breadth", "leaders"),
     "Swing Desk brief"),
    ("brief", "PT", "daily_brief.yml", {}, done_brief, ("daily_log", "swing_brief", "markets_bridge"), "Consolidated brief"),
    ("engine_shadow", "PT", "engine_shadow.yml", {}, done_engine_shadow, ("brief",), "Engine shadow"),
    ("m0t_paper", "PT", "m0t_paper.yml", {}, done_m0t_paper, ("brief",), "M0-T paper record"),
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
                     "--json", "databaseId,status,event,createdAt"], tok)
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

    def open_issue(self, title: str, body: str) -> tuple:
        lst = _gh(["issue", "list", "-R", REPOS["PT"], "--state", "open", "--search", f'"{title}" in:title',
                   "--json", "title"], _token_for("PT"))
        try:
            if lst.returncode == 0 and any(i.get("title") == title for i in json.loads(lst.stdout)):
                return True, "already open"
        except Exception:
            pass
        for lab in ("watchdog", "alert"):          # create if missing; never recolour an existing label
            _gh(["label", "create", lab, "-R", REPOS["PT"], "--color", "B60205"], _token_for("PT"))
        r = _gh(["issue", "create", "-R", REPOS["PT"], "--title", title, "--body", body,
                 "--label", "watchdog", "--label", "alert"], _token_for("PT"))
        return r.returncode == 0, (r.stderr or r.stdout).strip()[:200]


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
         close_check: Optional[Callable] = None) -> dict:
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
        waiting = [k for k in needs if not status[k]]
        if waiting:
            row["action"] = f"wait (needs {', '.join(waiting)})"; rows.append(row); continue
        if posted is None:                       # checked once per pass, only when something needs launching
            posted = (close_check or yahoo_close_posted)(s)
            posted = "unknown" if posted is None else posted
        if posted is not True:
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
        close_check: Optional[Callable] = None) -> dict:
    p = plan(now, gh, root, read_remote, close_check)
    if p["session"] is None:
        return p
    for row in p["jobs"]:
        if row["action"] == "dispatch":
            if dry:
                row["result"] = "dry run"
                continue
            inputs = {k: v.format(s=p["session"]) for k, v in next(j[3] for j in JOBS if j[0] == row["key"]).items()}
            ok, msg = gh.dispatch(row["repo"], row["workflow"], inputs)
            row["result"] = "launched" if ok else f"launch FAILED: {msg}"
    missing = [r for r in p["jobs"] if not r["done"]]
    late = mt.to_et(now).time() >= ESCALATE_FROM and mt.to_et(now).time() < STOP
    stuck = [r for r in missing if r["action"].startswith("give up") or "FAILED" in r.get("result", "")]
    if missing and (stuck or late):
        title = f"WATCHDOG: nightly chain incomplete for session {p['session']}"
        body = "\n".join([f"Session **{p['session']}**, pass at {p['now_et']} ET.", "",
                          "| Job | Repo | Action |", "|---|---|---|"]
                         + [f"| {r['label']} | {r['repo']} | {r['action']} {r.get('result', '')} |" for r in missing]
                         + ["", "Re-launch any job by hand from its Actions page before 08:45 ET, naming the session "
                                "where the job offers a 'session' box (checklist logs, swing brief). After that the "
                                "session cannot be captured cleanly: the next session's prices are trading."])
        p["issue"] = "dry run" if dry else gh.open_issue(title, body)
    return p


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
    return "\n".join(L) + "\n"


# ── selftest ────────────────────────────────────────────────────────────────

class FakeGH:
    def __init__(self, runs=None, tokens=("PT",)):
        self._runs, self.tokens, self.launched, self.issues = runs or {}, set(tokens), [], []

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


def selftest() -> dict:
    import tempfile
    f = []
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
              "data/m0t_paper", "data/leaders"):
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
    if [w for _, w, _ in gh.launched] != ["scheduled_logs.yml", "leader_screen.yml", "member_breadth.yml", "markets_bridge.yml"]:
        f.append(f"empty night: the four independent PT inputs launch first: {gh.launched}")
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
    write(f"logs/brief/{s}_brief.json", {"model": {"available": True}, "data_health": [
        {"input": "Swing brief", "asof": "2026-12-02"}, {"input": "Daily log row", "asof": "2026-12-02"},
        {"input": "Markets bridge", "status": "OK"}]})
    write("data/engine_shadow/status.json", {"asof": "2026-12-02", "last_bar": "2026-12-01", "error": None})
    gh4 = FakeGH(tokens=("PT", "MA", "MF"))
    run(now, gh4, str(root), read_remote=ok_remote, close_check=_yes)
    if sorted(w for _, w, _ in gh4.launched) != ["engine_shadow.yml", "m0t_paper.yml"]:
        f.append(f"review M3: a shadow that booked nothing for the session is relaunched with the M0-T record: {gh4.launched}")
    write("data/engine_shadow/status.json", {"asof": "2026-12-02", "last_bar": "2026-12-02", "error": None})
    write("data/m0t_paper/summary.json", {"asof": "2026-12-02"})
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
    write(f"logs/brief/{s}_brief.json", {"model": {"available": True}, "data_health": [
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
    write(f"logs/brief/{s}_brief.json", {"model": {"available": True}, "data_health": [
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
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r = selftest()
        print(json.dumps(r, indent=2, default=str))
        sys.exit(0 if r["ok"] else 1)
    p = run(mt.now_et(), GitHub(), dry="--dry-run" in sys.argv)
    md = render(p)
    print(md)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write(md)
    sys.exit(0)
