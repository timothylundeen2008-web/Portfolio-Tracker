"""mix_panel.py  (v1.0 — 2026-12-22)
────────────────────────────────────
The Book B tab: see, preview and change YOUR MIX. Book A (the O11 model book) is shown for comparison only and
cannot be changed here. Spec: claude/book_b_spec_2026-12-22.md. Model portfolio, no real money.

A change needs the PIN (Streamlit secret MIX_PIN; never in the code or the repository) and counts only when GitHub
confirms the save of data/mix_settings.json. The write carries the version it read, so a second tab cannot overwrite
the first. Five wrong PINs lock the switch for 15 minutes for everyone.

Run:  python mix_panel.py --selftest
"""
from __future__ import annotations

import base64
import hmac
import json
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

import mix_book as mb

VERSION = "v1.0"
PATH = "data/mix_settings.json"
MAX_WRONG, LOCK_SECONDS = 5, 15 * 60
CACHE_SECONDS = 60
ORDER = ("O11", "CORE", "GROW", "STEADY", "OFF")
# trial 72's resampling: 20 years, $100k + $300 a month, before inflation, engine returns cut by 1.5 points a year
FACTS = {
    "O11": ("49%", "$778k", "$415k", "Book A's engine; missed one test bar"),
    "CORE": ("8%", "$721k", "$457k", "NOT PASSED. Picked after trial 72 failed"),
    "GROW": ("30%", "$837k", "$479k", "NOT PASSED. Failed trial 69"),
    "STEADY": ("5%", "$672k", "$440k", "NOT PASSED. Failed trial 70"),
    "OFF": ("—", "—", "—", "Not a strategy: all T-bills"),
}


# ── PIN ─────────────────────────────────────────────────────────────────────

class Gate:
    """One counter for every visitor (a page refresh must not reset it)."""

    def __init__(self):
        self.lock, self.wrong, self.until = threading.Lock(), 0, 0.0

    def wait(self, now: float) -> int:
        return max(0, int(self.until - now + 0.999))

    def check(self, given: str, pin: Optional[str], now: float) -> tuple:
        with self.lock:
            pin = str(pin or "").strip()
            if not pin:
                return False, "No PIN is set, so the switch is locked. Add MIX_PIN to the app's secrets."
            if self.wait(now):
                return False, f"Locked after {MAX_WRONG} wrong PINs. Try again in {self.wait(now) // 60 + 1} minutes."
            if hmac.compare_digest(str(given).strip().encode(), pin.encode()):
                self.wrong = 0
                return True, ""
            self.wrong += 1
            if self.wrong >= MAX_WRONG:
                self.wrong, self.until = 0, now + LOCK_SECONDS
                return False, f"Wrong PIN. The switch is now locked for {LOCK_SECONDS // 60} minutes."
            return False, f"Wrong PIN. {MAX_WRONG - self.wrong} tries left."


# ── settings on GitHub ──────────────────────────────────────────────────────

UNKNOWN = "UNKNOWN: "


class Store:
    """Strict reads and writes: a failed read is never 'empty', a failed write is never 'saved'."""

    def __init__(self, token: str, repo: str, branch: str = "main", http=None):
        import requests
        self.http = http or requests
        self.url = f"https://api.github.com/repos/{repo}/contents/{PATH}"
        self.h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                  "X-GitHub-Api-Version": "2022-11-28", "Cache-Control": "no-cache"}
        self.branch, self.pause = branch, 0 if http else 2

    def read(self) -> tuple:
        """(events, sha, error)"""
        try:
            r = self.http.get(self.url, headers=self.h, params={"ref": self.branch}, timeout=20)
            if r.status_code == 404:
                return [], None, None
            if r.status_code != 200:
                return [], None, f"GitHub answered {r.status_code}"
            j = r.json()
            ev, err = mb.parse_settings(base64.b64decode(j["content"]).decode("utf-8"))
            return ev, j["sha"], err
        except Exception as e:
            return [], None, f"could not reach GitHub ({type(e).__name__})"

    def _landed(self, events: list, why: str) -> Optional[str]:
        """After an unclear answer: did the save land? None = yes, else UNKNOWN."""
        time.sleep(self.pause)
        got, _s, err = self.read()
        if not err and got[:len(events)] == events:
            return None
        return UNKNOWN + why                            # a slow save can still land after this read: never say 'no'

    def write(self, events: list, sha: Optional[str], message: str, retry: bool = True) -> Optional[str]:
        """None when GitHub confirms the save, else the reason (starting with UNKNOWN when it may have landed)."""
        body = {"message": message, "branch": self.branch,
                "content": base64.b64encode((json.dumps({"events": events}, indent=2) + "\n").encode()).decode()}
        if sha:
            body["sha"] = sha
        try:
            r = self.http.put(self.url, headers=self.h, json=body, timeout=20)
        except Exception as e:
            return self._landed(events, f"could not reach GitHub ({type(e).__name__})")
        if r.status_code in (200, 201):
            return None
        if r.status_code >= 500:
            return self._landed(events, f"GitHub answered {r.status_code}")
        if r.status_code in (409, 422):
            got, s2, err = self.read()                  # another file's commit can also cause this: retry once if ours is unmoved
            if retry and not err and got == events[:-1]:
                return self.write(events, s2, message, retry=False)
            if err:
                return f"GitHub refused the save and the setting could not be re-read ({err})"
            if got == events[:-1]:
                return "GitHub was busy with another save; nothing was changed, try again in a minute"
            return "the setting was changed somewhere else a moment ago; reload and check it first"
        return f"GitHub answered {r.status_code}"


def engage(store: Store, seen: list, mix: str, countdown: bool, reason: str, now: datetime, traded: list = ()) -> tuple:
    """(new events, error). `seen` is the log the preview was built from: if it moved, nothing is written."""
    cur, sha, err = store.read()
    err = err or mb.rewritten(cur, list(traded))        # the nightly job would refuse this log: so does the switch
    if err:
        return seen, err
    if cur != seen:
        return cur, "the setting was changed somewhere else since this page loaded; check it and confirm again"
    if cur and (cur[-1]["mix"], cur[-1]["countdown"]) == (mix, countdown):
        return cur, "that is already the setting"
    e = {"at": now.astimezone(timezone.utc).isoformat(timespec="seconds"), "mix": mix, "countdown": bool(countdown),
         "end": mb.END_DATE, "reason": str(reason or "").strip()[:200]}
    new = cur + [e]
    _, bad = mb.parse_settings(json.dumps({"events": new}))
    if bad:
        return cur, bad
    err = store.write(new, sha, f"book B: {mb.MIX_WORDS[mix]}, countdown {'on' if countdown else 'off'}")
    return (cur, err) if err else (new, None)


# ── what the page shows (pure) ──────────────────────────────────────────────

def next_session(after: date) -> date:
    import market_time as mt
    d = after + timedelta(days=1)
    while not mt.is_trading_day(d):
        d += timedelta(days=1)
    return d


def pending(events: list, status: Optional[dict]) -> Optional[dict]:
    """The last confirmed setting when the book has not traded it yet."""
    if not events:
        return None
    b = (status or {}).get("book_b") or {}
    return None if b.get("event_at") == events[-1]["at"] else events[-1]


def untraded_before(events: list, status: Optional[dict], trade_day: date) -> Optional[dict]:
    """The change the book will be holding just before trade_day, if it has not been booked yet."""
    import market_time as mt
    e = mb.active_event(events, mt.last_trading_day(trade_day - timedelta(days=1)))
    done = ((status or {}).get("book_b") or {}).get("event_at")
    return e if e and e["at"] != done else None


def preview(status: dict, mix: str, countdown: bool, trade_day: date, pend: Optional[dict] = None) -> dict:
    """Holdings now and after, and the trade between them, at the last close's targets. `pend` is an untraded
    change that trades BEFORE trade_day (untraded_before): the book will start from it."""
    b = status.get("book_b") or {}
    val = float(b.get("value") or mb.START_USD)
    before = {k: float(v) for k, v in (b.get("held") or {"SGOV": 100.0}).items()}
    books = {p: status["parts"][p]["book_next"] for p in mb.PARTS}
    from_pending = pend is not None
    first = next_session(mb.event_day(pend)) if pend else None
    if from_pending:
        before = mb.look_through(mb.weights_for(pend["mix"], pend["countdown"], pend["end"], first), books)
    parts = mb.weights_for(mix, countdown, mb.END_DATE, trade_day)
    after = mb.look_through(parts, books)
    t = mb.turnover(before, after)
    rows = [{"Fund": k, "Now %": round(before.get(k, 0.0), 1), "After %": round(after.get(k, 0.0), 1),
             "Trade $": round(val * (after.get(k, 0.0) - before.get(k, 0.0)) / 100)}
            for k in sorted(set(before) | set(after), key=lambda k: (-after.get(k, 0.0), k))]
    return {"rows": rows, "parts": parts, "turnover_pct": round(t, 1), "cost_usd": round(val * t / 100 * mb.COST_BPS / 1e4, 2),
            "value": val, "from_pending": from_pending}


def stale(status: Optional[dict], expected: Optional[date]) -> Optional[str]:
    if status and status.get("error") and not status.get("parts"):
        return f"The nightly job failed ({status['error']}). The switch opens after its first good run."
    if not status or not status.get("parts"):
        return "The nightly job has not produced Book B's holdings yet. The switch opens after its first good run."
    if status.get("error"):
        return f"The last nightly run failed ({status['error']}). Holdings below are from the {status.get('last_bar')} close."
    if expected and status.get("last_bar") and status["last_bar"] < expected.isoformat():
        return f"Holdings below are from the {status['last_bar']} close; the {expected} session is not booked yet."
    return None


# ── page ────────────────────────────────────────────────────────────────────

def _secret(st, name: str) -> Optional[str]:
    import os
    try:
        if name in st.secrets:
            return str(st.secrets[name])
    except Exception:
        pass
    return os.environ.get(name)


def _default_store() -> Optional[Store]:
    import storage_backend as sb
    tok, repo = sb._cfg("GITHUB_TOKEN"), sb._cfg("GITHUB_REPO")
    return Store(tok, repo, sb._cfg("GITHUB_BRANCH", "main")) if tok and repo else None


def _events(st, store: Optional[Store], root: Path, now: float) -> tuple:
    c = st.session_state.get("bb_cache")
    if c and now - c[0] < CACHE_SECONDS:
        return c[1], c[2]
    if store:
        ev, _sha, err = store.read()
    else:
        p = root / PATH
        ev, err = mb.parse_settings(p.read_text() if p.exists() else None)
    if not err:
        st.session_state["bb_cache"] = (now, ev, err)
    return ev, err


def render(st, root: Path = Path("."), store: Optional[Store] = None, gate: Optional[Gate] = None,
           now: Callable = lambda: datetime.now(timezone.utc)) -> None:
    import market_time as mt
    if gate is None:
        gate = st.cache_resource(show_spinner=False)(_shared_gate)()
    if store is None:
        store = _default_store()
    t = now()
    status = mb._read_json(root / "data/mix_book/status.json")
    shadow = mb._read_json(root / "data/engine_shadow/status.json") or {}
    try:
        import engine_shadow as es
        expected = es.expected_session()
    except Exception:
        expected = None
    events, err = _events(st, store, root, t.timestamp())
    traded = ((status or {}).get("book_b") or {}).get("traded_events") or []
    err = err or mb.rewritten(events, traded)
    tip = events[-1]["at"] if events else None
    if not err:
        moved = st.session_state.get("bb_tip", tip) != tip            # changed in another tab: show the real setting
        for k, v in (("bb_mix", events[-1]["mix"] if events else "CORE"), ("bb_cd", bool(events and events[-1]["countdown"]))):
            if moved or k not in st.session_state:
                st.session_state[k] = v
        st.session_state["bb_tip"] = tip

    st.subheader("🎛️ Book B — YOUR MIX (separate from the model book)")
    st.caption("Model portfolio only, no real money. Research, not personalized advice.")
    msg = st.session_state.pop("bb_msg", None)
    if msg:
        (st.success if msg[0] else st.error)(msg[1])

    a, b = st.columns(2)
    o = next((x for x in shadow.get("reads") or [] if x.get("engine") == "O11"), None) or {}
    with a, st.container(border=True):
        st.markdown("**🅰️ BOOK A — MODEL BOOK (O11)**")
        st.markdown(f"State: **{o.get('word') or 'not available'}**")
        st.caption("Runs by its own rules. Nothing on this page can change it. Details: Decision tab.")
    bb = (status or {}).get("book_b") or {}
    pend = pending(events, status) if not err else None
    with b, st.container(border=True):
        st.markdown("**🅱️ BOOK B — YOUR MIX**")
        if err:
            st.markdown("Setting: **unknown**")
        elif not events:
            st.markdown("Setting: **not engaged** ($100,000 waiting in T-bills)")
        else:
            e = events[-1]
            st.markdown(f"Setting: **{mb.MIX_WORDS[e['mix']]}** · countdown **{'ON' if e['countdown'] else 'off'}**")
        if bb.get("engaged"):
            st.markdown(f"Value **${bb['value']:,.0f}** · {bb['dd_pct']:+.2f}% from its high · started {bb['since']}")
        if pend:
            due = next_session(mb.event_day(pend))
            over = expected is not None and due <= expected
            st.info(f"⏳ **Engaged, not traded yet.** " + (f"It was due at the {due} close and will be booked by the next nightly run."
                                                          if over else f"It trades at the {due} close."))
        st.caption("Only you change it, here, with the PIN.")
    if err:
        st.error(f"**The current setting could not be read:** {err}. Changes are off until it can be.")
    warn = stale(status, expected)
    if warn:
        st.warning(warn)
    for w in (status or {}).get("warnings") or []:
        st.warning(w)
    ready = bool(status and status.get("parts"))

    if not err:                                         # no controls on an unknown setting (they would show wrong defaults)
        _controls(st, status, events, traded, store, gate, t, ready)
    st.markdown("### How it is doing")
    if bb.get("engaged"):
        lc = bb["last_change"]
        st.markdown(f"**Did the last change help?** Since {lc['traded']}: Book B **{lc['book_b_pct']:+.2f}%**, "
                    f"{mb.MIX_WORDS[lc['from']]} (what you left) **{lc['old_mix_pct']:+.2f}%**.")
        st.markdown("**Book B holds:** " + ", ".join(f"{k} {v:g}%" for k, v in bb["held"].items()))
    try:
        nav = pd.read_csv(root / "data/mix_book/nav.csv", index_col=0, parse_dates=True)
    except Exception:
        nav = None
    if nav is not None and len(nav):
        names = {**mb.MIX_WORDS, "OFF": "T-bills", "BOOK_A": "Book A (model book)", "BOOK_B": "Book B (yours)"}
        first = nav["BOOK_B"].first_valid_index() if "BOOK_B" in nav else None
        base = first if first is not None else nav.index[0]
        n = nav.loc[base:]
        n = n / n.iloc[0] * 100
        st.markdown(f"**Everything since the {base.date()} close:** " +
                    " · ".join(f"{names.get(c, c)} {n[c].iloc[-1] - 100:+.2f}%" for c in n if pd.notna(n[c].iloc[-1])))
        if len(n) > 1:
            st.line_chart(n.rename(columns=names))
    else:
        st.caption(f"The watch-only record of every mix starts at the {mb.RECORD_START} close.")
    if err:
        return
    with st.expander(f"Change log ({len(events)})", expanded=False):
        if events:
            st.dataframe(pd.DataFrame([{"When (ET)": mt.fmt_et(datetime.fromisoformat(e["at"])), "Mix": mb.MIX_WORDS[e["mix"]],
                                        "Countdown": "on" if e["countdown"] else "off", "Why": e.get("reason") or ""}
                                       for e in reversed(events)]), hide_index=True)
        else:
            st.caption("No changes yet.")


def _controls(st, status, events, traded, store, gate, t, ready) -> None:
    import market_time as mt
    bb = (status or {}).get("book_b") or {}
    st.markdown("### Change Book B")
    x, y = st.columns([2, 1])
    mix = x.radio("Mix", ORDER, format_func=lambda m: mb.MIX_WORDS[m],
                  horizontal=True, key="bb_mix")
    cd = y.toggle("Countdown to 2050", key="bb_cd")
    st.dataframe(pd.DataFrame([{"Mix": ("▶ " if m == mix else "") + mb.MIX_WORDS[m],
                                "O11 / rotation / stocks / T-bills": " / ".join(f"{v:g}" for v in mb.MIXES[m]),
                                "Chance of a 20% drop": FACTS[m][0], "Middle result": FACTS[m][1],
                                "1-in-10 bad result": FACTS[m][2], "Test record": FACTS[m][3]} for m in ORDER]),
                 hide_index=True)
    st.caption("20-year simulations with $100k plus $300 a month, before inflation (trial 72). For comparing mixes only; "
               "real returns are not guaranteed and could be negative.")
    if cd:
        full = mb.MIXES[mix][2]
        if full:
            seq = " → ".join(f"{day.year}: {full * s / mb.FULL_SLICE:g}%" for day, s in mb.countdown_steps())
            st.info(f"**Countdown:** stocks stay at {full:g}% until {mb.countdown_steps()[0][0]}, then move into T-bills "
                    f"each December 31 shown: {seq}. The countdown itself changes no holding today.")
        else:
            st.info(f"**Countdown:** {mb.MIX_WORDS[mix]} has no separate stock slice, so the countdown changes nothing.")

    if ready:
        day = next_session(mt.et_date(t))
        early = untraded_before(events, status, day)
        p = preview(status, mix, cd, day, early)
        st.markdown(f"**If you confirm now, Book B trades this at the {day} close:**")
        st.dataframe(pd.DataFrame(p["rows"]), hide_index=True)
        if p["from_pending"]:
            st.caption(f"\"Now\" is your pending {mb.MIX_WORDS[early['mix']]} setting, which trades first.")
        st.caption(f"Trades {p['turnover_pct']:g}% of the book, cost about ${p['cost_usd']:,.2f}. Targets are from the "
                   f"{status['last_bar']} close and can move if an engine switches before then. "
                   f"Rotation last ranked {status['parts']['ROT']['ranked']}.")
        if bb.get("engaged") and bb["dd_pct"] <= -5:
            st.warning(f"Book B is {abs(bb['dd_pct']):.1f}% below its high. Changing a plan in the middle of a drop is the "
                       "most common way plans fail; write down why.")
    with st.form("bb_form", clear_on_submit=True):
        reason = st.text_input("Why (optional). Saved in a public repository: nothing private.", max_chars=200, key="bb_why")
        pin = st.text_input("PIN", type="password", key="bb_pin")
        go = st.form_submit_button("Engage this setting", type="primary", disabled=bool(not ready or store is None))
    if store is None:
        st.warning("GitHub storage is not configured for this app, so a change could not be kept. The switch is off.")
    if go:
        secret = str(_secret(st, "MIX_PIN") or "").strip()
        ok, why = gate.check(pin, secret, t.timestamp())
        if ok and secret in reason:
            ok, why = False, "the Why box contains your PIN, and that box is public. Nothing was saved."
        if ok:
            new, bad = engage(store, events, mix, cd, reason, t, traded)
            st.session_state["bb_cache"] = (t.timestamp(), new, None)
            if bad:
                st.session_state.pop("bb_cache", None)  # read it fresh on the next draw
            if bad and bad.startswith(UNKNOWN):
                st.session_state["bb_msg"] = (False, f"**NOT CONFIRMED:** {bad[len(UNKNOWN):]}. It may or may not have been saved. "
                                              "Reload this page in a minute and check the setting before trying again.")
            elif bad:
                st.session_state["bb_msg"] = (False, f"**NOT ENGAGED:** {bad}. Book B is unchanged.")
            else:
                st.session_state["bb_msg"] = (True, f"**ENGAGED and saved:** {mb.MIX_WORDS[mix]}, countdown "
                                              f"{'ON' if cd else 'off'}. Book B trades it at the "
                                              f"{next_session(mt.et_date(t))} close.")
        else:
            st.session_state["bb_msg"] = (False, f"**NOT ENGAGED:** {why}")
        st.rerun()



_GATE = Gate()


def _shared_gate() -> Gate:
    return _GATE


# ── selftest ────────────────────────────────────────────────────────────────

class _Resp:
    def __init__(self, code, body=None):
        self.status_code, self._b = code, body

    def json(self):
        return self._b


class FakeGitHub:
    """The contents API: version check on write, optional failures."""

    def __init__(self, text: Optional[str] = None):
        self.text, self.n, self.fail_get, self.fail_put, self.lost_reply, self.puts = text, 1, None, None, False, 0

    def get(self, url, **k):
        if self.fail_get:
            return _Resp(self.fail_get)
        if self.text is None:
            return _Resp(404)
        return _Resp(200, {"content": base64.b64encode(self.text.encode()).decode(), "sha": f"s{self.n}"})

    def put(self, url, json=None, **k):
        self.puts += 1
        if self.fail_put:
            return _Resp(self.fail_put)
        if self.text is not None and json.get("sha") != f"s{self.n}":
            return _Resp(409 if "sha" in json else 422)
        self.text, self.n = base64.b64decode(json["content"]).decode(), self.n + 1
        if self.lost_reply:
            raise TimeoutError("reply lost")
        return _Resp(200, {})


def demo_status(engaged: bool = False) -> dict:
    """A small status for tests and previews; invented numbers."""
    s = {"version": "test", "error": None, "warnings": [], "last_bar": "2026-12-22", "record_start": mb.RECORD_START,
         "parts": {"O11": {"state": "DEF", "word": "DEFENSE", "book_next": {"SGOV": 60.0, "GLD": 20.0, "TLT": 20.0}},
                   "ROT": {"ranked": "2026-11-30", "book_next": {"GLD": 100 / 3, "EEM": 100 / 3, "SGOV": 100 / 3}},
                   "STK": {"book_next": {"SPY": 100.0}}, "TB": {"book_next": {"SGOV": 100.0}}},
         "book_b": {"engaged": False}}
    if engaged:
        s["book_b"] = {"engaged": True, "since": "2026-12-23", "value": 93_000.0, "dd_pct": -7.0, "mix": "CORE", "countdown": True,
                       "end": mb.END_DATE, "event_at": "2026-12-22T20:00:00+00:00", "held": {"SPY": 20.0, "SGOV": 80.0},
                       "last_change": {"traded": "2026-12-23", "from": "OFF", "to": "CORE", "book_b_pct": -7.0, "old_mix_pct": 0.1}}
    return s


def _app():                                             # run by streamlit's own test harness
    import os
    from pathlib import Path as P
    import streamlit as st
    import mix_panel as m
    m.render(st, root=P(os.environ["BB_ROOT"]), store=m._T["store"], gate=m._T["gate"], now=m._T["now"])


_T: dict = {}


def selftest() -> dict:
    import os
    import tempfile
    f: list = []

    def ck(ok, msg):
        if not ok:
            f.append(msg)

    # PIN gate
    g = Gate()
    ck(not g.check("", None, 0)[0] and not g.check("", "", 0)[0] and not g.check("None", None, 0)[0], "no PIN set = locked")
    ck(g.check(" 7391 ", "7391", 0)[0] and not g.check("739", "7391", 0)[0], "PIN compare")
    g = Gate()
    for i in range(MAX_WRONG):
        g.check("x", "7391", 100)
    ck(not g.check("7391", "7391", 101)[0] and "Locked" in g.check("7391", "7391", 101)[1], "locked after five wrong tries")
    ck(g.check("7391", "7391", 100 + LOCK_SECONDS + 1)[0], "opens again after the lock")
    g = Gate()
    for i in range(3 * MAX_WRONG):
        g.check("x" if i % MAX_WRONG != MAX_WRONG - 1 else "7391", "7391", 0)
    ck(g.check("7391", "7391", 0)[0], "a right PIN resets the count")

    ck(not Gate().check("", "  ", 0)[0], "a blank PIN secret is no PIN")
    ck(not Gate().check("7391x", "7391", 0)[0] and "7391" not in Gate().check("73", "7391", 0)[1], "whole PIN only, never echoed")
    ck(LOCK_SECONDS == 900 and MAX_WRONG == 5 and _shared_gate() is _shared_gate(), "one lock for everyone, 15 minutes")

    # store and engage
    T0 = datetime(2026, 12, 22, 20, 0, tzinfo=timezone.utc)
    S = lambda gh: Store("t", "o/r", http=gh)
    gh = FakeGitHub()
    ev, bad = engage(S(gh), [], "CORE", True, "start", T0)
    ck(not bad and mb.parse_settings(gh.text)[0] == ev and ev[0]["end"] == "2050-12-31" and ev[0]["at"].startswith("2026-12-22T20"), f"engage: {bad}")
    ck(engage(S(gh), ev, "CORE", True, "", T0)[1] and gh.puts == 1, "the same setting is not saved twice")
    ev2, bad = engage(S(gh), ev, "GROW", False, "", T0 + timedelta(hours=1))
    ck(not bad and len(mb.parse_settings(gh.text)[0]) == 2 and ev2[0] == ev[0], "history is kept")
    cur, bad = engage(S(gh), ev, "OFF", False, "", T0 + timedelta(hours=2))
    ck(bad and cur == ev2 and gh.puts == 2, "a stale tab writes nothing")
    for k in ("fail_get", "fail_put"):
        gh2 = FakeGitHub(gh.text); setattr(gh2, k, 500)
        cur, bad = engage(S(gh2), ev2, "OFF", False, "", T0 + timedelta(hours=2))
        ck(bad and gh2.text == gh.text and cur == ev2, f"{k}: not engaged, history untouched")
        ck(bad.startswith(UNKNOWN) == (k == "fail_put"), f"{k}: a 5xx on the save is UNKNOWN, a failed read is a plain no")
    ck(engage(S(FakeGitHub()), [], "GROW", False, "", T0, ev)[1], "a log missing traded changes is refused by the switch too")
    ck(FakeGitHub(gh.text) and S(type("H", (), {"get": staticmethod(lambda *a, **k: _Resp(500))})()).read()[2], "a failed read is an error, never 'empty'")
    gh3 = FakeGitHub(gh.text); gh3.lost_reply = True
    ck(engage(S(gh3), ev2, "OFF", False, "", T0 + timedelta(hours=2))[1] is None, "a save whose reply was lost is read back")
    class Odd(FakeGitHub):                              # the save lands, the answer is a 502; optionally the read-back fails too
        blind = False

        def put(self, *a, **k):
            super().put(*a, **k)
            if self.blind:
                self.fail_get = 500
            return _Resp(502)
    od = Odd(gh.text)
    ck(engage(S(od), ev2, "OFF", False, "", T0 + timedelta(hours=2))[1] is None, "a 502 whose save landed is a save")
    od = Odd(gh.text); od.blind = True
    ck((engage(S(od), ev2, "OFF", False, "", T0 + timedelta(hours=2))[1] or "").startswith(UNKNOWN), "an unverifiable save is UNKNOWN, never 'not engaged'")

    class Moved(FakeGitHub):                            # another file's commit moved the branch: 409 once
        hit = 0

        def put(self, *a, **k):
            self.hit += 1
            return _Resp(409) if self.hit == 1 else super().put(*a, **k)
    ck(engage(S(Moved(gh.text)), ev2, "OFF", False, "", T0 + timedelta(hours=2))[1] is None, "a 409 with our log unmoved is retried once")
    boom = type("H", (), {"get": staticmethod(lambda *a, **k: (_ for _ in ()).throw(OSError("net")))})()
    ck(S(boom).read()[2] and S(FakeGitHub("")).read()[2], "a network error or an empty reply is never 'never engaged'")
    seen_ = {}
    cap = type("H", (), {"get": staticmethod(lambda *a, **k: (seen_.update(g=k["params"]["ref"]), _Resp(404))[1]),
                         "put": staticmethod(lambda *a, **k: (seen_.update(p=k["json"]["branch"]), _Resp(201))[1])})()
    engage(Store("t", "o/r", "dev", http=cap), [], "CORE", False, "", T0)
    ck(seen_ == {"g": "dev", "p": "dev"}, "the configured branch is read and written")
    gh4 = FakeGitHub("{broken")
    ck(engage(S(gh4), [], "CORE", False, "", T0)[1] and gh4.text == "{broken", "a damaged log is never overwritten")
    ck(S(FakeGitHub(gh.text)).write([], "old", "m"), "a write with an old version is refused")

    # preview: literal numbers
    p = preview(demo_status(), "CORE", False, date(2026, 12, 23))
    r = {x["Fund"]: x for x in p["rows"]}
    ck(r["SGOV"]["Now %"] == 100 and r["SGOV"]["After %"] == 48 and r["GLD"]["After %"] == 16 and r["SPY"]["Trade $"] == 20000
       and p["turnover_pct"] == 52 and p["cost_usd"] == 26.0, f"preview {p}")
    ck(abs(sum(x["Trade $"] for x in p["rows"])) <= 3, "trades net to zero")
    ge = {"at": "2026-12-22T20:00:00+00:00", "mix": "GROW", "countdown": False, "end": mb.END_DATE}
    g2 = {**ge, "at": "2026-12-23T15:00:00+00:00", "mix": "O11"}
    U = lambda ev_, d_, s_=None: untraded_before(ev_, s_ or demo_status(), d_)
    ck(U([ge], date(2026, 12, 24)) is ge and U([ge, g2], date(2026, 12, 24)) is ge and U([ge, g2], date(2026, 12, 28)) is g2,
       "an untraded change that trades first is the starting point, even behind a newer one")
    ck(U([ge], date(2026, 12, 23)) is None and U([ge], date(2026, 12, 24), {"book_b": {"event_at": ge["at"]}}) is None,
       "a change for the same day is replaced; a booked one is not pending")
    q = preview(demo_status(), "GROW", False, date(2026, 12, 24), ge)
    ck(q["from_pending"] and q["turnover_pct"] == 0, "same mix as the pending one trades nothing")
    ds = demo_status()
    ck(stale(ds, date(2026, 12, 22)) is None and "not booked yet" in stale(ds, date(2026, 12, 23)) and "boom" in stale({**ds, "error": "boom"}, None)
       and "boom" in stale({"error": "boom"}, None) and "first good run" in stale(None, None), "stale and failed runs are said")
    ck(next_session(date(2026, 12, 24)) == date(2026, 12, 28), "Christmas and the weekend are skipped")
    ck(pending(ev, {"book_b": {"event_at": ev[-1]["at"]}}) is None, "traded = no longer pending")
    ck(pending(ev, demo_status()) is ev[0] and pending([], demo_status()) is None, "pending")

    # the real page, in Streamlit's own harness
    try:
        from streamlit.testing.v1 import AppTest
    except Exception as e:
        return {"ok": False, "failures": f + [f"streamlit test harness missing: {e}"]}
    keep = {k: os.environ.get(k) for k in ("BB_ROOT", "MIX_PIN")}
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        os.environ["BB_ROOT"], os.environ["MIX_PIN"] = td, "7391"
        try:
            def put(s):
                (root / "data/mix_book").mkdir(parents=True, exist_ok=True)
                (root / "data/mix_book/status.json").write_text(json.dumps(s))
            text = lambda at: " ".join(str(x.value) for x in [*at.markdown, *at.caption, *at.info, *at.warning, *at.error, *at.success, *at.subheader])
            gh = FakeGitHub()
            sys.modules["mix_panel"] = sys.modules.get("mix_panel") or sys.modules[__name__]
            T = sys.modules["mix_panel"]._T
            T.update(store=S(gh), gate=Gate(), now=lambda: T0)
            at = AppTest.from_function(_app, default_timeout=60).run()
            ck(not at.exception and "first good run" in text(at) and at.button[0].disabled, "without holdings the switch is off")
            put(demo_status())
            at = AppTest.from_function(_app, default_timeout=60).run()
            ck(not at.exception, f"page error: {[e.value for e in at.exception]}")
            tx = text(at)
            ck("BOOK A" in tx and "BOOK B" in tx and "not engaged" in tx and not at.button[0].disabled, "fresh page labels both books")
            at.radio[0].set_value("CORE"); at.toggle[0].set_value(True); at.run()
            ck("2035: 15%" in text(at) and "2049: 0%" in text(at) and "no holding today" in text(at), "the countdown is spelled out before engaging")
            at.text_input(key="bb_pin").set_value("0000"); at.button[0].click().run()
            ck("NOT ENGAGED" in text(at) and gh.text is None, "wrong PIN changes nothing")
            at.text_input(key="bb_pin").set_value("7391"); at.button[0].click().run()
            tx = text(at)
            ck("ENGAGED and saved" in tx and "2026-12-23 close" in tx and "not traded yet" in tx and gh.text and "Core" in tx, f"right PIN engages: {tx[:300]}")
            ck("7391" not in tx and "7391" not in gh.text, "the PIN is never shown or saved")
            ck(mb.parse_settings(gh.text)[0][0]["countdown"] is True, "the countdown choice is saved")
            at.text_input(key="bb_why").set_value("code 7391"); at.radio[0].set_value("GROW"); at.text_input(key="bb_pin").set_value("7391")
            at.button[0].click().run()
            ck("contains your PIN" in text(at) and "7391" not in gh.text and len(mb.parse_settings(gh.text)[0]) == 1, "a PIN in the public box is refused")
            put(demo_status(True))
            gh.fail_put = 500
            at.radio[0].set_value("OFF"); at.run()
            ck("below its high" in text(at), "a change in a drop is flagged")
            at.text_input(key="bb_pin").set_value("7391"); at.button[0].click().run()
            ck("NOT CONFIRMED" in text(at) and "ENGAGED and saved" not in text(at) and len(mb.parse_settings(gh.text)[0]) == 1
               and "Setting: **Core**" in text(at), "a failed save never looks engaged")
            gh.fail_put = 403
            at.radio[0].set_value("OFF"); at.text_input(key="bb_pin").set_value("7391"); at.button[0].click().run()
            ck("NOT ENGAGED" in text(at) and len(mb.parse_settings(gh.text)[0]) == 1, "a refused save is a plain no")
            other = mb.parse_settings(gh.text)[0]
            gh.text, gh.n = json.dumps({"events": other + [{**other[-1], "at": "2026-12-22T20:03:00+00:00", "mix": "STEADY", "countdown": False}]}), gh.n + 1
            T["now"] = lambda: T0 + timedelta(minutes=5)
            at.run()
            ck(at.radio[0].value == "STEADY" and at.toggle[0].value is False, "a change made in another tab resets the controls")
            gh.text, gh.n, T["now"] = json.dumps({"events": other}), gh.n + 1, (lambda: T0 + timedelta(minutes=10))
            at.run()
            os.environ.pop("MIX_PIN")
            gh.fail_put = None
            at.text_input(key="bb_pin").set_value(""); at.button[0].click().run()
            ck("No PIN is set" in text(at) and len(mb.parse_settings(gh.text)[0]) == 1, "no PIN configured = locked")
            T.update(store=S(FakeGitHub("{broken")))
            at = AppTest.from_function(_app, default_timeout=60).run()
            ck("unknown" in text(at) and not at.button and not at.exception and "How it is doing" in text(at), "an unreadable setting turns the switch off, not the record")
            s_ = demo_status(True); s_["book_b"]["traded_events"] = other
            put(s_)
            T.update(store=S(FakeGitHub()))
            at2 = AppTest.from_function(_app, default_timeout=60).run()
            ck("no longer matches" in text(at2) and not at2.button, "a deleted log under a running book turns the switch off")
            put(demo_status(True))
            T.update(store=S(FakeGitHub(json.dumps({"events": [{**ge, "countdown": True}]}))))
            at.run()
            ck(at.radio[0].value == "GROW" and at.toggle[0].value is True, "after a failed read the controls show the real setting")
            os.environ["MIX_PIN"] = "7391"
            T.update(store=S(FakeGitHub()), gate=Gate(), now=lambda: datetime(2026, 12, 23, 2, 30, tzinfo=timezone.utc))
            put(demo_status())
            at = AppTest.from_function(_app, default_timeout=60).run()
            ck("trades this at the 2026-12-23 close" in text(at), "the trade date follows New York time, not UTC")
        finally:
            for k, v in keep.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    return {"ok": not f, "failures": f}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r_ = selftest()
        print(json.dumps(r_, indent=1))
        sys.exit(0 if r_["ok"] else 1)
